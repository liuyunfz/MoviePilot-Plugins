"""Set PYTHONPATH to one MoviePilot backend and run this module in isolation."""

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

bootstrap = pytest.importorskip("app.testing.bootstrap")
bootstrap.prepare_backend()
from app import plugins

V3 = hasattr(bootstrap, "prepare_v3_backend")
plugins.__path__.insert(0, str(Path(__file__).resolve().parents[1] / ("plugins.v3" if V3 else "plugins")))
from app.modules.filemanager.transhandler import TransHandler
from app.plugins.rapid115gate import Rapid115Gate
from app.schemas.file import FileItem


@pytest.fixture
def scene(tmp_path):
    sdk = Rapid115Gate.__bases__[0].__module__.startswith("app.sdk.")
    with patch("app.sdk.plugin.base.PluginChain" if sdk else "app.plugins.PluginChian"):
        plugin = Rapid115Gate()
    config = {"enabled": True, "limit": 0, "retries": 1}
    before = TransHandler._TransHandler__transfer_command
    plugin.init_plugin(config)
    assert plugin.get_state()
    path = tmp_path / "movie.mkv"
    path.write_bytes(b"abc")
    source = FileItem(path=str(path), name=path.name, storage="local", size=3, type="file", extension="mkv")
    dest = Path("/Movies/movie.mkv")
    target = FileItem(path=str(dest), name=dest.name, storage="u115", size=3, type="file", fileid="7")
    pan = Mock(_limit_until=0)
    pan.get_item_strict.return_value = None
    pan.get_item.return_value = None
    pan.get_folder.return_value = FileItem(type="dir", fileid="5", path="/Movies/", storage="u115")
    pan._request_api.return_value = {"state": True, "data": {"status": 1}}
    local = Mock()
    try:
        yield NS(**locals())
    finally:
        plugin.stop_service()
        assert TransHandler._TransHandler__transfer_command is before
        pan.upload.assert_not_called()
        local.delete.assert_not_called()


@pytest.mark.skipif(V3, reason="V2 queue")
def test_v2_retry_persisted(scene):
    from app.chain.transfer import TransferChain
    from app.core.context import MediaInfo
    from app.core.meta import MetaBase
    from app.schemas import TransferDirectoryConf, TransferTask
    from app.schemas.types import MediaType

    t = TransferTask(
        fileitem=scene.source,
        meta=MetaBase("movie"),
        mediainfo=MediaInfo(type=MediaType.MOVIE, title="movie"),
        target_storage="u115",
        transfer_type="copy",
        target_directory=TransferDirectoryConf(library_storage="u115"),
    )
    chain = object.__new__(TransferChain)
    chain.jobview = Mock()
    chain._requires_automatic_category = Mock(return_value=False)
    chain._TransferChain__finish_scrape_batch_task = Mock()

    def transfer(**kw):
        return TransHandler().transfer_media(
            fileitem=kw["fileitem"],
            in_meta=kw["meta"],
            mediainfo=kw["mediainfo"],
            target_storage="u115",
            target_path=scene.dest.parent,
            transfer_type="copy",
            source_oper=scene.local,
            target_oper=scene.pan,
            need_rename=False,
            overwrite_mode="always",
        )

    chain.transfer = transfer
    callback = Mock(return_value=(False, "terminal"))
    with patch("app.chain.transfer.MediaChain") as media, patch("app.chain.transfer.eventmanager") as events:
        media.return_value.supplement_tmdb_info.side_effect = lambda info, meta: info
        events.send_event.return_value = None
        handle = chain._TransferChain__handle_transfer
        assert not handle(t, callback)[0]
        assert scene.source.path in scene.plugin._host.pending
        assert not handle(t, callback)[0]
        scene.pan._request_api.assert_called_once()
        callback.assert_not_called()
        scene.plugin.init_plugin(scene.config)
        host = scene.plugin._host
        host.pending[scene.source.path]["due"] = 0
        with patch("app.chain.transfer.TransferChain") as queue:
            host.tick()
            host.tick()
            queue.return_value.put_to_queue.assert_called_once()
            retry = queue.return_value.put_to_queue.call_args.args[0]
        assert retry.mediainfo.type == MediaType.MOVIE
        assert retry.target_storage == "u115"
        assert chain._TransferChain__handle_transfer(retry, callback) == (False, "terminal")
        assert not host.pending
        assert "上限" in callback.call_args.args[1].message
        assert scene.pan._request_api.call_count == 2


@pytest.mark.skipif(not V3, reason="V3 durable steps")
def test_v3_durable_step(scene):
    from app.chain.transfer import execution as ex

    runner = object.__new__(ex._DurableTransferStepRunner)
    runner._command = Mock()
    runner._task_id = "test"
    runner._lease_token = "lease"
    step = NS(
        kind="materialize_target",
        attempt_count=1,
        result=None,
        intent=NS(
            payload={
                "source": scene.source.model_dump(mode="json"),
                "target_path": str(scene.dest),
                "target_storage": "u115",
                "transfer_type": "copy",
            }
        ),
    )

    def run(**kwargs):
        return runner._execute_attempt(step=step, execute=kwargs["execute"], observe=kwargs["observe"])

    def invoke():
        return TransHandler._TransHandler__execute_transfer_with_steps(
            step_runner=NS(run=run),
            source_fileitem=scene.source.model_dump(mode="json"),
            target_storage="u115",
            source_oper=scene.local,
            target_oper=scene.pan,
            target_file=scene.dest,
            transfer_type="copy",
        )

    with pytest.raises(ex._TransferRetryDeferred):
        invoke()
    runner._command.defer.assert_called_once()
    params = runner._command.defer.call_args.kwargs
    assert params["lease_token"] == "lease" and params["retry_due_at"]
    step.result = params["evidence"]
    step.attempt_count = 2
    with pytest.raises(ex._TransferRetryExhausted):
        invoke()
    runner._command.exhaust.assert_called_once()
    runner._command.complete.assert_not_called()
    scene.pan.get_item_strict.side_effect = [None, scene.target]
    scene.pan._request_api.return_value = {"state": True, "data": {"status": 2, "file_id": "7"}}
    runner._command.complete.side_effect = lambda **kw: NS(result=kw["result"])
    assert invoke()[0].fileid == "7"
    runner._command.complete.assert_called_once()
    assert scene.pan._request_api.call_count == 3
    scene.path.write_bytes(b"xyz")
    with pytest.raises(ex._TransferManualReviewRequired):
        invoke()
    runner._command.manual_review.assert_called_once()
    assert scene.pan._request_api.call_count == 3


def test_cd2_confirmation_and_restore(scene):
    mount = scene.path.parent / "mount"
    scene.plugin.init_plugin({**scene.config, "mount": str(mount), "remote": "/Movies"})
    scene.plugin._host.gate.get_pan = lambda account: scene.pan
    scene.pan.get_item_strict.side_effect = [None, scene.target]
    scene.pan._request_api.return_value = {"state": True, "data": {"status": 2, "file_id": "7"}}
    scene.local.schema.value = "local"
    scene.local.get_item_strict.return_value = None
    item, message = TransHandler._TransHandler__transfer_command(
        fileitem=scene.source,
        target_storage="local",
        source_oper=scene.local,
        target_oper=scene.local,
        target_file=mount / "movie.mkv",
        transfer_type="copy",
    )
    assert item.storage == "local" and item.path == str(mount / "movie.mkv")
    assert item.fileid is None and not message
    scene.pan.get_folder.assert_called_once_with(Path("/Movies"))
    scene.local.copy.assert_not_called()
    scene.plugin.init_plugin({"enabled": False})
    assert not scene.plugin.get_state()
    assert TransHandler._TransHandler__transfer_command is scene.before


def test_settings_and_queue_ui(scene):
    import json

    def walk(items):
        for item in items:
            yield item
            yield from walk(item.get("content", []))

    plugin = scene.plugin
    if V3:
        from app.application.storage import StorageHelper

        if not hasattr(StorageHelper, "get_storage_id"):
            form, defaults = plugin.get_form()
            assert "account" not in defaults
        else:
            accounts = [
                NS(type="u115", name="家庭盘", id="pan-1", config={"secret": "private-token"}),
                NS(type="local", name="本地", id="local"),
            ]
            with patch.object(StorageHelper, "get_storagies", return_value=accounts):
                form, defaults = plugin.get_form()
            selector = next(n for n in walk(form) if n["props"].get("model") == "account")
            assert selector["props"]["items"][-1] == {"title": "家庭盘", "value": "pan-1"}
            assert "private-token" not in json.dumps(form)
            with patch.object(StorageHelper, "get_storagies", side_effect=RuntimeError):
                fallback, _ = plugin.get_form()
            assert any(
                n["component"] == "VTextField" and n["props"].get("model") == "account"
                for n in walk(fallback)
            )
    else:
        form, defaults = plugin.get_form()
    assert {n["props"]["model"] for n in walk(form) if "model" in n["props"]} == set(defaults)
    assert defaults["limit"] == 10240
    plugin.init_plugin({**defaults, "enabled": True})
    state = json.dumps(plugin.get_page(), ensure_ascii=False)
    assert "10 GiB" in state and "240 分钟 × 4" in state

    if V3:
        from app.db.models.transferpending import TransferPending
        from app.db.session import SessionFactory

        with SessionFactory() as session:
            for path, error in [("pending.mkv", "【秒传门禁】未命中秒传"), ("other.mkv", "普通失败")]:
                session.add(
                    TransferPending(
                        storage="local",
                        src_path=path,
                        planning_input={},
                        input_fingerprint=path,
                        retry_count=2,
                        execution_state="retry_wait",
                        retry_due_at="2027-01-02 20:00:00.000000",
                        last_error=error,
                    )
                )
            session.commit()
    else:
        plugin._host.pending["pending.mkv"] = {"retry": 2, "due": 1800000000, "reason": "未命中秒传"}
    state = json.dumps(plugin.get_page(), ensure_ascii=False)
    assert "pending.mkv" in state and "other.mkv" not in state and "第 2 次重试" in state
    assert "未命中秒传" in state


@pytest.mark.skipif(not V3, reason="V3 storage API")
def test_v3_cd2_selects_expected_account(scene):
    from app.application.storage import StorageHelper
    from app.plugins.rapid115gate.gate import Review

    get_pan = scene.plugin._host.gate.get_pan
    with patch("app.modules.filemanager.storages.u115.U115Pan") as constructor:
        if hasattr(StorageHelper, "get_storage_id"):
            config = NS(type="u115", id="second")
            with patch.object(StorageHelper, "get_storage", return_value=config) as get:
                assert get_pan("second") is constructor.return_value
            get.assert_called_once_with("second")
            constructor.assert_called_once_with("second")
        else:
            assert get_pan("") is constructor.return_value
            with pytest.raises(Review):
                get_pan("second")
            constructor.assert_called_once_with()


@pytest.mark.skipif(
    not V3 or hasattr(TransHandler, "_TransHandler__replace_target_with_steps"),
    reason="V3 before staged replacement",
)
def test_legacy_v3_prevents_predelete(scene):
    handler = TransHandler()
    decision = handler._TransHandler__resolve_overwrite_with_step
    kwargs = {
        "step_runner": None,
        "fileitem": scene.source,
        "source_fileitem": scene.source.model_dump(mode="json"),
        "meta": None,
        "mediainfo": None,
        "target_oper": scene.pan,
        "target_storage": "u115",
        "target_file": scene.dest,
        "transfer_type": "move",
        "overwrite_mode": "latest",
        "need_notify": False,
    }
    with patch.object(handler, "_TransHandler__resolve_overwrite") as resolve:
        for flags in [(True, False, None), (False, True, None)]:
            resolve.return_value = flags
            assert decision(**kwargs) == (False, False, None)
            assert decision(**{**kwargs, "transfer_type": "link"}) == flags
    leaf = NS(source_fileitem=kwargs["source_fileitem"], target_storage="u115", target_path=str(scene.dest))
    checkpoint = NS(items=(leaf,), preview=False, skip_reason=None, resolved_transfer_type="move")
    cleanup = Mock()
    result = handler.execute_transfer_plan(checkpoint, target_oper=scene.pan, cleanup_before_transfer=cleanup)
    assert not result.success and "提前清理" in result.message
    cleanup.assert_not_called()
    scene.pan.delete.assert_not_called()


def test_directory_picker_and_cd2_command(scene):
    if V3:
        from app.application.directory import DirectoryHelper
        from app.application.storage import StorageHelper
    else:
        from app.helper.directory import DirectoryHelper
        from app.helper.storage import StorageHelper
    from app.schemas.system import TransferDirectoryConf

    def fields(items):
        for item in items:
            if "model" in item["props"]:
                yield item["props"]["model"], {**item["props"], "component": item["component"]}
            yield from fields(item.get("content", []))

    directories = [
        TransferDirectoryConf(
            name="追剧",
            storage="local",
            download_path="/q_media/",
            library_storage="clouddrive",
            library_path="/115open/媒体库/",
            transfer_type="move",
        ),
        TransferDirectoryConf(storage="local", library_storage="local", library_path="/mnt/cd2/115"),
        TransferDirectoryConf(storage="local", library_storage="u115", library_path="/影视"),
        TransferDirectoryConf(
            storage="local", library_storage="local", library_path="/not-for-links", transfer_type="link"
        ),
    ]
    accounts = [NS(type="clouddrive", name="CloudDrive 存储", config={"secret": "token"})]
    scene.plugin.init_plugin({**scene.config, "mount": "/old"})
    with (
        patch.object(DirectoryHelper, "get_dirs", return_value=directories),
        patch.object(StorageHelper, "get_storagies", return_value=accounts),
    ):
        form, defaults = scene.plugin.get_form()
    controls = dict(fields(form))
    assert defaults["scope"] == "manual"
    items = controls["scope"]["items"]
    assert len(items) == 5
    assert controls["cloud_path"]["component"] == "VCombobox"
    assert "/影视" in controls["cloud_path"]["items"]
    assert "/mnt/cd2/115" in controls["mount"]["items"]
    assert "追剧" in items[1]["title"] and "/q_media" in items[1]["props"]["subtitle"]
    assert "token" not in str(form)
    selected = items[1]["value"]
    assert selected["suggested"] == "/媒体库"
    assert selected["storage"] == "clouddrive"
    selected["source"] = str(scene.path.parent)
    scene.plugin.init_plugin({**scene.config, "scope": selected})
    scene.plugin._host.gate.get_pan = lambda account: scene.pan
    target_oper = Mock()
    target_oper.schema.value = "clouddrive"
    target_path = Path("/115open/媒体库/电影/movie.mkv")
    item, message = TransHandler._TransHandler__transfer_command(
        fileitem=scene.source,
        target_storage="clouddrive",
        source_oper=scene.local,
        target_oper=target_oper,
        target_file=target_path,
        transfer_type="move",
    )
    assert not item and "已拦截普通上传" in message
    target_oper.upload.assert_not_called()
    scene.pan.get_folder.assert_called_once_with(Path("/媒体库/电影"))


@pytest.mark.skipif(not V3, reason="V3 durable steps")
def test_v3_cd2_retry_scope_change(scene):
    from app.chain.transfer import execution as ex
    from app.plugins.rapid115gate.gate import Miss

    scope = {
        "kind": "cd2",
        "storage": "cloud",
        "source": str(scene.path.parent),
        "target": "/115open/媒体库",
        "suggested": "/媒体库",
    }
    config = {**scene.config, "scope": scope}
    scene.plugin.init_plugin(config)
    runner = object.__new__(ex._DurableTransferStepRunner)
    runner._command = Mock()
    runner._task_id = "cd2"
    runner._lease_token = "lease"
    step = NS(
        kind="materialize_target",
        attempt_count=1,
        result=None,
        intent=NS(
            payload={
                "source": scene.source.model_dump(mode="json"),
                "target_path": "/115open/媒体库/movie.mkv",
                "target_storage": "cloud",
                "transfer_type": "copy",
            }
        ),
    )
    execute = Mock(side_effect=Miss("未命中"))
    with pytest.raises(ex._TransferRetryDeferred):
        runner._execute_attempt(step=step, execute=execute, observe=Mock())
    step.result = runner._command.defer.call_args.kwargs["evidence"]
    scene.plugin.init_plugin({**config, "cloud_path": "/别处"})
    with pytest.raises(ex._TransferManualReviewRequired):
        runner._execute_attempt(step=step, execute=execute, observe=Mock())
    execute.assert_called_once()
    runner._command.manual_review.assert_called_once()

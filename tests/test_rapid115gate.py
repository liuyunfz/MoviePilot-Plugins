"""门禁离线回归。所有文件均为临时文件，禁止未声明的上传请求。"""

import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gate", ROOT / "plugins/rapid115gate/gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_same_algorithm():
    assert (ROOT / "plugins.v3/rapid115gate/gate.py").read_bytes() == Path(gate.__file__).read_bytes()


def test_curve(monkeypatch):
    p = gate.Policy.read({})
    assert p.limit == 10 * 1024**3
    monkeypatch.setattr(gate.random, "uniform", lambda a, b: b)
    assert [p.delay(i) // 60 for i in range(1, p.retries + 1)] == [5, 10, 20, 40, 80, 160, 240, 240, 240, 240]
    p = gate.Policy.read({"limit": "0", "retries": "99", "first": "10", "cap": "8"})
    assert p.limit == 0 and p.retries == 30 and p.delay(30) == 600
    assert gate.Policy.read({"retries": 0}).retries == 0
    for mount in ("/", "cd2", "/mount/../elsewhere"):
        with pytest.raises(ValueError):
            gate.Policy.read({"mount": mount})


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(gate.time, "sleep", lambda _: None)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"abcdef")
    file = NS(storage="local", path=str(source), size=6)
    pan = Mock(_limit_until=0)
    pan.schema.value = "u115"
    pan.get_folder.return_value = NS(type="dir", fileid="42")
    pan.get_item_strict.return_value = None
    pan._request_api.return_value = {"state": True, "data": {"status": 1}}
    local = Mock()
    local.schema.value = "local"
    target = NS(type="file", fileid="8", size=6, name="ep.mkv")
    local.get_item_strict.return_value = target
    normal = Mock(return_value=("fallback", ""))
    engine = gate.Gate(
        gate.Policy.read({"mount": "/cd2/115", "cd2_root": "/115open/Movies", "limit": 0}),
        lambda _: pan,
        Mock(),
    )

    def execute(storage="u115", path="/cd2/115/show/ep.mkv", mode="move"):
        return engine.transfer(
            normal, file, storage, local, local if storage == "local" else pan, Path(path), mode
        )

    return NS(**locals())


@pytest.mark.parametrize("storage", ["u115", "personal-115"])
def test_hit_with_challenge(run, storage):
    run.pan._request_api.side_effect = [
        {
            "state": True,
            "data": {"code": 701, "sign_check": "1-3", "pick_code": "secret", "sign_key": "token"},
        },
        {"state": True, "data": {"status": 2, "file_id": "8"}},
    ]
    run.pan.get_item_strict.side_effect = [None, None, run.target]
    assert run.execute(storage) == (run.target, "")
    calls = run.pan._request_api.call_args_list
    assert [call.args for call in calls] == [("POST", "/open/upload/init")] * 2
    assert calls[0].kwargs["data"]["fileid"] == hashlib.sha1(b"abcdef").hexdigest()
    assert calls[0].kwargs["data"]["target"] == "U_1_42"
    assert calls[1].kwargs["data"]["sign_val"] == hashlib.sha1(b"bcd").hexdigest().upper()
    run.normal.assert_not_called()
    run.local.delete.assert_called_once_with(run.file)


@pytest.mark.parametrize("storage", ["u115", "personal-115"])
@pytest.mark.parametrize(
    "reply",
    [
        None,
        {"state": False},
        {"state": True, "data": {"status": 1}},
        {"state": True, "data": {"code": 700, "sign_check": "0-99999999"}},
        {"state": True, "data": {"status": 99}},
    ],
)
def test_miss_or_error_never_upload_large(run, storage, reply):
    run.pan._request_api.return_value = reply
    with pytest.raises(gate.Miss):
        run.execute(storage)
    run.normal.assert_not_called()
    run.local.delete.assert_not_called()


def test_threshold_and_route(run):
    run.source.write_bytes(b"0" * gate.MIB)
    run.file.size = gate.MIB
    run.engine.policy = gate.Policy.read({"mount": "/cd2/115", "limit": 1})
    assert run.execute("local")[0] == "fallback"
    run.pan._request_api.assert_not_called()
    assert run.execute("u115")[0] == "fallback"
    run.pan._request_api.reset_mock()
    for mode in ("link", "softlink", "reflink"):
        assert run.execute(mode=mode)[0] == "fallback"
    assert run.execute("local", "/cd2/115a/test")[0] == "fallback"
    run.file.storage = "u115"
    assert run.execute()[0] == "fallback"
    run.pan._request_api.assert_not_called()


@pytest.mark.parametrize("failure", ["id", "size", "changed"])
def test_move_preserves_source_if_unconfirmed(run, failure):
    def upload(*args, **kwargs):
        if failure == "changed":
            run.source.write_bytes(b"changed")
        return {"state": True, "data": {"status": 2, "file_id": "8"}}

    run.pan._request_api.side_effect = upload
    if failure == "id":
        run.target.fileid = "9"
    if failure == "size":
        run.target.size = 80
    run.pan.get_item_strict.side_effect = [None] + [run.target] * 3
    with pytest.raises(gate.Review):
        run.execute("u115")
    run.local.delete.assert_not_called()
    run.normal.assert_not_called()


def test_cached_hash_checks_file_identity(run):
    gate.digests.cache_clear()
    for _ in range(2):
        with pytest.raises(gate.Miss):
            run.execute()
    assert gate.digests.cache_info().hits == 1
    run.source.write_bytes(b"ABCDEF")
    with pytest.raises(gate.Miss):
        run.execute()
    assert gate.digests.cache_info().misses == 2


def test_default_ten_gib_boundary(run, monkeypatch):
    # 稀疏文件只验证门槛，避免在测试中实际读写 10 GiB。
    run.engine.policy = gate.Policy.read({})
    with run.source.open("r+b") as stream:
        stream.truncate(10 * 1024**3)
    run.file.size = 10 * 1024**3
    assert run.execute()[0] == "fallback"
    with run.source.open("ab") as stream:
        stream.write(b"x")
    run.file.size += 1
    monkeypatch.setattr(gate, "digests", lambda *args: ("sha1", "prefix"))
    with pytest.raises(gate.Miss):
        run.execute()
    run.normal.assert_called_once()
    run.local.delete.assert_not_called()


def test_selected_scope(run):
    scope = {
        "kind": "cd2",
        "storage": "cloud",
        "source": str(run.source.parent),
        "target": "/115open/媒体库",
        "suggested": "/媒体库",
    }
    config = {"scope": scope, "mount": "/cd2/115", "limit": 0}
    run.engine.policy = gate.Policy.read(config)
    target = Path("/115open/媒体库/剧集/ep.mkv")
    operator = Mock()
    operator.schema.value = "clouddrive"

    def transfer(item=run.file, storage="cloud", path=target):
        return run.engine.transfer(run.normal, item, storage, run.local, operator, path, "move")

    assert transfer(storage="u115")[0] == "fallback"
    assert transfer(storage="local", path=Path("/cd2/115/ep.mkv"))[0] == "fallback"
    assert transfer(storage="other")[0] == "fallback"
    assert transfer(path=Path("/115open/媒体库2/ep.mkv"))[0] == "fallback"
    assert transfer(item=NS(storage="local", path=str(run.source.parent) + "2/ep.mkv"))[0] == "fallback"
    run.pan._request_api.assert_not_called()
    run.normal.reset_mock()
    run.engine.cd2_transfer = Mock(side_effect=gate.Miss("未命中"))
    with pytest.raises(gate.Miss):
        transfer()
    assert run.engine.cd2_transfer.call_args.args[1] == target
    run.engine.policy = gate.Policy.read({**config, "cloud_path": "/影视"})
    run.engine.cd2_transfer.side_effect = None
    mounted = NS(storage="cloud", path=str(target), size=6, type="file")
    operator.get_item_strict.return_value = mounted
    assert transfer() == (mounted, "")
    assert run.engine.cd2_transfer.call_args.args[1] == target
    run.pan.get_folder.assert_not_called()
    run.local.delete.assert_called_once_with(run.file)
    run.normal.assert_not_called()


def test_missing_cloud_path_and_remote_sync(run):
    config = {"mount": "/mnt/115", "remote": "/影视", "limit": 0}
    run.engine.policy = gate.Policy.read(config)
    args = (run.normal, run.file, "local", run.local, run.local, Path("/mnt/115/ep.mkv"), "copy")
    with pytest.raises(gate.Review, match="选择"):
        run.engine.transfer(*args)
    run.engine.policy = gate.Policy.read({**config, "cd2_root": "/115open/影视"})
    run.engine.cd2_transfer = Mock()
    run.local.get_item_strict.return_value = None
    with pytest.raises(gate.Review, match="尚未同步"):
        run.engine.transfer(*args)
    assert run.engine.cd2_transfer.call_args.args[1] == Path("/115open/影视/ep.mkv")
    run.pan._request_api.assert_not_called()
    run.local.delete.assert_not_called()
    run.normal.assert_not_called()


def test_configured_builtin_and_legacy_mount(run):
    scope = {"kind": "builtin", "storage": "first", "source": str(run.source.parent), "target": "/Movies"}
    policy = gate.Policy.read(
        {"scope": scope, "mount": "/old"}, lambda a, b: a == b or (a, b) == ("first", "u115")
    )
    assert not policy.mount
    assert policy.route(run.file, "u115", run.pan, Path("/Movies/1"), "copy") == "115"
    assert not policy.route(run.file, "second", run.pan, Path("/Movies/1"), "copy")
    assert not policy.route(run.file, "first", run.pan, Path("/Movies2/1"), "copy")
    assert gate.Policy.read({"scope": "all", "mount": "/old"}).mount is None
    assert gate.Policy.read({"mount": "/old"}).remote is None
    with pytest.raises(ValueError):
        gate.Policy.read({"scope": {**scope, "target": "/bad/../path"}})


def test_digest_cache_concurrent_and_persistent(run, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    gate.digests.cache_clear()
    run.engine.data_path = lambda: run.source.parent
    version = gate.identity(run.source)
    with ThreadPoolExecutor(6) as pool:
        pairs = list(pool.map(lambda _: run.engine.hashes(run.source, version), range(12)))
    assert len(set(pairs)) == 1 and gate.digests.cache_info().misses == 1
    gate.digests.cache_clear()
    assert run.engine.hashes(run.source, version) == pairs[0]
    assert gate.digests.cache_info().misses == 0
    run.source.write_bytes(b"changed")
    with pytest.raises(gate.Review):
        run.engine.hashes(run.source, version)
    assert run.engine.hashes(run.source, gate.identity(run.source)) != pairs[0]
    assert gate.digests.cache_info().misses == 1


def test_only_safe_legacy_retry_can_migrate():
    scope = {"kind": "cd2", "storage": "cloud", "target": "/115open/媒体库", "source": "/q_media"}
    p = gate.Policy.read({"scope": scope})
    old = ["cd2", "cloud", "/q_media", "/115open/媒体库", "/媒体库", ""]
    reason = "CD2 未匹配已授权的 MP 115 存储实例"
    assert p.compatible_retry(old, "cloud", reason)
    assert not p.compatible_retry(old, "cloud", "已有回执")
    old[3] = "/115open/另一个目录"
    assert not p.compatible_retry(old, "cloud", reason)

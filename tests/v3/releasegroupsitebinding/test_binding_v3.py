"""Run in a separate process with the MoviePilot V3 backend on PYTHONPATH."""

import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

# Host modules must be loaded only after the isolated database is ready.

bootstrap = pytest.importorskip("app.testing.bootstrap")
bootstrap.prepare_v3_backend(Path(__file__).resolve().parents[3])

from app.adapters.web.plugin.routes import FastAPIDynamicRouteRegistry
from app.api.dependencies.auth import get_current_active_user
from app.chain.subscribe.policy import SubscribePolicyOwner
from app.db.models.site import Site
from app.db.models.subscribe import Subscribe
from app.db.oper.plugindata import PluginDataOper
from app.db.oper.subscribe import SubscribeOper
from app.db.oper.systemconfig import SystemConfigOper
from app.db.uow import run_sync_transaction
from app.plugins import releasegroupsitebinding as binding
from app.plugins.releasegroupsitebinding.subscriptions import same_owner, source_info
from app.runtime.event.binding import EventHandlerBinding
from app.schemas import event as schemas
from app.schemas.types import ChainEventType, SystemConfigKey
from app.sdk.events import eventmanager
from app.sdk.media import Context, TorrentInfo
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def plugin():
    def seed(db):
        for i, name in enumerate(["观众", "馒头", "其他"], 1):
            db.add(
                Site(
                    id=i,
                    name=name,
                    url=f"https://{i}.example.org",
                    domain=f"{i}.example.org",
                    is_active=True,
                )
            )
        for i in range(1, 5):
            db.add(
                Subscribe(
                    id=i,
                    name="示例",
                    type="电视剧",
                    season=1,
                    state="R",
                    media_source="themoviedb",
                    media_id=str(i),
                    sites=[],
                )
            )

    run_sync_transaction(seed)
    SystemConfigOper().set(SystemConfigKey.RssSites, [1, 2])
    # The lightweight host bootstrap omits unrelated chain services.
    chain = (
        "app.sdk.plugin.base.PluginChain"
        if binding._PluginBase.__module__.startswith("app.sdk.")
        else "app.plugins.PluginChian"
    )
    with patch(chain):
        instance = binding.ReleaseGroupSiteBinding()
    instance.init_plugin()
    eventmanager.register_handler_instance_resolver(
        "test_binding",
        lambda cls: EventHandlerBinding(instance, cls.__name__) if cls is type(instance) else None,
    )
    eventmanager.start()
    try:
        instance.action(
            {
                "op": "save",
                "revision": 0,
                "config": {
                    "enabled": True,
                    "autofill": True,
                    "groups": [
                        {
                            "id": "audiences",
                            "name": "观众官组",
                            "members": ["ADE", "ADWeb"],
                            "sites": [1, 2],
                            "enabled": True,
                        }
                    ],
                },
            }
        )
        yield instance
    finally:
        instance.stop_service()
        eventmanager.stop()
        eventmanager.unregister_handler_instance_resolver("test_binding")


def context(site, member="ADE"):
    return Context(torrent_info=TorrentInfo(site=site, title=f"Show.S01E01.1080p-{member}"))


def source(sid):
    return SubscribePolicyOwner.get_subscribe_source_keyword(SubscribeOper().get(sid))


def test_download_hooks(plugin):
    assert plugin.get_config()["enabled"]
    good, bad, other = context(1), context(3), context(3, "JADE")
    selection = schemas.ResourceSelectionEventData(contexts=[bad, good, other])
    result = eventmanager.send_event(ChainEventType.ResourceSelection, selection).event_data
    assert result.updated and result.updated_contexts == [good, other]
    for name in ("ResourceDownload", "ResourceSubmit"):
        if name == "ResourceSubmit" and not hasattr(ChainEventType, name):
            continue
        for ctx, expected in ((bad, True), (context(2), False)):
            data = getattr(schemas, name + "EventData")(context=ctx)
            result = eventmanager.send_event(getattr(ChainEventType, name), data).event_data
            assert result.cancel is expected


def test_fill_replay_and_undo(plugin):
    data = {"context": context(2), "source": source(1), "idempotency_key": "added-1"}
    plugin.downloaded(SimpleNamespace(event_data={**data, "task_action": "reused"}))
    assert SubscribeOper().get(1).sites == []
    plugin.downloaded(SimpleNamespace(event_data=schemas.DownloadAddedEventData(hash="mock", **data)))
    plugin.downloaded(SimpleNamespace(event_data=data))
    assert SubscribeOper().get(1).sites == [1, 2]
    view = json.loads(plugin.view().body)
    assert any(r["id"] == 1 and r["can_undo"] for r in view["filled"])
    assert sum(r.get("event_key") == "added-1" for r in view["history"]) == 1
    plugin.action({"op": "undo", "id": 1})
    assert SubscribeOper().get(1).sites == []
    assert not plugin.repo.fill(source_info(source(1)), [1, 2])[1]


def test_preserve_manual_changes(plugin):
    info = source_info(source(2))
    assert plugin.repo.fill(info, [1, 2])[1]
    run_sync_transaction(lambda db: SubscribeOper(db).update(2, {"sites": [3]}))
    with pytest.raises(ValueError, match="已改变"):
        plugin.repo.undo(2)
    assert SubscribeOper().get(2).sites == [3]


def test_wrong_identity_and_rollback(plugin):
    info = source_info(source(3))
    for change in ({"media_source": "douban"}, {"season": 2}, {"episode_group": "other"}):
        assert not plugin.repo.fill({**info, **change}, [1, 2])[1]
    with (
        patch.object(PluginDataOper, "save", side_effect=RuntimeError("journal")),
        pytest.raises(RuntimeError, match="journal"),
    ):
        plugin.repo.fill(info, [1, 2])
    assert SubscribeOper().get(3).sites == []
    assert plugin.get_data("fill:3") is None


def test_v2_journal(plugin):
    info = source_info(source(4))
    legacy = {"id": 4, "tmdbid": 4, "season": 1, "type": "电视剧"}
    assert same_owner(legacy, info)
    assert not same_owner(legacy, {**info, "media_source": "douban"})
    run_sync_transaction(lambda db: SubscribeOper(db).update(4, {"sites": [1, 2]}))
    plugin.save_data("fill:4", {"owner": legacy, "target": [1, 2], "original": None, "undone": False})
    plugin.repo.undo(4)
    assert SubscribeOper().get(4).sites is None


def test_dynamic_routes_and_selective_import(plugin):
    app = FastAPI()
    pid = type(plugin).__name__
    prefix = "/api/v1/plugin"
    opts = {}
    if "protected_routes" in inspect.signature(FastAPIDynamicRouteRegistry).parameters:
        opts["protected_routes"] = set()
    routes = FastAPIDynamicRouteRegistry(
        app=app,
        plugin_ids=lambda: [pid],
        plugin_apis=lambda name: [{**api, "path": "/" + name + api["path"]} for api in plugin.get_api()],
        verify_token=lambda: True,
        verify_apikey=lambda: False,
        prefix=prefix,
        log=logging.getLogger(__name__),
        **opts,
    )
    routes.update(pid, "add")
    user = SimpleNamespace(is_superuser=False)
    app.dependency_overrides[get_current_active_user] = lambda: user
    with TestClient(app, base_url=f"http://testserver{prefix}/{pid}/") as client:
        assert client.get("view").status_code == 403
        user.is_superuser = True
        assert client.get("view").json()["config"]["enabled"]
        with patch.object(binding.requests, "get", side_effect=binding.requests.ConnectionError):
            catalog = client.get("catalog").json()
        assert catalog["origin"] == "随包快照"
        response = client.post(
            "action",
            json={
                "op": "import",
                "revision": catalog["revision"],
                "stamp": catalog["stamp"],
                "ids": ["ubits"],
            },
        )
        assert response.status_code == 200 and len(response.json()["changes"]) == 1
        groups = client.get("view").json()["config"]["groups"]
        assert [group["name"] for group in groups] == ["观众官组", "UBits 官组"]
        assert groups[0]["sites"] == [1, 2] and not groups[1]["enabled"]

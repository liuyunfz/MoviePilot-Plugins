"""Offline release decisions, import workflow and transactional subscription writes."""

import json
import time
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from plugin_test_support import load_plugin
from sqlalchemy import JSON, Boolean, Column, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

registered = {}


def register(kind):
    def decorator(method):
        registered[kind] = method.__name__
        return method

    return decorator


mod = load_plugin(
    "releasegroupsitebinding",
    {
        "app.core.event": {
            "eventmanager": NS(
                register=register,
                enable_event_handler=lambda cls: None,
                disable_event_handler=lambda cls: None,
            )
        },
        "app.db.user_oper": {"get_current_active_superuser": lambda: True},
        "app.schemas.types": {
            "ChainEventType": NS(ResourceSelection="select", ResourceDownload="download"),
            "EventType": NS(DownloadAdded="added"),
        },
    },
)
Base = declarative_base()


class Site(Base):
    __tablename__ = "sites"
    id = Column(Integer, primary_key=True)
    name = Column(String)
    is_active = Column(Boolean)


class Sub(Base):
    __tablename__ = "subs"
    id = Column(Integer, primary_key=True)
    type = Column(String)
    season = Column(Integer)
    name = Column(String)
    date = Column(String)
    tmdbid = Column(Integer)
    state = Column(String)
    sites = Column(JSON)


class Data(Base):
    __tablename__ = "data"
    id = Column(Integer, primary_key=True)
    plugin_id = Column(String)
    key = Column(String)
    value = Column(JSON)


@pytest.fixture
def plugin(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as db:
        db.add_all([Site(id=i, name=n, is_active=True) for i, n in enumerate(["观众", "馒头", "C"], 1)])
        db.add(
            Sub(id=1, type="电视剧", season=1, name="测试", date="today", tmdbid=42, state="R", sites=[])
        )
    repo = mod.Repository(factory, (Site, Sub, Data), lambda: [1, 2, 3])
    monkeypatch.setattr(mod, "Repository", lambda: repo)
    instance = mod.ReleaseGroupSiteBinding()
    instance.init_plugin()
    yield instance
    instance.stop_service()
    engine.dispose()


def cfg(plugin, **changes):
    plugin.action(
        {"op": "save", "revision": plugin.cfg["revision"], "config": {**plugin.cfg, **changes}}
    )


def enabled(plugin):
    cfg(
        plugin,
        enabled=True,
        autofill=True,
        groups=[
            {
                "id": "aud",
                "name": "观众官组",
                "enabled": True,
                "members": ["ADE", "ADWeb"],
                "sites": [2, 1],
            }
        ],
    )


def candidate(site, team=None, title="Show.S01E02.1080p-ADE"):
    return NS(
        meta_info=NS(resource_team=team, season_episode="S01E02"),
        media_info=NS(title="Show", year="2026", poster_path="/poster.jpg"),
        torrent_info=NS(site=site, site_name=str(site), title=title),
    )


def source(**overrides):
    return "Subscribe|" + json.dumps({"id": 1, "season": 1, "type": "电视剧", "tmdbid": 42, **overrides})


def emit(plugin, kind, data):
    getattr(plugin, registered[kind])(NS(event_data=data))
    return data


@pytest.mark.parametrize(
    ("team", "title", "site", "blocked"),
    [
        ("ade", "random", 3, True),
        (None, "A.1080p-AdWeb.mkv", 3, True),
        (None, "A.1080p-JADE", 3, False),
        ("Other", "A-ADE", 3, False),
        (None, "[ADE] Show", 1, False),
        (None, "[ADE] Show", None, True),
        ("ADE", "", "2", False),
        (None, "ADE is in the synopsis", 3, False),
    ],
)
def test_rules(plugin, team, title, site, blocked):
    enabled(plugin)
    data = emit(plugin, "download", NS(cancel=False, context=candidate(site, team, title)))
    assert data.cancel is blocked


def test_joint_groups_and_site_disabling(plugin):
    enabled(plugin)
    cfg(
        plugin,
        groups=[
            *plugin.cfg["groups"],
            {"id": "b", "name": "B", "enabled": True, "members": ["B"], "sites": [2, 3]},
        ],
    )
    for site, outcome in ((1, True), (2, False), (3, True)):
        assert (
            emit(plugin, "download", NS(cancel=False, context=candidate(site, "ADE & B"))).cancel
            == outcome
        )
    with plugin.repo.factory.begin() as db:
        db.get(Site, 2).is_active = False
    assert emit(plugin, "download", NS(cancel=False, context=candidate(2, "ADE & B"))).cancel


def test_batch_composes_and_successful_download_fills_once(plugin):
    enabled(plugin)
    a, bad, good = candidate(1), candidate(3), candidate(2)
    data = emit(
        plugin, "select", NS(updated=True, contexts=[a, bad, good], updated_contexts=[bad, bad, good])
    )
    assert data.updated_contexts == [good]
    assert plugin.get_data("history")[0]["count"] == 2
    assert emit(plugin, "select", NS(updated=False, contexts=[bad])).updated_contexts == []
    existing = emit(plugin, "download", NS(cancel=True, context=good, source="先前插件"))
    assert existing.source == "先前插件"
    for origin in ("Manual", source(season=2), source(tmdbid=100)):
        emit(plugin, "added", {"context": good, "source": origin})
        assert not plugin.repo.filled()
    emit(plugin, "added", {"context": good, "source": source()})
    assert plugin.repo.filled()[0]["target"] == [1, 2]
    assert plugin.get_data("history")[0]["fill"] == "默认站点 → 观众、馒头"
    emit(plugin, "added", {"context": good, "source": source()})
    assert "已处理" in plugin.get_data("history")[0]["fill"]
    plugin.save_data("history", [])
    plugin.action({"op": "undo", "id": 1})
    assert not plugin.repo.filled()
    emit(plugin, "added", {"context": good, "source": source()})
    with plugin.repo.factory() as db:
        assert db.get(Sub, 1).sites == []


def test_undo_respects_concurrent_user_selection(plugin):
    enabled(plugin)
    emit(plugin, "added", {"context": candidate(1), "source": source()})
    with plugin.repo.factory.begin() as db:
        db.get(Sub, 1).sites = [3]
    assert not plugin.repo.filled()[0]["can_undo"]
    with pytest.raises(mod.HTTPException):
        plugin.action({"op": "undo", "id": 1})


def test_selective_import_and_conflict(plugin, monkeypatch):
    lib = mod.bundled_catalog()
    monkeypatch.setattr(
        mod.requests, "get", lambda *a, **kw: NS(raise_for_status=lambda: None, json=lambda: lib)
    )
    catalog = json.loads(plugin.library().body)
    assert len(catalog["rows"]) >= 3 and not plugin.cfg["groups"]
    request = {"op": "import", "revision": 0, "stamp": catalog["stamp"], "ids": ["audiences"]}
    assert len(plugin.action(request)["changes"]) == 1
    assert plugin.action(request)["changes"] == []
    with pytest.raises(mod.HTTPException) as stale:
        plugin.action({**request, "ids": ["ubits"]})
    assert stale.value.status_code == 409
    request["revision"] = 1
    assert not plugin.action(request)["changes"]
    assert len(plugin.cfg["groups"]) == 1
    local = deepcopy(plugin.cfg["groups"][0])
    local.update(name="个人名称", members=["ADWeb", "私有"], enabled=True, sites=[1])
    cfg(plugin, groups=[local])
    lib["groups"][0]["members"] = ["ADWeb", "ade", "New"]
    catalog = json.loads(plugin.library().body)
    assert catalog["rows"][0]["conflicts"] == ["ade"]
    request.update(revision=2, stamp=catalog["stamp"])
    with pytest.raises(mod.HTTPException):
        plugin.action(request)
    assert plugin.cfg["revision"] == 2
    request["choices"] = {"audiences": "local"}
    plugin.action(request)
    result = plugin.cfg["groups"][0]
    assert (
        result["members"] == ["ADWeb", "私有", "New"]
        and result["sites"] == [1]
        and result["name"] == "个人名称"
    )


def test_offline_and_validation(plugin, monkeypatch):
    def offline(*a, **kw):
        raise mod.requests.ConnectionError()

    monkeypatch.setattr(mod.requests, "get", offline)
    assert json.loads(plugin.library().body)["origin"] == "随包快照"
    assert json.loads(plugin.library().body)["origin"] == "缓存"
    enabled(plugin)
    old = deepcopy(plugin.cfg)
    with pytest.raises(mod.HTTPException):
        cfg(plugin, groups=[*old["groups"], {**old["groups"][0], "id": "new", "name": "冲突"}])
    assert plugin.cfg == old


def test_retention_and_preview(plugin):
    now = time.time()
    rows = [{"time": now - i} for i in range(101)] + [{"time": now - 8 * 86400}] * 2
    plugin.save_data("history", rows)
    assert plugin.action({"op": "clean_preview"}) == {"count": 3}
    assert len(plugin.get_data("history")) == 103
    plugin.cleanup()
    assert plugin.get_data("history") == rows[:100]


def test_site_lookup_failure_rejects_only_bound_groups(plugin, monkeypatch):
    enabled(plugin)

    def unavailable():
        raise RuntimeError("offline")

    monkeypatch.setattr(plugin.repo, "sites", unavailable)
    assert emit(plugin, "download", NS(cancel=False, context=candidate(2))).cancel
    assert not emit(plugin, "download", NS(cancel=False, context=candidate(2, "Else"))).cancel


def test_failed_recovery_record_rolls_back_subscription(plugin):
    from sqlalchemy import event

    def reject_insert(*args):
        raise RuntimeError("simulated journal failure")

    event.listen(Data, "before_insert", reject_insert)
    try:
        with pytest.raises(RuntimeError, match="journal"):
            plugin.repo.fill(json.loads(source().partition("|")[2]), [1, 2])
    finally:
        event.remove(Data, "before_insert", reject_insert)
    with plugin.repo.factory() as db:
        assert db.get(Sub, 1).sites == []
        assert db.query(Data).count() == 0


def test_filling_requires_entire_target_in_rss_and_active_sites(plugin):
    enabled(plugin)
    plugin.repo.rss = lambda: [2]
    emit(plugin, "added", {"context": candidate(2), "source": source()})
    assert "全局订阅站点" in plugin.get_data("history")[0]["fill"]
    plugin.repo.rss = lambda: [1, 2]
    with plugin.repo.factory.begin() as db:
        db.get(Site, 1).is_active = False
    emit(plugin, "added", {"context": candidate(2), "source": source()})
    assert not plugin.repo.filled()
    with plugin.repo.factory() as db:
        assert db.get(Sub, 1).sites == []

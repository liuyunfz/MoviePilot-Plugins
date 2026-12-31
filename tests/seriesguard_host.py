"""在独立的 MP 后端测试进程中运行。仅使用临时配置和 SQLite 数据库。"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock


def main():
    from app.testing.bootstrap import prepare_backend
    from version import APP_VERSION

    v3 = APP_VERSION.startswith("v3.")
    os.environ.pop("CONFIG_DIR", None)
    os.environ["DB_TYPE"] = "sqlite"
    prepare_backend()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / ("plugins.v3" if v3 else "plugins")))

    from app.chain.subscribe import SubscribeChain
    from app.db.models.subscribe import Subscribe
    from app.schemas.event import SubscribeCompletionCheckEventData
    from app.schemas.types import MediaType
    from seriesguard import CHECK, TZ, SeriesGuard, eventmanager

    fields = {
        "id": 321,
        "poster": "/active.jpg",
        "backdrop": "/wide.jpg",
        "type": MediaType.TV.value,
        "name": "周更剧",
        "state": "R",
        "media_source": "themoviedb",
        "media_id": "789",
        "date": "2026-01-01 12:12:00",
        "season": 1,
        "total_episode": 8,
        "manual_total_episode": 0,
        "best_version": 0,
        "username": "tester",
        "lack_episode": 0,
    }
    if v3:
        from app.application.chain.context import configure_chain_runtime_context_provider
        from app.application.configuration import configure_system_config
        from app.db.oper.systemconfig import SystemConfigOper

        configure_system_config(SystemConfigOper())
        from app.application.query import DataQueryService, configure_data_query_service
        from app.db.adapters.query import SqlAlchemyDataQueryAdapter
        from app.db.adapters.subscription import _project_subscription
        from app.db.session import SessionFactory
        from app.domain.context import MediaInfo
        from app.domain.meta.metabase import MetaBase
        from app.runtime.event.binding import EventHandlerBinding
        from app.startup.composition.subscription import sync_subscription_mutation_scope

        # 只需要同步订阅事务和事件总线，无需启动消息队列、媒体服务器或下载器。
        configure_chain_runtime_context_provider(
            lambda: Mock(
                event_manager=eventmanager,
                sync_subscription_mutation_scope=sync_subscription_mutation_scope,
            )
        )
        port = SqlAlchemyDataQueryAdapter(SessionFactory)
        configure_data_query_service(
            DataQueryService(subscriptions=port, histories=port, async_executor=None)
        )
        eventmanager.register_handler_instance_resolver(
            "seriesguard",
            lambda cls: EventHandlerBinding(plugin, "test") if cls is SeriesGuard else None,
        )
    else:
        from app.core.context import MediaInfo
        from app.core.meta.metabase import MetaBase
        from app.core.plugin import PluginManager
        from app.db import SessionFactory

        fields["tmdbid"] = 789
        PluginManager().plugins["SeriesGuard"] = SeriesGuard

    def load():
        instance = SeriesGuard()
        instance.init_plugin({"enabled": True})
        if not v3:
            PluginManager().running_plugins["SeriesGuard"] = instance
        return instance

    def check():
        data = SubscribeCompletionCheckEventData(subscribe=sub, mediainfo=media, meta=meta)
        result = eventmanager.send_event(CHECK, data)
        assert result and result.event_data is data
        return data.cancel

    with SessionFactory() as session, session.begin():
        session.add(Subscribe(**fields))
    with SessionFactory() as session:
        row = session.get(Subscribe, 321)
        sub = _project_subscription(row) if v3 else row

    plugin = load()
    media = MediaInfo(
        type=MediaType.TV, title="周更剧", status="Returning Series", seasons={1: list(range(1, 9))}
    )
    meta = MetaBase("周更剧 S01")
    meta.type = MediaType.TV
    chain = SubscribeChain()
    chain.finish_subscribe_or_not(subscribe=sub, mediainfo=media, meta=meta, force=True)
    watch = plugin.get_data("watch:321")
    assert watch["total"] == 8
    plugin = load()
    assert check() and plugin.get_data("watch:321") == watch
    assert "周更剧" in plugin.view().body.decode()
    assert watch["token"] in plugin.options().body.decode()
    assert json.loads(plugin.options().body)["items"][0]["poster"] == "/active.jpg"
    assert json.loads(plugin.view().body)["watches"][0]["backdrop"] == "/wide.jpg"
    with SessionFactory() as session:
        assert session.get(Subscribe, 321).total_episode == 8

    media.seasons[1].append(9)
    updated = chain._SubscribeChain__refresh_total_episode_before_completion(
        subscribe=sub, mediainfo=media
    )
    sub = updated or sub
    with SessionFactory() as session:
        active = session.get(Subscribe, 321)
        assert (active.total_episode, active.lack_episode) == (9, 1)
    chain.finish_subscribe_or_not(subscribe=sub, mediainfo=media, meta=meta, force=True)
    with SessionFactory() as session:
        active = session.get(Subscribe, 321)
        assert (active.total_episode, active.lack_episode) == (9, 0)
    assert plugin.get_data("watch:321")["total"] == 9
    assert plugin.get_data("watch:321")["since"] > watch["since"]
    media.status = "Ended"
    assert not check()
    plugin.init_plugin({"enabled": True, "pinned": [watch["token"]]})
    assert check()
    plugin.init_plugin({"enabled": True, "excluded": [watch["token"]]})
    assert not check()
    from threading import Event
    from unittest.mock import patch

    from app.db.models.subscribehistory import SubscribeHistory
    from apscheduler.schedulers.background import BackgroundScheduler

    plugin.init_plugin({"enabled": True})
    (service,) = plugin.get_service()
    scheduler = BackgroundScheduler()
    scheduler.add_job(service["func"], service["trigger"], **service["kwargs"])
    routes = plugin.get_api()
    assert {r["path"] for r in routes} == {"/view", "/options", "/restore", "/scan", "/progress"}
    assert all(
        r["auth"] == "bear"
        and r["dependencies"][0].dependency.__name__ == "get_current_active_superuser"
        for r in routes
    )
    if v3:
        from app.db.adapters.subscription import TransactionalSubscriptionRepository
        from app.db.session import async_session_scope

        plugin.chain.subscription_repository = TransactionalSubscriptionRepository(
            sync_session=SessionFactory, async_session=async_session_scope
        )
    with SessionFactory() as session, session.begin():
        for idx in (321, 322, 323):
            options = {
                "name": f"周更剧 {idx}",
                "type": MediaType.TV.value,
                "media_source": "themoviedb",
                "media_id": str(idx + 468),
                "year": "2026",
                "season": 1,
                "total_episode": 8,
                "start_episode": 1,
                "username": "tester",
                "sites": [3],
                "date": "2026-01-01 12:00:00",
                "filter_groups": ["A"],
                "save_path": "/media/tv",
                "poster": "/historical.jpg",
                "backdrop": "/historical-wide.jpg",
                "include": "1080",
                "search_imdbid": 1,
                "id": idx,
            }
            if hasattr(SubscribeHistory, "owner_identity"):
                options["owner_identity"] = "a" * 32
            elif not v3:
                options["tmdbid"] = idx + 468
            session.add(SubscribeHistory(**options))

        # 周更节目反复完成，当前分季仍停在第 18 集，另有 40 集特别篇。
        for offset, (days, count) in enumerate([(35, 10), (25, 12), (21, 14), (7, 18)]):
            extra = {} if v3 else {"tmdbid": 800}
            session.add(
                SubscribeHistory(
                    id=400 + offset,
                    name="周更节目",
                    year="2026",
                    type=MediaType.TV.value,
                    media_source="themoviedb",
                    media_id="800",
                    season=1,
                    total_episode=count,
                    start_episode=0,
                    date=(datetime.now(TZ) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"),
                    username="tester",
                    **extra,
                )
            )

    def recognize(**kwargs):
        key = kwargs["media_id" if v3 else "mediaid"]
        assert kwargs["cache"] is False and kwargs["meta"].begin_season == 1
        info = MediaInfo(
            type=MediaType.TV,
            title="周更剧 " + str(int(key) - 468),
            year="2026",
            seasons={1: list(range(1, 11))},
        )
        if str(key) == "800":
            info.title = "周更节目"
            info.status = "Returning Series"
            info.seasons = {0: list(range(1, 41)), 1: list(range(1, 19))}
        info.poster_path = "https://example.org/original/new.jpg"
        info.media_id = key
        if v3:
            from app.schemas.types import MediaSource

            info.media_source = MediaSource.TMDB
        else:
            info.source = "themoviedb"
            info.tmdb_id = int(key)
        return info

    def wait_for_job():
        for _ in range(400):
            if not plugin._progress:
                assert not plugin._error, plugin._error
                return
            Event().wait(0.03)
        raise AssertionError("任务超时")

    with patch.object(plugin.chain, "recognize_media", side_effect=recognize):
        service["func"]()
        wait_for_job()
        snapshot = json.loads(plugin.view().body)["scan"]
        assert all("stamp" not in r for r in snapshot["rows"])
        assert all(r["poster"] == "https://example.org/w500/new.jpg" for r in snapshot["rows"])
        # 升级旧版快照时从本地历史补图，不改变扫描版本、恢复校验字段和保存的结果。
        old = plugin.get_data("scan")
        for r in old["rows"]:
            r.pop("poster")
            r.pop("backdrop")
        plugin.save_data("scan", old)
        legacy = json.loads(plugin.view().body)["scan"]
        assert next(r for r in legacy["rows"] if r["id"] == 322)["poster"] == "/historical.jpg"
        assert plugin.get_data("scan") == old
        plugin.scan_now()
        wait_for_job()
        snapshot = json.loads(plugin.view().body)["scan"]
        assert sorted(r["id"] for r in snapshot["rows"]) == [322, 323, 403], snapshot
        with SessionFactory() as session:
            assert session.query(Subscribe).count() == 1
        plugin.restore({"revision": snapshot["revision"], "ids": [322]})
        wait_for_job()
        report = json.loads(plugin.view().body)["report"]
        assert report["rows"][0]["status"] == "已恢复", report
        assert report["rows"][0]["poster"] == "https://example.org/w500/new.jpg"
        legacy_report = plugin.get_data("report")
        previous = legacy_report["rows"][0]
        previous.update(poster=None, backdrop=None)
        previous.pop("source")
        previous.pop("media_id")
        plugin.save_data("report", legacy_report)
        (display,) = json.loads(plugin.view().body)["report"]["rows"]
        assert (display["poster"], display["backdrop"]) == ("/historical.jpg", "/historical-wide.jpg")
        assert plugin.get_data("report") == legacy_report
        with SessionFactory() as session:
            assert session.query(SubscribeHistory).count() == 7
            assert session.query(Subscribe).count() == 2
            restored = session.query(Subscribe).filter(Subscribe.media_id == "790").one()
            assert (restored.start_episode, restored.total_episode, restored.lack_episode) == (9, 10, 2)
            assert restored.username == "tester" and restored.sites == [3] and restored.include == "1080"
            assert restored.save_path == "/media/tv" and restored.filter_groups == ["A"]
            assert not restored.manual_total_episode and restored.state == "N"
            if hasattr(SubscribeHistory, "owner_identity"):
                assert restored.owner_identity == "a" * 32
        (waiting,) = [r for r in snapshot["rows"] if r["waiting"]]
        assert waiting["id"] == 403 and waiting["current"] == waiting["old"] == 18
        assert "12、14、18" in waiting["reason"]
        plugin.restore({"revision": snapshot["revision"], "ids": [403], "waiting": True})
        wait_for_job()
        assert plugin.get_data("report")["rows"][0]["status"] == "已恢复", plugin.get_data("report")
        with SessionFactory() as session:
            row = session.query(Subscribe).filter(Subscribe.media_id == "800").one()
            assert (row.state, row.start_episode, row.total_episode, row.lack_episode) == (
                "R",
                19,
                18,
                0,
            )
            assert not row.manual_total_episode
            sub = _project_subscription(row) if v3 else row
        meta.begin_season = 1
        media = recognize(cache=False, meta=meta, **({"media_id": "800"} if v3 else {"mediaid": "800"}))
        chain.finish_subscribe_or_not(subscribe=sub, mediainfo=media, meta=meta, force=True)
        assert plugin.get_data(f"watch:{sub.id}")["total"] == 18
        plugin = load()
        assert check()
        # 只模拟媒体库返回值，缺集计算、刷新事件和写回均使用宿主实现。
        from app.chain.download import DownloadChain

        if v3:
            from app.schemas.media import build_media_key
        else:
            from app.utils.media import build_media_key

        key = build_media_key("themoviedb", "800")
        lookup = "_media_exists_with_server_cache" if v3 else "media_exists"
        library = Mock(seasons={1: list(range(1, 19))})
        with patch.object(DownloadChain, lookup, return_value=library):
            exists, missing = chain.check_and_handle_existing_media(
                subscribe=sub, meta=meta, mediainfo=media, mediakey=key
            )
            assert not exists and sorted(missing[key][1].episodes) == [19, 20], (exists, missing)
            with SessionFactory() as session:
                row = session.get(Subscribe, sub.id)
                assert (row.total_episode, row.lack_episode, row.manual_total_episode) == (20, 2, 0)
                sub = _project_subscription(row) if v3 else row
            assert any(w["target"] == 20 for w in json.loads(plugin.view().body)["watches"])
            library.seasons[1].append(19)
            if v3:
                from app.chain.subscribe.metadata import prepare_search_target

                target = prepare_search_target(
                    chain, sub, Mock(recognize_media=lambda **kw: media), lambda: None
                )
                assert target
                missing = target.missing
            else:
                from app.chain.search import SearchChain

                with (
                    patch("app.chain.subscribe.datetime", wraps=datetime) as clock,
                    patch.object(chain, "recognize_media", return_value=media),
                    patch.object(SearchChain, "process", return_value=[]) as search,
                ):
                    clock.now.return_value = datetime.fromisoformat(sub.date) + timedelta(minutes=5)
                    chain.search(sid=sub.id)
                    search.assert_called_once()
                    missing = search.call_args.kwargs["no_exists"]
            assert missing[key][1].episodes == [20], missing
            assert len(media.seasons[1]) == 18
            with SessionFactory() as session:
                row = session.get(Subscribe, sub.id)
                assert row.lack_episode == 1
                sub = _project_subscription(row) if v3 else row
            # 关闭预留后交给 MP 回落，已入库第 19 集不能丢失。
            plugin.init_plugin({"enabled": True, "ahead": False})
            updated = chain._SubscribeChain__refresh_total_episode_before_completion(
                subscribe=sub, mediainfo=media, meta=meta, mediakey=key
            )
            sub = updated or sub
            assert sub.total_episode == 19, sub.total_episode
            plugin.init_plugin({"enabled": True})
        media.seasons[1].extend([19, 20])
        chain._SubscribeChain__refresh_total_episode_before_completion(subscribe=sub, mediainfo=media)
        with SessionFactory() as session:
            row = session.get(Subscribe, sub.id)
            assert (row.start_episode, row.total_episode, row.lack_episode) == (19, 20, 1)
            assert session.query(SubscribeHistory).count() == 7
        with patch.object(plugin.chain, "recognize_media", side_effect=recognize):
            plugin.scan_now()
            wait_for_job()
        assert [r["id"] for r in plugin.get_data("scan")["rows"]] == [323]
    plugin.stop_service()
    print(f"SeriesGuard {APP_VERSION} 验证通过")


if __name__ == "__main__":
    main()

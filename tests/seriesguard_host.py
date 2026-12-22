"""在独立的 MP 后端测试进程中运行。仅使用临时配置和 SQLite 数据库。"""

import json
import os
import sys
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
    from seriesguard import CHECK, SeriesGuard, eventmanager

    fields = {
        "id": 321,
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
    assert "周更剧" in json.dumps(plugin.get_page(), ensure_ascii=False)
    assert watch["token"] in json.dumps(plugin.get_form())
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
    print(f"SeriesGuard {APP_VERSION} 验证通过")


if __name__ == "__main__":
    main()

"""回归测试仅模拟 MP 的插件存储和事件投递，时间由测试控制。"""

import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from plugin_test_support import load_plugin

DAY = 86400


def load(supported=True):
    listeners = {}

    def register(events):
        def decorate(handler):
            for event in events:
                listeners[event] = handler
            return handler

        return decorate

    mod = load_plugin(
        "seriesguard",
        {
            "app.core.event": {"eventmanager": NS(register=register)},
            "app.db.subscribe_oper": {"SubscribeOper": object},
            "app.schemas.types": {
                "ChainEventType": NS(SubscribeCompletionCheck="check") if supported else NS(),
                "EventType": NS(SubscribeComplete="done", SubscribeDeleted="delete"),
                "MediaType": NS(TV=NS(value="电视剧")),
            },
        },
    )
    return mod, listeners


mod, events = load()


def series(**kwargs):
    return NS(
        **{
            "type": "电视剧",
            "id": 42,
            "name": "周更剧",
            "tmdbid": 345,
            "season": 1,
            "total_episode": 8,
            "date": "2026-01-01",
            "manual_total_episode": 0,
            "best_version": 0,
            "state": "R",
            "note": [1, 2, 3],
            **kwargs,
        }
    )


@pytest.fixture
def plugin(monkeypatch):
    clock = NS(now=datetime(2026, 1, 1, 12, tzinfo=mod.TZ).timestamp())
    monkeypatch.setattr(mod, "time", NS(time=lambda: clock.now))
    p = mod.SeriesGuard()
    p.clock = clock
    p.init_plugin({"enabled": True})
    return p


def check(p, sub=None, media=None, cancel=False):
    sub = sub or series()
    before = deepcopy(sub)
    data = NS(subscribe=sub, mediainfo=media, cancel=cancel, source="other", reason="既有决定")
    events["check"](p, NS(event_data=data))
    assert sub == before
    if not cancel and data.cancel:
        assert data.source == p.plugin_name and "失败" not in data.reason
    else:
        assert (data.source, data.reason) == ("other", "既有决定")
    return data.cancel


def test_weekly_release_restart_and_expiry(plugin):
    p = plugin
    media = NS(status="Returning Series", seasons={1: list(range(1, 9))})
    assert check(p, media=media)
    first = deepcopy(p.data)
    p.clock.now += 6 * DAY
    p.stop_service()
    assert not check(p)
    p.init_plugin({"enabled": True})
    assert check(p) and p.data == first
    p.clock.now += DAY
    sub = series(total_episode=9)
    assert check(p, sub)
    assert p.data["watch:42"]["since"] == p.clock.now
    p.clock.now += 21 * DAY - 1
    assert check(p, sub)
    p.clock.now += 1
    assert not check(p, sub)
    assert not check(p, sub)
    assert check(p, series(total_episode=9, date="2026-02-01"))


@pytest.mark.parametrize(
    "override",
    [
        {"type": "电影"},
        {"type": "音乐"},
        {"season": 0},
        {"season": None},
        {"manual_total_episode": 1},
        {"best_version": True},
        {"id": None},
    ],
)
def test_outside_scope(plugin, override):
    sub = series(**override)
    plugin.init_plugin({"enabled": True, "pinned": [mod.identity(sub)]})
    assert not check(plugin, sub)
    assert not plugin.data


@pytest.mark.parametrize(
    "media",
    [
        NS(status="Ended"),
        NS(status="Canceled"),
        NS(status="FINISHED"),
        NS(tmdb_info={"status": "已完结"}),
        NS(
            tmdb_info={
                "last_episode_to_air": {
                    "season_number": 1,
                    "episode_number": 8,
                    "episode_type": "finale",
                }
            }
        ),
        NS(last_episode_to_air=NS(season_number=2, episode_number=1)),
        NS(season_info=[{"season_number": 2, "air_date": "2025-12-01"}]),
    ],
)
def test_completed_or_earlier_season(plugin, media):
    assert check(plugin)
    assert not check(plugin, media=media)


def test_future_season_and_custom_group(plugin):
    media = NS(season_info=[{"season_number": 2, "air_date": "2026-09-08"}])
    assert check(plugin, media=media)
    media.last_episode_to_air = {"season_number": 2}
    assert check(plugin, series(episode_group="custom"), media)


def test_long_break_missing_preview_and_new_total(plugin):
    p = plugin
    next_ep = {"season_number": 1, "episode_number": 9, "air_date": "2026-03-01"}
    assert check(p, media=NS(status="Ended", next_episode_to_air=next_ep))
    p.clock.now += 55 * DAY
    assert check(p)
    assert check(p, series(total_episode=9))
    assert "resume" not in p.data["watch:42"]
    p.clock.now += 22 * DAY
    assert not check(p, series(total_episode=9))
    assert check(p, series(total_episode=9), NS(status="Ended", seasons={"1": list(range(1, 11))}))


def test_only_pinned_exclusion_and_prior_veto(plugin):
    p = plugin
    sub = series()
    token = mod.identity(sub)
    p.init_plugin({"enabled": True, "auto": False, "pinned": [token]})
    assert check(p, sub, cancel=True)
    assert not p.data
    assert not check(p, series(season=2))
    assert not check(p, series(tmdbid=678))
    assert check(p, sub, NS(status="Ended"))
    p.clock.now += 365 * DAY
    assert check(p, sub)
    p.init_plugin({"enabled": True, "pinned": [token], "excluded": [token]})
    assert not check(p, sub)


def test_form_page_cleanup_and_id_reuse(plugin, monkeypatch):
    p, sub = plugin, series()
    monkeypatch.setattr(mod, "subscriptions", lambda: [sub, series(id=99, type="电影")])
    form, defaults = p.get_form()
    assert defaults == {"enabled": False, "auto": True, "days": 21, "pinned": [], "excluded": []}
    assert mod.identity(sub) in json.dumps(form) and "#99" not in json.dumps(form)
    p.init_plugin({"enabled": True, "days": "14"})
    assert check(p)
    assert p.data["watch:42"]["deadline"] == p.clock.now + 14 * DAY
    read = p.get_data
    p.get_data = lambda key=None: read(key) if key else [NS(key=k, value=v) for k, v in p.data.items()]
    p.del_data = p.data.pop
    assert "追平 8 集" in json.dumps(p.get_page(), ensure_ascii=False)
    events["delete"](p, NS(event_data={"subscribe_id": 42, "subscribe_info": vars(series(date="old"))}))
    assert p.data
    events["done"](p, NS(event_data=NS(subscribe_id=42, subscribe_info=vars(sub))))
    assert not p.data


def test_storage_error_vetoes_current_attempt(plugin):
    plugin.save_data = Mock(side_effect=RuntimeError("DB unavailable"))
    data = NS(subscribe=series(), mediainfo=None, cancel=False)
    plugin.check_completion(NS(event_data=data))
    assert data.cancel and "重试" in data.reason


def test_unsupported_backend_can_load():
    older, registered = load(False)
    p = older.SeriesGuard()
    p.init_plugin({"enabled": True})
    assert "check" not in registered and not p.get_state()
    assert "SubscribeCompletionCheck" in str(p.get_form())


def test_both_packages_use_same_policy():
    root = Path(__file__).resolve().parents[1]
    assert (root / "plugins/seriesguard/guard.py").read_bytes() == (
        root / "plugins.v3/seriesguard/guard.py"
    ).read_bytes()

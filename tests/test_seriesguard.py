"""回归测试模拟 MP 的插件存储、事件投递与媒体识别，时间由测试控制。"""

import json
from copy import deepcopy
from datetime import datetime, timedelta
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
                "ChainEventType": NS(
                    SubscribeCompletionCheck="check", SubscribeEpisodesRefresh="refresh"
                )
                if supported
                else NS(),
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
            "year": "2026",
            "username": "tester",
            "episode_group": None,
            "start_episode": 1,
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
    _, defaults = p.get_form()
    form = json.loads(p.options().body)
    assert defaults == {
        "enabled": False,
        "auto": True,
        "ahead": True,
        "days": 21,
        "pinned": [],
        "excluded": [],
        "daily": True,
        "scope": 0,
    }
    assert mod.identity(sub) in json.dumps(form) and "#99" not in json.dumps(form)
    p.init_plugin({"enabled": True, "days": "14"})
    assert check(p)
    assert p.data["watch:42"]["deadline"] == p.clock.now + 14 * DAY
    read = p.get_data
    p.get_data = lambda key=None: read(key) if key else [NS(key=k, value=v) for k, v in p.data.items()]
    p.del_data = p.data.pop
    assert json.loads(p.view().body)["watches"][0]["total"] == 8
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
    assert "SubscribeCompletionCheck" in p.options().body.decode()


def test_both_packages_use_same_policy():
    root = Path(__file__).resolve().parents[1]
    for file in ("guard.py", "recovery.py", "ahead.py"):
        assert (root / "plugins/seriesguard" / file).read_bytes() == (
            root / "plugins.v3/seriesguard" / file
        ).read_bytes()


def media_for(row, count=10, **kwargs):
    return NS(
        **{
            "type": mod.MediaType.TV,
            "tmdbid": row.tmdbid,
            "episode_group": row.episode_group,
            "seasons": {row.season: list(range(1, count + 1))},
            **kwargs,
        }
    )


@pytest.fixture
def store():
    s = mod.recovery.HistoryStore(None)
    s.records = Mock(return_value=[series()])
    s.active = Mock(return_value=[])
    s.identity = lambda row: ("themoviedb", str(row.tmdbid) if row.tmdbid else None)
    s.recognize = Mock(side_effect=media_for)
    s.add = Mock(return_value=(123, "新增订阅成功"))
    s.stopped = Mock()
    s.stopped.is_set.return_value = False
    s.stopped.wait.return_value = False
    return s


def scan(store, days=0):
    return mod.recovery.scan(store, days, mod.TZ, store.stopped, Mock(), mod.logger)


def test_scan_keeps_latest_and_skips_existing_or_invalid_targets(store):
    store.records.return_value = [
        series(id=1, total_episode=10),
        series(id=2, total_episode=6),
        series(id=3, season=2),
        series(id=4, tmdbid=444),
        series(id=5, tmdbid=555, best_version=1),
        series(id=6, tmdbid=555),
        series(id=7, season=0),
        series(id=8, tmdbid=None),
        series(id=9, tmdbid=777, manual_total_episode=1),
        series(id=10, tmdbid=888, total_episode=0),
        series(id=11, tmdbid=999, start_episode=10),
    ]
    store.active.return_value = [series(tmdbid=444, username="other", state="P")]
    snapshot = scan(store, 90)
    assert snapshot["days"] == 90 and store.records.call_args.args[0]
    assert snapshot["checked"] == 2 and snapshot["failed"] == 0
    assert [r["id"] for r in snapshot["rows"]] == [3]
    assert store.recognize.call_count == 2
    store.add.assert_not_called()


def test_scan_requires_same_media_group_season_and_contiguous_episodes(store):
    rows = [series(id=i, tmdbid=i) for i in range(1, 8)]
    store.records.return_value = rows
    store.recognize.side_effect = [
        media_for(rows[0], tmdbid=123),
        media_for(rows[1], episode_group="alternate"),
        media_for(rows[2], seasons={2: list(range(1, 21))}),
        media_for(rows[3], seasons={1: [1, 2, 3, 4, 5, 6, 7, 8, 12]}),
        RuntimeError(),
        media_for(rows[5], count=8, status="Returning Series"),
        media_for(rows[6], count=11, status="Ended"),
    ]
    snapshot = scan(store)
    assert snapshot["failed"] == 5
    assert [(r["id"], r["old"], r["current"]) for r in snapshot["rows"]] == [(7, 8, 11)]
    store.add.assert_not_called()


@pytest.mark.parametrize("ids", [None, [], [1, 1], [True], ["1"], [1, 1234]])
def test_selection_rejects_invalid_requests(plugin, ids):
    plugin.data["scan"] = {"revision": "latest", "rows": [{"id": 1}]}
    with pytest.raises(mod.HTTPException) as error:
        plugin.restore({"revision": "latest", "ids": ids})
    assert error.value.status_code == 409 and not plugin._progress


def test_reject_stale_busy_or_disabled(plugin, store):
    snapshot = plugin.data["scan"] = scan(store)
    with pytest.raises(mod.HTTPException):
        plugin.restore({"revision": "old", "ids": [42]})
    plugin._progress = {"action": "扫描"}
    with pytest.raises(mod.HTTPException):
        plugin.restore({"revision": snapshot["revision"], "ids": [42]})
    plugin.init_plugin({"enabled": True, "daily": False})
    assert not plugin.get_service()
    plugin.stop_service()
    with pytest.raises(mod.HTTPException):
        plugin.scan_now()


def test_restore_batch_rechecks_before_writing_and_isolates_failures(plugin, store):
    rows = [series(id=i, tmdbid=i, sites=[5], save_path="/media", include="1080") for i in range(1, 8)]
    store.records.return_value = rows
    snapshot = plugin.data["scan"] = scan(store)
    assert "/media" not in json.dumps(snapshot)
    rows[0].include = "4K"
    store.active.return_value = [series(tmdbid=2)]

    def lookup(row):
        if row.id == 3:
            return media_for(row, count=11)
        if row.id == 4:
            raise TimeoutError()
        if row.id == 5:
            store.active.return_value.append(series(tmdbid=5))
        return media_for(row)

    store.recognize.side_effect = lookup
    chosen = mod.recovery.selection(
        snapshot, {"revision": snapshot["revision"], "ids": [1, 2, 3, 4, 5, 6]}
    )
    plugin._store = lambda: store
    plugin._run_job(chosen, plugin._stopped, 0)
    assert [r["status"] for r in plugin.data["report"]["rows"]] == [
        "跳过",
        "跳过",
        "跳过",
        "失败",
        "跳过",
        "已恢复",
    ]
    assert [r["id"] for r in plugin.data["scan"]["rows"]] == [4, 7]
    store.add.assert_called_once()
    row, _, options = store.add.call_args.args
    assert row.id == 6 and row.total_episode == 8
    assert (
        options["start_episode"] == 9 and options["total_episode"] == 10 and options["lack_episode"] == 2
    )
    assert options["sites"] == [5] and options["save_path"] == "/media" and options["include"] == "1080"
    assert options["username"] == "tester" and options["manual_total_episode"] == 0
    assert "id" not in options and "note" not in options


def test_stop_discards_incomplete_scan_and_prevents_pending_write(store):
    candidate = scan(store)["rows"][0]
    store.stopped.wait.return_value = True
    assert scan(store) is None
    store.stopped.is_set.return_value = True
    status, _ = store.restore(candidate, store.records.return_value[0], store.stopped)
    assert status == "跳过"
    store.add.assert_not_called()


def recent_rows(counts=(18, 14, 12), ages=(7, 21, 25), **kw):
    today = datetime.now(mod.TZ).date()
    return [
        series(
            id=i,
            date=(today - timedelta(days=d)).isoformat() + " 12:00:00",
            total_episode=n,
            start_episode=0,
            **kw,
        )
        for i, (n, d) in enumerate(zip(counts, ages), 1)
    ]


def ongoing(row, **kw):
    return media_for(row, row.total_episode, **{"status": "Returning Series", **kw})


def test_repeated_completions_and_upgrade(plugin, store):
    plugin.data["scan"] = {"days": 0, "rows": []}
    assert "next_run_time" in plugin.get_service()[0]["kwargs"]
    store.records.return_value = recent_rows()
    store.recognize.side_effect = ongoing
    snapshot = scan(store, 30)
    assert snapshot["checked"] == snapshot["matched"] == store.recognize.call_count == 1
    (candidate,) = snapshot["rows"]
    assert candidate["waiting"] and "12、14、18" in candidate["reason"]
    assert candidate["old"] == candidate["current"] == 18
    assert store.add.call_count == 0
    plugin.init_plugin({"enabled": True, "scope": 30})
    plugin.data["scan"] = snapshot
    assert "next_run_time" not in plugin.get_service()[0]["kwargs"]
    body = {"ids": [candidate["id"]], "revision": snapshot["revision"]}
    with pytest.raises(ValueError):
        mod.recovery.selection(snapshot, body)
    assert mod.recovery.selection(snapshot, dict(body, waiting=True)) == [candidate]
    snapshot["rows"].append({"id": 777, "waiting": False})
    with pytest.raises(ValueError):
        mod.recovery.selection(snapshot, dict(body, ids=[1, 777], waiting=True))


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "Ended"},
        {"status": "Canceled"},
        {"status": ""},
        {"last_episode_to_air": {"season_number": 1, "episode_number": 18, "episode_type": "finale"}},
        {"last_episode_to_air": {"season_number": 2, "episode_number": 1}},
        {"season_info": [{"season_number": 2, "air_date": "2021-01-01"}]},
        {"next_episode_to_air": {"season_number": 2, "episode_number": 1}},
        {"seasons": {1: list(range(1, 18))}},
    ],
)
def test_no_waiting_with_conflicting_or_insufficient_data(store, changes):
    store.records.return_value = recent_rows()
    store.recognize.side_effect = lambda row: ongoing(row, **changes)
    snapshot = scan(store)
    assert not snapshot["rows"] and not snapshot["failed"]


@pytest.mark.parametrize(
    "counts,ages,extra",
    [
        ((18, 14), (7, 21), {}),
        ((18, 14, 14), (7, 21, 25), {}),
        ((18, 12, 14), (7, 21, 25), {}),
        ((18, 14, 12), (7, 21, 21), {}),
        ((18, 14, 12), (15, 21, 25), {}),
        ((18, 14, 12), (7, 21, 31), {}),
        ((18, 14, 12), (7, 21, 25), {"username": "someone_else"}),
        ((18, 14, 12), (7, 21, 25), {"owner_identity": "another_identity"}),
        ((18, 14, 12), (7, 21, 25), {"best_version": 1}),
        ((18, 14, 12), (7, 21, 25), {"manual_total_episode": 1}),
        ((18, 14, 12), (7, 21, 25), {"season": 2}),
        ((18, 14, 12), (7, 21, 25), {"episode_group": "other"}),
    ],
)
def test_no_waiting_without_recent_same_owner_growth(store, counts, ages, extra):
    rows = recent_rows(counts, ages)
    vars(rows[-1]).update(extra)
    store.records.return_value = rows
    store.recognize.side_effect = ongoing
    assert not scan(store)["rows"]


def test_next_episode_preview_and_live_recheck(store):
    row = store.records.return_value[0]
    preview = {"season_number": 1, "episode_number": 9, "air_date": "2099-01-01"}
    store.recognize.side_effect = lambda r: ongoing(
        r, status="", tmdb_info={"next_episode_to_air": preview}
    )
    (candidate,) = scan(store)["rows"]
    assert candidate["waiting"] and "预告" in candidate["reason"]
    for lookup in [ongoing, media_for]:
        store.recognize.side_effect = lookup
        assert store.restore(candidate, row, store.stopped)[0] == "跳过"
    store.add.assert_not_called()


def test_refresh_waiting_evidence_and_expired_wait(store):
    rows = recent_rows(ages=(14, 21, 29))
    store.records.return_value = rows
    store.recognize.side_effect = ongoing
    (candidate,) = scan(store)["rows"]
    rows.pop()
    assert store.restore(candidate, rows[0], store.stopped)[0] == "跳过"
    store.add.assert_not_called()
    rows[0].start_episode = 19
    assert not scan(store)["rows"]
    store.recognize.side_effect = lambda r: media_for(r, count=20, status="Ended")
    (candidate,) = scan(store)["rows"]
    assert not candidate["waiting"] and candidate["current"] == 20


def test_media_artwork_fallback_and_restore_report(store):
    row = store.records.return_value[0]
    row.poster = "https://example.org/old.jpg"
    row.backdrop = "/cached/wide.jpg"
    before = store.stamp(row)
    media = media_for(
        row,
        get_poster_image=lambda: "https://example.org/current.jpg",
        get_backdrop_image=Mock(side_effect=RuntimeError("no image")),
    )
    store.recognize.side_effect = lambda r: media
    result = scan(store)
    assert result["failed"] == 0
    (item,) = result["rows"]
    assert item["poster"] == "https://example.org/current.jpg"
    assert item["backdrop"] == row.backdrop
    row.poster = "/recent.jpg"
    assert store.stamp(row) == before
    (report,) = mod.recovery.restore_batch(store, [item], store.stopped, Mock(), mod.logger)
    assert report["status"] == "已恢复"
    assert report["poster"] == item["poster"] and report["year"] == row.year
    assert "poster" not in store.add.call_args.args[2]
    assert mod.recovery.artwork(row, NS(poster_path="file:///local"))["poster"] == row.poster
    assert mod.recovery.artwork(series()) == {"poster": None, "backdrop": None}


def test_legacy_artwork_rejects_reused_history_ids():
    store = Mock()
    store.old_artwork.return_value = {
        3: ("剧集", 1, "themoviedb", "345", {"poster": "/test.jpg", "backdrop": None})
    }
    base = {"id": 3, "name": "剧集", "season": 1}
    rows = [
        base.copy(),
        dict(base, season=2),
        dict(base, name="其他"),
        dict(base, source="themoviedb", media_id="123"),
    ]
    mod.recovery.fill_old_artwork(store, rows)
    store.old_artwork.assert_called_once_with([3])
    assert rows[0]["poster"] == "/test.jpg"
    assert all("poster" not in item for item in rows[1:])


@pytest.mark.parametrize("existing", [None, "", "/keep.jpg"])
def test_report_fills_empty_images_without_changing_saved_data(plugin, store, existing):
    plugin.stop_service()
    plugin._store = lambda: store
    store.old_artwork = Mock(
        return_value={
            42: ("周更剧", 1, "themoviedb", "345", {"poster": "/history.jpg", "backdrop": "/wide.jpg"})
        }
    )
    row = {
        "id": 42,
        "name": "周更剧",
        "season": 1,
        "status": "已恢复",
        "poster": existing,
        "backdrop": None,
    }
    plugin.data["report"] = {"rows": [row]}
    original = deepcopy(plugin.data)
    (result,) = json.loads(plugin.view().body)["report"]["rows"]
    assert result["poster"] == (existing or "/history.jpg")
    assert result["backdrop"] == "/wide.jpg"
    assert plugin.data == original
    store.recognize.assert_not_called()
    store.add.assert_not_called()


def test_restore_from_pre_card_snapshot_keeps_artwork(store):
    row = store.records.return_value[0]
    row.backdrop = "/history-wide.jpg"
    (old,) = scan(store)["rows"]
    old.pop("poster")
    old.pop("backdrop")
    original = deepcopy(old)
    store.recognize.side_effect = lambda r: media_for(r, poster_path="/fresh.jpg")
    (report,) = mod.recovery.restore_batch(store, [old], store.stopped, Mock(), mod.logger)
    assert report["status"] == "已恢复"
    assert (report["poster"], report["backdrop"]) == ("/fresh.jpg", "/history-wide.jpg")
    assert old == original
    assert store.recognize.call_count == 2


def prepare_ahead(plugin, store, sub=None):
    sub = sub or series(total_episode=18, start_episode=19, lack_episode=0)
    plugin._store = lambda: store
    store.subscription = Mock(return_value=sub)
    now = datetime.fromtimestamp(plugin.clock.now, mod.TZ)
    store.records.return_value = [
        series(id=i, total_episode=n, date=(now - timedelta(days=ago)).date().isoformat())
        for i, (ago, n) in enumerate([(35, 10), (25, 12), (21, 14), (7, 18)])
    ]
    assert check(plugin, sub)
    return sub


def refresh(plugin, sub, count=18, **kwargs):
    media = media_for(sub, count, status="Returning Series")
    data = NS(
        **{
            "subscribe_id": sub.id,
            "scene": "precheck",
            "season": 1,
            "current_total_episode": count,
            "updated": False,
            "total_episode": None,
            "mediainfo": media,
            "source": "other",
            **kwargs,
        }
    )
    events["refresh"](plugin, NS(event_data=data))
    return data


def test_search_one_batch_until_confirmed(plugin, store):
    sub = prepare_ahead(plugin, store)
    first = refresh(plugin, sub)
    assert first.updated and first.total_episode == 20
    assert sub.total_episode == 18 and first.mediainfo.seasons[1] == list(range(1, 19))
    sub.total_episode, sub.lack_episode = 20, 2
    original = deepcopy(plugin.data)
    plugin.init_plugin({"enabled": True})
    assert refresh(plugin, sub, scene="refresh").total_episode == 20
    assert refresh(plugin, sub, count=19).total_episode == 20
    assert plugin.data == original
    store.records.assert_called_once()
    assert not refresh(plugin, sub, count=20).updated
    assert not refresh(plugin, sub, count=22).updated
    plugin.clock.now += 7 * DAY
    sub.note, sub.lack_episode = [19, 20], 0
    assert check(plugin, sub)
    assert refresh(plugin, sub).total_episode == 22
    assert refresh(plugin, sub, count=20).total_episode == 22
    assert plugin.data["watch:42"]["total"] == 20
    plugin.clock.now += 21 * DAY
    assert not refresh(plugin, sub).updated


def test_fallback_and_learning_from_confirmations(plugin, store):
    sub = prepare_ahead(plugin, store)
    store.records.return_value = [
        series(total_episode=16, username="someone"),
        series(total_episode=12, tmdbid=813),
    ]
    assert refresh(plugin, sub).total_episode == 19
    for total in (20, 22):
        plugin.clock.now += 7 * DAY
        sub.total_episode = total
        assert check(plugin, sub)
    assert refresh(plugin, sub, count=22).total_episode == 24


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "S"},
        {"state": "P"},
        {"manual_total_episode": 1},
        {"best_version": 1},
        {"episode_group": "G"},
        {"date": "2026-01-02"},
        {"tmdbid": 111},
        {"season": 2},
        {"start_episode": 20},
        {"type": "电影"},
    ],
)
def test_skip_modified_or_ineligible_subscriptions(plugin, store, changes):
    sub = prepare_ahead(plugin, store)
    vars(sub).update(changes)
    assert not refresh(plugin, sub).updated
    store.records.assert_not_called()


@pytest.mark.parametrize(
    "details",
    [
        {"status": "Ended"},
        {"status": "Canceled"},
        {"next_episode_to_air": {"season_number": 2, "episode_number": 1}},
        {"last_episode_to_air": {"season_number": 1, "episode_number": 18, "episode_type": "finale"}},
        {"seasons": {1: list(range(2, 20))}},
        {"tmdbid": 999},
    ],
)
def test_no_projection_on_bad_data_or_finished_season(plugin, store, details):
    sub = prepare_ahead(plugin, store)
    assert not refresh(plugin, sub, mediainfo=media_for(sub, 18, **details)).updated


def test_forecast_only_when_allowed(plugin, store):
    sub = series(total_episode=18)
    assert not refresh(plugin, sub).updated
    prepare_ahead(plugin, store, sub)
    for kwargs in ({"scene": "create"}, {"subscribe_id": None}, {"season": 2}, {"media_id": "777"}):
        assert not refresh(plugin, sub, **kwargs).updated
    other = refresh(plugin, sub, updated=True, total_episode=25)
    assert other.source == "other" and other.total_episode == 25
    token = mod.identity(sub)
    for config in ({"ahead": False}, {"auto": False}, {"excluded": [token], "pinned": [token]}):
        plugin.init_plugin({"enabled": True, **config})
        assert not refresh(plugin, sub).updated
    plugin.init_plugin({"enabled": True, "auto": False, "pinned": [token]})
    assert refresh(plugin, sub).total_episode == 20
    plugin.stop_service()
    assert not refresh(plugin, sub).updated


def test_future_schedule_and_one_episode_default(plugin, store):
    sub = prepare_ahead(plugin, store)
    store.records.return_value = []
    media = media_for(
        sub, 18, next_episode_to_air={"season_number": 1, "episode_number": 19, "air_date": "2026-02-01"}
    )
    assert check(plugin, sub, media)
    assert not refresh(plugin, sub, mediainfo=media).updated
    assert not refresh(plugin, sub).updated
    plugin.clock.now += 31 * DAY
    assert refresh(plugin, sub, mediainfo=media).total_episode == 19

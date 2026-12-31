"""仅在 MP 刷新目标时为已追平的订阅预留下一批集号。"""

import itertools
from datetime import datetime, timedelta
from statistics import median_low

from .guard import DAY, ENDED, air_date, eligible, field, identity, number, season_done
from .recovery import _owner

MAX_BATCH = 4
HISTORY_DAYS = 42


def remember(record, old):
    # 只记 MP 真实完成检查的集数。刷新事件里的临时目标不能作为增长样本。
    if old.get("total") == record["total"]:
        for key in ("points", "ahead"):
            if key in old:
                record[key] = old[key]
    elif 0 < number(old.get("total")) < record["total"] and old.get("since"):
        record["points"] = [*old.get("points", []), [old["since"], old["total"]]][-6:]


def batch_size(points):
    """同一集数取第一次追平日期，同日的多次追平合并。跨两周漏记一次时折算为每周增量。"""
    by_count = {}
    for day, count in points:
        by_count[count] = min(day, by_count.get(count, day))
    by_day = {}
    for count, day in by_count.items():
        by_day[day] = max(count, by_day.get(day, 0))
    steps = []
    ordered = sorted(by_day.items())
    for (start, before), (end, after) in itertools.pairwise(ordered):
        gap = (end - start).days
        delta = after - before
        if 12 <= gap <= 16 and delta % 2 == 0:
            delta //= 2
        if gap <= 16 and 1 <= delta <= MAX_BATCH:
            steps.append(delta)
    return median_low(steps[-3:]) if len(steps) >= 2 else 1


def recent_batch(store, sub, watch, today, tz):
    cutoff = today - timedelta(days=HISTORY_DAYS)
    target = store.target(sub)
    base = watch["total"]
    points = []
    for row in store.records(cutoff=cutoff.isoformat(), target=target):
        if (
            store.target(row) != target
            or _owner(row) != _owner(sub)
            or row.best_version
            or field(row, "manual_total_episode")
            or number(row.start_episode) > number(row.total_episode)
        ):
            continue
        points.append((air_date(str(row.date)[:10]), number(row.total_episode)))
    for stamp, count in [*watch.get("points", []), [watch["since"], base]]:
        points.append((datetime.fromtimestamp(stamp, tz).date(), count))
    return batch_size([(d, n) for d, n in points if d and cutoff <= d <= today and 0 < n <= base])


def forecast(store, sub, media, watch, current, now, tz, days, pinned):
    base = number(watch["total"])
    season = sub.season
    today = datetime.fromtimestamp(now, tz).date()
    if not 0 < current <= base + MAX_BATCH or not 0 < watch["since"] <= now:
        return None
    if sub.total_episode < base or number(sub.start_episode) > base + 1:
        return None
    seasons = field(media, "seasons") or {}
    episodes = seasons.get(season) or seasons.get(str(season))
    if (
        not isinstance(episodes, (list, tuple))
        or len(episodes) != current
        or any(number(ep) != i for i, ep in enumerate(episodes, 1))
    ):
        return None
    raw = field(media, "tmdb_info") or {}
    status = str(field(media, "status") or field(raw, "status") or "").strip().lower()
    last = field(media, "last_episode_to_air") or field(raw, "last_episode_to_air")
    upcoming = field(media, "next_episode_to_air") or field(raw, "next_episode_to_air")
    next_season = number(field(upcoming, "season_number"))
    if (
        status in ENDED
        or next_season > season
        or season_done(media, last, season, current, today)
        or (number(field(last, "season_number")) == season and field(last, "episode_type") == "finale")
    ):
        return None
    next_ep = number(field(upcoming, "episode_number")) if next_season == season else 0
    planned = air_date(field(upcoming, "air_date")) if next_ep > base else None
    if planned and planned.year != 9999 and planned > today:
        return None
    resume = number(watch.get("resume"))
    if (
        next_ep <= base
        and resume
        and datetime.fromtimestamp(resume, tz).date() > today + timedelta(days=1)
    ):
        return None
    if not pinned and now >= max(watch["since"], resume) + days * DAY:
        return None

    # 有真实新增集数时先交还 MP。若只补录了预留批次的一部分，保持原目标。
    previous = watch.get("ahead") or {}
    target = number(previous.get("target"))
    if current > base and current >= target:
        return None
    if base < target <= base + MAX_BATCH:
        return previous
    if current > base or sub.total_episode != base:
        return None
    batch = recent_batch(store, sub, watch, today, tz)
    if base < next_ep <= base + MAX_BATCH:
        batch = max(batch, next_ep - base)
    return {"target": base + batch, "batch": batch}


def refresh(plugin, data, now, tz, tv_type):
    sid = number(field(data, "subscribe_id"))
    if (
        sid <= 0
        or field(data, "scene") not in ("refresh", "precheck")
        or field(data, "updated")
        or not plugin._enabled
        or not plugin._ahead
    ):
        return
    with plugin._lock:
        if not plugin._enabled or not plugin._ahead:
            return
        key = f"watch:{sid}"
        watch = plugin.get_data(key)
        if not isinstance(watch, dict) or not watch.get("token"):
            return
        token = watch["token"]
        pinned = token in plugin._pinned
        if token in plugin._excluded or not (pinned or plugin._auto):
            return
        store = plugin._store()
        sub = store.subscription(sid)
        if (
            not eligible(sub, tv_type)
            or sub.state not in ("R", "N")
            or sub.episode_group
            or sub.season != data.season
            or identity(sub) != token
            or not store.target(sub)
            # V2 事件的 source 是插件来源，以识别结果核对媒体身份。
            or store.identity(data.mediainfo) != store.identity(sub)
            or (field(data, "media_id") and str(data.media_id) != store.identity(sub)[1])
        ):
            return
        current = number(data.current_total_episode)
        plan = forecast(store, sub, data.mediainfo, watch, current, now, tz, plugin._days, pinned)
        if not plan:
            return
        if plan != watch.get("ahead"):
            plugin.save_data(key, {**watch, "ahead": plan})
        data.source = plugin.plugin_name
        data.reason = f"已追平 {watch['total']} 集，预留下一批 {plan['batch']} 集"
        data.total_episode = plan["target"]
        data.updated = True

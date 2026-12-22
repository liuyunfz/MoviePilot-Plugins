"""连载保护策略。只在 MP 准备自动完成时运行，不改变订阅的目标集数。"""

from datetime import date, datetime, time, timedelta
from hashlib import sha256

DAY = 86400
PERIODS = (14, 21, 30, 45, 60, 90)
ENDED = {"ended", "canceled", "cancelled", "finished", "已完结", "完结", "已结束", "已取消"}


def field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def number(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def air_date(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def identity(sub):
    # 订阅 ID 可能被复用。用创建时间、媒体和季区分重订及同名剧。
    fields = ["id", "date", "season", "episode_group", "username"]
    if field(sub, "media_id"):
        fields.extend(("media_source", "media_id"))
    else:
        fields.extend(("tmdbid", "doubanid", "bangumiid", "anilistid"))
    parts = [field(sub, key) for key in fields]
    key = "|".join(str(getattr(v, "value", v) or "") for v in parts)
    return sha256(key.encode()).hexdigest()[:24]


def eligible(sub, tv_type):
    kind = field(sub, "type")
    return (
        getattr(kind, "value", kind) == tv_type
        and number(field(sub, "id")) > 0
        and number(field(sub, "season")) > 0
        and not number(field(sub, "manual_total_episode"))
        and not number(field(sub, "best_version"))
    )


def label(sub):
    return f"{sub.name} · 第 {sub.season} 季 · #{sub.id}"


def season_done(media, last, season, total, today):
    last_season = number(field(last, "season_number"))
    if last_season > season:
        return True
    if (
        last_season == season
        and number(field(last, "episode_number")) == total
        and field(last, "episode_type") == "finale"
    ):
        return True
    # 仅有下一季占位条目不足以认定本季已结束。
    for item in field(media, "season_info") or []:
        if number(field(item, "season_number")) > season:
            aired = air_date(field(item, "air_date"))
            if aired and aired <= today:
                return True
    return False


def decide(sub, media, previous, now, days, pinned, tz):
    """返回本次否决依据和观察起点，None 表示交给 MP 正常完成。"""
    total, season = number(sub.total_episode), number(sub.season)
    if previous.get("total") != total or not 0 < number(previous.get("since")) <= now:
        previous = {}
    since = previous.get("since", now)
    record = {"total": total, "since": since}
    if pinned:
        return dict(record, reason="长期保留，移出名单后恢复自动判断")

    raw = field(media, "tmdb_info") or {}
    status = str(field(media, "status") or field(raw, "status") or "").strip().lower()
    resume = number(previous.get("resume"))
    # 自定义剧集组可能重新编排季号、集号，不能直接套用原始 TMDB 季集。
    if not field(sub, "episode_group"):
        seasons = field(media, "seasons") or {}
        episodes = seasons.get(season, seasons.get(str(season))) if isinstance(seasons, dict) else None
        last = field(media, "last_episode_to_air") or field(raw, "last_episode_to_air")
        aired = (
            number(field(last, "episode_number"))
            if number(field(last, "season_number")) == season
            else 0
        )
        known = max(aired, len(episodes) if isinstance(episodes, (list, tuple)) else 0)
        if known > total:
            return dict(record, reason=f"本季已收录 {known} 集，等待 MP 更新订阅")

        upcoming = field(media, "next_episode_to_air") or field(raw, "next_episode_to_air")
        if (
            number(field(upcoming, "season_number")) == season
            and number(field(upcoming, "episode_number")) > total
        ):
            planned = air_date(field(upcoming, "air_date"))
            if not planned or planned.year == 9999:
                return dict(record, reason="本季还有后续集，播出日期待定")
            # 预告字段可能间歇性缺失，保存本季已知最晚排期。
            after_air = datetime.combine(planned + timedelta(days=1), time.min, tz).timestamp()
            resume = max(resume, after_air)
            status = ""
        elif season_done(media, last, season, total, datetime.fromtimestamp(now, tz).date()):
            return None

    deadline = max(since, resume) + days * DAY
    if status in ENDED or now >= deadline:
        return None
    if resume > since:
        record["resume"] = resume
        reason = "本季后续集已有排期"
    else:
        reason = "已追平，等待本季总集数更新"
    return dict(record, reason=reason, deadline=deadline)

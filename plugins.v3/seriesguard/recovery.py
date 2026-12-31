"""只读扫描与显式恢复。扫描快照不包含保存路径、过滤规则等私有配置。"""

import json
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from app.schemas.types import MediaType
from sqlalchemy import select

from .guard import ENDED, air_date, field, number, season_done

SCAN_VERSION = 2
ONGOING = {"returning series", "in production", "releasing", "ongoing", "连载中", "播出中"}
SCOPES = (30, 90, 180, 365, 0)
# 只恢复历史表实际保存的订阅偏好，排除历史主键、时间、旧状态和进度。
PREFERENCES = (
    "season",
    "username",
    "owner_identity",
    "keyword",
    "filter",
    "include",
    "exclude",
    "quality",
    "resolution",
    "effect",
    "sites",
    "save_path",
    "search_imdbid",
    "custom_words",
    "media_category",
    "media_category_id",
    "filter_groups",
    "search_interval",
)


def artwork(row, media=None):
    """复用 MP 识别结果及订阅中的图片地址，图片缺失不影响扫描和恢复。"""
    result = {}
    for kind in ("poster", "backdrop"):
        getter = field(media, f"get_{kind}_image")
        try:
            url = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001 - 第三方媒体提供者的图片方法可能失败
            url = None
        choices = (url, field(media, f"{kind}_path"), field(row, kind))
        result[kind] = next(
            (
                v.strip()
                for v in choices
                if isinstance(v, str) and v.strip().startswith(("https://", "http://", "/"))
            ),
            None,
        )
    return result


def fill_missing_images(target, images):
    for key in ("poster", "backdrop"):
        if not target.get(key) and images.get(key):
            target[key] = images[key]


def _owner(row):
    return field(row, "owner_identity") or row.username or ""


def _growth(row, previous, today):
    """按日期倒序找出包含最新完成记录的三次增长，排除同日重订。"""
    latest = air_date(str(row.date)[:10])
    if not latest or not 0 <= (today - latest).days <= 14:
        return None
    # 较早记录与最新记录间必须存在集数严格居中的一天。
    middle = None
    by_day = {}
    for old in previous:
        day = air_date(str(old.date)[:10])
        if (
            day
            and day < latest
            and 0 <= (today - day).days < 30
            and old.total_episode < row.total_episode
        ):
            by_day.setdefault(day, set()).add(old.total_episode)
    for day in sorted(by_day, reverse=True):
        totals = by_day[day]
        if middle and min(totals) < middle:
            return (
                f"近 30 天三次完成时分别为 {min(totals)}、{middle}、{row.total_episode} 集，仍标为连载"
            )
        middle = max(middle or 0, max(totals))
    return None


def waiting_reason(row, media, previous, today):
    """仅在同一季总数未变时使用。整剧续订状态本身不能证明本季还会更新。"""
    if row.episode_group or number(row.start_episode) > row.total_episode:
        return None
    raw = field(media, "tmdb_info") or {}
    status = str(field(media, "status") or field(raw, "status") or "").strip().lower()
    last = field(media, "last_episode_to_air") or field(raw, "last_episode_to_air")
    if status in ENDED or season_done(media, last, row.season, row.total_episode, today):
        return None
    upcoming = field(media, "next_episode_to_air") or field(raw, "next_episode_to_air")
    season = number(field(upcoming, "season_number"))
    episode = number(field(upcoming, "episode_number"))
    if season == row.season and episode > row.total_episode:
        return f"数据源已预告本季第 {episode} 集"
    if season > row.season or status not in ONGOING:
        return None
    return _growth(row, previous, today)


class HistoryStore:
    def __init__(self, chain):
        self.chain = chain

    @staticmethod
    def _query(model, target):
        query = select(model).where(model.type == MediaType.TV.value)
        if target:
            # 批量写入前只重查本季可能匹配的记录。V2 旧数据可能仅有 tmdbid 等字段。
            _, mid, season, _ = target
            query = query.where(
                model.season == season,
                (model.media_id == mid)
                | model.media_id.is_(None)
                | (model.media_id == "")
                | model.media_source.is_(None)
                | (model.media_source == ""),
            )
        return query

    def records(self, cutoff=None, target=None):
        # V3 SDK 的历史投影不含 owner_identity，恢复时必须读取原始归属。
        from app.db.models.subscribehistory import SubscribeHistory as History

        query = self._query(History, target)
        if cutoff:
            query = query.where(History.date >= cutoff)
        query = query.order_by(History.date.desc(), History.id.desc())
        with self.factory() as db:
            return db.scalars(query).all()

    def old_artwork(self, ids):
        # 旧版快照没有图，只按历史 ID 分批取本地图片，不再执行媒体识别。
        from app.db.models.subscribehistory import SubscribeHistory as History

        result = {}
        with self.factory() as db:
            for offset in range(0, len(ids), 400):
                batch = ids[offset : offset + 400]
                query = self._query(History, None).where(History.id.in_(batch))
                for row in db.scalars(query):
                    source, mid = self.identity(row)
                    result[row.id] = (row.name, row.season, str(source), str(mid), artwork(row))
        return result

    def subscription(self, sid):
        from app.db.models.subscribe import Subscribe

        with self.factory() as db:
            return db.get(Subscribe, sid)

    def active(self, target=None):
        from app.db.models.subscribe import Subscribe

        query = self._query(Subscribe, target)
        with self.factory() as db:
            return db.scalars(query).all()

    def target(self, row):
        source, mid = self.identity(row)
        if not source or not mid or mid == "0" or number(row.season) <= 0:
            return None
        return str(source), str(mid), row.season, row.episode_group or ""

    def latest(self, cutoff=None, target=None, trails=None):
        # 暂停中的订阅也占用同一目标。先去重再筛选，避免回退到更早的低集数记录。
        occupied = {self.target(row) for row in self.active(target)}
        result = {}
        newest = {}
        for row in self.records(cutoff, target):
            key = self.target(row)
            if not key or key in occupied:
                continue
            first = newest.setdefault(key, row)
            if row.best_version or field(row, "manual_total_episode") or number(row.total_episode) < 1:
                continue
            # 等待新集时起始集恰为上次总数 + 1。若等待期满后再次完成，仍允许日后发现新增集。
            if number(row.start_episode) > row.total_episode + 1:
                continue
            if first is row:
                result[row.id] = row
            elif (
                trails is not None
                and first.id in result
                and _owner(first) == _owner(row)
                and number(row.start_episode) <= row.total_episode
            ):
                trails.setdefault(first.id, []).append(row)
        return result

    def inspect(self, row):
        media = self.recognize(row)
        if not media or media.type != MediaType.TV or self.identity(media) != self.identity(row):
            raise ValueError("未识别到相同媒体")
        if (media.episode_group or "") != (row.episode_group or ""):
            raise ValueError("剧集组不一致")
        seasons = media.seasons or {}
        episodes = seasons.get(row.season) or seasons.get(str(row.season))
        if not isinstance(episodes, (tuple, list)) or not episodes:
            raise ValueError("未取得本季集数")
        # 绝对集号、非连续编号不能直接用旧总数推算下一集。
        if any(number(value) != i for i, value in enumerate(episodes, 1)):
            raise ValueError("本季集号不连续")
        return media, len(episodes)

    def stamp(self, row):
        data = [
            self.target(row),
            row.id,
            row.name,
            row.year,
            row.date,
            row.total_episode,
            row.start_episode,
            *[field(row, key) for key in PREFERENCES],
        ]
        return sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()

    def preview(self, row, current, reason=None, media=None):
        source, mid, *_ = self.target(row)
        return {
            "id": row.id,
            "stamp": self.stamp(row),
            **artwork(row, media),
            "name": row.name,
            "year": row.year,
            "season": row.season,
            "group": row.episode_group,
            "user": row.username,
            "date": row.date,
            "source": source,
            "media_id": mid,
            "old": row.total_episode,
            "current": current,
            "waiting": bool(reason),
            "reason": reason or "本季已收录更多集数",
        }

    def restore(self, candidate, row, stopped, tz=None, *, images=None):
        if not row or self.stamp(row) != candidate["stamp"]:
            return "跳过", "已有订阅或历史已变化，请重新扫描"
        media, total = self.inspect(row)
        # 旧扫描快照没有图片。复用恢复前已核验的媒体与历史，不额外请求数据源。
        if images is not None and not all(images.values()):
            fill_missing_images(images, artwork(row, media))
        if total != candidate["current"]:
            return "跳过", "本季集数已变化，请重新扫描"
        # 识别可能需要数秒。写入前再次读取最新历史和订阅，避免覆盖用户刚做的调整。
        trails = {}
        current = self.latest(target=self.target(row), trails=trails).get(row.id)
        if not current or self.stamp(current) != candidate["stamp"] or total < current.total_episode:
            return "跳过", "已有订阅或历史发生变化"
        waiting = total == current.total_episode
        if waiting:
            reason = waiting_reason(current, media, trails.get(current.id, []), datetime.now(tz).date())
            if not candidate.get("waiting") or not reason or reason != candidate.get("reason"):
                return "跳过", "连载依据已变化，请重新扫描"
        options = {key: getattr(current, key) for key in PREFERENCES if hasattr(current, key)}
        options.update(
            # 等待时使用空的目标区间，不虚增总集数，也不触发新订阅的首次全量搜索。
            state="R" if waiting else "N",
            best_version=0,
            manual_total_episode=0,
            start_episode=current.total_episode + 1,
            total_episode=total,
            lack_episode=total - current.total_episode,
        )
        if stopped.is_set():
            return "跳过", "插件已停止"
        sid, message = self.add(current, media, options)
        if not sid:
            return "失败", "MP 未能新增订阅"
        if message == "订阅已存在":
            return "跳过", "已存在相同订阅"
        if waiting:
            return "已恢复", f"订阅 #{sid}，已追平 {total} 集，等待第 {total + 1} 集"
        return "已恢复", f"订阅 #{sid}，从第 {options['start_episode']} 集继续"


def fill_old_artwork(store, rows):
    """兼容升级前的扫描和恢复结果，避免历史主键复用时给同名异季配错图。"""
    art = store.old_artwork(list({row["id"] for row in rows}))
    for row in rows:
        info = art.get(row["id"])
        if not info:
            continue
        name, season, source, mid, images = info
        if (row["name"], row["season"]) != (name, season):
            continue
        if "media_id" in row and (row["source"], row["media_id"]) != (source, mid):
            continue
        fill_missing_images(row, images)


def selection(snapshot, body):
    ids = body.get("ids")
    if not snapshot or not snapshot.get("revision") or snapshot["revision"] != body.get("revision"):
        raise ValueError("扫描结果已更新，请刷新并重新选择")
    if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
        raise ValueError("请选择要恢复的订阅")
    candidates = {r["id"]: r for r in snapshot["rows"]}
    if len(set(ids)) != len(ids) or not set(ids).issubset(candidates):
        raise ValueError("选择中包含重复或失效的记录，请刷新重试")
    chosen = [candidates[i] for i in ids]
    # 旧版界面的全选不能误恢复尚无新增集数的记录。
    if any(bool(item.get("waiting")) != (body.get("waiting") is True) for item in chosen):
        raise ValueError("请按候选类型分别选择并确认恢复")
    return chosen


def scan(store, days, tz, stopped, progress, logger):
    now = datetime.now(tz)
    cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S") if days else None
    trails = {}
    history = store.latest(cutoff, trails=trails)
    result = {
        "version": SCAN_VERSION,
        "revision": uuid4().hex,
        "days": days,
        "checked": len(history),
        "failed": 0,
        "rows": [],
    }
    for index, row in enumerate(history.values()):
        progress(index, len(history))
        if stopped.wait(0.2 if index else 0):
            return None
        try:
            media, total = store.inspect(row)
            reason = None
            if total == row.total_episode:
                reason = waiting_reason(row, media, trails.get(row.id, []), now.date())
            if total > row.total_episode or reason:
                result["rows"].append(store.preview(row, total, reason, media))
        except Exception as exc:  # noqa: BLE001 - 数据源异常只影响当前条目
            result["failed"] += 1
            logger.warning(f"连载保护未能核对历史 #{row.id}（{row.name}），{type(exc).__name__}")
    result["matched"] = len(result["rows"])
    result["date"] = datetime.now(tz).strftime("%Y-%m-%d %H:%M")
    return result


def restore_batch(store, chosen, stopped, progress, logger, tz=None):
    history = store.latest()
    results = []
    for index, item in enumerate(chosen):
        progress(index, len(chosen))
        if stopped.is_set():
            break
        images = artwork(item)
        try:
            status, detail = store.restore(item, history.get(item["id"]), stopped, tz, images=images)
        except Exception as exc:  # noqa: BLE001 - 一条失败不影响其余选择
            logger.error(f"连载保护恢复历史 #{item['id']} 异常，{type(exc).__name__}")
            status, detail = "失败", "请检查数据源和当前订阅，重新扫描后再试"
        results.append(
            {
                "id": item["id"],
                "name": item["name"],
                "year": item.get("year"),
                **images,
                "source": item["source"],
                "media_id": item["media_id"],
                "season": item["season"],
                "status": status,
                "detail": detail,
            }
        )
    return results

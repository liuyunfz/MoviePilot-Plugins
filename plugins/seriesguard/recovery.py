"""只读扫描与显式恢复。扫描快照不包含保存路径、过滤规则等私有配置。"""

import json
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from app.schemas.types import MediaType
from sqlalchemy import select

from .guard import field, number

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

    def latest(self, cutoff=None, target=None):
        # 暂停中的订阅也占用同一目标。先去重再筛选，避免回退到更早的低集数记录。
        occupied = {self.target(row) for row in self.active(target)}
        result = {}
        for row in self.records(cutoff, target):
            key = self.target(row)
            if not key or key in occupied:
                continue
            occupied.add(key)
            if row.best_version or field(row, "manual_total_episode") or number(row.total_episode) < 1:
                continue
            if number(row.start_episode) > row.total_episode:
                continue
            result[row.id] = row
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

    def preview(self, row, current):
        source, mid, *_ = self.target(row)
        return {
            "id": row.id,
            "stamp": self.stamp(row),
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
        }

    def restore(self, candidate, row, stopped):
        if not row or self.stamp(row) != candidate["stamp"]:
            return "跳过", "已有订阅或历史已变化，请重新扫描"
        media, total = self.inspect(row)
        if total != candidate["current"]:
            return "跳过", "本季集数已变化，请重新扫描"
        # 识别可能需要数秒。写入前再次读取最新历史和订阅，避免覆盖用户刚做的调整。
        current = self.latest(target=self.target(row)).get(row.id)
        if not current or self.stamp(current) != candidate["stamp"] or total <= current.total_episode:
            return "跳过", "已有订阅或历史发生变化"
        options = {key: getattr(current, key) for key in PREFERENCES if hasattr(current, key)}
        options.update(
            state="N",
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
        return "已恢复", f"订阅 #{sid}，从第 {options['start_episode']} 集继续"


def selection(snapshot, body):
    ids = body.get("ids")
    if not snapshot or not snapshot.get("revision") or snapshot["revision"] != body.get("revision"):
        raise ValueError("扫描结果已更新，请刷新并重新选择")
    if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
        raise ValueError("请选择要恢复的订阅")
    candidates = {r["id"]: r for r in snapshot["rows"]}
    if len(set(ids)) != len(ids) or not set(ids).issubset(candidates):
        raise ValueError("选择中包含重复或失效的记录，请刷新重试")
    return [candidates[i] for i in ids]


def scan(store, days, tz, stopped, progress, logger):
    now = datetime.now(tz)
    cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S") if days else None
    history = store.latest(cutoff)
    result = {"revision": uuid4().hex, "days": days, "checked": len(history), "failed": 0, "rows": []}
    for index, row in enumerate(history.values()):
        progress(index, len(history))
        if stopped.wait(0.2 if index else 0):
            return None
        try:
            _, total = store.inspect(row)
            if total > row.total_episode:
                result["rows"].append(store.preview(row, total))
        except Exception as exc:  # noqa: BLE001 - 数据源异常只影响当前条目
            result["failed"] += 1
            logger.warning(f"连载保护未能核对历史 #{row.id}（{row.name}），{type(exc).__name__}")
    result["date"] = datetime.now(tz).strftime("%Y-%m-%d %H:%M")
    return result


def restore_batch(store, chosen, stopped, progress, logger):
    history = store.latest()
    results = []
    for index, item in enumerate(chosen):
        progress(index, len(chosen))
        if stopped.is_set():
            break
        try:
            status, detail = store.restore(item, history.get(item["id"]), stopped)
        except Exception as exc:  # noqa: BLE001 - 一条失败不影响其余选择
            logger.error(f"连载保护恢复历史 #{item['id']} 异常，{type(exc).__name__}")
            status, detail = "失败", "请检查数据源和当前订阅，重新扫描后再试"
        results.append(
            {
                "id": item["id"],
                "name": item["name"],
                "season": item["season"],
                "status": status,
                "detail": detail,
            }
        )
    return results

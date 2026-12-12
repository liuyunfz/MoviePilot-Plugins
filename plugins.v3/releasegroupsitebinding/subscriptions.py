"""使用 V3 宿主事务同时保存订阅站点与撤销记录。"""

import json

from app.db.oper.plugindata import PluginDataOper
from app.db.oper.site import SiteOper
from app.db.oper.subscribe import SubscribeOper
from app.db.oper.systemconfig import SystemConfigOper
from app.db.uow import run_sync_transaction
from app.schemas.types import SystemConfigKey
from app.sdk.media import build_media_key

SOURCE_FIELDS = ("id", "type", "season", "episode_group", "music_type", "media_source", "media_id")
OWNER_FIELDS = ("date", "username", "activity_key", "owner_identity")
LEGACY_IDS = {
    "tmdbid": "tmdb",
    "doubanid": "douban",
    "bangumiid": "bangumi",
    "imdbid": "imdb",
    "tvdbid": "tvdb",
    "anilistid": "anilist",
}


def source_info(source):
    """只接受宿主订阅链给出的完整来源，不从片名推断订阅。"""
    if not isinstance(source, str) or not source.startswith("Subscribe|"):
        return {}
    try:
        data = json.loads(source.partition("|")[2])
    except ValueError:
        return {}
    if not isinstance(data, dict) or type(data.get("id")) is not int or data["id"] <= 0:
        return {}
    return data if data.get("type") and media_key(data) else {}


def media_key(info):
    return build_media_key(info.get("media_source"), info.get("media_id"))


def identity(row):
    return {k: getattr(row, k, None) for k in (*SOURCE_FIELDS, *OWNER_FIELDS)}


def same_subscription(source, current):
    if any(
        source.get(k) != current.get(k) for k in ("id", "type", "season", "episode_group", "music_type")
    ):
        return False
    key = media_key(current)
    return bool(key) and key == media_key(source)


def same_owner(saved, current):
    """V2 撤销记录可能只保存旧站点的媒体 ID，须与 V3 主身份精确对应。"""
    if any(saved.get(k) != current.get(k) for k in OWNER_FIELDS if saved.get(k) is not None):
        return False
    if media_key(saved):
        return same_subscription(saved, current)
    return any(
        same_subscription({**saved, "media_source": source, "media_id": saved[field]}, current)
        for field, source in LEGACY_IDS.items()
        if saved.get(field)
    )


def locked_subscription(db, sid):
    """SQLite 在读前取得写锁，PostgreSQL 在行锁下重读，保护并发修改。"""
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        return SubscribeOper(db).get(sid)
    row = SubscribeOper(db).get(sid)
    if row is not None:
        db.refresh(row, with_for_update=True)
    return row


class Repository:
    def __init__(self, plugin_id):
        self.plugin_id = plugin_id

    @staticmethod
    def sites():
        return {
            int(s.id): {"id": int(s.id), "name": s.name, "active": bool(s.is_active)}
            for s in SiteOper().list()
        }

    def fill(self, source, target):
        if not source:
            return "无明确订阅来源", False
        rss = SystemConfigOper().get(SystemConfigKey.RssSites) or []
        if not target or set(target) - {int(x) for x in rss if str(x).isdigit()}:
            return "绑定站点未全部启用为全局订阅站点", False
        sid = source["id"]

        def apply(db):
            row = locked_subscription(db, sid)
            if row is None:
                return "订阅已结束或移除", False
            owner = identity(row)
            if row.state not in ("N", "R", "P") or not same_subscription(source, owner):
                return "订阅身份、季或状态已变化", False
            data = PluginDataOper(db)
            key = f"fill:{sid}"
            old = data.get_data(self.plugin_id, key)
            if old and same_owner(old["owner"], owner):
                return "该订阅已处理", False
            if row.sites not in (None, []):
                return "保留手动选择", False
            record = {
                "name": row.name,
                "owner": owner,
                "original": row.sites,
                "target": target,
                "undone": False,
            }
            if SubscribeOper(db).update(sid, {"sites": target}) is None:
                raise ValueError("订阅已移除")
            data.save(self.plugin_id, key, record)
            return "默认站点 → ", True

        return run_sync_transaction(apply)

    def filled(self):
        def read(db):
            records = [
                r.value
                for r in PluginDataOper(db).get_data_all(self.plugin_id)
                if r.key and r.key.startswith("fill:") and not r.value["undone"]
            ]
            if not records:
                return []
            current = {row.id: row for row in SubscribeOper(db).list()}
            result = []
            for record in records:
                sid = record["owner"]["id"]
                row = current.get(sid)
                if row and same_owner(record["owner"], identity(row)):
                    result.append(
                        {
                            "id": sid,
                            "name": row.name,
                            "season": row.season,
                            "target": record["target"],
                            "can_undo": row.sites == record["target"],
                        }
                    )
            return result

        return run_sync_transaction(read)

    def undo(self, sid):
        def restore(db):
            row = locked_subscription(db, sid)
            data = PluginDataOper(db)
            key = f"fill:{sid}"
            record = data.get_data(self.plugin_id, key)
            if not row or not record or record["undone"]:
                raise ValueError("没有可撤销的填充")
            if not same_owner(record["owner"], identity(row)) or row.sites != record["target"]:
                raise ValueError("订阅或站点已改变，已保留当前选择")
            if SubscribeOper(db).update(sid, {"sites": record["original"]}) is None:
                raise ValueError("订阅已移除")
            data.save(self.plugin_id, key, {**record, "undone": True})

        run_sync_transaction(restore)

"""Store subscription site changes and their undo information in one MP transaction."""

import json

from sqlalchemy import Text, cast, update

PLUGIN_ID = "ReleaseGroupSiteBinding"
MEDIA_IDS = ("tmdbid", "doubanid", "bangumiid", "imdbid", "tvdbid", "anilistid", "media_id")
IDENTITY = ("id", "date", "username", "type", "season", "episode_group", "media_source", *MEDIA_IDS)


def source_info(source):
    if isinstance(source, str) and source.startswith("Subscribe|"):
        try:
            data = json.loads(source.partition("|")[2])
            if isinstance(data, dict) and type(data.get("id")) is int and data["id"] > 0:
                return data
        except (TypeError, ValueError):
            pass
    return {}


def identity(row):
    return {k: getattr(row, k) for k in IDENTITY if hasattr(row, k)}


def same_subscription(source, current):
    if any(source.get(k) != current.get(k) for k in ("id", "type", "season")):
        return False
    if not current["type"]:
        return False
    for k in ("episode_group", "media_source"):
        if k in source and source.get(k) != current.get(k):
            return False
    shared = [k for k in MEDIA_IDS if source.get(k) and current.get(k)]
    return bool(shared) and all(str(source[k]) == str(current[k]) for k in shared)


def same_owner(saved, current):
    stable = ("id", "date", "username", "type", "season", "episode_group", "media_source")
    return all(saved.get(k) == current.get(k) for k in stable) and same_subscription(saved, current)


class Repository:
    def __init__(self, factory=None, models=None, rss=None):
        if factory is None:
            from app.db import SessionFactory
            from app.db.models.plugindata import PluginData
            from app.db.models.site import Site
            from app.db.models.subscribe import Subscribe
            from app.db.systemconfig_oper import SystemConfigOper
            from app.schemas.types import SystemConfigKey

            factory, models = SessionFactory, (Site, Subscribe, PluginData)
            rss = lambda: SystemConfigOper().get(SystemConfigKey.RssSites)
        self.factory = factory
        self.site, self.sub, self.data = models
        self.rss = rss

    def sites(self):
        with self.factory() as db:
            return {
                int(i): {"id": int(i), "name": n, "active": bool(a)}
                for i, n, a in db.query(self.site.id, self.site.name, self.site.is_active)
            }

    def _row(self, db, sid):
        return db.query(self.sub, cast(self.sub.sites, Text)).filter(self.sub.id == sid).first()

    def _records(self, db):
        return db.query(self.data).filter(
            self.data.plugin_id == PLUGIN_ID, self.data.key.startswith("fill:")
        )

    def _change(self, db, row, raw_sites, target):
        conditions = [getattr(self.sub, k) == v for k, v in identity(row).items()]
        conditions.extend((self.sub.state == row.state, cast(self.sub.sites, Text) == raw_sites))
        result = db.execute(
            update(self.sub)
            .where(*conditions)
            .values(sites=target)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    def fill(self, source, target):
        if not source:
            return "无明确订阅来源", False
        rss = {int(x) for x in (self.rss() or []) if str(x).isdigit()}
        if not target or set(target) - rss:
            return "绑定站点未全部启用为全局订阅站点", False
        sid = source["id"]
        with self.factory.begin() as db:
            found = self._row(db, sid)
            if not found:
                return "订阅已结束或移除", False
            row, raw_sites = found
            owner = identity(row)
            if row.state not in ("N", "R", "P") or not same_subscription(source, owner):
                return "订阅身份、季或状态已变化", False
            record = self._records(db).filter(self.data.key == f"fill:{sid}").first()
            if record and same_owner(record.value["owner"], owner):
                return "该订阅已处理", False
            if row.sites not in (None, []):
                return "保留手动选择", False
            if not self._change(db, row, raw_sites, target):
                return "订阅已被其他操作修改", False
            value = {
                "owner": owner,
                "name": row.name,
                "original": row.sites,
                "target": target,
                "undone": False,
            }
            if record:
                record.value = value
            else:
                db.add(self.data(plugin_id=PLUGIN_ID, key=f"fill:{sid}", value=value))
            return "默认站点 → ", True

    def filled(self):
        with self.factory() as db:
            records = [r.value for r in self._records(db) if not r.value["undone"]]
            if not records:
                return []
            ids = [r["owner"]["id"] for r in records]
            current = {row.id: row for row in db.query(self.sub).filter(self.sub.id.in_(ids))}
            result = []
            for r in records:
                sid = r["owner"]["id"]
                row = current.get(sid)
                if row and same_owner(r["owner"], identity(row)):
                    result.append(
                        {
                            "id": sid,
                            "name": r["name"],
                            "season": row.season,
                            "target": r["target"],
                            "can_undo": row.sites == r["target"],
                        }
                    )
            return result

    def undo(self, sid):
        with self.factory.begin() as db:
            record = self._records(db).filter(self.data.key == f"fill:{sid}").first()
            found = self._row(db, sid)
            if not record or not found or record.value["undone"]:
                raise ValueError("没有可撤销的填充")
            row, raw = found
            val = record.value
            if (
                not same_owner(val["owner"], identity(row))
                or row.sites != val["target"]
                or not self._change(db, row, raw, val["original"])
            ):
                raise ValueError("订阅或站点已改变，已保留当前选择")
            record.value = {**val, "undone": True}

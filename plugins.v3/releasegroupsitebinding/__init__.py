"""Restrict release groups to the user's MoviePilot sites."""

import hashlib
import json
import threading
import time
from copy import deepcopy
from uuid import uuid4

import requests
from app.api.dependencies.auth import get_current_active_superuser
from app.schemas.types import ChainEventType, EventType
from app.sdk.config import settings
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

try:
    from app.sdk.plugin import _PluginBase
except ModuleNotFoundError as exc:
    # V3 早期版本尚未把插件基类移入 SDK。
    if exc.name != "app.sdk.plugin":
        raise
    from app.plugins import _PluginBase

from .rules import (
    DEFAULTS,
    Matcher,
    bundled_catalog,
    catalog,
    configuration,
    import_groups,
    import_preview,
    number,
)
from .subscriptions import Repository, source_info

CATALOG_URL = "https://raw.githubusercontent.com/liuyunfz/MoviePilot-Plugins/main/plugins/releasegroupsitebinding/catalog.json"


DOWNLOAD_EVENTS = [ChainEventType.ResourceDownload]
if hasattr(ChainEventType, "ResourceSubmit"):
    DOWNLOAD_EVENTS.append(ChainEventType.ResourceSubmit)


def catalog_stamp(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def kept(rows, days, limit):
    cutoff = time.time() - days * 86400
    return sorted((r for r in rows if r["time"] >= cutoff), key=lambda r: r["time"], reverse=True)[
        :limit
    ]


def site_names(ids, sites):
    return "、".join(sites.get(i, {}).get("name") or f"#{i}" for i in ids) or "无"


def media_record(context, match, sites):
    torrent = getattr(context, "torrent_info", None)
    media = getattr(context, "media_info", None)
    meta = getattr(context, "meta_info", None)
    title = getattr(torrent, "title", None) or "未知资源"
    poster = getattr(media, "get_poster_image", None)
    site = getattr(torrent, "site", None)
    return {
        "time": time.time(),
        "id": uuid4().hex,
        "count": 1,
        "title": getattr(media, "title", None) or title,
        "poster": poster() if callable(poster) else getattr(media, "poster_path", None),
        "year": getattr(media, "year", None),
        "episode": getattr(meta, "season_episode", ""),
        "media_type": getattr(getattr(media, "type", None), "value", ""),
        "torrent": title,
        "groups": match["names"],
        "members": match["members"],
        "basis": match["basis"],
        "site": getattr(torrent, "site_name", None) or (f"#{site}" if site else "未知"),
        "allowed": site_names(match["allowed"], sites),
        "reason": match["reason"],
    }


class ReleaseGroupSiteBinding(_PluginBase):
    plugin_name = "官组站点绑定"
    plugin_desc = "按制作组限制下载来源，选择性导入官组，支持订阅站点填充与媒体卡片记录。"
    plugin_icon = "teamwork.png"
    plugin_version = "2.0.0"
    plugin_author = "liuyunfz"
    author_url = "https://github.com/liuyunfz"
    plugin_config_prefix = "releasegroupsitebinding_"
    plugin_order = 27
    auth_level = 2
    _lock = threading.RLock()

    def __init__(self):
        super().__init__()
        self.cfg = deepcopy(DEFAULTS)
        self.matcher = Matcher([])
        self.repo = Repository(type(self).__name__)
        self.scheduler = None
        self.warning = ""
        self.running = False

    def init_plugin(self, config=None):
        with self._lock:
            self.stop_service()
            try:
                self.cfg = configuration(config or {})
                self.warning = ""
            except (TypeError, ValueError) as exc:
                self.cfg = configuration(self.get_data("valid_config") or {})
                self.warning = f"{exc}；已载入上次有效配置"
            self.matcher = Matcher(self.cfg["groups"])
            self.running = True
            if not hasattr(ChainEventType, "ResourceDownload"):
                self.warning = "此版本缺少 ResourceDownload 事件，请升级 MoviePilot"
            self.cleanup()
            self.scheduler = BackgroundScheduler(timezone=settings.TZ)
            self.scheduler.add_job(self.cleanup, "cron", hour=3, minute=15, coalesce=True)
            self.scheduler.start()

    def get_state(self):
        return self.running and self.cfg["enabled"] and hasattr(ChainEventType, "ResourceDownload")

    def stop_service(self):
        with self._lock:
            self.running = False
            if self.scheduler and self.scheduler.running:
                self.scheduler.shutdown(wait=False)
            self.scheduler = None

    @staticmethod
    def get_command():
        return []

    @staticmethod
    def get_render_mode():
        return "vue", "dist/assets"

    def get_page(self):
        return []

    def get_form(self):
        return None, deepcopy(DEFAULTS)

    def get_api(self):
        return [
            {
                "path": "/" + name,
                "endpoint": method,
                "methods": [verb],
                "auth": "bear",
                "summary": label,
                "response_model": dict[str, object],
                "dependencies": [Depends(get_current_active_superuser)],
            }
            for name, method, verb, label in (
                ("view", self.view, "GET", "设置与处理记录"),
                ("catalog", self.library, "GET", "获取仓库官组"),
                ("action", self.action, "POST", "保存、导入、试匹配及记录操作"),
            )
        ]

    def _save_config(self, candidate, sites):
        cfg = configuration(candidate, {s for s in sites if sites[s]["active"]}, self.cfg["groups"])
        if cfg["enabled"] and not hasattr(ChainEventType, "ResourceDownload"):
            raise ValueError("此版本缺少下载前拦截事件")
        cfg["revision"] = self.cfg["revision"] + 1
        if self.update_config(cfg) is False:
            raise ValueError("保存设置失败")
        self.cfg, self.matcher = cfg, Matcher(cfg["groups"])
        # The custom settings endpoint bypasses MP's standard plugin reload.
        if self.get_state():
            eventmanager.enable_event_handler(type(self))
        else:
            eventmanager.disable_event_handler(type(self))
        self.save_data("valid_config", cfg)
        self.warning = ""

    def _history(self):
        return self.get_data("history") or []

    def _append(self, rows):
        if rows:
            self.save_data("history", kept(rows + self._history(), self.cfg["days"], self.cfg["limit"]))

    def cleanup(self):
        with self._lock:
            if not self.running:
                return
            old = self._history()
            new = kept(old, self.cfg["days"], self.cfg["limit"])
            if old != new:
                self.save_data("history", new)

    def _sites(self):
        try:
            return self.repo.sites()
        except Exception as exc:  # noqa: BLE001 - every lookup failure must enforce the binding
            logger.error(
                f"官组站点绑定：无法读取站点（{type(exc).__name__}），已命中的候选按无有效站点处理"
            )
            return {}

    def _match(self, ctx, active):
        torrent = getattr(ctx, "torrent_info", None)
        meta = getattr(ctx, "meta_info", None)
        return self.matcher.decide(
            getattr(meta, "resource_team", None),
            getattr(torrent, "title", None),
            getattr(torrent, "site", None),
            active,
        )

    @eventmanager.register(ChainEventType.ResourceSelection)
    def select(self, event):
        with self._lock:
            if not self.get_state() or not self.matcher.lookup:
                return
            data = event.event_data
            candidates = (
                data.updated_contexts
                if data.updated and data.updated_contexts is not None
                else data.contexts
            )
            sites = self._sites()
            active = {i for i in sites if sites[i]["active"]}
            accepted, blocked = [], {}
            for ctx in candidates or []:
                m = self._match(ctx, active)
                if not m["denied"]:
                    accepted.append(ctx)
                    continue
                torrent = getattr(ctx, "torrent_info", None)
                key = (
                    getattr(torrent, "site", None),
                    getattr(torrent, "page_url", None) or getattr(torrent, "title", None),
                    m["reason"],
                )
                if key in blocked:
                    blocked[key][1] += 1
                else:
                    blocked[key] = [ctx, 1, m]
            if blocked:
                data.updated_contexts, data.updated, data.source = accepted, True, self.plugin_name
                rows = []
                for ctx, count, match in blocked.values():
                    rows.append({**media_record(ctx, match, sites), "kind": "block", "count": count})
                self._append(rows)

    @eventmanager.register(DOWNLOAD_EVENTS)
    def intercept(self, event):
        with self._lock:
            data = event.event_data
            if not self.get_state() or data.cancel or not self.matcher.lookup:
                return
            sites = self._sites()
            match = self._match(data.context, {i for i in sites if sites[i]["active"]})
            if match["denied"]:
                data.cancel, data.source, data.reason = True, self.plugin_name, match["reason"]
                self._append([{**media_record(data.context, match, sites), "kind": "block"}])

    @eventmanager.register(EventType.DownloadAdded)
    def downloaded(self, event):
        with self._lock:
            data = event.event_data
            if not self.get_state() or not self.matcher.lookup:
                return
            if isinstance(data, dict):
                ctx, source = data.get("context"), data.get("source")
                event_key = data.get("idempotency_key")
                action = data.get("task_action")
            else:
                ctx, source = getattr(data, "context", None), getattr(data, "source", None)
                event_key = getattr(data, "idempotency_key", None)
                action = getattr(data, "task_action", None)
            if ctx is None or action == "reused":
                return
            if event_key and any(item.get("event_key") == event_key for item in self._history()):
                return
            sites = self._sites()
            match = self._match(ctx, {i for i in sites if sites[i]["active"]})
            if not match["groups"]:
                return
            row = {**media_record(ctx, match, sites), "kind": "download", "reason": "已添加下载"}
            if event_key:
                row["event_key"] = event_key
            if self.cfg["autofill"]:
                group = next(g for g in self.cfg["groups"] if g["id"] == match["groups"][0])
                if len(match["groups"]) != 1:
                    row["fill"] = "命中多个分类，保留订阅站点"
                elif match["denied"] or set(group["sites"]) != set(match["allowed"]):
                    row["fill"] = "绑定或来源站点无效"
                else:
                    try:
                        msg, changed = self.repo.fill(source_info(source), match["allowed"])
                        row["fill"] = msg + (row["allowed"] if changed else "")
                    except Exception as exc:  # noqa: BLE001 - retain the successful download record
                        logger.error(f"官组站点绑定：填充订阅站点失败（{type(exc).__name__}）")
                        row["fill"] = "写入失败，请查看系统日志"
            self._append([row])

    def view(self):
        with self._lock:
            sites = self.repo.sites()
            return JSONResponse(
                {
                    "config": self.cfg,
                    "sites": list(sites.values()),
                    "warning": self.warning,
                    "history": self._history(),
                    "filled": self.repo.filled(),
                },
                headers={"Cache-Control": "no-store"},
            )

    def library(self):
        try:
            response = requests.get(
                CATALOG_URL, timeout=(4, 8), proxies=getattr(settings, "PROXY", None)
            )
            response.raise_for_status()
            data = catalog(response.json())
            origin = "仓库"
        except (requests.RequestException, ValueError):
            data = None
            origin = "缓存"
        with self._lock:
            saved = self.get_data("catalog")
            if data is None:
                data = catalog(saved) if saved else bundled_catalog()
                origin = origin if saved else "随包快照"
            if data != saved:
                self.save_data("catalog", data)
            stamp = catalog_stamp(data)
            return JSONResponse(
                {
                    "rows": import_preview(self.cfg["groups"], data),
                    "version": data["version"],
                    "origin": origin,
                    "stamp": stamp,
                    "revision": self.cfg["revision"],
                },
                headers={"Cache-Control": "no-store"},
            )

    def action(self, body: dict):
        with self._lock:
            try:
                return self._act(body)
            except (ValueError, TypeError, KeyError) as exc:
                raise HTTPException(400, str(exc)) from exc

    def _act(self, body):
        if not self.running:
            raise HTTPException(503, "插件已停止，请刷新设置页")
        op = body.get("op")
        stale = body.get("revision") != self.cfg["revision"]
        if op == "save" and stale:
            raise HTTPException(409, "设置已被修改，请刷新后重试")
        if op == "save":
            candidate = body.get("config")
            if not isinstance(candidate, dict):
                raise ValueError("配置格式无效")
            self._save_config(candidate, self.repo.sites())
        elif op == "import":
            library = catalog(self.get_data("catalog") or bundled_catalog())
            if catalog_stamp(library) != body.get("stamp"):
                raise ValueError("规则库已更新，请重新打开选择页")
            groups, changes = import_groups(
                self.cfg["groups"], library, body.get("ids"), body.get("choices") or {}
            )
            if changes and stale:
                raise HTTPException(409, "设置已被修改，请刷新后重试")
            if changes:
                self._save_config({**self.cfg, "groups": groups}, self.repo.sites())
                self._append(
                    [
                        {
                            "id": uuid4().hex,
                            "kind": "import",
                            "time": time.time(),
                            "count": 1,
                            "title": "规则导入",
                            "reason": library["version"],
                            "changes": changes,
                        }
                    ]
                )
            return {"changes": changes}
        elif op == "preview":
            sites = self.repo.sites()
            cfg = configuration(body.get("config", self.cfg))
            m = Matcher(cfg["groups"]).decide(
                body.get("team"),
                body.get("title"),
                body.get("site"),
                {i for i in sites if sites[i]["active"]},
            )
            return {**m, "site_names": site_names(m["allowed"], sites)}
        elif op in ("clean_preview", "clean"):
            rows = self._history()
            days = number(body.get("days", self.cfg["days"]), "保留天数", 1, 365)
            limit = number(body.get("limit", self.cfg["limit"]), "记录上限", 1, 5000)
            new = kept(rows, days, limit)
            if op == "clean":
                self.save_data("history", new)
            return {"count": len(rows) - len(new)}
        elif op == "undo":
            self.repo.undo(number(body.get("id"), "订阅 ID", 1, 2**63 - 1))
        else:
            raise ValueError("未知操作")
        return {"success": True}

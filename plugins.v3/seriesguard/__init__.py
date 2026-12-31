"""MoviePilot 连载订阅保护。"""

import threading
import time
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.sdk.config import settings
from app.sdk.events import eventmanager
from app.sdk.logging import logger

try:
    from app.sdk.plugin import _PluginBase
except ModuleNotFoundError as exc:
    if exc.name != "app.sdk.plugin":
        raise
    from app.plugins import _PluginBase
from app.schemas.types import ChainEventType, EventType, MediaType
from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from . import ahead, recovery
from .guard import PERIODS, decide, eligible, field, identity, label, number


def subscriptions():
    try:
        from app.sdk.queries import list_subscriptions
    except ImportError:
        # 较早的 V3 尚未提供分页查询 SDK。
        from app.db.oper.subscribe import SubscribeOper

        yield from SubscribeOper().list()
        return
    page = 1
    while True:
        result = list_subscriptions(
            filters={"media_types": [MediaType.TV]}, page={"page": page, "count": 200}
        )
        yield from result.items
        if not result.has_next:
            return
        page += 1


DEFAULTS = {
    "enabled": False,
    "auto": True,
    "ahead": True,
    "days": 21,
    "pinned": [],
    "excluded": [],
    "daily": True,
    "scope": 0,
}
TZ = ZoneInfo(settings.TZ)
CHECK = getattr(ChainEventType, "SubscribeCompletionCheck", None)
REFRESH = getattr(ChainEventType, "SubscribeEpisodesRefresh", None)
UNSUPPORTED = "当前 MoviePilot 缺少 SubscribeCompletionCheck 事件，无法保护订阅。请升级主程序。"


class SeriesGuard(_PluginBase):
    plugin_name = "连载订阅保护"
    plugin_desc = "追平后暂缓完成，自动扫描订阅历史，勾选批量恢复漏追的剧集。"
    plugin_icon = "mediaplay.png"
    plugin_version = "2.4.0"
    plugin_author = "liuyunfz"
    author_url = "https://github.com/liuyunfz"
    plugin_config_prefix = "seriesguard_"
    plugin_order = 28
    auth_level = 2

    _lock = threading.RLock()
    _enabled = False

    def init_plugin(self, config=None):
        config = config or {}
        with self._lock:
            self.stop_service()
            self._stopped = threading.Event()
            self._progress = {}
            self._error = ""
            self._daily = config.get("daily", True)
            scope = number(config.get("scope"))
            self._scope = scope if scope in recovery.SCOPES else 0
            self._enabled = bool(config.get("enabled")) and CHECK is not None
            self._auto = config.get("auto", True)
            self._ahead = bool(config.get("ahead", True)) and REFRESH is not None
            days = number(config.get("days"))
            self._days = days if days in PERIODS else 21
            self._pinned = set(config.get("pinned") or [])
            self._excluded = set(config.get("excluded") or [])
            if config.get("enabled") and CHECK is None:
                logger.error(UNSUPPORTED)

    def get_state(self):
        return self._enabled

    def stop_service(self):
        with self._lock:
            self._enabled = False
            if hasattr(self, "_stopped"):
                self._stopped.set()

    @staticmethod
    def get_command():
        return []

    @staticmethod
    def get_render_mode():
        return "vue", "dist/assets"

    def get_form(self):
        return None, deepcopy(DEFAULTS)

    def get_page(self):
        return []

    def get_api(self):
        from app.api.dependencies.auth import get_current_active_superuser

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
                ("options", self.options, "GET", "读取可保护的剧集"),
                ("view", self.view, "GET", "查看扫描结果和保护记录"),
                ("progress", self.progress, "GET", "查看历史任务进度"),
                ("scan", self.scan_now, "POST", "扫描订阅历史"),
                ("restore", self.restore, "POST", "恢复选中的订阅"),
            )
        ]

    def get_service(self):
        if not self._enabled or not self._daily:
            return []
        last = self.get_data("scan") or {}
        kwargs = {"hour": 4, "minute": 10, "timezone": TZ, "coalesce": True}
        if last.get("days") != self._scope or last.get("version") != recovery.SCAN_VERSION:
            kwargs["next_run_time"] = datetime.now(TZ) + timedelta(seconds=30)
        return [
            {
                "id": "history",
                "name": "扫描疑似提前完成的剧集",
                "trigger": "cron",
                "kwargs": kwargs,
                "func": self._daily_scan,
            }
        ]

    def _daily_scan(self):
        if self._daily and self._enabled and not self._progress:
            self.scan_now()

    def scan_now(self):
        return self._start_job(None)

    def restore(self, body: dict):
        with self._lock:
            try:
                chosen = recovery.selection(self.get_data("scan"), body)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            return self._start_job(chosen)

    def _start_job(self, chosen):
        with self._lock:
            if not self._enabled:
                raise HTTPException(409, "请先启用连载订阅保护")
            if self._progress:
                raise HTTPException(409, "已有任务运行中，请稍后重试")
            self._error = ""
            self._progress = {"action": "扫描" if chosen is None else "恢复", "done": 0, "total": 0}
            worker = threading.Thread(
                target=copy_context().run,
                name="SeriesGuardHistory",
                daemon=True,
                args=(self._run_job, chosen, self._stopped, self._scope),
            )
            try:
                worker.start()
            except RuntimeError:
                self._progress = {}
                raise
            return {"started": True}

    def _store(self):
        from .host import Store

        return Store(self.chain)

    def _run_job(self, chosen, stopped, scope):
        def progress(done, total):
            with self._lock:
                if not stopped.is_set():
                    self._progress.update(done=done, total=total)

        try:
            store = self._store()
            if chosen is None:
                snapshot = recovery.scan(store, scope, TZ, stopped, progress, logger)
                with self._lock:
                    if snapshot and not stopped.is_set():
                        self.save_data("scan", snapshot)
            else:
                results = recovery.restore_batch(store, chosen, stopped, progress, logger, TZ)
                with self._lock:
                    if stopped.is_set():
                        return
                    snapshot = self.get_data("scan")
                    removed = {result["id"] for result in results if result["status"] != "失败"}
                    snapshot["rows"] = [row for row in snapshot["rows"] if row["id"] not in removed]
                    self.save_data("scan", snapshot)
                    self.save_data(
                        "report", {"date": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "rows": results}
                    )
        except Exception as exc:  # noqa: BLE001 - 后台任务失败时保留上次完整快照
            logger.error(f"连载保护历史任务未完成：{type(exc).__name__} {exc}")
            with self._lock:
                if not stopped.is_set():
                    self._error = "任务未完成，请查看日志，核对活动订阅后重新扫描"
        finally:
            with self._lock:
                if not stopped.is_set():
                    self._progress = {}

    @eventmanager.register([REFRESH] if REFRESH is not None else [])
    def refresh_episodes(self, event):
        try:
            ahead.refresh(self, event.event_data, time.time(), TZ, MediaType.TV.value)
        except Exception as exc:  # noqa: BLE001 - 推算失败不干扰 MP 原生搜索
            logger.warning(f"连载订阅保护未能预留下一批集数，沿用 MP 判断：{type(exc).__name__}")

    @eventmanager.register([CHECK] if CHECK is not None else [])
    def check_completion(self, event):
        data = event.event_data
        sub = field(data, "subscribe")
        if not self._enabled or field(data, "cancel") or not eligible(sub, MediaType.TV.value):
            return
        with self._lock:
            token = identity(sub)
            pinned = token in self._pinned
            if not self._enabled or token in self._excluded or not (self._auto or pinned):
                return
            key = f"watch:{sub.id}"
            try:
                old = self.get_data(key)
                if not isinstance(old, dict) or old.get("token") != token:
                    old = {}
                record = decide(sub, data.mediainfo, old, time.time(), self._days, pinned, TZ)
                if not record:
                    return
                ahead.remember(record, old)
                record["token"] = token
                if record != old:
                    self.save_data(key, record)
                reason = self._reason(record)
            except Exception as exc:  # noqa: BLE001 - 事件返回前必须保留受保护的订阅
                # 保留本次订阅，下一轮再试，避免临时读写故障造成不可逆的误完成。
                logger.error(f"连载订阅保护 #{sub.id} 检查失败：{exc}")
                reason = "检查失败，保留订阅等待下次重试"
            data.cancel = True
            data.source = self.plugin_name
            data.reason = reason

    @eventmanager.register([EventType.SubscribeComplete, EventType.SubscribeDeleted])
    def clear_watch(self, event):
        data = event.event_data
        sid = number(field(data, "subscribe_id"))
        if sid > 0:
            with self._lock:
                key = f"watch:{sid}"
                old = self.get_data(key)
                if isinstance(old, dict) and old.get("token") == identity(field(data, "subscribe_info")):
                    self.del_data(key)

    @staticmethod
    def _reason(record):
        reason = record["reason"]
        if record.get("deadline"):
            until = datetime.fromtimestamp(record["deadline"], TZ).strftime("%Y-%m-%d %H:%M")
            reason += f"，最早 {until} 可自动完成"
        return reason

    @staticmethod
    def _choices():
        return {identity(s): s for s in subscriptions() if eligible(s, MediaType.TV.value)}

    def options(self):
        items = (
            [
                {"title": label(s), "value": key, **recovery.artwork(s)}
                for key, s in self._choices().items()
            ]
            if CHECK
            else []
        )
        return JSONResponse(
            {
                "items": items,
                "periods": PERIODS,
                "scopes": recovery.SCOPES,
                "supports_ahead": REFRESH is not None,
                "warning": "" if CHECK else UNSUPPORTED,
            },
            headers={"Cache-Control": "no-store"},
        )

    def progress(self):
        # 后台识别可能耗时较长，轮询时无需重新读取所有订阅和历史快照。
        with self._lock:
            return JSONResponse(self._progress, headers={"Cache-Control": "no-store"})

    def view(self):
        watches = []
        if self._enabled:
            choices = self._choices()
            for item in self.get_data() or []:
                record = item.value
                if not item.key.startswith("watch:") or not isinstance(record, dict):
                    continue
                token = record.get("token")
                sub = choices.get(token)
                if not sub or token in self._excluded or not (self._auto or token in self._pinned):
                    continue
                watches.append(
                    {
                        "title": label(sub),
                        "id": sub.id,
                        "name": sub.name,
                        "season": sub.season,
                        "year": field(sub, "year"),
                        "pinned": token in self._pinned,
                        **recovery.artwork(sub),
                        "since": record["since"],
                        "total": record["total"],
                        "target": sub.total_episode
                        if self._ahead
                        and sub.state in ("R", "N")
                        and sub.total_episode == (record.get("ahead") or {}).get("target")
                        else None,
                        "reason": self._reason(record),
                    }
                )
        with self._lock:
            snapshot = self.get_data("scan")
            report = self.get_data("report")
            progress = dict(self._progress)
        if snapshot:
            snapshot = {
                **snapshot,
                "rows": [{k: v for k, v in row.items() if k != "stamp"} for row in snapshot["rows"]],
            }
        if report:
            report = {**report, "rows": [dict(row) for row in report["rows"]]}
        # 旧扫描恢复后可能已写入空值。只在返回副本中补图，保留原记录。
        legacy = [
            row
            for data in (snapshot, report)
            if data
            for row in data["rows"]
            if not row.get("poster") or not row.get("backdrop")
        ]
        if legacy:
            try:
                recovery.fill_old_artwork(self._store(), legacy)
            except Exception as exc:  # noqa: BLE001 - 旧版快照无图也可正常操作
                logger.warning(f"连载保护读取历史图片失败：{type(exc).__name__}")
        return JSONResponse(
            {
                "enabled": self._enabled,
                "daily": self._daily,
                "auto": self._auto,
                "ahead": self._ahead,
                "days": self._days,
                "scope": self._scope,
                "warning": UNSUPPORTED if not CHECK else self._error,
                "scan": snapshot,
                "report": report,
                "progress": progress,
                "watches": sorted(watches, key=lambda r: r["since"], reverse=True),
            },
            headers={"Cache-Control": "no-store"},
        )

"""MoviePilot 连载订阅保护。"""

import threading
import time
from datetime import datetime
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


TZ = ZoneInfo(settings.TZ)
CHECK = getattr(ChainEventType, "SubscribeCompletionCheck", None)
UNSUPPORTED = "当前 MoviePilot 缺少 SubscribeCompletionCheck 事件，无法保护订阅。请升级主程序。"


class SeriesGuard(_PluginBase):
    plugin_name = "连载订阅保护"
    plugin_desc = "追平周更剧后暂缓自动完成，支持按季长期保留和排除。"
    plugin_icon = "mediaplay.png"
    plugin_version = "2.0.0"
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
            self._enabled = bool(config.get("enabled")) and CHECK is not None
            self._auto = config.get("auto", True)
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

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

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

    def get_form(self):
        defaults = {"enabled": False, "auto": True, "days": 21, "pinned": [], "excluded": []}
        if CHECK is None:
            return [{"component": "VAlert", "props": {"type": "error"}, "text": UNSUPPORTED}], defaults
        items = [{"title": label(s), "value": key} for key, s in self._choices().items()]
        select = {
            "items": items,
            "multiple": True,
            "chips": True,
            "closable-chips": True,
            "clearable": True,
            "persistent-hint": True,
        }
        fields = [
            ("VSwitch", {"model": "enabled", "label": "启用连载订阅保护"}),
            (
                "VSwitch",
                {
                    "model": "auto",
                    "label": "自动保护普通剧集订阅",
                    "hint": "关闭后仅保护长期保留名单中的订阅。",
                    "persistent-hint": True,
                },
            ),
            (
                "VSelect",
                {
                    "model": "days",
                    "label": "追平后的观察期",
                    "items": [{"title": f"{n} 天", "value": n} for n in PERIODS],
                    "hint": "追平新的总集数后重新计时。已完结的剧和已播出后续季的旧季通常直接放行。",
                    "persistent-hint": True,
                },
            ),
            (
                "VAutocomplete",
                {
                    **select,
                    "model": "pinned",
                    "label": "长期保留",
                    "hint": "适合不定期更新的剧。即使数据源标注完结也保留，直到移出名单。",
                },
            ),
            (
                "VAutocomplete",
                {
                    **select,
                    "model": "excluded",
                    "label": "排除订阅",
                    "hint": "优先级最高，交由 MoviePilot 正常判断完成。",
                },
            ),
        ]
        return [
            {
                "component": "VForm",
                "content": [
                    {"component": kind, "props": {"class": "mb-4", **props}} for kind, props in fields
                ]
                + [
                    {
                        "component": "VAlert",
                        "props": {"variant": "tonal", "type": "info"},
                        "text": "电影、特别篇、洗版和手动总集数订阅不参与保护。插件不会改写总集数或恢复历史订阅。",
                    }
                ],
            }
        ], defaults

    def get_page(self):
        if not self.get_state():
            return [
                {
                    "component": "VAlert",
                    "props": {"type": "warning"},
                    "text": UNSUPPORTED if CHECK is None else "连载订阅保护未启用",
                }
            ]
        choices = self._choices()
        rows = []
        for item in sorted(
            self.get_data() or [], key=lambda row: (row.value or {}).get("since", 0), reverse=True
        ):
            record = item.value
            if not item.key.startswith("watch:") or not isinstance(record, dict):
                continue
            token = record.get("token")
            sub = choices.get(token)
            if not sub or token in self._excluded or not (self._auto or token in self._pinned):
                continue
            since = datetime.fromtimestamp(record["since"], TZ).strftime("%Y-%m-%d %H:%M")
            rows.append(
                {
                    "component": "VListItem",
                    "content": [
                        {"component": "VListItemTitle", "text": label(sub)},
                        {
                            "component": "VListItemSubtitle",
                            "props": {"class": "text-wrap"},
                            "text": f"{since} 追平 {record['total']} 集 · {self._reason(record)}",
                        },
                    ],
                }
            )
        return [
            {
                "component": "VCard",
                "props": {"variant": "outlined"},
                "content": [
                    {"component": "VCardTitle", "text": f"最近暂缓完成的订阅 · {len(rows)}"},
                    {
                        "component": "VCardText",
                        "text": "显示上次拦截时的判断。到期后由 MP 下次检查决定是否完成。"
                        if rows
                        else "暂未拦截自动完成。追平当前集数后，受保护的订阅会出现在这里。",
                    },
                    {"component": "VList", "content": rows},
                ],
            }
        ]

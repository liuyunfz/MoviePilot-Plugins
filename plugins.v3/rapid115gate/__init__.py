"""MoviePilot 115 秒传门禁。"""

try:
    from app.sdk.plugin import _PluginBase
except ModuleNotFoundError as exc:
    if exc.name != "app.sdk.plugin":
        raise
    # V3.0.0–3.0.2 仍由 app.plugins 提供插件基类。
    from app.plugins import _PluginBase

from . import ui
from .gate import Gate, Policy
from .host import Host, logger


class Rapid115Gate(_PluginBase):
    plugin_name = "115 秒传门禁"
    plugin_desc = "选择 MP 整理目录，保护内置 115 和 CD2，大文件未命中秒传时延后重试。"
    plugin_icon = "clouddisk.png"
    plugin_version = "2.2.0"
    plugin_author = "liuyunfz"
    author_url = "https://github.com/liuyunfz"
    plugin_config_prefix = "rapid115gate_"
    plugin_order = 29
    auth_level = 2
    _saved = None
    _host = None
    _error = ""

    def init_plugin(self, config=None):
        self.stop_service()
        self._saved = config
        self._error = ""
        if not config or not config.get("enabled"):
            return
        try:
            from operator import eq

            from app.application.storage import StorageHelper

            policy = Policy.read(config, getattr(StorageHelper(), "is_same_storage", eq))
            host = Host(Gate(policy, self.get_config, logger, self.get_data_path), self)
            host.install()
            self._host = host
            logger.info(
                f"【秒传门禁】已启用，接管 {policy.description()}，"
                f"最多重试 {policy.retries} 次，间隔 {policy.first}–{policy.cap} 分钟"
            )
        except (ValueError, TypeError, ImportError, AttributeError, KeyError) as exc:
            self._error = f"门禁未启用，请检查版本与路径设置 ({type(exc).__name__})"
            logger.error(f"【秒传门禁】{self._error}")

    def get_state(self):
        return self._host is not None

    def stop_service(self):
        if self._host:
            self._host.stop()
            self._host = None

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

    def get_service(self):
        return self._host.services() if self._host else []

    def get_page(self):
        return ui.page(self._host, self._error)

    def get_form(self):
        from app.application.directory import DirectoryHelper
        from app.application.storage import StorageHelper

        return ui.form(DirectoryHelper, StorageHelper, logger, self._saved)

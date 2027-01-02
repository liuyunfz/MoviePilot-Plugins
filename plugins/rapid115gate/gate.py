"""115 初始化本身会创建远端文件。一次命中直接作为本次整理的结果。"""

import hashlib
import random
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from operator import eq
from pathlib import Path
from threading import Lock

MIB = 1024 * 1024


class Miss(Exception):
    """可以重新尝试初始化，绝不交给普通上传。"""


class Review(Exception):
    """不能证明重放安全，保留源文件。"""


def number(value, default, low, high):
    try:
        return min(high, max(low, int(value)))
    except (ValueError, TypeError, OverflowError):
        return default


def absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or ".." in Path(value).parts:
        raise ValueError("请选择不含 .. 的绝对路径")
    return Path("/" + value.lstrip("/"))


@dataclass(frozen=True)
class Scope:
    kind: str
    storage: str
    source: Path | None
    target: Path
    same_storage: Callable[[str, str], bool]

    @classmethod
    def read(cls, value, same_storage):
        if not isinstance(value, dict) or value.get("kind") not in ("builtin", "cd2"):
            raise ValueError("请选择有效的整理目录")
        storage = value.get("storage")
        if not isinstance(storage, str) or not storage:
            raise ValueError("整理目录缺少目标存储")
        return cls(
            value["kind"],
            storage,
            absolute(value["source"]) if value.get("source") else None,
            absolute(value.get("target")),
            same_storage,
        )

    def matches(self, source, storage, target):
        return (
            target.is_relative_to(self.target)
            and self.same_storage(self.storage, storage)
            and (not self.source or Path(source).is_relative_to(self.source))
        )


@dataclass(frozen=True)
class Policy:
    limit: int
    retries: int
    first: int
    cap: int
    mount: Path | None
    remote: Path | None
    account: str
    scope: Scope | None

    @classmethod
    def read(cls, config, same_storage=eq):
        selection = config.get("scope")
        scope = None
        mount = None
        root = Path("/")
        if selection is None or selection == "manual":
            # 兼容旧版手填映射。明确选择其他范围后忽略隐藏的旧字段。
            raw = (config.get("mount") or "").strip()
            if raw:
                mount = absolute(raw)
                root = absolute((config.get("remote") or "/").strip())
        elif selection != "all":
            scope = Scope.read(selection, same_storage)
            if scope.kind == "cd2":
                mount = scope.target
                value = (config.get("cloud_path") or "").strip() or selection.get("suggested")
                root = absolute(value) if value else None
        if mount == Path("/"):
            raise ValueError("CD2 挂载目录不能是根目录")
        first = number(config.get("first"), 5, 1, 1440)
        return cls(
            number(config.get("limit"), 10240, 0, 1048576) * MIB,
            number(config.get("retries"), 10, 0, 30),
            first,
            number(config.get("cap"), 240, first, 1440),
            mount,
            root,
            (config.get("account") or "").strip(),
            scope,
        )

    def interval(self, retry):
        return min(self.first * 2 ** (retry - 1), self.cap)

    def delay(self, retry):
        # 已达上限后依然错峰，避免同一批新剧集中请求。
        minutes = self.interval(retry)
        return max(60, round(minutes * 60 * random.uniform(0.9, 1)))

    def mapping(self, storage):
        # 保留旧版重试记录的格式，选定整理目录后额外固定源、存储和目标。
        if self.scope:
            return [
                self.scope.kind,
                self.scope.storage,
                str(self.scope.source),
                str(self.scope.target),
                str(self.remote),
                self.account if self.mount else "",
            ]
        return [str(self.mount), str(self.remote), self.account] if storage == "local" else []

    def description(self):
        if self.scope:
            entry = f"{self.scope.source or '本地'} → {self.scope.storage} · {self.scope.target}"
            if self.mount:
                entry += f" → 115 {self.remote or '未选择目录，暂停整理'}"
            return entry
        if self.mount:
            return f"全部内置 115，CD2 本地挂载 {self.mount} → 115 {self.remote}"
        return "全部内置 115"

    def route(self, item, storage, operator, path, mode):
        if item.storage != "local" or mode not in ("copy", "move"):
            return None
        if self.scope and not self.scope.matches(item.path, storage, path):
            return None
        schema = getattr(operator, "schema", None)
        native = storage == "u115" or getattr(schema, "value", schema) == "u115"
        if native:
            return "115"
        if self.scope and self.scope.kind == "builtin":
            return "115"
        if self.mount and path.is_relative_to(self.mount):
            if storage == "local":
                return None if Path(item.path).is_relative_to(self.mount) else "CD2"
            if self.scope:
                return "CD2"
        return None


def identity(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise Review("源路径不是普通文件")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=512)
def digests(path, version):
    # 与 MP 的 115 上传保持一致。流式扫描一次，同时得到文件和前 128 MiB 摘要。
    sha = hashlib.sha1()
    prefix = None
    total = 0
    with path.open("rb") as stream:
        while chunk := stream.read(4 * MIB):
            sha.update(chunk)
            total += len(chunk)
            if total == 128 * MIB:
                prefix = sha.hexdigest()
    if total != version[2] or identity(path) != version:
        raise Review("计算摘要时源文件发生变化")
    return sha.hexdigest(), prefix or sha.hexdigest()


def init_upload(pan, path, version, cid, name):
    sha, prefix = digests(path, version)
    data = {
        "file_name": name,
        "file_size": version[2],
        "target": f"U_1_{cid}",
        "fileid": sha,
        "preid": prefix,
    }
    for round_index in range(2):
        if identity(path) != version:
            raise Review("初始化前源文件发生变化")
        response = pan._request_api("POST", "/open/upload/init", data=data.copy(), retry_limit=0)
        if not isinstance(response, dict) or response.get("state") not in (True, 1):
            raise Miss("115 初始化失败，请检查授权或限流")
        result = response.get("data")
        if not isinstance(result, dict):
            raise Miss("115 未返回初始化结果")
        if str(result.get("status")) == "2":
            return result
        if str(result.get("code")) not in ("700", "701"):
            if str(result.get("status")) == "1":
                return None
            raise Miss("115 返回未知上传状态")
        match = re.fullmatch(r"(\d{1,20})-(\d{1,20})", str(result.get("sign_check")))
        if round_index or not match or not result.get("sign_key"):
            raise Miss("115 二次校验参数异常")
        start, end = map(int, match.groups())
        if not 0 <= start <= end < version[2] or end - start >= 8 * MIB:
            raise Miss("115 二次校验区间异常")
        with path.open("rb") as stream:
            stream.seek(start)
            block = stream.read(end - start + 1)
        if len(block) != end - start + 1:
            raise Review("二次校验读取不完整")
        data.update(
            pick_code=result.get("pick_code"),
            sign_key=result["sign_key"],
            sign_val=hashlib.sha1(block).hexdigest().upper(),
        )


def confirm(pan, remote, receipt, size):
    # 只重查元数据，绝不为同一回执重新发起初始化。
    for wait in (0, 0.5, 1.5):
        if wait:
            time.sleep(wait)
        item = pan.get_item_strict(remote)
        if (
            item
            and item.type == "file"
            and item.name == remote.name
            and item.size == size
            and receipt.get("file_id")
            and str(item.fileid) == str(receipt["file_id"])
        ):
            return item
    raise Review("已秒传但目标 ID 或大小未确认，请核对云端")


class Gate:
    def __init__(self, policy, get_pan, logger):
        self.policy = policy
        self.get_pan = get_pan
        self.logger = logger
        self._locks = [Lock() for _ in range(32)]

    def transfer(
        self,
        original,
        fileitem,
        target_storage,
        source_oper,
        target_oper,
        target_file,
        transfer_type,
    ):
        args = (
            fileitem,
            target_storage,
            source_oper,
            target_oper,
            target_file,
            transfer_type,
        )
        policy = self.policy
        route = policy.route(fileitem, target_storage, target_oper, target_file, transfer_type)
        if not route:
            return original(*args)
        path = Path(fileitem.path)
        if ".." in target_file.parts or not target_file.is_absolute():
            raise Review("目标路径无效")
        if route == "CD2" and not policy.remote:
            raise Review("请先在插件设置中选择对应的 115 网盘目录")
        remote = policy.remote / target_file.relative_to(policy.mount) if route == "CD2" else target_file
        with self._locks[hash(remote) % len(self._locks)]:
            version = identity(path)
            size = version[2]
            if (fileitem.size is not None and size != fileitem.size) or (
                getattr(fileitem, "modify_time_ns", None) is not None
                and fileitem.modify_time_ns != version[3]
            ):
                raise Review("源文件大小或修改时间已变化")
            label = f"【秒传门禁】{route} {path.name} → {target_file} ({size / MIB:.1f} MiB)"
            # 内置小文件本身会先尝试秒传。CD2 挂载写入前仍要主动判断。
            if size <= policy.limit and route == "115":
                self.logger.info(f"{label} 未超过门槛，沿用 MP 先秒传后上传")
                return original(*args)
            self.logger.info(f"{label} 开始检查，门槛 {policy.limit // MIB} MiB")
            try:
                pan = self.get_pan(policy.account) if route == "CD2" else target_oper
                if getattr(pan, "_limit_until", 0) > time.time():
                    raise Miss("115 风控冷却中")
                if pan.get_item_strict(remote):
                    raise Review("云端目标已存在，拒绝重复创建")
                folder = pan.get_folder(remote.parent)
                if not folder or folder.type != "dir":
                    raise Miss("115 目标目录不可用")
                cid = folder.fileid or ("0" if remote.parent == Path("/") else None)
                if cid is None:
                    raise Miss("115 目标目录缺少 ID")
                receipt = init_upload(pan, path, version, cid, remote.name)
            except (Miss, Review):
                raise
            except Exception as exc:
                raise Miss(f"115 检查失败 ({type(exc).__name__})") from exc
            if identity(path) != version:
                raise Review("源文件发生变化，请核对远端结果")
            if receipt is None:
                if size > policy.limit:
                    raise Miss("未命中秒传，已拦截普通上传")
                self.logger.info(f"{label} 未命中且未超过门槛，允许普通上传")
                return original(*args)
            try:
                item = confirm(pan, remote, receipt, size)
                if route == "CD2":
                    # V3 跨存储移动会先执行 copy。远端 CD2 必须确认目标后才交回宿主。
                    mounted = target_oper.get_item_strict(target_file)
                    if not mounted and transfer_type == "copy" and target_storage == "local":
                        # 云端已核对 ID 和大小。复制时保留源文件，按挂载位置返回回执。
                        self.logger.warning(f"{label} 云端已确认，CD2 尚未刷新，刮削可能需要稍后补跑")
                        item = item.model_copy(
                            update={
                                "storage": "local",
                                "path": str(target_file),
                                "fileid": None,
                                "pickcode": None,
                            }
                        )
                    else:
                        if not mounted or mounted.type != "file" or mounted.size != size:
                            raise Review("已秒传，CD2 挂载尚未同步，请刷新目录后核对")
                        if target_storage != "local" and (
                            not policy.scope.same_storage(mounted.storage, target_storage)
                            or Path(mounted.path) != target_file
                        ):
                            raise Review("CD2 返回的存储或文件路径不匹配")
                        item = mounted
                if identity(path) != version:
                    raise Review("秒传后源文件发生变化")
                if transfer_type == "move" and not source_oper.delete(fileitem):
                    raise Review("已秒传，源文件删除未确认")
            except Review:
                raise
            except Exception as exc:
                raise Review(f"秒传结果待核对 ({type(exc).__name__})") from exc
            self.logger.info(f"{label} 秒传成功，已确认目标")
            return item, ""


class Hooks:
    """仅替换当前宿主入口，卸载时不覆盖后安装的其他插件。"""

    def __init__(self, gate, plugin):
        self.gate = gate
        self.plugin = plugin
        self.active = False
        self._hooks = []

    def install(self):
        from app.modules.filemanager.transhandler import TransHandler

        try:
            self.bind()
            self.patch(
                TransHandler,
                "_TransHandler__transfer_command",
                self.command,
                static=True,
            )
            self.active = True
        except Exception:
            self.stop()
            raise

    def patch(self, cls, name, handler, static=False):
        raw = vars(cls)[name]
        if static != isinstance(raw, staticmethod):
            raise TypeError(name)
        original = getattr(cls, name)

        def wrapper(*args, **kwargs):
            if self.active:
                return handler(original, *args, **kwargs)
            return original(*args, **kwargs)

        replacement = staticmethod(wrapper) if static else wrapper
        setattr(cls, name, replacement)
        self._hooks.append((cls, name, raw, replacement))

    def stop(self):
        self.active = False
        for cls, key, original, replacement in reversed(self._hooks):
            if vars(cls).get(key) is replacement:
                setattr(cls, key, original)
        self._hooks.clear()

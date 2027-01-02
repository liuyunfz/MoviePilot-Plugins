"""115 初始化本身会创建远端文件。一次命中直接作为本次整理的结果。"""

import hashlib
import random
import re
import sqlite3
import stat
import time
from collections.abc import Callable
from contextlib import closing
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
                root = absolute(config["cd2_root"].strip()) if config.get("cd2_root") else None
        elif selection != "all":
            scope = Scope.read(selection, same_storage)
            if scope.kind == "cd2":
                mount = scope.target
                # 独立存储的路径已经包含 CD2 盘名。旧 cloud_path 是 115 内部路径，不得复用。
                if scope.storage == "local":
                    root = absolute(config["cd2_root"].strip()) if config.get("cd2_root") else None
                else:
                    root = scope.target
        if mount and (not root or root == Path("/")):
            root = None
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
                "cd2-grpc" if self.mount else "",
            ]
        return [str(self.mount), str(self.remote), "cd2-grpc"] if storage == "local" else []

    def compatible_retry(self, old, storage, reason):
        if old == self.mapping(storage):
            return True
        # 旧版 2.1.0 找不到 MP 115 账号时还未发出初始化。只接续同一独立 CD2 目标。
        if (
            not self.scope
            or self.scope.kind != "cd2"
            or self.scope.storage == "local"
            or reason != "CD2 未匹配已授权的 MP 115 存储实例"
        ):
            return False
        return (
            self.scope.same_storage(self.scope.storage, storage)
            and isinstance(old, list)
            and len(old) == 6
            and old[:4] == self.mapping(storage)[:4]
        )

    def description(self):
        if self.scope:
            entry = f"{self.scope.source or '本地'} → {self.scope.storage} · {self.scope.target}"
        else:
            entry = "全部内置 115"
        if self.mount:
            if not self.scope:
                entry += f"，本地挂载 {self.mount}"
            if not self.scope or self.scope.storage == "local":
                entry += f" → CD2 {self.remote or '目录待选择'}"
            else:
                entry += "（CD2 原生秒传）"
        return entry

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


_digest_locks = [Lock() for _ in range(64)]


def digest_record(directory, key, value=None):
    # 单独保存最近 512 个文件的摘要，缓存锁只覆盖查询和写入，不在扫描文件期间持有数据库锁。
    with closing(sqlite3.connect(directory / "digests.sqlite", timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS hashes (identity TEXT UNIQUE, sha TEXT, prefix TEXT)")
        if value is None:
            row = db.execute("SELECT sha, prefix FROM hashes WHERE identity=?", (key,)).fetchone()
            if row and all(re.fullmatch("[0-9a-f]{40}", x or "") for x in row):
                return row
        else:
            db.execute("INSERT OR REPLACE INTO hashes VALUES (?,?,?)", (key, *value))
            db.execute(
                "DELETE FROM hashes WHERE rowid IN (SELECT rowid FROM hashes ORDER BY rowid DESC LIMIT -1 OFFSET 512)"
            )
    return None


def init_upload(pan, path, version, cid, name, hashes):
    sha, prefix = hashes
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
    def __init__(self, policy, get_config, logger, data_path=None):
        self.policy = policy
        self.get_config = get_config
        self.data_path = data_path
        self.logger = logger
        self._locks = [Lock() for _ in range(32)]

    def hashes(self, path, version):
        # lru_cache 允许并发重复计算。按源文件加锁，跨目标和两条链路复用一次扫描。
        with _digest_locks[hash(version) % len(_digest_locks)]:
            if identity(path) != version:
                raise Review("摘要读取前源文件已变化")
            key = str(version)
            directory = None
            if self.data_path:
                try:
                    directory = self.data_path()
                    result = digest_record(directory, key)
                    if result:
                        self.logger.info(f"【秒传门禁】{path.name} 复用 SHA1 摘要")
                        return result
                except (OSError, sqlite3.Error, ValueError):
                    directory = None
                    self.logger.warning("【秒传门禁】摘要缓存不可用，仅使用内存缓存")
            result = digests(path, version)
            if directory:
                try:
                    digest_record(directory, key, result)
                except (OSError, sqlite3.Error):
                    self.logger.warning("【秒传门禁】摘要缓存写入失败")
            return result

    def cd2_transfer(self, operator, remote, path, version):
        from .cd2 import rapid

        rapid(operator, self.get_config, remote, path, version, self.hashes, self.logger)

    def builtin_transfer(self, pan, remote, path, version):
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
        receipt = init_upload(pan, path, version, cid, remote.name, self.hashes(path, version))
        if receipt is None:
            raise Miss("未命中秒传，已拦截普通上传")
        try:
            return confirm(pan, remote, receipt, version[2])
        except Review:
            raise
        except Exception as exc:
            raise Review("115 秒传回执待确认") from exc

    def cd2_result(self, operator, storage, target, size):
        for delay in (0, 0.5, 1.5):
            if delay:
                time.sleep(delay)
            item = operator.get_item_strict(target)
            if (
                item
                and item.type == "file"
                and item.size == size
                and Path(item.path) == target
                and (storage == "local" or self.policy.scope.same_storage(item.storage, storage))
            ):
                return item
        raise Review("云端已秒传，CD2 目标尚未同步或存储不匹配，请刷新后核对")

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
        remote = target_file
        if route == "CD2" and policy.remote:
            remote = policy.remote / target_file.relative_to(policy.mount)
        with self._locks[hash(remote) % len(self._locks)]:
            version = identity(path)
            size = version[2]
            if (fileitem.size is not None and size != fileitem.size) or (
                getattr(fileitem, "modify_time_ns", None) is not None
                and fileitem.modify_time_ns != version[3]
            ):
                raise Review("源文件大小或修改时间已变化")
            label = f"【秒传门禁】{route} {path.name} → {target_file} ({size / MIB:.1f} MiB)"
            # 门槛内交给原存储完成秒传与回落，避免插件预检后由存储再次计算整文件摘要。
            if size <= policy.limit:
                self.logger.info(f"{label} 未超过门槛，沿用原存储上传流程")
                return original(*args)
            self.logger.info(f"{label} 开始检查，门槛 {policy.limit // MIB} MiB")
            try:
                if route == "CD2":
                    if not policy.remote:
                        raise Review("请先选择本地挂载对应的 CD2 目录（含盘名）")
                    self.cd2_transfer(target_oper, remote, path, version)
                else:
                    item = self.builtin_transfer(target_oper, remote, path, version)
            except Review:
                raise
            except Exception as exc:
                try:
                    unchanged = identity(path) == version
                except OSError:
                    unchanged = False
                if not unchanged:
                    raise Review("检查期间源文件已变化，停止重试") from exc
                if isinstance(exc, Miss):
                    raise
                raise Miss(f"{route} 检查失败 ({type(exc).__name__})") from exc
            try:
                if route == "CD2":
                    item = self.cd2_result(target_oper, target_storage, target_file, size)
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

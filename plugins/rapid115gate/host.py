"""V2 没有持久整理步骤，保存原任务并在到期后交回 MP 队列。"""

import time
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from threading import RLock

from app.log import logger
from fastapi.encoders import jsonable_encoder

from .gate import Hooks, Miss, Review, identity


def get_pan(account):
    from app.modules.filemanager.storages.u115 import U115Pan

    return U115Pan()


def snapshot(task):
    data = task.model_dump(mode="json", exclude={"meta", "mediainfo", "transfer_batch_id"})
    data["meta"] = jsonable_encoder(vars(task.meta))
    data["mediainfo"] = jsonable_encoder(task.mediainfo.to_dict())
    data["background"] = True
    return data


def restore(data):
    from app.core.context import MediaInfo
    from app.core.meta import MetaBase
    from app.schemas import TransferTask
    from app.schemas.types import MediaType

    meta = MetaBase("")
    vars(meta).update(data["meta"])
    if isinstance(meta.type, str):
        meta.type = MediaType(meta.type)
    media = MediaInfo()
    media.from_dict(data["mediainfo"])
    return TransferTask(**{**data, "meta": meta, "mediainfo": media})


class Host(Hooks):
    def bind(self):
        from app.chain.transfer import TransferChain
        from app.modules.filemanager.transhandler import TransHandler

        self.lock = RLock()
        self.current = ContextVar("rapid115_task", default=None)
        self.pending = self.plugin.get_data("pending") or {}
        self.queued = {}
        self.patch(TransferChain, "_TransferChain__handle_transfer", self.handle)
        self.patch(TransHandler, "transfer_media", self.protect)
        self.patch(TransHandler, "_TransHandler__transfer_file", self.no_predelete)

    def services(self):
        return [
            {
                "id": "retry",
                "name": "重试 115 秒传",
                "trigger": "interval",
                "kwargs": {"seconds": 30, "max_instances": 1, "coalesce": True},
                "func": self.tick,
            }
        ]

    def status(self):
        with self.lock:
            records = sorted(self.pending.items(), key=lambda p: p[1]["due"])[:100]
            return len(self.pending), [
                (
                    Path(path).name,
                    record["retry"],
                    datetime.fromtimestamp(record["due"]).strftime("%m-%d %H:%M:%S"),
                    record["reason"],
                )
                for path, record in records
            ]

    def protect(self, original, handler, *args, **kwargs):
        # V2 会在执行命令前删除同名文件或旧版本。保护范围内的大文件禁用预删除。
        if not args and not kwargs.get("preview"):
            item = kwargs["fileitem"]
            policy = self.gate.policy
            if (
                policy.route(
                    item,
                    kwargs["target_storage"],
                    kwargs["target_oper"],
                    kwargs["target_path"],
                    kwargs["transfer_type"],
                )
                and item.type == "file"
                and identity(Path(item.path))[2] > policy.limit
            ):
                kwargs["overwrite_mode"] = "never"
        return original(handler, *args, **kwargs)

    def no_predelete(self, original, handler, *args, **kwargs):
        # 附加文件与其他插件可绕过 overwrite_mode 并强制指定 over_flag。
        if kwargs.get("over_flag"):
            item = kwargs["fileitem"]
            policy = self.gate.policy
            if (
                policy.route(
                    item,
                    kwargs["target_storage"],
                    kwargs["target_oper"],
                    kwargs["target_file"],
                    kwargs["transfer_type"],
                )
                and identity(Path(item.path))[2] > policy.limit
            ):
                kwargs["over_flag"] = False
        return original(handler, *args, **kwargs)

    def handle(self, original, chain, task, callback=None):
        if task.preview or task.fileitem.storage != "local" or not callback:
            return original(chain, task, callback)
        path = task.fileitem.path
        with self.lock:
            context = {"task": task, "retry": path in self.queued}
        token = self.current.set(context)

        def finish(current, info):
            if context.get("waiting") and not info.success:
                # 等待不是终态。释放作业视图，不产生多条失败历史和通知。
                chain.jobview.remove_task(current.fileitem)
                return False, info.message
            return callback(current, info)

        try:
            return original(chain, task, finish)
        finally:
            self.current.reset(token)
            with self.lock:
                self.queued.pop(path, None)
                if not context.get("waiting") and (context.get("used") or context.get("retry")):
                    self.remove(path)

    def remove(self, path):
        if self.pending.pop(path, None) is not None:
            self.plugin.save_data("pending", self.pending)

    def command(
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
        policy = self.gate.policy
        path = fileitem.path
        context = self.current.get()
        if not policy.route(fileitem, target_storage, target_oper, target_file, transfer_type):
            if context and context.get("retry") and context["task"].fileitem.path == path:
                return None, "【秒传门禁】重试目标或整理方式已变化，停止处理"
            return original(*args)
        task = context["task"] if context else None
        can_retry = task is not None and task.fileitem.path == path
        target = [
            target_storage,
            str(target_file),
            transfer_type,
            *self.mapping(target_storage),
        ]
        record = None
        try:
            version = list(identity(Path(path)))
            if can_retry:
                with self.lock:
                    context["used"] = True
                    record = self.pending.get(path)
                    if record:
                        if record["target"] != target or record["version"] != version:
                            raise Review("源文件或整理目标已变化，旧重试已停止")
                        if record["due"] > time.time():
                            context["waiting"] = True
                            return None, "【秒传门禁】已在退避队列，跳过重复整理"
            return self.gate.transfer(original, *args)
        except Miss as exc:
            retry = (record["retry"] if record else 0) + 1
            if can_retry and retry <= policy.retries:
                delay = policy.delay(retry)
                due = time.time() + delay
                entry = {
                    "target": target,
                    "version": version,
                    "retry": retry,
                    "due": due,
                    "reason": str(exc),
                    "task": snapshot(task),
                }
                with self.lock:
                    self.pending[path] = entry
                    self.plugin.save_data("pending", self.pending)
                    context["waiting"] = True
                message = (
                    f"【秒传门禁】{path} {exc}，第 {retry}/{policy.retries} 次重试"
                    f"将在 {delay} 秒后执行 ({datetime.fromtimestamp(due):%F %T})"
                )
                logger.warning(message)
                return None, message
            reason = f"已达 {policy.retries} 次重试上限" if can_retry else "无独立文件任务，请手动重试"
            message = f"【秒传门禁】{path} {exc}，{reason}"
        except Review as exc:
            message = f"【秒传门禁】{path} {exc}"
        logger.error(message)
        return None, message

    def mapping(self, storage):
        policy = self.gate.policy
        if policy.scope:
            return policy.mapping(storage)
        return [str(policy.mount), str(policy.remote)]

    def tick(self):
        from app.chain.transfer import TransferChain

        with self.lock:
            for path, record in list(self.pending.items()):
                if not self.active:
                    return
                now = time.time()
                if record["due"] > now or self.queued.get(path, 0) > now:
                    continue
                try:
                    if list(identity(Path(path))) != record["version"]:
                        raise Review("源文件变化")
                    if record["target"][3:] != self.mapping(record["target"][0]):
                        raise Review("CD2 映射变化")
                    if record["retry"] > self.gate.policy.retries:
                        raise Review("已达调整后的重试上限")
                    task = restore(record["task"])
                    if TransferChain().put_to_queue(task):
                        self.queued[path] = now + 1800
                        logger.info(f"【秒传门禁】{path} 第 {record['retry']} 次重试已入队")
                except (FileNotFoundError, Review) as exc:
                    logger.warning(f"【秒传门禁】{path} 停止重试 ({exc})")
                    self.remove(path)
                except Exception as exc:  # noqa: BLE001 - 队列和模型解码可能来自不同宿主版本
                    failures = record.get("queue_errors", 0) + 1
                    logger.error(f"【秒传门禁】{path} 重试入队失败 {failures}/3 ({type(exc).__name__})")
                    if failures >= 3:
                        self.remove(path)
                    else:
                        record.update(queue_errors=failures, due=now + 300)
                        self.plugin.save_data("pending", self.pending)

"""V3 将重试交回原整理步骤，沿用宿主的租约、目标、覆盖和删除检查。"""

from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.sdk.logging import logger

from .gate import Hooks, Miss, Review, identity


def get_pan(account):
    from app.application.storage import StorageHelper
    from app.modules.filemanager.storages.u115 import U115Pan

    if not hasattr(StorageHelper, "get_storage_id"):
        if account:
            raise Review("当前 MP 只支持单账号，无法使用指定的 115 存储实例")
        return U115Pan()
    config = StorageHelper().get_storage(account or "u115")
    if not config or config.type != "u115" or not config.id:
        raise Miss("CD2 未匹配已授权的 MP 115 存储实例")
    return U115Pan(config.id)


class Host(Hooks):
    def bind(self):
        from app.chain.transfer import execution
        from app.modules.filemanager.transhandler import TransHandler

        self.execution = execution
        self.running = ContextVar("rapid115_step", default=False)
        self.patch(execution._DurableTransferStepRunner, "_execute_attempt", self.attempt)

        # V3.1.7 之前的覆盖流程会在上传前删除目标。对大文件保留旧版。
        if not hasattr(TransHandler, "_TransHandler__replace_target_with_steps"):
            self.patch(
                TransHandler,
                "_TransHandler__resolve_overwrite_with_step",
                self.legacy_overwrite,
            )
            self.patch(TransHandler, "execute_transfer_plan", self.legacy_plan)

    def protected(self, item, storage, operator, target, mode):
        policy = self.gate.policy
        if not policy.route(item, storage, operator, Path(target), mode):
            return False
        try:
            return identity(Path(item.path))[2] > policy.limit
        except (OSError, Review):
            return True

    def legacy_overwrite(self, original, handler, **kwargs):
        overwrite, prune, failure = original(handler, **kwargs)
        if (
            not failure
            and (overwrite or prune)
            and self.protected(
                kwargs["fileitem"],
                kwargs["target_storage"],
                kwargs["target_oper"],
                kwargs["target_file"],
                kwargs["transfer_type"],
            )
        ):
            # 禁止预删除同名文件和历史版本，后续门禁仍会严格检查目标是否存在。
            return False, False, None
        return overwrite, prune, failure

    def legacy_plan(self, original, handler, checkpoint, **kwargs):
        # 旧版手动重整的旧目标清理独立于覆盖决策，可能连同父目录一起移除。
        if kwargs.get("cleanup_before_transfer") and not checkpoint.preview and not checkpoint.skip_reason:
            from app.schemas.file import FileItem
            from app.schemas.transfer import TransferInfo

            for leaf in checkpoint.items:
                source = FileItem.model_validate(leaf.source_fileitem)
                if self.protected(
                    source,
                    leaf.target_storage,
                    kwargs["target_oper"],
                    leaf.target_path,
                    checkpoint.resolved_transfer_type,
                ):
                    message = "【秒传门禁】旧版 MP 重整会提前清理旧目标，已停止。请改用新目标整理。"
                    logger.warning(message)
                    return TransferInfo(
                        success=False,
                        fileitem=source,
                        message=message,
                        transfer_type=checkpoint.resolved_transfer_type,
                    )
        return original(handler, checkpoint, **kwargs)

    def services(self):
        return []

    def status(self):
        # 仅查询本插件延后的任务，展示时不读取源文件，也不另存一份队列。
        from app.db.models.transferpending import TransferPending as Pending
        from app.db.session import SessionFactory
        from sqlalchemy import func, select
        from sqlalchemy.exc import SQLAlchemyError

        filters = (
            Pending.execution_state == "retry_wait",
            Pending.last_error.startswith("【秒传门禁】"),
        )
        query = (
            select(
                Pending.src_path,
                Pending.retry_count,
                Pending.retry_due_at,
                Pending.last_error,
            )
            .where(*filters)
            .order_by(Pending.retry_due_at)
            .limit(100)
        )
        try:
            with SessionFactory() as session:
                total = session.scalar(select(func.count()).select_from(Pending).where(*filters))
                records = []
                for path, retry, due, message in session.execute(query):
                    when = datetime.fromisoformat(due).replace(tzinfo=UTC).astimezone()
                    reason = message.removeprefix("【秒传门禁】").rsplit("，第 ", 1)[0]
                    records.append(
                        (
                            Path(path).name,
                            retry,
                            when.strftime("%m-%d %H:%M:%S"),
                            reason,
                        )
                    )
                return total, records
        except (SQLAlchemyError, ValueError, TypeError) as exc:
            logger.warning(f"【秒传门禁】获取等待列表失败 ({type(exc).__name__})")
            return None, []

    def command(self, original, *args, **kwargs):
        try:
            return self.gate.transfer(original, *args, **kwargs)
        except (Miss, Review) as exc:
            if self.running.get():
                raise
            message = f"【秒传门禁】{exc}，同步调用无持久队列，请手动重试"
            logger.warning(message)
            return None, message

    def attempt(self, original, runner, *, step, execute, observe):
        if step.kind not in ("materialize_target", "stage_overwrite_target"):
            return original(runner, step=step, execute=execute, observe=observe)

        # 落地仅调用一次。非门禁异常仍由宿主执行原有的探测与恢复流程。
        payload = step.intent.payload
        prior = step.result.payload if step.result else {}
        source = payload["source"]
        if source.get("storage") != "local" or payload["transfer_type"] not in (
            "copy",
            "move",
        ):
            return original(runner, step=step, execute=execute, observe=observe)
        policy = self.gate.policy
        storage = payload["target_storage"]
        if not prior.get("rapid115"):
            if policy.scope and not policy.scope.matches(
                source["path"], storage, Path(payload["target_path"])
            ):
                return original(runner, step=step, execute=execute, observe=observe)
            if storage == "local" and (
                not policy.mount or not Path(payload["target_path"]).is_relative_to(policy.mount)
            ):
                return original(runner, step=step, execute=execute, observe=observe)
        mapping = policy.mapping(storage)
        token = self.running.set(True)
        try:
            try:
                if prior.get("rapid115"):
                    if prior.get("mapping") != mapping:
                        raise Review("接管范围或 CD2 映射已变化，请核对重试目标")
                    if prior.get("version") != list(identity(Path(source["path"]))):
                        raise Review("退避期间源文件已变化")
                result = execute()
            except (Miss, Review) as exc:
                self.defer(runner, step, exc, mapping)
            except Exception as exc:  # noqa: BLE001 - 将宿主异常原样交还步骤执行器

                def failed(error=exc):
                    raise error

                return original(runner, step=step, execute=failed, observe=observe)
            return original(runner, step=step, execute=lambda: result, observe=observe)
        finally:
            self.running.reset(token)

    def defer(self, runner, step, error, mapping):
        execution = self.execution
        policy = self.gate.policy
        path = step.intent.payload["target_path"]
        message = f"【秒传门禁】{path} {error}"
        evidence = {"rapid115": str(error), "mapping": mapping}
        if isinstance(error, Miss):
            try:
                evidence["version"] = list(identity(Path(step.intent.payload["source"]["path"])))
            except OSError:
                error = Review("本地源文件不可用")
                message += "，源文件状态无法确认"
        params = {
            "task_id": runner._task_id,
            "lease_token": runner._lease_token,
            "step": step,
            "evidence": execution.TransferStepResult(payload=evidence),
        }
        if isinstance(error, Review):
            logger.error(message)
            runner._command.manual_review(error=message, **params)
            raise execution._TransferManualReviewRequired(message) from error

        retry = step.attempt_count
        if retry > policy.retries:
            message += f"，已达 {policy.retries} 次重试上限，停止整理"
            logger.error(message)
            snapshot = runner._command.exhaust(error=message, **params)
            raise execution._TransferRetryExhausted(message, snapshot) from error

        seconds = policy.delay(retry)
        due = datetime.now(UTC) + timedelta(seconds=seconds)
        message += (
            f"，第 {retry}/{policy.retries} 次重试将在 {seconds} 秒后执行 ({due.astimezone():%F %T %z})"
        )
        runner._command.defer(error=message, retry_due_at=due.strftime("%Y-%m-%d %H:%M:%S.%f"), **params)
        logger.warning(message)
        raise execution._TransferRetryDeferred(message) from error

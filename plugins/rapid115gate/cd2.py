"""CD2 115 远程上传。只应答限量校验请求，绝不进入正文传输。"""

import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .gate import Miss, Review, identity

SHA1 = 2
HEADER = 128 * 1024
CHALLENGE = 256 * 1024
TRANSFER, FINISH = 3, 5


@contextmanager
def connection(operator, get_config):
    # 内置 115 不需要装载 gRPC。独立存储直接借用其已认证的连接，不关闭宿主通道。
    from clouddrive2_client import CloudDriveClient
    from clouddrive2_client.proto import clouddrive_pb2 as pb

    borrowed = getattr(operator, "client", None)
    if isinstance(borrowed, CloudDriveClient) and borrowed.jwt_token:
        yield Session(borrowed, pb)
        return
    address = os.environ.get("RAPID115_CD2_ADDRESS", "").strip()
    token = os.environ.get("RAPID115_CD2_TOKEN", "").strip()
    if address or token:
        if not address or not token:
            raise Review("请同时配置 CD2 地址和 API 令牌")
    else:
        config = get_config("CloudDriveDisk") or {}
        if not config.get("username") or not config.get("password"):
            raise Review("未找到 CD2 连接，请配置 CloudDrive2 储存插件或 CD2 API 令牌")
        address = f"{config.get('host') or 'localhost'}:{config.get('port') or 19798}"
    client = CloudDriveClient(address)
    try:
        if not token:
            login = client.stub.GetToken(
                pb.GetTokenRequest(userName=config["username"], password=config["password"]), timeout=10
            )
            if not login.success or not login.token:
                raise Miss("CD2 登录失败")
            token = login.token
        client.jwt_token = token
        yield Session(client, pb)
    finally:
        client.close()


class Session:
    def __init__(self, client, pb):
        self.stub = client.stub
        self.pb = pb
        self.meta = [("authorization", "Bearer " + client.jwt_token)]

    def call(self, method, request, timeout=15):
        return getattr(self.stub, method)(request, metadata=self.meta, timeout=timeout)

    def find(self, path):
        import grpc

        try:
            item = self.call("FindFileByPath", self.pb.FindFileByPathRequest(path=str(path)))
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.NOT_FOUND:
                return None
            raise
        if not item.id or item.fullPathName != str(path):
            raise Review("CD2 返回的文件身份或路径不明确")
        return item

    @staticmethod
    def check_folder(item):
        if (
            not item.isDirectory
            or item.CloudAPI.name.lower() not in ("115", "115open")
            or item.fileEncryptionType
        ):
            raise Review("CD2 目标须位于未加密的 115 网盘内")

    def prepare(self, dest):
        missing = []
        parent = dest.parent
        while parent != Path("/"):
            item = self.find(parent)
            if item:
                self.check_folder(item)
                break
            missing.append(parent)
            parent = parent.parent
        else:
            raise Review("未找到 CD2 的 115 盘符，请核对目录")
        for folder in reversed(missing):
            self.call(
                "CreateFolder",
                self.pb.CreateFolderRequest(parentPath=str(folder.parent), folderName=folder.name),
            )
            item = self.find(folder)
            if not item:
                raise Miss("CD2 目标目录不可用")
            self.check_folder(item)
        if self.find(dest):
            raise Review("CD2 目标已存在，拒绝重复创建")

    def cancel(self, uid):
        try:
            self.call(
                "RemoteUploadControl",
                self.pb.RemoteUploadControlRequest(upload_id=uid, cancel=self.pb.CancelRemoteUpload()),
            )
        except Exception as exc:
            raise Review("CD2 取消未确认，请核对上传队列") from exc

    def upload(self, dest, path, version, sha, logger):
        pb = self.pb
        size = version[2]
        stream = self.call(
            "RemoteUploadChannel",
            pb.RemoteUploadChannelRequest(device_id="rapid115-" + uuid4().hex),
            timeout=90,
        )
        uid = None
        done = False
        try:
            stream.initial_metadata()
            if identity(path) != version:
                raise Review("CD2 初始化前源文件发生变化")
            try:
                uid = self.call(
                    "StartRemoteUpload",
                    pb.StartRemoteUploadRequest(
                        file_path=str(dest),
                        file_size=size,
                        known_hashes={SHA1: sha},
                        client_can_calculate_hashes=True,
                    ),
                ).upload_id
            except Exception as exc:
                raise Review("CD2 会话创建结果不明，请核对上传队列") from exc
            if not uid:
                raise Review("CD2 未返回上传会话 ID")
            try:
                sent = self.exchange(stream, uid, path, version, sha)
            except Miss as exc:
                logger.info(f"【秒传门禁】CD2 {dest.name} {exc}，正在取消本次会话")
                raise
            done = True
            logger.info(f"【秒传门禁】CD2 {dest.name} 校验读取 {sent} 字节，未发送正文分块")
        finally:
            try:
                if uid and not done:
                    self.cancel(uid)
            finally:
                stream.cancel()

    def exchange(self, stream, uid, path, version, sha):
        size = version[2]
        pb = self.pb
        sent = 0
        challenged = False
        state = 0
        for msg in stream:
            if msg.upload_id != uid:
                continue
            kind = msg.WhichOneof("request")
            if kind == "status_changed":
                state = msg.status_changed.status
                if state == FINISH:
                    return sent
                if state == TRANSFER:
                    raise Miss("CD2 未命中秒传，已拦截普通上传")
                if state not in (0, 1, 7):
                    raise Miss(f"CD2 秒传未完成（状态 {state}）")
            elif kind == "hash_data":
                if msg.hash_data.hash_type != SHA1 or msg.hash_data.block_size:
                    raise Miss("CD2 请求了非 115 的校验算法")
                self.call(
                    "RemoteHashProgress",
                    pb.RemoteHashProgressUpload(
                        upload_id=uid, bytes_hashed=size, total_bytes=size, hash_type=SHA1, hash_value=sha
                    ),
                )
            elif kind == "read_data":
                req = msg.read_data
                offset, length = req.offset, req.length
                # CD2 1.2 的正文分块也标记 lazy_read，不能用该字段判定是否为校验。
                header = not sent and offset == 0 and length == HEADER and state in (0, 1)
                challenge = state == 1 and not challenged and 0 < length <= CHALLENGE and offset > 0
                if not (header or challenge) or offset + length > size or sent + length >= size:
                    raise Miss("CD2 请求超出校验范围，已拦截普通上传")
                if identity(path) != version:
                    raise Review("CD2 校验时源文件发生变化")
                with path.open("rb") as stream_file:
                    stream_file.seek(offset)
                    block = stream_file.read(length)
                if len(block) != length or identity(path) != version:
                    raise Review("CD2 校验读取不完整或源文件变化")
                result = self.call(
                    "RemoteReadData",
                    pb.RemoteReadDataUpload(
                        upload_id=uid,
                        offset=offset,
                        length=length,
                        data=block,
                        lazy_read=req.lazy_read,
                        is_last_chunk=offset + length == size,
                    ),
                )
                if not result.success or result.bytes_received != length:
                    raise Miss("CD2 未确认校验数据")
                challenged = challenged or challenge
                sent += length
            else:
                raise Miss("未知 CD2 事件，停止本次尝试")
        raise Miss("CD2 上传通道提前关闭")

    def confirm(self, dest, size, sha):
        for delay in (0, 0.5, 1.5):
            if delay:
                time.sleep(delay)
            item = self.find(dest)
            if (
                item
                and not item.isDirectory
                and item.size == size
                and item.fileHashes.get(SHA1, "").lower() == sha
            ):
                return
        raise Review("CD2 已完成，但目标大小或 SHA1 未确认，请核对云端")


def rapid(operator, get_config, dest, path, version, get_hashes, logger):
    try:
        with connection(operator, get_config) as session:
            session.prepare(dest)
            sha, _ = get_hashes(path, version)
            session.upload(dest, path, version, sha, logger)
            try:
                session.confirm(dest, version[2], sha)
            except Exception as exc:
                raise Review("CD2 已完成，目标路径、大小或 SHA1 待核对") from exc
    except (Review, Miss):
        raise
    except ImportError as exc:
        raise Review("CD2 客户端依赖缺失，请检查插件依赖安装") from exc
    except Exception as exc:
        raise Miss(f"CD2 通道或查询失败 ({type(exc).__name__})") from exc

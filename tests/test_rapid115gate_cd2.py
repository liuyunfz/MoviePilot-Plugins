"""重放 CD2 1.2.0 的校验和正文请求。测试不需要连接 NAS。"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "plugins/rapid115gate"
package = ModuleType("rapid115_test")
package.__path__ = [str(BASE)]
sys.modules[package.__name__] = package
cd2 = importlib.import_module("rapid115_test.cd2")
gate = importlib.import_module("rapid115_test.gate")


def test_cd2_sources_match():
    for name in ("cd2.py", "requirements.txt", "ui.py"):
        assert (BASE / name).read_bytes() == (ROOT / "plugins.v3/rapid115gate" / name).read_bytes()


def event(kind, uid="ours", **values):
    return NS(upload_id=uid, WhichOneof=lambda _: kind, **{kind: NS(**values)})


def read(start, length):
    return event("read_data", offset=start, length=length, lazy_read=True)


def status(n):
    return event("status_changed", status=n)


@pytest.fixture
def scenario(tmp_path):
    file = tmp_path / "movie.mkv"
    file.write_bytes(b"z" * (3 * 1024 * 1024 + 123))
    version = gate.identity(file)
    sha = gate.digests(file, version)[0]
    pb = NS(
        **{
            k: NS
            for k in [
                "StartRemoteUploadRequest",
                "RemoteUploadChannelRequest",
                "RemoteReadDataUpload",
                "RemoteHashProgressUpload",
                "RemoteUploadControlRequest",
                "CancelRemoteUpload",
            ]
        }
    )
    stub = Mock()
    session = cd2.Session(NS(stub=stub, jwt_token="hidden"), pb)
    dest = Path("/115open/test/movie.mkv")
    stream = MagicMock()
    stub.RemoteUploadChannel.return_value = stream
    stub.StartRemoteUpload.return_value = NS(upload_id="ours")
    stub.RemoteReadData.side_effect = lambda req, **kw: NS(success=True, bytes_received=len(req.data))

    def upload(events):
        stream.__iter__.return_value = iter(events)
        session.upload(dest, file, version, sha, Mock())

    return NS(**locals())


def test_hit_and_hash_challenge(scenario):
    s = scenario
    s.upload(
        [
            event("status_changed", uid="other", status=3),
            read(0, 131072),
            status(1),
            event("hash_data", hash_type=2, block_size=0),
            read(12693, 109981),
            status(5),
        ]
    )
    req = s.stub.StartRemoteUpload.call_args.args[0]
    assert req.known_hashes == {2: s.sha} and req.client_can_calculate_hashes
    assert s.stub.RemoteHashProgress.call_args.args[0].hash_value == s.sha
    assert [c.args[0].length for c in s.stub.RemoteReadData.call_args_list] == [131072, 109981]
    s.stream.cancel.assert_called_once()
    s.stub.RemoteUploadControl.assert_not_called()


@pytest.mark.parametrize(
    "events,accepted",
    [
        ([read(0, 131072), status(1), status(7), status(3), read(0, 1048576)], 1),
        ([read(0, 1048576)], 0),
        ([read(0, 131072), status(1), read(0, 131072)], 1),
        ([read(0, 131072), status(1), read(8888, 1000), read(6666, 1000)], 2),
        ([status(1), read(1, 262145)], 0),
        ([status(1), read(3 * 1024 * 1024, 1024)], 0),
        ([status(7), read(33, 10000)], 0),
        ([status(9)], 0),
        ([event("hash_data", hash_type=1, block_size=0)], 0),
        ([], 0),
    ],
)
def test_reject_body_and_cancel_only_own_session(scenario, events, accepted):
    s = scenario
    with pytest.raises(gate.Miss):
        s.upload(events)
    assert s.stub.RemoteReadData.call_count == accepted
    cancel = s.stub.RemoteUploadControl.call_args.args[0]
    assert cancel.upload_id == "ours" and cancel.cancel
    s.stream.cancel.assert_called_once()


def test_cancel_uncertain_and_changed_source(scenario):
    s = scenario
    s.stub.RemoteUploadControl.side_effect = RuntimeError
    with pytest.raises(gate.Review, match="取消未确认"):
        s.upload([status(3)])
    s.file.write_bytes(b"x")
    with pytest.raises(gate.Review, match="源文件"):
        s.upload([status(5)])
    s.stub.StartRemoteUpload.assert_called_once()


def test_verify_provider_and_receipt(scenario, monkeypatch):
    s = scenario
    monkeypatch.setattr(cd2.time, "sleep", lambda _: None)
    s.session.find = Mock(return_value=NS(isDirectory=True, CloudAPI=NS(name="alist"), fileEncryptionType=0))
    with pytest.raises(gate.Review):
        s.session.prepare(s.dest)
    s.session.find.return_value = NS(isDirectory=False, size=s.version[2], fileHashes={2: "bad"})
    with pytest.raises(gate.Review):
        s.session.confirm(s.dest, s.version[2], s.sha)
    s.session.find.return_value.fileHashes[2] = s.sha.upper()
    s.session.confirm(s.dest, s.version[2], s.sha)


def test_borrowed_connection_does_not_relogin_or_close():
    client_lib = pytest.importorskip("clouddrive2_client")
    client = Mock(spec=client_lib.CloudDriveClient)
    client.jwt_token = "test-only"
    client.stub = Mock()
    get_config = Mock(side_effect=AssertionError)
    with cd2.connection(NS(client=client), get_config) as session:
        assert session.stub is client.stub
    client.close.assert_not_called()
    get_config.assert_not_called()

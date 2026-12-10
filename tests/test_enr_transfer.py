import socket
from threading import Event

from config.settings_service import AppSettings
from core.models import ENRPoint, ENRTable
from instrument.drivers import HP8970ADriver
from instrument.prologix_transport import PrologixEthernetTransport
from tests.test_prologix_transport import FakeSocket
from ui.communication_worker import CommunicationWorker


def test_upload_reconnects_and_retries_only_readback(monkeypatch):
    monkeypatch.setattr(HP8970ADriver, "VERIFY_SETTLE_DELAY_S", 0)

    class TimeoutSocket(FakeSocket):
        def recv(self, size):
            raise socket.timeout("mock read timeout")

    first = TimeoutSocket()
    second = FakeSocket()
    second.responses = [b"+00545E-02,+90000E+06,+90026E+06\r\n"]
    sockets = iter([first, second])
    worker = CommunicationWorker()
    worker.transport = PrologixEthernetTransport(socket_factory=lambda address, timeout: next(sockets))
    table = ENRTable([ENRPoint(10, "MHz", 5.45)])

    result = worker._execute("Upload ENR", AppSettings(), (table, None), Event())

    assert result["matches"] == result["expected_points"] == 1
    assert result["error"] == ""
    assert "PRNR10EN5.45EN" in first.sent
    assert "FR10MZSE" in first.sent and "FR10MZSE" in second.sent
    assert not any(command.startswith("PRNR") for command in second.sent)
    assert second.sent[-1] == "++read_tmo_ms 1000"

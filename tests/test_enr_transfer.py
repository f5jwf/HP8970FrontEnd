import socket
from threading import Event

from config.settings_service import AppSettings
from instrument import drivers
from core.models import ENRPoint, ENRTable
from instrument.drivers import HP8970ADriver
from instrument.prologix_transport import PrologixEthernetTransport
from tests.test_prologix_transport import FakeSocket
from ui.communication_worker import CommunicationWorker


def test_upload_reconnects_and_retries_only_readback(monkeypatch):
    monkeypatch.setattr(HP8970ADriver, "VERIFY_SETTLE_DELAY_S", 0)
    monkeypatch.setattr(HP8970ADriver, "VERIFY_FIRST_POINT_DELAY_S", 0)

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


def test_upload_waits_after_first_tune_before_starting_the_prologix_timer(monkeypatch):
    class SlowFirstPoint(FakeSocket):
        def __init__(self):
            super().__init__()
            self.elapsed = 0.0
            self.tuned_at = {}

        def sendall(self, payload):
            super().sendall(payload)
            command = self.sent[-1]
            if command.endswith("MZSE"):
                self.tuned_at[command] = self.elapsed

        def recv(self, size):
            assert self.sent[-1] == "++read eoi"
            command = self.sent[-2]
            if command == "FR10MZSE":
                # The rig took >3 s to reply to its first query with no settling delay.
                budget = min(self.timeout, 3.0)
                if self.elapsed - self.tuned_at[command] + budget < 4.0:
                    raise socket.timeout("first point still settling")
            return super().recv(size)

    sock = SlowFirstPoint()
    sock.responses = [
        b"+01546E-02,+90000E+06,+04823E-03\r\n",
        b"+01564E-02,+90000E+06,+04968E-03\r\n",
    ]
    monkeypatch.setattr(drivers.time, "sleep", lambda delay: setattr(sock, "elapsed", sock.elapsed + delay))
    worker = CommunicationWorker()
    worker.transport = PrologixEthernetTransport(socket_factory=lambda address, timeout: sock)
    table = ENRTable([ENRPoint(10, "MHz", 15.46), ENRPoint(100, "MHz", 15.64)])
    result = worker._execute("Upload ENR", AppSettings(read_timeout_ms=100), (table, None), Event())

    assert result["matches"] == result["verified_points"] == 2
    assert not result["error"]
    assert "++read_tmo_ms 3000" in sock.sent
    assert sock.sent[-1] == "++read_tmo_ms 100"
    assert sock.tuned_at["FR100MZSE"] - sock.tuned_at["FR10MZSE"] == HP8970ADriver.VERIFY_FIRST_POINT_DELAY_S

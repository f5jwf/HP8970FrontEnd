from instrument.prologix_transport import PrologixEthernetTransport


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.timeout: float | None = None
        self.responses = [b"Prologix v6.0\n"]

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def sendall(self, payload: bytes) -> None:
        self.sent.append(payload.decode("ascii").strip())

    def recv(self, size: int) -> bytes:
        if self.responses:
            return self.responses.pop(0)
        return b""

    def close(self) -> None:
        return None


def test_connect_sends_expected_initialization_sequence() -> None:
    fake_socket = FakeSocket()

    def socket_factory(address, timeout):
        assert address == ("192.168.1.120", 1234)
        assert timeout == 1.25
        return fake_socket

    transport = PrologixEthernetTransport(
        timeout_ms=1000,
        gpib_address=10,
        socket_factory=socket_factory,
    )

    transport.connect("192.168.1.120", 1234)

    assert fake_socket.sent == [
        "++mode 1",
        "++auto 0",
        "++eos 3",
        "++eoi 1",
        "++eot_enable 0",
        "++addr 10",
        "++read_tmo_ms 1000",
    ]


def test_query_reads_controller_response_without_read_eoi() -> None:
    fake_socket = FakeSocket()

    def socket_factory(address, timeout):
        return fake_socket

    transport = PrologixEthernetTransport(
        timeout_ms=1000,
        gpib_address=10,
        socket_factory=socket_factory,
    )
    transport.connect("192.168.1.120", 1234)

    response = transport.query("++ver")

    assert response == "Prologix v6.0"
    assert fake_socket.sent[-1] == "++ver"


def test_query_uses_read_eoi_for_instrument_commands() -> None:
    fake_socket = FakeSocket()
    fake_socket.responses = [b"15.42E+00\n"]

    def socket_factory(address, timeout):
        return fake_socket

    transport = PrologixEthernetTransport(
        timeout_ms=1000,
        gpib_address=10,
        socket_factory=socket_factory,
    )
    transport.connect("192.168.1.120", 1234)

    response = transport.query("FR10MZSE")

    assert response == "15.42E+00"
    assert fake_socket.sent[-2:] == ["FR10MZSE", "++read eoi"]


def test_read_preserves_fragmented_and_buffered_lines():
    fake = FakeSocket()
    fake.responses = [b"+00010E+06,+001", b"00E-02,+00069E-02\r\n65\r\n"]
    transport = PrologixEthernetTransport(socket_factory=lambda address, timeout: fake)
    transport.connect("192.168.1.120")
    assert transport.read_instrument() == "+00010E+06,+00100E-02,+00069E-02"
    assert transport.read() == "65"


def test_disconnected_timeout_change_is_applied_on_next_connect():
    fake = FakeSocket()
    transport = PrologixEthernetTransport(socket_factory=lambda address, timeout: fake)
    transport.set_timeout(100)
    transport.connect("192.168.1.120")
    assert fake.sent[-1] == "++read_tmo_ms 100"

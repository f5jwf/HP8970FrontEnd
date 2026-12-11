import pytest

from core.models import ENRPoint, ENRTable
from core.calibration import SweptIFSettings
from instrument.drivers import HP8970ADriver, HP8970BDriver
from instrument.exceptions import InstrumentProtocolNotImplementedError, TransportError


class StubTransport:
    connected = True

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.writes: list[str] = []
        self.query_values: dict[str, str] = {}
        self.timeout_ms = 100

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        if cmd in self.query_values:
            return self.query_values[cmd]
        if cmd == "++ver":
            return "Prologix v6.0"
        if cmd == "++spoll":
            return "0"
        return ""

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read_instrument(self) -> str:
        return self.query_values[self.writes[-1]]

    def set_timeout(self, timeout_ms: int) -> None:
        self.timeout_ms = timeout_ms


def _valid_table() -> ENRTable:
    return ENRTable(points=[ENRPoint(frequency=10.0, unit="MHz", enr_db=15.42)])


def test_driver_connection_queries_expected_status() -> None:
    transport = StubTransport()
    driver = HP8970ADriver(transport)  # type: ignore[arg-type]

    status = driver.test_connection()

    assert status.device_type == "HP8970A"
    assert transport.queries == ["++ver", "++spoll"]


def test_hp8970a_upload_exits_enr_entry_mode() -> None:
    transport = StubTransport()
    driver = HP8970ADriver(transport)  # type: ignore[arg-type]

    driver.upload_enr_table(_valid_table())

    assert transport.writes == [
        "PRNR10EN15.42EN",
        "10EN",
        "FR",
    ]


def test_hp8970b_requires_slot_in_range() -> None:
    driver = HP8970BDriver(StubTransport())  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        driver.upload_enr_table(_valid_table(), slot=5)


def test_hp8970a_upload_rejects_frequency_outside_supported_range() -> None:
    driver = HP8970ADriver(StubTransport())  # type: ignore[arg-type]
    table = ENRTable(points=[ENRPoint(frequency=1.0, unit="MHz", enr_db=15.42)])

    with pytest.raises(ValueError):
        driver.upload_enr_table(table)


@pytest.fixture
def verify_delays(monkeypatch):
    monkeypatch.setattr(HP8970ADriver, "VERIFY_SETTLE_DELAY_S", 0)
    monkeypatch.setattr(HP8970ADriver, "VERIFY_FIRST_POINT_DELAY_S", 0)


def test_hp8970a_verify_reads_back_points_within_tolerance(verify_delays) -> None:
    transport = StubTransport()
    transport.query_values = {
        "FR10MZSE": "+00545E-02,+90000E+06,+90026E+06",
        "FR100MZSE": "+00556E-02,+90000E+06,+90026E+06",
    }
    driver = HP8970ADriver(transport)  # type: ignore[arg-type]
    table = ENRTable(
        points=[
            ENRPoint(frequency=10.0, unit="MHz", enr_db=5.45),
            ENRPoint(frequency=100.0, unit="MHz", enr_db=5.56),
        ]
    )

    result = driver.verify_enr_table(table, tolerance_db=0.05)

    assert result["verified_points"] == 2
    assert result["matches"] == 2
    assert result["mismatches"] == []
    assert transport.writes == ["PRH1E1S0", "FR10MZSE", "FR", "++loc"]
    assert result["error"] == ""


def test_hp8970a_verify_preserves_first_timeout_and_partial_results(verify_delays) -> None:

    class TimeoutTransport(StubTransport):
        def query(self, cmd: str) -> str:
            if cmd == "FR100MZSE":
                self.connected = False
                raise TransportError("Read timeout from Prologix transport.")
            return super().query(cmd)

    transport = TimeoutTransport()
    transport.query_values = {"FR10MZSE": "+00545E-02,+90000E+06,+90026E+06"}
    driver = HP8970ADriver(transport)
    table = ENRTable([ENRPoint(10, "MHz", 5.45), ENRPoint(100, "MHz", 5.56)])
    result = driver.verify_enr_table(table)

    assert result["expected_points"] == 2
    assert result["verified_points"] == result["matches"] == 1
    assert result["error"] == "100 MHz: Read timeout from Prologix transport."
    assert result["retryable"]
    assert transport.writes == ["PRH1E1S0", "FR10MZSE"]
    assert transport.timeout_ms == 100


def test_verify_rejects_normal_measurement_response():
    with pytest.raises(ValueError, match="Unexpected HP8970A ENR readback"):
        HP8970ADriver._parse_enr_readback_response("+00010E+06,+00001E-02,+00001E-02")
    with pytest.raises(ValueError, match="Unexpected HP8970A ENR readback"):
        HP8970ADriver._parse_enr_readback_response("15.46,0.12,0.69")


def test_readback_detects_small_change_in_a_new_enr_table(verify_delays):
    transport = StubTransport()
    transport.query_values = {"FR10MZSE": "+00545E-02,+90000E+06,+90026E+06"}
    result = HP8970ADriver(transport).verify_enr_table(ENRTable([ENRPoint(10, "MHz", 5.51)]))
    assert result["matches"] == 0
    assert result["mismatches"][0]["delta_db"] == -0.06


def test_hp8970_swept_if_commands_are_isolated() -> None:
    transport = StubTransport()
    driver = HP8970ADriver(transport)  # type: ignore[arg-type]

    flo_mhz = driver.configure_swept_if(1000.0, SweptIFSettings(if_frequency_mhz=21.4))

    assert flo_mhz == 978.6
    assert transport.writes == ["E3", "IF21.4MZEN", "LF978.6MZEN"]


def test_hp8970_swept_if_last_v2_frequency_uses_frf_minus_fif() -> None:
    transport = StubTransport()
    driver = HP8970ADriver(transport)  # type: ignore[arg-type]

    flo_mhz = driver.configure_swept_if(1500.0, SweptIFSettings(if_frequency_mhz=21.4))

    assert flo_mhz == 1478.6
    assert transport.writes[-1] == "LF1478.6MZEN"

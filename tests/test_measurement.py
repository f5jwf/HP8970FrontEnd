import csv
from dataclasses import replace
from threading import Event

import pytest

from core.measurement import MHZ, MeasurementConfig, MeasurementService, export_csv
from instrument.drivers import HP8970ADriver, HP8970BDriver
from instrument.exceptions import InstrumentNotCalibrated, MeasurementTimeout, TransportError


USB = MeasurementConfig("Downconverter", 8400 * MHZ, 7100 * MHZ, 1200 * MHZ, 1400 * MHZ, 10 * MHZ)


def test_direct_and_conversion_grids():
    actual = MeasurementConfig().validate("HP8970A")
    assert [point.rf_hz for point in actual] == list(range(100 * MHZ, 151 * MHZ, 10 * MHZ))
    assert all(point.rf_hz == point.if_hz and point.lo_hz is None for point in actual)
    usb = USB.validate("HP8970A")
    assert [point.rf_hz / MHZ for point in usb] == list(range(8300, 8501, 10))
    lsb = replace(USB, sideband="LSB", center_hz=5800 * MHZ).validate("HP8970A")
    assert [point.rf_hz / MHZ for point in lsb] == list(range(5700, 5901, 10))
    assert lsb[0].if_hz == 1400 * MHZ


def test_decimal_grid_and_model_resolution():
    config = MeasurementConfig(center_hz=101_250_000, start_hz=100_000_000, stop_hz=102_500_000, step_hz=1_250_000)
    assert config.validate("HP8970A", simulated=True)[1].if_hz == 101_250_000
    with pytest.raises(ValueError, match="1 MHz"):
        config.validate("HP8970A")


@pytest.mark.parametrize("changes", [
    {"start_hz": 0}, {"stop_hz": 900 * MHZ}, {"stop_hz": 1600 * MHZ},
    {"step_hz": 0}, {"step_hz": 7 * MHZ}, {"center_hz": 8390 * MHZ},
    {"mode": "bad mode"}, {"lo_hz": 0},
])
def test_invalid_config(changes):
    with pytest.raises(ValueError):
        replace(USB, **changes).validate("HP8970A")


class Bench:
    connected = True

    def __init__(self):
        self.commands = []
        self.response = "+01200E+06,+04573E-02,+00069E-02"
        self.status = iter(["0", "0", "65"])

    def write(self, command):
        self.commands.append(command)

    def query(self, command):
        self.commands.append(command)
        return next(self.status, "0")

    def read_instrument(self):
        self.commands.append("read")
        return self.response


@pytest.mark.parametrize("driver_type", [HP8970ADriver, HP8970BDriver])
def test_driver_waits_for_data_ready_and_decodes_H1(driver_type):
    transport = Bench()
    driver = driver_type(transport)
    point = USB.frequencies()[0]
    driver.configure_measurement(replace(USB, smoothing=16))
    driver.configure_measurement_frequency(point)
    assert driver.read_gain_nf(point, Event()) == (45.73, 0.69)
    assert transport.commands == [
        "W0T1", "E4", "LF7100MZ", "B2", "V1F4", "N0H1M2Q1", "FR1200MZ",
        "++spoll", "T2", "++spoll", "++spoll", "read",
    ]


@pytest.mark.parametrize(("sideband", "command"), [("USB", "B2"), ("LSB", "B1")])
def test_receiver_calibration_uses_its_own_smoothing(sideband, command):
    transport = Bench()
    driver = HP8970ADriver(transport)
    config = replace(USB, sideband=sideband, smoothing=128)
    transport.status = iter(["2", "0", "66"])
    assert driver.calibrate_receiver(config, smoothing=4, cancel=Event())
    assert transport.commands == [
        "W0M1T0", "E4", "LF7100MZ", command, "FA1200MZFB1400MZSS10MZ", "V1F2", "Q2Q3Q6",
        "++spoll", "CA", "++spoll", "++spoll",
        "W0T0", "E4", "LF7100MZ", command, "V1F7", "++loc",
    ]
    driver.configure_measurement(config)
    assert transport.commands[-2:] == ["V1F7", "N0H1M2Q1"]
    assert driver._point_timeout_seconds() > 5


def test_calibration_stop_restores_measurement_settings():
    cancel = Event()

    class CancelBench(Bench):
        def write(self, command):
            super().write(command)
            if command == "CA":
                cancel.set()

    transport = CancelBench()
    driver = HP8970ADriver(transport)
    assert not driver.calibrate_receiver(MeasurementConfig(smoothing=16), 8, cancel)
    assert transport.commands[:2] == ["W0M1T0", "E0"]
    assert transport.commands[-5:] == ["CA", "W0T0", "E0", "V1F4", "++loc"]


def test_calibration_error_is_not_reported_as_complete():
    transport = Bench()
    transport.status = iter(["0", "97"])
    driver = HP8970ADriver(transport)
    with pytest.raises(ValueError, match="calibration error"):
        driver.calibrate_receiver(MeasurementConfig(), 8, Event())
    assert transport.commands[-4:] == ["W0T0", "E0", "V1F0", "++loc"]


def test_status_96_reports_instrument_error_without_inventing_an_e_code():
    transport = Bench()
    transport.status = iter(["0", "96"])
    driver = HP8970ADriver(transport)
    with pytest.raises(ValueError, match="96 / 0x60") as error:
        driver.calibrate_receiver(USB, 4, Event())
    message = str(error.value)
    assert "instrument error, service request" in message
    assert "Calibration not accepted" in message and "volatile error" in message
    assert "Downconverter USB, LO 7100 MHz" in message and "physical input 1200 to 1400 MHz" in message
    assert "E27" not in message and "E96" not in message


def test_e20_stops_corrected_measurements_and_explains_calibration():
    transport = Bench()
    transport.response = "+01200E+06,+90000E+06,+90020E+06"
    driver = HP8970ADriver(transport)
    config = MeasurementConfig(center_hz=1200 * MHZ, start_hz=1200 * MHZ, stop_hz=1200 * MHZ)
    with pytest.raises(InstrumentNotCalibrated, match="E20.*run Calibrate"):
        MeasurementService().run(driver, config, config.frequencies(), True, Event(), print, print)
    assert transport.commands.count("T2") == 1


@pytest.mark.parametrize("response", [
    "nonsense", "1200000000,nan,1", "1200000000,1,+90011E+06",
    "1200000000,+90000E+06,1", "1300000000,20,1",
])
def test_invalid_H1_response_is_rejected(response):
    with pytest.raises(ValueError):
        HP8970ADriver(Bench())._parse_measurement(response, USB.frequencies()[0])


def test_driver_timeout_never_reads_an_old_value():
    transport = Bench()
    transport.status = iter([])
    with pytest.raises(MeasurementTimeout, match="data-ready timeout"):
        HP8970ADriver(transport, point_timeout_ms=10).read_gain_nf(USB.frequencies()[0], Event())
    assert "read" not in transport.commands


class SweepDriver:
    def configure_measurement(self, config):
        self.config = config

    def configure_measurement_frequency(self, point):
        self.point = point

    def read_gain_nf(self, point, cancel):
        assert self.point is point
        if point.rf_hz == self.config.stop_hz:
            raise ValueError("Invalid point")
        return 12, 0.5


def test_single_auto_stop_and_csv(tmp_path):
    config = MeasurementConfig()
    points = config.frequencies()
    acquired, sweeps = [], []
    cancel = Event()

    def receive(point, index):
        acquired.append(point)
        if point.sweep == 2 and index == 2:
            cancel.set()

    service = MeasurementService()
    assert service.run(SweepDriver(), config, points, False, cancel, sweeps.append, receive) == 1
    assert len(acquired) == len(points)
    assert acquired[-1].gain_db is None
    path = tmp_path / "measurement.csv"
    export_csv(path, acquired[::-1])
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert float(rows[0]["Frf_MHz"]) == 100
    assert rows[-1]["NF_dB"] == "" and rows[-1]["Status"] == "Invalid point"
    acquired.clear()
    sweeps.clear()
    assert service.run(SweepDriver(), config, points, True, cancel, sweeps.append, receive) == 2
    assert sweeps == [1, 2]
    assert len(acquired) == len(points) + 2


def test_transport_error_aborts_sweep():
    class Broken(SweepDriver):
        def read_gain_nf(self, point, cancel):
            raise TransportError("Connection lost")

    config = MeasurementConfig()
    with pytest.raises(TransportError):
        MeasurementService().run(Broken(), config, config.frequencies(), True, Event(), print, print)

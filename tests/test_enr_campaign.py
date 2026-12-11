import csv
import os
from dataclasses import replace
from threading import Event

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from config.settings_service import AppSettings, SettingsService
from core.calibration import CalibrationTable
from core.enr_campaign import (
    HEADERS, Campaign, CampaignConfig, CampaignPoint, Curve, Reading, acquire, export_campaign,
    export_dut, import_campaign,
)
from core.measurement import MHZ
from core.models import ENRPoint, ENRTable
from instrument.exceptions import InstrumentNotCalibrated, InstrumentStatusError, TransportError
from ui.communication_worker import CommunicationWorker
from ui.main_window import MainWindow
from test_frontend import until


@pytest.mark.parametrize("enr,ref,dut,loss_ref,loss_dut,result", [
    (15.39, .02, -9.66, 0, 0, 5.71),
    (15.40, 0, -9.80, 0, .01, 5.61),
    (15, 2, 2, .2, .2, 15),
    (15, 0, -10, 0, .2, 5.2),
    (15, 0, -10, .2, 0, 4.8),
    (6, 0, -10, 0, 0, -4),
])
def test_comparison_equations(enr, ref, dut, loss_ref, loss_dut, result):
    p = CampaignPoint(100 * MHZ, enr_ref=enr, manual_ref=ref, manual_dut=dut)
    p.compute(loss_ref, loss_dut)
    assert p.enr_dut == pytest.approx(result)
    assert p.delta == pytest.approx(dut - ref)


def test_curves_incomplete_and_export(tmp_path):
    ref = Curve.from_pairs(((100 * MHZ, 15.), (200 * MHZ, 17.)))
    assert ref.at(150 * MHZ) == 16.
    assert ref.at(201 * MHZ) is None
    points = [CampaignPoint(f * MHZ, ref.at(f * MHZ), 2., -8.) for f in (100, 150, 200)]
    points[-1].manual_dut = float("nan")
    camp = Campaign(points=points, reference=ref, loss_dut_curve=Curve.from_pairs(((100 * MHZ, .1), (200 * MHZ, .3))))
    camp.compute()
    assert points[1].enr_dut == pytest.approx(6.2)
    assert points[-1].status == "Missing data" and points[-1].enr_dut is None
    table = camp.dut_table(2, selected={150 * MHZ})
    path = tmp_path / "dut.csv"
    export_dut(path, table, ";", 2)
    assert path.read_text().splitlines()[-1] == "150;MHz;6.20"
    assert ENRTable.from_csv(path).points[0].enr_db == 6.2
    camp.settings = replace(camp.settings, simulated=True)
    with pytest.raises(ValueError, match="SIMULATED"):
        camp.dut_table(2)


@pytest.mark.parametrize("model,sideband,lo,expected", [
    ("HP8970A", "USB", 7100, [1200, 1300, 1400]),
    ("HP8970B", "LSB", 9700, [1400, 1300, 1200]),
])
def test_campaign_plan(model, sideband, lo, expected):
    rf = [f * MHZ for f in (8300, 8400, 8500)]
    reference = Curve.from_pairs(((10 * MHZ, 15.), (9000 * MHZ, 16.)))
    config = CampaignConfig(mode="Downconverter", lo_hz=lo * MHZ, sideband=sideband)
    plan = config.build_plan(rf, reference, model)
    assert [p.if_hz // MHZ for p in plan.points] == expected
    assert plan.receiver.start_hz == 1200 * MHZ
    assert plan.receiver.stop_hz == 1400 * MHZ
    with pytest.raises(ValueError, match="integer MHz"):
        config.build_plan([rf[0] + 1, *rf[1:]], reference, model)
    with pytest.raises(ValueError, match="ascending"):
        config.build_plan(rf[::-1], reference, model)
    with pytest.raises(ValueError, match="physical receiver"):
        config.build_plan(rf, Curve.from_pairs(((8000 * MHZ, 15), (8600 * MHZ, 16))), model)


def test_irregular_grid_and_model_bounds():
    curve = Curve.from_pairs(((10 * MHZ, 15.), (2047 * MHZ, 16.)))
    config = CampaignConfig()
    f = [10 * MHZ, 100 * MHZ, 1500 * MHZ]
    profile = config.build_plan(f, curve, "HP8970A").receiver
    assert profile.start_hz <= f[0] and profile.stop_hz >= f[-1]
    assert len(profile.frequencies()) <= 81
    assert len(config.build_plan([1500 * MHZ], curve, "HP8970A").receiver.frequencies()) == 2
    assert config.build_plan([10 * MHZ, 2047 * MHZ], curve, "HP8970B").points[-1].if_hz == 2047 * MHZ
    with pytest.raises(ValueError, match="physical input range"):
        config.build_plan([10 * MHZ, 2047 * MHZ], curve, "HP8970A")


class MockBus:
    connected = True
    gpib_address = 10
    timeout_ms = 1000

    def __init__(self):
        self.commands = []
        self.statuses = []
        self.responses = []

    def write(self, command):
        self.commands.append(command)

    def query(self, command):
        self.write(command)
        return str(self.statuses.pop(0))

    def read_instrument(self):
        return self.responses.pop(0)

    def disconnect(self):
        self.connected = False


def mock_receiver(model, phase="USB"):
    settings = AppSettings(device_type=model)
    worker = CommunicationWorker()
    bus = worker.transport = MockBus()
    worker.endpoint = (settings.prologix_ip, settings.prologix_port)
    cfg = CampaignConfig(mode="Downconverter", sideband=phase,
                         lo_hz=(7100 if phase == "USB" else 9700) * MHZ, settle_ms=0)
    curve = Curve.from_enr(ENRTable([ENRPoint(10, "MHz", 15), ENRPoint(9000, "MHz", 15)]))
    plan = cfg.build_plan([8300 * MHZ, 8400 * MHZ], curve, model)
    return settings, worker, bus, plan


@pytest.mark.parametrize("model,side", [("HP8970A", "USB"), ("HP8970B", "LSB")])
def test_mock_sequence_and_connection_invalidation(model, side):
    settings, worker, bus, plan = mock_receiver(model, side)
    events = []
    worker.campaign_point.connect(lambda *args: events.append(args))
    bus.statuses = [0, 2]
    record = worker._execute("ENR Calibrate", settings, plan, Event())
    assert record["status_byte"] == 2
    assert record["smoothing"] == 4 and record["duration_s"] >= 0
    assert bus.commands.index("W0M1T0") < bus.commands.index("CA")
    assert "V1F2" in bus.commands[:bus.commands.index("CA")]
    for phase, gain in (("REF", 3.2), ("DUT", -6.6), ("REF2", 3.25)):
        bus.statuses = [0, 1, 0, 1]
        bus.responses = [f"{p.if_hz},{gain},2" for p in plan.points]
        assert worker._execute("ENR Acquire", settings, (plan, record["id"], phase, (0, 0)), Event())
    assert bus.commands.count("CA") == 1
    assert not any(c.startswith("PRNR") for c in bus.commands)
    assert ("B2" if side == "USB" else "B1") in bus.commands
    assert f"FR{plan.points[0].if_hz / MHZ:g}MZ" in bus.commands
    assert "V1F6" in bus.commands
    assert all(sample.status_byte == 1 and not error for _, _, sample, error in events)
    assert len(events) == 6
    worker._execute("Disconnect", settings, None, Event())
    with pytest.raises(TransportError, match="Recalibrate"):
        worker._execute("ENR Acquire", settings, (plan, record["id"], "REF", (0, 0)), Event())


def test_calibration_warning_is_not_completion():
    settings, worker, bus, plan = mock_receiver("HP8970A")
    bus.statuses = [0, 34]  # Calibration complete and instrument error at the same time.
    with pytest.raises(ValueError, match="34 / 0x22"):
        worker._execute("ENR Calibrate", settings, plan, Event())
    assert worker.campaign_session is None


@pytest.mark.parametrize("code,error,response", [
    (20, InstrumentNotCalibrated, "{freq},0,+90020E+06"),
    (20, InstrumentNotCalibrated, "+90020E+06"),
    (27, InstrumentStatusError, "{freq},0,+90027E+06"),
])
def test_e20_and_e27_stop_and_invalidate(code, error, response):
    settings, worker, bus, plan = mock_receiver("HP8970A")
    bus.statuses = [0, 2]
    record = worker._execute("ENR Calibrate", settings, plan, Event())
    bus.statuses = [0, 33]
    bus.responses = [response.format(freq=plan.points[0].if_hz)]
    results = []
    worker.campaign_point.connect(lambda *args: results.append(args))
    with pytest.raises(error, match=f"E{code}"):
        worker._execute("ENR Acquire", settings, (plan, record["id"], "REF", (0, 0)), Event())
    assert worker.campaign_session is None
    assert len(results) == 1 and "33 (0x21)" in results[0][-1]


def test_dut_pretrigger_status_from_bench_is_not_used_as_a_sample():
    settings, worker, bus, plan = mock_receiver("HP8970A")
    bus.statuses = [0, 66]
    record = worker._execute("ENR Calibrate", settings, plan, Event())
    bus.statuses = [97, 65, 0, 65]
    bus.responses = [
        "+00010E+06,+90000E+06,+90000E+06",
        *(f"{point.if_hz},-8,2" for point in plan.points),
    ]
    results = []
    worker.campaign_point.connect(lambda *args: results.append(args))
    assert worker._execute("ENR Acquire", settings, (plan, record["id"], "DUT", (0, 0)), Event())
    assert [sample.gain for _, _, sample, _ in results] == [-8, -8]
    assert bus.commands.count("T2") == 2


@pytest.mark.parametrize("statuses,frame,expected", [
    ([97], "+90020E+06", "E20"),
    ([97], "+90027E+06", "E27"),
    ([65, 97], "1200000000,-8,+90000E+06", "No E-code was available"),
    ([65, 96], None, "No E-code was available"),
])
def test_calibration_errors_and_fresh_unidentified_alarms_are_not_ignored(statuses, frame, expected):
    settings, worker, bus, plan = mock_receiver("HP8970A")
    bus.statuses = [0, 66]
    record = worker._execute("ENR Calibrate", settings, plan, Event())
    bus.statuses = statuses.copy()
    bus.responses = [frame] if frame else []
    with pytest.raises((InstrumentStatusError, InstrumentNotCalibrated), match=expected) as exc:
        worker._execute("ENR Acquire", settings, (plan, record["id"], "DUT", (0, 0)), Event())
    assert "DUT at RF 8300 MHz (IF 1200 MHz)" in str(exc.value)
    assert worker.campaign_session is None


def test_stop_resume_keeps_partial_repetitions():
    plan = CampaignConfig(repeats=3, settle_ms=0).build_plan(
        [100 * MHZ, 200 * MHZ], Curve.from_pairs(((100 * MHZ, 15.), (200 * MHZ, 15.))), "HP8970A",
    )

    class Reader:
        def configure_measurement(self, config):
            pass

        def configure_measurement_frequency(self, point):
            pass

        def read_gain_nf(self, point, cancel):
            return 1, 2

    data = [[], []]
    cancel = Event()

    def record(index, sample, error):
        assert not error
        data[index].append(sample)
        if sum(map(len, data)) == 2:
            cancel.set()

    assert not acquire(Reader(), plan, "REF", (0, 0), cancel, record)
    assert list(map(len, data)) == [2, 0]
    cancel.clear()
    assert acquire(Reader(), plan, "REF", tuple(map(len, data)), cancel, record)
    assert list(map(len, data)) == [3, 3]


def test_campaign_roundtrip_and_explicit_legacy_conversion(tmp_path):
    point = CampaignPoint(100 * MHZ, enr_ref=15.4, readings={
        "REF": [Reading(2, 1.5)], "DUT": [Reading(-8, 2)], "REF2": [Reading(2.15, 1.5)],
    })
    campaign = Campaign(points=[point], calibration_id="archived", metadata={"ref_serial": "123"})
    campaign.compute()
    assert campaign.drift_exceeded()
    path = tmp_path / "campaign.csv"
    export_campaign(path, campaign, ",")
    with path.open(encoding="utf-8-sig", newline="") as file:
        assert tuple(next(csv.reader(file))) == HEADERS
    assert import_campaign(path).to_dict() == campaign.to_dict()
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        import_campaign(path)
    legacy = Campaign.from_legacy(CalibrationTable.from_rows([{
        "Frequency": "100", "Unit": "MHz", "ENR_REF_dB": "15", "Gain_NS_REF_dB": "2",
        "Gain_NS_DUT_dB": "-8", "Loss_dB": ".2", "Delta_Gain_dB": "10", "ENR_DUT_dB": "4.8",
    }]))
    with pytest.raises(ValueError, match="explicitly"):
        legacy.compute()
    legacy.convert_legacy("REF")
    legacy.compute()
    assert legacy.points[0].enr_dut == pytest.approx(4.8)
    assert legacy.metadata["legacy_conversion"]["original_rows"][0]["Delta_Gain_dB"] == "10.0"


def test_simulated_frontend_workflow_and_persistence(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = SettingsService(tmp_path / "settings.json")
    window = MainWindow(service, AppSettings())
    widget = window.enr.campaign
    widget.data.settings = replace(widget.data.settings, simulated=True, settle_ms=0, repeats=2)
    widget.data.points = [CampaignPoint(100 * MHZ), CampaignPoint(200 * MHZ)]
    widget._set_curve("reference", ENRTable([ENRPoint(100, "MHz", 15.5), ENRPoint(200, "MHz", 15.5)]), "Test REF")
    window.tabs.setCurrentWidget(window.enr)
    window.enr.setCurrentWidget(widget)
    monkeypatch.setattr(widget, "ask", lambda message: True)
    reports = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, title, body: reports.append((title, body)))
    window.show()
    try:
        assert not widget.phase_buttons["DUT"].isEnabled()
        assert widget.calibrate_button.styleSheet() and "Next: Calibrate Receiver" in widget.summary.text()
        widget.calibrate_button.click()
        assert "Arithmetic smoothing x4" in window.statusBar().currentMessage()
        until(app, lambda: window.active is None)
        assert widget.session
        assert widget.phase_buttons["REF"].styleSheet() and not widget.calibrate_button.styleSheet()
        assert "Next: Measure REF" in widget.summary.text()
        widget.phase_buttons["REF"].click()
        assert window.active == "ENR Acquire"
        assert "Current: Measure REF" in widget.summary.text()
        assert not window.enr.upload.isEnabled()
        assert not window._submit("Upload ENR", None)
        until(app, lambda: len(widget.data.points[0].readings.get("REF", ())) == 1)
        widget.stop_button.click()
        until(app, lambda: window.active is None)
        assert widget.session and not widget.phase_buttons["DUT"].isEnabled()
        assert not reports
        assert "stopped" in window.statusBar().currentMessage()
        for phase in ("REF", "DUT", "REF2"):
            assert widget.phase_buttons[phase].isEnabled()
            widget.phase_buttons[phase].click()
            assert window.active == "ENR Acquire"
            until(app, lambda: window.active is None)
        assert [title for title, _ in reports] == ["Measure REF complete", "Measure DUT complete", "Check REF complete"]
        assert all("2/2 valid points" in body and "SIMULATED" in body for _, body in reports)
        assert "click Measure DUT" in reports[0][1]
        assert "Compute ENR DUT" in reports[1][1]
        assert "Differences / REF Drift" in reports[2][1]
        widget._compute_values()
        assert widget.data.points[0].enr_dut == pytest.approx(5.7)
        assert len(widget.data.points[0].readings["REF"]) == 2
        assert "SIMULATED" in widget.table.item(0, widget.table.columnCount() - 1).text()
        assert window.measurement.smoothing.currentText() == "1"
        with pytest.raises(ValueError, match="SIMULATED"):
            widget.data.dut_table(2)
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())

    reopened = MainWindow(service, service.load())
    try:
        archive = reopened.enr.campaign
        assert archive.data.settings.repeats == 2
        assert archive.data.points[0].enr_dut == pytest.approx(5.7)
        assert not archive.session and not archive.phase_buttons["REF"].isEnabled()
    finally:
        reopened.close()
        until(app, lambda: not reopened.thread.isRunning())


def test_calibration_completion_dialog_reports_settings_and_ref_next(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(SettingsService(tmp_path / "settings.json"), AppSettings())
    widget = window.enr.campaign
    widget.data.points = [CampaignPoint(100 * MHZ), CampaignPoint(200 * MHZ)]
    widget._set_curve("reference", ENRTable([ENRPoint(100, "MHz", 15), ENRPoint(200, "MHz", 15)]), "Test REF")
    window.enr_plan = widget.plan(window._calibration_address())
    widget.prepare_calibration()
    dialog = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, title, body: dialog.append((title, body)))
    try:
        window._finished("ENR Calibrate", {
            "id": "test", "date": "2026-12-11", "range_hz": [100 * MHZ, 200 * MHZ, 100 * MHZ],
            "status_byte": 66, "smoothing": 4, "duration_s": 17.3,
        })
        assert widget.phase_buttons["REF"].isEnabled()
        assert widget.phase_buttons["REF"].styleSheet()
        title, body = dialog[0]
        assert title == "Receiver Calibration Complete"
        assert all(text in body for text in ("17.3 s", "0x42", "x4", "x64", "Measure REF"))
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())


def test_enr_completion_warns_for_invalid_points_and_ref_drift(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(SettingsService(tmp_path / "settings.json"), AppSettings())
    campaign = window.enr.campaign.data
    campaign.points = [
        CampaignPoint(100 * MHZ, readings={"REF": [Reading(2, 1)], "DUT": [Reading(-8, 1)],
                                           "REF2": [Reading(2.2, 1)]}),
        CampaignPoint(200 * MHZ, readings={"REF": [Reading(2, 1)], "REF2": [Reading(2, 1)]},
                      errors={"DUT": "Read timeout"}),
    ]
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, body: warnings.append((title, body)))
    try:
        window._report_enr_acquisition("DUT", True)
        window._report_enr_acquisition("REF2", True)
        assert len(warnings) == 2
        assert warnings[0][0] == "Measure DUT ended with invalid points"
        assert "1/2 valid points" in warnings[0][1]
        assert "2/2 valid points" in warnings[1][1] and "REF drift exceeded +/-0.1 dB" in warnings[1][1]
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())

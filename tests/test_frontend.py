import os
import time
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QPushButton
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtGui import QPalette

from config.settings_service import AppSettings, SettingsService
from core.models import ENRPoint, ENRTable
from ui.main_window import MainWindow
from ui.measurement_plot import smooth_trace
from ui.styles import GREEN_BUTTON_HIGHLIGHT
from version import VERSION


def until(app, condition, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for Qt")


def test_campaign_remove_selection_remains_visible_without_focus(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(SettingsService(tmp_path / "settings.json"), AppSettings())
    campaign = window.enr.campaign
    try:
        window.tabs.setCurrentWidget(window.enr)
        window.enr.setCurrentWidget(campaign)
        window.show()
        table = campaign.table
        model = table.selectionModel()
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        original = [point.rf_hz for point in campaign.data.points]
        for row in (1, 3):
            model.select(table.model().index(row, 0), flags)
        button = next(b for b in campaign.findChildren(QPushButton) if b.text() == "Frequencies")
        button.setFocus()
        app.processEvents()
        for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.HighlightedText):
            palette = table.palette()
            assert palette.brush(QPalette.ColorGroup.Inactive, role) == palette.brush(QPalette.ColorGroup.Active, role)
        assert {index.row() for index in model.selectedRows()} == {1, 3}
        next(action for action in button.menu().actions() if action.text() == "Remove Selected Frequencies").trigger()
        assert [point.rf_hz for point in campaign.data.points] == [f for i, f in enumerate(original) if i not in (1, 3)]
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())


def test_nf_calibrate_highlight_follows_current_calibration(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = SettingsService(tmp_path / "settings.json")
    window = MainWindow(service, AppSettings())
    view = window.measurement
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    try:
        assert not view.calibrate.styleSheet()
        view.mode.setCurrentText("Downconverter")
        window.calibration_config = view.config()
        window._finish_calibration(True)
        assert "Valid" in view.calibration.text()
        assert view.calibrate.styleSheet() == GREEN_BUTTON_HIGHLIGHT
        lo = view.lo.value()
        view.lo.setValue(lo + 1)
        assert not view.calibrate.styleSheet()
        view.lo.setValue(lo)
        assert view.calibrate.styleSheet() == GREEN_BUTTON_HIGHLIGHT
        view.simulation.setChecked(True)
        assert not view.calibrate.styleSheet()
        view.simulation.setChecked(False)
        assert view.calibrate.styleSheet() == GREEN_BUTTON_HIGHLIGHT
        window._failed("Sweep", "HP8970 E20: no receiver calibration")
        assert not view.calibrate.styleSheet()
        window._finish_calibration(True)
        window._set_connection(False)
        assert not view.calibrate.styleSheet()
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())


def test_real_sweeps_require_a_compatible_calibration(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(SettingsService(tmp_path / "settings.json"), AppSettings())
    view = window.measurement
    requested, warnings = [], []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, body: warnings.append((title, body)))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    try:
        with monkeypatch.context() as patches:
            patches.setattr(window, "_submit", lambda action, payload: requested.append((action, payload)))
            view.begin(view.config().frequencies())
            previous_results = view.results
            view.single.click()
            view.auto.click()
            assert not requested and view.results is previous_results
            assert [title for title, _ in warnings] == ["Receiver calibration required"] * 2
            window.calibration_config = view.config()
            window._finish_calibration(True)
            view.single.click()
            assert requested[-1][0] == "Sweep" and requested[-1][1][1:] == (False, False)
            view.stop.setValue(100)
            view.single.click()
            assert len(requested) == 2  # A single point on the already calibrated grid is allowed.
            view.stop.setValue(105)
            view.start.setValue(105)
            view.single.click()
            assert len(requested) == 2 and warnings[-1][0] == "Receiver calibration required"
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())


def test_frontend_workflow_and_persistence(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = SettingsService(tmp_path / "settings.json")
    window = MainWindow(service, AppSettings())
    window.show()
    view = window.measurement
    try:
        assert window.windowTitle().endswith(f"V{VERSION}")
        assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == ["NF / Gain", "ENR Loader", "NF LineUp"]
        assert [window.enr.tabText(i) for i in range(2)] == ["ENR Table", "ENR Calibration"]
        assert window.tabs.currentIndex() == 0
        view.smoothing.setCurrentText("16")
        requested = []

        def select_calibration_factor(parent, title, label, factors, current, editable):
            assert factors[current] == "4"
            return "8", True

        with monkeypatch.context() as patches:
            patches.setattr(QInputDialog, "getItem", select_calibration_factor)
            patches.setattr(window, "_submit", lambda action, payload: requested.append((action, payload)))
            window.calibrate()
        [(action, (config, calibration_factor))] = requested
        assert action == "Calibrate receiver"
        assert config.smoothing == 16 and calibration_factor == 8
        saved = service.load()
        assert saved.receiver_calibration_smoothing == 8 and saved.measurement["smoothing"] == 16
        view.simulation.setChecked(True)
        view.mode.setCurrentText("Downconverter")
        view.stop.setValue(1400)
        view.start.setValue(1200)
        window.start_sweep(False)
        assert window.active == "Sweep"
        assert not window._submit("Test HP8970")
        until(app, lambda: window.active is None)
        assert view.results[0].rf_hz == 8_300_000_000 and view.results[-1].status == "OK"
        raw_gain = view.results[0].gain_db
        view.display_smoothing.setValue(20)
        assert view.plot.gain_display[0] != raw_gain
        assert view.results[0].gain_db == raw_gain
        view.table.selectRow(3)
        assert view.plot.cursor.value() == 8330
        view.plot.point_selected.emit(4)
        assert view.table.currentRow() == 4
        view.plot.gain_view.setYRange(20, 30, padding=0)
        view.plot.nf_view.setYRange(0, 3, padding=0)
        assert view.plot.gain_view.viewRange()[1] != view.plot.nf_view.viewRange()[1]
        view.plot._toggle("Markers", False)
        view.write_pdf(str(tmp_path / "report.pdf"), "Simulated NF / Gain")
        assert (tmp_path / "report.pdf").read_bytes().startswith(b"%PDF")
        window.start_sweep(True)
        until(app, lambda: view.sweep >= 2)
        assert "Simulated" in view.table.item(20, view.STATUS_COLUMN).text()
        window.stop()
        until(app, lambda: window.active is None)
        assert view.results[-1].status == "OK"
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())

    reopened = MainWindow(service, service.load())
    try:
        assert reopened.measurement.center.value() == 8400
        assert reopened.measurement.smoothing.currentText() == "16"
        assert reopened.settings.receiver_calibration_smoothing == 8
        assert reopened.measurement.display_smoothing.value() == 20
        assert reopened.measurement.plot.state()["limits"]["Gain"] == [20, 30]
        assert reopened.measurement.plot.state()["limits"]["NF"] == [0, 3]
        assert not reopened.measurement.plot.options["Markers"]
    finally:
        reopened.close()
        until(app, lambda: not reopened.thread.isRunning())


def test_display_smoothing_uses_bandwidth_and_preserves_gaps():
    x = np.arange(7, dtype=float)
    raw = np.array([3, 0, 3, np.nan, 12, 0, 12])
    np.testing.assert_equal(smooth_trace(x, raw, 0), raw)
    np.testing.assert_allclose(smooth_trace(x, raw, 40), [1.5, 2, 1.5, np.nan, 6, 8, 6])
    np.testing.assert_equal(raw, [3, 0, 3, np.nan, 12, 0, 12])


def test_nf_lineup_updates_and_persists(tmp_path):
    app = QApplication.instance() or QApplication([])
    service = SettingsService(tmp_path / "settings.json")
    window = MainWindow(service, AppSettings())
    lineup = window.nf_lineup
    try:
        assert lineup.stage_count.value() == 4
        assert lineup.stage_count.maximum() == len(lineup.stages) == 10
        pad, amplifier, *_ = lineup.stages
        assert not amplifier.device.text()
        pad.kind.setCurrentText("Attenuator")
        pad.loss.setValue(3)
        amplifier.kind.setCurrentText("Amplifier")
        amplifier.device.setText("LNA 8.4 GHz")
        amplifier.gain.setValue(20)
        amplifier.noise.setValue(1)
        assert not pad.gain.isEnabled() and not amplifier.loss.isEnabled()
        assert pad.cumulative_gain.text() == "-3.000"
        assert lineup.total_gain.text() == "17.000 dB"
        assert lineup.total_nf.text() == "4.000 dB"
        lineup.stage_count.setValue(10)
        last = lineup.stages[-1]
        last.kind.setCurrentText("Attenuator")
        last.loss.setValue(2)
        assert not last.kind.isHidden()
        assert lineup.total_gain.text() == "15.000 dB"
        lineup.stage_count.setValue(1)
        assert amplifier.kind.isHidden()
        assert amplifier.device.isHidden()
        assert lineup.total_gain.text() == "-3.000 dB"
        assert lineup.total_nf.text() == "3.000 dB"
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())

    reopened = MainWindow(service, service.load())
    try:
        assert reopened.nf_lineup.stage_count.value() == 1
        assert reopened.nf_lineup.total_nf.text() == "3.000 dB"
        reopened.nf_lineup.stage_count.setValue(2)
        assert not reopened.nf_lineup.stages[1].kind.isHidden()
        assert reopened.nf_lineup.stages[1].gain.value() == 20
        assert reopened.nf_lineup.stages[1].device.text() == "LNA 8.4 GHz"
        assert reopened.nf_lineup.total_nf.text() == "4.000 dB"
        reopened.nf_lineup.stage_count.setValue(10)
        assert reopened.nf_lineup.total_gain.text() == "15.000 dB"
        reopened.nf_lineup.stage_count.setValue(2)
        reopened.nf_lineup.stages[0].kind.setCurrentText("Bypass")
        assert reopened.nf_lineup.total_nf.text() == "1.000 dB"
    finally:
        reopened.close()
        until(app, lambda: not reopened.thread.isRunning())


def test_incomplete_upload_is_not_marked_as_working_enr(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(SettingsService(tmp_path / "settings.json"), AppSettings())
    report = {}

    def capture(box):
        report["summary"] = box.informativeText()
        report["rows"] = box.detailedText()

    monkeypatch.setattr(QMessageBox, "exec", capture)
    window.pending_enr_name = "Noise source"
    window.pending_enr_table = ENRTable([ENRPoint(10, "MHz", 5.51)])
    result = {
        "expected_points": 1, "verified_points": 0, "matches": 0, "points": [],
        "tolerance_db": 0.005, "error": "10 MHz: Read timeout",
    }
    try:
        window._show_enr_verification("Upload ENR", result)
        assert window.working_enr_table is None
        assert "incomplete" in window.enr.transfer_status.text()
        assert "10 MHz: Read timeout" in report["summary"]
        assert "Not read" in report["rows"]
    finally:
        window.close()
        until(app, lambda: not window.thread.isRunning())

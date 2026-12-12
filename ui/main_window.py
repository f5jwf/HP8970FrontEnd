from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime
from threading import Event

from PySide6.QtCore import QByteArray, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMessageBox, QProgressBar, QTabWidget, QVBoxLayout, QWidget,
)

from core.enr_campaign import Curve, PHASES
from core.measurement import MHZ, SMOOTHING_FACTORS, MeasurementConfig
from ui.communication_worker import CommunicationWorker
from ui.enr_loader import ENRLoaderWidget
from ui.instrument_config import InstrumentConfigDialog
from ui.logging_panel import LogDockWidget
from ui.measurement_widget import NFGainWidget
from ui.nf_lineup_widget import NFLineUpWidget
from ui.styles import GREEN_BUTTON_HIGHLIGHT
from version import VERSION


class MainWindow(QMainWindow):
    request = Signal(str, object, object, object)

    def __init__(self, settings_service, settings) -> None:
        super().__init__()
        self.settings_service = settings_service
        self.settings = settings
        self.active: str | None = None
        self.cancel = Event()
        self.closing = False
        self.calibration_config = None
        self.calibrated_here = False
        self.pending_enr_name = ""
        self.working_enr_table = None
        self.enr_plan = None
        self.instrument_connected = False
        self.setWindowTitle(f"HP8970 Frontend — V{VERSION}")
        self.resize(1110, 780)

        central = QWidget()
        layout = QVBoxLayout(central)
        author = QLabel("by F5jwf")
        author.setStyleSheet("color: #506070; font-size: 11px;")
        title = QLabel("HP8970 Frontend")
        title.setStyleSheet("font-size: 25px; font-weight: 650; color: #172635;")
        heading = QHBoxLayout()
        heading.setSpacing(6)
        heading.addWidget(title)
        heading.addWidget(author, alignment=Qt.AlignmentFlag.AlignTop)
        heading.addStretch()
        layout.addLayout(heading)
        self.tabs = QTabWidget()
        self.measurement = NFGainWidget(settings)
        self.enr = ENRLoaderWidget(settings)
        self.nf_lineup = NFLineUpWidget(settings.nf_lineup, settings.nf_lineup_count)
        self.tabs.addTab(self.measurement, "NF / Gain")
        self.tabs.addTab(self.enr, "ENR Loader")
        self.tabs.addTab(self.nf_lineup, "NF LineUp")
        layout.addWidget(self.tabs)
        self.setCentralWidget(central)

        self.connection = QLabel("Disconnected")
        self.progress = QProgressBar()
        self.progress.setFixedWidth(150)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.connection)
        self.log = LogDockWidget(self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log)
        self.log.hide()
        self._menus()
        self.measurement.start_requested.connect(self.start_sweep)
        self.measurement.stop_requested.connect(self.stop)
        self.measurement.calibrate_requested.connect(self.calibrate)
        self.measurement.enr_changed.connect(self._forget_working_enr)
        self.enr.instrument_requested.connect(self._enr_operation)
        self.enr.message.connect(self.statusBar().showMessage)
        self.enr.campaign.calibrate_requested.connect(self.calibrate_enr)
        self.enr.campaign.acquire_requested.connect(self.acquire_enr)
        self.enr.campaign.stop_requested.connect(self.stop)
        for widget in (
            self.measurement.mode, self.measurement.sideband, self.measurement.center,
            self.measurement.lo, self.measurement.start, self.measurement.stop, self.measurement.step,
        ):
            signal = widget.valueChanged if hasattr(widget, "valueChanged") else widget.currentIndexChanged
            signal.connect(self._calibration_label)
        self.measurement.simulation.toggled.connect(self._calibration_label)
        self._calibration_label()
        if settings.window_geometry:
            self.restoreGeometry(QByteArray.fromHex(settings.window_geometry.encode("ascii")))

        self.thread = QThread(self)
        self.worker = CommunicationWorker()
        self.worker.moveToThread(self.thread)
        self.thread.finished.connect(self.worker.deleteLater)
        self.request.connect(self.worker.execute)
        self.worker.finished.connect(self._finished)
        self.worker.failed.connect(self._failed)
        self.worker.connection.connect(self._set_connection)
        self.worker.sweep_started.connect(self._begin_pass)
        self.worker.point.connect(self._point)
        self.worker.campaign_point.connect(self._campaign_point)
        self.worker.operation_status.connect(self._show_operation_status)
        self.thread.start()
        self.plot_timer = QTimer(self)
        self.plot_timer.timeout.connect(self.measurement.refresh_plot)
        self.plot_timer.start(65)

    def _set_connection(self, connected: bool) -> None:
        self.connection.setText("Prologix connected" if connected else "Disconnected")
        if self.instrument_connected and not connected:
            self.working_enr_table = None
        self.instrument_connected = connected
        if not connected and self.enr_plan and not self.enr_plan.settings.simulated:
            self.enr.campaign.invalidate("Prologix disconnected", force=self.active == "ENR Acquire")
            self.enr_plan = None
            self.working_enr_table = None
        if not connected and self.calibrated_here:
            self.calibrated_here = False
            self._calibration_label()

    def _show_operation_status(self, message: str) -> None:
        self.statusBar().showMessage(message)
        if self.active in {"Upload ENR", "Verify ENR"}:
            self.enr.transfer_status.setText(message)

    def _menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction("Export Measurement CSV...", self.measurement.save_csv)
        file_menu.addAction("Print PDF...", self.measurement.save_pdf)
        file_menu.addSeparator()
        file_menu.addAction("Exit", self.close)
        instrument = self.menuBar().addMenu("&Instrument")
        self.instrument_menu = instrument
        instrument.addAction("Configuration...", self.configure)
        instrument.addSeparator()
        for operation in ("Connect", "Disconnect", "Test Prologix", "Test HP8970", "Test Both"):
            instrument.addAction(operation, lambda op=operation: self._submit(op))
        instrument.addSeparator()
        instrument.addAction(self.log.toggleViewAction())
        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction("About", lambda: QMessageBox.about(self, "HP8970 Frontend", f"HP8970 Frontend V{VERSION}\nby F5jwf"))

    def _save(self) -> None:
        self.settings.measurement = self.measurement.persisted_config()
        self.settings.graph = self.measurement.plot.state()
        self.settings.window_geometry = bytes(self.saveGeometry().toHex()).decode("ascii")
        self.settings.enr_slot_default = self.enr.slot.value()
        self.settings.last_active_tab = self.enr.tabText(self.enr.currentIndex())
        self.settings.enr_calibration = self.enr.campaign.data.to_dict()
        self.settings.nf_lineup = self.nf_lineup.persisted_stages()
        self.settings.nf_lineup_count = self.nf_lineup.stage_count.value()
        self.settings_service.save(self.settings)

    def configure(self) -> None:
        dialog = InstrumentConfigDialog(self.settings, self)
        if dialog.exec():
            changed = any(
                getattr(self.settings, key) != value
                for key, value in dialog.values().items()
                if key != "csv_delimiter"
            )
            for key, value in dialog.values().items():
                setattr(self.settings, key, value)
            self.enr.update_model()
            if changed:
                self._forget_working_enr()
            try:
                self._save()
            except OSError as exc:
                QMessageBox.warning(self, "Configuration", str(exc))
            if changed:
                self._submit("Disconnect")

    def _submit(self, operation: str, payload=None) -> bool:
        if self.active is not None:
            return False
        if operation in {"Disconnect", "Upload ENR", "Verify ENR", "Calibrate receiver"} or (
            operation == "Sweep" and not payload[2]
        ):
            self.enr.campaign.invalidate(operation)
            self.enr_plan = None
        self.active = operation
        self.cancel = Event()
        self.instrument_menu.setEnabled(False)
        self.enr.set_busy(True)
        self.measurement.busy(True, operation in {"Sweep", "Calibrate receiver"})
        if operation == "Calibrate receiver":
            self.progress.setRange(0, 0)
            self.progress.show()
            self.statusBar().showMessage(f"Calibrating receiver | Smoothing {payload[1]}")
        elif operation == "ENR Calibrate":
            self.progress.setRange(0, 0)
            self.progress.show()
            count = (payload.receiver.stop_hz - payload.receiver.start_hz) // payload.receiver.step_hz + 1
            self.statusBar().showMessage(
                f"ENR: calibrating receiver | {count} points | Arithmetic smoothing x{payload.settings.cal_smoothing}"
            )
        else:
            self.statusBar().showMessage(operation)
        self.request.emit(operation, replace(self.settings), payload, self.cancel)
        return True

    def _enr_operation(self, operation, payload) -> None:
        if self.active:
            return
        self.pending_enr_name = self.enr.table_name or "ENR Loader table"
        self.pending_enr_table = payload[0]
        if operation == "Upload ENR":
            self._forget_working_enr()
            self.measurement.enr_name = ""
            self.measurement._refresh_enr_label()
            self._calibration_label()
        self.enr.transfer_status.setText(f"{operation}: {self.pending_enr_name}...")
        self._submit(operation, payload)

    def _forget_working_enr(self) -> None:
        self.working_enr_table = None
        self.enr.campaign.invalidate("Working ENR changed")
        self.enr_plan = None
        self.calibrated_here = False
        self._calibration_label()

    def start_sweep(self, auto: bool) -> None:
        if self.active:
            return
        simulated = self.measurement.simulation.isChecked()
        try:
            config = self.measurement.config()
            points = config.validate(self.settings.device_type, simulated)
        except ValueError as exc:
            self._show_error("Sweep", str(exc))
            return
        if not simulated and not (self.calibrated_here and self._calibration_matches(config)):
            self._show_error(
                "Receiver calibration required",
                "No valid HP8970 calibration for this sweep. Use Calibrate in NF / Gain before starting a measurement.",
            )
            return
        if not simulated and self.working_enr_table is not None:
            low, high = (self.working_enr_table.points[i].frequency_hz for i in (0, -1))
            if points[0].rf_hz < low or points[-1].rf_hz > high:
                self._show_error("Sweep", "The working ENR table does not cover the RF sweep.")
                return
        elif not simulated:
            confirm = QMessageBox.question(
                self, "Working ENR",
                "Confirm that the HP8970 working ENR table is correct and covers the RF frequencies.",
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        if not simulated and config.mode == "Downconverter":
            confirm = QMessageBox.question(
                self, "Downconverter",
                f"Confirm the external LO is at {config.lo_hz / MHZ:g} MHz and the {config.sideband} "
                "signal path rejects the image frequency.",
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        self.measurement.begin(points)
        self.progress.setRange(0, len(points))
        self.progress.setValue(0)
        self.progress.show()
        self._submit("Sweep", (config, auto, simulated))

    def stop(self) -> None:
        self.cancel.set()
        self.measurement.halt.setEnabled(False)
        self.enr.campaign.stop_button.setEnabled(False)
        self.statusBar().showMessage("Stopping...")

    def _begin_pass(self, sweep: int) -> None:
        self.measurement.begin_pass(sweep)
        self.progress.setValue(0)
        self.statusBar().showMessage(f"Sweep {sweep}")

    def _point(self, point, index: int) -> None:
        self.measurement.add_point(point)
        self.progress.setValue(index)
        prefix = "Simulation" if self.measurement.result_simulation else "Sweep"
        self.statusBar().showMessage(f"{prefix} {point.sweep} | {index}/{self.progress.maximum()} | {point.status}")

    def calibrate_enr(self) -> None:
        if self.active:
            return
        widget = self.enr.campaign
        camp = widget.data
        simulated = camp.settings.simulated
        try:
            plan = widget.plan(self._calibration_address())
            if not simulated and self.settings.device_type == "HP8970A":
                if self.working_enr_table is None or Curve.from_enr(self.working_enr_table) != plan.reference:
                    raise ValueError("In ENR Table, use Upload & Verify or Verify on Instrument with this REF table first.")
            if not simulated and self.working_enr_table is not None and Curve.from_enr(self.working_enr_table) != plan.reference:
                raise ValueError("The campaign REF table does not match the verified working ENR.")
        except ValueError as exc:
            self._show_error("ENR Calibration", str(exc))
            return
        cfg = plan.receiver
        warning = ""
        temps = [camp.metadata.get(key) for key in ("temp_ref", "temp_dut")]
        if all(isinstance(value, (int, float)) for value in temps):
            if abs(temps[0] - temps[1]) > camp.settings.temp_limit:
                warning = f"\nCold temperatures differ by more than {camp.settings.temp_limit:g} C."
        else:
            warning = "\nCold temperatures not both recorded."
        if cfg.mode == "Downconverter":
            warning += f"\nConfirm LO {cfg.lo_hz / MHZ:g} MHz and image rejection for {cfg.sideband}."
        if not simulated and self.settings.device_type == "HP8970B":
            warning += "\nConfirm the active HP8970B REF table at the instrument; slot readback is not supported."
        if camp.calibration_id:
            warning += "\nStarting a new calibration discards this campaign's acquired readings."
        if not simulated:
            warning += "\nLet the receiver warm up for at least one hour and stabilize both sources. "
            warning += "Check connections and avoid leaving the source powered for long periods. "
            warning += "Temperatures are recorded only; no instrument cold-temperature correction is applied."
        prefix = "SIMULATED receiver" if simulated else "Connect NS REF directly to the HP8970 input and confirm the REF ENR is active."
        if not widget.ask(
            f"{prefix}\n\n{cfg.mode} | Physical input {cfg.start_hz / MHZ:g} to {cfg.stop_hz / MHZ:g} MHz "
            f"by {cfg.step_hz / MHZ:g} MHz | Calibration smoothing {plan.settings.cal_smoothing}."
            f"\nConfirm this regular receiver calibration grid.{warning}"
        ):
            return
        widget.prepare_calibration()
        self.enr_plan = plan
        if not simulated:
            self.calibrated_here = False
            self._calibration_label()
        logging.getLogger(__name__).info(
            "ENR calibration %s %s REF=%s model=%s connection=%s RF=[%d..%d] FI=[%d..%d] step=%d points=%d settings=%s",
            camp.metadata, plan.settings.segment, plan.reference.fingerprint, plan.model, plan.identity,
            plan.points[0].rf_hz, plan.points[-1].rf_hz, cfg.start_hz, cfg.stop_hz, cfg.step_hz,
            len(plan.points), plan.settings,
        )
        self._submit("ENR Calibrate", plan)

    def acquire_enr(self, phase) -> None:
        widget = self.enr.campaign
        plan = self.enr_plan
        if self.active or not widget.session or plan is None or phase not in PHASES:
            return
        prerequisites = {"REF": None, "DUT": "REF", "REF2": "DUT"}[phase]
        if prerequisites and prerequisites not in widget.data.completed:
            return
        instructions = {
            "REF": "Connect NS REF to the input reference plane of the complete setup.",
            "DUT": "Replace NS REF with NS DUT at the same input reference plane.",
            "REF2": "Reconnect NS REF to the same input reference plane to check drift.",
        }
        if not plan.settings.simulated and not widget.ask(
            instructions[phase] + "\nConfirm that the setup, LO, sideband, working ENR table and receiver calibration are unchanged."
        ):
            return
        counts = widget.prepare_phase(phase)
        if counts is None:
            return
        self.progress.setRange(0, len(counts) * plan.settings.repeats)
        self.progress.setValue(sum(counts))
        self.progress.show()
        self._submit("ENR Acquire", (plan, widget.session, phase, counts))

    def _campaign_point(self, phase, index, reading, error):
        if self.active == "ENR Acquire":
            self.enr.campaign.sample(phase, index, reading, error)
            repeats = self.enr_plan.settings.repeats
            point = self.enr.campaign.data.points[index]
            count = repeats if error else len(point.readings[phase])
            self.progress.setValue(index * repeats + count)
            self.statusBar().showMessage(f"ENR {phase} | {index + 1}/{len(self.enr_plan.points)} | {error or 'Acquiring'}")

    def calibrate(self) -> None:
        if self.active:
            return
        if self.measurement.simulation.isChecked():
            QMessageBox.information(self, "Receiver Calibration", "Receiver calibration requires the HP8970.")
            return
        try:
            config = self.measurement.config()
            points = config.validate(self.settings.device_type)
            if config.start_hz == config.stop_hz:
                raise ValueError("Receiver calibration needs a sweep with distinct input bounds.")
            limit = {"HP8970A": 81, "HP8970B": 181}[self.settings.device_type]
            if len(points) > limit:
                raise ValueError(f"{self.settings.device_type} receiver calibration supports at most {limit} points.")
        except ValueError as exc:
            self._show_error("Receiver Calibration", str(exc))
            return
        source = self.measurement.enr_name or "Unknown"
        if self.working_enr_table is not None:
            low, high = (self.working_enr_table.points[i].frequency_hz for i in (0, -1))
            if config.start_hz < low or config.stop_hz > high:
                self._show_error("Receiver Calibration", "The working ENR table does not cover the physical input range.")
                return
        factors = [str(factor) for factor in SMOOTHING_FACTORS]
        saved = self.settings.receiver_calibration_smoothing
        selected, accepted = QInputDialog.getItem(
            self, "Receiver Calibration",
            f"Connect the noise source directly to the HP8970 input and verify the working ENR table ({source}).\n\n"
            f"Mode: {config.mode}{f' / {config.sideband}' if config.mode == 'Downconverter' else ''}\n"
            f"Physical input: {config.start_hz / MHZ:g} to {config.stop_hz / MHZ:g} MHz.\n\n"
            "Calibration Smoothing (OK starts calibration)",
            factors, factors.index(str(saved)) if str(saved) in factors else factors.index("4"), False,
        )
        if not accepted:
            return
        smoothing = int(selected)
        self.settings.receiver_calibration_smoothing = smoothing
        try:
            self._save()
        except OSError as exc:
            self._show_error("Save configuration", str(exc))
        self.calibration_config = config
        self.calibrated_here = False
        self._calibration_label()
        self._submit("Calibrate receiver", (config, smoothing))

    def _calibration_matches(self, config: MeasurementConfig) -> bool:
        data = self.settings.receiver_calibration
        if not data:
            return False
        start, stop, step = data["range"]
        return (
            data["model"] == self.settings.device_type
            and data["source"] == (self.measurement.enr_name or "Unknown")
            and step > 0
            and start <= config.start_hz <= config.stop_hz <= stop
            and (config.start_hz - start) % step == 0
            and (config.start_hz == config.stop_hz or config.step_hz % step == 0)
            and data.get("address") == self._calibration_address()
            and data.get("mode") == config.mode
            and (config.mode == "Direct" or (
                data.get("sideband") == config.sideband and data.get("lo_hz") == config.lo_hz
            ))
        )

    def _calibration_label(self) -> None:
        data = self.settings.receiver_calibration
        if not data:
            self.measurement.calibrate.setStyleSheet("")
            self.measurement.calibration.setText("Receiver calibration: Not calibrated (no session record)")
            return
        compatible = self._calibration_matches(self.measurement._config())
        start, stop, step = (value / MHZ for value in data["range"])
        smoothing = data.get("smoothing")
        smoothing_detail = f" | Smoothing {smoothing}" if smoothing is not None else ""
        warning = " | Configuration differs" if not compatible else ""
        valid = self.calibrated_here and compatible and not self.measurement.simulation.isChecked()
        status = "Valid" if valid else "Unknown"
        self.measurement.calibrate.setStyleSheet(GREEN_BUTTON_HIGHLIGHT if valid else "")
        self.measurement.calibration.setText(
            f"Receiver calibration: {status} | {data['date']} | {data['model']} | {data['source']} | "
            f"{start:g} to {stop:g} MHz, step {step:g} MHz{smoothing_detail}{warning}"
        )

    def _calibration_address(self) -> list:
        return [self.settings.prologix_ip, self.settings.prologix_port, self.settings.gpib_address]

    def _idle(self) -> None:
        self.active = None
        self.progress.hide()
        self.instrument_menu.setEnabled(True)
        self.enr.set_busy(False)
        self.measurement.busy(False)
        self.measurement.refresh_plot()

    def _finished(self, operation, result) -> None:
        stopped = self.cancel.is_set()
        self._idle()
        if self.closing:
            self.close()
            return
        if operation == "Sweep":
            count = self.measurement.finish(stopped)
            label = "Sweep stopped" if stopped else "Sweep complete"
            self.statusBar().showMessage(f"{label} | {count}/{len(self.measurement.results)} valid points")
        elif operation == "Calibrate receiver":
            self._finish_calibration(result)
        elif operation == "ENR Calibrate":
            self.enr.campaign.calibration_done(result)
            if result and self.enr_plan and not self.enr_plan.settings.simulated:
                config = self.enr_plan.receiver
                self.settings.receiver_calibration = {
                    "date": result["date"], "model": self.settings.device_type,
                    "source": self.enr.campaign.data.metadata.get("reference_source") or "Campaign REF",
                    "range": result["range_hz"], "address": self._calibration_address(), "mode": config.mode,
                    "sideband": config.sideband if config.mode == "Downconverter" else None,
                    "lo_hz": config.lo_hz if config.mode == "Downconverter" else None,
                    "smoothing": self.enr_plan.settings.cal_smoothing,
                }
                self._calibration_label()
            if not result:
                self.enr_plan = None
            self.statusBar().showMessage("ENR receiver calibrated" if result else "ENR receiver calibration stopped")
            self._save_campaign_state()
            if result and self.enr_plan and not self.enr_plan.settings.simulated:
                status = result["status_byte"]
                QMessageBox.information(
                    self, "Receiver Calibration Complete",
                    f"HP8970 confirmed calibration complete in {result['duration_s']:.1f} s "
                    f"(status {status}, 0x{status:02X}).\n"
                    f"Calibration smoothing programmed: x{result['smoothing']} (arithmetic). "
                    f"Measurement smoothing restored: x{self.enr_plan.settings.smoothing}.\n\n"
                    "Next: connect NS REF to the input reference plane of the complete setup and click Measure REF. "
                    "Leave the source in place if it is already connected directly with no accessories.",
                )
        elif operation == "ENR Acquire":
            phase = self.enr.campaign.active_phase
            self.enr.campaign.phase_done(result)
            self._save_campaign_state()
            self._report_enr_acquisition(phase, result)
        elif operation in {"Upload ENR", "Verify ENR"}:
            self._show_enr_verification(operation, result)
        elif operation.startswith("Test"):
            QMessageBox.information(self, operation, str(result))
            self.statusBar().showMessage(str(result))
        else:
            self.statusBar().showMessage(str(result))

    def _report_enr_acquisition(self, phase: str, completed: bool) -> None:
        label = {"REF": "Measure REF", "DUT": "Measure DUT", "REF2": "Check REF"}[phase]
        if not completed:
            self.statusBar().showMessage(f"{label} stopped | Acquired readings retained")
            return

        campaign = self.enr.campaign.data
        repeats = campaign.settings.repeats
        valid = sum(
            len(point.readings.get(phase, ())) == repeats and phase not in point.errors
            for point in campaign.points
        )
        total = len(campaign.points)
        drift = phase == "REF2" and campaign.drift_exceeded()
        title = f"{label} complete" if valid == total else f"{label} ended with {'invalid points' if valid else 'no valid points'}"
        self.statusBar().showMessage(f"{title} | {valid}/{total} valid points")
        lines = [f"{valid}/{total} valid points with {repeats} reading(s) per point."]
        if campaign.settings.simulated:
            lines.insert(0, "SIMULATED")
        if valid < total:
            lines.append("Check the point statuses in the campaign grid before continuing.")
        if drift:
            lines.append(
                f"REF drift exceeded +/-{campaign.settings.drift_limit:g} dB. "
                "Review Differences / REF Drift and repeat the segment before export."
            )
        elif valid:
            lines.append({
                "REF": "Next: replace NS REF with NS DUT at the same input reference plane and click Measure DUT.",
                "DUT": "Next: click Compute ENR DUT, or reconnect NS REF and run Check REF to check for drift.",
                "REF2": "Next: review Differences / REF Drift, then click Compute ENR DUT.",
            }[phase])
        report = QMessageBox.warning if valid < total or drift else QMessageBox.information
        report(self, title, "\n\n".join(lines))

    def _show_enr_verification(self, operation: str, result: dict) -> None:
        expected = result["expected_points"]
        read = result["verified_points"]
        matches = result["matches"]
        passed = matches == expected and not result["error"]
        if passed:
            title = "ENR verified"
            if self.measurement.enr_name != self.pending_enr_name:
                self.calibrated_here = False
            self.working_enr_table = self.pending_enr_table
            self.measurement.enr_name = self.pending_enr_name
            self.measurement._refresh_enr_label()
            self._calibration_label()
        elif read < expected or result["error"]:
            title = "ENR verification incomplete"
        else:
            title = "ENR differences detected"
        if not passed and self.measurement.enr_name == self.pending_enr_name:
            self.measurement.enr_name = ""
            self.measurement._refresh_enr_label()
            self._forget_working_enr()
        summary = f"{title} | {self.pending_enr_name} | {matches}/{expected} points match"
        self._show_operation_status(summary)
        self.enr.transfer_status.setText(summary)
        report = QMessageBox(self)
        report.setWindowTitle(title)
        report.setIcon(QMessageBox.Icon.Information if passed else QMessageBox.Icon.Warning)
        report.setTextFormat(Qt.TextFormat.PlainText)
        report.setText(f"{self.pending_enr_name} on {self.settings.device_type} (GPIB {self.settings.gpib_address})")
        message = f"{read}/{expected} points read. {matches}/{expected} match within ±{result['tolerance_db']:g} dB."
        if operation == "Upload ENR" and not passed:
            message += "\nUpload sent, but not verified. Use Verify on Instrument to retry without resending the table."
        if result["error"]:
            message += f"\n{result['error']}"
        report.setInformativeText(message)
        points = {row["frequency_mhz"]: row for row in result["points"]}
        lines = ["Frequency (MHz)   Expected (dB)   Read (dB)   Delta (dB)   Status"]
        for point in self.pending_enr_table.points:
            frequency = round(point.frequency_hz / MHZ)
            row = points.get(frequency)
            if row is None:
                lines.append(f"{frequency:15d}   {point.enr_db:13.2f}   {'-':>9}   {'-':>10}   Not read")
            else:
                status = "Match" if row["within_tolerance"] else "Different"
                lines.append(
                    f"{frequency:15d}   {row['expected_enr_db']:13.2f}   "
                    f"{row['measured_enr_db']:9.2f}   {row['delta_db']:+10.2f}   {status}"
                )
        report.setDetailedText("\n".join(lines))
        report.exec()

    def _finish_calibration(self, completed: bool) -> None:
        if not completed:
            self.statusBar().showMessage("Receiver calibration stopped")
            return
        config = self.calibration_config
        self.settings.receiver_calibration = {
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "model": self.settings.device_type,
            "source": self.measurement.enr_name or "Unknown",
            "range": [config.start_hz, config.stop_hz, config.step_hz],
            "address": self._calibration_address(),
            "mode": config.mode,
            "sideband": config.sideband if config.mode == "Downconverter" else None,
            "lo_hz": config.lo_hz if config.mode == "Downconverter" else None,
            "smoothing": self.settings.receiver_calibration_smoothing,
        }
        self.calibrated_here = True
        self._calibration_label()
        try:
            self._save()
        except OSError as exc:
            self._show_error("Save configuration", str(exc))
        self.statusBar().showMessage("Receiver calibration complete")
        QMessageBox.information(self, "Receiver Calibration", "Calibration complete. Reconnect the DUT.")

    def _show_error(self, operation: str, message: str) -> None:
        self.statusBar().showMessage(f"{operation}: {message}")
        QMessageBox.warning(self, operation, message)

    def _save_campaign_state(self):
        try:
            self._save()
        except OSError as exc:
            self._show_error("Save campaign settings", str(exc))

    def _failed(self, operation: str, message: str) -> None:
        self._idle()
        if operation in {"Upload ENR", "Verify ENR"}:
            self.enr.transfer_status.setText(f"{operation} failed: {message}")
        if operation == "Sweep":
            self.measurement.finish(self.cancel.is_set())
            if "HP8970 E20:" in message:
                self.calibrated_here = False
                self._calibration_label()
        if operation in {"ENR Calibrate", "ENR Acquire"}:
            if operation == "ENR Calibrate":
                self.enr.campaign.calibration_done(None)
            else:
                self.enr.campaign.invalidate(message, force=True)
            self.enr_plan = None
            if not self.closing:
                self._save_campaign_state()
        if self.closing:
            self.close()
        else:
            self._show_error(operation, message)

    def closeEvent(self, event) -> None:
        if self.active:
            self.closing = True
            self.stop()
            event.ignore()
            return
        if not self.closing:
            self.closing = True
            self._submit("Disconnect")
            event.ignore()
            return
        try:
            self._save()
        except OSError:
            logging.getLogger(__name__).exception("Could not save configuration")
        logging.getLogger().removeHandler(self.log.handler)
        self.thread.quit()
        self.thread.wait()
        super().closeEvent(event)

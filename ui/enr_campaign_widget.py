from __future__ import annotations

import logging
from dataclasses import asdict, fields, replace
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.calibration import CalibrationTable
from core.enr_campaign import (
    PHASES, Campaign, CampaignConfig, CampaignPoint, Curve,
    export_campaign, export_dut, finite, hz, import_campaign, read_csv,
)
from core.measurement import MAX_POINTS, MHZ, SMOOTHING_FACTORS
from core.models import ENRTable
from instrument.drivers import HP8970ADriver
from ui.styles import GREEN_BUTTON_HIGHLIGHT


LOG = logging.getLogger(__name__)
ASSIGNABLE = {
    "Frequency": "rf_hz", "ENR_REF_dB": "enr_ref", "Gain_NS_REF_dB": "manual_ref",
    "Gain_NS_DUT_dB": "manual_dut", "Loss_REF_dB": "loss_ref", "Loss_DUT_dB": "loss_dut",
    "ENR_Nominal_dB": "nominal",
}
LABELS = {
    "Frequency": "RF (MHz)", "FI_MHz": "IF (MHz)", "ENR_REF_dB": "ENR REF",
    "Gain_NS_REF_dB": "Gain REF", "Gain_NS_DUT_dB": "Gain DUT", "Delta_Gain_dB": "Delta Gain",
    "Loss_REF_dB": "L REF", "Loss_DUT_dB": "L DUT", "ENR_DUT_dB": "ENR DUT",
    "ENR_Nominal_dB": "Nominal", "Delta_Nominal_dB": "Delta Nominal",
}
GRID = ("Frequency", "FI_MHz", "ENR_REF_dB", "Gain_NS_REF_dB", "Gain_NS_DUT_dB",
        "Delta_Gain_dB", "Loss_REF_dB", "Loss_DUT_dB", "ENR_DUT_dB", "ENR_Nominal_dB",
        "Delta_Nominal_dB", "Status")


def combo(values, current):
    widget = QComboBox()
    widget.addItems([str(value) for value in values])
    widget.setCurrentText(str(current))
    return widget


def number(value, low, high, decimals=2):
    widget = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        widget.setDecimals(decimals)
    widget.setRange(low, high)
    widget.setValue(value)
    return widget


class CampaignDialog(QDialog):
    def __init__(self, camp, parent):
        super().__init__(parent)
        self.setWindowTitle("ENR Campaign Setup")
        self.setMinimumWidth(440)
        outer = QVBoxLayout(self)
        tabs = QTabWidget()
        outer.addWidget(tabs)
        item = camp.settings
        meta = camp.metadata
        down = combo(("Direct", "Downconverter"), item.mode)
        self.setup = {
            "segment": QLineEdit(item.segment), "mode": down,
            "lo_hz": number(item.lo_hz / MHZ, 10, 99999, 6),
            "sideband": combo(("USB", "LSB"), item.sideband),
            "cal_smoothing": combo(SMOOTHING_FACTORS, item.cal_smoothing),
            "smoothing": combo(SMOOTHING_FACTORS, item.smoothing),
            "repeats": number(item.repeats, 1, 1000, 0),
            "settle_ms": number(item.settle_ms, 0, 60000, 0),
            "temp_limit": number(item.temp_limit, 0, 100),
            "drift_limit": number(item.drift_limit, 0, 100),
            "simulated": QCheckBox(),
        }
        self.setup["simulated"].setChecked(item.simulated)
        labels = ("Segment", "Mode", "LO (MHz)", "Sideband", "Calibration Smoothing", "Measure Smoothing",
                  "Readings per point", "Settling delay (ms)", "Temperature warning (C)", "REF drift warning (dB)",
                  "Simulation")
        page = QWidget()
        form = QFormLayout(page)
        for label, widget in zip(labels, self.setup.values()):
            form.addRow(label, widget)
        self.losses = [number(value, 0, 999) for value in (camp.loss_ref, camp.loss_dut)]
        for phase, widget in zip(("REF", "DUT"), self.losses):
            form.addRow(f"Default L_{phase} (dB)", widget)
        tabs.addTab(page, "Acquisition")
        for key in ("lo_hz", "sideband"):
            down.currentTextChanged.connect(lambda value, w=self.setup[key]: w.setEnabled(value != "Direct"))
            self.setup[key].setEnabled(item.mode != "Direct")
        page = QWidget()
        form = QFormLayout(page)
        self.info = {}
        for key, label in {
            "ref_name": "NS REF name", "ref_serial": "NS REF serial", "ref_date": "NS REF calibration date",
            "dut_name": "NS DUT name", "dut_serial": "NS DUT serial", "temp_ref": "REF cold temperature (C)",
            "temp_dut": "DUT cold temperature (C)", "setup": "Setup / reference plane",
            "adapters": "Adapters / cables",
        }.items():
            widget = self.info[key] = QLineEdit(str(meta.get(key, "")))
            form.addRow(label, widget)
        tabs.addTab(page, "Identification")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _apply(self):
        metadata = {k: w.text().strip() for k, w in self.info.items()}
        try:
            for name in ("temp_ref", "temp_dut"):
                if metadata[name]:
                    metadata[name] = finite(metadata[name])
                    if metadata[name] <= -273.15:
                        raise ValueError("Check the cold temperature in degrees Celsius.")
        except ValueError as exc:
            QMessageBox.warning(self, "Campaign Setup", str(exc))
            return
        values = {}
        for key, widget in self.setup.items():
            if isinstance(widget, QLineEdit):
                values[key] = widget.text().strip() or "1"
            elif isinstance(widget, QCheckBox):
                values[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                values[key] = int(widget.currentText()) if key in {"smoothing", "cal_smoothing"} else widget.currentText()
            else:
                values[key] = round(widget.value() * MHZ) if key == "lo_hz" else widget.value()
        self.result_values = CampaignConfig(**values), metadata, [widget.value() for widget in self.losses]
        self.accept()


class ENRCampaignWidget(QWidget):
    calibrate_requested = Signal()
    acquire_requested = Signal(str)
    stop_requested = Signal()

    def __init__(self, loader):
        super().__init__()
        self.loader = loader
        self.app_settings = loader.settings
        self.data = self._restore()
        self.session = ""
        self.active_phase = ""
        self.busy = False
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.actions = []
        operation_bar = QHBoxLayout()
        self.calibrate_button = self._add_button(operation_bar, "Calibrate Receiver", self.calibrate_requested.emit)
        self.phase_buttons = {
            phase: self._add_button(operation_bar, text, lambda p=phase: self.acquire_requested.emit(p))
            for phase, text in zip(PHASES, ("Measure REF", "Measure DUT", "Check REF"))
        }
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_requested)
        operation_bar.addWidget(self.stop_button)
        operation_bar.addStretch()
        layout.addLayout(operation_bar)

        bar = QHBoxLayout()
        self._add_button(bar, "Setup...", self._setup)
        self._menu(bar, "Reference", {
            "Load REF ENR CSV...": lambda: self._curve_file("reference"),
            "Copy ENR Table as REF": self._ref_from_table,
            "Load nominal DUT CSV...": lambda: self._curve_file("nominal_curve"),
            "Import L REF CSV...": lambda: self._loss_file("loss_ref"),
            "Import L DUT CSV...": lambda: self._loss_file("loss_dut"),
            "Clear L REF CSV": lambda: self._clear_loss("loss_ref"),
            "Clear L DUT CSV": lambda: self._clear_loss("loss_dut"),
        })
        self._menu(bar, "Frequencies", {
            "Default Grid": self._default_grid,
            "Copy REF Frequencies": lambda: self._grid([f for f, _ in self.data.reference.knots]),
            "Generate Sweep...": self._generate,
            "Add Frequency...": self._add_frequency,
            "Remove Selected Frequencies": self._remove_frequencies,
        })
        self._menu(bar, "Campaign", {
            "New Campaign": self._new_campaign,
            "Load Campaign...": self._load,
            "Convert Legacy Loss...": self._convert,
            "Enable Manual Entry": self._manual,
            "Point Details...": self._details,
        })
        self.compute_button = self._add_button(bar, "Compute ENR DUT", self._compute)
        self._menu(bar, "Export", {
            "Export Campaign...": self._export,
            "Export ENR DUT...": self._export_dut,
            "Export selected ENR DUT points...": lambda: self._export_dut(selected=True),
            "Send to ENR Table": self._send_dut,
            "Send selected points to ENR Table": lambda: self._send_dut(selected=True),
        })
        bar.addStretch()
        layout.addLayout(bar)
        self.table = QTableWidget(0, len(GRID))
        self.table.setHorizontalHeaderLabels([LABELS.get(name, name) for name in GRID])
        self.table.setAlternatingRowColors(True)
        palette = self.table.palette()
        for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.HighlightedText):
            palette.setBrush(QPalette.ColorGroup.Inactive, role, palette.brush(QPalette.ColorGroup.Active, role))
        self.table.setPalette(palette)
        self.table.horizontalHeader().setStretchLastSection(True)
        for index, name in enumerate(GRID):
            self.table.setColumnWidth(index, 136 if name == "Status" else 84)
        self.table.itemChanged.connect(lambda item: self._attempt(lambda: self._edited(item), restore=True))
        self.table.itemDoubleClicked.connect(lambda item: self._details() if item.column() == len(GRID) - 1 else None)
        layout.addWidget(self.table, 3)
        plots = QTabWidget()
        self.enr_plot = self._plot("ENR (dB)")
        self.delta_plot = self._plot("Delta (dB)")
        self.traces = {
            "ENR_REF_dB": self.enr_plot.plot(name="REF", pen=pg.mkPen("#235b8c", width=2)),
            "ENR_DUT_dB": self.enr_plot.plot(name="DUT", pen=pg.mkPen("#c06025", width=2)),
            "ENR_Nominal_dB": self.enr_plot.plot(name="Nominal", pen=pg.mkPen("#407a5a", width=2)),
            "Delta_Gain_dB": self.delta_plot.plot(name="DUT - REF gain", pen=pg.mkPen("#235b8c", width=2)),
            "Delta_Nominal_dB": self.delta_plot.plot(name="DUT - nominal ENR", pen=pg.mkPen("#c06025", width=2)),
            "drift": self.delta_plot.plot(name="REF2 - REF gain", pen=pg.mkPen("#407a5a", width=2)),
        }
        plots.addTab(self.enr_plot, "ENR")
        plots.addTab(self.delta_plot, "Differences / REF Drift")
        layout.addWidget(plots, 2)
        self.refresh()

    def _plot(self, label):
        widget = pg.PlotWidget(background="w")
        widget.setLabel("bottom", "RF", units="MHz")
        widget.getAxis("bottom").enableAutoSIPrefix(False)
        widget.setLabel("left", label)
        widget.showGrid(x=True, y=True, alpha=0.25)
        widget.addLegend(labelTextColor="#242833")
        return widget

    def _restore(self):
        settings = self.app_settings
        try:
            if settings.enr_calibration:
                return Campaign.from_dict(settings.enr_calibration)
            if settings.calibration_rows:
                table = CalibrationTable.from_rows(settings.calibration_rows, settings.calibration_loss_db)
                if any(p.enr_ref_db is not None or p.gain_ns_ref_db is not None or p.gain_ns_dut_db is not None
                       or p.enr_dut_db is not None or p.delta_gain_db is not None or p.loss_db for p in table.points):
                    return Campaign.from_legacy(table)
                return Campaign(points=[CampaignPoint(hz(p.frequency, p.unit)) for p in table.points])
            if settings.last_calibration_csv_path and Path(settings.last_calibration_csv_path).is_file():
                return import_campaign(settings.last_calibration_csv_path)
            if settings.calibration_frequency_list:
                return Campaign(points=[CampaignPoint(hz(v, settings.calibration_frequency_unit))
                                        for v in sorted(set(settings.calibration_frequency_list))])
        except (ValueError, KeyError, TypeError, OSError):
            LOG.exception("Could not restore the ENR campaign")
        return Campaign()

    def _add_button(self, layout, label, action):
        button = QPushButton(label)
        button.clicked.connect(lambda _checked=False: action())
        layout.addWidget(button)
        self.actions.append(button)
        return button

    def _menu(self, layout, label, actions):
        menu = QMenu(self)
        for text, action in actions.items():
            menu.addAction(text, lambda _checked=False, fn=action: self._attempt(fn))
        button = QPushButton(label)
        button.setMenu(menu)
        layout.addWidget(button)
        self.actions.append(button)

    def _attempt(self, action, restore=False):
        if self.busy:
            return
        try:
            return action()
        except (ValueError, OSError, KeyError, TypeError) as exc:
            QMessageBox.warning(self, "ENR Calibration", str(exc))
            if restore:
                self.refresh()

    def ask(self, description):
        return QMessageBox.question(self, "ENR Calibration", description) == QMessageBox.StandardButton.Yes

    def _file(self, title, save=False, default=""):
        select = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
        path, _ = select(self, title, default or str(Path.cwd() / "data"), "CSV (*.csv)")
        if save and path and Path(path).suffix.lower() != ".csv":
            path += ".csv"
        return path

    def set_busy(self, busy):
        self.busy = busy
        self.table.setEnabled(not busy)
        self._buttons()

    def _buttons(self):
        for button in self.actions:
            button.setEnabled(not self.busy)
        self.stop_button.setEnabled(self.busy and bool(self.active_phase))
        self.calibrate_button.setEnabled(not (self.busy or self.data.legacy))
        self.compute_button.setEnabled(not (self.busy or self.data.legacy or self.data.invalid))
        for phase, button in self.phase_buttons.items():
            previous = {"REF": None, "DUT": "REF", "REF2": "DUT"}[phase]
            button.setEnabled(not self.busy and bool(self.session) and not self.data.invalid and
                              (previous is None or previous in self.data.completed))
        steps = {"Calibrate": self.calibrate_button, **self.phase_buttons, "Compute": self.compute_button}
        step = self.workflow_step()
        for key, button in steps.items():
            button.setStyleSheet(GREEN_BUTTON_HIGHLIGHT if key == step else "")

    def workflow_step(self):
        if self.active_phase:
            return self.active_phase
        camp = self.data
        if camp.legacy:
            return None
        if self.session and not camp.invalid:
            for phase in ("REF", "DUT"):
                if phase not in camp.completed:
                    return phase
            if not any(point.enr_dut is not None for point in camp.points):
                return "Compute"
            return "REF2" if "REF2" not in camp.completed else None
        return "Calibrate" if camp.invalid or not camp.calibration_id else None

    def refresh(self):
        camp = self.data
        previous = self.table.blockSignals(True)
        self.table.setRowCount(len(camp.points))
        rows = list(camp.rows())
        for index, row in enumerate(rows):
            self._show_row(index, row)
        self.table.blockSignals(previous)
        x = [r["Frequency"] for r in rows]
        for column, trace in self.traces.items():
            values = [p.drift for p in camp.points] if column == "drift" else [row[column] for row in rows]
            trace.setData(x, [float("nan") if value is None else value for value in values])
        config = camp.settings
        mode = config.mode if config.mode == "Direct" else f"{config.mode} / {config.sideband} / LO {config.lo_hz / MHZ:g} MHz"
        if camp.legacy:
            state = "Legacy campaign (read-only)"
        elif camp.invalid:
            state = "Calibration lost: acquire a new REF/DUT pair"
        elif any(p.enr_dut is not None and p.status == "OK" for p in camp.points):
            state = "Computed"
        elif camp.completed:
            state = f"{camp.completed[-1]} complete"
        elif self.session:
            state = "Receiver calibrated"
        else:
            state = "Configured"
        ref = camp.metadata.get("reference_source") or "No REF table"
        extras = (" | SIMULATED" if config.simulated else "") + (" | REF drift exceeds threshold" if camp.drift_exceeded() else "")
        if camp.calibration_id and not self.session and not camp.invalid:
            extras += " | Archived session: recalibrate to acquire"
        step = self.workflow_step()
        if step:
            label = {"Calibrate": "Calibrate Receiver", "REF": "Measure REF", "DUT": "Measure DUT",
                     "REF2": "Check REF (optional)", "Compute": "Compute ENR DUT"}[step]
            extras += f" | {'Current' if self.active_phase else 'Next'}: {label}"
        self.summary.setText(f"Segment {config.segment} | {mode} | {ref} | {state}{extras}")
        self._buttons()

    def _show_row(self, index, row):
        p = self.data.points[index]
        fields_editable = {"Frequency", "Loss_REF_dB", "Loss_DUT_dB", "ENR_Nominal_dB"}
        if not self.data.calibration_id:
            fields_editable.update(("ENR_REF_dB", "Gain_NS_REF_dB", "Gain_NS_DUT_dB"))
        for col, key in enumerate(GRID):
            value = row[key]
            text = "" if value is None else f"{value:.6f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
            item = QTableWidgetItem(text)
            if key == "Status":
                item.setToolTip(text)
            else:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if self.data.legacy or key not in fields_editable or (key == "ENR_REF_dB" and self.data.reference.knots):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if self.data.calibration_id and key == "Frequency":
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if (key == "Loss_REF_dB" and p.loss_ref is None) or (key == "Loss_DUT_dB" and p.loss_dut is None):
                curve = self.data.loss_ref_curve if key == "Loss_REF_dB" else self.data.loss_dut_curve
                origin = "Imported loss (interpolated if needed)" if curve.knots else "Default loss"
                item.setToolTip(origin if value is not None else "Outside the loss CSV coverage; enter a loss or change the CSV.")
            self.table.setItem(index, col, item)

    def _edited(self, item):
        name = GRID[item.column()]
        point = self.data.points[item.row()]
        if name not in ASSIGNABLE or self.data.legacy:
            return
        text = item.text().strip()
        if name == "Frequency":
            rf = hz(text)
            values = [p.rf_hz for p in self.data.points]
            if rf != point.rf_hz and rf in values:
                raise ValueError("The RF grid contains a duplicate.")
            if rf != point.rf_hz:
                point.rf_hz = rf
                self.data.points.sort(key=lambda p: p.rf_hz)
                self._apply_curves()
        else:
            setattr(point, ASSIGNABLE[name], finite(text, optional=True, positive=name.startswith("Loss")))
        self._clear_calculation()
        self.refresh()

    def _clear_calculation(self):
        for p in self.data.points:
            p.delta = p.enr_dut = None
            p.status = "Pending" if not p.errors else next(iter(p.errors.values()))

    def _apply_curves(self):
        for p in self.data.points:
            if self.data.reference.knots:
                p.enr_ref = self.data.reference.at(p.rf_hz)
            if self.data.nominal_curve.knots:
                p.nominal = self.data.nominal_curve.at(p.rf_hz)

    def _allow_reset(self):
        if self.data.legacy:
            raise ValueError("Convert the legacy campaign or start a new campaign first.")
        return not self.data.calibration_id or self.ask("Discard the receiver session and its acquired readings?")

    def _drop_readings(self):
        was_acquired = bool(self.data.calibration_id)
        self.session = self.data.calibration_id = ""
        self.data.invalid = False
        self.data.calibration_record.clear()
        self.data.completed.clear()
        for p in self.data.points:
            p.readings.clear()
            p.errors.clear()
            if was_acquired:
                p.manual_ref = p.manual_dut = None
        self._clear_calculation()

    def _setup(self):
        if self.data.legacy:
            QMessageBox.information(self, "ENR Calibration", "Convert the legacy campaign or start a new campaign first.")
            return
        dialog = CampaignDialog(self.data, self)
        if not dialog.exec():
            return
        config, metadata, losses = dialog.result_values
        thresholds = {"temp_limit", "drift_limit"}
        changed = any(getattr(config, f.name) != getattr(self.data.settings, f.name)
                      for f in fields(config) if f.name not in thresholds)
        changed |= any(self.data.metadata.get(k, "") != v for k, v in metadata.items())
        if changed and not self._allow_reset():
            return
        if changed:
            self._drop_readings()
        if config.simulated != self.data.settings.simulated:
            # Never carry manual inputs from a simulation into a real campaign.
            for p in self.data.points:
                p.manual_ref = p.manual_dut = None
        if losses != [self.data.loss_ref, self.data.loss_dut]:
            self._clear_calculation()
        self.data.settings = config
        self.data.metadata.update(metadata)
        self.data.loss_ref, self.data.loss_dut = losses
        self.refresh()

    def _grid(self, rf):
        if not rf or len(rf) > MAX_POINTS or len(set(rf)) != len(rf):
            raise ValueError(f"Use 1 to {MAX_POINTS} unique frequencies.")
        if not self._allow_reset():
            return
        self._drop_readings()
        known = {p.rf_hz: p for p in self.data.points}
        self.data.points = [known.get(freq) or CampaignPoint(freq) for freq in sorted(rf)]
        self._apply_curves()
        self.refresh()

    def _default_grid(self):
        self._grid([p.rf_hz for p in Campaign().points])

    def _add_frequency(self):
        text, ok = QInputDialog.getText(self, "Add Frequency", "RF (MHz)")
        if ok:
            self._grid([p.rf_hz for p in self.data.points] + [hz(text.strip())])

    def _remove_frequencies(self):
        selected = {i.row() for i in self.table.selectedIndexes()}
        if selected:
            self._grid([p.rf_hz for i, p in enumerate(self.data.points) if i not in selected])

    def _generate(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Generate RF Sweep")
        form = QFormLayout(dialog)
        start, stop, step = [number(v, 0.000001, 99999, 6) for v in (100, 1500, 100)]
        count = number(15, 2, MAX_POINTS, 0)
        mode = combo(("Step", "Points"), "Step")
        mode.currentTextChanged.connect(lambda text: (step.setEnabled(text == "Step"), count.setEnabled(text == "Points")))
        count.setEnabled(False)
        for label, widget in zip(("Start (MHz)", "Stop (MHz)", "Define by", "Step (MHz)", "Points"),
                                 (start, stop, mode, step, count)):
            form.addRow(label, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            low, high = hz(start.value()), hz(stop.value())
            if high <= low:
                raise ValueError("Stop must be above Start.")
            numerator, divisor = high - low, hz(step.value()) if mode.currentText() == "Step" else count.value() - 1
            quotient, rest = divmod(numerator, divisor)
            if rest or quotient == 0:
                raise ValueError("The sweep must divide exactly on the 1 Hz grid.")
            increment = divisor if mode.currentText() == "Step" else quotient
            if numerator // increment >= MAX_POINTS:
                raise ValueError(f"Maximum: {MAX_POINTS} points.")
            self._grid(list(range(low, high + 1, increment)))

    def _curve_file(self, kind):
        path = self._file("Load REF ENR" if kind == "reference" else "Load nominal DUT ENR")
        if path:
            self._set_curve(kind, ENRTable.from_csv(path), Path(path).stem)

    def _ref_from_table(self):
        self._set_curve("reference", self.loader._current_table(), self.loader.table_name or "ENR Table")

    def _set_curve(self, kind, table, name):
        curve = Curve.from_enr(table)
        if self.data.legacy:
            raise ValueError("Convert the legacy campaign or start a new campaign first.")
        if kind == "reference" and curve != self.data.reference:
            if not self._allow_reset():
                return
            self._drop_readings()
        setattr(self.data, kind, curve)
        self.data.metadata["reference_source" if kind == "reference" else "nominal_source"] = name
        self._apply_curves()
        if kind == "reference":
            self._clear_calculation()
        self.refresh()

    def _loss_file(self, field):
        if self.data.legacy:
            raise ValueError("Convert the legacy campaign first.")
        path = self._file(f"Import {field.replace('_', ' ').upper()} CSV")
        if not path:
            return
        headers, rows = read_csv(path)
        column = "Loss_REF_dB" if field == "loss_ref" else "Loss_DUT_dB"
        if column not in headers:
            column = "Loss_dB"
        if not {"Frequency", "Unit", column}.issubset(headers):
            raise ValueError("Expected Frequency;Unit;Loss_dB (or a phase-specific loss column).")
        curve = Curve.from_pairs((hz(r["Frequency"], r["Unit"]), finite(r[column], positive=True)) for r in rows)
        values = [curve.at(p.rf_hz) for p in self.data.points]
        if any(value is None for value in values):
            raise ValueError("The loss CSV must cover the entire RF grid. No extrapolation.")
        setattr(self.data, field + "_curve", curve)
        self.data.metadata[field + "_csv"] = path
        self._clear_calculation()
        self.refresh()

    def _clear_loss(self, field):
        if self.data.legacy:
            raise ValueError("Convert the legacy campaign first.")
        setattr(self.data, field + "_curve", Curve())
        self.data.metadata.pop(field + "_csv", None)
        self._clear_calculation()
        self.refresh()

    def _new_campaign(self):
        if not self.ask("Replace the current campaign? Export it first to keep its results."):
            return
        self.session = ""
        self.data = Campaign(settings=replace(self.data.settings, segment="1"))
        self.refresh()

    def _load(self):
        path = self._file("Load Campaign", default=self.app_settings.last_calibration_csv_path)
        if path and self.ask("Replace the current campaign with this file?"):
            self.data = import_campaign(path)
            self.session = ""
            self.app_settings.last_calibration_csv_path = path
            self.refresh()

    def _convert(self):
        if not self.data.legacy:
            return
        selected, ok = QInputDialog.getItem(
            self, "Convert Legacy Campaign",
            "Map historical Loss to a positive REF path loss to preserve the old correction, "
            "map it to DUT path loss, or ignore it. The historical Delta is retained only in the archive.",
            ["REF", "DUT", "Ignore"], 0, False,
        )
        if ok:
            self.data.convert_legacy(selected)
            self.refresh()

    def _manual(self):
        if self.data.legacy:
            raise ValueError("Convert the legacy campaign first.")
        if not self.data.calibration_id:
            self.table.setCurrentCell(0, GRID.index("Gain_NS_REF_dB"))
        elif self._allow_reset():
            self._drop_readings()
            self.refresh()
            self.table.setCurrentCell(0, GRID.index("Gain_NS_REF_dB"))

    def _compute(self):
        self._attempt(self._compute_values)

    def _compute_values(self):
        self.data.compute()
        self.refresh()

    def _details(self):
        index = self.table.currentRow()
        if index < 0:
            return
        point = self.data.points[index]
        details = []
        if self.data.legacy:
            details.extend(f"{k}: {v}" for k, v in self.data.legacy[index].items())
        for phase in PHASES:
            nf = point.mean(phase, "nf")
            if nf is not None:
                details.append(f"{phase} mean NF: {nf:.6f} dB")
            details.extend(
                f"{phase} #{i + 1}: Gain {r.gain:.6f} dB, NF {r.nf:.6f} dB, "
                f"status {r.status_byte if r.status_byte is not None else '-'}, {r.date}"
                for i, r in enumerate(point.readings.get(phase, ()))
            )
            if phase in point.errors:
                details.append(f"{phase}: {point.errors[phase]}")
        if point.drift is not None:
            details.append(f"REF2 - REF: {point.drift:+.6f} dB")
        box = QMessageBox(self)
        box.setWindowTitle("Point Details")
        box.setText(f"{point.rf_hz / MHZ:g} MHz | {self.table.item(index, len(GRID) - 1).text()}")
        box.setDetailedText("\n".join(details) or "No raw readings")
        box.exec()

    def _export(self):
        path = self._file("Export Campaign", True, self.app_settings.last_calibration_csv_path or "enr_campaign.csv")
        if path:
            export_campaign(path, self.data, self.app_settings.csv_delimiter)
            self.app_settings.last_calibration_csv_path = path
            self.loader.message.emit(f"Saved {Path(path).name} and its JSON")

    def _dut_table(self, selected):
        digits = self.app_settings.enr_dut_round_digits
        frequencies = None
        if selected:
            frequencies = {self.data.points[i.row()].rf_hz for i in self.table.selectedIndexes()}
            if not frequencies:
                raise ValueError("Select the points to export in the campaign grid.")
        table = self.data.dut_table(digits, frequencies)
        if self.app_settings.device_type == "HP8970A":
            HP8970ADriver._validate_table(table)
        if not self.data.calibration_id and not self.ask("Confirm that the manually entered values are from a real REF/DUT measurement."):
            return None
        if len(table.points) != len(self.data.points) and not self.ask(
                f"Only {len(table.points)}/{len(self.data.points)} points are valid. Continue with a partial table?"):
            return None
        if self.data.drift_exceeded() and not self.ask(
                "REF drift exceeds the configured threshold. Repeat the segment if possible. Export these results anyway?"):
            return None
        return table

    def _export_dut(self, selected=False):
        table = self._dut_table(selected)
        if table is not None:
            path = self._file("Export ENR DUT", True, "enr_dut.csv")
            if path:
                export_dut(path, table, self.app_settings.csv_delimiter, self.app_settings.enr_dut_round_digits)

    def _send_dut(self, selected=False):
        table = self._dut_table(selected)
        if table is not None and self.loader._confirm_replace():
            self.loader._show_enr(table, self.data.metadata.get("dut_name") or "NS DUT")
            self.loader.setCurrentIndex(0)

    def plan(self, identity):
        if self.data.legacy:
            raise ValueError("Start a new campaign or explicitly convert the legacy campaign.")
        return self.data.settings.build_plan([p.rf_hz for p in self.data.points], self.data.reference,
                                             self.app_settings.device_type, identity)

    def prepare_calibration(self):
        self._drop_readings()
        for point in self.data.points:
            point.manual_ref = point.manual_dut = None
        self.active_phase = "Calibrate"
        self.refresh()

    def calibration_done(self, result):
        self.active_phase = ""
        if result:
            self.session = self.data.calibration_id = result["id"]
            self.data.calibration_record = result
        self.refresh()

    def prepare_phase(self, phase):
        done = self.data.completed
        downstream = PHASES[PHASES.index(phase) + 1:]
        if phase in done:
            if not self.ask(f"Repeat {phase} and discard its readings and all later phases?"):
                return None
            done.remove(phase)
            for point in self.data.points:
                point.readings.pop(phase, None)
                point.errors.pop(phase, None)
        self.data.completed = [p for p in done if p not in downstream]
        for point in self.data.points:
            point.errors.pop(phase, None)
            for later in downstream:
                point.readings.pop(later, None)
                point.errors.pop(later, None)
        self._clear_calculation()
        self.active_phase = phase
        self.refresh()
        return tuple(len(point.readings.get(phase, ())) for point in self.data.points)

    def sample(self, phase, index, reading, error):
        point = self.data.points[index]
        if reading:
            point.readings.setdefault(phase, []).append(reading)
            point.status = f"{phase} {len(point.readings[phase])}/{self.data.settings.repeats}"
        if error:
            point.errors[phase] = error
            point.status = f"{phase}: {error}"
        before = self.table.blockSignals(True)
        # Format just the affected row rather than rebuilding the table on every sample.
        row = next(self.data.rows((point,)))
        self._show_row(index, row)
        self.table.blockSignals(before)

    def phase_done(self, complete):
        if complete and self.active_phase in PHASES:
            self.data.completed.append(self.active_phase)
        self.active_phase = ""
        self.refresh()

    def invalidate(self, reason, force=False):
        if self.session:
            LOG.warning("ENR campaign receiver session invalidated: %s", reason)
            self.data.invalid = force or not {"REF", "DUT"}.issubset(self.data.completed)
            self.session = ""
            self.active_phase = ""
            self.refresh()

from __future__ import annotations

from dataclasses import asdict, replace
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QFont, QKeySequence, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSpinBox, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.measurement import MAX_POINTS, MHZ, SMOOTHING_FACTORS, MeasurementConfig, MeasurementPoint, export_csv
from core.measurement_memory import MeasurementMemory
from core.nf_uncertainty import NFUncertainty
from ui.measurement_plot import MeasurementPlot


class ResultTable(QTableWidget):
    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            selection = sorted(index.row() for index in self.selectionModel().selectedRows())
            columns = [col for col in range(self.columnCount()) if not self.isColumnHidden(col)]
            text = ["\t".join(self.item(row, col).text() for col in columns) for row in selection]
            QApplication.clipboard().setText("\n".join(text))
        else:
            super().keyPressEvent(event)


class NFGainWidget(QWidget):
    start_requested = Signal(bool)
    stop_requested = Signal()
    calibrate_requested = Signal()
    enr_changed = Signal()
    STATUS_COLUMN = 4
    UNCERTAINTY_COLUMN = 3

    def __init__(self, settings) -> None:
        super().__init__()
        stored = dict(settings.measurement)
        simulation = stored.pop("simulation", False)
        sizing = stored.pop("sizing", "Step")
        npoints = stored.pop("points", 1)
        self.enr_name = stored.pop("enr_name", "")
        self.memory_path = stored.pop("memory_path", "")
        memory_visible = stored.pop("memory_visible", False)
        try:
            self.uncertainty = NFUncertainty(**stored.pop("uncertainty", {}))
        except (TypeError, ValueError):
            self.uncertainty = NFUncertainty()
        self.memory = MeasurementMemory(())
        encoded = MeasurementConfig(**stored)
        self.results: list[MeasurementPoint] = []
        self.result_enr_name = ""
        self.result_simulation = False
        self.row_by_frequency: dict[int, int] = {}
        self.sweep = 0
        self.plot_dirty = False
        self.controls = QWidget()
        form = QGridLayout(self.controls)
        form.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        self.mode.addItems(["Direct", "Downconverter"])
        self.mode.setCurrentText(encoded.mode)
        self.center = self._frequency(encoded.center_hz)
        self.lo = self._frequency(encoded.lo_hz)
        self.start = self._frequency(encoded.start_hz)
        self.stop = self._frequency(encoded.stop_hz)
        self.step = self._frequency(encoded.step_hz)
        self.step.setMinimum(0.000001)
        self.sideband = QComboBox()
        self.sideband.addItems(["USB", "LSB"])
        self.sideband.setCurrentText(encoded.sideband)
        self.number = QSpinBox()
        self.number.setRange(1, MAX_POINTS)
        self.sizing = QComboBox()
        self.sizing.addItems(["Step", "Points"])
        self.sizing.setToolTip("Choose whether to enter the step or the number of points.")
        self.smoothing = QComboBox()
        self.smoothing.addItems([str(factor) for factor in SMOOTHING_FACTORS])
        self.smoothing.setCurrentText(str(encoded.smoothing))
        self.smoothing.setToolTip("Number of readings averaged by the HP8970 at each frequency.")
        for index, (label, widget) in enumerate([
            ("Mode", self.mode), ("RF center", self.center), ("LO", self.lo),
            ("Sideband", self.sideband), ("Define by", self.sizing),
            ("Sweep start", self.start), ("Sweep stop", self.stop), ("Step", self.step),
            ("Points", self.number), ("Smoothing", self.smoothing),
        ]):
            row, col = divmod(index, 5)
            form.addWidget(QLabel(label), row * 2, col)
            form.addWidget(widget, row * 2 + 1, col)
        self.bounds = QLabel()
        self.bounds.setWordWrap(True)
        self.calibration = QLabel("Receiver calibration: Unknown")
        self.calibration.setWordWrap(True)
        self.simulation = QCheckBox("Simulation")
        self.simulation.setChecked(simulation)
        self.confirm_enr = QPushButton("Working ENR...")
        self.confirm_enr.clicked.connect(self._set_enr)
        self.enr_label = QLabel()
        self.enr_label.setMaximumWidth(195)
        self._refresh_enr_label()
        meta = QHBoxLayout()
        meta.addWidget(self.bounds, 1)
        meta.addWidget(self.confirm_enr)
        meta.addWidget(self.enr_label)
        meta.addWidget(self.simulation)

        self.plot = MeasurementPlot(settings.graph)
        self.plot.set_uncertainty(self.uncertainty)
        self.display_smoothing = QDoubleSpinBox()
        self.display_smoothing.setRange(0, 100)
        self.display_smoothing.setDecimals(1)
        self.display_smoothing.setSuffix(" % BW")
        self.display_smoothing.setKeyboardTracking(False)
        self.display_smoothing.setValue(self.plot.smoothing_percent)
        self.display_smoothing.setToolTip("Moving average over a percentage of the swept RF bandwidth. Zero disables it.")
        self.display_smoothing.valueChanged.connect(self.plot.set_smoothing)
        form.addWidget(QLabel("Display Smoothing"), 4, 0)
        form.addWidget(self.display_smoothing, 5, 0)
        self.table = self._result_table(["RF (MHz)", "Gain (dB)", "NF (dB)", "NF +/- (dB)", "Status"])
        self.table.setColumnHidden(self.UNCERTAINTY_COLUMN, not self.uncertainty.enabled)
        self.table.horizontalHeaderItem(self.UNCERTAINTY_COLUMN).setToolTip("Source-to-DUT input mismatch allowance only.")
        self.memory_table = self._result_table(["RF (MHz)", "Gain (dB)", "NF (dB)", "Status"])
        self.result_tabs = QTabWidget()
        self.result_tabs.addTab(self.table, "Current")
        self.result_tabs.addTab(self.memory_table, "Memory")
        self.result_tabs.setTabVisible(1, False)
        self.result_tabs.tabBar().setAutoHide(True)
        self.table.itemSelectionChanged.connect(
            lambda: self.plot.select(self.table.currentRow() if self.table.selectedItems() else None)
        )
        self.plot.point_selected.connect(self._select_row)
        self.plot.export_png.connect(self.save_png)
        self.plot.export_csv.connect(self.save_csv)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.plot)
        splitter.addWidget(self.result_tabs)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        self.single = QPushButton("Single")
        self.auto = QPushButton("Auto")
        self.halt = QPushButton("Stop")
        self.calibrate = QPushButton("Calibrate...")
        self.save_memory_button = QPushButton("Save Results...")
        self.load_memory_button = QPushButton("Load Results...")
        self.memory_display = QCheckBox("Results memory")
        self.uncertainty_button = QPushButton("Uncertainty...")
        self.pdf = QPushButton("Print PDF...")
        self.single.clicked.connect(lambda: self.start_requested.emit(False))
        self.auto.clicked.connect(lambda: self.start_requested.emit(True))
        self.halt.clicked.connect(self.stop_requested.emit)
        self.calibrate.clicked.connect(self.calibrate_requested.emit)
        self.save_memory_button.clicked.connect(self.save_memory)
        self.load_memory_button.clicked.connect(self.load_memory)
        self.memory_display.toggled.connect(self._display_memory)
        self.uncertainty_button.clicked.connect(self.edit_uncertainty)
        self.pdf.clicked.connect(self.save_pdf)
        buttons = QHBoxLayout()
        for button in (self.single, self.auto, self.halt):
            buttons.addWidget(button)
        buttons.addStretch()
        for button in (self.calibrate, self.save_memory_button, self.load_memory_button,
                       self.memory_display, self.uncertainty_button, self.pdf):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.controls)
        layout.addLayout(meta)
        layout.addWidget(self.calibration)
        layout.addWidget(splitter, 1)
        layout.addLayout(buttons)
        for spin in (self.start, self.stop, self.step, self.number, self.lo):
            spin.valueChanged.connect(self._update_grid)
        for box in (self.sizing, self.mode, self.sideband):
            box.currentIndexChanged.connect(self._update_grid)
        self._update_grid()
        if sizing == "Points":
            self.sizing.setCurrentText(sizing)
            self.number.setValue(npoints)
        self.center.setValue(encoded.center_hz / MHZ)
        if self.memory_path:
            try:
                self._load_memory(self.memory_path, bool(memory_visible))
            except (OSError, ValueError):
                self.memory_path = ""
        self._display_memory(self.memory_display.isChecked())
        self.busy(False)

    @staticmethod
    def _result_table(headers: list[str]) -> ResultTable:
        table = ResultTable(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)
        table.setMinimumHeight(150)
        return table

    @staticmethod
    def _frequency(hz: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setDecimals(6)
        spin.setRange(0, 100000)
        spin.setSuffix(" MHz")
        spin.setValue(hz / MHZ)
        spin.setKeyboardTracking(False)
        return spin

    def config(self) -> MeasurementConfig:
        if self.sizing.currentText() == "Points":
            span = round(self.stop.value() * MHZ) - round(self.start.value() * MHZ)
            count = self.number.value()
            if (count == 1 and span) or (count > 1 and (span <= 0 or span % (count - 1))):
                raise ValueError("The chosen point count needs an exact step in Hz.")
        return self._config()

    def _config(self) -> MeasurementConfig:
        return MeasurementConfig(
            self.mode.currentText(), round(self.center.value() * MHZ),
            round(self.lo.value() * MHZ), round(self.start.value() * MHZ),
            round(self.stop.value() * MHZ), round(self.step.value() * MHZ),
            self.sideband.currentText(), int(self.smoothing.currentText()),
        )

    def persisted_config(self) -> dict:
        return asdict(self._config()) | {
            "simulation": self.simulation.isChecked(), "enr_name": self.enr_name,
            "sizing": self.sizing.currentText(), "points": self.number.value(),
            "memory_path": self.memory_path, "memory_visible": self.memory_display.isChecked(),
            "uncertainty": asdict(self.uncertainty),
        }

    def _update_grid(self) -> None:
        span = round((self.stop.value() - self.start.value()) * MHZ)
        by_step = self.sizing.currentText() == "Step"
        self.step.setEnabled(by_step)
        self.number.setEnabled(not by_step)
        self.number.blockSignals(True)
        self.step.blockSignals(True)
        if by_step:
            self.number.setValue(max(1, span // round(self.step.value() * MHZ) + 1))
        elif self.number.value() > 1:
            self.step.setValue(max(1, round(span / (self.number.value() - 1))) / MHZ)
        self.number.blockSignals(False)
        self.step.blockSignals(False)
        conversion = self.mode.currentText() == "Downconverter"
        self.lo.setEnabled(conversion)
        self.sideband.setEnabled(conversion)
        try:
            points = self.config().frequencies()
        except ValueError as exc:
            self.bounds.setText(str(exc))
        else:
            low, high = points[0].rf_hz / MHZ, points[-1].rf_hz / MHZ
            self.center.setValue((low + high) / 2)
            self.bounds.setText(f"RF range  {low:.6f} to {high:.6f} MHz")

    def _set_enr(self) -> None:
        name, ok = QInputDialog.getText(self, "Working ENR", "ENR table active on the HP8970", text=self.enr_name)
        if ok:
            self.enr_name = name.strip()
            self._refresh_enr_label()
            self.enr_changed.emit()

    def _refresh_enr_label(self) -> None:
        self.enr_label.setText(self.enr_name or "Unknown")
        self.enr_label.setToolTip(self.enr_name)

    def busy(self, busy: bool, sweeping: bool = False) -> None:
        self.acquiring = busy
        for widget in (self.controls, self.simulation, self.confirm_enr, self.single, self.auto, self.calibrate,
                       self.load_memory_button, self.uncertainty_button):
            widget.setEnabled(not busy)
        self.halt.setEnabled(busy and sweeping)
        self.pdf.setEnabled(bool(self.results))
        self._update_save_memory()

    def begin(self, points: list[MeasurementPoint]) -> None:
        self.results = points.copy()
        self.result_enr_name = self.enr_name
        self.result_simulation = self.simulation.isChecked()
        self.row_by_frequency = {point.rf_hz: index for index, point in enumerate(points)}
        self.sweep = 0
        self.result_tabs.setCurrentWidget(self.table)
        self.table.clearContents()
        self.table.setRowCount(len(points))
        for row, point in enumerate(points):
            self._render_row(row, point)
        self.plot.select(None)
        self.plot.set_points(self.results)
        self.pdf.setEnabled(True)

    def begin_pass(self, sweep: int) -> None:
        self.sweep = sweep
        for row, point in enumerate(self.results):
            self._render_row(row, point)

    def add_point(self, point: MeasurementPoint) -> None:
        row = self.row_by_frequency[point.rf_hz]
        previous = self.results[row]
        if point.status != "OK" and previous.status == "OK":
            prefix = "Simulated previous" if self.result_simulation else "Previous"
            self._render_row(row, previous, f"{prefix} #{previous.sweep} | {point.status}")
        else:
            self.results[row] = point
            self._render_row(row, point)
            self.plot_dirty = True

    def refresh_plot(self) -> None:
        if self.plot_dirty:
            self.plot.set_points(self.results)
            self.plot_dirty = False

    def finish(self, stopped: bool) -> int:
        for row, point in enumerate(self.results):
            if point.status == "Pending":
                self._render_row(row, point, "Stopped" if stopped else "Not acquired")
        self._update_save_memory()
        return sum(point.status == "OK" for point in self.results)

    def _render_row(self, row: int, point: MeasurementPoint, status: str | None = None) -> None:
        status = status or point.status
        if status == "OK" and point.sweep < self.sweep:
            status = f"{'Simulated previous' if self.result_simulation else 'Previous'} #{point.sweep}"
        elif status == "OK":
            status = f"{'Simulated' if self.result_simulation else 'OK'} #{point.sweep}"
        values = [f"{point.rf_hz / MHZ:.6f}", self._db(point.gain_db), self._db(point.nf_db),
                  self._allowance_text(point), status]
        for column, value in enumerate(values):
            item = self.table.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row, column, item)
            item.setText(value)
            item.setToolTip(value)

    def _select_row(self, row: int) -> None:
        self.result_tabs.setCurrentWidget(self.table)
        self.table.selectRow(row)
        self.table.scrollToItem(self.table.item(row, 0))

    @staticmethod
    def _db(value: float | None) -> str:
        return "" if value is None else f"{value:.2f}"

    def _allowance_text(self, point: MeasurementPoint) -> str:
        allowance = self.uncertainty.allowance(point.nf_db)
        return "" if allowance is None else f"{allowance:.3f}"

    def _update_save_memory(self) -> None:
        self.save_memory_button.setEnabled(not self.acquiring and any(
            p.gain_db is not None or p.nf_db is not None for p in self.results
        ))

    def save_memory(self) -> None:
        self._export("txt", self._write_memory, "Save Results")

    def _write_memory(self, path: str) -> None:
        points = tuple(replace(p, status=self.table.item(row, self.STATUS_COLUMN).text())
                       for row, p in enumerate(self.results))
        MeasurementMemory(points, self.result_simulation, self.result_enr_name).save(path)

    def load_memory(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load Results Memory", self.memory_path, "Results text (*.txt)")
        if path:
            try:
                self._load_memory(path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Results memory", str(exc))

    def _load_memory(self, path: str, visible: bool = True) -> None:
        self.memory = MeasurementMemory.load(path)
        self.memory_path = path
        self.memory_table.setRowCount(len(self.memory.points))
        for row, point in enumerate(self.memory.points):
            for col, value in enumerate((f"{point.rf_hz / MHZ:.6f}", self._db(point.gain_db),
                                         self._db(point.nf_db), point.status)):
                self.memory_table.setItem(row, col, QTableWidgetItem(value))
        self.result_tabs.setTabText(1, "Memory (simulated)" if self.memory.simulated else "Memory")
        self.memory_display.setToolTip(Path(path).name)
        previous = self.memory_display.blockSignals(True)
        self.memory_display.setChecked(visible)
        self.memory_display.blockSignals(previous)
        self._display_memory(visible)

    def _display_memory(self, visible: bool) -> None:
        has_memory = bool(self.memory.points)
        self.memory_display.setEnabled(has_memory)
        self.result_tabs.setTabVisible(1, has_memory and visible)
        self.plot.set_memory(self.memory.points, visible, self.memory.simulated)
        if has_memory and visible and not self.results:
            self.result_tabs.setCurrentWidget(self.memory_table)

    def edit_uncertainty(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("NF Uncertainty")
        form = QFormLayout(dialog)
        enabled = QCheckBox("Uncertainty Display enable")
        enabled.setChecked(self.uncertainty.enabled)
        form.addRow(enabled)
        fields = []
        for label, value in (("Return loss NS (output)", self.uncertainty.rl_ns),
                             ("Return loss DUT (input)", self.uncertainty.rl_dut)):
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setRange(0, 150)
            spin.setSuffix(" dB")
            spin.setValue(value)
            form.addRow(label, spin)
            fields.append(spin)
        preview = QLabel()
        preview.setWordWrap(True)
        form.addRow(preview)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        def candidate():
            return NFUncertainty(enabled.isChecked(), *(spin.value() for spin in fields))

        def update_preview():
            try:
                bound = candidate().mismatch_db
            except ValueError as exc:
                preview.setText(str(exc))
                buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            else:
                preview.setText(f"Input mismatch allowance: +/-{bound:.3f} dB (not total NF uncertainty).")
                buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

        for spin in fields:
            spin.valueChanged.connect(update_preview)
        update_preview()
        if dialog.exec():
            self.set_uncertainty(candidate())

    def set_uncertainty(self, uncertainty: NFUncertainty) -> None:
        self.uncertainty = uncertainty
        self.plot.set_uncertainty(uncertainty)
        self.table.setColumnHidden(self.UNCERTAINTY_COLUMN, not uncertainty.enabled)
        for row, point in enumerate(self.results):
            item = self.table.item(row, self.UNCERTAINTY_COLUMN)
            item.setText(self._allowance_text(point))
            item.setToolTip("Source-to-DUT input mismatch allowance only.")

    def _export(self, extension: str, save, title: str | None = None) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, title or f"Export {extension.upper()}", f"HP8970.{extension}", f"{extension.upper()} (*.{extension})"
        )
        if path:
            try:
                save(path if Path(path).suffix else f"{path}.{extension}")
            except (OSError, RuntimeError) as exc:
                QMessageBox.warning(self, "Export", str(exc))

    def save_csv(self) -> None:
        if not self.results:
            return
        rows = [replace(point, status=self.table.item(row, self.STATUS_COLUMN).text()) for row, point in enumerate(self.results)]
        self._export("csv", lambda path: export_csv(path, rows))

    def save_png(self) -> None:
        self.refresh_plot()
        self._export("png", self._write_png)

    def _write_png(self, path: str) -> None:
        if not self.plot.grab().save(path, "PNG"):
            raise OSError("Unable to write the PNG file.")

    def save_pdf(self) -> None:
        if not self.results:
            return
        title, ok = QInputDialog.getText(self, "Print PDF", "Report title", QLineEdit.EchoMode.Normal, "HP8970 Gain / NF")
        if ok:
            self.refresh_plot()
            self._export("pdf", lambda path: self.write_pdf(path, title))

    def write_pdf(self, path: str, title: str) -> None:
        timestamps = sorted(point.timestamp for point in self.results if point.timestamp is not None)
        window = "Unavailable"
        if timestamps:
            window = f"{timestamps[0]:%Y-%m-%d %H:%M:%S %z} to {timestamps[-1]:%Y-%m-%d %H:%M:%S %z}"
        columns = [c for c in range(self.table.columnCount()) if not self.table.isColumnHidden(c)]
        headers = "".join(f"<th>{escape(self.table.horizontalHeaderItem(c).text())}</th>" for c in columns)
        rows = [
            "<tr>" + "".join(f"<td>{escape(self.table.item(r, c).text())}</td>" for c in columns) + "</tr>"
            for r in range(self.table.rowCount())
        ]
        document = QTextDocument()
        document.setDefaultFont(QFont("Segoe UI", 10))
        chart_image = self.plot.grab().toImage()
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl("chart.png"), chart_image)
        simulated = "<p><b>SIMULATION</b></p>" if self.result_simulation else ""
        smoothing = (
            f"<br>Display smoothing: {self.plot.smoothing_percent:g}% BW (chart)"
            if self.plot.smoothing_percent else ""
        )
        mismatch = (
            f"<br>Input mismatch only: RL NS {self.uncertainty.rl_ns:g} dB, RL DUT {self.uncertainty.rl_dut:g} dB"
            if self.uncertainty.enabled else ""
        )
        writer = QPdfWriter(path)
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setResolution(96)
        writer.setTitle(title)
        chart_width = 600
        document.setHtml(
            f"<h1>{escape(title)}</h1>{simulated}<p>Measurement {window}<br>"
            f"ENR table: {escape(self.result_enr_name or 'Unknown')}{smoothing}{mismatch}</p>"
            f'<img src="chart.png" width="{chart_width}"><br><br>'
            '<table width="100%" border="1" cellspacing="0" cellpadding="4">'
            f"<thead><tr>{headers}</tr></thead>"
            + "".join(rows) + "</table>"
        )
        document.print_(writer)
        if not Path(path).is_file() or not Path(path).stat().st_size:
            raise OSError("Unable to write the PDF file.")

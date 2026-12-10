from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from core.calibration import CALIBRATION_HEADERS, CalibrationCSVService, CalibrationService, CalibrationTable
from core.csv_service import CSVService
from core.models import ENRTable


class EditableTable(QTableWidget):
    def keyPressEvent(self, event) -> None:
        if not event.matches(QKeySequence.StandardKey.Paste):
            super().keyPressEvent(event)
            return
        start_row, start_col = max(self.currentRow(), 0), max(self.currentColumn(), 0)
        lines = QApplication.clipboard().text().splitlines()
        if not lines:
            return
        self.setRowCount(max(self.rowCount(), start_row + len(lines)))
        for row, line in enumerate(lines, start_row):
            for col, value in enumerate(line.split("\t"), start_col):
                if col < self.columnCount():
                    self.setItem(row, col, QTableWidgetItem(value.strip()))


class ENRLoaderWidget(QTabWidget):
    instrument_requested = Signal(str, object)
    message = Signal(str)

    def __init__(self, settings) -> None:
        super().__init__()
        self.settings = settings
        self.table_name = ""
        self.busy = False
        self.table = self._table(CSVService.HEADERS)
        self.table.itemChanged.connect(self._edited)
        self.slot = QSpinBox()
        self.slot.setRange(1, 4)
        self.slot.setValue(settings.enr_slot_default)
        self.slot_label = QLabel("ENR Slot")
        self.upload = self._button("Upload && Verify", lambda: self._instrument("Upload ENR"))
        self.verify = self._button("Verify on Instrument", lambda: self._instrument("Verify ENR"))
        self.upload.setToolTip("Send the table and compare its ENR values with the instrument readback.")
        self.verify.setToolTip("Compare this table with the values currently in use on the instrument.")
        self.transfer_status = QLabel("No ENR verification in this session.")
        self.transfer_status.setWordWrap(True)
        self.addTab(self._page(self.table, [
            [
                self._button("New", self._new),
                self._button("Load CSV", self._load_enr),
                self._button("Save CSV", self._save_enr),
                self._button("Add Row", lambda: self._add(self.table, "GHz")),
                self._button("Remove Row", lambda: self._remove(self.table)),
                self._button("Validate", lambda: self.validate(True)),
                self.slot_label, self.slot, self.upload, self.verify,
            ],
        ]), "ENR Table")
        self.widget(0).layout().addWidget(self.transfer_status)
        self.calibration = self._table(CALIBRATION_HEADERS)
        self.campaign_label = QLabel("NS REF")
        self.addTab(self._page(self.calibration, [
            [
                self._button("Default Frequencies", self._default_calibration),
                self._button("Add Row", lambda: self._add(self.calibration, "MHz")),
                self._button("Remove Row", lambda: self._remove(self.calibration)),
                self._button("Load Campaign", self._load_campaign),
                self._button("Save Campaign", self._save_campaign),
            ],
            [
                self._button("Load REF ENR CSV", self._load_ref),
                self._button("Use ENR Table as REF", self._ref_from_table),
                self._button("NS REF...", lambda: self._guide("REF")),
                self._button("NS DUT...", lambda: self._guide("DUT")),
                self.campaign_label,
                self._button("Export ENR DUT", self._export_dut),
                self._button("Send to ENR Table", self._send_dut),
            ],
        ]), "ENR Calibration")
        self._default_calibration(initial=True)
        self.update_model()
        self._new(initial=True)
        if settings.last_csv_path and Path(settings.last_csv_path).is_file():
            try:
                self._show_enr(ENRTable.from_csv(settings.last_csv_path), Path(settings.last_csv_path).stem)
            except (OSError, ValueError):
                logging.getLogger(__name__).exception("Could not reopen the previous ENR file")
        self.setCurrentIndex(int(settings.last_active_tab == "ENR Calibration"))

    @staticmethod
    def _table(headers: list[str]) -> EditableTable:
        table = EditableTable(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    @staticmethod
    def _button(text: str, action) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(lambda: action())
        return button

    @staticmethod
    def _page(table, rows) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        for widgets in rows:
            bar = QHBoxLayout()
            for widget in widgets:
                bar.addWidget(widget)
            bar.addStretch(1)
            layout.addLayout(bar)
        layout.addWidget(table, 1)
        return page

    @staticmethod
    def _rows(table, headers) -> list[dict]:
        return [
            {name: table.item(row, col).text().strip() if table.item(row, col) else "" for col, name in enumerate(headers)}
            for row in range(table.rowCount())
        ]

    @staticmethod
    def _fill(table, headers, rows) -> None:
        previous = table.blockSignals(True)
        table.setRowCount(len(rows))
        for row, data in enumerate(rows):
            for col, name in enumerate(headers):
                value = data.get(name, "")
                table.setItem(row, col, QTableWidgetItem(str(value)))
        table.blockSignals(previous)

    def update_model(self) -> None:
        is_b = self.settings.device_type == "HP8970B"
        self.slot.setVisible(is_b)
        self.slot_label.setVisible(is_b)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.validate()

    def validate(self, show: bool = False) -> bool:
        rows = self._rows(self.table, CSVService.HEADERS)
        validation = ENRTable.validate_rows(rows)
        self.upload.setEnabled(validation.is_valid and not self.busy)
        self.verify.setEnabled(validation.is_valid and not self.busy)
        issues = {(issue.row, issue.column): issue.message for issue in validation.issues}
        prior = self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            for col, header in enumerate(CSVService.HEADERS):
                item = self.table.item(row, col)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row, col, item)
                problem = issues.get((row, header), "")
                item.setBackground(QColor("#fee3df") if problem else QColor(Qt.GlobalColor.transparent))
                item.setToolTip(problem)
        self.table.blockSignals(prior)
        if show:
            self.message.emit("ENR table valid" if validation.is_valid else "Check highlighted ENR cells")
            if not validation.is_valid:
                QMessageBox.warning(self, "ENR validation", "\n".join(issue.message for issue in validation.issues[:10]))
        return validation.is_valid

    def _edited(self) -> None:
        self.table_name = ""
        self.validate()

    def _add(self, table, unit: str) -> None:
        row = table.rowCount()
        table.insertRow(row)
        if table is not self.table:
            table.setItem(row, 1, QTableWidgetItem(unit))
        table.setCurrentCell(row, 0)

    def _remove(self, table) -> None:
        row = table.currentRow()
        if row >= 0:
            table.removeRow(row)
            if table is self.table:
                self._edited()

    def _new(self, initial: bool = False) -> None:
        if not initial and self.table.rowCount() and not self._confirm_replace():
            return
        self._fill(self.table, CSVService.HEADERS, [{"Unit": "GHz"}])
        self._edited()

    def _confirm_replace(self) -> bool:
        has_values = any(row["Frequency"] or row["ENR_dB"] for row in self._rows(self.table, CSVService.HEADERS))
        return not has_values or QMessageBox.question(self, "ENR Table", "Replace the current ENR table?") == QMessageBox.StandardButton.Yes

    def _file(self, title: str, save: bool, path: str) -> str:
        picker = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
        result, _ = picker(self, title, path or str(Path.cwd() / "data"), "CSV (*.csv)")
        if save and result and not Path(result).suffix:
            result += ".csv"
        return result

    def _attempt(self, action):
        try:
            return action()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "ENR Loader", str(exc))
            return None

    def _current_table(self) -> ENRTable:
        return ENRTable.from_rows(self._rows(self.table, CSVService.HEADERS))

    def _show_enr(self, table: ENRTable, name: str) -> None:
        self._fill(self.table, CSVService.HEADERS, table.to_rows())
        self.table_name = name
        self.validate()

    def _load_enr(self) -> None:
        path = self._file("Load ENR", False, self.settings.last_csv_path)
        if path and self._confirm_replace():
            table = self._attempt(lambda: ENRTable.from_csv(path))
            if table is not None:
                self._show_enr(table, Path(path).stem)
                self.settings.last_csv_path = path

    def _save_enr(self) -> None:
        table = self._attempt(self._current_table)
        if table is not None:
            path = self._file("Save ENR", True, self.settings.last_csv_path)
            if path:
                self._attempt(lambda: self._write_enr(table, path))

    def _write_enr(self, table: ENRTable, path: str) -> None:
        table.to_csv(path, self.settings.csv_delimiter)
        self.settings.last_csv_path = path
        self.table_name = Path(path).stem
        self.message.emit(f"Saved {Path(path).name}")

    def _instrument(self, action: str) -> None:
        table = self._attempt(self._current_table)
        if table is None:
            return
        slot = self.slot.value() if self.settings.device_type == "HP8970B" else None
        self.instrument_requested.emit(action, (table, slot))

    def _default_calibration(self, initial: bool = False) -> None:
        if not initial and self.calibration.rowCount() and QMessageBox.question(
            self, "ENR Calibration", "Replace the current campaign with default frequencies?"
        ) != QMessageBox.StandardButton.Yes:
            return
        rows = CalibrationTable.default().to_rows()
        if initial and self.settings.calibration_frequency_list:
            rows = [
                {"Frequency": value, "Unit": self.settings.calibration_frequency_unit}
                for value in self.settings.calibration_frequency_list
            ]
        if initial and self.settings.calibration_rows is not None:
            rows = self.settings.calibration_rows
        elif initial and self.settings.last_calibration_csv_path and Path(self.settings.last_calibration_csv_path).is_file():
            try:
                rows = CalibrationCSVService.load_table(self.settings.last_calibration_csv_path).to_rows()
            except (OSError, ValueError):
                logging.getLogger(__name__).exception("Could not reopen the ENR campaign")
        self._fill(self.calibration, CALIBRATION_HEADERS, rows)

    def _campaign(self) -> CalibrationTable:
        return CalibrationTable.from_rows(
            self.campaign_rows(), self.settings.calibration_loss_db,
        )

    def campaign_rows(self) -> list[dict]:
        return self._rows(self.calibration, CALIBRATION_HEADERS)

    def _load_campaign(self) -> None:
        path = self._file("Load Campaign", False, self.settings.last_calibration_csv_path)
        if path:
            table = self._attempt(lambda: CalibrationCSVService.load_table(path))
            if table is not None:
                self._fill(self.calibration, CALIBRATION_HEADERS, table.to_rows())
                self.settings.last_calibration_csv_path = path

    def _save_campaign(self) -> None:
        table = self._attempt(self._campaign)
        if table is None:
            return
        path = self._file("Save Campaign", True, self.settings.last_calibration_csv_path)
        if path:
            self._attempt(lambda: self._write_campaign(path, table))

    def _write_campaign(self, path: str, table: CalibrationTable) -> None:
        CalibrationCSVService.save_table(path, table, self.settings.csv_delimiter)
        self.settings.last_calibration_csv_path = path
        self.message.emit(f"Saved {Path(path).name}")

    def _apply_ref(self, table: ENRTable) -> None:
        campaign = self._campaign()
        by_frequency = {round(point.frequency_hz): point.enr_db for point in table.points}
        for point in campaign.points:
            point.enr_ref_db = by_frequency.get(round(point.frequency_hz))
        self._fill(self.calibration, CALIBRATION_HEADERS, campaign.to_rows())
        count = sum(point.enr_ref_db is not None for point in campaign.points)
        self.message.emit(f"REF ENR matched {count}/{len(campaign.points)} frequencies")

    def _load_ref(self) -> None:
        path = self._file("Load REF ENR", False, self.settings.last_csv_path)
        if path:
            self._attempt(lambda: self._apply_ref(ENRTable.from_csv(path)))

    def _ref_from_table(self) -> None:
        self._attempt(lambda: self._apply_ref(self._current_table()))

    def _guide(self, source: str) -> None:
        self.campaign_label.setText(f"NS {source}")
        column = CALIBRATION_HEADERS.index(f"Gain_NS_{source}_dB")
        if self.calibration.rowCount():
            self.calibration.setCurrentCell(0, column)
        QMessageBox.information(
            self, f"NS {source}",
            f"Connect NS {source} and enter the measured gain in the selected column. "
            "The historical swept-IF sequence requires an external RF selector and bench validation.",
        )

    def _dut(self) -> ENRTable:
        table = CalibrationService().to_enr_table(self._campaign(), self.settings.enr_dut_round_digits)
        if not table.points:
            raise ValueError("Enter or import ENR DUT values before exporting.")
        return ENRTable.from_rows(table.to_rows())

    def _export_dut(self) -> None:
        table = self._attempt(self._dut)
        if table is not None:
            path = self._file("Export ENR DUT", True, "enr_dut.csv")
            if path:
                self._attempt(lambda: table.to_csv(path, self.settings.csv_delimiter))

    def _send_dut(self) -> None:
        table = self._attempt(self._dut)
        if table is not None and self._confirm_replace():
            self._show_enr(table, "NS DUT")
            self.setCurrentIndex(0)

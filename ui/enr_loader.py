from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from core.csv_service import CSVService
from core.models import ENRTable
from ui.enr_campaign_widget import ENRCampaignWidget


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
        self.campaign = ENRCampaignWidget(self)
        self.addTab(self.campaign, "ENR Calibration")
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
        self.campaign.set_busy(busy)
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
        if self.busy:
            return
        table = self._attempt(self._current_table)
        if table is None:
            return
        slot = self.slot.value() if self.settings.device_type == "HP8970B" else None
        self.instrument_requested.emit(action, (table, slot))

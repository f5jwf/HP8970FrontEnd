from ipaddress import ip_address

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox, QSpinBox,
)


class InstrumentConfigDialog(QDialog):
    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Instrument Configuration")
        form = QFormLayout(self)
        self.ip = QLineEdit(settings.prologix_ip)
        self.port = self._integer(1, 65535, settings.prologix_port)
        self.timeout = self._integer(100, 60000, settings.read_timeout_ms)
        self.timeout.setSuffix(" ms")
        self.point_timeout = self._integer(100, 120000, settings.point_timeout_ms)
        self.point_timeout.setSuffix(" ms")
        self.model = QComboBox()
        self.model.addItems(["HP8970A", "HP8970B"])
        self.model.setCurrentText(settings.device_type)
        self.address = self._integer(0, 30, settings.gpib_address)
        self.delimiter = QComboBox()
        self.delimiter.addItems([";", ","])
        self.delimiter.setCurrentText(settings.csv_delimiter)
        for label, widget in [
            ("Interface", QLabel("Prologix Ethernet")), ("Prologix IP", self.ip),
            ("TCP Port", self.port), ("Read Timeout", self.timeout),
            ("Measurement Timeout", self.point_timeout), ("Device", self.model),
            ("HP8970 GPIB Address", self.address), ("ENR CSV Delimiter", self.delimiter),
        ]:
            form.addRow(label, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Save Configuration")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(390)

    @staticmethod
    def _integer(low: int, high: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setValue(value)
        return spin

    def accept(self) -> None:
        try:
            ip_address(self.ip.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Instrument Configuration", "Enter a valid Prologix IP address.")
            return
        super().accept()

    def values(self) -> dict:
        return {
            "prologix_ip": self.ip.text().strip(), "prologix_port": self.port.value(),
            "read_timeout_ms": self.timeout.value(), "device_type": self.model.currentText(),
            "point_timeout_ms": self.point_timeout.value(),
            "gpib_address": self.address.value(), "csv_delimiter": self.delimiter.currentText(),
        }

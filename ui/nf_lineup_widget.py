from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from core.nf_lineup import Stage, cascade


TYPES = ("Bypass", "Amplifier", "Attenuator")
MAX_STAGES = 10


@dataclass
class StageControls:
    kind: QComboBox
    device: QLineEdit
    gain: QDoubleSpinBox
    noise: QDoubleSpinBox
    loss: QDoubleSpinBox
    cumulative_gain: QLabel
    cumulative_nf: QLabel

    def stage(self) -> Stage:
        if self.kind.currentText() == "Attenuator":
            return Stage.attenuator(self.loss.value())
        if self.kind.currentText() == "Amplifier":
            return Stage(self.gain.value(), self.noise.value())
        return Stage(0, 0)


class NFLineUpWidget(QWidget):
    def __init__(self, saved: list[dict], count: int) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        count_label = QLabel("Stages")
        self.stage_count = QSpinBox()
        self.stage_count.setRange(1, MAX_STAGES)
        self.stage_count.setValue(count if isinstance(count, int) else MAX_STAGES)
        self.stage_count.setAccessibleName("Number of stages")
        count_label.setBuddy(self.stage_count)
        controls.addWidget(count_label)
        controls.addWidget(self.stage_count)
        controls.addStretch()
        layout.addLayout(controls)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        page = QVBoxLayout(content)
        page.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(9)
        headings = ("Stage", "Type", "Device", "Gain (dB)", "NF (dB)", "Loss (dB)", "Chain gain (dB)", "Chain NF (dB)")
        for column, heading in enumerate(headings):
            grid.addWidget(QLabel(f"<b>{heading}</b>"), 0, column)
            if column:
                grid.setColumnStretch(column, 2 if heading == "Device" else 1)

        self.stages: list[StageControls] = []
        self.stage_rows: list[tuple[QWidget, ...]] = []
        for index in range(MAX_STAGES):
            row = index + 1
            data = saved[index] if isinstance(saved, list) and index < len(saved) else {}
            data = data if isinstance(data, dict) else {}
            kind = QComboBox()
            kind.addItems(TYPES)
            kind.setCurrentText(data.get("type") if data.get("type") in TYPES else "Bypass")
            name = data.get("device")
            device = QLineEdit(name if isinstance(name, str) else "")
            device.setAccessibleName(f"Stage {row} device name")
            gain = self._db_input(-120, data.get("gain", 0))
            noise = self._db_input(0, data.get("nf", 0))
            loss = self._db_input(0, data.get("loss", 0))
            loss.setToolTip("Attenuator loss is positive; NF equals loss at 290 K.")
            stage = StageControls(kind, device, gain, noise, loss, self._result(), self._result())
            self.stages.append(stage)
            widgets = (QLabel(str(row)), kind, device, gain, noise, loss, stage.cumulative_gain, stage.cumulative_nf)
            self.stage_rows.append(widgets)
            for col, widget in enumerate(widgets):
                grid.addWidget(widget, row, col)
            kind.setAccessibleName(f"Stage {row} type")
            kind.currentIndexChanged.connect(self._calculate)
            for spin, name in ((gain, "gain"), (noise, "noise figure"), (loss, "loss")):
                spin.setAccessibleName(f"Stage {row} {name} in dB")
                spin.valueChanged.connect(self._calculate)

        self.total_gain = self._result()
        self.total_nf = self._result()
        self.total_gain.setStyleSheet("font-weight: bold; color: #1765b1;")
        self.total_nf.setStyleSheet("font-weight: bold; color: #b85116;")
        grid.addWidget(QLabel("<b>Total</b>"), MAX_STAGES + 1, 0, 1, len(headings) - 2)
        grid.addWidget(self.total_gain, MAX_STAGES + 1, len(headings) - 2)
        grid.addWidget(self.total_nf, MAX_STAGES + 1, len(headings) - 1)
        page.addLayout(grid)
        page.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.stage_count.valueChanged.connect(self._apply_stage_count)
        self._apply_stage_count()

    @staticmethod
    def _db_input(minimum: int, value: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(3)
        box.setRange(minimum, 120)
        box.setSingleStep(0.1)
        box.setValue(value if isinstance(value, (int, float)) and isfinite(value) else 0)
        return box

    @staticmethod
    def _result() -> QLabel:
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def _apply_stage_count(self) -> None:
        for index, row in enumerate(self.stage_rows):
            for widget in row:
                widget.setVisible(index < self.stage_count.value())
        self._calculate()

    def _calculate(self) -> None:
        chain = []
        for controls in self.stages[:self.stage_count.value()]:
            amplifier = controls.kind.currentText() == "Amplifier"
            controls.gain.setEnabled(amplifier)
            controls.noise.setEnabled(amplifier)
            controls.loss.setEnabled(controls.kind.currentText() == "Attenuator")
            chain.append(controls.stage())
            total = cascade(chain)
            controls.cumulative_gain.setText(f"{total.gain_db:.3f}")
            controls.cumulative_nf.setText(f"{total.nf_db:.3f}")
        self.total_gain.setText(f"{total.gain_db:.3f} dB")
        self.total_nf.setText(f"{total.nf_db:.3f} dB")

    def persisted_stages(self) -> list[dict]:
        return [
            {"type": stage.kind.currentText(), "device": stage.device.text(), "gain": stage.gain.value(),
             "nf": stage.noise.value(), "loss": stage.loss.value()}
            for stage in self.stages
        ]

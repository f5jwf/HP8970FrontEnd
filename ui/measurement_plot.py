from __future__ import annotations

from bisect import bisect_left

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QMenu, QMessageBox

from core.measurement import MHZ, MeasurementPoint
from core.nf_uncertainty import NFUncertainty


def smooth_trace(x: np.ndarray, values: np.ndarray, percent: float) -> np.ndarray:
    if percent <= 0 or len(x) < 2:
        return values
    half_window = (x[-1] - x[0]) * percent / 200
    valid = np.isfinite(values)
    boundaries = np.flatnonzero(np.diff(valid, prepend=False, append=False))
    smoothed = values.copy()
    # Average within each valid segment so a missing point remains a gap.
    for start, stop in boundaries.reshape(-1, 2):
        frequencies = x[start:stop]
        low = np.searchsorted(frequencies, frequencies - half_window, side="left")
        high = np.searchsorted(frequencies, frequencies + half_window, side="right")
        sums = np.concatenate(([0.0], np.cumsum(values[start:stop])))
        smoothed[start:stop] = (sums[high] - sums[low]) / (high - low)
    return smoothed


class PlotView(pg.ViewBox):
    reset_requested = Signal()

    def mouseDoubleClickEvent(self, event) -> None:
        self.reset_requested.emit()
        event.accept()


class MeasurementPlot(pg.PlotWidget):
    point_selected = Signal(int)
    export_png = Signal()
    export_csv = Signal()
    GAIN = "#1765b1"
    NF = "#b85116"

    def __init__(self, state: dict) -> None:
        self.gain_view = PlotView(enableMenu=False)
        super().__init__(viewBox=self.gain_view, background="#ffffff", enableMenu=False)
        self.setMinimumHeight(190)
        self.plotItem.hideButtons()
        self.plotItem.setLabel("bottom", "RF frequency (MHz)", color="#384554")
        self.plotItem.setLabel("left", "Gain (dB)", color=self.GAIN)
        self.plotItem.showAxis("right")
        self.plotItem.setLabel("right", "NF (dB)", color=self.NF)
        for side, color in [("bottom", "#384554"), ("left", self.GAIN), ("right", self.NF)]:
            axis = self.plotItem.getAxis(side)
            axis.setPen(color)
            axis.setTextPen(color)
        self.nf_view = pg.ViewBox(enableMenu=False)
        self.plotItem.scene().addItem(self.nf_view)
        self.nf_view.setZValue(self.gain_view.zValue() - 1)
        self.plotItem.getAxis("right").linkToView(self.nf_view)
        self.nf_view.setXLink(self.gain_view)
        self.gain_view.sigResized.connect(self._align_views)
        self.gain_view.reset_requested.connect(self.autoscale)
        self.gain_curve = self.plotItem.plot(pen=pg.mkPen(self.GAIN, width=2), connect="finite")
        self.nf_curve = pg.PlotDataItem(pen=pg.mkPen(self.NF, width=2), connect="finite")
        self.nf_view.addItem(self.nf_curve)
        self.memory_gain = pg.PlotDataItem(pen=pg.mkPen("#587caa", width=1.5, style=Qt.PenStyle.DashLine),
                                           symbol="o", symbolSize=4, symbolPen=None, symbolBrush="#587caa", connect="finite")
        self.memory_nf = pg.PlotDataItem(pen=pg.mkPen("#775885", width=1.5, style=Qt.PenStyle.DashLine),
                                         symbol="o", symbolSize=4, symbolPen=None, symbolBrush="#775885", connect="finite")
        self.gain_view.addItem(self.memory_gain)
        self.nf_view.addItem(self.memory_nf)
        self.memory_legend = self.plotItem.addLegend(offset=(-12, 12), labelTextColor="#384554")
        self.memory_legend.addItem(self.memory_gain, "Memory Gain")
        self.memory_legend.addItem(self.memory_nf, "Memory NF")
        self.nf_lower = pg.PlotCurveItem(pen=None, connect="finite")
        self.nf_upper = pg.PlotCurveItem(pen=None, connect="finite")
        self.nf_band = pg.FillBetweenItem(self.nf_lower, self.nf_upper, brush=(233, 153, 96, 95))
        self.nf_isolated = pg.ErrorBarItem(pen=pg.mkPen((233, 153, 96, 160), width=4))
        for item in (self.nf_lower, self.nf_upper, self.nf_band, self.nf_isolated):
            self.nf_view.addItem(item, ignoreBounds=item is self.nf_band or item is self.nf_isolated)
            item.setZValue(-1)
        self.uncertainty = NFUncertainty()
        self.memory_shown = False
        self.cursor = pg.InfiniteLine(pen=pg.mkPen("#586674", style=Qt.PenStyle.DashLine))
        self.gain_view.addItem(self.cursor, ignoreBounds=True)
        self.cursor.hide()
        self.gain_marker = pg.ScatterPlotItem(size=9, brush=self.GAIN)
        self.nf_marker = pg.ScatterPlotItem(size=9, brush=self.NF)
        self.gain_symbols = pg.ScatterPlotItem(size=5, brush=self.GAIN, pen=None)
        self.nf_symbols = pg.ScatterPlotItem(size=5, brush=self.NF, pen=None)
        self.gain_view.addItem(self.gain_symbols, ignoreBounds=True)
        self.nf_view.addItem(self.nf_symbols, ignoreBounds=True)
        self.gain_view.addItem(self.gain_marker, ignoreBounds=True)
        self.nf_view.addItem(self.nf_marker, ignoreBounds=True)
        self.points: list[MeasurementPoint] = []
        self.frequencies: list[int] = []
        self.smoothing_percent = float(state.get("smoothing_percent", 0))
        self.gain_display = np.empty(0)
        self.nf_display = np.empty(0)
        self.options = {
            key: state.get(key, default)
            for key, default in [("Gain", True), ("NF", True), ("Grid", True), ("Markers", True)]
        }
        self._selection: int | None = None
        self._apply_options()
        self.scene().sigMouseClicked.connect(self._select_from_click)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        saved = state.get("limits", {})
        for key, (view, axis) in self._axes().items():
            if key in saved:
                view.setRange(**{axis + "Range": saved[key]}, padding=0)

    def _align_views(self) -> None:
        self.nf_view.setGeometry(self.gain_view.sceneBoundingRect())
        self.nf_view.linkedViewChanged(self.gain_view, pg.ViewBox.XAxis)

    def _axes(self) -> dict:
        return {
            "RF": (self.gain_view, "x"),
            "Gain": (self.gain_view, "y"),
            "NF": (self.nf_view, "y"),
        }

    def autoscale(self, key: str | None = None) -> None:
        for name, (view, axis) in self._axes().items():
            if key is None or name == key:
                view.enableAutoRange(axis)

    def state(self) -> dict:
        limits = {}
        for name, (view, axis) in self._axes().items():
            index = int(axis == "y")
            if not view.autoRangeEnabled()[index]:
                limits[name] = view.viewRange()[index]
        return self.options | {"limits": limits, "smoothing_percent": self.smoothing_percent}

    def set_smoothing(self, percent: float) -> None:
        self.smoothing_percent = percent
        self.set_points(self.points)

    def _apply_options(self) -> None:
        alpha = 45 if self.options["Grid"] else False
        self.plotItem.getAxis("bottom").setGrid(alpha)
        self.plotItem.getAxis("left").setGrid(alpha)
        for name, curve, symbols in [
            ("Gain", self.gain_curve, self.gain_symbols), ("NF", self.nf_curve, self.nf_symbols)
        ]:
            curve.setVisible(self.options[name])
            symbols.setVisible(self.options[name] and self.options["Markers"])
        self.memory_gain.setVisible(self.memory_shown and self.options["Gain"])
        self.memory_nf.setVisible(self.memory_shown and self.options["NF"])
        self.memory_legend.setVisible(self.memory_shown and (self.options["Gain"] or self.options["NF"]))
        for band in (self.nf_lower, self.nf_upper, self.nf_band, self.nf_isolated):
            band.setVisible(self.options["NF"] and self.uncertainty.enabled)
        self.select(self._selection)

    def set_memory(self, points: tuple[MeasurementPoint, ...], visible: bool, simulated: bool) -> None:
        self.memory_shown = bool(points) and visible
        x = np.asarray([point.rf_hz for point in points], dtype=float) / MHZ
        for curve, field in ((self.memory_gain, "gain_db"), (self.memory_nf, "nf_db")):
            curve.setData(x, np.asarray([getattr(point, field) for point in points], dtype=float))
        for _, label in self.memory_legend.items:
            label.setText(label.text.removesuffix(" (simulated)") + (" (simulated)" if simulated else ""))
        self._apply_options()

    def set_uncertainty(self, uncertainty: NFUncertainty) -> None:
        self.uncertainty = uncertainty
        self._update_uncertainty(np.asarray(self.frequencies, dtype=float) / MHZ)
        self._apply_options()

    def _update_uncertainty(self, x: np.ndarray) -> None:
        y = self.nf_display
        if not self.uncertainty.enabled:
            self.nf_lower.setData([], [])
            self.nf_upper.setData([], [])
            self.nf_isolated.setData(x=np.empty(0), y=np.empty(0))
            return
        width = self.uncertainty.mismatch_db
        self.nf_lower.setData(x, y - width)
        self.nf_upper.setData(x, y + width)
        mask = np.isfinite(y)
        padded = np.pad(mask, 1)
        isolated = mask & ~padded[:-2] & ~padded[2:]
        self.nf_isolated.setData(x=x[isolated], y=y[isolated], height=2 * width)

    def set_points(self, points: list[MeasurementPoint]) -> None:
        self.points = points
        self.frequencies = [point.rf_hz for point in points]
        hz = np.asarray(self.frequencies, dtype=float)
        x = hz / MHZ
        self.gain_display = smooth_trace(hz, np.asarray([p.gain_db for p in points], dtype=float), self.smoothing_percent)
        self.nf_display = smooth_trace(hz, np.asarray([p.nf_db for p in points], dtype=float), self.smoothing_percent)
        for curve, symbols, y in [
            (self.gain_curve, self.gain_symbols, self.gain_display),
            (self.nf_curve, self.nf_symbols, self.nf_display),
        ]:
            mask = np.isfinite(y)
            curve.setData(x, y)
            symbols.setData(x[mask], y[mask])
        self._update_uncertainty(x)
        self.select(self._selection)

    def select(self, row: int | None) -> None:
        self._selection = row
        valid = row is not None and 0 <= row < len(self.points)
        self.cursor.setVisible(valid)
        self.gain_marker.setData([], [])
        self.nf_marker.setData([], [])
        self.setToolTip("")
        if valid:
            point = self.points[row]
            x = point.rf_hz / MHZ
            self.cursor.setValue(x)
            if point.gain_db is not None and self.options["Gain"] and self.options["Markers"]:
                self.gain_marker.setData([x], [self.gain_display[row]])
            if point.nf_db is not None and self.options["NF"] and self.options["Markers"]:
                self.nf_marker.setData([x], [self.nf_display[row]])
            gain = "-" if point.gain_db is None else f"{point.gain_db:.2f}"
            nf = "-" if point.nf_db is None else f"{point.nf_db:.2f}"
            tip = f"RF {x:.6f} MHz   Gain {gain} dB   NF {nf} dB"
            allowance = self.uncertainty.allowance(point.nf_db)
            if self.options["NF"] and allowance is not None:
                tip += f"  |  Mismatch +/-{allowance:.3f} dB"
            if self.smoothing_percent and (point.gain_db is not None or point.nf_db is not None):
                tip += (
                    f"\nSmoothed   Gain {self.gain_display[row]:.2f} dB"
                    f"   NF {self.nf_display[row]:.2f} dB"
                )
            self.setToolTip(tip)

    def _select_from_click(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.frequencies:
            return
        if not self.gain_view.sceneBoundingRect().contains(event.scenePos()):
            return
        hz = self.gain_view.mapSceneToView(event.scenePos()).x() * MHZ
        index = bisect_left(self.frequencies, hz)
        candidates = [i for i in (index - 1, index) if 0 <= i < len(self.frequencies)]
        self.point_selected.emit(min(candidates, key=lambda i: abs(self.frequencies[i] - hz)))

    def _menu(self, pos) -> None:
        menu = QMenu(self)
        menu.addAction("Auto Scale All", self.autoscale)
        for key in ("Gain", "NF"):
            menu.addAction(f"Auto Scale {key}", lambda key=key: self.autoscale(key))
        menu.addAction("Set Axis Limits", self._set_limits)
        menu.addSeparator()
        for key in ("Gain", "NF", "Grid", "Markers"):
            action = menu.addAction(f"Show {key}")
            action.setCheckable(True)
            action.setChecked(self.options[key])
            action.toggled.connect(lambda checked, key=key: self._toggle(key, checked))
        menu.addSeparator()
        menu.addAction("Export PNG", self.export_png.emit)
        menu.addAction("Export CSV", self.export_csv.emit)
        menu.exec(self.mapToGlobal(pos))

    def _toggle(self, key: str, enabled: bool) -> None:
        self.options[key] = enabled
        self._apply_options()

    def _set_limits(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Axis Limits")
        form = QFormLayout(dialog)
        controls = {}
        for key, (view, axis) in self._axes().items():
            bounds = view.viewRange()[int(axis == "y")]
            controls[key] = []
            for label, value in zip(("min", "max"), bounds):
                spin = QDoubleSpinBox()
                spin.setDecimals(6)
                spin.setRange(-1e8, 1e8)
                spin.setValue(value)
                form.addRow(f"{key} {label}", spin)
                controls[key].append(spin)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            limits = {key: [spin.value() for spin in pair] for key, pair in controls.items()}
            if any(low >= high for low, high in limits.values()):
                QMessageBox.warning(self, "Axis Limits", "Each maximum must be greater than its minimum.")
                return
            for key, (view, axis) in self._axes().items():
                view.setRange(**{axis + "Range": limits[key]}, padding=0)

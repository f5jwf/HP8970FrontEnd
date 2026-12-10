from __future__ import annotations

import csv
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import Event


MHZ = 1_000_000
INPUT_MAX_MHZ = {"HP8970A": 1500, "HP8970B": 2047}
CONVERSION_MAX_MHZ = {"HP8970A": 60000, "HP8970B": 99999}
MAX_POINTS = 10000
SMOOTHING_FACTORS = tuple(2**index for index in range(10))
CSV_HEADERS = ["Frf_MHz", "Fif_MHz", "Fol_MHz", "Gain_dB", "NF_dB", "Status"]
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MeasurementPoint:
    rf_hz: int
    if_hz: int
    lo_hz: int | None = None
    gain_db: float | None = None
    nf_db: float | None = None
    status: str = "Pending"
    timestamp: datetime | None = None
    sweep: int = 0

    def values(self) -> list:
        return [
            self.rf_hz / MHZ, self.if_hz / MHZ,
            None if self.lo_hz is None else self.lo_hz / MHZ,
            self.gain_db, self.nf_db, self.status,
        ]


@dataclass(frozen=True)
class MeasurementConfig:
    mode: str = "Direct"
    center_hz: int = 125 * MHZ
    lo_hz: int = 7100 * MHZ
    start_hz: int = 100 * MHZ
    stop_hz: int = 150 * MHZ
    step_hz: int = 10 * MHZ
    sideband: str = "USB"
    smoothing: int = 1

    def frequencies(self) -> list[MeasurementPoint]:
        if self.mode not in {"Direct", "Downconverter"} or self.sideband not in {"USB", "LSB"}:
            raise ValueError("Invalid mode or sideband.")
        if self.start_hz <= 0 or self.stop_hz < self.start_hz or self.step_hz <= 0:
            raise ValueError("Check frequency bounds and the positive step.")
        intervals, remainder = divmod(self.stop_hz - self.start_hz, self.step_hz)
        if remainder:
            raise ValueError("The step must divide the frequency range exactly.")
        if intervals >= MAX_POINTS:
            raise ValueError(f"Maximum: {MAX_POINTS} points.")
        lo = None if self.mode == "Direct" else self.lo_hz
        sign = -1 if lo is not None and self.sideband == "LSB" else 1
        points = [
            MeasurementPoint((lo or 0) + sign * frequency, frequency, lo)
            for frequency in range(self.start_hz, self.stop_hz + 1, self.step_hz)
        ]
        return points if sign == 1 else points[::-1]

    def validate(self, model: str, simulated: bool = False) -> list[MeasurementPoint]:
        if self.smoothing not in SMOOTHING_FACTORS:
            raise ValueError("Smoothing must be a power of two from 1 to 512.")
        points = self.frequencies()
        max_rf = CONVERSION_MAX_MHZ[model] * MHZ
        if not (10 * MHZ <= self.start_hz <= self.stop_hz <= INPUT_MAX_MHZ[model] * MHZ):
            raise ValueError(f"{model}: input range 10 to {INPUT_MAX_MHZ[model]} MHz.")
        if not (0 < points[0].rf_hz <= points[-1].rf_hz <= max_rf):
            raise ValueError("Calculated RF range is outside the instrument range.")
        if self.mode == "Downconverter" and not 10 * MHZ <= self.lo_hz <= max_rf:
            raise ValueError("LO is outside the instrument range.")
        if abs(2 * self.center_hz - points[0].rf_hz - points[-1].rf_hz) > 1:
            center = (points[0].rf_hz + points[-1].rf_hz) / (2 * MHZ)
            raise ValueError(f"RF center must match the sweep: {center:g} MHz.")
        if not simulated and any(p.if_hz % MHZ for p in points):
            raise ValueError(f"{model} tunes its input in 1 MHz increments.")
        if not simulated and self.mode == "Downconverter" and self.lo_hz % MHZ:
            raise ValueError("Use an integer LO in MHz for the hardware profile.")
        return points


class MeasurementService:
    def run(
        self, driver, config: MeasurementConfig, points: list[MeasurementPoint],
        auto: bool, cancel: Event, on_sweep: Callable, on_point: Callable,
    ) -> int:
        if cancel.is_set():
            return 0
        driver.configure_measurement(config)
        sweep = 0
        while not cancel.is_set():
            sweep += 1
            on_sweep(sweep)
            for index, point in enumerate(points, 1):
                if cancel.is_set():
                    break
                try:
                    driver.configure_measurement_frequency(point)
                    gain, nf = driver.read_gain_nf(point, cancel)
                    if cancel.is_set():
                        break
                    if not all(math.isfinite(value) for value in (gain, nf)):
                        raise ValueError("Invalid gain or noise figure.")
                    result = replace(point, gain_db=gain, nf_db=nf, status="OK")
                except ValueError as exc:
                    if cancel.is_set():
                        break
                    logger.warning("RF %.6f MHz: %s", point.rf_hz / MHZ, exc)
                    result = replace(point, status=str(exc))
                on_point(replace(result, timestamp=datetime.now().astimezone(), sweep=sweep), index)
                if cancel.wait(0.01):
                    break
            if not auto:
                break
            cancel.wait(0.1)
        return sweep


def export_csv(path: str | Path, points: list[MeasurementPoint]) -> None:
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(CSV_HEADERS)
        writer.writerows(point.values() for point in sorted(points, key=lambda row: row.rf_hz))

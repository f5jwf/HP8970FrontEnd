from __future__ import annotations

import csv
import logging
from math import isfinite
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.models import ENRPoint, ENRTable, UNIT_FACTORS_HZ, ValidationIssue, ValidationResult


CALIBRATION_HEADERS = [
    "Frequency",
    "Unit",
    "ENR_REF_dB",
    "Gain_NS_REF_dB",
    "Gain_NS_DUT_dB",
    "Loss_dB",
    "Delta_Gain_dB",
    "ENR_DUT_dB",
    "Status",
]


@dataclass(slots=True)
class SweptIFSettings:
    enabled: bool = True
    mode: str = "fixed_if_variable_lo"
    if_frequency_mhz: float = 21.4
    append_enter: bool = True


@dataclass(slots=True)
class CalibrationPoint:
    frequency: float
    unit: str = "MHz"
    enr_ref_db: float | None = None
    gain_ns_ref_db: float | None = None
    gain_ns_dut_db: float | None = None
    loss_db: float = 0.0
    delta_gain_db: float | None = None
    enr_dut_db: float | None = None
    status: str = "Non calcule"

    @property
    def frequency_hz(self) -> float:
        return self.frequency * UNIT_FACTORS_HZ[self.unit]

    @property
    def frequency_mhz(self) -> float:
        return self.frequency_hz / 1_000_000.0


@dataclass(slots=True)
class CalibrationTable:
    points: list[CalibrationPoint]

    @classmethod
    def default(cls) -> "CalibrationTable":
        return cls(
            points=[
                CalibrationPoint(frequency=10.0, unit="MHz"),
                *[
                    CalibrationPoint(frequency=float(frequency_mhz), unit="MHz")
                    for frequency_mhz in range(100, 1501, 100)
                ],
            ]
        )

    @classmethod
    def validate_rows(cls, rows: list[dict[str, Any]]) -> ValidationResult:
        issues: list[ValidationIssue] = []
        normalized: list[tuple[int, float]] = []

        active_rows = [
            (index, row)
            for index, row in enumerate(rows)
            if any(str(row.get(column, "")).strip() for column in ("Frequency", "Unit"))
        ]
        if not active_rows:
            issues.append(ValidationIssue(None, None, "At least one calibration frequency is required."))
            return ValidationResult(issues)

        for row_index, row in active_rows:
            freq_raw = str(row.get("Frequency", "")).strip()
            unit_raw = str(row.get("Unit", "")).strip() or "MHz"
            if not freq_raw:
                issues.append(ValidationIssue(row_index, "Frequency", "Frequency is required."))
                continue
            if unit_raw not in UNIT_FACTORS_HZ:
                issues.append(ValidationIssue(row_index, "Unit", "Unit must be one of Hz, kHz, MHz, GHz."))
                continue
            try:
                frequency_value = float(freq_raw)
            except ValueError:
                issues.append(ValidationIssue(row_index, "Frequency", "Frequency must be numeric."))
                continue
            if not isfinite(frequency_value) or frequency_value <= 0:
                issues.append(ValidationIssue(row_index, "Frequency", "Frequency must be strictly positive."))
                continue
            normalized.append((row_index, frequency_value * UNIT_FACTORS_HZ[unit_raw]))

        normalized.sort(key=lambda item: item[1])
        seen: dict[float, int] = {}
        for row_index, frequency_hz in normalized:
            if frequency_hz in seen:
                issues.append(ValidationIssue(row_index, "Frequency", "Duplicate frequencies are not allowed."))
            seen[frequency_hz] = row_index
        return ValidationResult(issues)

    @classmethod
    def from_rows(cls, rows: list[dict[str, Any]], default_loss_db: float = 0.0) -> "CalibrationTable":
        validation = cls.validate_rows(rows)
        if not validation.is_valid:
            summary = "; ".join(issue.message for issue in validation.issues)
            raise ValueError(f"Invalid calibration table: {summary}")

        points: list[CalibrationPoint] = []
        for row in rows:
            if not any(str(row.get(column, "")).strip() for column in ("Frequency", "Unit")):
                continue
            loss_raw = str(row.get("Loss_dB", "")).strip()
            points.append(
                CalibrationPoint(
                    frequency=float(str(row.get("Frequency", "")).strip()),
                    unit=str(row.get("Unit", "MHz")).strip() or "MHz",
                    enr_ref_db=_optional_float(row.get("ENR_REF_dB")),
                    gain_ns_ref_db=_optional_float(row.get("Gain_NS_REF_dB")),
                    gain_ns_dut_db=_optional_float(row.get("Gain_NS_DUT_dB")),
                    loss_db=_optional_float(loss_raw) if loss_raw else default_loss_db,
                    delta_gain_db=_optional_float(row.get("Delta_Gain_dB")),
                    enr_dut_db=_optional_float(row.get("ENR_DUT_dB")),
                    status=str(row.get("Status", "")).strip() or "Non calcule",
                )
            )
        points.sort(key=lambda point: point.frequency_hz)
        return cls(points=points)

    def to_rows(self) -> list[dict[str, Any]]:
        return [
            {
                "Frequency": point.frequency,
                "Unit": point.unit,
                "ENR_REF_dB": _format_optional(point.enr_ref_db),
                "Gain_NS_REF_dB": _format_optional(point.gain_ns_ref_db),
                "Gain_NS_DUT_dB": _format_optional(point.gain_ns_dut_db),
                "Loss_dB": point.loss_db,
                "Delta_Gain_dB": _format_optional(point.delta_gain_db),
                "ENR_DUT_dB": _format_optional(point.enr_dut_db),
                "Status": point.status,
            }
            for point in self.points
        ]


class CalibrationService:
    def __init__(self) -> None:
        self.logger = logging.getLogger(self.__class__.__name__)

    @staticmethod
    def compute_enr_dut(
        enr_ref_db: float,
        gain_ns_ref_db: float,
        gain_ns_dut_db: float,
        loss_db: float = 0.0,
    ) -> float:
        return enr_ref_db - (gain_ns_ref_db - gain_ns_dut_db) - loss_db

    @staticmethod
    def compute_lo_mhz(frf_mhz: float, fif_mhz: float = 21.4) -> float:
        return frf_mhz - fif_mhz

    def compute_table(self, calibration_table: CalibrationTable) -> CalibrationTable:
        for point in calibration_table.points:
            if (
                point.enr_ref_db is None
                or point.gain_ns_ref_db is None
                or point.gain_ns_dut_db is None
            ):
                point.delta_gain_db = None
                point.enr_dut_db = None
                point.status = "Manquant"
                continue

            point.delta_gain_db = point.gain_ns_ref_db - point.gain_ns_dut_db
            point.enr_dut_db = self.compute_enr_dut(
                point.enr_ref_db,
                point.gain_ns_ref_db,
                point.gain_ns_dut_db,
                point.loss_db,
            )
            point.status = "OK"
            self.logger.info(
                "Computed ENR DUT at %.6f MHz: %.6f - (%.6f - %.6f) - %.6f = %.6f",
                point.frequency_mhz,
                point.enr_ref_db,
                point.gain_ns_ref_db,
                point.gain_ns_dut_db,
                point.loss_db,
                point.enr_dut_db,
            )
        return calibration_table

    def to_enr_table(self, calibration_table: CalibrationTable, round_digits: int = 2) -> ENRTable:
        points = [
            ENRPoint(
                frequency=point.frequency,
                unit=point.unit,
                enr_db=round(point.enr_dut_db, round_digits),
            )
            for point in calibration_table.points
            if point.enr_dut_db is not None
        ]
        return ENRTable(points=points)


class CalibrationCSVService:
    @classmethod
    def load_table(cls, path: str | Path, delimiter: str | None = None) -> CalibrationTable:
        file_path = Path(path)
        text = file_path.read_text(encoding="utf-8-sig")
        detected = delimiter or (";" if ";" in "\n".join(text.splitlines()[:5]) else ",")
        reader = csv.DictReader(text.splitlines(), delimiter=detected)
        if not reader.fieldnames:
            raise ValueError("CSV calibration missing headers.")
        missing = [header for header in ("Frequency", "Unit") if header not in reader.fieldnames]
        if missing:
            raise ValueError("CSV calibration missing required columns: Frequency, Unit")
        rows = [{header: str(row.get(header, "") or "").strip() for header in CALIBRATION_HEADERS} for row in reader]
        return CalibrationTable.from_rows(rows)

    @classmethod
    def save_table(cls, path: str | Path, table: CalibrationTable, delimiter: str = ";") -> None:
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with file_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CALIBRATION_HEADERS, delimiter=delimiter)
            writer.writeheader()
            writer.writerows(table.to_rows())


def _optional_float(value: Any) -> float | None:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    value = float(text)
    if not isfinite(value):
        raise ValueError("Calibration values must be finite.")
    return value


def _format_optional(value: float | None) -> str:
    return "" if value is None else str(value)

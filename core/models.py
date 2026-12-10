from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Any


UNIT_FACTORS_HZ = {
    "Hz": 1.0,
    "kHz": 1_000.0,
    "MHz": 1_000_000.0,
    "GHz": 1_000_000_000.0,
}


@dataclass(slots=True)
class ValidationIssue:
    row: int | None
    column: str | None
    message: str


@dataclass(slots=True)
class ValidationResult:
    issues: list[ValidationIssue]

    @property
    def is_valid(self) -> bool:
        return not self.issues


@dataclass(slots=True)
class ENRPoint:
    frequency: float
    unit: str
    enr_db: float

    @property
    def frequency_hz(self) -> float:
        return self.frequency * UNIT_FACTORS_HZ[self.unit]


@dataclass(slots=True)
class ENRTable:
    points: list[ENRPoint]

    @classmethod
    def validate_rows(cls, rows: list[dict[str, Any]]) -> ValidationResult:
        issues: list[ValidationIssue] = []
        normalized: list[tuple[int, float]] = []

        active_rows = [
            (index, row)
            for index, row in enumerate(rows)
            if any(str(row.get(column, "")).strip() for column in ("Frequency", "Unit", "ENR_dB"))
        ]

        if not active_rows:
            issues.append(
                ValidationIssue(
                    row=None,
                    column=None,
                    message="At least one ENR point is required.",
                )
            )
            return ValidationResult(issues)

        for row_index, row in active_rows:
            freq_raw = str(row.get("Frequency", "")).strip()
            unit_raw = str(row.get("Unit", "")).strip() or "GHz"
            enr_raw = str(row.get("ENR_dB", "")).strip()

            if not freq_raw:
                issues.append(ValidationIssue(row_index, "Frequency", "Frequency is required."))
            if not enr_raw:
                issues.append(ValidationIssue(row_index, "ENR_dB", "ENR_dB is required."))
            if not unit_raw:
                issues.append(ValidationIssue(row_index, "Unit", "Unit is required."))

            if unit_raw and unit_raw not in UNIT_FACTORS_HZ:
                issues.append(
                    ValidationIssue(
                        row_index,
                        "Unit",
                        "Unit must be one of Hz, kHz, MHz, GHz.",
                    )
                )

            frequency_value: float | None = None
            enr_value: float | None = None

            if freq_raw:
                try:
                    frequency_value = float(freq_raw)
                except ValueError:
                    issues.append(
                        ValidationIssue(row_index, "Frequency", "Frequency must be numeric.")
                    )
                else:
                    if not isfinite(frequency_value) or frequency_value <= 0:
                        issues.append(
                            ValidationIssue(
                                row_index,
                                "Frequency",
                                "Frequency must be strictly positive.",
                            )
                        )

            if enr_raw:
                try:
                    enr_value = float(enr_raw)
                    if not isfinite(enr_value):
                        raise ValueError
                except ValueError:
                    issues.append(ValidationIssue(row_index, "ENR_dB", "ENR_dB must be numeric."))

            if (
                frequency_value is not None
                and frequency_value > 0
                and enr_value is not None
                and unit_raw in UNIT_FACTORS_HZ
            ):
                normalized.append((row_index, frequency_value * UNIT_FACTORS_HZ[unit_raw]))

        if normalized:
            previous_row, previous_frequency = normalized[0]
            seen = {previous_frequency: previous_row}

            for row_index, frequency_hz in normalized[1:]:
                if frequency_hz <= previous_frequency:
                    issues.append(
                        ValidationIssue(
                            row_index,
                            "Frequency",
                            "Frequencies must be strictly increasing.",
                        )
                    )
                if frequency_hz in seen:
                    issues.append(
                        ValidationIssue(
                            row_index,
                            "Frequency",
                            "Duplicate frequencies are not allowed.",
                        )
                    )
                seen[frequency_hz] = row_index
                previous_frequency = frequency_hz

        return ValidationResult(issues)

    @classmethod
    def from_rows(cls, rows: list[dict[str, Any]]) -> "ENRTable":
        validation = cls.validate_rows(rows)
        if not validation.is_valid:
            issue_summary = "; ".join(issue.message for issue in validation.issues)
            raise ValueError(f"Invalid ENR table: {issue_summary}")

        points = [
            ENRPoint(
                frequency=float(str(row["Frequency"]).strip()),
                unit=str(row.get("Unit", "GHz")).strip() or "GHz",
                enr_db=float(str(row["ENR_dB"]).strip()),
            )
            for row in rows
            if any(str(row.get(column, "")).strip() for column in ("Frequency", "Unit", "ENR_dB"))
        ]
        return cls(points=points)

    def validate(self) -> ValidationResult:
        return self.validate_rows(self.to_rows())

    def to_rows(self) -> list[dict[str, Any]]:
        return [
            {"Frequency": point.frequency, "Unit": point.unit, "ENR_dB": point.enr_db}
            for point in self.points
        ]

    def to_csv(self, path: str | Path, delimiter: str = ";") -> None:
        from core.csv_service import CSVService

        CSVService.save_table(path=path, table=self, delimiter=delimiter)

    @classmethod
    def from_csv(cls, path: str | Path, delimiter: str | None = None) -> "ENRTable":
        from core.csv_service import CSVService

        rows = CSVService.load_rows(path=path, delimiter=delimiter)
        return cls.from_rows(rows)

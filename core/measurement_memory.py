from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.measurement import MAX_POINTS, MeasurementPoint


HEADER = ("RF_Hz", "IF_Hz", "LO_Hz", "Gain_dB", "NF_dB", "Status", "Timestamp", "Sweep", "Simulated", "ENR")


@dataclass(frozen=True)
class MeasurementMemory:
    points: tuple[MeasurementPoint, ...]
    simulated: bool = False
    enr_name: str = ""

    def save(self, path: str | Path) -> None:
        with Path(path).open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter="\t")
            writer.writerow(HEADER)
            for point in sorted(self.points, key=lambda p: p.rf_hz):
                writer.writerow((
                    point.rf_hz, point.if_hz, point.lo_hz, point.gain_db, point.nf_db, point.status,
                    point.timestamp.isoformat() if point.timestamp else "", point.sweep, int(self.simulated), self.enr_name,
                ))

    @classmethod
    def load(cls, path: str | Path) -> MeasurementMemory:
        with Path(path).open(encoding="utf-8-sig", newline="") as file:
            reader = csv.reader(file, delimiter="\t", strict=True)
            try:
                if tuple(next(reader, ())) != HEADER:
                    raise ValueError("Not a HP8970 results memory file.")
                points = {}
                metadata = None
                for row in reader:
                    rf, fi, lo, gain, nf, status, timestamp, sweep, simulation, enr = row
                    rf, fi, lo = int(rf), int(fi), int(lo) if lo else None
                    if rf in points or min(rf, fi, lo if lo is not None else fi) <= 0:
                        raise ValueError("Frequencies must be positive with unique RF values.")
                    if len(points) >= MAX_POINTS:
                        raise ValueError(f"Maximum: {MAX_POINTS} points.")
                    if simulation not in ("0", "1") or (metadata is not None and metadata != (simulation, enr)):
                        raise ValueError("Invalid or inconsistent result metadata.")
                    metadata = simulation, enr
                    point = MeasurementPoint(
                        rf, fi, lo, _reading(gain), _reading(nf), status,
                        datetime.fromisoformat(timestamp) if timestamp else None, int(sweep),
                    )
                    points[rf] = point
            except (csv.Error, ValueError) as exc:
                raise ValueError(f"Results memory line {reader.line_num}: {exc}") from exc
        if not any(point.gain_db is not None or point.nf_db is not None for point in points.values()):
            raise ValueError("The results file has no Gain or NF data.")
        return cls(tuple(points[rf] for rf in sorted(points)), metadata[0] == "1", metadata[1])


def _reading(value: str) -> float | None:
    if not value:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Gain and NF must be finite.")
    return result

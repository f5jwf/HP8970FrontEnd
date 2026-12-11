from __future__ import annotations

import csv
import hashlib
import json
import logging
import math
from bisect import bisect_left
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from core.calibration import CalibrationCSVService, CalibrationTable
from core.measurement import (
    CONVERSION_MAX_MHZ, INPUT_MAX_MHZ, MAX_POINTS, MHZ, SMOOTHING_FACTORS,
    MeasurementConfig, MeasurementPoint,
)
from core.models import ENRPoint, ENRTable, UNIT_FACTORS_HZ
from instrument.exceptions import InstrumentNotCalibrated, InstrumentStatusError, MeasurementTimeout, TransportError


LOG = logging.getLogger(__name__)
PHASES = ("REF", "DUT", "REF2")
HEADERS = (
    "Frequency", "Unit", "FI_MHz", "LO_MHz", "Sideband", "Segment", "ENR_REF_dB",
    "Gain_NS_REF_dB", "Gain_NS_DUT_dB", "Delta_Gain_dB", "Loss_REF_dB", "Loss_DUT_dB",
    "ENR_DUT_dB", "NF_REF_dB", "NF_DUT_dB", "Gain_REF2_dB", "ENR_Nominal_dB",
    "Delta_Nominal_dB", "Status",
)


def hz(value, unit="MHz") -> int:
    frequency = float(value) * UNIT_FACTORS_HZ[unit]
    if not math.isfinite(frequency) or frequency <= 0 or abs(frequency - round(frequency)) > 1e-4:
        raise ValueError("Use a positive frequency on the 1 Hz grid.")
    return round(frequency)


def finite(value, *, optional=False, positive=False):
    if optional and (value is None or value == ""):
        return None
    result = float(value)
    if not math.isfinite(result) or (positive and result < 0):
        raise ValueError("Enter a finite" + (" non-negative" if positive else "") + " value.")
    return result


@dataclass(frozen=True)
class Curve:
    knots: tuple[tuple[int, float], ...] = ()

    @classmethod
    def from_enr(cls, table: ENRTable):
        table = ENRTable.from_rows(table.to_rows())
        return cls.from_pairs((hz(p.frequency, p.unit), p.enr_db) for p in table.points)

    @classmethod
    def from_pairs(cls, pairs):
        knots = tuple(sorted(pairs))
        if not knots or any(b[0] <= a[0] for a, b in zip(knots, knots[1:])):
            raise ValueError("The table must contain unique frequencies.")
        return cls(knots)

    def at(self, frequency: int) -> float | None:
        index = bisect_left(self.knots, (frequency, -math.inf))
        if index < len(self.knots) and self.knots[index][0] == frequency:
            return self.knots[index][1]
        if 0 < index < len(self.knots):
            low, before = self.knots[index - 1]
            high, after = self.knots[index]
            return before + (after - before) * (frequency - low) / (high - low)
        return None

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.knots, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class CampaignConfig:
    segment: str = "1"
    mode: str = "Direct"
    lo_hz: int = 7100 * MHZ
    sideband: str = "USB"
    cal_smoothing: int = 4
    smoothing: int = 64
    repeats: int = 1
    settle_ms: int = 500
    temp_limit: float = 2.0
    drift_limit: float = 0.10
    simulated: bool = False

    def point(self, rf_hz: int) -> MeasurementPoint:
        if self.mode == "Direct":
            return MeasurementPoint(rf_hz, rf_hz)
        fi_hz = rf_hz - self.lo_hz if self.sideband == "USB" else self.lo_hz - rf_hz
        return MeasurementPoint(rf_hz, fi_hz, self.lo_hz)

    def build_plan(self, rf: list[int], reference: Curve, model: str, identity=()) -> CampaignPlan:
        if not rf or len(rf) > MAX_POINTS or any(b <= a for a, b in zip(rf, rf[1:])):
            raise ValueError(f"Use 1 to {MAX_POINTS} unique RF frequencies in ascending order.")
        if self.mode not in {"Direct", "Downconverter"} or self.sideband not in {"USB", "LSB"}:
            raise ValueError("Invalid mode or sideband.")
        if any(s not in SMOOTHING_FACTORS for s in (self.smoothing, self.cal_smoothing)):
            raise ValueError("Smoothing must be a power of two from 1 to 512.")
        if not 1 <= self.repeats <= 1000 or not 0 <= self.settle_ms <= 60000:
            raise ValueError("Use 1 to 1000 readings and a settling delay from 0 to 60000 ms.")
        max_rf = CONVERSION_MAX_MHZ[model] * MHZ
        if rf[0] <= 0 or rf[-1] > max_rf:
            raise ValueError("RF is outside the instrument range.")
        if self.mode == "Downconverter" and (
            not 10 * MHZ <= self.lo_hz <= max_rf or (not self.simulated and self.lo_hz % MHZ)
        ):
            raise ValueError("Use a programmable LO in the instrument range (integer MHz on hardware).")
        points = tuple(self.point(frequency) for frequency in rf)
        minimum, maximum = 10 * MHZ, INPUT_MAX_MHZ[model] * MHZ
        inputs = sorted(p.if_hz for p in points)
        if not minimum <= inputs[0] <= inputs[-1] <= maximum:
            raise ValueError(f"{model}: physical input range 10 to {INPUT_MAX_MHZ[model]} MHz.")
        if not self.simulated and any(value % MHZ for value in inputs):
            raise ValueError(f"{model}: input frequencies must be integer MHz. No rounding is applied.")
        if not reference.knots or any(reference.at(f) is None for f in (rf[0], rf[-1], inputs[0], inputs[-1])):
            raise ValueError("REF ENR must cover both the RF and the physical receiver frequencies.")
        lo = max(minimum, reference.knots[0][0])
        hi = min(maximum, reference.knots[-1][0])
        calibration = covering_grid(inputs, lo, hi, 81 if model == "HP8970A" else 181, self.simulated)
        config = MeasurementConfig(
            self.mode, (rf[0] + rf[-1]) // 2, self.lo_hz, *calibration, self.sideband, self.smoothing,
        )
        return CampaignPlan(self, model, reference, tuple(identity), points, config)


def covering_grid(inputs, lower, upper, limit, simulated=False) -> tuple[int, int, int]:
    start, stop = inputs[0], inputs[-1]
    unit = 1 if simulated else MHZ
    if start == stop:
        step = MHZ if not simulated or upper - lower >= MHZ else unit
        for offset in (step, unit):
            if stop + offset <= upper:
                return start, stop + offset, offset
            if start - offset >= lower:
                return start - offset, stop, offset
        raise ValueError("Receiver calibration needs at least two covered input frequencies.")
    span = stop - start
    step = math.gcd(*(b - a for a, b in zip(inputs, inputs[1:])))
    if span // step < limit:
        return start, stop, step
    # Prefer the finest covering sweep. Move its starting point back only if needed.
    min_step = (span + (limit - 1) * unit - 1) // ((limit - 1) * unit) * unit
    if simulated:
        candidates = sorted({min_step, span, *(span // n for n in range(1, limit) if span % n == 0)})
    else:
        candidates = range(min_step, span + unit, unit)
    for step in candidates:
        width = ((span + step - 1) // step) * step
        first = min(start, upper - width)
        first = first // unit * unit
        if first >= lower and first + width >= stop:
            return first, first + width, step
    raise ValueError("No compatible receiver calibration grid. Split the campaign into smaller segments.")


@dataclass(frozen=True)
class CampaignPlan:
    settings: CampaignConfig
    model: str
    reference: Curve
    identity: tuple
    points: tuple[MeasurementPoint, ...]
    receiver: MeasurementConfig


@dataclass(frozen=True)
class Reading:
    gain: float
    nf: float
    date: str = field(default_factory=lambda: datetime.now().astimezone().isoformat())
    status_byte: int | None = None


@dataclass
class CampaignPoint:
    rf_hz: int
    enr_ref: float | None = None
    manual_ref: float | None = None
    manual_dut: float | None = None
    loss_ref: float | None = None
    loss_dut: float | None = None
    nominal: float | None = None
    readings: dict[str, list[Reading]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    delta: float | None = None
    enr_dut: float | None = None
    status: str = "Pending"

    def mean(self, phase, metric="gain"):
        samples = self.readings.get(phase, ())
        if samples:
            return math.fsum(getattr(sample, metric) for sample in samples) / len(samples)
        return {"REF": self.manual_ref, "DUT": self.manual_dut}.get(phase) if metric == "gain" else None

    @property
    def drift(self):
        ref, check = self.mean("REF"), self.mean("REF2")
        return None if ref is None or check is None or "REF2" in self.errors else check - ref

    @property
    def nominal_delta(self):
        return None if self.enr_dut is None or self.nominal is None else self.enr_dut - self.nominal

    def compute(self, loss_ref, loss_dut, repeats=0):
        self.delta = self.enr_dut = None
        ref, dut = self.mean("REF"), self.mean("DUT")
        losses = self.loss_ref if self.loss_ref is not None else loss_ref, self.loss_dut if self.loss_dut is not None else loss_dut
        values = (self.enr_ref, ref, dut, *losses)
        if any(self.errors.get(p) for p in ("REF", "DUT")):
            self.status = "Invalid: " + "; ".join(self.errors[p] for p in ("REF", "DUT") if p in self.errors)
        elif any(v is None or not math.isfinite(v) for v in values) or (
            repeats and any(len(self.readings.get(p, ())) != repeats for p in ("REF", "DUT"))
        ):
            self.status = "Missing data"
        else:
            delta = dut - ref
            enr = self.enr_ref + delta + losses[1] - losses[0]
            if not all(math.isfinite(value) for value in (delta, enr)):
                self.status = "Invalid result"
                return
            self.delta, self.enr_dut = delta, enr
            self.status = "OK"
            LOG.info("ENR DUT RF=%s Hz REF=%s REFgain=%s DUTgain=%s L_REF=%s L_DUT=%s ENR=%s",
                     self.rf_hz, *values, self.enr_dut)


@dataclass
class Campaign:
    settings: CampaignConfig = field(default_factory=CampaignConfig)
    points: list[CampaignPoint] = field(default_factory=lambda: [
        CampaignPoint(hz(p.frequency, p.unit)) for p in CalibrationTable.default().points
    ])
    reference: Curve = field(default_factory=Curve)
    nominal_curve: Curve = field(default_factory=Curve)
    loss_ref_curve: Curve = field(default_factory=Curve)
    loss_dut_curve: Curve = field(default_factory=Curve)
    metadata: dict = field(default_factory=dict)
    loss_ref: float = 0.0
    loss_dut: float = 0.0
    calibration_id: str = ""
    calibration_record: dict = field(default_factory=dict)
    completed: list[str] = field(default_factory=list)
    legacy: list[dict] = field(default_factory=list)
    invalid: bool = False

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        values = dict(data)
        values["settings"] = CampaignConfig(**values.get("settings", {}))
        for name in ("reference", "nominal_curve", "loss_ref_curve", "loss_dut_curve"):
            values[name] = Curve(tuple(tuple(knot) for knot in values.get(name, {}).get("knots", ())))
        values["points"] = [
            CampaignPoint(**(point | {"readings": {
                phase: [Reading(**sample) for sample in samples]
                for phase, samples in point.get("readings", {}).items()
            }})) for point in values.get("points", ())
        ]
        return cls(**values)

    @classmethod
    def from_legacy(cls, table):
        return cls(points=[
            CampaignPoint(hz(p.frequency, p.unit), p.enr_ref_db, p.gain_ns_ref_db, p.gain_ns_dut_db,
                          enr_dut=p.enr_dut_db, status="Legacy (read-only)")
            for p in table.points
        ], legacy=table.to_rows())

    def convert_legacy(self, loss_side):
        if not self.legacy or loss_side not in {"REF", "DUT", "Ignore"}:
            raise ValueError("Choose how to interpret the historical Loss column.")
        for point, old in zip(self.points, self.legacy):
            if loss_side != "Ignore":
                setattr(point, "loss_" + loss_side.lower(), finite(old["Loss_dB"], positive=True))
            point.enr_dut = None
            point.status = "Pending"
        self.metadata["legacy_conversion"] = {"loss_side": loss_side, "original_rows": self.legacy}
        self.legacy = []

    def compute(self):
        if self.legacy:
            raise ValueError("Convert the legacy convention explicitly before recalculating.")
        if self.invalid:
            raise ValueError("Receiver calibration was lost. Recalibrate and acquire a new REF/DUT pair.")
        repeats = self.settings.repeats if self.calibration_id else 0
        for point in self.points:
            point.compute(self.loss_at(point, "ref"), self.loss_at(point, "dut"), repeats)

    def loss_at(self, point, side):
        curve = getattr(self, f"loss_{side}_curve")
        return curve.at(point.rf_hz) if curve.knots else getattr(self, f"loss_{side}")

    def dut_table(self, digits, selected=None):
        if self.settings.simulated:
            raise ValueError("SIMULATED results can only be exported as a campaign, never as an ENR table.")
        if self.legacy or self.invalid:
            raise ValueError("Convert legacy data or repeat an invalidated campaign before exporting ENR.")
        points = [ENRPoint(p.rf_hz / MHZ, "MHz", round(p.enr_dut, digits))
                  for p in self.points if p.enr_dut is not None and p.status == "OK" and
                  (selected is None or p.rf_hz in selected)]
        if not points:
            raise ValueError("Compute at least one valid ENR DUT point first.")
        return ENRTable.from_rows(ENRTable(points).to_rows())

    def drift_exceeded(self):
        return any(p.drift is not None and abs(p.drift) > self.settings.drift_limit for p in self.points)

    def rows(self, points=None):
        for p in self.points if points is None else points:
            setting = self.settings
            target = setting.point(p.rf_hz)
            status = " | ".join(x for x in (
                "SIMULATED" if setting.simulated else "",
                "Invalid session" if self.invalid else "",
                p.status,
            ) if x)
            yield dict(zip(HEADERS, (
                p.rf_hz / MHZ, "MHz", target.if_hz / MHZ,
                target.lo_hz / MHZ if target.lo_hz is not None else None,
                setting.sideband if target.lo_hz is not None else None, setting.segment,
                p.enr_ref, p.mean("REF"), p.mean("DUT"), p.delta,
                p.loss_ref if p.loss_ref is not None else self.loss_at(p, "ref"),
                p.loss_dut if p.loss_dut is not None else self.loss_at(p, "dut"),
                p.enr_dut, p.mean("REF", "nf"), p.mean("DUT", "nf"), p.mean("REF2"),
                p.nominal, p.nominal_delta, status,
            )))


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        header = handle.readline()
        handle.seek(0)
        reader = csv.DictReader(handle, delimiter=";" if ";" in header else ",")
        return reader.fieldnames or [], list(reader)


def export_campaign(path, campaign, delimiter):
    path = Path(path)
    if path.suffix.lower() != ".csv":
        raise ValueError("A campaign export must use a .csv filename.")
    headers = (*HEADERS, "Loss_dB", "Legacy_Delta_Gain_dB") if campaign.legacy else HEADERS
    rows = list(campaign.rows())
    if campaign.legacy:
        for row, original in zip(rows, campaign.legacy):
            row.update(Loss_dB=original["Loss_dB"], Legacy_Delta_Gain_dB=original["Delta_Gain_dB"])
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)
    path.with_suffix(".json").write_text(json.dumps(
        {"schema": 4, "csv_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
         "campaign": campaign.to_dict()}, indent=2, allow_nan=False,
    ), encoding="utf-8")


def export_dut(path, table, delimiter, digits):
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(("Frequency", "Unit", "ENR_dB"))
        writer.writerows((f"{p.frequency:.6f}".rstrip("0").rstrip("."), p.unit, f"{p.enr_db:.{digits}f}")
                         for p in table.points)


def import_campaign(path):
    headers, rows = read_csv(path)
    if {"Segment", "Loss_REF_dB", "Loss_DUT_dB"}.issubset(headers):
        sidecar = Path(path).with_suffix(".json")
        if sidecar.exists():
            contents = json.loads(sidecar.read_text(encoding="utf-8"))
            if contents.get("schema") != 4:
                raise ValueError("Unsupported campaign JSON schema.")
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != contents.get("csv_sha256"):
                raise ValueError("The campaign CSV has changed or does not match the associated JSON.")
            campaign = Campaign.from_dict(contents["campaign"])
            if [hz(r["Frequency"], r["Unit"]) for r in rows] != [p.rf_hz for p in campaign.points]:
                raise ValueError("The campaign CSV and JSON frequency grids do not match.")
            if any("SIMULATED" in (r["Status"] or "") for r in rows) and not campaign.settings.simulated:
                raise ValueError("The campaign CSV and JSON simulation flags do not match.")
            return campaign
        raise ValueError("This V4 campaign needs its accompanying JSON (metadata and raw readings).")
    return Campaign.from_legacy(CalibrationCSVService.load_table(path))


def acquire(driver, plan, phase, counts, cancel, on_result):
    if cancel.is_set():
        return False
    driver.configure_measurement(plan.receiver)
    for index, (point, count) in enumerate(zip(plan.points, counts)):
        if cancel.is_set():
            return False
        if count == plan.settings.repeats:
            continue
        try:
            driver.configure_measurement_frequency(point)
            if cancel.wait(plan.settings.settle_ms / 1000):
                return False
            for _ in range(count, plan.settings.repeats):
                gain, nf = driver.read_gain_nf(point, cancel)
                if cancel.is_set():
                    return False
                if not all(math.isfinite(v) for v in (gain, nf)):
                    raise ValueError("Non-finite gain or NF.")
                sample = Reading(gain, nf, status_byte=getattr(driver, "last_status", None))
                LOG.info("%s %s RF=%s IF=%s LO=%s reading=%s", plan.settings.segment, phase,
                         point.rf_hz, point.if_hz, point.lo_hz, sample)
                on_result(index, sample, "")
        except (InstrumentNotCalibrated, InstrumentStatusError, TransportError, MeasurementTimeout, ValueError) as exc:
            fatal = isinstance(exc, (InstrumentNotCalibrated, InstrumentStatusError, TransportError))
            if cancel.is_set() and not fatal:
                return False
            status = getattr(driver, "last_status", None)
            detail = f"{exc}" + (f" | status byte {status} (0x{status:02X})" if status is not None else "")
            LOG.warning("%s %s RF=%s FI=%s: %s", plan.settings.segment, phase, point.rf_hz, point.if_hz, detail)
            on_result(index, None, detail)
            if fatal:
                where = f"{phase} at RF {point.rf_hz / MHZ:g} MHz"
                if point.lo_hz is not None:
                    where += f" (IF {point.if_hz / MHZ:g} MHz)"
                raise type(exc)(f"{where}: {detail}") from exc
    return not cancel.is_set()

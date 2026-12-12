from __future__ import annotations

import logging
import math
import time
from dataclasses import asdict, dataclass
from threading import Event
from typing import Any

from core.calibration import SweptIFSettings
from core.measurement import MHZ, SMOOTHING_FACTORS, MeasurementConfig, MeasurementPoint
from core.models import ENRTable
from instrument.exceptions import (
    InstrumentNotCalibrated, InstrumentProtocolNotImplementedError, InstrumentStatusError,
    MeasurementTimeout, TransportError,
)
from instrument.prologix_transport import PrologixEthernetTransport


@dataclass(slots=True)
class ConnectionStatus:
    prologix_version: str
    serial_poll: str
    device_type: str


@dataclass(slots=True)
class VerificationPoint:
    frequency_mhz: int
    expected_enr_db: float
    measured_enr_db: float
    delta_db: float
    within_tolerance: bool


class HP8970BaseDriver:
    device_type = "HP8970"

    def __init__(self, transport: PrologixEthernetTransport, point_timeout_ms: int = 5000) -> None:
        self.transport = transport
        self.point_timeout_ms = point_timeout_ms
        self.smoothing = 1
        self.last_status: int | None = None
        self.enr_campaign = False
        self.logger = logging.getLogger(self.__class__.__name__)

    def identify(self) -> dict[str, Any]:
        return self.read_status()

    def test_connection(self) -> ConnectionStatus:
        self.logger.info("Testing connection for %s", self.device_type)
        version = self.transport.query("++ver")
        serial_poll = self.transport.query("++spoll")
        return ConnectionStatus(
            prologix_version=version,
            serial_poll=serial_poll,
            device_type=self.device_type,
        )

    def read_status(self) -> dict[str, Any]:
        status = self.test_connection()
        return {
            "device_type": status.device_type,
            "prologix_version": status.prologix_version,
            "serial_poll": status.serial_poll,
        }

    def upload_enr_table(self, enr_table: ENRTable, slot: int | None = None) -> None:
        raise NotImplementedError

    def verify_enr_table(
        self,
        enr_table: ENRTable,
        slot: int | None = None,
        tolerance_db: float = 0.1,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def configure_direct_mode(self) -> None:
        self.transport.write("E0")

    def configure_fixed_lo_mode(self, lo_hz: int, sideband: str) -> None:
        self.select_variable_if_fixed_lo_mode()
        self.transport.write(f"LF{lo_hz / MHZ:g}MZ")
        self.transport.write({"USB": "B2", "LSB": "B1"}[sideband])

    def configure_mode(self, config: MeasurementConfig) -> None:
        if config.mode == "Direct":
            self.configure_direct_mode()
        else:
            self.configure_fixed_lo_mode(config.lo_hz, config.sideband)

    def configure_measurement(self, config: MeasurementConfig) -> None:
        self.transport.write("W0T1")
        self.configure_mode(config)
        self.set_smoothing(config.smoothing)
        self.transport.write("N0H1M2Q1")

    def set_smoothing(self, factor: int) -> None:
        try:
            code = SMOOTHING_FACTORS.index(factor)
        except ValueError as exc:
            raise ValueError("Smoothing must be a power of two from 1 to 512.") from exc
        self.transport.write(f"V1F{code}")
        self.smoothing = factor
        self.logger.info("%s arithmetic smoothing: %s", self.device_type, factor)

    def configure_measurement_frequency(self, point: MeasurementPoint) -> None:
        self.logger.info("Requested RF=%s Hz IF=%s Hz LO=%s Hz", point.rf_hz, point.if_hz, point.lo_hz)
        self.transport.write(f"FR{point.if_hz / MHZ:g}MZ")

    def read_gain_nf(self, point: MeasurementPoint, cancel: Event) -> tuple[float, float]:
        # Clear the status from the preceding point before requesting a fresh reading.
        self.last_status = None
        status = int(self.transport.query("++spoll"))
        self.last_status = status
        if status & 4:
            raise ValueError("HP8970 rejected the measurement configuration.")
        if cancel.is_set():
            raise ValueError("Measurement stopped.")
        if self.enr_campaign and status & 32:
            self._inspect_pretrigger_status(status, point)
        if cancel.is_set():
            raise ValueError("Measurement stopped.")
        self.transport.write("T2")
        deadline = time.monotonic() + self._point_timeout_seconds()
        while not cancel.is_set() and time.monotonic() < deadline:
            status = int(self.transport.query("++spoll"))
            self.last_status = status
            if status & 4:
                raise ValueError("HP8970 reported an HP-IB command error.")
            if status & 1:
                response = self.transport.read_instrument()
                if self.enr_campaign and status & 32:
                    self._check_measurement_error(response)
                    raise self._unidentified_status_error(status)
                return self._parse_measurement(response, point)
            if self.enr_campaign and status & 32:
                raise self._unidentified_status_error(status)
            cancel.wait(0.05)
        if cancel.is_set():
            raise ValueError("Measurement stopped.")
        raise MeasurementTimeout("HP8970 data-ready timeout.")

    def _inspect_pretrigger_status(self, status: int, point: MeasurementPoint) -> None:
        # A pre-trigger SRQ can be left by continuous measurement during the source swap.
        # Never use that frame as a sample; check it for fatal calibration errors.
        self.logger.warning("%s before T2 at RF %.6f MHz: status byte %d (0x%02X)",
                            self.device_type, point.rf_hz / MHZ, status, status)
        if status & 1:
            response = self.transport.read_instrument()
            self._check_measurement_error(response, calibration_only=True)

    def _unidentified_status_error(self, status: int) -> InstrumentStatusError:
        return InstrumentStatusError(
            f"{self.device_type} flagged an instrument error after T2 "
            f"(status {status}, 0x{status:02X}). No E-code was available."
        )

    def _check_measurement_error(self, response: str, calibration_only: bool = False) -> None:
        fields = response.split(",")
        if len(fields) not in (1, 3):
            return
        try:
            encoded = float(fields[-1])
        except ValueError:
            return
        if 90_000 * MHZ < encoded <= 90_999 * MHZ and encoded % MHZ == 0:
            code = int(encoded / MHZ) - 90000
            self.logger.warning("%s reported E%02d (status byte %s)", self.device_type, code, self.last_status)
            if not calibration_only or code in (20, 27):
                self._raise_instrument_code(code)

    def _point_timeout_seconds(self) -> float:
        configured = self.point_timeout_ms / 1000
        if self.smoothing <= 1:
            return configured
        # A T2 trigger returns data only after the instrument has averaged all samples.
        return max(configured, 1 + 0.4 * self.smoothing)

    def _parse_measurement(self, response: str, point: MeasurementPoint) -> tuple[float, float]:
        if self.enr_campaign:
            self._check_measurement_error(response)
        try:
            frequency, gain, nf = map(float, response.split(","))
        except ValueError as exc:
            raise ValueError(f"Unexpected HP8970 H1 response: {response!r}") from exc
        if not all(math.isfinite(value) for value in (frequency, gain, nf)):
            raise ValueError("Non-finite HP8970 reading.")
        if 90_000 * MHZ < nf <= 90_999 * MHZ and nf % MHZ == 0:
            self._raise_instrument_code(int(nf / MHZ) - 90000)
        if abs(gain) >= 1e5 or abs(nf) >= 1e5:
            raise ValueError("HP8970 corrected Gain/NF is unavailable.")
        self.logger.info("HP8970 readback input=%s Hz; gain=%s dB; NF=%s dB", frequency, gain, nf)
        if frequency != point.if_hz:
            raise ValueError(f"HP8970 returned {frequency / MHZ:g} MHz; expected {point.if_hz / MHZ:g} MHz.")
        return gain, nf

    def _raise_instrument_code(self, code: int) -> None:
        if code == 20:
            raise InstrumentNotCalibrated(
                "HP8970 E20: no receiver calibration for corrected Gain/NF. "
                "Connect the noise source directly to the HP8970 and run Calibrate."
            )
        if self.enr_campaign and code == 27:
            raise InstrumentStatusError("HP8970 E27: receiver calibration warning. Check the calibration setup.")
        raise ValueError(f"HP8970 error E{code:02d}")

    def prepare_receiver_calibration(self, config: MeasurementConfig, smoothing: int) -> None:
        # Leave corrected measurement before selecting the calibration mode.
        self.transport.write("W0M1T0")
        self.configure_mode(config)
        self.transport.write(
            f"FA{config.start_hz / MHZ:g}MZFB{config.stop_hz / MHZ:g}MZSS{config.step_hz / MHZ:g}MZ"
        )
        self.set_smoothing(smoothing)

    def calibrate_receiver(self, config: MeasurementConfig, smoothing: int, cancel: Event) -> bool:
        if cancel.is_set():
            return False
        try:
            self.prepare_receiver_calibration(config, smoothing)
            self.transport.write("Q2Q3Q6")
            status = int(self.transport.query("++spoll"))
            self.last_status = status
            if status & 4:
                raise ValueError("HP8970 rejected the receiver calibration settings.")
            if cancel.is_set():
                return False
            self.transport.write("CA")
            # The receiver calibrates each frequency at three input gain settings.
            points = (config.stop_hz - config.start_hz) // config.step_hz + 1
            deadline = time.monotonic() + 60 + 3 * points * (1 + 0.4 * smoothing)
            while not cancel.is_set() and time.monotonic() < deadline:
                status = int(self.transport.query("++spoll"))
                self.last_status = status
                if status & (4 | 32):
                    raise ValueError(self._calibration_error(status, config, smoothing))
                if status & 2:
                    self.logger.info("%s calibration complete (status byte %s, smoothing %s)", self.device_type, status, smoothing)
                    return True
                cancel.wait(0.5)
            if cancel.is_set():
                return False
            raise MeasurementTimeout("HP8970 calibration completion timeout.")
        finally:
            if self.transport.connected:
                self.transport.write("W0T0")
                self.configure_mode(config)
                self.set_smoothing(config.smoothing)
                self.transport.write("++loc")

    def _calibration_error(self, status: int, config: MeasurementConfig, smoothing: int) -> str:
        flags = []
        if status & 32:
            flags.append("instrument error")
        if status & 4:
            flags.append("HP-IB command error")
        if status & 2:
            flags.append("completion with error")
        if status & 64:
            flags.append("service request")
        input_range = f"{config.start_hz / MHZ:g} to {config.stop_hz / MHZ:g} MHz"
        mode = config.mode
        if mode == "Downconverter":
            mode += f" {config.sideband}, LO {config.lo_hz / MHZ:g} MHz"
        message = (
            f"{self.device_type} calibration error: GPIB status byte {status} / 0x{status:02X} "
            f"({', '.join(flags)}).\n"
            f"{mode}; physical input {input_range}; smoothing {smoothing}.\n"
            "Calibration not accepted. The status byte does not contain an E-code. "
            "A serial poll can clear a volatile error from the front panel."
        )
        if status & 32:
            message += "\nCheck the noise source RF and drive connections and the active ENR table before retrying."
        return message

    def finish_measurement(self) -> None:
        self.transport.write("W0T0")
        self.transport.write("++loc")

    def select_fixed_if_variable_lo_mode(self) -> None:
        self.logger.info("Selecting HP8970 Special Function 1.3 fixed IF / variable LO mode (E3).")
        self.transport.write("E3")

    def select_variable_if_fixed_lo_mode(self) -> None:
        self.logger.info("Selecting HP8970 Special Function 1.4 variable IF / fixed LO mode (E4).")
        self.transport.write("E4")

    def set_if_frequency_mhz(self, if_mhz: float, append_enter: bool = True) -> None:
        self.logger.info("Setting HP8970 fixed IF frequency to %.6f MHz.", if_mhz)
        self.transport.write(_append_hp8970_enter(f"IF{_format_number(if_mhz)}MZ", append_enter))

    def set_lo_frequency_mhz(self, lo_mhz: float, append_enter: bool = True) -> None:
        self.logger.info("Setting HP8970 LO frequency to %.6f MHz.", lo_mhz)
        self.transport.write(_append_hp8970_enter(f"LF{_format_number(lo_mhz)}MZ", append_enter))

    def configure_swept_if(self, frf_mhz: float, settings: SweptIFSettings) -> float:
        if settings.if_frequency_mhz <= 0:
            raise ValueError("IF frequency must be strictly positive.")
        flo_mhz = frf_mhz - settings.if_frequency_mhz
        if flo_mhz <= 0:
            raise ValueError("Computed LO frequency must be strictly positive.")

        self.logger.info(
            "Configuring HP8970 swept IF: Frf=%.6f MHz Fif=%.6f MHz Flo=%.6f MHz mode=%s",
            frf_mhz,
            settings.if_frequency_mhz,
            flo_mhz,
            settings.mode,
        )
        if settings.mode == "variable_if_fixed_lo":
            self.select_variable_if_fixed_lo_mode()
        else:
            self.select_fixed_if_variable_lo_mode()
        self.set_if_frequency_mhz(settings.if_frequency_mhz, settings.append_enter)
        self.set_lo_frequency_mhz(flo_mhz, settings.append_enter)
        return flo_mhz

    def measure_insertion_gain(self, frequency_hz: float | None = None) -> float:
        self.logger.info(
            "Insertion Gain measurement requested at %s Hz, but the HP8970 command sequence is not confirmed.",
            frequency_hz,
        )
        raise InstrumentProtocolNotImplementedError(
            "HP8970 Insertion Gain measurement sequence is not confirmed yet. "
            "Complete measure_insertion_gain() with validated instrument commands."
        )


class HP8970ADriver(HP8970BaseDriver):
    device_type = "HP8970A"
    VERIFY_SETTLE_DELAY_S = 2.5
    VERIFY_FIRST_POINT_DELAY_S = 2.5
    VERIFY_SOCKET_TIMEOUT_MS = 5000

    def upload_enr_table(self, enr_table: ENRTable, slot: int | None = None) -> None:
        self._validate_table(enr_table)
        command = self._build_upload_command(enr_table)
        # Sequence inferred from the historical hp8970 utility for HP8970A ENR loading:
        # "PRNR" + repeated "<freq MHz>EN<enr>EN", then a final lower-frequency "10EN".
        self.logger.info(
            "Uploading HP8970A ENR table with %s points using inferred legacy command sequence.",
            len(enr_table.points),
        )
        self.transport.write(command)
        if len(enr_table.points) < 27:
            self.transport.write("10EN")
        self.transport.write("FR")
        self.logger.info("HP8970A ENR upload sent; readback required.")

    def verify_enr_table(
        self,
        enr_table: ENRTable,
        slot: int | None = None,
        tolerance_db: float = 0.005,
    ) -> dict[str, Any]:
        self._validate_table(enr_table)
        self.logger.info(
            "Verifying HP8970A ENR table by reading back %s points.",
            len(enr_table.points),
        )
        original_timeout_ms = self.transport.timeout_ms
        # Prologix caps the GPIB read timeout at 3 s. Leave independent TCP headroom
        # for the controller to finish processing the pending instrument command.
        verify_timeout_ms = max(original_timeout_ms, self.VERIFY_SOCKET_TIMEOUT_MS)
        verification_points: list[VerificationPoint] = []
        error = ""
        retryable = False
        location = "verification setup"
        try:
            if verify_timeout_ms != original_timeout_ms:
                self.transport.set_timeout(verify_timeout_ms)
            self.transport.write("PRH1E1S0")
            time.sleep(self.VERIFY_SETTLE_DELAY_S)
            for index, point in enumerate(enr_table.points):
                frequency_mhz = self._frequency_to_mhz(point.frequency, point.unit)
                location = f"{frequency_mhz} MHz"
                command = f"FR{frequency_mhz}MZSE"
                if index == 0:
                    # Let initial tuning start before the adapter starts its GPIB read timer.
                    self.transport.write(command)
                    time.sleep(self.VERIFY_FIRST_POINT_DELAY_S)
                    response = self.transport.read_instrument()
                else:
                    response = self.transport.query(command)
                measured_enr = self._parse_enr_readback_response(response)
                expected = float(f"{point.enr_db:.2f}")
                delta_db = round(measured_enr - expected, 6)
                verification_points.append(
                    VerificationPoint(
                        frequency_mhz=frequency_mhz,
                        expected_enr_db=expected,
                        measured_enr_db=measured_enr,
                        delta_db=delta_db,
                        within_tolerance=abs(delta_db) <= tolerance_db,
                    )
                )
        except (TransportError, ValueError) as exc:
            error = f"{location}: {exc}"
            retryable = isinstance(exc, TransportError)
            self.logger.warning("ENR readback interrupted at %s", error, exc_info=True)
        finally:
            try:
                if self.transport.connected:
                    self.transport.write("FR")
                    self.transport.write("++loc")
            except TransportError as exc:
                error = error or f"Leaving ENR readback: {exc}"
            finally:
                try:
                    self.transport.set_timeout(original_timeout_ms)
                except TransportError as exc:
                    error = error or f"Restoring Prologix timeout: {exc}"

        rows = [asdict(point) for point in verification_points]
        mismatches = [row for row in rows if not row["within_tolerance"]]
        return {
            "expected_points": len(enr_table.points),
            "verified_points": len(rows),
            "tolerance_db": tolerance_db,
            "matches": len(rows) - len(mismatches),
            "mismatches": mismatches,
            "points": rows,
            "error": error,
            "retryable": retryable,
        }

    @staticmethod
    def _parse_enr_readback_response(response: str) -> float:
        try:
            enr, gain_display, nf_display = map(float, response.split(","))
            # SE shows ENR in the left field and blanks the gain display.
            if -6 <= enr <= 17 and gain_display == 90_000 * MHZ and math.isfinite(nf_display):
                return enr
        except ValueError:
            pass
        raise ValueError(f"Unexpected HP8970A ENR readback: {response!r}")

    @staticmethod
    def _validate_table(enr_table: ENRTable) -> None:
        validation = enr_table.validate()
        if not validation.is_valid:
            summary = "; ".join(issue.message for issue in validation.issues)
            raise ValueError(f"Cannot upload invalid ENR table: {summary}")

        if len(enr_table.points) > 27:
            raise ValueError("HP8970A can store at most 27 ENR points.")
        previous = 0
        for point in enr_table.points:
            frequency_mhz = HP8970ADriver._frequency_to_mhz(point.frequency, point.unit)
            if not 10 <= frequency_mhz <= 60000:
                raise ValueError(
                    "HP8970A ENR upload requires frequencies between 10 and 60000 MHz."
                )
            if not -6 <= point.enr_db <= 17:
                raise ValueError(
                    "HP8970A ENR upload requires ENR values between -6 dB and +17 dB."
                )
            if frequency_mhz <= previous:
                raise ValueError("ENR frequencies must be distinct after rounding to MHz.")
            previous = frequency_mhz

    @staticmethod
    def _frequency_to_mhz(frequency: float, unit: str) -> int:
        unit_scale = {
            "Hz": 1.0 / 1_000_000.0,
            "kHz": 1.0 / 1_000.0,
            "MHz": 1.0,
            "GHz": 1_000.0,
        }
        return int(round(frequency * unit_scale[unit]))

    @classmethod
    def _build_upload_command(cls, enr_table: ENRTable) -> str:
        parts = ["PRNR"]
        for point in enr_table.points:
            frequency_mhz = cls._frequency_to_mhz(point.frequency, point.unit)
            parts.append(f"{frequency_mhz}EN{point.enr_db:.2f}EN")
        return "".join(parts)


class HP8970BDriver(HP8970BaseDriver):
    device_type = "HP8970B"

    def upload_enr_table(self, enr_table: ENRTable, slot: int | None = None) -> None:
        self._validate_table(enr_table)
        if slot not in {1, 2, 3, 4}:
            raise ValueError("HP8970B requires an ENR slot between 1 and 4.")
        self.logger.info(
            "Upload requested for HP8970B slot=%s with %s ENR points. Protocol implementation pending.",
            slot,
            len(enr_table.points),
        )
        raise InstrumentProtocolNotImplementedError(
            "HP8970B ENR upload sequence is not confirmed yet. "
            "Complete this driver with validated instrument commands."
        )

    def verify_enr_table(
        self,
        enr_table: ENRTable,
        slot: int | None = None,
        tolerance_db: float = 0.1,
    ) -> dict[str, Any]:
        raise InstrumentProtocolNotImplementedError(
            "HP8970B ENR verification sequence is not confirmed yet."
        )

    @staticmethod
    def _validate_table(enr_table: ENRTable) -> None:
        validation = enr_table.validate()
        if not validation.is_valid:
            summary = "; ".join(issue.message for issue in validation.issues)
            raise ValueError(f"Cannot upload invalid ENR table: {summary}")


def _format_number(value: float) -> str:
    return f"{value:.9f}".rstrip("0").rstrip(".")


def _append_hp8970_enter(command: str, append_enter: bool) -> str:
    return f"{command}EN" if append_enter else command

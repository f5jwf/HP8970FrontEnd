from __future__ import annotations

import logging
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot

from config.settings_service import AppSettings
from core.measurement import MeasurementService
from instrument.drivers import HP8970ADriver, HP8970BDriver
from instrument.exceptions import TransportError
from instrument.prologix_transport import PrologixEthernetTransport
from instrument.simulator import SimulatedHP8970


class CommunicationWorker(QObject):
    finished = Signal(str, object)
    failed = Signal(str, str)
    connection = Signal(bool)
    sweep_started = Signal(int)
    point = Signal(object, int)
    operation_status = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.transport = PrologixEthernetTransport()
        self.endpoint = None
        self.logger = logging.getLogger(__name__)

    @Slot(str, object, object, object)
    def execute(self, action: str, settings: AppSettings, payload, cancel: Event) -> None:
        try:
            result = self._execute(action, settings, payload, cancel)
        except Exception as exc:
            self.logger.exception("Operation failed: %s", action)
            self.connection.emit(self.transport.connected)
            self.failed.emit(action, str(exc))
        else:
            self.connection.emit(self.transport.connected)
            self.finished.emit(action, result)

    def _connect(self, settings: AppSettings) -> None:
        endpoint = (settings.prologix_ip, settings.prologix_port)
        if self.transport.connected and endpoint != self.endpoint:
            self.transport.disconnect()
        address = settings.gpib_address
        timeout = settings.read_timeout_ms
        if not self.transport.connected:
            self.transport.gpib_address = address
            self.transport.timeout_ms = timeout
            self.transport.connect(*endpoint)
            self.endpoint = endpoint
        if self.transport.gpib_address != address:
            self.transport.set_gpib_address(address)
        if self.transport.timeout_ms != timeout:
            self.transport.set_timeout(timeout)
        self.connection.emit(True)

    def _execute(self, action: str, settings: AppSettings, payload, cancel: Event):
        self.logger.info("Operation: %s with %s", action, settings.device_type)
        if action == "Disconnect":
            self.transport.disconnect()
            return "Disconnected"
        if action == "Sweep":
            config, auto, simulated = payload
            points = config.validate(settings.device_type, simulated)
            if simulated:
                return MeasurementService().run(
                    SimulatedHP8970(), config, points, auto, cancel,
                    self.sweep_started.emit, self.point.emit,
                )
        if action == "Test Both":
            results = {}
            for test in ("Test Prologix", "Test HP8970"):
                try:
                    results[test] = self._execute(test, settings, None, cancel)
                except (RuntimeError, ValueError) as exc:
                    self.logger.warning("%s failed: %s", test, exc)
                    results[test] = f"Error: {exc}"
            return "\n".join(f"{test}: {result}" for test, result in results.items())
        self._connect(settings)
        driver_class = HP8970BDriver if settings.device_type == "HP8970B" else HP8970ADriver
        driver = driver_class(self.transport, settings.point_timeout_ms)
        if action == "Connect":
            return "Prologix connected"
        if action == "Test HP8970":
            status = driver.test_connection()
            if not status.prologix_version or not (0 <= int(status.serial_poll) <= 255):
                raise ValueError("Invalid response to HP8970 serial poll.")
            return f"{status.device_type} | {status.prologix_version} | Serial poll {status.serial_poll}"
        if action == "Test Prologix":
            version = self.transport.query("++ver")
            if not version:
                raise ValueError("Empty Prologix response.")
            return version
        if action in {"Upload ENR", "Verify ENR"}:
            table, slot = payload
            if action == "Upload ENR":
                driver.upload_enr_table(table, slot)
            self.operation_status.emit(f"Reading ENR back from {settings.device_type} ({len(table.points)} points)...")
            result = driver.verify_enr_table(table, slot)
            if result["retryable"] and not cancel.is_set():
                self.operation_status.emit("ENR readback interrupted. Reconnecting and retrying once...")
                try:
                    self._connect(settings)
                except TransportError as exc:
                    result["error"] += f" Reconnection failed: {exc}"
                else:
                    retry = driver.verify_enr_table(table, slot)
                    if retry["verified_points"] >= result["verified_points"]:
                        result = retry
            return result
        if action == "Calibrate receiver":
            config, smoothing = payload
            return driver.calibrate_receiver(config, smoothing, cancel)
        if action == "Sweep":
            try:
                return MeasurementService().run(
                    driver, config, points, auto, cancel, self.sweep_started.emit, self.point.emit,
                )
            finally:
                if self.transport.connected:
                    driver.finish_measurement()
        raise ValueError(f"Unknown operation: {action}")

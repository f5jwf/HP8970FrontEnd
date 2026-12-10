import math
from threading import Event

from core.measurement import MHZ, MeasurementConfig, MeasurementPoint


class SimulatedHP8970:
    def configure_measurement(self, config: MeasurementConfig) -> None:
        self.config = config

    def configure_measurement_frequency(self, point: MeasurementPoint) -> None:
        self.point = point

    def read_gain_nf(self, point: MeasurementPoint, cancel: Event) -> tuple[float, float]:
        cancel.wait(0.06)
        phase = point.rf_hz / MHZ / 37
        return 24 + 1.75 * math.sin(phase), 0.9 + 0.18 * math.cos(phase * 1.4)

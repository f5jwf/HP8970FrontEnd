class TransportError(RuntimeError):
    pass


class InstrumentProtocolNotImplementedError(RuntimeError):
    pass


class MeasurementTimeout(TimeoutError):
    pass


class InstrumentNotCalibrated(RuntimeError):
    pass


class InstrumentStatusError(RuntimeError):
    pass

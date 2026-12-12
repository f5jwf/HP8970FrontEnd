from dataclasses import dataclass
from math import expm1, isfinite, log


@dataclass(frozen=True)
class NFUncertainty:
    enabled: bool = False
    rl_ns: float = 20.0
    rl_dut: float = 20.0

    def __post_init__(self):
        if not all(isfinite(rl) and rl >= 0 for rl in (self.rl_ns, self.rl_dut)):
            raise ValueError("Return losses must be finite and at least 0 dB.")
        if self.rl_ns + self.rl_dut == 0:
            raise ValueError("Two 0 dB return losses give no finite mismatch bound.")

    @property
    def mismatch_db(self) -> float:
        # Worst-case symmetric allowance for unknown reflection phase (Keysight AN 57-2).
        exponent = -(self.rl_ns + self.rl_dut) * (log(10) / 20)
        return -20 * log(-expm1(exponent)) / log(10)

    def allowance(self, nf_db: float | None) -> float | None:
        if self.enabled and nf_db is not None and isfinite(nf_db):
            return self.mismatch_db
        return None

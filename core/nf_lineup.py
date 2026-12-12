from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import exp, expm1, fsum, log, log1p


DB_TO_NEPER = log(10) / 10


@dataclass(frozen=True)
class Stage:
    gain_db: float
    nf_db: float

    @classmethod
    def attenuator(cls, loss_db: float) -> Stage:
        # A matched passive attenuator at the 290 K reference temperature.
        return cls(-loss_db, loss_db)


def cascade(stages: Iterable[Stage]) -> Stage:
    gain_db = 0.0
    excess = []
    for stage in stages:
        excess.append(expm1(stage.nf_db * DB_TO_NEPER) * exp(-gain_db * DB_TO_NEPER))
        gain_db += stage.gain_db
    return Stage(gain_db, log1p(fsum(excess)) / DB_TO_NEPER)

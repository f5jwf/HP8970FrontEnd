import pytest

from core.nf_lineup import Stage, cascade


def test_attenuator_position_changes_nf_but_not_gain():
    amplifier = Stage(20, 1)
    pad = Stage.attenuator(3)
    before = cascade([pad, amplifier])
    after = cascade([amplifier, pad])
    assert before.gain_db == after.gain_db == 17
    assert before.nf_db == pytest.approx(4)
    assert after.nf_db == pytest.approx(1.0342, abs=0.0001)


def test_cascaded_attenuators_and_bypass():
    result = cascade([Stage.attenuator(3), Stage(0, 0), Stage.attenuator(7)])
    assert result.gain_db == -10
    assert result.nf_db == pytest.approx(10)
    assert cascade([]) == Stage(0, 0)

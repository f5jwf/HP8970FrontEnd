import os
from dataclasses import replace
from datetime import datetime, timezone

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFileDialog

from config.settings_service import AppSettings
from core.measurement import MHZ, MeasurementPoint
from core.measurement_memory import HEADER, MeasurementMemory
from core.nf_uncertainty import NFUncertainty
from ui.measurement_widget import NFGainWidget


def point(mhz, gain=12.345, nf=1.234):
    return MeasurementPoint(mhz * MHZ, mhz * MHZ, gain_db=gain, nf_db=nf, status="OK",
                            timestamp=datetime(2026, 12, 12, tzinfo=timezone.utc), sweep=1)


def test_results_round_trip_preserves_numeric_samples_and_gaps(tmp_path):
    path = tmp_path / "memory.txt"
    memory = MeasurementMemory((point(100), point(101, None, None), point(102)), True, "REF")
    memory.save(path)
    assert path.read_text().startswith("RF_Hz\tIF_Hz")
    assert MeasurementMemory.load(path) == memory


@pytest.mark.parametrize("line", [
    "100000000\t100000000\t\tNaN\t1.2\tOK\t\t1\t0\t",
    "100000000\t100000000\t\t1.2",
    "100000000\t100000000\t\t\t\tPending\t\t1\t0\t",
])
def test_invalid_results_are_rejected(tmp_path, line):
    path = tmp_path / "invalid.txt"
    path.write_text("\t".join(HEADER) + "\n" + line + "\n")
    with pytest.raises(ValueError):
        MeasurementMemory.load(path)


def test_uncertainty_is_a_db_mismatch_bound_about_nf():
    model = NFUncertainty(True, 20, 20)
    assert model.allowance(0.7) == pytest.approx(0.087296, abs=1e-6)
    assert model.allowance(4.0) == model.allowance(0.7)
    assert NFUncertainty(True, 10, 10).mismatch_db > model.mismatch_db
    assert model.allowance(None) is None
    assert NFUncertainty().allowance(0.7) is None
    with pytest.raises(ValueError):
        NFUncertainty(True, 0, 0)


def test_nf_gain_memory_and_band_controls(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    view = NFGainWidget(AppSettings())
    view.show()
    view.simulation.setChecked(True)
    view.begin([point(100), point(101, None, None), point(102), point(103)])
    view.finish(False)
    path = tmp_path / "memory.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    view.save_memory_button.click()
    original = MeasurementMemory.load(path)
    assert original.simulated and len(original.points) == 4
    view.begin([point(200, nf=3), point(201, None, None), point(202, nf=4), point(203, nf=4.5)])
    view.load_memory_button.click()
    app.processEvents()
    assert view.results[0].rf_hz == 200 * MHZ and view.memory == original
    assert view.memory_display.isChecked() and view.result_tabs.isTabVisible(1)
    np.testing.assert_array_equal(view.plot.memory_nf.xData, [100, 101, 102, 103])
    assert view.plot.memory_nf.isVisible()
    view.memory_display.setChecked(False)
    assert not view.plot.memory_nf.isVisible() and not view.result_tabs.isTabVisible(1)
    view.memory_display.setChecked(True)
    view.set_uncertainty(NFUncertainty(True, 10, 10))
    assert not view.table.isColumnHidden(view.UNCERTAINTY_COLUMN)
    assert float(view.table.item(0, view.UNCERTAINTY_COLUMN).text()) == pytest.approx(0.915, abs=.001)
    assert view.table.item(1, view.UNCERTAINTY_COLUMN).text() == ""
    x, y = view.plot.nf_upper.getData()
    np.testing.assert_array_equal(x, [200, 201, 202, 203])
    np.testing.assert_allclose(y, [3.9151498, np.nan, 4.9151498, 5.4151498])
    assert view.plot.nf_band.isVisible() and not view.plot.nf_band.path().isEmpty()
    assert view.plot.nf_isolated.opts["x"].tolist() == [200]
    csv = tmp_path / "current.csv"
    view._export = lambda _extension, write: write(csv)
    view.save_csv()
    assert csv.read_text(encoding="utf-8-sig").splitlines()[1].endswith("Simulated #1")
    assert "NF +/-" not in csv.read_text(encoding="utf-8-sig")
    restored = NFGainWidget(AppSettings(measurement=view.persisted_config()))
    assert restored.memory == original and restored.memory_display.isChecked()
    assert restored.result_tabs.currentWidget() == restored.memory_table
    assert restored.uncertainty == view.uncertainty
    view.set_uncertainty(replace(view.uncertainty, enabled=False))
    assert not view.plot.nf_band.isVisible() and view.table.isColumnHidden(view.UNCERTAINTY_COLUMN)
    view.close()
    restored.close()

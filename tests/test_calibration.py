from pathlib import Path
import shutil
import uuid

from core.calibration import CalibrationCSVService, CalibrationService, CalibrationTable


def _make_test_dir() -> Path:
    base = Path("test_artifacts")
    target = base / f"case_{uuid.uuid4().hex}"
    target.mkdir(parents=True, exist_ok=False)
    return target


def test_default_calibration_frequencies() -> None:
    table = CalibrationTable.default()

    assert [point.frequency for point in table.points] == [10.0, *[float(value) for value in range(100, 1501, 100)]]
    assert all(point.unit == "MHz" for point in table.points)


def test_calibration_rejects_duplicate_frequencies() -> None:
    result = CalibrationTable.validate_rows(
        [
            {"Frequency": "10", "Unit": "MHz"},
            {"Frequency": "10000", "Unit": "kHz"},
        ]
    )

    assert not result.is_valid
    assert any("Duplicate" in issue.message for issue in result.issues)


def test_compute_enr_dut_with_loss() -> None:
    result = CalibrationService.compute_enr_dut(
        enr_ref_db=15.42,
        gain_ns_ref_db=0.12,
        gain_ns_dut_db=0.08,
        loss_db=0.10,
    )

    assert round(result, 6) == 15.28


def test_compute_table_skips_missing_values() -> None:
    table = CalibrationTable.from_rows(
        [{"Frequency": "10", "Unit": "MHz", "ENR_REF_dB": "15.42", "Gain_NS_REF_dB": "0.12"}]
    )

    CalibrationService().compute_table(table)

    assert table.points[0].enr_dut_db is None
    assert table.points[0].status == "Manquant"


def test_export_enr_dut_to_enr_table() -> None:
    table = CalibrationTable.from_rows(
        [
            {
                "Frequency": "10",
                "Unit": "MHz",
                "ENR_REF_dB": "15.42",
                "Gain_NS_REF_dB": "0.12",
                "Gain_NS_DUT_dB": "0.08",
                "Loss_dB": "0.10",
            }
        ]
    )
    service = CalibrationService()
    service.compute_table(table)

    enr_table = service.to_enr_table(table, round_digits=2)

    assert enr_table.points[0].frequency == 10.0
    assert enr_table.points[0].unit == "MHz"
    assert enr_table.points[0].enr_db == 15.28


def test_calibration_csv_roundtrip_with_loss() -> None:
    test_dir = _make_test_dir()
    csv_path = test_dir / "calibration.csv"
    table = CalibrationTable.from_rows(
        [
            {
                "Frequency": "10",
                "Unit": "MHz",
                "ENR_REF_dB": "15.42",
                "Gain_NS_REF_dB": "0.12",
                "Gain_NS_DUT_dB": "0.08",
                "Loss_dB": "0.10",
                "Delta_Gain_dB": "0.04",
                "ENR_DUT_dB": "15.28",
                "Status": "OK",
            }
        ]
    )

    try:
        CalibrationCSVService.save_table(csv_path, table)
        loaded = CalibrationCSVService.load_table(csv_path)

        assert loaded.points[0].loss_db == 0.10
        assert loaded.points[0].enr_dut_db == 15.28
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


def test_compute_lo_mhz() -> None:
    assert CalibrationService.compute_lo_mhz(1000.0, 21.4) == 978.6

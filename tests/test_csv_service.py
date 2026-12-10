from pathlib import Path
import shutil
import uuid

from core.csv_service import CSVService
from core.models import ENRPoint, ENRTable


def _make_test_dir() -> Path:
    base = Path("test_artifacts")
    target = base / f"case_{uuid.uuid4().hex}"
    target.mkdir(parents=True, exist_ok=False)
    return target


def test_csv_roundtrip() -> None:
    test_dir = _make_test_dir()
    table = ENRTable(
        points=[
            ENRPoint(frequency=10.0, unit="MHz", enr_db=15.42),
            ENRPoint(frequency=100.0, unit="MHz", enr_db=15.37),
        ]
    )
    csv_path = test_dir / "table.csv"

    try:
        CSVService.save_table(csv_path, table, delimiter=";")
        loaded = ENRTable.from_csv(csv_path)

        assert len(loaded.points) == 2
        assert loaded.points[0].frequency == 10.0
        assert loaded.points[1].enr_db == 15.37
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


def test_load_datasheet_style_enr_csv() -> None:
    test_dir = _make_test_dir()
    csv_path = test_dir / "datasheet_style.csv"
    csv_path.write_text(
        "\n".join(
            [
                "HP 346B,,,",
                "Freq.,ENR,,",
                "[GHz],[dB],,",
                "0.01,5.45,,",
                "0.10,5.56,,",
                "1.00,5.31,,",
                "2.00,5.20,,",
            ]
        ),
        encoding="utf-8",
    )

    try:
        loaded = ENRTable.from_csv(csv_path)

        assert len(loaded.points) == 4
        assert loaded.points[0].frequency == 0.01
        assert loaded.points[0].unit == "GHz"
        assert loaded.points[0].enr_db == 5.45
        assert loaded.points[3].frequency == 2.00
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)

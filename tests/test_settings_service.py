from pathlib import Path
import shutil
import uuid

from config.settings_service import AppSettings, SettingsService


def test_settings_persistence() -> None:
    test_dir = Path("test_artifacts") / f"case_{uuid.uuid4().hex}"
    test_dir.mkdir(parents=True, exist_ok=False)
    settings_path = test_dir / "settings.json"
    service = SettingsService(settings_path)
    expected = AppSettings(
        device_type="HP8970B",
        prologix_ip="10.0.0.55",
        prologix_port=1235,
        gpib_address=7,
        read_timeout_ms=2500,
        csv_delimiter=",",
        last_csv_path="C:/tmp/sample.csv",
        enr_slot_default=4,
        hp8566b_span_hz=0.0,
        hp8566b_attenuator_db=0.0,
        hp8566b_log_db_per_div=8.0,
        hp8970_append_enter_after_frequency=True,
    )

    try:
        service.save(expected)
        loaded = service.load()

        assert loaded == expected
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


def test_v2_migration_preserves_source_and_obsolete_fields(tmp_path):
    import json

    original = tmp_path / "v2.json"
    path = tmp_path / "config" / "app_settings.json"
    v2 = {"gpib_address": 8, "hp8566b_span_hz": 0, "another_setting": [3], "read_timeout_ms": 100}
    original.write_text(json.dumps(v2), encoding="utf-8")
    service = SettingsService(path, original)
    settings = service.load()
    assert settings.gpib_address == 8 and settings.read_timeout_ms == 100
    settings.measurement = {"mode": "Downconverter"}
    service.save(settings)
    assert json.loads(original.read_text()) == v2
    migrated = json.loads(path.read_text())
    assert all(migrated.get(key) == value for key, value in v2.items())
    assert SettingsService(path, original).load().measurement == settings.measurement

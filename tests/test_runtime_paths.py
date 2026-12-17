import sys
from pathlib import Path

from main import runtime_paths


def test_source_keeps_project_and_legacy_settings(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    root, legacy = runtime_paths()
    assert root == Path(__file__).resolve().parents[1]
    assert legacy == root.parent / "ENR_Loader" / "config" / "app_settings.json"


def test_installed_application_uses_user_data_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert runtime_paths() == (tmp_path / "F5JWF" / "HP8970 Frontend", None)

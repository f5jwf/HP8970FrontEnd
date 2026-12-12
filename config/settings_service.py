from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(slots=True)
class AppSettings:
    device_type: str = "HP8970A"
    prologix_ip: str = "192.168.1.120"
    prologix_port: int = 1234
    gpib_address: int = 10
    read_timeout_ms: int = 1000
    csv_delimiter: str = ";"
    last_csv_path: str = ""
    enr_slot_default: int = 1
    last_active_tab: str = "ENR Table"
    calibration_frequency_list: list[float] | None = None
    calibration_frequency_unit: str = "MHz"
    last_calibration_csv_path: str = ""
    enr_dut_round_digits: int = 2
    calibration_loss_db: float = 0.0
    calibration_settle_time_ms: int = 500
    hp8566b_gpib_address: int = 18
    hp8566b_span_hz: float = 1_000_000.0
    hp8566b_rbw_hz: float = 10_000.0
    hp8566b_vbw_hz: float = 10_000.0
    hp8566b_attenuator_db: float = 10.0
    hp8566b_reference_level_dbm: float = 0.0
    hp8566b_scale: str = "LOG"
    hp8566b_log_db_per_div: float = 10.0
    swept_if_enabled: bool = True
    swept_if_mode: str = "fixed_if_variable_lo"
    if_frequency_mhz: float = 21.4
    hp8970_append_enter_after_frequency: bool = True
    hp8566b_command_spacing: str = "compact"
    interface: str = "Prologix Ethernet"
    point_timeout_ms: int = 5000
    measurement: dict = field(default_factory=dict)
    graph: dict = field(default_factory=dict)
    window_geometry: str = ""
    receiver_calibration: dict = field(default_factory=dict)
    receiver_calibration_smoothing: int = 4
    calibration_rows: list[dict] | None = None
    enr_calibration: dict = field(default_factory=dict)
    nf_lineup: list[dict] = field(default_factory=list)
    nf_lineup_count: int = 4


class SettingsService:
    def __init__(self, path: str | Path, legacy_path: str | Path | None = None) -> None:
        self.path = Path(path)
        self.legacy_path = Path(legacy_path) if legacy_path else None
        self.extra: dict = {}

    def load(self) -> AppSettings:
        source = self.path if self.path.is_file() else self.legacy_path
        if source is None or not source.is_file():
            return AppSettings()
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Configuration JSON must contain an object.")
        defaults = asdict(AppSettings())
        self.extra = {key: value for key, value in data.items() if key not in defaults}
        defaults.update({key: value for key, value in data.items() if key in defaults})
        return AppSettings(**defaults)

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.path.with_suffix(".tmp")
        pending.write_text(
            json.dumps(self.extra | asdict(settings), indent=2, ensure_ascii=True),
            encoding="utf-8",
        )
        os.replace(pending, self.path)

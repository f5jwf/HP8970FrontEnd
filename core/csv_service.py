from __future__ import annotations

import csv
from pathlib import Path

from core.models import ENRTable


class CSVService:
    HEADERS = ["Frequency", "Unit", "ENR_dB"]

    @classmethod
    def load_rows(
        cls, path: str | Path, delimiter: str | None = None
    ) -> list[dict[str, str]]:
        file_path = Path(path)
        text = file_path.read_text(encoding="utf-8-sig")
        detected_delimiter = delimiter or cls._detect_delimiter(text)
        parsed_rows = cls._parse_rows(text, detected_delimiter)

        if parsed_rows is None:
            raise ValueError("CSV missing required columns: Frequency, Unit, ENR_dB")
        return parsed_rows

    @classmethod
    def save_table(cls, path: str | Path, table: ENRTable, delimiter: str = ";") -> None:
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)

        with file_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=cls.HEADERS, delimiter=delimiter)
            writer.writeheader()
            for row in table.to_rows():
                writer.writerow(row)

    @staticmethod
    def _detect_delimiter(text: str) -> str:
        sample = "\n".join(text.splitlines()[:5])
        for delimiter in (";", ","):
            if delimiter in sample:
                return delimiter
        return ";"

    @classmethod
    def _parse_rows(
        cls,
        text: str,
        delimiter: str,
    ) -> list[dict[str, str]] | None:
        canonical_rows = cls._parse_canonical_format(text, delimiter)
        if canonical_rows is not None:
            return canonical_rows
        return cls._parse_datasheet_format(text, delimiter)

    @classmethod
    def _parse_canonical_format(
        cls,
        text: str,
        delimiter: str,
    ) -> list[dict[str, str]] | None:
        reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
        if not reader.fieldnames:
            return None

        missing = [header for header in cls.HEADERS if header not in reader.fieldnames]
        if missing:
            return None

        rows: list[dict[str, str]] = []
        for row in reader:
            rows.append({header: str(row.get(header, "") or "").strip() for header in cls.HEADERS})
        return rows

    @classmethod
    def _parse_datasheet_format(
        cls,
        text: str,
        delimiter: str,
    ) -> list[dict[str, str]] | None:
        parsed_lines = list(csv.reader(text.splitlines(), delimiter=delimiter))
        header_index: int | None = None
        unit = "GHz"

        for index, row in enumerate(parsed_lines):
            normalized = [cell.strip() for cell in row]
            if len(normalized) >= 2 and normalized[0] == "Freq." and normalized[1] == "ENR":
                header_index = index
                break

        if header_index is None:
            return None

        if header_index + 1 < len(parsed_lines):
            unit_row = [cell.strip() for cell in parsed_lines[header_index + 1]]
            if len(unit_row) >= 2:
                unit_token = unit_row[0].strip("[]")
                unit_map = {
                    "Hz": "Hz",
                    "kHz": "kHz",
                    "MHz": "MHz",
                    "GHz": "GHz",
                }
                unit = unit_map.get(unit_token, "GHz")

        rows: list[dict[str, str]] = []
        for row in parsed_lines[header_index + 2 :]:
            normalized = [cell.strip() for cell in row]
            if not normalized or not any(normalized):
                continue
            frequency = normalized[0] if len(normalized) >= 1 else ""
            enr_db = normalized[1] if len(normalized) >= 2 else ""
            if not frequency and not enr_db:
                continue
            rows.append(
                {
                    "Frequency": frequency,
                    "Unit": unit,
                    "ENR_dB": enr_db,
                }
            )
        return rows

from core.models import ENRTable


def test_validate_accepts_sorted_table() -> None:
    rows = [
        {"Frequency": "10", "Unit": "MHz", "ENR_dB": "15.42"},
        {"Frequency": "100", "Unit": "MHz", "ENR_dB": "15.37"},
    ]

    result = ENRTable.validate_rows(rows)

    assert result.is_valid


def test_validate_rejects_non_numeric_frequency() -> None:
    rows = [{"Frequency": "abc", "Unit": "MHz", "ENR_dB": "15.42"}]

    result = ENRTable.validate_rows(rows)

    assert not result.is_valid
    assert any(issue.column == "Frequency" for issue in result.issues)


def test_validate_rejects_unsorted_table() -> None:
    rows = [
        {"Frequency": "100", "Unit": "MHz", "ENR_dB": "15.42"},
        {"Frequency": "10", "Unit": "MHz", "ENR_dB": "15.37"},
    ]

    result = ENRTable.validate_rows(rows)

    assert not result.is_valid
    assert any("increasing" in issue.message for issue in result.issues)

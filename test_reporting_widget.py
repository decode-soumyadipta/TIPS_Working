from pathlib import Path

from core.reporting import resolve_report_path


def test_report_path_never_overwrites_existing_pdf(tmp_path: Path):
    first = tmp_path / "map_report.pdf"
    first.write_bytes(b"existing")

    result = resolve_report_path(str(tmp_path))

    assert result == str(tmp_path / "map_report_1.pdf")
    assert first.read_bytes() == b"existing"
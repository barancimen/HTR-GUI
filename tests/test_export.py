import os

import pytest

from htr import export, library, services


@pytest.fixture
def text_page(folders, database, scans):
    library.scan(scans)
    page = database.one_row("SELECT id FROM pages WHERE source_file = 'book.pdf'")["id"]
    services.add_version(page, "first", "manual")
    return page


def test_export_replaces_the_file(folders, text_page):
    assert export.export(None)["written"] == ["book.pdf.md"]
    path = folders["export"] / "book.pdf.md"
    assert "first" in path.read_text()
    services.add_version(text_page, "second", "manual")
    export.export(None)
    assert "second" in path.read_text()
    assert os.listdir(folders["export"]) == ["book.pdf.md"]
    other = folders["export"] / "usual"
    other.write_text("")
    assert path.stat().st_mode == other.stat().st_mode


def test_failed_export_keeps_the_old_file(folders, text_page, monkeypatch):
    export.export(None)
    path = folders["export"] / "book.pdf.md"
    services.add_version(text_page, "second", "manual")

    def disk_full(self, text, **options):
        with open(self, "w") as file:
            file.write(text[:5])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("pathlib.Path.write_text", disk_full)
    with pytest.raises(OSError):
        export.export(None)
    assert "first" in path.read_text()
    assert os.listdir(folders["export"]) == ["book.pdf.md"]

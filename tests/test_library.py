import os

import pytest

from htr import imaging, library, services
from tests.conftest import make_pdf, make_png, make_tiff


def scan(folders):
    return library.scan(folders["library"])


def pages(db, path):
    return [dict(row) for row in db.all_rows(
        "SELECT p.* FROM pages p JOIN documents d ON d.id = p.document_id WHERE d.path = ? "
        "ORDER BY p.page_number", (path,))]


def document(db, path):
    return dict(db.one_row("SELECT * FROM documents WHERE path = ?", (path,)))


def test_natural_order():
    names = ["img10.png", "IMG2.png", "b/1", "img1.png", "a/20", "a/3"]
    assert sorted(names, key=library.natural_key) == [
        "a/3", "a/20", "b/1", "img1.png", "IMG2.png", "img10.png"]


def test_first_scan(folders, database, scans):
    make_tiff(scans / "sub" / "many.tif", 3)
    make_tiff(scans / "sub" / "single.tiff", 1)
    make_png(scans / "root.png")
    make_png(scans / ".hidden" / "x.png")
    make_png(scans / ".hidden.png")
    (scans / "notes.txt").write_text("not a scan")
    result = scan(folders)
    assert result == {"documents": 5, "pages": 11, "added_documents": 5, "added_pages": 11,
                      "missing_documents": 0, "errors": []}
    rows = {row["path"]: (row["kind"], row["name"], row["page_count"])
            for row in database.all_rows("SELECT * FROM documents")}
    assert rows == {
        ".": ("images", "library", 1), "book.pdf": ("pdf", "book.pdf", 3),
        "notes": ("images", "notes", 3), "sub": ("images", "sub", 1),
        "sub/many.tif": ("tiff", "many.tif", 3)}
    assert [p["source_file"] for p in pages(database, "notes")] == [
        "notes/img1.png", "notes/img2.png", "notes/img10.png"]
    assert [(p["page_number"], p["source_index"]) for p in pages(database, "book.pdf")] == [
        (1, 0), (2, 1), (3, 2)]


def test_rescan_without_changes_adds_nothing(folders, database, scans):
    scan(folders)
    before = pages(database, "notes")
    result = scan(folders)
    assert (result["added_documents"], result["added_pages"]) == (0, 0)
    assert pages(database, "notes") == before


def test_pdf_that_grew_gets_the_new_pages(folders, database, scans):
    scan(folders)
    before = pages(database, "book.pdf")
    make_pdf(scans / "book.pdf", 5)
    assert scan(folders)["added_pages"] == 2
    after = pages(database, "book.pdf")
    assert after[:3] == before
    assert document(database, "book.pdf")["page_count"] == 5
    make_pdf(scans / "book.pdf", 2)
    scan(folders)
    assert [p["missing"] for p in pages(database, "book.pdf")] == [0, 0, 1, 1, 1]


def test_new_image_renumbers_pages_and_labels(folders, database, scans):
    scan(folders)
    first, second, tenth = pages(database, "notes")
    services.add_version(tenth["id"], "a\n[Illustration: a cat]", "model")
    services.add_version(first["id"], "[Illustration: a dog]", "model")
    make_png(scans / "notes" / "img3.png")
    make_png(scans / "notes" / "img0.png")
    assert scan(folders)["added_pages"] == 2
    after = pages(database, "notes")
    assert [p["source_file"][6:] for p in after] == [
        "img0.png", "img1.png", "img2.png", "img3.png", "img10.png"]
    assert [p["page_number"] for p in after] == [1, 2, 3, 4, 5]
    assert [after[i]["id"] for i in (1, 2, 4)] == [first["id"], second["id"], tenth["id"]]
    version = database.one_row("SELECT * FROM versions WHERE page_id = ?", (tenth["id"],))
    assert version["text"] == "a\n[Illustration: a cat | notes/img10.png | p. 5]"
    assert version["original_text"] == version["text"]  # so it does not count as edited
    version = database.one_row("SELECT * FROM versions WHERE page_id = ?", (first["id"],))
    assert version["text"] == "[Illustration: a dog | notes/img1.png | p. 2]"


def test_missing_image_keeps_its_data_and_comes_back(folders, database, scans):
    scan(folders)
    page = pages(database, "notes")[1]
    services.add_version(page["id"], "text", "manual")
    image = scans / "notes" / "img2.png"
    content = image.read_bytes()
    image.unlink()
    scan(folders)
    gone = pages(database, "notes")[1]
    assert (gone["id"], gone["missing"], gone["status"]) == (page["id"], 1, "transcribed")
    image.write_bytes(content)
    scan(folders)
    assert pages(database, "notes")[1]["missing"] == 0


def test_missing_document_comes_back(folders, database, scans):
    scan(folders)
    book = document(database, "book.pdf")
    (scans / "book.pdf").rename(folders["data"] / "book.pdf")
    result = scan(folders)
    assert (result["documents"], result["missing_documents"]) == (1, 1)
    assert document(database, "book.pdf")["missing"] == 1
    assert all(p["missing"] for p in pages(database, "book.pdf"))
    (folders["data"] / "book.pdf").rename(scans / "book.pdf")
    result = scan(folders)
    assert (result["added_documents"], result["missing_documents"]) == (0, 0)
    assert document(database, "book.pdf") == book
    assert not any(p["missing"] for p in pages(database, "book.pdf"))


def test_unreadable_files_are_reported(folders, database, scans):
    (scans / "broken.pdf").write_bytes(b"this is not a PDF")
    (scans / "notes" / "broken.png").write_bytes(b"nor an image")
    (scans / "broken.tif").write_bytes(b"nor a TIFF")
    result = scan(folders)
    assert {error["path"] for error in result["errors"]} == {
        "broken.pdf", "broken.tif", "notes/broken.png"}
    assert all(error["error"] for error in result["errors"])
    assert (result["documents"], result["pages"]) == (2, 6)


def test_known_file_that_breaks_is_not_marked_missing(folders, database, scans):
    scan(folders)
    (scans / "book.pdf").write_bytes(b"half a copy")
    result = scan(folders)
    assert [error["path"] for error in result["errors"]] == ["book.pdf"]
    assert document(database, "book.pdf")["missing"] == 0


def test_error_while_counting_does_not_stop_the_scan(folders, database, scans, monkeypatch):
    def broken(path):
        raise RuntimeError("no luck")
    monkeypatch.setattr(imaging, "count_pages", broken)
    result = scan(folders)
    assert result["pages"] == 3
    assert "no luck" in result["errors"][0]["error"]


def test_folder_links_are_followed_without_looping(folders, database, scans):
    os.symlink(scans, scans / "notes" / "loop")
    assert scan(folders)["pages"] == 6


def test_library_dir_setting(folders, database, tmp_path):
    assert library.library_dir() == folders["library"]
    database.save_settings({"library_dir": str(tmp_path / "other")})
    assert library.library_dir() == tmp_path / "other"
    assert library.scan(library.library_dir())["documents"] == 0
    assert (tmp_path / "other").is_dir()
    database.save_settings({"library_dir": "scans"})
    from htr import config
    assert library.library_dir() == config.ROOT / "scans"


def test_transaction_rolls_back(database):
    with pytest.raises(RuntimeError):
        with database.tx() as conn:
            conn.execute("DELETE FROM prompts")
            raise RuntimeError
    assert database.active_prompt() is not None
    database.init()
    assert len(database.all_rows("SELECT * FROM prompts")) == 1


def test_commits_are_written_to_disk_at_once(database):
    assert database.connect().execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL

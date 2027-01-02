import os

import pymupdf
import pytest
from PIL import Image

from htr import imaging, library, services
from tests.conftest import make_pdf, make_png, make_tiff


def scan(folders):
    return library.scan(folders["library"])


def pages(db, path):
    return [dict(row) for row in db.all_rows(
        "SELECT p.* FROM pages p JOIN documents d ON d.id = p.document_id WHERE d.path = ? "
        "ORDER BY p.page_number", (path,))]


def without_file_facts(page):
    return {key: value for key, value in page.items() if key not in ("file_size", "file_mtime")}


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
                      "missing_documents": 0, "renamed_documents": 0, "moved_pages": 0,
                      "changed": [], "errors": []}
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
    assert [without_file_facts(p) for p in after[:3]] == [without_file_facts(p) for p in before]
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


def test_error_while_reading_does_not_stop_the_scan(folders, database, scans, monkeypatch):
    def broken(path):
        raise RuntimeError("no luck")
    monkeypatch.setattr(imaging, "_pdf_fingerprints", broken)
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


# --- Scans that move --------------------------------------------------------
#
# Every letter is another scan, "_" is an empty page. Each page gets its letter
# as its text, so a text that stands next to another letter is in the wrong place.

def book(path, letters, pause=[0]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as document:
        for letter in letters:
            page = document.new_page(width=200, height=280)
            if letter != "_":
                page.insert_text((20, 40), f"Scan {letter}")
        document.save(path)
    pause[0] += 1  # so that the time of the file differs from the last one
    os.utime(path, (pause[0], pause[0]))


def image_folder(folder, letters, width=1):
    """Files named by their position, as scanning programs do."""
    for path in folder.glob("*.png"):
        path.unlink()
    for number, letter in enumerate(letters, 1):
        make_png(folder / f"{number:0{width}}.png", ord(letter))


def write_letters(db, path, letters):
    for page, letter in zip(pages(db, path), letters, strict=True):
        services.add_version(page["id"], f"{letter}\n[Illustration: {letter}]", "manual")


def texts(db, path):
    """The first letter of every page's text, "." without one, and the letters
    of the pages that are missing."""
    shown, gone = "", ""
    for number, page in enumerate(pages(db, path), 1):
        assert page["page_number"] == number
        text = ""
        if page["current_version_id"]:
            version = services.get_version(page["current_version_id"])
            text = version["text"]
            label = f"[Illustration: {text[0]} | {page['source_file']} | p. {number}]"
            assert text == version["original_text"] == f"{text[0]}\n{label}"
        if page["missing"]:
            gone += text[:1] or "."
        else:
            assert page["source_index"] == (number - 1 if page["source_file"].endswith((".pdf", ".tif")) else 0)
            shown += text[:1] or "."
    return shown, gone


CHANGES = [
    # before, after, texts, missing texts, moved pages, changed pages
    ("ABC", "XABC", ".ABC", "", 3, []),
    ("ABC", "ABCX", "ABC.", "", 0, []),
    ("ABC", "AXBC", "A.BC", "", 2, []),
    ("ABC", "BC", "BC", "A", 2, []),
    ("ABC", "AC", "AC", "B", 1, []),
    ("ABC", "BAC", "BAC", "", 2, []),
    ("ABCD", "DCBA", "DCBA", "", 4, []),
    ("ABC", "CAB", "CAB", "", 3, []),
    ("ABC", "XBC", "ABC", "", 0, [1]),         # perhaps a better scan
    ("ABC", "XYZ", "ABC", "", 0, [1, 2, 3]),
    ("ABCD", "XABYD", ".ABCD", "", 4, [4]),    # C is between B and D as before
    ("A_B_C", "XA_B_C", ".A_B_C", "", 5, []),  # the neighbours tell the empty pages apart
    ("A__B", "XA__B", ".A__B", "", 4, []),
    ("A_B_C", "A_BC", "A_BC", "_", 1, []),
    ("___", "____", "___.", "", 0, []),
    ("___", "__", "__", "_", 0, []),
    ("_A_", "A_", "A_", "_", 2, []),
    ("AAB", "XAAB", ".AAB", "", 3, []),
    ("AAB", "AB", "AB", "A", 2, []),
]


@pytest.mark.parametrize("kind", ["pdf", "images"])
@pytest.mark.parametrize("before, after, shown, gone, moved, changed", CHANGES)
def test_texts_follow_their_scans(folders, database, kind, before, after, shown, gone, moved, changed):
    path = folders["library"] / ("a.pdf" if kind == "pdf" else "a")
    make = book if kind == "pdf" else image_folder
    make(path, before)
    scan(folders)
    write_letters(database, path.name, before)
    ids = {p["id"] for p in pages(database, path.name)}
    make(path, after)
    result = scan(folders)
    assert texts(database, path.name) == (shown, gone)
    assert result["moved_pages"] == moved
    assert result["changed"] == ([{"document": path.name, "pages": changed}] if changed else [])
    assert ids <= {p["id"] for p in pages(database, path.name)}
    assert result["added_documents"] == result["renamed_documents"] == 0
    # Nothing is left to do, and the way back leads to the start.
    again = scan(folders)
    assert (again["moved_pages"], again["added_pages"], again["changed"]) == (0, 0, [])
    assert texts(database, path.name) == (shown, gone)
    if not changed:
        make(path, before)
        assert scan(folders)["changed"] == []
        assert texts(database, path.name)[0] == before


def test_changed_scan_moves_with_its_neighbours(folders, database):
    path = folders["library"] / "a.pdf"
    book(path, "ABCDE")
    scan(folders)
    write_letters(database, "a.pdf", "ABCDE")
    book(path, "BXYE")
    result = scan(folders)
    assert (result["moved_pages"], result["changed"]) == (4, [{"document": "a.pdf", "pages": [2, 3]}])
    assert texts(database, "a.pdf") == ("BCDE", "A")


def test_page_that_was_taken_out_gets_no_other_scan(folders, database):
    path = folders["library"] / "a.pdf"
    book(path, "ABC")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    book(path, "BC")
    scan(folders)
    book(path, "BCXY")
    result = scan(folders)
    assert texts(database, "a.pdf") == ("BC..", "A")
    assert (result["added_pages"], result["changed"]) == (2, [])
    book(path, "BCXYA")
    scan(folders)
    assert texts(database, "a.pdf") == ("BC..A", "")


def test_frames_of_a_tiff_move(folders, database):
    path = folders["library"] / "a.tif"
    images = [Image.new("L", (80, 60), 100 + i) for i in range(4)]
    images[0].save(path, save_all=True, append_images=images[1:3])
    scan(folders)
    write_letters(database, "a.tif", "ABC")
    images[3].save(path, save_all=True, append_images=images[:3])
    os.utime(path, (1, 1))
    assert scan(folders)["moved_pages"] == 3
    assert texts(database, "a.tif") == (".ABC", "")


def test_image_scanned_again_later(folders, database):
    folder = folders["library"] / "a"
    image_folder(folder, "ABC")
    scan(folders)
    write_letters(database, "a", "ABC")
    (folder / "2.png").unlink()
    scan(folders)
    assert texts(database, "a") == ("AC", "B")
    make_png(folder / "2.png", 99)
    assert scan(folders)["changed"] == [{"document": "a", "pages": [2]}]
    assert texts(database, "a") == ("ABC", "")


def test_another_image_in_a_gap_is_a_new_page(folders, database):
    folder = folders["library"] / "a"
    image_folder(folder, "ABC")
    scan(folders)
    write_letters(database, "a", "ABC")
    (folder / "2.png").unlink()
    make_png(folder / "2b.png", 99)
    assert scan(folders)["changed"] == []
    assert sorted(texts(database, "a")[0]) == [".", "A", "C"] and texts(database, "a")[1] == "B"


# --- Files that are renamed -------------------------------------------------

def settle(db, path, letters):
    """Give a document texts and settings. Returns its id."""
    write_letters(db, path, letters)
    with db.tx() as conn:
        conn.execute("UPDATE documents SET preprocess = '{\"gamma\": 2}' WHERE path = ?", (path,))
    return document(db, path)["id"]


@pytest.mark.parametrize("letters, moved, changed", [
    ("ABC", 0, []), ("XABC", 3, []), ("BC", 2, []), ("ABX", 0, [3])])
@pytest.mark.parametrize("kind", ["pdf", "images"])
def test_renamed_document(folders, database, kind, letters, moved, changed):
    old, new = ("a.pdf", "sub/b.pdf") if kind == "pdf" else ("a", "sub/b")
    make = book if kind == "pdf" else image_folder
    make(folders["library"] / old, "ABC")
    scan(folders)
    id_ = settle(database, old, "ABC")
    (folders["library"] / new).parent.mkdir()
    (folders["library"] / old).rename(folders["library"] / new)
    make(folders["library"] / new, letters)
    result = scan(folders)
    assert (result["renamed_documents"], result["added_documents"], result["missing_documents"]) == (1, 0, 0)
    assert (result["documents"], result["moved_pages"]) == (1, moved)
    assert result["changed"] == ([{"document": new[4:], "pages": changed}] if changed else [])
    row = document(database, new)
    assert (row["id"], row["name"], row["preprocess"]) == (id_, new[4:], '{"gamma": 2}')
    shown, gone = texts(database, new)
    expected = {"ABC": ("ABC", ""), "XABC": (".ABC", ""), "BC": ("BC", "A"), "ABX": ("ABC", "")}
    assert (shown, gone) == expected[letters]


def test_document_renamed_after_it_was_missing(folders, database):
    path = folders["library"] / "a.pdf"
    book(path, "ABC")
    scan(folders)
    id_ = settle(database, "a.pdf", "ABC")
    away = path.rename(folders["data"] / "b.pdf")
    assert scan(folders)["missing_documents"] == 1
    away.rename(folders["library"] / "b.pdf")
    assert scan(folders)["renamed_documents"] == 1
    assert document(database, "b.pdf")["id"] == id_
    assert texts(database, "b.pdf") == ("ABC", "")


def test_images_renamed_in_their_folder(folders, database):
    folder = folders["library"] / "a"
    image_folder(folder, "ABC")
    scan(folders)
    write_letters(database, "a", "ABC")
    image_folder(folder, "ABC", width=3)
    result = scan(folders)
    assert (result["moved_pages"], result["added_pages"]) == (3, 0)
    assert [p["source_file"] for p in pages(database, "a")] == ["a/001.png", "a/002.png", "a/003.png"]
    assert texts(database, "a") == ("ABC", "")


def test_images_in_the_top_folder_move_into_a_folder(folders, database):
    image_folder(folders["library"], "AB")
    scan(folders)
    write_letters(database, ".", "AB")
    (folders["library"] / "new").mkdir()
    for path in folders["library"].glob("*.png"):
        path.rename(folders["library"] / "new" / path.name)
    assert scan(folders)["renamed_documents"] == 1
    assert texts(database, "new") == ("AB", "")
    for path in (folders["library"] / "new").glob("*.png"):
        path.rename(folders["library"] / path.name)
    assert scan(folders)["renamed_documents"] == 1
    assert texts(database, ".") == ("AB", "")


def test_files_that_exchange_their_names(folders, database):
    root = folders["library"]
    book(root / "1.pdf", "ABC")
    book(root / "2.pdf", "DE")
    book(root / "3.pdf", "FG")
    scan(folders)
    for path, letters in (("1.pdf", "ABC"), ("2.pdf", "DE"), ("3.pdf", "FG")):
        write_letters(database, path, letters)
    (root / "3.pdf").rename(root / "4.pdf")
    (root / "1.pdf").rename(root / "x")
    (root / "2.pdf").rename(root / "1.pdf")
    (root / "x").rename(root / "2.pdf")
    result = scan(folders)
    assert (result["renamed_documents"], result["changed"]) == (3, [])
    assert [texts(database, path)[0] for path in ("1.pdf", "2.pdf", "4.pdf")] == ["DE", "ABC", "FG"]


def test_old_scan_kept_under_another_name(folders, database):
    book(folders["library"] / "a.pdf", "ABC")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    (folders["library"] / "a.pdf").rename(folders["library"] / "old.pdf")
    book(folders["library"] / "a.pdf", "XYZ")
    result = scan(folders)
    assert (result["renamed_documents"], result["added_documents"], result["changed"]) == (1, 1, [])
    assert texts(database, "old.pdf") == ("ABC", "") and texts(database, "a.pdf") == ("...", "")


@pytest.mark.parametrize("old, new", [
    ({"a.pdf": "ABC"}, {"b.pdf": "ABC", "c.pdf": "ABC"}),   # two copies
    ({"a.pdf": "ABC", "b.pdf": "ABC"}, {"c.pdf": "ABC"}),   # two that look the same
    ({"a.pdf": "ABCD"}, {"b.pdf": "AB", "c.pdf": "CD"}),    # cut in two
    ({"a.pdf": "_A"}, {"b.pdf": "_X"}),                     # only an empty page in common
    ({"a.pdf": "ABC"}, {"b.pdf": "XYZ"})])
def test_no_guess_when_it_is_not_clear(folders, database, old, new):
    for name, letters in old.items():
        book(folders["library"] / name, letters)
    scan(folders)
    for name, letters in old.items():
        write_letters(database, name, letters)
        (folders["library"] / name).unlink()
    for name, letters in new.items():
        book(folders["library"] / name, letters)
    result = scan(folders)
    assert (result["renamed_documents"], result["added_documents"]) == (0, len(new))
    for name, letters in old.items():
        assert texts(database, name) == ("", letters)


def test_copy_of_a_file_that_stays_is_a_new_document(folders, database):
    book(folders["library"] / "a.pdf", "ABC")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    book(folders["library"] / "b.pdf", "ABC")
    assert scan(folders)["renamed_documents"] == 0
    assert texts(database, "a.pdf") == ("ABC", "") and texts(database, "b.pdf") == ("...", "")


def test_other_library_folder_with_the_same_names(folders, database, tmp_path):
    book(folders["library"] / "a.pdf", "ABC")
    image_folder(folders["library"] / "n", "AB")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    write_letters(database, "n", "AB")
    book(tmp_path / "a.pdf", "X")
    image_folder(tmp_path / "n", "YZ")
    result = library.scan(tmp_path)
    assert result["changed"] == [{"document": "a.pdf", "pages": [1]}, {"document": "n", "pages": [1, 2]}]
    assert texts(database, "a.pdf") == ("A", "BC")
    scan(folders)
    assert texts(database, "a.pdf") == ("ABC", "") and texts(database, "n") == ("AB", "")


# --- Reading only what changed ----------------------------------------------

def test_unchanged_files_are_not_read_again(folders, database, scans, monkeypatch):
    make_tiff(scans / "many.tif", 3)
    scan(folders)
    with monkeypatch.context() as patch:
        patch.setattr(imaging, "fingerprints", lambda path: pytest.fail("read again"))
        scan(folders)
        (scans / "book.pdf").rename(folders["data"] / "book.pdf")
        scan(folders)
        (folders["data"] / "book.pdf").rename(scans / "book.pdf")
        scan(folders)
    assert not any(p["missing"] for p in pages(database, "book.pdf"))


def test_database_from_before_the_fingerprints(folders, database):
    path = folders["library"] / "a.pdf"
    book(path, "ABC")
    image_folder(folders["library"] / "n", "AB")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    for column in ("fingerprint", "file_size", "file_mtime"):
        database.connect().execute(f"ALTER TABLE pages DROP COLUMN {column}")
    database.init()
    result = scan(folders)
    assert (result["moved_pages"], result["added_pages"], result["changed"]) == (0, 0, [])
    assert all(p["fingerprint"] and p["file_size"] for p in pages(database, "a.pdf") + pages(database, "n"))
    assert texts(database, "a.pdf") == ("ABC", "")
    book(path, "XABC")
    scan(folders)
    assert texts(database, "a.pdf") == (".ABC", "")


def test_page_that_cannot_be_read_keeps_its_place(folders, database, monkeypatch):
    path = folders["library"] / "a.pdf"
    book(path, "ABC")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    before = [p["fingerprint"] for p in pages(database, "a.pdf")]
    os.utime(path, (1, 1))
    monkeypatch.setattr(imaging, "fingerprints", lambda path: [before[0], None, before[2]])
    assert scan(folders)["changed"] == []
    assert [p["fingerprint"] for p in pages(database, "a.pdf")] == before
    assert texts(database, "a.pdf") == ("ABC", "")


def test_failed_scan_changes_nothing(folders, database, monkeypatch):
    book(folders["library"] / "a.pdf", "ABC")
    book(folders["library"] / "b.pdf", "DE")
    scan(folders)
    write_letters(database, "a.pdf", "ABC")
    before = pages(database, "a.pdf")
    book(folders["library"] / "a.pdf", "CBA")
    (folders["library"] / "b.pdf").rename(folders["library"] / "c.pdf")
    monkeypatch.setattr(library, "_label_versions", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        scan(folders)
    assert pages(database, "a.pdf") == before and document(database, "b.pdf")["missing"] == 0


# --- Folders that cannot be read --------------------------------------------

@pytest.mark.parametrize("mode", [0o000, 0o444])
@pytest.mark.parametrize("closed", ["sub", "."])
def test_folder_that_cannot_be_read(folders, database, scans, mode, closed):
    make_pdf(scans / "sub" / "deep" / "x.pdf", 2)
    make_png(scans / "sub" / "1.png")
    make_pdf(scans / "subway.pdf", 1)
    scan(folders)
    (scans / "subway.pdf").unlink()
    (scans / closed).chmod(mode)
    try:
        result = scan(folders)
    finally:
        (scans / closed).chmod(0o755)
    assert result["errors"] and all(error["error"] for error in result["errors"])
    assert document(database, "sub/deep/x.pdf")["missing"] == document(database, "sub")["missing"] == 0
    assert not any(p["missing"] for p in pages(database, "sub") + pages(database, "sub/deep/x.pdf"))
    if closed == "sub":
        assert document(database, "subway.pdf")["missing"] == 1
    assert scan(folders)["errors"] == []
    assert document(database, "subway.pdf")["missing"] == 1

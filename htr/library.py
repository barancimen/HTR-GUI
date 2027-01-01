"""Finding documents and pages in the scans folder."""

import os
import re
import threading
from pathlib import Path

from PIL import Image

from . import config, db, imaging, textops

TIFF_EXTS = {".tif", ".tiff"}

# Held while the library folder is scanned or files are added to it.
lock = threading.RLock()


def natural_key(text: str) -> tuple:
    """Sort key: case-insensitive, with numbers compared by value."""
    parts = re.split(r"([0-9]+)", text.casefold())
    return [int(part) if i % 2 else part for i, part in enumerate(parts)], text


def library_dir(settings: dict | None = None) -> Path:
    """The folder in use. It may not exist yet."""
    value = (settings or db.get_settings())["library_dir"].strip()
    if not value:
        return config.default_library_dir()
    return (config.ROOT / Path(value).expanduser()).resolve()


def document_names(root: Path, paths: list[str]) -> dict[str, str]:
    return {path: root.name if path == "." else path.rsplit("/", 1)[-1] for path in paths}


def _walk(root: Path, errors: list[dict]) -> list[str]:
    """Relative paths of all PDF and image files, hidden ones left out.
    Links to folders are followed, each real folder only once."""
    found = []
    seen = set()

    def note(error: OSError) -> None:
        name = os.path.relpath(error.filename, root) if error.filename else "."
        errors.append({"path": _printable(name), "error": f"The folder could not be read: {error.strerror}."})

    for folder, subfolders, files in os.walk(root, onerror=note, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            subfolders[:] = []
            continue
        seen.add(real)
        subfolders[:] = sorted(name for name in subfolders if not name.startswith("."))
        for name in files:
            suffix = os.path.splitext(name)[1].lower()
            if name.startswith(".") or (suffix != ".pdf" and suffix not in imaging.IMAGE_EXTS):
                continue
            path = os.path.join(folder, name)
            relative = Path(os.path.relpath(path, root)).as_posix()
            if relative != _printable(relative):
                errors.append({"path": _printable(relative),
                               "error": "The file name has characters that cannot be read. Rename the file."})
            elif os.path.isfile(path):
                found.append(relative)
    return found


def _printable(name: str) -> str:
    return name.encode("utf-8", "replace").decode("utf-8")


def _folder_of(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else "."


def _find_documents(root: Path, errors: list[dict]) -> tuple[dict, set]:
    """Read the folder. Returns {document path: (kind, [(source_file, index)])}
    and the paths of known documents that are there but cannot be read."""
    known_files = {row["path"] for row in db.all_rows(
        "SELECT path FROM documents WHERE kind != 'images'")}
    known_images = {row["source_file"] for row in db.all_rows(
        "SELECT p.source_file FROM pages p JOIN documents d ON d.id = p.document_id "
        "WHERE d.kind = 'images'")}
    found: dict[str, tuple[str, list]] = {}
    unreadable = set()
    folders: dict[str, list[str]] = {}
    for path in _walk(root, errors):
        suffix = os.path.splitext(path)[1].lower()
        try:
            count = 1
            if suffix == ".pdf" or suffix in TIFF_EXTS:
                count = imaging.count_pages(root / path)
                if count < 1:
                    raise ValueError("it has no pages")
            elif path not in known_images:
                with Image.open(root / path):  # reads only the header
                    pass
        except Exception as error:
            errors.append({"path": path, "error": f"The file could not be read: {error}"})
            # Keep what is already known about a file that is broken for now.
            if path in known_files:
                unreadable.add(path)
                continue
            if path not in known_images:
                continue
            count = 1
        if suffix == ".pdf":
            found[path] = ("pdf", [(path, i) for i in range(count)])
        elif count > 1:
            found[path] = ("tiff", [(path, i) for i in range(count)])
        else:
            folders.setdefault(_folder_of(path), []).append(path)
    for folder, files in folders.items():
        found[folder] = ("images", [(path, 0) for path in files])
    return found, unreadable


def scan(library_dir: Path) -> dict:
    """Bring the database in line with the folder. Nothing the user has done is
    removed: files that are gone are only marked as missing."""
    with lock:
        root = Path(library_dir)
        root.mkdir(parents=True, exist_ok=True)
        errors: list[dict] = []
        found, unreadable = _find_documents(root, errors)
        with db.tx() as conn:
            added_documents, added_pages = _store(conn, root, found, unreadable)
            totals = conn.execute(
                "SELECT (SELECT COUNT(*) FROM documents WHERE missing = 0), "
                "(SELECT COUNT(*) FROM pages WHERE missing = 0), "
                "(SELECT COUNT(*) FROM documents WHERE missing = 1)").fetchone()
    return {"documents": totals[0], "pages": totals[1],
            "added_documents": added_documents, "added_pages": added_pages,
            "missing_documents": totals[2], "errors": errors}


def _store(conn, root: Path, found: dict, unreadable: set) -> tuple[int, int]:
    added_documents = added_pages = 0
    documents = {row["path"]: row["id"] for row in conn.execute("SELECT id, path FROM documents")}
    pages: dict[int, list] = {}
    for row in conn.execute("SELECT id, document_id, page_number, source_file, source_index, "
                            "missing FROM pages"):
        pages.setdefault(row["document_id"], []).append(row)
    names = document_names(root, list(found))

    for path in sorted(found, key=natural_key):
        kind, sources = found[path]
        document_id = documents.get(path)
        if document_id is None:
            document_id = conn.execute(
                "INSERT INTO documents (path, kind, name, page_count, added_at) "
                "VALUES (?, ?, ?, 0, ?)", (path, kind, names[path], db.now())).lastrowid
            added_documents += 1
        count, added = _store_pages(conn, document_id, pages.get(document_id, []), sources)
        added_pages += added
        conn.execute("UPDATE documents SET kind = ?, name = ?, page_count = ?, missing = 0 "
                     "WHERE id = ?", (kind, names[path], count, document_id))

    for path, document_id in documents.items():
        if path not in found and path not in unreadable:
            conn.execute("UPDATE documents SET missing = 1 WHERE id = ? AND missing = 0", (document_id,))
            conn.execute("UPDATE pages SET missing = 1 WHERE document_id = ? AND missing = 0", (document_id,))
    return added_documents, added_pages


def _store_pages(conn, document_id: int, existing: list, sources: list) -> tuple[int, int]:
    """Match pages by file and position, add new ones, renumber the document.
    Returns (number of pages, number of added pages)."""
    known = {(row["source_file"], row["source_index"]): row for row in existing}
    present = set(sources)
    order = sorted(present | known.keys(), key=lambda source: (natural_key(source[0]), source[1]))

    flags = [(int(source not in present), row["id"]) for source, row in known.items()
             if row["missing"] != int(source not in present)]
    conn.executemany("UPDATE pages SET missing = ? WHERE id = ?", flags)

    moved = [(number, known[source]) for number, source in enumerate(order, 1)
             if source in known and known[source]["page_number"] != number]
    # Step aside first, so no two pages ever share a number.
    conn.executemany("UPDATE pages SET page_number = -id WHERE id = ?",
                     [(row["id"],) for _, row in moved])
    conn.executemany("UPDATE pages SET page_number = ? WHERE id = ?",
                     [(number, row["id"]) for number, row in moved])
    new = [(document_id, number, *source) for number, source in enumerate(order, 1)
           if source not in known]
    conn.executemany("INSERT INTO pages (document_id, page_number, source_file, source_index) "
                     "VALUES (?, ?, ?, ?)", new)

    for number, row in moved:
        versions = conn.execute("SELECT id, text, original_text FROM versions WHERE page_id = ?",
                                (row["id"],)).fetchall()
        for version in versions:
            conn.execute("UPDATE versions SET text = ?, original_text = ? WHERE id = ?", (
                textops.label_illustrations(version["text"], row["source_file"], number),
                textops.label_illustrations(version["original_text"], row["source_file"], number),
                version["id"]))
    return len(order), len(new)

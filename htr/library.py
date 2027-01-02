"""Finding documents and pages in the scans folder."""

import os
import re
import stat
import threading
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from . import config, db, imaging, textops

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


class Scan(NamedTuple):
    """One page as it is in the folder. The fingerprint is None when the page
    cannot be read, and the size and time as well when the file cannot."""
    file: str
    index: int
    fingerprint: str | None
    size: int | None
    mtime: int | None


def _walk(root: Path, errors: list[dict], blocked: list[str]) -> list[str]:
    """Relative paths of all PDF and image files, hidden ones left out.
    Links to folders are followed, each real folder only once. Folders that
    cannot be read go into `blocked`."""
    found = []
    seen = set()

    def note(error: OSError) -> None:
        name = Path(os.path.relpath(error.filename, root)).as_posix() if error.filename else "."
        blocked.append(name)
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
            elif _may_be_file(path):
                found.append(relative)
    return found


def _may_be_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # it is there, and reading it will tell what is wrong


def _printable(name: str) -> str:
    return name.encode("utf-8", "replace").decode("utf-8")


def _folder_of(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else "."


def _is_below(path: str, folder: str) -> bool:
    return folder == "." or path == folder or path.startswith(folder + "/")


def _read_scans(root: Path, path: str, known: list) -> list[Scan]:
    """The pages of one file. A file that has the size and the time of the last
    scan is not read again. `known` has its pages in the database."""
    info = os.stat(root / path)
    size, mtime = info.st_size, info.st_mtime_ns
    same = {row["source_index"]: row["fingerprint"] for row in known
            if (row["file_size"], row["file_mtime"]) == (size, mtime)}
    if same and sorted(same) == list(range(len(same))):
        prints = [same[index] for index in range(len(same))]
    else:
        prints = imaging.fingerprints(root / path)
        if not prints:
            raise ValueError("it has no pages")
    return [Scan(path, index, fingerprint, size, mtime) for index, fingerprint in enumerate(prints)]


def _find_documents(root: Path, errors: list[dict]) -> tuple[dict, set]:
    """Read the folder. Returns {document path: (kind, [Scan])} and the paths
    of known documents that are there but cannot be read."""
    known_files, known_pages = set(), {}
    for row in db.all_rows("SELECT d.path, d.kind, p.source_file, p.source_index, p.fingerprint, "
                           "p.file_size, p.file_mtime FROM pages p JOIN documents d ON d.id = p.document_id"):
        if row["kind"] != "images":
            known_files.add(row["path"])
        known_pages.setdefault(row["source_file"], []).append(row)
    known_images = {file for file, rows in known_pages.items()
                    if any(row["kind"] == "images" for row in rows)}
    found: dict[str, tuple[str, list]] = {}
    blocked: list[str] = []
    unreadable = set()
    folders: dict[str, list[Scan]] = {}
    for path in _walk(root, errors, blocked):
        try:
            scans = _read_scans(root, path, known_pages.get(path, []))
        except Exception as error:
            errors.append({"path": path, "error": f"The file could not be read: {error}"})
            # Keep what is already known about a file that is broken for now.
            if path in known_files:
                unreadable.add(path)
                continue
            if path not in known_images:
                continue
            scans = [Scan(path, 0, None, None, None)]
        if path.lower().endswith(".pdf"):
            found[path] = ("pdf", scans)
        elif len(scans) > 1:
            found[path] = ("tiff", scans)
        else:
            folders.setdefault(_folder_of(path), []).append(scans[0])
    for folder, scans in folders.items():
        found[folder] = ("images", sorted(scans, key=lambda scan: natural_key(scan.file)))
    if blocked:
        unreadable.update(row["path"] for row in db.all_rows("SELECT path FROM documents")
                          if row["path"] not in found and any(_is_below(row["path"], b) for b in blocked))
    return found, unreadable


def scan(library_dir: Path) -> dict:
    """Bring the database in line with the folder. Nothing the user has done is
    removed: files that are gone are only marked as missing. Files and pages
    that were moved or renamed keep their transcriptions.

    "changed" names the pages that have a transcription and now show another
    scan than before."""
    with lock:
        root = Path(library_dir)
        root.mkdir(parents=True, exist_ok=True)
        errors: list[dict] = []
        found, unreadable = _find_documents(root, errors)
        with db.tx() as conn:
            result = _store(conn, root, found, unreadable)
            totals = conn.execute(
                "SELECT (SELECT COUNT(*) FROM documents WHERE missing = 0), "
                "(SELECT COUNT(*) FROM pages WHERE missing = 0), "
                "(SELECT COUNT(*) FROM documents WHERE missing = 1)").fetchone()
    return {"documents": totals[0], "pages": totals[1], "missing_documents": totals[2],
            **result, "errors": errors}


def _store(conn, root: Path, found: dict, unreadable: set) -> dict:
    result = {"added_documents": 0, "added_pages": 0, "renamed_documents": 0, "moved_pages": 0,
              "changed": []}
    documents = {row["path"]: dict(row) for row in conn.execute("SELECT id, path, kind FROM documents")}
    pages: dict[int, list[dict]] = {document["id"]: [] for document in documents.values()}
    for row in conn.execute("SELECT id, document_id, page_number, source_file, source_index, missing, "
                            "fingerprint, file_size, file_mtime, current_version_id FROM pages "
                            "ORDER BY page_number"):
        # "file" is where the page is expected, also after its document was renamed.
        pages[row["document_id"]].append({**dict(row), "file": row["source_file"]})
    renamed = _match_documents(documents, pages, found, unreadable)
    result["renamed_documents"] = len(renamed)
    _rename_documents(conn, documents, pages, renamed)
    names = document_names(root, list(found))

    for path in sorted(found, key=natural_key):
        kind, scans = found[path]
        if path in documents:
            document_id = documents[path]["id"]
        else:
            document_id = conn.execute(
                "INSERT INTO documents (path, kind, name, page_count, added_at) "
                "VALUES (?, ?, ?, 0, ?)", (path, kind, names[path], db.now())).lastrowid
            result["added_documents"] += 1
        stored = _store_pages(conn, document_id, pages.get(document_id, []), scans)
        result["added_pages"] += stored["added"]
        result["moved_pages"] += stored["moved"]
        if stored["changed"]:
            result["changed"].append({"document": names[path], "pages": stored["changed"]})
        conn.execute("UPDATE documents SET kind = ?, name = ?, page_count = ?, missing = 0 "
                     "WHERE id = ?", (kind, names[path], stored["count"], document_id))

    for path, document in documents.items():
        if path not in found and path not in unreadable:
            conn.execute("UPDATE documents SET missing = 1 WHERE id = ? AND missing = 0", (document["id"],))
            conn.execute("UPDATE pages SET missing = 1 WHERE document_id = ? AND missing = 0",
                         (document["id"],))
    return result


# --- Renamed documents ------------------------------------------------------

def _present(pages: list[dict]) -> list[dict]:
    """The pages a document had when it was last there, in order."""
    return ([page for page in pages if not page["missing"]]
            or [page for page in pages if not _was_removed(page)])


def _was_removed(page: dict) -> bool:
    """Whether the page is gone from a file that was still there. Its size and
    time are empty then, see _store_pages."""
    return bool(page["missing"] and page["fingerprint"] and page["file_size"] is None)


def _match_documents(documents: dict, pages: dict, found: dict, unreadable: set) -> dict[str, str]:
    """{old path: new path} of the documents whose files were renamed or moved.
    Only a document that is gone from its place can have moved, and only when
    one single new file holds the same scans."""
    old = {path: [page["fingerprint"] for page in _present(pages[document["id"]])]
           for path, document in documents.items() if path not in unreadable}
    new = {path: [scan.fingerprint for scan in scans] for path, (_, scans) in found.items()}
    # A document also counts as gone when a wholly different one has its name,
    # so that the names of two files can be exchanged.
    stayed = {path for path in old.keys() & new.keys()
              if None in old[path] or not old[path] or not set(old[path]).isdisjoint(new[path])}
    old = {path: prints for path, prints in old.items() if path not in stayed and any(prints)}
    new = {path: prints for path, prints in new.items() if path not in stayed and path not in unreadable}

    def kind(path: str) -> str:
        return found[path][0]

    renamed: dict[str, str] = {}
    exact: dict[tuple, tuple[list, list]] = {}
    for side, group in enumerate((old, new)):
        for path, prints in group.items():
            if None not in prints:
                key = (kind(path) if side else documents[path]["kind"], *prints)
                exact.setdefault(key, ([], []))[side].append(path)
    for before, after in exact.values():
        if len(before) == len(after) == 1:
            renamed[before[0]] = after[0]

    # The rest may have changed as well. More than half must be the same.
    holders: dict[str, list[str]] = {}
    for path, prints in old.items():
        if path not in renamed:
            for fingerprint in {*prints} - {None}:
                holders.setdefault(fingerprint, []).append(path)
    pairs = []
    for path, prints in new.items():
        if path not in renamed.values():
            shared = Counter(holder for fingerprint in {*prints} - {None}
                             for holder in holders.get(fingerprint, ()))
            pairs += [(holder, path) for holder, count in shared.items()
                      if documents[holder]["kind"] == kind(path)
                      and count * 2 > max(len({*prints}), len({*old[holder]}))]
    before, after = Counter(pair[0] for pair in pairs), Counter(pair[1] for pair in pairs)
    renamed.update(pair for pair in pairs if before[pair[0]] == after[pair[1]] == 1)

    # A name is free only when the document that has it moves away too.
    while taken := [a for a, b in renamed.items() if b in documents and b not in renamed]:
        for path in taken:
            del renamed[path]
    return renamed


def _rename_documents(conn, documents: dict, pages: dict, renamed: dict[str, str]) -> None:
    moving = {new: documents.pop(old) for old, new in renamed.items()}
    # Step aside first, so no two documents ever share a path.
    conn.executemany("UPDATE documents SET path = '/' || id WHERE id = ?",
                     [(document["id"],) for document in moving.values()])
    for path, document in moving.items():
        conn.execute("UPDATE documents SET path = ? WHERE id = ?", (path, document["id"]))
        documents[path] = document
        for page in pages[document["id"]]:
            if document["kind"] == "images":
                name = page["file"].rsplit("/", 1)[-1]
                page["file"] = name if path == "." else f"{path}/{name}"
            else:
                page["file"] = path


# --- Pages that moved -------------------------------------------------------

def _match_pages(pages: list[dict], scans: list[Scan]) -> dict[int, int]:
    """{position in `pages`: position in `scans`}, for the pages of one document
    in their old order. Pages that are left out are not in the document now."""
    place: dict[int, int] = {}
    taken: set[int] = set()
    positions = {(scan.file, scan.index): j for j, scan in enumerate(scans)}
    own = [positions.get((page["file"], page["source_index"])) for page in pages]

    def put(i: int, j: int) -> None:
        place[i] = j
        taken.add(j)

    def same(i: int, j: int) -> bool:
        return scans[j].fingerprint is not None and pages[i]["fingerprint"] == scans[j].fingerprint

    def match_single() -> None:
        """Match the scans that are only once among those without a match."""
        before: dict[tuple, list[int]] = {}
        for i, page in enumerate(pages):
            if i not in place:
                before.setdefault((page["missing"], page["fingerprint"]), []).append(i)
        after: dict[str | None, list[int]] = {}
        for j, scan in enumerate(scans):
            if j not in taken:
                after.setdefault(scan.fingerprint, []).append(j)
        for fingerprint, js in after.items():
            found = before.get((0, fingerprint)) or before.get((1, fingerprint), [])
            if fingerprint and len(js) == len(found) == 1:
                put(found[0], js[0])

    # 1. Scans that are in the document only once.
    match_single()

    # 2. Blank and repeated scans next to a page that moved go with it, the
    # others keep their place.
    at_id = {page["id"]: i for i, page in enumerate(pages)}
    shown = [at_id[page["id"]] for page in _present(pages)]
    rank = {i: at for at, i in enumerate(shown)}

    def spread(placed: list[int]) -> None:
        for step in (1, -1):
            for i in placed:
                at, j = rank.get(i), place[i]
                while at is not None:
                    at, j = at + step, j + step
                    if not (0 <= at < len(shown) and 0 <= j < len(scans)):
                        break
                    if shown[at] in place or j in taken or not same(shown[at], j):
                        break
                    put(shown[at], j)

    spread([i for i in place if own[i] != place[i]])
    for i, j in enumerate(own):
        if i not in place and j is not None and j not in taken and same(i, j):
            put(i, j)
    spread(list(place))
    match_single()

    # 3. Changed scans between two pages that moved by the same distance.
    start = 0
    while start < len(shown):
        end = start
        while end < len(shown) and shown[end] not in place:
            end += 1
        if end > start:
            sides = [shown[at] for at in (start - 1, end) if 0 <= at < len(shown)]
            first = place[shown[start - 1]] + 1 if start else 0
            last = place[shown[end]] if end < len(shown) else len(scans)
            if (any(own[i] != place[i] for i in sides) and last - first == end - start
                    and taken.isdisjoint(range(first, last))):
                for at in range(start, end):
                    put(shown[at], first + at - start)
        start = end + 1

    # 4. Any other changed scan may be a better one of the same page.
    for i, j in enumerate(own):
        if i not in place and j is not None and j not in taken and not _was_removed(pages[i]):
            put(i, j)
    return place


def _store_pages(conn, document_id: int, pages: list[dict], scans: list[Scan]) -> dict:
    """Match the pages with the scans, add new ones, renumber the document."""
    place = _match_pages(pages, scans)
    present = {scan.file for scan in scans}
    sources = {(scan.file, scan.index) for scan in scans}
    moved = 0
    for i, page in enumerate(pages):
        if i in place:
            scan = scans[place[i]]
            source = (scan.file, scan.index)
            moved += (page["file"], page["source_index"]) != source
            page["new"] = {"missing": 0, "fingerprint": scan.fingerprint or page["fingerprint"],
                           "file_size": page["file_size"] if scan.size is None else scan.size,
                           "file_mtime": page["file_mtime"] if scan.mtime is None else scan.mtime}
        else:
            source = (page["file"], page["source_index"])
            page["new"] = {"missing": 1}
            if page["file"] in present:
                # The page was taken out of the file. It gets a place after the
                # others, and no size and time, see _was_removed.
                page["new"] |= {"file_size": None, "file_mtime": None}
            while source in sources:
                source = (source[0], source[1] + 1)
            sources.add(source)
        page["new"] |= {"source_file": source[0], "source_index": source[1]}
    numbers = {source: number for number, source in enumerate(
        sorted(sources, key=lambda source: (natural_key(source[0]), source[1])), 1)}
    for page in pages:
        page["new"]["page_number"] = numbers[page["new"]["source_file"], page["new"]["source_index"]]

    # Step aside first, so no two pages ever share a number.
    conn.executemany("UPDATE pages SET page_number = -id WHERE id = ?",
                     [(page["id"],) for page in pages if page["new"]["page_number"] != page["page_number"]])
    for page in pages:
        new = {column: value for column, value in page["new"].items() if value != page[column]}
        if new:
            conn.execute(f"UPDATE pages SET {', '.join(f'{column} = ?' for column in new)} WHERE id = ?",
                         (*new.values(), page["id"]))
        if "page_number" in new or "source_file" in new:
            _label_versions(conn, page["id"], page["new"]["source_file"], page["new"]["page_number"])
    filled = set(place.values())
    added = [(document_id, numbers[scan.file, scan.index], *scan)
             for j, scan in enumerate(scans) if j not in filled]
    conn.executemany("INSERT INTO pages (document_id, page_number, source_file, source_index, "
                     "fingerprint, file_size, file_mtime) VALUES (?, ?, ?, ?, ?, ?, ?)", added)
    changed = [page["new"]["page_number"] for i, page in enumerate(pages)
               if i in place and page["current_version_id"] is not None and page["fingerprint"]
               and page["new"]["fingerprint"] != page["fingerprint"]]
    return {"count": len(numbers), "added": len(added), "moved": moved, "changed": sorted(changed)}


def _label_versions(conn, page_id: int, source_file: str, number: int) -> None:
    for version in conn.execute("SELECT id, text, original_text FROM versions WHERE page_id = ?",
                                (page_id,)).fetchall():
        texts = [textops.label_illustrations(version[column], source_file, number)
                 for column in ("text", "original_text")]
        if texts != [version["text"], version["original_text"]]:
            conn.execute("UPDATE versions SET text = ?, original_text = ? WHERE id = ?",
                         (*texts, version["id"]))

"""The rules for pages, versions, examples and preprocessing parameters."""

import json
import sqlite3
from pathlib import Path

from . import db, defaults, imaging, library, textops
from .errors import UserError, not_found

PREPROCESS_KEYS = set(defaults.DEFAULT_PREPROCESS)
NO_STYLE = "__none__"

# A page that may be sent to the model as an example.
_CANDIDATE = """
    FROM pages p
    JOIN documents d ON d.id = p.document_id
    JOIN versions v ON v.id = p.current_version_id
    WHERE p.is_example = 1 AND p.status = 'corrected' AND p.missing = 0
      AND trim(v.text, char(9, 10, 13, 32)) != ''
"""


# --- Looking things up ------------------------------------------------------

def get_page(page_id: int) -> sqlite3.Row:
    row = db.one_row("SELECT * FROM pages WHERE id = ?", (page_id,))
    if row is None:
        raise not_found("page")
    return row


def get_document(document_id: int) -> sqlite3.Row:
    row = db.one_row("SELECT * FROM documents WHERE id = ?", (document_id,))
    if row is None:
        raise not_found("document")
    return row


def get_version(version_id: int) -> sqlite3.Row:
    row = db.one_row("SELECT * FROM versions WHERE id = ?", (version_id,))
    if row is None:
        raise not_found("version")
    return row


def scan_path(page: sqlite3.Row, settings: dict) -> Path:
    """The file that holds the page. Raises when it is not there."""
    path = library.library_dir(settings) / page["source_file"]
    if not path.is_file():
        raise UserError(f"The file {page['source_file']} is not in the scans folder any more. "
                        "Put it back and scan the folder again.", 404)
    return path


# --- Preprocessing parameters -----------------------------------------------

def clean_overrides(params: dict | None) -> dict | None:
    """Keep the known keys of `params`, with valid values. Empty gives None."""
    if not params:
        return None
    normalized = imaging.normalize_params(params)
    return {key: normalized[key] for key in params if key in PREPROCESS_KEYS} or None


def effective_params(page: sqlite3.Row, document: sqlite3.Row, settings: dict) -> dict:
    return imaging.normalize_params({
        **settings["preprocess"],
        **db.loads(document["preprocess"], {}),
        **db.loads(page["preprocess"], {}),
    })


# --- Versions ---------------------------------------------------------------

def add_version(page_id: int, text: str, source: str, *, model: str | None = None,
                prompt_id: int | None = None, params: dict | None = None,
                example_page_ids: list[int] | None = None, usage: dict | None = None) -> int:
    """Store a new version. It becomes the current one unless the user has
    already marked the page as corrected. One from the model does not take the
    place of text that the user wrote or changed either."""
    with db.tx() as conn:
        page = get_page(page_id)
        text = textops.label_illustrations(text, page["source_file"], page["page_number"])
        number = page["version_seq"] + 1
        created = db.now()
        version_id = conn.execute(
            "INSERT INTO versions (page_id, number, source, text, original_text, model, prompt_id, "
            "params, example_page_ids, usage, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (page_id, number, source, text, text, model, prompt_id, db.dumps(params),
             db.dumps(example_page_ids), db.dumps(usage), created, created)).lastrowid
        conn.execute("UPDATE pages SET version_seq = ? WHERE id = ?", (number, page_id))
        if page["status"] != "corrected" and not (source == "model" and _holds_own_text(page)):
            conn.execute("UPDATE pages SET current_version_id = ?, status = 'transcribed' "
                         "WHERE id = ?", (version_id, page_id))
    return version_id


def _holds_own_text(page: sqlite3.Row) -> bool:
    """Whether the user wrote or changed the current text of the page."""
    version = db.one_row("SELECT * FROM versions WHERE id = ?", (page["current_version_id"],))
    if version is None:
        return False
    return version["text"] != version["original_text"] or (
        version["source"] == "manual" and bool(version["text"].strip()))


def add_manual_version(page_id: int, text: str | None, copy_of: int | None) -> int:
    get_page(page_id)
    if text is not None and copy_of is not None:
        raise UserError("Send either a text or a version to copy, not both.")
    if copy_of is not None:
        original = get_version(copy_of)
        if original["page_id"] != page_id:
            raise UserError("Only a version of the same page can be copied.")
        text = original["text"]
    return add_version(page_id, _newlines(text or ""), "manual")


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def save_version_text(version_id: int, text: str, base: str | None = None) -> None:
    """Store a changed text. `base` is the text that the change was made to.
    When another text was stored since then, nothing is changed."""
    with db.tx() as conn:
        version = get_version(version_id)
        page = get_page(version["page_id"])

        def labelled(value: str) -> str:
            return textops.label_illustrations(_newlines(value), page["source_file"], page["page_number"])

        text = labelled(text)
        if text != version["text"]:
            # A scan may have renumbered the labels since the base was read.
            if base is not None and labelled(base) != version["text"]:
                raise UserError("This text was changed somewhere else, for example in another tab, so "
                                "yours was not saved. Reload the page to see the stored text.", 409)
            conn.execute("UPDATE versions SET text = ?, updated_at = ? WHERE id = ?",
                         (text, db.now(), version_id))


def delete_version(version_id: int) -> int:
    """Delete a version and return the id of its page."""
    with db.tx() as conn:
        version = get_version(version_id)
        page = get_page(version["page_id"])
        conn.execute("DELETE FROM versions WHERE id = ?", (version_id,))
        conn.execute("UPDATE jobs SET version_id = NULL WHERE page_id = ? AND version_id = ?",
                     (page["id"], version_id))
        if page["current_version_id"] == version_id:
            newest = conn.execute("SELECT id FROM versions WHERE page_id = ? "
                                  "ORDER BY number DESC LIMIT 1", (page["id"],)).fetchone()
            conn.execute("UPDATE pages SET current_version_id = ?, status = ? WHERE id = ?",
                         (newest["id"] if newest else None,
                          "transcribed" if newest else "new", page["id"]))
    return page["id"]


def version_cer(version: sqlite3.Row, reference: str, settings: dict) -> float:
    """Error rate of a version, measured against the corrected text."""
    text = version["original_text"] if version["source"] == "model" else version["text"]
    return 0.0 if text == reference else textops.cer(text, reference, settings["uncertain_regex"])


# --- Changing pages ---------------------------------------------------------

def update_page(page_id: int, changes: dict) -> None:
    """Apply the changes of a PATCH request, all of them or none."""
    with db.tx() as conn:
        page = get_page(page_id)
        current, status = page["current_version_id"], page["status"]
        if "current_version_id" in changes:
            version = get_version(changes["current_version_id"])
            if version["page_id"] != page_id:
                raise UserError("This version belongs to another page.")
            if version["id"] != current:
                current, status = version["id"], "transcribed"
        if "status" in changes:
            if current is None:
                raise UserError("This page has no transcription yet. Transcribe it or start an "
                                "empty version before changing its status.")
            status = changes["status"]
        conn.execute("UPDATE pages SET current_version_id = ?, status = ? WHERE id = ?",
                     (current, status, page_id))
        _update_simple_fields(conn, [page_id], changes)


def update_pages(page_ids: list[int], changes: dict) -> int:
    """Apply the same changes to many pages. Pages that cannot take the new
    status are skipped. Returns the number of changed pages."""
    with db.tx() as conn:
        condition = " AND current_version_id IS NOT NULL" if "status" in changes else ""
        ids = [row["id"] for row in conn.execute(
            f"SELECT id FROM pages WHERE id IN (SELECT value FROM json_each(?)){condition}",
            (json.dumps(page_ids),))]
        if "status" in changes:
            conn.execute("UPDATE pages SET status = ? WHERE id IN (SELECT value FROM json_each(?))",
                         (changes["status"], json.dumps(ids)))
        _update_simple_fields(conn, ids, changes)
    return len(ids)


def _update_simple_fields(conn, page_ids: list[int], changes: dict) -> None:
    values = {}
    if "style" in changes:
        values["style"] = changes["style"].strip()
    if "is_example" in changes:
        values["is_example"] = int(changes["is_example"])
    if "preprocess" in changes:
        values["preprocess"] = db.dumps(clean_overrides(changes["preprocess"]))
    for column, value in values.items():
        conn.execute(f"UPDATE pages SET {column} = ? WHERE id IN (SELECT value FROM json_each(?))",
                     (value, json.dumps(page_ids)))


# --- Examples ---------------------------------------------------------------

def select_examples(page: sqlite3.Row, settings: dict) -> list[sqlite3.Row]:
    """The pages to send along with a request for `page`, sorted by id. Pages
    of the same style come first, then pages of the same document, then those
    with the latest corrections. Each row has every page column plus
    document_name and the current text."""
    style = page["style"] if settings["examples_prefer_same_style"] else ""
    rows = db.all_rows(
        f"SELECT p.*, d.name AS document_name, v.text AS text {_CANDIDATE} AND p.id != ? "
        "ORDER BY (? != '' AND p.style = ?) DESC, p.document_id = ? DESC, v.updated_at DESC, v.id DESC "
        "LIMIT ?",
        (page["id"], style, style, page["document_id"], settings["max_examples"]))
    return sorted(rows, key=lambda row: row["id"])


def count_example_candidates(page: sqlite3.Row) -> int:
    return db.one_row(f"SELECT COUNT(*) {_CANDIDATE} AND p.id != ?", (page["id"],))[0]

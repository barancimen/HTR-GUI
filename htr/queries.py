"""Reading lists and details in the shapes of the HTTP API.

Lists are built with a fixed number of queries, never one per page, so they
stay fast with thousands of pages.
"""

import json
import logging
import re
import sqlite3
import unicodedata

from . import batch, db, jobs, patterns, services, textops
from .errors import UserError, not_found
from .library import natural_key

log = logging.getLogger(__name__)

# Everything a PageSummary needs, including the current text for the count of
# uncertain marks.
_SUMMARY_SQL = """
SELECT p.*, d.name AS document_name, v.text AS text,
       (SELECT COUNT(*) FROM versions WHERE page_id = p.id) AS version_count,
       j.status AS job_status, j.batch AS job_batch
FROM pages p
JOIN documents d ON d.id = p.document_id
LEFT JOIN versions v ON v.id = p.current_version_id
LEFT JOIN jobs j ON j.id = (SELECT MAX(id) FROM jobs WHERE page_id = p.id)
"""


def _ids(values: list[int]) -> str:
    return json.dumps(values)


def uncertain_counts(rows: list[sqlite3.Row], settings: dict) -> list[int]:
    """The number of uncertain marks in the text of each row."""
    try:
        return textops.count_uncertain([row["text"] or "" for row in rows], settings["uncertain_regex"])
    except patterns.TooSlow:
        log.warning("The pattern that marks uncertain text takes too long, so no marks are counted.")
        return [0] * len(rows)


# --- Order ------------------------------------------------------------------

def document_order() -> dict[int, int]:
    """{document id: position} in library order."""
    rows = sorted(db.all_rows("SELECT id, path FROM documents"),
                  key=lambda row: natural_key(row["path"]))
    return {row["id"]: position for position, row in enumerate(rows)}


def in_library_order(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Sort rows that have document_id and page_number."""
    order = document_order()
    return sorted(rows, key=lambda row: (order[row["document_id"]], row["page_number"]))


# --- Documents --------------------------------------------------------------

def documents(document_id: int | None = None) -> list[dict]:
    """queue_count and batch_count: pages that wait or are being worked on.
    sendable_count: new pages that could be sent now."""
    where, args = ("", ()) if document_id is None else ("WHERE {} = ?", (document_id,))
    rows = db.all_rows("SELECT * FROM documents " + where.format("id"), args)
    counts: dict[int, dict] = {}
    for row in db.all_rows("SELECT document_id, status, COUNT(*) AS n FROM pages "
                           + where.format("document_id") + " GROUP BY document_id, status", args):
        counts.setdefault(row["document_id"], {})[row["status"]] = row["n"]
    # The number of the first page that is not corrected yet. The second
    # query replaces the answers of the first where it has one.
    first = "SELECT document_id, MIN(page_number) AS number FROM pages {} GROUP BY document_id"
    open_pages = (where.format("document_id") + " AND " if where else "WHERE ") + "status != 'corrected'"
    continue_at = {row["document_id"]: row["number"]
                   for condition in (where.format("document_id"), open_pages)
                   for row in db.all_rows(first.format(condition), args)}
    page_filter = " AND p.document_id = ?" if where else ""
    busy = {row["document_id"]: row for row in db.all_rows(
        "SELECT p.document_id, SUM(j.batch = 0) AS queue, SUM(j.batch != 0) AS batch "
        "FROM jobs j JOIN pages p ON p.id = j.page_id "
        f"WHERE j.status IN ('queued', 'running'){page_filter} GROUP BY p.document_id", args)}
    sendable = {row["document_id"]: row["n"] for row in db.all_rows(
        "SELECT p.document_id, COUNT(*) AS n FROM pages p WHERE p.status = 'new' AND p.missing = 0 "
        "AND p.id NOT IN (SELECT page_id FROM jobs WHERE status IN ('queued', 'running'))"
        f"{page_filter} GROUP BY p.document_id", args)}
    return [{
        "id": row["id"], "path": row["path"], "kind": row["kind"], "name": row["name"],
        "page_count": row["page_count"], "missing": bool(row["missing"]),
        "preprocess": db.loads(row["preprocess"]),
        "counts": {"new": 0, "transcribed": 0, "corrected": 0, **counts.get(row["id"], {})},
        "continue_page_number": continue_at.get(row["id"], 1),
        "queue_count": busy[row["id"]]["queue"] if row["id"] in busy else 0,
        "batch_count": busy[row["id"]]["batch"] if row["id"] in busy else 0,
        "sendable_count": sendable.get(row["id"], 0),
    } for row in sorted(rows, key=lambda row: natural_key(row["path"]))]


def document(document_id: int) -> dict:
    services.get_document(document_id)
    return documents(document_id)[0]


# --- Pages ------------------------------------------------------------------

def _summaries(rows: list[sqlite3.Row], settings: dict) -> list[dict]:
    return [_summary(row, count) for row, count in zip(rows, uncertain_counts(rows, settings))]


def _summary(row: sqlite3.Row, uncertain_count: int) -> dict:
    return {
        "id": row["id"], "document_id": row["document_id"], "document_name": row["document_name"],
        "page_number": row["page_number"], "source_file": row["source_file"],
        "status": row["status"], "style": row["style"], "is_example": bool(row["is_example"]),
        "missing": bool(row["missing"]), "current_version_id": row["current_version_id"],
        "version_count": row["version_count"], "uncertain_count": uncertain_count,
        "job_status": row["job_status"] if row["job_status"] in ("queued", "running", "error") else None,
        "job_batch": row["job_status"] in ("queued", "running") and bool(row["job_batch"]),
    }


def page_summaries(page_ids: list[int], settings: dict) -> list[dict]:
    """Summaries in the order of `page_ids`."""
    rows = db.all_rows(_SUMMARY_SQL + "WHERE p.id IN (SELECT value FROM json_each(?))",
                       (_ids(page_ids),))
    by_id = {row["id"]: row for row in rows}
    return _summaries([by_id[page_id] for page_id in page_ids if page_id in by_id], settings)


def document_pages(document_id: int) -> list[dict]:
    rows = db.all_rows(_SUMMARY_SQL + "WHERE p.document_id = ? ORDER BY p.page_number", (document_id,))
    return _summaries(rows, db.get_settings())


def _matching_pages(conditions: list[str], args: list, uncertain: bool, settings: dict) -> list:
    """Light rows of all pages that match, in library order."""
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    text, join = ("v.text", "JOIN versions v ON v.id = p.current_version_id") if uncertain else ("NULL", "")
    rows = db.all_rows(f"SELECT p.id, p.document_id, p.page_number, {text} AS text "
                       f"FROM pages p {join} {where}", args)
    if uncertain:
        try:
            counts = textops.count_uncertain([row["text"] for row in rows], settings["uncertain_regex"])
        except patterns.TooSlow:
            raise UserError("The pattern that marks uncertain text takes too long on your pages. "
                            "Change it in the settings.") from None
        rows = [row for row, count in zip(rows, counts) if count]
    return in_library_order(rows)


def list_pages(*, document_id: int | None, status: str | None, style: str | None,
               is_example: bool | None, has_uncertain: bool, limit: int, offset: int) -> dict:
    conditions, args = [], []
    for column, value in (("document_id", document_id), ("status", status or None),
                          ("is_example", is_example)):
        if value is not None:
            conditions.append(f"p.{column} = ?")
            args.append(value)
    if style:
        conditions.append("p.style = ?")
        args.append("" if style == services.NO_STYLE else style)
    settings = db.get_settings()
    rows = _matching_pages(conditions, args, has_uncertain, settings)
    chosen = [row["id"] for row in rows[offset:offset + limit]]
    return {"total": len(rows), "pages": page_summaries(chosen, settings)}


def next_page(after: int | None, filter_name: str) -> int | None:
    """The next other page that matches, in library order, wrapping around."""
    conditions = {"review": ["p.status = 'transcribed'"], "new": ["p.status = 'new'"],
                  "uncertain": []}[filter_name]
    rows = _matching_pages(conditions, [], filter_name == "uncertain", db.get_settings())
    if after is None:
        return rows[0]["id"] if rows else None
    page = services.get_page(after)
    rows = [row for row in rows if row["id"] != after]
    order = document_order()
    position = (order[page["document_id"]], page["page_number"])
    for row in rows:
        if (order[row["document_id"]], row["page_number"]) > position:
            return row["id"]
    return rows[0]["id"] if rows else None


def page_at(document_id: int, number: int) -> int:
    """The page of a document with this number, or the nearest one it has."""
    services.get_document(document_id)
    number = min(max(number, 1), 10 ** 9)
    row = db.one_row("SELECT id FROM pages WHERE document_id = ? "
                     "ORDER BY ABS(page_number - ?), page_number LIMIT 1", (document_id, number))
    if row is None:
        raise not_found("page")
    return row["id"]


def _neighbour(page: sqlite3.Row, forward: bool) -> int | None:
    """The page before or after this one in library order. At the end of a
    document that is a page of the document before or after it."""
    comparison, direction = (">", "ASC") if forward else ("<", "DESC")
    sql = (f"SELECT id FROM pages WHERE document_id = ? AND page_number {comparison} ? "
           f"ORDER BY page_number {direction} LIMIT 1")
    row = db.one_row(sql, (page["document_id"], page["page_number"]))
    if row is None:
        ids = list(document_order())
        at = ids.index(page["document_id"])
        beyond = float("-inf") if forward else float("inf")
        for document_id in ids[at + 1:] if forward else reversed(ids[:at]):
            row = db.one_row(sql, (document_id, beyond))
            if row is not None:
                break
    return row["id"] if row else None


def page_detail(page_id: int) -> dict:
    page = services.get_page(page_id)
    document_row = services.get_document(page["document_id"])
    settings = db.get_settings()
    return {
        **page_summaries([page_id], settings)[0],
        "document": {key: document_row[key] for key in ("id", "name", "path", "kind", "page_count")},
        "prev_page_id": _neighbour(page, forward=False),
        "next_page_id": _neighbour(page, forward=True),
        "versions": page_versions(page, settings),
        "preprocess": {
            "effective": services.effective_params(page, document_row, settings),
            "page": db.loads(page["preprocess"]),
            "document": db.loads(document_row["preprocess"]),
            "global": settings["preprocess"],
        },
        "job": _latest_job(page_id),
    }


def _latest_job(page_id: int) -> dict | None:
    """batch_sent: the batch of the page has been made, so the page cannot be
    sent at once any more. note: why the page has to wait."""
    job = db.one_row("SELECT id, status, error, version_id, batch FROM jobs WHERE page_id = ? "
                     "ORDER BY id DESC LIMIT 1", (page_id,))
    if job is None:
        return None
    batch_job = bool(job["batch"]) and job["status"] in ("queued", "running")
    return {**dict(job), "batch": batch_job, "batch_sent": batch_job and job["status"] == "running",
            "note": jobs.pause_note() if job["status"] == "queued" and not batch_job else None}


# --- Versions ---------------------------------------------------------------

def _version_metas(rows: list[sqlite3.Row], page: sqlite3.Row, settings: dict) -> list[dict]:
    reference = _reference(page)
    return [{
        "id": row["id"], "page_id": row["page_id"], "number": row["number"], "source": row["source"],
        "model": row["model"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "edited": row["text"] != row["original_text"],
        "is_current": row["id"] == page["current_version_id"],
        "prompt_id": row["prompt_id"],
        "example_count": len(db.loads(row["example_page_ids"], [])),
        "uncertain_count": uncertain_count,
        "cer": None if reference is None else services.version_cer(row, reference, settings),
    } for row, uncertain_count in zip(rows, uncertain_counts(rows, settings))]


def _reference(page: sqlite3.Row) -> str | None:
    """The corrected text that versions are measured against."""
    if page["status"] != "corrected":
        return None
    return services.get_version(page["current_version_id"])["text"]


def page_versions(page: sqlite3.Row, settings: dict) -> list[dict]:
    rows = db.all_rows("SELECT * FROM versions WHERE page_id = ? ORDER BY number", (page["id"],))
    return _version_metas(rows, page, settings)


def version_detail(version_id: int) -> dict:
    row = services.get_version(version_id)
    page = services.get_page(row["page_id"])
    prompt = db.one_row("SELECT text FROM prompts WHERE id = ?", (row["prompt_id"],))
    return {
        **_version_metas([row], page, db.get_settings())[0],
        "text": row["text"], "original_text": row["original_text"],
        "params": db.loads(row["params"]),
        "example_page_ids": db.loads(row["example_page_ids"], []),
        "usage": db.loads(row["usage"]),
        "prompt_text": prompt["text"] if prompt else None,
    }


def diff(a: str, b: str) -> dict:
    (a_text, a_label), (b_text, b_label) = _diff_side(a), _diff_side(b)
    return {"ops": textops.word_diff(a_text, b_text), "a_label": a_label, "b_label": b_label,
            "cer": textops.cer(a_text, b_text, db.get_settings()["uncertain_regex"])}


def _diff_side(reference: str) -> tuple[str, str]:
    match = re.fullmatch(r"([0-9]{1,18})(:original)?", reference)
    if not match:
        raise UserError("Choose two versions to compare.")
    version = services.get_version(int(match[1]))
    if match[2]:
        return version["original_text"], f"Version {version['number']} before editing"
    return version["text"], f"Version {version['number']}"


# --- Examples overview ------------------------------------------------------

def examples_overview() -> dict:
    settings = db.get_settings()
    rows = in_library_order(db.all_rows(
        "SELECT p.id, p.document_id, p.page_number, c.text AS reference, m.source, m.text, "
        "m.original_text, m.number, m.example_page_ids "
        "FROM pages p JOIN versions c ON c.id = p.current_version_id "
        "LEFT JOIN versions m ON m.id = (SELECT id FROM versions WHERE page_id = p.id "
        "AND source = 'model' ORDER BY number DESC LIMIT 1) "
        "WHERE p.status = 'corrected'"))
    pages = page_summaries([row["id"] for row in rows], settings)
    styles: dict[str, dict] = {}
    for page, row in zip(pages, rows):
        measured = row["number"] is not None
        page["model_cer"] = services.version_cer(row, row["reference"], settings) if measured else None
        page["model_version_number"] = row["number"]
        page["model_example_count"] = len(db.loads(row["example_page_ids"], [])) if measured else None
        style = styles.setdefault(page["style"], {"corrected": 0, "examples": 0, "cers": []})
        style["corrected"] += 1
        style["examples"] += page["is_example"]
        if measured:
            style["cers"].append(page["model_cer"])
    return {
        "pages": pages,
        "styles": [{"style": name, "corrected": style["corrected"], "examples": style["examples"],
                    "mean_cer": sum(style["cers"]) / len(style["cers"]) if style["cers"] else None,
                    "measured": len(style["cers"])}
                   for name, style in sorted(styles.items(), key=lambda item: natural_key(item[0]))],
        "max_examples": settings["max_examples"],
    }


def styles() -> list[str]:
    rows = db.all_rows("SELECT DISTINCT style FROM pages WHERE style != ''")
    return sorted((row["style"] for row in rows), key=natural_key)


# --- Search -----------------------------------------------------------------

def search(query: str, case_sensitive: bool, limit: int, document_id: int | None = None) -> dict:
    where, args = ("", ()) if document_id is None else ("WHERE p.document_id = ?", (document_id,))
    if document_id is not None:
        services.get_document(document_id)
    if not query:
        return {"total": 0, "truncated": False, "matches": []}
    rows = in_library_order(db.all_rows(
        "SELECT p.id, p.document_id, p.page_number, v.id AS version_id, v.text, "
        "d.name AS document_name FROM pages p JOIN documents d ON d.id = p.document_id "
        f"JOIN versions v ON v.id = p.current_version_id {where}", args))
    try:
        total, found = patterns.search(unicodedata.normalize("NFC", query), case_sensitive,
                                       [row["text"] for row in rows], limit)
    except patterns.InvalidPattern as error:
        raise UserError(f"The search pattern is not valid: {error}.") from None
    except patterns.TooSlow:
        raise UserError("The search takes too long. Use a simpler pattern.") from None
    return {"total": total, "truncated": total > len(found), "matches": [{
        "page_id": rows[index]["id"], "document_id": rows[index]["document_id"],
        "document_name": rows[index]["document_name"], "page_number": rows[index]["page_number"],
        "version_id": rows[index]["version_id"], "line_number": number, "line": line, "spans": spans,
    } for index, number, line, spans in found]}


# --- Prompts and jobs -------------------------------------------------------

def prompts() -> dict:
    rows = db.all_rows("SELECT id, created_at, substr(text, 1, 120) AS preview "
                       "FROM prompts ORDER BY id DESC")
    return {**dict(db.active_prompt()), "history": [dict(row) for row in rows]}


def jobs_summary() -> dict:
    """The queue. Pages in batches are counted apart from the others. A page
    counts as failed only while its latest job is the one that failed."""
    counts = {"queued": 0, "running": 0, "batch": 0, "done": 0, "error": 0, "cancelled": 0}
    for row in db.all_rows("SELECT status, batch, COUNT(*) AS n FROM jobs WHERE status != 'error' "
                           "GROUP BY status, batch"):
        waiting = row["status"] in ("queued", "running")
        counts["batch" if waiting and row["batch"] else row["status"]] += row["n"]
    source = ("FROM jobs j JOIN pages p ON p.id = j.page_id "
              "JOIN documents d ON d.id = p.document_id WHERE j.status = ")
    failed = f"{source} 'error' AND j.id = (SELECT MAX(id) FROM jobs WHERE page_id = j.page_id)"
    counts["error"] = db.one_row(f"SELECT COUNT(*) {failed}")[0]
    running = db.all_rows("SELECT j.id, j.page_id, d.name AS document_name, p.page_number, "
                          f"j.started_at {source} 'running' AND j.batch = 0 ORDER BY j.id")
    errors = db.all_rows("SELECT j.id, j.page_id, d.name AS document_name, p.page_number, j.error, "
                         f"j.finished_at {failed} ORDER BY j.finished_at DESC, j.id DESC LIMIT 100")
    return {"counts": counts, "active": counts["queued"] + counts["running"] + counts["batch"] > 0,
            "running": [dict(row) for row in running], "errors": [dict(row) for row in errors],
            "pause_note": jobs.pause_note(), **batch.summary()}

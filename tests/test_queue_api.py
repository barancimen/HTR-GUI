"""What the API says about pages that wait, are being worked on or failed."""

import pytest

from htr import db, gemini, jobs


@pytest.fixture
def api(library_client, monkeypatch):
    """Without a key the queue stands still, so each test decides what it holds."""
    monkeypatch.delenv("HTR_FAKE_MODEL")
    return library_client


@pytest.fixture
def ids(api):
    """Three pages of book.pdf, then three of notes."""
    return [page["id"] for page in api.get("/api/pages").json()["pages"]]


def add_job(page_id, status, batch=0, sent=False):
    with db.tx() as conn:
        batch_id = None
        if sent:
            batch_id = conn.execute("INSERT INTO batches (token, status, model, created_at) "
                                    "VALUES (hex(randomblob(8)), 'waiting', 'm', ?)", (db.now(),)).lastrowid
        conn.execute("INSERT INTO jobs (page_id, status, batch, batch_id, error, created_at, finished_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (page_id, status, batch, batch_id, "It failed." if status == "error" else None,
                      db.now(), db.now()))


def test_summary_counts_pages_in_batches_apart(api, ids):
    assert api.get("/api/jobs").json() == {
        "counts": {"queued": 0, "running": 0, "batch": 0, "done": 0, "error": 0, "cancelled": 0},
        "active": False, "running": [], "errors": [], "pause_note": None, "batches": [], "batch_note": None}
    add_job(ids[0], "queued", batch=1)
    add_job(ids[1], "running", batch=1, sent=True)
    summary = api.get("/api/jobs").json()
    assert (summary["counts"]["batch"], summary["active"], summary["pause_note"]) == (2, True, None)
    assert (summary["counts"]["queued"], summary["counts"]["running"], summary["running"]) == (0, 0, [])
    add_job(ids[2], "queued")
    add_job(ids[3], "queued")
    add_job(ids[4], "running")
    add_job(ids[5], "cancelled")
    summary = api.get("/api/jobs").json()
    assert summary["counts"] == {"queued": 2, "running": 1, "batch": 2, "done": 0, "error": 0, "cancelled": 1}
    assert [job["page_id"] for job in summary["running"]] == [ids[4]]
    assert summary["pause_note"] == jobs.pause_note()
    assert "no Gemini API key" in summary["pause_note"]


def test_only_the_latest_failure_of_a_page_counts(api, ids):
    for status in ("error", "error"):
        add_job(ids[0], status)
    add_job(ids[1], "error", batch=1, sent=True)
    add_job(ids[2], "error")
    add_job(ids[2], "done")
    add_job(ids[3], "error")
    add_job(ids[3], "queued")
    summary = api.get("/api/jobs").json()
    assert summary["counts"]["error"] == 2
    assert [job["page_id"] for job in summary["errors"]] == [ids[1], ids[0]]
    assert (summary["counts"]["done"], summary["counts"]["queued"]) == (1, 1)

"""What the API says about pages that wait, are being worked on or failed."""

import pytest

from htr import db, jobs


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


def test_pages_say_how_they_are_being_worked_on(api, ids):
    add_job(ids[0], "running")
    add_job(ids[1], "queued")
    add_job(ids[2], "queued", batch=1)
    add_job(ids[3], "running", batch=1, sent=True)
    add_job(ids[4], "done", batch=1, sent=True)
    add_job(ids[5], "error", batch=1, sent=True)
    expected = [("running", False), ("queued", False), ("queued", True), ("running", True),
                (None, False), ("error", False)]
    pages = api.get("/api/pages").json()["pages"]
    assert [(page["job_status"], page["job_batch"]) for page in pages] == expected
    grid = [page for document in api.get("/api/documents").json()
            for page in api.get(f"/api/documents/{document['id']}").json()["pages"]]
    assert grid == pages

    found = [api.get(f"/api/pages/{id_}").json()["job"] for id_ in ids]
    assert set(found[0]) == {"id", "status", "error", "version_id", "batch", "batch_sent", "note"}
    assert [job["status"] for job in found] == ["running", "queued", "queued", "running", "done", "error"]
    assert [(job["batch"], job["batch_sent"]) for job in found] == [
        (False, False), (False, False), (True, False), (True, True), (False, False), (False, False)]
    note = jobs.pause_note()
    assert note and [job["note"] for job in found] == [None, note, None, None, None, None]
    # Asked for at once, a page leaves the wait for a batch.
    jobs.enqueue([ids[2]], priority=1)
    job = api.get(f"/api/pages/{ids[2]}").json()["job"]
    assert (job["status"], job["batch"], job["note"]) == ("queued", False, note)


def test_documents_count_pages_in_the_queue_and_pages_to_send(api, ids, scans):
    def counts():
        documents = api.get("/api/documents").json()
        for document in documents:
            single = api.get(f"/api/documents/{document['id']}").json()
            assert {key: single[key] for key in document} == document
        return [(document["queue_count"], document["batch_count"], document["sendable_count"])
                for document in documents]

    assert counts() == [(0, 0, 3), (0, 0, 3)]
    add_job(ids[0], "running")
    add_job(ids[1], "queued")
    add_job(ids[3], "queued", batch=1)
    add_job(ids[4], "running", batch=1, sent=True)
    add_job(ids[5], "error")  # can be sent again
    assert counts() == [(2, 0, 1), (0, 2, 1)]
    assert jobs.enqueue(ids) and counts() == [(3, 0, 0), (1, 2, 0)]
    jobs.cancel_queued()
    api.post(f"/api/pages/{ids[2]}/versions", json={"text": "typed"})
    (scans / "notes" / "img10.png").unlink()
    api.post("/api/library/scan")
    assert counts() == [(1, 0, 1), (0, 1, 1)]

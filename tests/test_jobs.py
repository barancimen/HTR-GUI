import asyncio
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from htr import config, db, gemini, imaging, jobs, lock


@pytest.fixture
def page_ids(library_client):
    return [page["id"] for page in library_client.get("/api/pages").json()["pages"]]


@pytest.fixture
def idle_pages(database, scans):
    """Pages in the library while no dispatcher is running."""
    from htr import library
    library.scan(scans)
    return [row["id"] for row in database.all_rows("SELECT id FROM pages ORDER BY id")]


def statuses():
    return [row["status"] for row in db.all_rows("SELECT status FROM jobs ORDER BY id")]


def test_transcription_is_stored(library_client, page_ids, wait_for_jobs):
    answer = library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]}).json()
    assert (answer["queued"], answer["skipped"]) == (1, 0)
    summary = wait_for_jobs()
    assert summary["counts"] == {"queued": 0, "running": 0, "done": 1, "error": 0, "cancelled": 0}
    job = library_client.get(f"/api/jobs/{answer['job_ids'][0]}").json()
    assert set(job) == {"id", "page_id", "status", "error", "version_id"}
    assert (job["status"], job["page_id"], job["error"]) == ("done", page_ids[0], None)
    version = library_client.get(f"/api/versions/{job['version_id']}").json()
    assert (version["source"], version["number"], version["is_current"]) == ("model", 1, True)
    assert version["model"] == "gemini-3.1-flash-lite"
    assert "| book.pdf | p. 1]" in version["text"]
    assert version["uncertain_count"] == 3
    assert version["usage"]["total_tokens"] > 0
    assert version["params"]["settings"]["model"] == "gemini-3.1-flash-lite"
    assert version["params"]["preprocess"]["clahe"] is True
    assert version["prompt_text"].startswith("You transcribe")
    page = library_client.get(f"/api/pages/{page_ids[0]}").json()
    assert (page["status"], page["job_status"]) == ("transcribed", None)
    assert page["job"]["version_id"] == version["id"]


def test_failing_job_leaves_the_queue_working(library_client, page_ids, wait_for_jobs):
    default = library_client.get("/api/prompt").json()["default_text"]
    library_client.put("/api/prompt", json={"text": "FAKE_ERROR"})
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:2]})
    summary = wait_for_jobs()
    assert summary["counts"]["error"] == 2
    assert "FAKE_ERROR" in summary["errors"][0]["error"]
    assert set(summary["errors"][0]) == {
        "id", "page_id", "document_name", "page_number", "error", "finished_at"}
    page = library_client.get(f"/api/pages/{page_ids[0]}").json()
    assert (page["status"], page["job_status"], page["versions"]) == ("new", "error", [])

    library_client.put("/api/prompt", json={"text": default})
    assert library_client.post("/api/jobs/retry-errors").json() == {"queued": 2}
    summary = wait_for_jobs()
    assert (summary["counts"]["done"], summary["counts"]["error"]) == (2, 0)
    assert library_client.post("/api/jobs/clear").json() == {"cleared": 2}
    assert library_client.get("/api/jobs").json()["counts"]["done"] == 0


def test_unexpected_exception_becomes_a_job_error(library_client, page_ids, wait_for_jobs, monkeypatch):
    real = gemini.transcribe
    calls = []

    async def sometimes(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("surprise")
        return await real(**kwargs)
    monkeypatch.setattr(gemini, "transcribe", sometimes)
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:3]})
    counts = wait_for_jobs()["counts"]
    assert (counts["done"], counts["error"]) == (2, 1)


def test_missing_scan_gives_a_readable_error(library_client, scans, page_ids, wait_for_jobs):
    (scans / "book.pdf").unlink()
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    assert "book.pdf is not in the scans folder" in wait_for_jobs()["errors"][0]["error"]


def test_pages_with_a_waiting_job_are_skipped(idle_pages):
    assert len(jobs.enqueue([idle_pages[0], idle_pages[0], idle_pages[1]])) == 2
    assert jobs.enqueue(idle_pages[:2]) == []
    assert len(jobs.enqueue(idle_pages[:3])) == 1


def test_order_is_priority_then_age(idle_pages):
    first, second, third = jobs.enqueue(idle_pages[:3])
    fourth, = jobs.enqueue(idle_pages[3:4], priority=1)
    jobs.enqueue(idle_pages[2:3], priority=1)  # already waiting, so it moves up
    assert [jobs._claim(0)["id"] for _ in range(4)] == [third, fourth, first, second]
    assert jobs._claim(0) is None


def test_claim_respects_concurrency(idle_pages):
    jobs.enqueue(idle_pages)
    db.save_settings({"concurrency": 2})
    assert jobs._claim(2) is None
    assert jobs._claim(1) is not None


def test_cancel_only_touches_waiting_jobs(idle_pages):
    jobs.enqueue(idle_pages[:3])
    jobs._claim(0)
    assert jobs.cancel_queued() == 2
    assert statuses() == ["running", "cancelled", "cancelled"]


def test_retry_only_takes_pages_whose_latest_job_failed(idle_pages):
    a, b = idle_pages[:2]
    with db.tx() as conn:
        for page, status in ((a, "error"), (a, "done"), (b, "error"), (b, "error")):
            conn.execute("INSERT INTO jobs (page_id, status, created_at) VALUES (?, ?, '')", (page, status))
    assert jobs.retry_errors() == 1
    assert [tuple(row) for row in db.all_rows("SELECT page_id, status FROM jobs ORDER BY id")] == [
        (a, "done"), (b, "queued")]


def test_jobs_left_over_from_the_last_run_are_finished(idle_pages):
    from fastapi.testclient import TestClient
    from htr.app import create_app
    jobs.enqueue(idle_pages[:2])
    jobs._claim(0)
    assert statuses() == ["running", "queued"]
    with TestClient(create_app()) as client:
        deadline = time.monotonic() + 20
        while client.get("/api/jobs").json()["active"] and time.monotonic() < deadline:
            time.sleep(0.05)
    assert statuses() == ["done", "done"]


def test_stopping_in_the_middle_loses_nothing(idle_pages, monkeypatch):
    from fastapi.testclient import TestClient
    from htr.app import create_app
    real = gemini.transcribe

    async def never(**kwargs):
        await asyncio.sleep(3600)
    monkeypatch.setattr(gemini, "transcribe", never)
    with TestClient(create_app()) as client:
        client.post("/api/transcribe", json={"page_ids": idle_pages[:1]})
        deadline = time.monotonic() + 10
        while not client.get("/api/jobs").json()["running"] and time.monotonic() < deadline:
            time.sleep(0.02)
    assert statuses() == ["running"]
    monkeypatch.setattr(gemini, "transcribe", real)
    with TestClient(create_app()) as client:
        deadline = time.monotonic() + 20
        while client.get("/api/jobs").json()["active"] and time.monotonic() < deadline:
            time.sleep(0.05)
    assert statuses() == ["done"]


def test_second_app_leaves_the_data_folder_alone(idle_pages):
    def start(port):
        return subprocess.run([sys.executable, "-m", "htr"], cwd=config.ROOT, capture_output=True, text=True,
                              timeout=60, env={**os.environ, "HTR_PORT": str(port), "HTR_HOST": "127.0.0.1"})
    jobs.enqueue(idle_pages[:1])
    jobs._claim(0)
    lock.take()
    try:
        second = start(0)
    finally:
        lock.release()
    assert (second.returncode, second.stdout) == (1, "")
    assert second.stderr.startswith("The app is already running with the data folder")
    assert statuses() == ["running"]
    with socket.create_server(("127.0.0.1", 0)) as server:  # it gets as far as the port, which is taken
        assert "already running" not in start(server.getsockname()[1]).stderr


def test_concurrency_limit_and_change_while_running(library_client, page_ids, wait_for_jobs, monkeypatch):
    library_client.put("/api/settings", json={"concurrency": 1})
    running, highest = 0, []
    real = gemini.transcribe

    async def counted(**kwargs):
        nonlocal running
        running += 1
        highest.append(running)
        try:
            return await real(**kwargs)
        finally:
            running -= 1
    monkeypatch.setattr(gemini, "transcribe", counted)
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:2]})
    wait_for_jobs()
    assert max(highest) == 1
    library_client.put("/api/settings", json={"concurrency": 3})
    library_client.post("/api/transcribe", json={"page_ids": page_ids})
    wait_for_jobs()
    assert 2 <= max(highest) <= 3


def test_rendering_does_not_block_the_server(library_client, page_ids, wait_for_jobs, monkeypatch):
    release, started = threading.Event(), threading.Event()
    real = imaging.render_processed

    def slow(*args, **kwargs):
        started.set()
        release.wait(20)
        return real(*args, **kwargs)
    monkeypatch.setattr(imaging, "render_processed", slow)
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    assert started.wait(10)
    summary = library_client.get("/api/jobs").json()
    release.set()
    assert summary["running"][0]["page_id"] == page_ids[0]
    assert set(summary["running"][0]) == {"id", "page_id", "document_name", "page_number", "started_at"}
    wait_for_jobs()


def correct(client, page_id, text="hello", **changes):
    client.post(f"/api/pages/{page_id}/versions", json={"text": text})
    return client.patch(f"/api/pages/{page_id}",
                        json={"status": "corrected", "is_example": True, **changes})


def test_examples_are_sent(library_client, page_ids, wait_for_jobs, monkeypatch):
    sent = []
    real = gemini.transcribe

    async def record(**kwargs):
        sent.append(kwargs)
        return await real(**kwargs)
    monkeypatch.setattr(gemini, "transcribe", record)
    correct(library_client, page_ids[1], "see [Illustration: a cat]")
    correct(library_client, page_ids[3], "other")
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    wait_for_jobs()
    assert [example.text for example in sent[0]["examples"]] == ["see [Illustration: a cat]", "other"]
    assert all(example.image_jpeg.startswith(b"\xff\xd8") for example in sent[0]["examples"])
    version = library_client.get(f"/api/pages/{page_ids[0]}").json()["versions"][0]
    assert version["example_count"] == 2
    assert library_client.get(f"/api/versions/{version['id']}").json()["example_page_ids"] == [
        page_ids[1], page_ids[3]]


def test_unreadable_example_is_left_out(library_client, scans, page_ids, wait_for_jobs):
    correct(library_client, page_ids[3])
    correct(library_client, page_ids[4])
    (scans / "notes" / "img1.png").unlink()
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    assert wait_for_jobs()["counts"]["done"] == 1
    version = library_client.get(f"/api/pages/{page_ids[0]}").json()["versions"][0]
    assert library_client.get(f"/api/versions/{version['id']}").json()["example_page_ids"] == [page_ids[4]]


def test_model_version_of_a_corrected_page_is_only_measured(library_client, page_ids, wait_for_jobs):
    correct(library_client, page_ids[0], "my text")
    current = library_client.get(f"/api/pages/{page_ids[0]}").json()["current_version_id"]
    library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    wait_for_jobs()
    page = library_client.get(f"/api/pages/{page_ids[0]}").json()
    assert (page["status"], page["current_version_id"]) == ("corrected", current)
    assert len(page["versions"]) == 2
    assert page["versions"][0]["cer"] == 0 and page["versions"][1]["cer"] > 0


def test_what_to_transcribe(library_client, scans, page_ids, wait_for_jobs):
    post = lambda **body: library_client.post("/api/transcribe", json=body)
    document_id = library_client.get("/api/documents").json()[0]["id"]
    assert post(document_id=document_id, only_new=False).json()["queued"] == 3
    wait_for_jobs()
    assert post(document_id=document_id, only_new=True).json()["queued"] == 0
    assert post(all_new=True, priority=True).json()["queued"] == 3
    wait_for_jobs()
    assert post().status_code == 400
    assert post(all_new=True, document_id=document_id).status_code == 400
    assert post(page_ids=[999]).status_code == 404
    assert post(document_id=999).status_code == 404
    (scans / "book.pdf").unlink()
    library_client.post("/api/library/scan")
    assert post(page_ids=page_ids[:1]).status_code == 400
    answer = post(page_ids=page_ids[2:4]).json()
    assert (answer["queued"], answer["skipped"]) == (1, 1)
    wait_for_jobs()


def test_credential_is_required(library_client, page_ids, monkeypatch):
    monkeypatch.delenv("HTR_FAKE_MODEL")
    response = library_client.post("/api/transcribe", json={"page_ids": page_ids[:1]})
    assert response.status_code == 400
    assert "API key" in response.json()["detail"]
    assert library_client.post("/api/jobs/retry-errors").status_code == 400
    assert library_client.get("/api/jobs").json()["active"] is False

"""Batches, against a made-up Google."""

import base64
import json
import sqlite3
import threading
import time

import pytest
from google import genai
from google.genai import errors, types

from htr import batch, config, db, gemini, jobs, library, services
from htr.errors import UserError


class Remote(batch.FakeGoogle):
    """The made-up Google, with failures on request and a list of the calls."""
    SECONDS = 0.0

    def __init__(self):
        self.created, self.uploads, self.deleted = [], [], []
        self.create_error = None
        self.starts_anyway = False
        self.fixed_state = None
        self.content = None

    def upload(self, path, mime_type):
        answer = super().upload(path, mime_type)
        self.uploads.append((answer[0], mime_type))
        return answer

    def create(self, model, file_name, token):
        if self.create_error and not self.starts_anyway:
            raise self.create_error
        self.created.append(token)
        name = super().create(model, file_name, token)
        if self.create_error:
            raise self.create_error
        return name

    def state(self, name):
        return self.fixed_state or super().state(name)

    def download(self, file_name):
        return super().download(file_name) if self.content is None else self.content

    def delete_file(self, name):
        self.deleted.append(name)
        super().delete_file(name)


@pytest.fixture
def remote(monkeypatch):
    remote = Remote()
    monkeypatch.setattr(batch, "_google", lambda: remote)
    return remote


@pytest.fixture
def pages(database, scans):
    """Pages in the library while nothing works on the queue."""
    library.scan(scans)
    batch.recover()
    return [row["id"] for row in db.all_rows("SELECT id FROM pages ORDER BY id")]


def job_rows():
    return [dict(row) for row in db.all_rows("SELECT * FROM jobs ORDER BY id")]


def statuses():
    return [row["status"] for row in job_rows()]


def batch_rows():
    return [dict(row) for row in db.all_rows("SELECT * FROM batches ORDER BY id")]


def api_error(code, message="no"):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": "X"}})


def test_through_the_api(library_client, wait_for_jobs):
    ids = [page["id"] for page in library_client.get("/api/pages").json()["pages"]]
    answer = library_client.post("/api/transcribe", json={"page_ids": ids[:3], "batch": True}).json()
    assert answer["queued"] == 3
    wait_for_jobs()
    # The batch itself ends a moment after its last page.
    deadline = time.monotonic() + 30
    while (summary := library_client.get("/api/jobs").json())["batches"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert summary["counts"]["done"] == 3
    assert (summary["batches"], summary["batch_note"]) == ([], None)
    version = library_client.get(f"/api/pages/{ids[0]}").json()
    assert (version["status"], len(version["versions"])) == ("transcribed", 1)
    assert list((config.data_dir() / "batches").iterdir()) == []


def test_answers_are_stored_with_their_page(pages, remote):
    jobs.enqueue(pages[:3], batch=True)
    assert jobs._claim(0) is None  # the normal queue leaves them alone
    batch._work()
    assert statuses() == ["running"] * 3
    jobs._recover()  # nor does a restart send them another time
    assert statuses() == ["running"] * 3
    batch._work()
    assert statuses() == ["done"] * 3
    row, = batch_rows()
    assert row["status"] == "done"
    assert sorted(remote.deleted) == sorted(name for name, _ in remote.uploads)
    version = db.one_row("SELECT * FROM versions WHERE page_id = ?", (pages[1],))
    assert "| book.pdf | p. 2]" in version["text"]
    assert json.loads(version["usage"])["total_tokens"] > 0
    assert json.loads(version["params"])["settings"]["model"] == version["model"]


def test_examples_are_uploaded_once(pages, remote):
    services.add_version(pages[0], "An example", "manual")
    services.update_page(pages[0], {"status": "corrected", "is_example": True})
    jobs.enqueue(pages[1:4], batch=True)
    batch._work()
    assert [kind for _, kind in remote.uploads] == ["image/jpeg", "application/jsonl"]
    lines = remote._path(remote.uploads[1][0]).read_text().splitlines()
    request = json.loads(lines[0])["request"]
    example, text, page = request["contents"]
    assert example["parts"][0]["fileData"]["fileUri"].endswith(remote.uploads[0][0])
    assert "inlineData" not in example["parts"][0]
    assert text == {"role": "model", "parts": [{"text": "An example"}]}
    assert page["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"
    assert page["parts"][0]["mediaResolution"] == {"level": "MEDIA_RESOLUTION_ULTRA_HIGH"}
    assert request["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert request["generationConfig"]["maxOutputTokens"] == 16384
    assert json.loads(job_rows()[0]["facts"])["example_page_ids"] == [pages[0]]


def test_many_pages_become_several_batches(pages, remote, monkeypatch):
    monkeypatch.setattr(batch, "MAX_PAGES", 4)
    jobs.enqueue(pages, batch=True)
    batch._work()
    assert len(remote.created) == 2
    monkeypatch.setattr(batch, "MAX_BYTES", 10)  # one page is already too much
    jobs.enqueue(pages, batch=True)  # all are running, so nothing is added
    batch._work()
    assert statuses() == ["done"] * 6
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert len(remote.created) == 4


def test_unclear_answer_never_sends_twice(pages, remote):
    remote.create_error, remote.starts_anyway = TimeoutError(), True
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert (batch_rows()[0]["status"], statuses()) == ("sending", ["running"] * 2)
    batch.recover()
    assert batch_rows()[0]["status"] == "sending"
    remote.create_error = None
    batch._work()
    assert batch_rows()[0]["status"] == "waiting"
    batch._work()
    assert statuses() == ["done"] * 2
    assert len(remote.created) == 1


def test_batch_that_never_started_is_sent_again(pages, remote, monkeypatch):
    remote.create_error = api_error(503)
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    remote.create_error = None
    batch._work()
    assert (batch_rows()[0]["status"], remote.created) == ("sending", [])
    monkeypatch.setattr(batch, "POLL_SECONDS", 0)
    for _ in range(3):
        batch._work()
    assert remote.created == []  # three times in vain, but too soon
    with db.tx() as conn:
        conn.execute("UPDATE batches SET sent_at = '2020-01-01T00:00:00Z'")
    batch._work()
    assert len(remote.created) == 1
    batch._work()
    assert statuses() == ["done"]


def test_one_look_is_not_enough_to_send_again(pages, remote):
    remote.create_error = api_error(504)
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    remote.create_error = None
    with db.tx() as conn:
        conn.execute("UPDATE batches SET sent_at = '2020-01-01T00:00:00Z'")
    for _ in range(5):  # all at the same moment, so they count as one
        batch._work()
    assert (batch_rows()[0]["status"], remote.created) == ("sending", [])
    batch.recover()  # a restart begins to count again
    assert batch._age(batch_rows()[0]["sent_at"]) < 60


def test_time_for_looking_starts_with_the_unclear_answer(pages, remote, monkeypatch):
    def create(*args):
        with db.tx() as conn:
            conn.execute("UPDATE batches SET sent_at = '2020-01-01T00:00:00Z'")  # it took very long
        raise TimeoutError
    monkeypatch.setattr(remote, "create", create)
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    assert batch._age(batch_rows()[0]["sent_at"]) < 60


def test_limit_keeps_the_pages_waiting(pages, remote):
    remote.create_error = api_error(429, "quota")
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert (statuses(), batch_rows()) == (["queued"] * 2, [])
    assert "no more batches for now" in batch.summary()["batch_note"]
    remote.create_error = None
    batch._work()
    assert remote.created == []  # not before the pause is over
    batch._hold["until"] = 0
    batch._work()
    assert len(remote.created) == 2  # one page, and the other one after that
    assert batch.summary()["batch_note"] is None


def batch_sizes():
    return [row["n"] for row in db.all_rows("SELECT COUNT(*) AS n FROM jobs WHERE batch_id IS NOT NULL "
                                            "GROUP BY batch_id ORDER BY batch_id")]


def test_smaller_batches_are_tried_until_one_fits(pages, remote, monkeypatch):
    jobs.enqueue(pages, batch=True)
    remote.create_error = api_error(429)
    sizes = []
    real = batch._collect

    def collect(model):
        found = real(model)
        sizes.append(len(found["jobs"]) if found else 0)
        return found
    monkeypatch.setattr(batch, "_collect", collect)
    for _ in range(4):
        batch._hold["until"] = 0
        batch._work()
    assert sizes == [6, 3, 1, 1]
    remote.create_error = None
    batch._hold["until"] = 0
    batch._work()
    assert batch_sizes() == [1, 2, 3]


def test_full_queue_at_google_waits_for_an_open_batch(pages, remote):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    remote.fixed_state = ("RUNNING", None, None)
    remote.create_error = api_error(429)
    jobs.enqueue(pages[1:5], batch=True)
    batch._work()
    uploads = len(remote.uploads)
    remote.create_error = None
    batch._work()
    assert len(remote.uploads) == uploads  # nothing is prepared in vain
    assert "no more batches for now" in batch.summary()["batch_note"]
    remote.fixed_state = None
    batch._work()
    assert batch_sizes() == [1, 4]  # as many pages as before


@pytest.mark.parametrize("error", [api_error(401), api_error(402), api_error(403, "billing")], ids=repr)
def test_rejected_account_keeps_the_pages_waiting(pages, remote, error):
    remote.create_error = error
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert (statuses(), batch_rows()) == (["queued"] * 2, [])
    assert "tried again later" in batch.summary()["batch_note"]
    remote.create_error = None
    jobs.key_changed()
    batch._work()
    assert statuses() == ["running"] * 2


def test_everything_waits_for_a_key(pages, remote, folders, monkeypatch):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    jobs.enqueue(pages[1:2], batch=True)
    monkeypatch.delenv("HTR_FAKE_MODEL")
    batch._work()
    assert (statuses(), len(remote.created)) == (["running", "queued"], 1)
    assert batch_rows()[0]["error"] is None
    assert "no Gemini API key" in batch.summary()["batch_note"]
    folders["env"].write_text("GEMINI_API_KEY=made-up\n")
    assert batch.summary()["batch_note"] is None
    folders["env"].unlink()
    gemini.credential_status()  # takes the key out of the environment again


def test_settings_are_read_once_for_a_batch(pages, remote, monkeypatch):
    real = jobs._prepare

    def prepare(*args):
        answer = real(*args)
        db.save_settings({"model": "other-model"})
        return answer
    monkeypatch.setattr(jobs, "_prepare", prepare)
    first = db.get_settings()["model"]
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert [json.loads(row["facts"])["params"]["settings"]["model"] for row in job_rows()] == [first] * 2
    assert batch_rows()[0]["model"] == first


def test_open_batches_are_checked_while_many_are_sent(pages, remote, monkeypatch):
    monkeypatch.setattr(batch, "MAX_PAGES", 2)
    monkeypatch.setattr(batch, "POLL_SECONDS", 0)
    jobs.enqueue(pages, batch=True)
    batch._work()
    assert statuses() == ["done"] * 6


def test_refused_batch_fails_its_pages(pages, remote):
    remote.create_error = api_error(400, "odd file")
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    assert statuses() == ["error"] * 2
    assert "odd file" in job_rows()[0]["error"]
    remote.create_error = None
    assert jobs.retry_errors() == 2
    assert [row["batch"] for row in job_rows()] == [1, 1]


@pytest.mark.parametrize("state, text", [
    (("EXPIRED", None, None), "48 hours"), (("FAILED", None, "bad file"), "bad file")])
def test_failed_batches(pages, remote, state, text):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    remote.fixed_state = state
    batch._work()
    assert text in job_rows()[0]["error"]


def test_errors_and_gaps_in_the_answers(pages, remote):
    ids = jobs.enqueue(pages[:3], batch=True)
    batch._work()
    good = {"candidates": [{"content": {"parts": [{"text": "Hello", "thoughtSignature": "x"}]},
                            "finishReason": "STOP", "somethingNew": 1}], "somethingElse": {}}
    remote.content = "\n".join(json.dumps(line) for line in (
        {"key": str(ids[1]), "error": {"code": 3, "message": "bad image"}},
        {"key": str(ids[0]), "response": good}, {"key": "999", "response": good})).encode()
    batch._work()
    first, second, third = job_rows()
    assert first["status"] == "done"
    assert db.one_row("SELECT text FROM versions")["text"].strip() == "Hello"
    assert "bad image" in second["error"]
    assert "did not include this page" in third["error"]


def test_odd_characters_and_lines_in_the_answers(pages, remote):
    ids = jobs.enqueue(pages[:3], batch=True)
    batch._work()
    lines = [json.dumps({"key": str(job_id), "response": {
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]}}, ensure_ascii=False)
        for job_id, text in zip(ids, ("one\u2028two", "three\u2029four", "five\u0085six"))]
    remote.content = "\n".join([lines[0], "{broken", '{"key": "x"}', "7", lines[1], lines[2]]).encode() + b"\n\xff\n"
    batch._work()
    assert statuses() == ["done"] * 3


def test_answers_survive_a_full_disk(pages, remote, monkeypatch):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()

    def full(*args):
        raise sqlite3.OperationalError("database or disk is full")
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_finish", full)
        batch._work()
        assert statuses() == ["running"]
    batch._work()
    assert statuses() == ["done"]


@pytest.mark.parametrize("error, gives_up", [
    (api_error(503), False), (TimeoutError(), False), (ConnectionError(), False),
    (api_error(401), False), (api_error(403, "suspended"), False), (api_error(429), False),
    (gemini.GeminiError("no key", account=True), False), (ValueError("odd"), False),
    (api_error(404), True), (api_error(403, "No access to the File x or it may not exist."), True)], ids=repr)
def test_only_lasting_refusals_end_a_batch(pages, remote, monkeypatch, error, gives_up):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    with db.tx() as conn:
        conn.execute("UPDATE batches SET sent_at = '2020-01-01T00:00:00Z'")

    def state(name):
        raise error
    monkeypatch.setattr(remote, "state", state)
    batch._work()
    assert (statuses(), batch_rows()[0]["status"]) == (["running"], "waiting")
    assert batch_rows()[0]["error"]
    for batch_id in batch._refused_since:
        batch._refused_since[batch_id] -= batch.GIVE_UP_HOURS * 3600
    batch._work()
    assert statuses() == ["error" if gives_up else "running"]


def test_batch_that_google_lost_can_be_cancelled(pages, remote, monkeypatch):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()

    def gone(name):
        raise api_error(404)
    monkeypatch.setattr(remote, "state", gone)
    monkeypatch.setattr(remote, "cancel", gone)
    batch._work()
    batch.cancel(batch_rows()[0]["id"])
    assert (batch_rows()[0]["status"], statuses()) == ("cancelled", ["cancelled"])


@pytest.mark.parametrize("error, model, text", [
    (api_error(404), None, "does not have this batch"), (api_error(404), "gemini-x", '"gemini-x"'),
    (TimeoutError(), None, "did not answer in time"), (api_error(429), None, "limit of your Google account"),
    (OSError(28, "No space left on device"), None, "on this computer: No space left"),
    (api_error(400, "API key not valid."), None, "did not accept the API key"),
    (api_error(400, "odd file"), "gemini-x", "refused the request for the batch (error 400)")], ids=repr)
def test_messages_fit_a_batch(error, model, text):
    message = str(batch._explain(error, model))
    assert text in message and "setting" not in message.replace("settings page", "")


def test_reason_for_a_failed_batch(monkeypatch):
    answer = {"name": "batches/1", "metadata": {"state": "BATCH_STATE_FAILED"}, "done": True,
              "error": {"code": 3, "message": "THE REASON"}}
    client = genai.Client(api_key="made-up")
    monkeypatch.setattr(client._api_client, "request",
                        lambda *args: types.HttpResponse(headers={}, body=json.dumps(answer)))
    monkeypatch.setattr(gemini, "_get_client", lambda: client)
    assert batch.Google().state("batches/1") == ("FAILED", None, "THE REASON")


def test_failed_check_is_repeated(pages, remote, monkeypatch):
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    monkeypatch.setattr(remote, "download", lambda name: (_ for _ in ()).throw(ConnectionError()))
    batch._work()
    assert statuses() == ["running"]
    assert "could not be reached" in batch.summary()["batches"][0]["error"]
    monkeypatch.undo()
    monkeypatch.setenv("HTR_FAKE_MODEL", "1")


def test_stopping_does_not_wait_for_google(pages, remote, monkeypatch):
    monkeypatch.setattr(batch, "STOP_SECONDS", 0.2)
    jobs.enqueue(pages[:1], batch=True)
    batch._work()
    with db.tx() as conn:
        conn.execute("INSERT INTO batches (token, name, status, model, created_at, sent_at) "
                     "VALUES ('second', 'batches/2', 'waiting', 'm', ?, ?)", (db.now(), db.now()))
    asked, release = threading.Event(), threading.Event()
    states = []

    def state(name):
        states.append(name)
        asked.set()
        release.wait(20)
        return "RUNNING", None, None
    monkeypatch.setattr(remote, "state", state)
    batch.start()
    try:
        assert asked.wait(5)
        began = time.monotonic()
        batch.stop()
        assert time.monotonic() - began < 2
        assert batch._thread.daemon
    finally:
        release.set()
        batch._thread.join(5)
    assert len(states) == 1  # the second batch is not asked for any more


def test_every_call_has_a_time_limit(monkeypatch):
    calls = {}

    class Recorder:
        def __init__(self, path=""):
            self.path = path

        def __getattr__(self, name):
            return Recorder(f"{self.path}.{name}")

        def __iter__(self):
            return iter(())

        def __call__(self, **kwargs):
            calls[self.path] = kwargs["config"].http_options.timeout
            return self
    monkeypatch.setattr(gemini, "_get_client", Recorder)
    google = batch.Google()
    google.find("token")
    google.download("files/1")
    google.cancel("batches/1")
    google.delete_file("files/1")
    google.create("model", "files/1", "token")
    google.upload(config.data_dir() / "x.jpg", "image/jpeg")
    google.state("batches/1")
    assert calls == {".batches.list": 60_000, ".batches.get": 60_000, ".batches.cancel": 60_000,
                     ".files.delete": 60_000, ".batches.create": 120_000, ".files.download": 300_000,
                     ".files.upload": 300_000}


def test_cancelling(pages, remote):
    jobs.enqueue(pages[:2], batch=True)
    batch._work()
    batch.cancel(batch_rows()[0]["id"])
    assert batch_rows()[0]["status"] == "cancelling"
    batch._work()
    assert (batch_rows()[0]["status"], statuses()) == ("cancelled", ["cancelled"] * 2)


def test_cancelling_at_the_moment_of_sending(pages, remote, monkeypatch):
    jobs.enqueue(pages[:1], batch=True)
    batch_id = batch._collect("gemini-x")["id"]
    real = batch._close

    def close(*args, **kwargs):  # the sending thread gets there first
        with db.tx() as conn:
            conn.execute("UPDATE batches SET status = 'sending'")
        return real(*args, **kwargs)
    monkeypatch.setattr(batch, "_close", close)
    with pytest.raises(UserError, match="just being sent"):
        batch.cancel(batch_id)
    assert (batch_rows()[0]["status"], statuses()) == ("sending", ["running"])


def test_cancelling_while_pages_are_prepared(pages, remote, monkeypatch):
    jobs.enqueue(pages[:2], batch=True)
    real = jobs._prepare

    def prepare(*args):
        batch.cancel(batch_rows()[0]["id"])
        return real(*args)
    monkeypatch.setattr(jobs, "_prepare", prepare)
    batch._work()
    assert (batch_rows()[0]["status"], statuses()) == ("cancelled", ["cancelled"] * 2)
    assert remote.created == []


def test_page_wanted_now_leaves_the_batch(pages):
    jobs.enqueue(pages[:1], batch=True)
    jobs.enqueue(pages[:1], priority=1)
    assert jobs._claim(0)["page_id"] == pages[0]


def test_vertex_is_refused(library_client, monkeypatch):
    monkeypatch.setenv("HTR_FAKE_MODEL", "0")
    monkeypatch.setattr(gemini, "credential_status", lambda: {"configured": True, "source": "vertex"})
    answer = library_client.post("/api/transcribe", json={"all_new": True, "batch": True})
    assert answer.status_code == 400
    assert "Vertex AI" in answer.json()["detail"]


def test_older_databases_get_the_new_columns(folders):
    folders["data"].mkdir(parents=True)
    with sqlite3.connect(config.db_path()) as conn:
        conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL, "
                     "status TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0, error TEXT, version_id INTEGER, "
                     "created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT)")
        conn.execute("INSERT INTO jobs (page_id, status, created_at) VALUES (1, 'done', '')")
    db.init()
    db.init()
    assert (job_rows()[0]["batch"], job_rows()[0]["status"]) == (0, "done")


def test_image_is_sent_unchanged():
    image = bytes(range(256)) * 4  # holds every character of base64
    request = batch.request_json({"system_prompt": "", "image_jpeg": image, "examples": [],
                                  "settings": db.defaults.DEFAULT_SETTINGS}, [])
    data = request["contents"][0]["parts"][0]["inlineData"]["data"]
    assert base64.b64decode(data, validate=True) == image


def test_request_json_omits_empty_generation_config_and_validates_resolution():
    empty_settings = {**db.defaults.DEFAULT_SETTINGS, "thinking_level": "",
                      "temperature": None, "max_output_tokens": None,
                      "media_resolution": "", "example_media_resolution": ""}
    request = batch.request_json({"system_prompt": "", "image_jpeg": b"img",
                                  "examples": [gemini.Example(b"ex", "text")],
                                  "settings": empty_settings}, ["https://example.invalid/files/1"])
    assert "generationConfig" not in request
    assert "systemInstruction" not in request
    assert "mediaResolution" not in request["contents"][0]["parts"][0]
    assert "mediaResolution" not in request["contents"][2]["parts"][0]

    with pytest.raises(gemini.GeminiError, match="Image resolution"):
        batch.request_json({"system_prompt": "", "image_jpeg": b"img", "examples": [],
                            "settings": {**empty_settings, "media_resolution": "huge"}}, [])


def test_fake_google_download_handles_missing_system_instruction(pages, remote):
    file_name, _ = remote.upload(_write_jsonl(), "application/jsonl")
    batch_name = remote.create("gemini-3.1-flash-lite", file_name, "htr-empty")
    lines = remote.download(batch_name).decode().splitlines()
    assert len(lines) == 1 and "response" in json.loads(lines[0])


def _write_jsonl():
    path = config.data_dir() / "no-sys.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    req = batch.request_json({"system_prompt": "", "image_jpeg": b"img", "examples": [],
                              "settings": db.defaults.DEFAULT_SETTINGS}, [])
    path.write_text(json.dumps({"key": "1", "request": req}) + "\n")
    return path


def test_find_stops_at_cutoff_and_cap(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    yielded = []

    def pager(**kwargs):
        for hours in (0, 0.5, 2, 3, 4):
            item = SimpleNamespace(display_name=f"other-{hours}", name=f"batches/{hours}",
                                   create_time=now - timedelta(hours=hours))
            yielded.append(hours)
            yield item

    monkeypatch.setattr(gemini, "_get_client", lambda: SimpleNamespace(
        batches=SimpleNamespace(list=pager)))
    assert batch.Google().find("missing", since=now) is None
    assert yielded == [0, 0.5, 2]

    yielded.clear()
    monkeypatch.setattr(batch, "MAX_LOOKUP_BATCHES", 2)
    assert batch.Google().find("missing") is None
    assert yielded == [0, 0.5]


def test_read_answer_forwards_messages_and_529_is_unclear():
    assert 529 in batch._UNCLEAR_CODES
    with pytest.raises(gemini.GeminiError, match="filter detail"):
        batch.read_answer({"promptFeedback": {"blockReason": "SAFETY", "blockReasonMessage": "filter detail"}},
                          db.defaults.DEFAULT_SETTINGS)
    with pytest.raises(gemini.GeminiError, match="stop detail"):
        batch.read_answer({"candidates": [{"finishReason": "OTHER", "finishMessage": "stop detail"}]},
                          db.defaults.DEFAULT_SETTINGS)

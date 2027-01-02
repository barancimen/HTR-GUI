"""Transcription through Google's Batch API: half the price, but the answers
can take a day or two.

Jobs marked as batch jobs are collected into batches. A batch is a row in the
database that goes through these states:

  preparing   its images are being put into a file
  sending     Google is being asked to start it
  waiting     Google is working on it
  cancelling  Google was asked to stop it
  done, error, cancelled

Asking Google twice would start, and charge for, two batches. So the row is
"sending" before the request is made, and when no clear answer comes back the
batch is looked up at Google by its token instead of being sent again.
"""

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.genai import errors, types

from . import config, db, defaults, gemini, jobs
from .errors import UserError, not_found

log = logging.getLogger(__name__)

MAX_PAGES = 200            # in one batch, so that the first answers come early
MAX_BYTES = 1_000_000_000  # Google accepts files of up to 2 GB
POLL_SECONDS = 60
HOLD_SECONDS = 600         # before trying again after Google's limit was reached
LOOKUP_SECONDS = 600       # a batch not listed at Google after this was never started,
LOOKUPS = 3                # if it was looked for this many times, POLL_SECONDS apart
GIVE_UP_HOURS = 6          # of answers such as "not found" for a batch that was started
CALL_TIMEOUT_MS = 60_000    # for short requests
CREATE_TIMEOUT_MS = 120_000
FILE_TIMEOUT_MS = 300_000   # for each part of an upload or a download
STOP_SECONDS = 3            # to wait for a request that is under way when the app stops

OPEN = ("preparing", "sending", "waiting", "cancelling")
_UNCLEAR_CODES = gemini.RETRYABLE_CODES - {429}
MAX_LOOKUP_BATCHES = 500

# Why no batch is sent now. open: the batches that were open when Google had no
# room, until one of them ends. pages: the size of the next batch while smaller
# ones are tried.
_hold = {"until": 0.0, "note": None, "open": set(), "pages": None}
_lookups: dict[int, tuple[int, float]] = {}  # by batch: how often and when it was looked for
_refused_since: dict[int, float] = {}  # batches that Google does not have, by id
_stopping = threading.Event()
_wake = threading.Event()
_thread: threading.Thread | None = None


# --- Google -----------------------------------------------------------------

class Google:
    """The calls that are made to Google. All of them block."""

    @staticmethod
    def _options(timeout_ms: int = CALL_TIMEOUT_MS) -> types.HttpOptions:
        return types.HttpOptions(timeout=timeout_ms,
                                 retry_options=types.HttpRetryOptions(attempts=1))

    def upload(self, path: Path, mime_type: str) -> tuple[str, str]:
        """Returns the name and the address of the uploaded file."""
        file = gemini._get_client().files.upload(file=str(path), config=types.UploadFileConfig(
            display_name=path.name, mime_type=mime_type, http_options=self._options(FILE_TIMEOUT_MS)))
        return file.name, file.uri

    def create(self, model: str, file_name: str, token: str) -> str:
        return gemini._get_client().batches.create(
            model=model, src=file_name, config=types.CreateBatchJobConfig(
                display_name=token, http_options=self._options(CREATE_TIMEOUT_MS))).name

    def find(self, token: str, since: datetime | None = None) -> str | None:
        cutoff = since - timedelta(hours=1) if since is not None else None
        for seen, batch in enumerate(gemini._get_client().batches.list(config=types.ListBatchJobsConfig(
                page_size=100, http_options=self._options())), 1):
            if batch.display_name == token:
                return batch.name
            created = getattr(batch, "create_time", None)
            if cutoff is not None and created is not None:
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created < cutoff:
                    break
            if seen >= MAX_LOOKUP_BATCHES:
                break
        return None

    def state(self, name: str) -> tuple[str, str | None, str | None]:
        """Returns the state, the name of the file with the answers and the error."""
        client = gemini._get_client()
        batch = client.batches.get(
            name=name, config=types.GetBatchJobConfig(http_options=self._options()))
        state = gemini._name(batch.state).removeprefix("JOB_STATE_")
        error = batch.error.message if batch.error else None
        if state == "FAILED" and not error:
            error = self._reason(client, name)
        return state, batch.dest.file_name if batch.dest else None, error

    def _reason(self, client, name: str) -> str | None:
        """Why a batch failed. The SDK leaves this out of its answer when an API
        key is used, so the answer is read without its help."""
        try:
            answer = client._api_client.request("get", name, {}, self._options())
            return json.loads(answer.body)["error"]["message"]
        except Exception as error:
            log.info("The reason for a failed batch could not be read: %s", type(error).__name__)
            return None

    def download(self, file_name: str) -> bytes:
        return gemini._get_client().files.download(file=file_name, config=types.DownloadFileConfig(
            http_options=self._options(FILE_TIMEOUT_MS)))

    def cancel(self, name: str) -> None:
        gemini._get_client().batches.cancel(name=name, config=types.CancelBatchJobConfig(
            http_options=self._options()))

    def delete_file(self, name: str) -> None:
        gemini._get_client().files.delete(name=name, config=types.DeleteFileConfig(
            http_options=self._options()))


class FakeGoogle:
    """Stands in for Google in test mode. Keeps its batches in the data folder."""

    SECONDS = 1.0

    def _path(self, name: str) -> Path:
        folder = config.data_dir() / "fake-google"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / name.replace("/", "-")

    def upload(self, path: Path, mime_type: str) -> tuple[str, str]:
        name = "files/" + secrets.token_hex(6)
        self._path(name).write_bytes(path.read_bytes())
        return name, "https://fake.invalid/" + name

    def create(self, model: str, file_name: str, token: str) -> str:
        name = "batches/" + secrets.token_hex(6)
        self._path(name).write_text(json.dumps(
            {"token": token, "file": file_name, "model": model, "at": time.time(), "cancelled": False}))
        return name

    def find(self, token: str, since: datetime | None = None) -> str | None:
        for path in self._path("x").parent.glob("batches-*"):
            if json.loads(path.read_text())["token"] == token:
                return path.name.replace("-", "/", 1)
        return None

    def state(self, name: str) -> tuple[str, str | None, str | None]:
        batch = json.loads(self._path(name).read_text())
        if batch["cancelled"]:
            return "CANCELLED", None, None
        if time.time() < batch["at"] + self.SECONDS:
            return "RUNNING", None, None
        return "SUCCEEDED", name, None

    def download(self, file_name: str) -> bytes:
        batch = json.loads(self._path(file_name).read_text())
        lines = [json.loads(line) for line in self._path(batch["file"]).read_text().splitlines()]

        async def answer(line: dict) -> dict:
            request = line["request"]
            image = base64.b64decode(request["contents"][-1]["parts"][0]["inlineData"]["data"], validate=True)
            examples = [None] * (len(request["contents"]) // 2)
            try:
                system_prompt = ((request.get("systemInstruction") or {}).get("parts") or [{}])[0].get("text", "")
                result = await gemini._fake_transcribe(
                    system_prompt, image, examples, {"model": batch["model"]})
            except gemini.GeminiError as error:
                return {"key": line["key"], "error": {"code": 3, "message": str(error)}}
            usage = result.usage
            return {"key": line["key"], "response": {
                "candidates": [{"content": {"parts": [{"text": result.text}]}, "finishReason": "STOP"}],
                "modelVersion": result.model,
                "usageMetadata": {"promptTokenCount": usage["prompt_tokens"],
                                  "candidatesTokenCount": usage["output_tokens"],
                                  "totalTokenCount": usage["total_tokens"]}}}

        async def answers() -> list[dict]:
            return await asyncio.gather(*(answer(line) for line in lines))

        return "\n".join(json.dumps(item) for item in asyncio.run(answers())).encode()

    def cancel(self, name: str) -> None:
        batch = json.loads(self._path(name).read_text())
        self._path(name).write_text(json.dumps({**batch, "cancelled": True}))

    def delete_file(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)


def _google():
    return FakeGoogle() if config.fake_model() else Google()


def _explain(exc: Exception, model: str | None = None) -> gemini.GeminiError:
    """The message for an error from one of these calls. The ones in gemini.py
    are about single pages. The model is given when a batch is being sent."""
    if isinstance(exc, gemini._TIMEOUT_ERRORS) and not isinstance(exc, gemini._NO_CONNECTION_ERRORS):
        return gemini.GeminiError("Google did not answer in time.", retryable=True)
    if isinstance(exc, OSError) and not isinstance(exc, gemini._CONNECTION_ERRORS):
        return gemini.GeminiError(f"A file could not be read or written on this computer: {exc.strerror or exc}.",
                                  retryable=True)
    error = gemini._explain(exc, defaults.DEFAULT_SETTINGS, 0, 1)
    code = exc.code if isinstance(exc, errors.APIError) else None
    if code is None:
        return error
    message = gemini._redact(str(exc.message or exc.status or "no details")).strip()
    said = f" Google's message: {message}"
    if code == 429:
        return gemini.GeminiError(f"The limit of your Google account was reached.{said}",
                                  retryable=True, account=True)
    # Google also answers 403 when a batch or a file is gone.
    if code == 404 or code == 403 and "may not exist" in message:
        if model:
            return gemini.GeminiError(f'Google does not offer batches with the model "{model}" to you, or '
                                      f"an uploaded file is gone.{said}")
        return gemini.GeminiError("Google does not have this batch or its answers. They may have been deleted, or "
                                  f"belong to another Google project than the API key.{said}")
    if error.retryable or error.account:
        return error
    return gemini.GeminiError(f"Google refused the request for the batch (error {code}).{said}")


# --- The requests and the answers as JSON -----------------------------------

def request_json(request: dict, example_uris: list[str]) -> dict:
    """The request for one page. Its example images are uploaded files, because
    the same ones go with many pages."""
    settings = request["settings"]
    example_level = gemini._resolution(settings, "example_media_resolution")
    page_level = gemini._resolution(settings, "media_resolution")

    def image_turn(media: dict, level: types.PartMediaResolutionLevel | None) -> dict:
        part = dict(media)
        if level is not None:
            part["mediaResolution"] = {"level": level.value}
        return {"role": "user", "parts": [part, {"text": defaults.USER_INSTRUCTION}]}

    contents = []
    for example, uri in zip(request["examples"], example_uris, strict=True):
        contents.append(image_turn({"fileData": {"fileUri": uri, "mimeType": "image/jpeg"}}, example_level))
        contents.append({"role": "model", "parts": [{"text": example.text}]})
    contents.append(image_turn({
        "inlineData": {"mimeType": "image/jpeg",
                       "data": base64.b64encode(request["image_jpeg"]).decode()}}, page_level))
    options = {}
    if settings.get("thinking_level"):
        options["thinkingConfig"] = {"thinkingLevel": settings["thinking_level"].upper()}
    for ours, theirs in (("temperature", "temperature"), ("max_output_tokens", "maxOutputTokens")):
        if settings.get(ours) not in (None, ""):
            options[theirs] = settings[ours]
    result: dict = {"contents": contents}
    if options:
        result["generationConfig"] = options
    if request["system_prompt"]:
        result["systemInstruction"] = {"parts": [{"text": request["system_prompt"]}]}
    return result


def read_answer(answer: dict, settings: dict) -> gemini.TranscriptionResult:
    """Only the known parts are read, so that something new does no harm."""
    def pick(source: dict | None, *names: str) -> dict:
        return {name: source[name] for name in names if (source or {}).get(name) is not None}

    response = pick(answer, "modelVersion")
    response["promptFeedback"] = pick(answer.get("promptFeedback"), "blockReason", "blockReasonMessage")
    response["usageMetadata"] = pick(
        answer.get("usageMetadata"), "promptTokenCount", "candidatesTokenCount",
        "thoughtsTokenCount", "cachedContentTokenCount", "totalTokenCount")
    response["candidates"] = [
        {**pick(candidate, "finishReason", "finishMessage"),
         "content": {"parts": [pick(part, "text", "thought")
                               for part in (candidate.get("content") or {}).get("parts") or []]}}
        for candidate in answer.get("candidates") or []]
    return gemini._read_response(types.GenerateContentResponse.model_validate(response), settings)


# --- Sending ----------------------------------------------------------------

def _folder() -> Path:
    folder = config.data_dir() / "batches"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _collect(model: str) -> dict | None:
    """Make a batch of the next waiting batch jobs."""
    with db.tx() as conn:
        rows = conn.execute("SELECT id, page_id FROM jobs WHERE status = 'queued' AND batch = 1 "
                            "ORDER BY priority DESC, id LIMIT ?", (_hold["pages"] or MAX_PAGES,)).fetchall()
        if not rows:
            return None
        token, now = "htr-" + secrets.token_hex(8), db.now()
        batch_id = conn.execute("INSERT INTO batches (token, status, model, created_at) "
                                "VALUES (?, 'preparing', ?, ?)",
                                (token, model, now)).lastrowid
        conn.executemany("UPDATE jobs SET status = 'running', batch_id = ?, started_at = ? WHERE id = ?",
                         [(batch_id, now, row["id"]) for row in rows])
        return {"id": batch_id, "token": token, "jobs": [dict(row) for row in rows]}


def _put_back(batch_id: int) -> None:
    """Undo a batch that Google never started."""
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', batch_id = NULL, started_at = NULL, facts = NULL "
                     "WHERE batch_id = ? AND status = 'running'", (batch_id,))
        conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,))


def _close(batch_id: int, status: str, error: str | None = None, page_error: str | None = None,
           only_if: str | None = None) -> bool:
    """End a batch. Pages that got no answer get the same end. With only_if,
    nothing happens when the batch is in another state by now."""
    now = db.now()
    with db.tx() as conn:
        if only_if and _status(batch_id) != only_if:
            return False
        conn.execute("UPDATE jobs SET status = ?, error = ?, finished_at = ? "
                     "WHERE batch_id = ? AND status = 'running'",
                     ("cancelled" if status == "cancelled" else "error", page_error or error, now, batch_id))
        conn.execute("UPDATE batches SET status = ?, error = ?, finished_at = ? WHERE id = ?",
                     (status, error, now, batch_id))
        return True


def _status(batch_id: int) -> str | None:
    row = db.one_row("SELECT status FROM batches WHERE id = ?", (batch_id,))
    return row and row["status"]


def _write_requests(batch: dict, settings: dict, path: Path, google, files: list[str]) -> int:
    """Write one line per page. Returns the number of pages in the file."""
    uris: dict[bytes, str] = {}
    written = 0
    with path.open("w", encoding="utf-8") as output:
        for job in batch["jobs"]:
            if _stopping.is_set() or _status(batch["id"]) != "preparing":
                return 0
            if output.tell() > MAX_BYTES:
                break
            try:
                request, facts = jobs._prepare(job["page_id"], settings)
            except Exception as error:
                jobs._fail(job, error)
                continue
            example_uris = []
            for example in request["examples"]:
                digest = hashlib.sha256(example.image_jpeg).digest()
                if digest not in uris:
                    image = path.with_suffix(".jpg")
                    image.write_bytes(example.image_jpeg)
                    name, uris[digest] = google.upload(image, "image/jpeg")
                    files.append(name)
                    image.unlink()
                example_uris.append(uris[digest])
            line = {"key": str(job["id"]), "request": request_json(request, example_uris)}
            output.write(json.dumps(line) + "\n")
            with db.tx() as conn:
                conn.execute("UPDATE jobs SET facts = ? WHERE id = ?", (db.dumps(facts), job["id"]))
            written += 1
    # What did not fit goes into the next batch.
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', batch_id = NULL, started_at = NULL "
                     "WHERE batch_id = ? AND status = 'running' AND facts IS NULL", (batch["id"],))
    return written


def _open_batches() -> set[int]:
    return {row["id"] for row in db.all_rows(f"SELECT id FROM batches WHERE status IN {OPEN}")}


def _wait_and_retry(error: gemini.GeminiError, full: bool, refused: bool, pages: int) -> None:
    """full: Google has no room. refused: the batch was uploaded in vain."""
    if full:
        _hold["note"] = ("Google accepts no more batches for now. The waiting pages are sent when "
                         f"there is room again. {error}")
        _hold["open"] = _open_batches()
        if _hold["open"]:
            return
    else:
        _hold["note"] = f"The next batch could not be sent and is tried again later. {error}"
    if full or refused:
        _hold["pages"] = max(1, pages // 2)
    _hold["until"] = time.monotonic() + HOLD_SECONDS


def key_changed() -> None:
    """Try at once whether the new key works."""
    _hold.update(until=0.0, open=set())


def _send_next() -> bool:
    """Send one batch. Returns whether to go on with the next one."""
    if time.monotonic() < _hold["until"]:
        return False
    if _hold["open"]:
        if _hold["open"] <= _open_batches():
            return False
        _hold["open"] = set()
    # Read once, so that all pages are sent with the settings noted for them.
    settings = db.get_settings()
    batch = _collect(settings["model"])
    if batch is None:
        _hold["note"] = None
        return False
    google, files = _google(), []
    path = _folder() / f"{batch['token']}.jsonl"
    asked = keep_files = False
    try:
        written = _write_requests(batch, settings, path, google, files)
        if _stopping.is_set():
            _put_back(batch["id"])
            return False
        if not written:
            _close(batch["id"], "error", "None of its pages could be prepared.", only_if="preparing")
            return True
        name, _ = google.upload(path, "application/jsonl")
        files.append(name)
        with db.tx() as conn:
            asked = conn.execute(
                "UPDATE batches SET status = 'sending', files = ?, sent_at = ? "
                "WHERE id = ? AND status = 'preparing'",
                (db.dumps(files), db.now(), batch["id"])).rowcount == 1
        if not asked:  # cancelled in the meantime
            return True
        remote = google.create(settings["model"], name, batch["token"])
        keep_files = True
        with db.tx() as conn:
            conn.execute("UPDATE batches SET status = 'waiting', name = ? WHERE id = ?",
                         (remote, batch["id"]))
        _hold["note"] = None
        if _hold["pages"]:
            _hold["pages"] = _hold["pages"] * 2 if _hold["pages"] * 2 < MAX_PAGES else None
        return True
    except Exception as exc:
        code = exc.code if isinstance(exc, errors.APIError) else None
        if asked and not isinstance(exc, gemini.GeminiError) and (code is None or code in _UNCLEAR_CODES):
            # Google may have started it. _look_up() finds out.
            keep_files = True
            _expect(batch["id"])
            log.warning("It is not clear whether batch %s was started", batch["token"])
            return False
        error = _explain(exc, settings["model"])
        if not isinstance(exc, (errors.APIError, gemini.GeminiError, *gemini._CONNECTION_ERRORS,
                                *gemini._TIMEOUT_ERRORS)):
            log.exception("Batch %s could not be sent", batch["token"])
        if error.retryable or error.account:
            _put_back(batch["id"])
            _wait_and_retry(error, full=code == 429, refused=asked and error.account, pages=len(batch["jobs"]))
        else:
            _close(batch["id"], "error", str(error))
        return False
    finally:
        path.unlink(missing_ok=True)
        path.with_suffix(".jpg").unlink(missing_ok=True)
        if not keep_files:
            _delete_files(google, files)


def _delete_files(google, files: list[str]) -> None:
    """Google deletes them after two days anyway."""
    for name in files:
        try:
            google.delete_file(name)
        except Exception as error:
            log.info("The file %s could not be deleted: %s", name, type(error).__name__)


# --- Following ----------------------------------------------------------------

def _age(moment: str) -> float:
    """In seconds."""
    return (datetime.now(timezone.utc) - datetime.fromisoformat(moment)).total_seconds()


def _expect(batch_id: int) -> None:
    """From now on, the batch should show up at Google if it was started."""
    _lookups.pop(batch_id, None)
    with db.tx() as conn:
        conn.execute("UPDATE batches SET sent_at = ? WHERE id = ?", (db.now(), batch_id))


def _look_up(batch) -> None:
    """Find out whether a batch was started when no clear answer came back."""
    since = datetime.fromisoformat(batch["created_at"]) if batch["created_at"] else None
    name = _google().find(batch["token"], since=since)
    if name:
        with db.tx() as conn:
            conn.execute("UPDATE batches SET status = 'waiting', name = ? WHERE id = ?", (name, batch["id"]))
        return
    count, last = _lookups.get(batch["id"], (0, float("-inf")))
    if time.monotonic() - last >= POLL_SECONDS:
        count += 1
        _lookups[batch["id"]] = count, time.monotonic()
    if count >= LOOKUPS and _age(batch["sent_at"]) > LOOKUP_SECONDS:
        _put_back(batch["id"])
        _delete_files(_google(), db.loads(batch["files"], []))


def _check(batch) -> None:
    google = _google()
    state, answers, error = google.state(batch["name"])
    if state in ("SUCCEEDED", "PARTIALLY_SUCCEEDED", "CANCELLED"):
        if answers:
            _store(batch, google.download(answers))
        if state == "CANCELLED":
            _close(batch["id"], "cancelled")
        else:
            _close(batch["id"], "done",
                   page_error="Google's answer for the batch did not include this page. Try again.")
    elif state == "EXPIRED":
        _close(batch["id"], "error", "Google did not get to this batch within 48 hours. Try again.")
    elif state == "FAILED":
        _close(batch["id"], "error", "Google could not process this batch. Google's message: "
               + gemini._redact(error or "no details"))
    else:
        if batch["error"]:
            with db.tx() as conn:
                conn.execute("UPDATE batches SET error = NULL WHERE id = ?", (batch["id"],))
        return
    _delete_files(google, db.loads(batch["files"], []))


def _store(batch, content: bytes) -> None:
    """Store the answers. A page that has its answer already is left alone, so
    this can be repeated after an interruption."""
    waiting = {row["id"]: row for row in db.all_rows(
        "SELECT id, page_id, facts FROM jobs WHERE batch_id = ? AND status = 'running'", (batch["id"],))}
    # Not splitlines(), which also splits at characters inside the JSON.
    for line in content.split(b"\n"):
        if not line.strip():
            continue
        try:
            answer = json.loads(line)
            job = waiting.get(int(answer.get("key") or 0))
        except (ValueError, TypeError, AttributeError):
            log.warning("A line in the answers of batch %s could not be read", batch["token"])
            continue
        if job is None:
            continue
        facts = db.loads(job["facts"], {})
        settings = facts["params"]["settings"]
        try:
            if not answer.get("response"):
                message = (answer.get("error") or {}).get("message") or "no details"
                raise gemini.GeminiError("Gemini could not transcribe this page. Google's message: "
                                         + gemini._redact(message))
            jobs._finish(dict(job), read_answer(answer["response"], settings), facts)
        except sqlite3.OperationalError:
            raise  # such as a full disk. The answers are fetched again later.
        except Exception as error:
            if not isinstance(error, (gemini.GeminiError, UserError)):
                log.exception("The answer for job %s could not be stored", job["id"])
            jobs._fail(dict(job), error)


def _follow() -> None:
    for batch in db.all_rows(f"SELECT * FROM batches WHERE status IN {OPEN} AND status != 'preparing'"):
        if _stopping.is_set():
            return
        try:
            (_check if batch["name"] else _look_up)(batch)
            _refused_since.pop(batch["id"], None)
        except Exception as exc:
            error = _explain(exc)
            log.warning("Batch %s could not be checked: %s", batch["token"], error)
            # The answers are paid for, so only a clear no that lasts ends the wait.
            if isinstance(exc, errors.APIError) and not error.retryable and not error.account:
                since = _refused_since.setdefault(batch["id"], time.monotonic())
                if time.monotonic() - since > GIVE_UP_HOURS * 3600:
                    _close(batch["id"], "error", str(error))
                    continue
            with db.tx() as conn:
                conn.execute("UPDATE batches SET error = ? WHERE id = ?", (str(error), batch["id"]))


# --- For the rest of the app ---------------------------------------------------

def require_support() -> None:
    if not config.fake_model() and gemini.credential_status()["source"] == "vertex":
        raise UserError("Batches only work with a Gemini API key, and the app is set up for Vertex AI. "
                        "Send the pages without a batch.")


def cancel(batch_id: int) -> None:
    if _close(batch_id, "cancelled", only_if="preparing"):
        return
    batch = db.one_row("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if batch is None:
        raise not_found("batch")
    if batch["status"] == "sending":
        raise UserError("This batch is just being sent. Try again in a few minutes.")
    elif batch["status"] == "waiting":
        try:
            _google().cancel(batch["name"])
        except Exception as exc:
            if batch["id"] in _refused_since:  # Google does not have it any more
                _close(batch_id, "cancelled")
                return
            raise UserError(str(_explain(exc))) from None
        with db.tx() as conn:
            conn.execute("UPDATE batches SET status = 'cancelling' WHERE id = ? AND status = 'waiting'",
                         (batch_id,))
        jobs.runner.wake()


def summary() -> dict:
    rows = db.all_rows(
        "SELECT b.id, b.status, b.error, b.created_at, b.sent_at, COUNT(j.id) AS pages FROM batches b "
        f"LEFT JOIN jobs j ON j.batch_id = b.id WHERE b.status IN {OPEN} "
        "GROUP BY b.id ORDER BY b.id")
    waiting = db.one_row("SELECT COUNT(*) AS n FROM jobs WHERE status = 'queued' AND batch = 1")["n"]
    note = _hold["note"] if waiting else None
    if (waiting or rows) and not gemini.credential_status()["configured"]:
        note = "The batches are waiting, because no Gemini API key is set. Add one on the settings page."
    return {"batches": [dict(row) for row in rows], "batch_note": note}


def recover() -> None:
    """After a start: a batch that was not sent yet is made again."""
    _stopping.clear()
    _refused_since.clear()
    _hold.update(until=0.0, note=None, open=set(), pages=None)
    for row in db.all_rows("SELECT id FROM batches WHERE status = 'preparing'"):
        _put_back(row["id"])
    for row in db.all_rows("SELECT id FROM batches WHERE status = 'sending'"):
        _expect(row["id"])
    for path in _folder().iterdir():
        path.unlink()


def _work() -> None:
    if not gemini.credential_status()["configured"]:
        return
    _follow()
    followed = time.monotonic()
    while not _stopping.is_set() and _send_next():
        if time.monotonic() - followed >= POLL_SECONDS:
            _follow()
            followed = time.monotonic()


def _run() -> None:
    while True:
        _wake.clear()
        if _stopping.is_set():
            return
        try:
            _work()
        except Exception:
            log.exception("The batches could not be handled")
        _wake.wait(0.5 if config.fake_model() else POLL_SECONDS)


def start() -> None:
    """Handle the batches in a thread of their own. The end of the app does not
    wait for it, because a request to Google can take minutes."""
    global _thread
    recover()
    _thread = threading.Thread(target=_run, name="batches", daemon=True)
    _thread.start()


def wake() -> None:
    _wake.set()


def stop() -> None:
    """Stop between two pages. A request that takes longer is given up: every
    step can be picked up again at the next start."""
    _stopping.set()
    _wake.set()
    if _thread:
        _thread.join(STOP_SECONDS)

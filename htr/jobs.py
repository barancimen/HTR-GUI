"""The transcription queue.

Jobs are rows in the database. One dispatcher task, started with the app,
picks them up and runs each in its own asyncio task. Database and image work
happens in threads, so the event loop stays free.

Jobs with batch = 1 are sent through the Batch API instead, by batch.py.
"""

import asyncio
import logging
import time

from . import config, db, gemini, imaging, lock, services, textops
from .errors import UserError

log = logging.getLogger(__name__)

# How often the dispatcher looks at the queue when nobody wakes it.
POLL_SECONDS = 5

# The wait after an error that every page would get, such as a used up quota.
# It doubles with every failed try.
PAUSE_SECONDS = 30
MAX_PAUSE_SECONDS = 600

# The settings that are stored with every version the model writes.
_MODEL_SETTINGS = ("model", "thinking_level", "media_resolution", "example_media_resolution",
                   "temperature", "max_output_tokens", "max_examples",
                   "examples_prefer_same_style", "pdf_dpi")


# --- The pause after an error that every page would get ----------------------

# note is None while there is no pause. In a pause, one page is tried whenever
# `until` has passed, and the first answer from Gemini ends the pause.
_pause = {"note": None, "until": 0.0, "seconds": 0}


def _start_pause(error: gemini.GeminiError) -> None:
    if _pause["note"] is None or time.monotonic() >= _pause["until"]:
        _pause["seconds"] = min(_pause["seconds"] * 2 or PAUSE_SECONDS, MAX_PAUSE_SECONDS)
        _pause["until"] = time.monotonic() + _pause["seconds"]
    _pause["note"] = f"The queue is paused, and the app tries one page again every few minutes. {error}"


def _end_pause() -> None:
    _pause.update(note=None, until=0.0, seconds=0)


def key_changed() -> None:
    """Try at once whether the new key works."""
    _pause.update(until=0.0, seconds=0)
    runner.wake()


def pause_note() -> str | None:
    """Why pages are waiting although nothing is wrong with them."""
    if db.one_row("SELECT 1 FROM jobs WHERE status = 'queued' AND batch = 0 LIMIT 1") is None:
        return None
    if not gemini.credential_status()["configured"]:
        return "The pages are waiting, because no Gemini API key is set. Add one on the settings page."
    return _pause["note"]


# --- Changing the queue (called from any thread) ----------------------------

def enqueue(page_ids: list[int], priority: int = 0, batch: bool = False) -> list[int]:
    """Add a job for every page that has none waiting or running."""
    job_ids = []
    with db.tx() as conn:
        active = {row["page_id"] for row in conn.execute(
            "SELECT page_id FROM jobs WHERE status IN ('queued', 'running')")}
        created = db.now()
        for page_id in dict.fromkeys(page_ids):
            if page_id not in active:
                job_ids.append(conn.execute(
                    "INSERT INTO jobs (page_id, status, priority, created_at, batch) "
                    "VALUES (?, 'queued', ?, ?, ?)", (page_id, priority, created, int(batch))).lastrowid)
            elif priority:
                # The page is already waiting: let it move up instead, and not
                # wait for a batch.
                conn.execute("UPDATE jobs SET priority = MAX(priority, ?), batch = 0 "
                             "WHERE page_id = ? AND status = 'queued'", (priority, page_id))
    if not batch:
        _pause["until"] = 0.0  # somebody is waiting for these pages
    runner.wake()
    return job_ids


def cancel_queued() -> int:
    with db.tx() as conn:
        return conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? "
                            "WHERE status = 'queued'", (db.now(),)).rowcount


def retry_errors() -> int:
    """Queue every page again whose latest job failed. Old errors are removed."""
    with db.tx() as conn:
        rows = [(row["page_id"], row["batch"]) for row in conn.execute(
            "SELECT page_id, batch FROM jobs WHERE id IN (SELECT MAX(id) FROM jobs GROUP BY page_id) "
            "AND status = 'error' ORDER BY id")]
        conn.execute("DELETE FROM jobs WHERE status = 'error'")
        return sum(len(enqueue([page_id for page_id, kind in rows if kind == batch], batch=bool(batch)))
                   for batch in (0, 1))


def clear_finished() -> int:
    with db.tx() as conn:
        return conn.execute(
            "DELETE FROM jobs WHERE status IN ('done', 'error', 'cancelled')").rowcount


# --- One job ----------------------------------------------------------------

def _recover() -> None:
    """Jobs that were running when the server stopped go back into the queue."""
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', started_at = NULL "
                     "WHERE status = 'running' AND batch_id IS NULL")


def _claim(running: int) -> dict | None:
    """Take the next job, if there is one and another request may be sent."""
    if running >= db.get_settings()["concurrency"]:
        return None
    if db.one_row("SELECT 1 FROM jobs WHERE status = 'queued' AND batch = 0 LIMIT 1") is None:
        return None
    if _pause["note"] and (running or time.monotonic() < _pause["until"]):
        return None
    if not gemini.credential_status()["configured"]:
        return None
    with db.tx() as conn:
        row = conn.execute("SELECT id, page_id FROM jobs WHERE status = 'queued' AND batch = 0 "
                           "ORDER BY priority DESC, id LIMIT 1").fetchone()
        if row is None:
            return None
        conn.execute("UPDATE jobs SET status = 'running', started_at = ? WHERE id = ?",
                     (db.now(), row["id"]))
        return dict(row)


def _prepare(page_id: int) -> tuple[dict, dict]:
    """Returns the arguments for gemini.transcribe and the facts to store with
    the version."""
    settings = db.get_settings()
    page = services.get_page(page_id)
    prompt = db.active_prompt()
    image, params = _render(page, settings)
    examples, example_ids = [], []
    for row in services.select_examples(page, settings):
        try:
            example_image, _ = _render(row, settings)
        except Exception as error:
            # One unreadable example must not stop every other page.
            log.warning("Example page %s was left out: %s", row["id"], error)
            continue
        examples.append(gemini.Example(image_jpeg=example_image,
                                       text=textops.unlabel_illustrations(row["text"])))
        example_ids.append(row["id"])
    request = {"system_prompt": prompt["text"], "image_jpeg": image,
               "examples": examples, "settings": settings}
    facts = {"prompt_id": prompt["id"], "example_page_ids": example_ids,
             "params": {"preprocess": params,
                        "settings": {key: settings[key] for key in _MODEL_SETTINGS}}}
    return request, facts


def _render(page, settings: dict) -> tuple[bytes, dict]:
    params = services.effective_params(page, services.get_document(page["document_id"]), settings)
    image = imaging.render_processed(services.scan_path(page, settings), page["source_index"], params,
                                     pdf_dpi=settings["pdf_dpi"], cache_dir=config.cache_dir())
    return image, params


def _finish(job: dict, result: gemini.TranscriptionResult, facts: dict) -> None:
    with db.tx() as conn:
        version_id = services.add_version(
            job["page_id"], textops.clean_model_output(result.text), "model",
            model=result.model, usage=result.usage, **facts)
        conn.execute("UPDATE jobs SET status = 'done', version_id = ?, finished_at = ? WHERE id = ?",
                     (version_id, db.now(), job["id"]))


def _fail(job: dict, error: Exception) -> None:
    if isinstance(error, (gemini.GeminiError, UserError)):
        message = str(error)
    else:
        message = f"The page could not be transcribed: {error or type(error).__name__}"
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
                     (message, db.now(), job["id"]))


def _put_back(job: dict) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', started_at = NULL WHERE id = ?", (job["id"],))


async def _run_job(job: dict) -> None:
    started_in_pause = _pause["note"] is not None
    try:
        request, facts = await asyncio.to_thread(_prepare, job["page_id"])
        result = await gemini.transcribe(**request)
        if started_in_pause:
            _end_pause()
        await asyncio.to_thread(_finish, job, result, facts)
    except Exception as error:
        if isinstance(error, gemini.GeminiError) and error.account:
            log.warning("The queue is paused: %s", error)
            _start_pause(error)
            try:
                await asyncio.to_thread(_put_back, job)
            except Exception:
                log.exception("Job %s could not be put back into the queue", job["id"])
            return
        if not isinstance(error, (gemini.GeminiError, UserError)):
            log.exception("Job %s failed", job["id"])
        try:
            await asyncio.to_thread(_fail, job, error)
        except Exception:
            log.exception("The failure of job %s could not be stored", job["id"])


# --- The dispatcher ---------------------------------------------------------

class Runner:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None
        self._batch_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        from . import batch  # which needs this module
        lock.take()
        _end_pause()
        await asyncio.to_thread(_recover)
        await asyncio.to_thread(batch.recover)
        self._loop, self._event = asyncio.get_running_loop(), asyncio.Event()
        self._batch_event = asyncio.Event()
        self._tasks = [asyncio.create_task(self._dispatch(self._event)),
                       asyncio.create_task(batch.run(self._batch_event))]

    async def stop(self) -> None:
        """Stop at once. Unfinished jobs are picked up at the next start."""
        tasks, self._tasks, self._loop = self._tasks, [], None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        lock.release()

    def wake(self) -> None:
        """Look at the queue now. May be called from any thread."""
        loop, event = self._loop, self._event
        if loop and event:
            try:
                loop.call_soon_threadsafe(event.set)
                loop.call_soon_threadsafe(self._batch_event.set)
            except RuntimeError:
                pass  # the loop has just been closed

    async def _dispatch(self, event: asyncio.Event) -> None:
        running: set[asyncio.Task] = set()

        def done(task: asyncio.Task) -> None:
            running.discard(task)
            event.set()

        try:
            while True:
                event.clear()
                try:
                    while job := await asyncio.to_thread(_claim, len(running)):
                        task = asyncio.create_task(_run_job(job))
                        running.add(task)
                        task.add_done_callback(done)
                except Exception:
                    log.exception("The queue could not be read")
                try:
                    await asyncio.wait_for(event.wait(), POLL_SECONDS)
                except TimeoutError:
                    pass
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)


runner = Runner()

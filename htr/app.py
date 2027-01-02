"""The web application: all routes of the HTTP API and the static files.

Routes are plain functions, so FastAPI runs them in its thread pool and slow
work never blocks the event loop.
"""

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from . import (batch, config, db, defaults, export, gemini, guard, imaging, jobs, library, queries,
               services, uploads, validation)
from .errors import UserError, not_found

log = logging.getLogger(__name__)
api = APIRouter(prefix="/api")

NO_CACHE = {"Cache-Control": "no-cache"}
THUMB_SIDE = 320
DEFAULT_CACHE_GB = 5

Limit = Annotated[int, Query(ge=0, le=100_000)]
Offset = Annotated[int, Query(ge=0)]


class Body(BaseModel):
    """A request body. Unknown fields are refused. A field that may be left
    out but not be null has a None default without None in its type."""
    model_config = ConfigDict(extra="forbid")

    def sent(self) -> dict:
        return {key: getattr(self, key) for key in self.model_fields_set}


# --- Documents and library --------------------------------------------------

class DocumentPatch(Body):
    preprocess: dict[str, Any] | None


class ExportBody(Body):
    document_id: int | None = None


@api.get("/documents")
def list_documents():
    return queries.documents()


@api.get("/documents/{document_id}")
def get_document(document_id: int):
    return {**queries.document(document_id), "pages": queries.document_pages(document_id)}


@api.patch("/documents/{document_id}")
def patch_document(document_id: int, body: DocumentPatch):
    services.get_document(document_id)
    with db.tx() as conn:
        conn.execute("UPDATE documents SET preprocess = ? WHERE id = ?",
                     (db.dumps(services.check_overrides(body.preprocess)), document_id))
    return queries.document(document_id)


@api.get("/documents/{document_id}/pages/{number}")
def page_by_number(document_id: int, number: int):
    return {"page_id": queries.page_at(document_id, number)}


@api.post("/library/scan")
def scan_library():
    folder = library.library_dir()
    try:
        return library.scan(folder)
    except OSError as error:
        raise UserError(f"The scans folder {folder} cannot be used: {error.strerror}. "
                        "Check the folder in the settings.") from error


@api.post("/upload")
def upload(files: Annotated[list[UploadFile], File()], folder: Annotated[str, Form()] = ""):
    return uploads.save(files, folder)


@api.get("/documents/{document_id}/export.md")
def export_document(document_id: int):
    services.get_document(document_id)
    name = export.file_names()[document_id]
    return Response(export.markdown(document_id), media_type="text/markdown", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}", **NO_CACHE})


@api.post("/export")
def export_files(body: ExportBody | None = None):
    try:
        return export.export(body.document_id if body else None)
    except OSError as error:
        raise UserError(f"The files could not be written to {config.export_dir()}: "
                        f"{error.strerror}.") from error


# --- Pages ------------------------------------------------------------------

class PageChanges(Body):
    style: str = None
    is_example: bool = None
    status: Literal["transcribed", "corrected"] = None
    preprocess: dict[str, Any] | None = None


class PagePatch(PageChanges):
    current_version_id: int = None


class BulkPatch(PageChanges):
    page_ids: list[int]


@api.get("/pages")
def list_pages(document_id: int | None = None,
               status: Literal["new", "transcribed", "corrected", ""] = "",
               style: str = "", is_example: bool | None = None, has_uncertain: bool = False,
               limit: Limit = 500, offset: Offset = 0):
    return queries.list_pages(document_id=document_id, status=status, style=style,
                              is_example=is_example, has_uncertain=has_uncertain,
                              limit=limit, offset=offset)


@api.get("/pages/next")
def next_page(after: int | None = None,
              filter: Literal["review", "uncertain", "new"] = "review"):
    return {"page_id": queries.next_page(after, filter)}


@api.post("/pages/bulk")
def patch_pages(body: BulkPatch):
    changes = body.sent()
    page_ids = changes.pop("page_ids")
    return {"updated": services.update_pages(page_ids, changes) if changes else 0}


@api.get("/pages/{page_id}")
def get_page(page_id: int):
    return queries.page_detail(page_id)


@api.patch("/pages/{page_id}")
def patch_page(page_id: int, body: PagePatch):
    services.update_page(page_id, body.sent())
    return queries.page_detail(page_id)


@api.get("/pages/{page_id}/image")
def page_image(request: Request, page_id: int,
               variant: Literal["processed", "original", "thumb"] = "processed", params: str = ""):
    page = services.get_page(page_id)
    settings = db.get_settings()
    path = services.scan_path(page, settings)
    values = services.effective_params(page, services.get_document(page["document_id"]), settings)
    # A preview of unsaved values is not kept on disk: moving a slider would
    # leave many large files behind.
    cache_dir = config.cache_dir()
    if params:
        try:
            preview = json.loads(params)
        except ValueError:
            preview = None
        if not isinstance(preview, dict):
            raise UserError("The image processing values could not be read.")
        values = imaging.normalize_params({**values, **preview})
        if variant != "thumb":
            cache_dir = None
    source = {"path": path, "page_index": page["source_index"], "pdf_dpi": settings["pdf_dpi"]}
    try:
        # The browser asks every time and gets a short answer while nothing has
        # changed, so a new scan or another rotation shows at once.
        used = values if variant == "processed" else values["rotate"]
        tag = f'"{imaging.image_tag(**source, variant=variant, params=used)}"'
        headers = {"Cache-Control": "private, no-cache", "ETag": tag}
        if tag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        source["cache_dir"] = cache_dir
        if variant == "processed":
            data = imaging.render_processed(params=values, **source)
        else:
            data = imaging.render_original(max_side=THUMB_SIDE if variant == "thumb" else 0,
                                           rotate=values["rotate"], **source)
    except Exception as error:
        log.warning("Page %s could not be shown: %s", page_id, error)
        raise UserError(f"The image in {page['source_file']} could not be read: {error}", 422) from error
    return Response(data, media_type="image/jpeg", headers=headers)


@api.get("/pages/{page_id}/examples")
def page_examples(page_id: int):
    page = services.get_page(page_id)
    settings = db.get_settings()
    return {
        "examples": [{"page_id": row["id"], "document_name": row["document_name"],
                      "page_number": row["page_number"], "style": row["style"]}
                     for row in services.select_examples(page, settings)],
        "available": services.count_example_candidates(page),
        "max_examples": settings["max_examples"],
    }


@api.get("/styles")
def list_styles():
    return queries.styles()


# --- Versions ---------------------------------------------------------------

class VersionText(Body):
    text: str
    base: str = None  # the text that the client last received for this version


class NewVersion(Body):
    text: str | None = None
    copy_of: int | None = None


@api.get("/versions/{version_id}")
def get_version(version_id: int):
    return queries.version_detail(version_id)


@api.put("/versions/{version_id}")
def put_version(version_id: int, body: VersionText):
    services.save_version_text(version_id, body.text, body.base)
    return queries.version_detail(version_id)


@api.post("/pages/{page_id}/versions")
def post_version(page_id: int, body: NewVersion | None = None):
    body = body or NewVersion()
    return queries.version_detail(services.add_manual_version(page_id, body.text, body.copy_of))


@api.delete("/versions/{version_id}")
def delete_version(version_id: int):
    return queries.page_detail(services.delete_version(version_id))


@api.get("/diff")
def diff(a: str, b: str):
    return queries.diff(a, b)


# --- Transcription ----------------------------------------------------------

class TranscribeBody(Body):
    page_ids: list[int] | None = None
    document_id: int | None = None
    only_new: bool = False
    all_new: bool = False
    priority: bool = False
    batch: bool = False


def _require_credential() -> None:
    if not config.fake_model() and not gemini.credential_status()["configured"]:
        raise UserError("No Gemini API key is set yet. Add one on the settings page, then try again.")


def _pages_to_transcribe(body: TranscribeBody) -> list:
    """Rows with the id and the missing flag of every page that was asked for."""
    columns = "SELECT id, document_id, page_number, missing FROM pages WHERE "
    if (body.page_ids is not None) + (body.document_id is not None) + body.all_new != 1:
        raise UserError("Choose what to transcribe: some pages, one document or all new pages.")
    if body.page_ids is not None:
        rows = {row["id"]: row for row in db.all_rows(
            columns + "id IN (SELECT value FROM json_each(?))", (json.dumps(body.page_ids),))}
        wanted = list(dict.fromkeys(body.page_ids))
        if len(rows) != len(wanted):
            raise not_found("page")
        return [rows[page_id] for page_id in wanted]
    if body.document_id is not None:
        services.get_document(body.document_id)
        only_new = " AND status = 'new'" if body.only_new else ""
        return db.all_rows(columns + f"document_id = ?{only_new} ORDER BY page_number",
                           (body.document_id,))
    return queries.in_library_order(db.all_rows(columns + "status = 'new'"))


@api.post("/transcribe")
def transcribe(body: TranscribeBody):
    rows = _pages_to_transcribe(body)
    _require_credential()
    if body.batch:
        batch.require_support()
    page_ids = [row["id"] for row in rows if not row["missing"]]
    if rows and not page_ids:
        raise UserError("The scans of these pages are not in the scans folder any more. "
                        "Put the files back and scan the folder again.")
    job_ids = jobs.enqueue(page_ids, int(body.priority), body.batch)
    return {"queued": len(job_ids), "job_ids": job_ids, "skipped": len(rows) - len(job_ids)}


@api.get("/jobs")
def list_jobs():
    return queries.jobs_summary()


@api.post("/jobs/cancel")
def cancel_jobs():
    return {"cancelled": jobs.cancel_queued()}


@api.post("/jobs/retry-errors")
def retry_jobs():
    _require_credential()
    return {"queued": jobs.retry_errors()}


@api.post("/jobs/clear")
def clear_jobs():
    return {"cleared": jobs.clear_finished()}


@api.post("/batches/{batch_id}/cancel")
def cancel_batch(batch_id: int):
    batch.cancel(batch_id)
    return {"cancelled": True}


@api.get("/jobs/{job_id}")
def get_job(job_id: int):
    row = db.one_row("SELECT id, page_id, status, error, version_id FROM jobs WHERE id = ?", (job_id,))
    if row is None:
        raise not_found("job")
    return dict(row)


# --- Examples, prompt, settings, search -------------------------------------

class PromptBody(Body):
    text: str


class CredentialBody(Body):
    api_key: str


@api.get("/examples/overview")
def examples_overview():
    return queries.examples_overview()


@api.get("/prompt")
def get_prompt():
    return {**queries.prompts(), "default_text": defaults.DEFAULT_PROMPT}


@api.put("/prompt")
def put_prompt(body: PromptBody):
    if not body.text.strip():
        raise UserError("The prompt cannot be empty. Write some instructions or go back to the default prompt.")
    db.save_prompt(body.text)
    return get_prompt()


@api.get("/prompts/{prompt_id}")
def get_old_prompt(prompt_id: int):
    row = db.one_row("SELECT id, text, created_at FROM prompts WHERE id = ?", (prompt_id,))
    if row is None:
        raise not_found("prompt")
    return dict(row)


@api.get("/settings")
def get_settings():
    values = db.get_settings()
    return {"values": values, "defaults": defaults.DEFAULT_SETTINGS, "spec": defaults.SETTINGS_SPEC,
            "preprocess_spec": defaults.PREPROCESS_SPEC,
            "library_dir": str(library.library_dir(values))}


@api.put("/settings")
def put_settings(body: dict[str, Any]):
    # Trying a slow pattern takes seconds, in which others may want to write.
    values = validation.check_settings(body, db.get_settings())
    with db.tx():
        if "preprocess" in values:
            values["preprocess"] = imaging.normalize_params(
                {**db.get_settings()["preprocess"], **values["preprocess"]})
        db.save_settings(values)
    jobs.runner.wake()  # the number of parallel requests may have changed
    return get_settings()


@api.get("/credential")
def get_credential():
    return gemini.credential_status()


@api.put("/credential")
def put_credential(body: CredentialBody):
    try:
        used = gemini.save_api_key(body.api_key)
    except gemini.GeminiError as error:
        raise UserError(str(error)) from error
    return {**gemini.credential_status(), "used": used}


@api.get("/search")
def search(q: str = "", case: bool = False, limit: Limit = 500, document_id: int | None = None):
    return queries.search(q, case, limit, document_id)


# --- The application --------------------------------------------------------

class FreshStaticFiles(StaticFiles):
    """Static files that the browser checks for changes on every load."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(NO_CACHE)
        return response


def _validation_message(error: RequestValidationError) -> str:
    first = error.errors()[0]
    place = [str(part) for part in first["loc"][1:]]
    if not place or first["type"] == "json_invalid":
        return "The request could not be read."
    return f'The value of "{".".join(place)}" cannot be used: {first["msg"]}.'


def _cache_limit() -> int:
    """The size in bytes to which the image cache is cut at every start."""
    value = os.environ.get("HTR_CACHE_GB", "")
    try:
        return max(0, int(float(value or DEFAULT_CACHE_GB) * 1e9))
    except (ValueError, OverflowError):
        log.warning("HTR_CACHE_GB is not a number: %s. The limit is %s GB.", value, DEFAULT_CACHE_GB)
        return DEFAULT_CACHE_GB * 10 ** 9


def _refuse(message: str, status: int = 400) -> JSONResponse:
    # The message may repeat what was sent, even what cannot be written as UTF-8.
    return JSONResponse({"detail": message.encode("utf-8", "replace").decode()}, status)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    db.init()
    threading.Thread(target=imaging.prune_cache, args=(config.cache_dir(), _cache_limit()),
                     name="prune-cache", daemon=True).start()
    await jobs.runner.start()
    yield
    await jobs.runner.stop()
    await gemini.aclose()
    db.checkpoint()


def create_app() -> FastAPI:
    app = FastAPI(title="HTR-GUI", lifespan=_lifespan)
    app.add_middleware(guard.Guard)

    @app.exception_handler(UserError)
    def user_error(request: Request, error: UserError):
        return _refuse(error.message, error.status)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError):
        return _refuse(_validation_message(error), 422)

    # SQLite refuses these two when a route hands it such a value.
    @app.exception_handler(OverflowError)
    def too_large(request: Request, error: OverflowError):
        if "SQLite" not in str(error):
            raise error
        return _refuse("The request contains a number that is too large.")

    @app.exception_handler(UnicodeEncodeError)
    def half_character(request: Request, error: UnicodeEncodeError):
        return _refuse("The text contains a broken character that cannot be stored. Remove it and try again.")

    @app.exception_handler(Exception)
    def unexpected_error(request: Request, error: Exception):
        return _refuse("Something went wrong in the app. The terminal it runs in shows the details.", 500)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(config.STATIC_DIR / "index.html", headers=NO_CACHE)

    app.include_router(api)
    app.mount("/static", FreshStaticFiles(directory=config.STATIC_DIR), name="static")
    return app


app = create_app()

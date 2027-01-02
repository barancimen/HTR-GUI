"""The request to Gemini: credentials, the request itself, retries, errors.

Error messages raised here are shown to the user as they are, and never
contain the API key.
"""

import asyncio
import hashlib
import os
import random
import re
import socket
import ssl
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx
from dotenv import dotenv_values
from google import genai
from google.auth import exceptions as auth_exceptions
from google.genai import errors, types

from . import config, defaults

try:  # The SDK uses httpx2 instead of httpx when it is installed.
    import httpx2
except ImportError:
    httpx2 = None

_HTTP_LIBS = tuple(lib for lib in (httpx, httpx2) if lib is not None)
_TIMEOUT_ERRORS = (TimeoutError, *(lib.TimeoutException for lib in _HTTP_LIBS))
# No connection could be made at all, so the next page would fail as well.
_NO_CONNECTION_ERRORS = (ConnectionRefusedError, socket.gaierror, auth_exceptions.TransportError,
                         *(error for lib in _HTTP_LIBS
                           for error in (lib.ConnectError, lib.ConnectTimeout, lib.ProxyError)))
_CONNECTION_ERRORS = (*_NO_CONNECTION_ERRORS, ConnectionError, ssl.SSLError,
                      *(lib.TransportError for lib in _HTTP_LIBS))

# For calls that set no timeout themselves. The SDK would wait for ever.
DEFAULT_TIMEOUT_MS = 60_000
RETRYABLE_CODES = {408, 429, 500, 502, 503, 504, 529}
MAX_BACKOFF_S = 60.0
# When Google asks for a longer wait than this, give up instead of blocking
# the queue.
MAX_SUGGESTED_DELAY_S = 300.0

_KEY_NAMES = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
_LABELS = {spec["key"]: spec["label"] for spec in defaults.SETTINGS_SPEC}
_RESOLUTIONS = {
    "low": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_LOW,
    "medium": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM,
    "high": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH,
    "ultra_high": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_ULTRA_HIGH,
}

_sleep = asyncio.sleep  # replaced in tests

_lock = threading.RLock()
_from_file: dict[str, str] = {}  # variables we copied from the env file
_client = None
_client_key = None


@dataclass
class Example:
    image_jpeg: bytes
    text: str


@dataclass
class TranscriptionResult:
    text: str
    model: str
    usage: dict = field(default_factory=dict)


class GeminiError(Exception):
    """retryable: the same request may work later. account: the cause is the key,
    the account or the connection, so every other page would fail as well."""

    def __init__(self, message: str, retryable: bool = False, account: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.account = account


# --- Credentials ------------------------------------------------------------

def _load_env() -> None:
    """Copy the credentials in the env file into os.environ without overriding
    variables that were set outside it. Values that came from the file follow
    later edits to it. Empty variables count as not set."""
    with _lock:
        path = config.env_file()
        values = dotenv_values(path) if path.is_file() else {}
        values = {k: v for k, v in values.items() if v and k.startswith(("GEMINI_", "GOOGLE_"))}
        for name, old in list(_from_file.items()):
            if os.environ.get(name) != old:
                del _from_file[name]  # changed by someone else since
            elif name not in values:
                del _from_file[name]
                del os.environ[name]
        for name, value in values.items():
            if not os.environ.get(name, "").strip() or name in _from_file:
                os.environ[name] = value
                _from_file[name] = value


def _uses_vertex() -> bool:
    # Same rule as the SDK: the newer variable wins when both are set.
    value = os.environ.get("GOOGLE_GENAI_USE_ENTERPRISE")
    if value is None:
        value = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "")
    return value.lower() in ("true", "1")


def _key_name() -> str | None:
    return next((n for n in _KEY_NAMES if os.environ.get(n, "").strip()), None)


def credential_status() -> dict:
    if config.fake_model():
        return {"configured": True, "source": "fake"}
    with _lock:
        _load_env()
        if _uses_vertex():
            return {"configured": True, "source": "vertex"}
        name = _key_name()
        if name is None:
            return {"configured": False, "source": None}
        source = "env_file" if name in _from_file else "environment"
        return {"configured": True, "source": source}


def save_api_key(api_key: str) -> bool:
    """Store the key in the env file. Returns whether it is used: a key or
    Vertex AI set in the environment of the app comes first."""
    api_key = api_key.strip()
    if not api_key:
        raise GeminiError("The API key is empty.")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=:-]+", api_key):
        raise GeminiError("This does not look like an API key. It contains a space or "
                          "another character that keys do not have.")
    with _lock:
        path = config.env_file()
        old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        line, lines, written = f"GEMINI_API_KEY={api_key}", [], False
        for existing in old:
            if re.match(r"\s*(export\s+)?GEMINI_API_KEY\s*=", existing):
                if not written:
                    lines.append(line)
                    written = True
            else:
                lines.append(existing)
        if not written:
            lines.append(line)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Written to a private file first, so the key is never readable by
        # others and a failed write leaves the old file intact.
        temp = path.with_name(path.name + ".tmp")
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(temp, path)
        _load_env()
        used = not _uses_vertex() and os.environ["GEMINI_API_KEY"].strip() == api_key
    from . import jobs  # which needs this module
    jobs.key_changed()
    return used


def _get_client():
    """The shared client, rebuilt when the key or the Vertex settings change."""
    global _client, _client_key
    with _lock:
        _load_env()
        vertex = _uses_vertex()
        name = _key_name()
        if not vertex and name is None:
            raise GeminiError("No Gemini API key is configured. Add one on the settings "
                              "page, or put GEMINI_API_KEY in the .env file.", account=True)
        key = (vertex, os.environ.get(name) if name else None,
               *(os.environ.get(n) for n in (
                   "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
                   "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_API_VERSION")))
        if _client is None or key != _client_key:
            if vertex:
                _client = genai.Client(http_options=types.HttpOptions(timeout=DEFAULT_TIMEOUT_MS))
            else:
                # Google documents the media resolution of a single image for
                # v1beta, but the SDK calls v1 unless told otherwise.
                env_version = os.environ.get("GOOGLE_GENAI_API_VERSION", "").strip()
                version = "v1beta" if not env_version or env_version == "beta" else env_version
                # The SDK would prefer GOOGLE_API_KEY. Passing the key makes the
                # one saved in the app win.
                _client = genai.Client(
                    api_key=os.environ[name].strip(),
                    http_options=types.HttpOptions(api_version=version, timeout=DEFAULT_TIMEOUT_MS))
            _client_key = key
        return _client


async def aclose() -> None:
    """Close the shared client's HTTP pools on shutdown."""
    global _client, _client_key
    with _lock:
        client, _client, _client_key = _client, None, None
    if client is None:
        return
    if hasattr(client, "aio") and hasattr(client.aio, "aclose"):
        await client.aio.aclose()
    if hasattr(client, "close"):
        client.close()


# --- The request ------------------------------------------------------------

def _resolution(settings: dict, setting: str) -> types.PartMediaResolutionLevel | None:
    value = settings.get(setting) or ""
    if value and value not in _RESOLUTIONS:
        raise GeminiError(f'The setting "{_LABELS[setting]}" has the unknown value '
                          f'"{value}". Choose another value in the settings.')
    return _RESOLUTIONS.get(value)


def _image_part(image_jpeg: bytes, settings: dict, setting: str) -> types.Part:
    return types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg",
                                 media_resolution=_resolution(settings, setting))


def build_contents(image_jpeg: bytes, examples: list[Example], settings: dict) -> list:
    def user_turn(image: bytes, setting: str) -> types.Content:
        return types.Content(role="user", parts=[
            _image_part(image, settings, setting),
            types.Part.from_text(text=defaults.USER_INSTRUCTION)])

    contents = []
    for example in examples:
        contents.append(user_turn(example.image_jpeg, "example_media_resolution"))
        contents.append(types.Content(
            role="model", parts=[types.Part.from_text(text=example.text)]))
    contents.append(user_turn(image_jpeg, "media_resolution"))
    return contents


def _build_config(system_prompt: str, settings: dict,
                  timeout_s: float) -> types.GenerateContentConfig:
    options = {}
    if settings.get("thinking_level"):
        options["thinking_config"] = types.ThinkingConfig(
            thinking_level=settings["thinking_level"])
    for name in ("temperature", "max_output_tokens"):
        if settings.get(name) not in (None, ""):
            options[name] = settings[name]
    return types.GenerateContentConfig(
        system_instruction=system_prompt or None,
        http_options=types.HttpOptions(
            timeout=int(timeout_s * 1000),  # milliseconds
            # Retries are done in transcribe().
            retry_options=types.HttpRetryOptions(attempts=1)),
        **options)


async def transcribe(*, system_prompt: str, image_jpeg: bytes,
                     examples: list[Example], settings: dict) -> TranscriptionResult:
    settings = {**defaults.DEFAULT_SETTINGS, **settings}
    if config.fake_model():
        return await _fake_transcribe(system_prompt, image_jpeg, examples, settings)

    timeout_s = float(settings["request_timeout_s"])
    max_retries = int(settings["max_retries"])
    contents = build_contents(image_jpeg, examples, settings)
    request_config = _build_config(system_prompt, settings, timeout_s)

    attempt = 0
    while True:
        error, suggested = None, None
        try:
            client = await asyncio.to_thread(_get_client)
            # The HTTP timeout restarts whenever data arrives, so the whole
            # call is limited too, slightly later to let the HTTP one go first.
            async with asyncio.timeout(timeout_s + 5):
                response = await client.aio.models.generate_content(
                    model=settings["model"], contents=contents, config=request_config)
        except Exception as exc:
            error = _explain(exc, settings, len(examples), attempt + 1)
            suggested = _suggested_delay(exc)
        # Raised outside the except block, so the original exception, which
        # may quote the key, is not attached to ours.
        if error is None:
            return _read_response(response, settings)
        if (not error.retryable or attempt >= max_retries
                or (suggested or 0) > MAX_SUGGESTED_DELAY_S):
            raise error
        delay = min(MAX_BACKOFF_S, 2.0 ** attempt) * random.uniform(0.5, 1.0)
        if suggested is not None:
            delay = max(delay, suggested + random.uniform(0, 1))
        await _sleep(delay)
        attempt += 1


def _detail(message: str | None) -> str:
    text = _redact(str(message)).strip() if message else ""
    return f" Google's message: {text}" if text else ""


def _read_response(response, settings: dict) -> TranscriptionResult:
    feedback = response.prompt_feedback
    if feedback and feedback.block_reason:
        raise GeminiError(f"Gemini refused to process this page ({_name(feedback.block_reason)}). "
                          "The page, an example page or the prompt set off one of its filters."
                          + _detail(getattr(feedback, "block_reason_message", None)))
    if not response.candidates:
        raise GeminiError("Gemini returned no answer for this page. Try again.")

    candidate = response.candidates[0]
    reason = _name(candidate.finish_reason) if candidate.finish_reason else "STOP"
    detail = _detail(getattr(candidate, "finish_message", None))
    if reason == "MAX_TOKENS":
        raise GeminiError(
            "The transcription was cut off because it reached the output limit (MAX_TOKENS). "
            f'Raise the setting "{_LABELS["max_output_tokens"]}" or lower '
            f'"{_LABELS["thinking_level"]}", because thinking counts towards the limit.{detail}')
    if reason == "RECITATION":
        raise GeminiError("Gemini stopped because the text resembles published material "
                          f"(RECITATION). Try again, or transcribe this page by hand.{detail}")
    if reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "MODEL_ARMOR",
                  "IMAGE_SAFETY", "IMAGE_PROHIBITED_CONTENT"):
        raise GeminiError(f"Gemini stopped because one of its content filters was set off ({reason}). "
                          f"Try again, or transcribe this page by hand.{detail}")
    if reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
        raise GeminiError(f"Gemini stopped before it finished the page ({reason}). Try again.{detail}")

    parts = (candidate.content.parts if candidate.content else None) or []
    text = "".join(p.text for p in parts if p.text and not p.thought)
    if not text.strip():
        raise GeminiError("Gemini returned an empty answer for this page. Try again.")

    usage = response.usage_metadata
    counts = {ours: int(getattr(usage, theirs, None) or 0) for ours, theirs in (
        ("prompt_tokens", "prompt_token_count"),
        ("output_tokens", "candidates_token_count"),
        ("thinking_tokens", "thoughts_token_count"),
        ("cached_tokens", "cached_content_token_count"),
        ("total_tokens", "total_token_count"))}
    # Google can route a retired model to its successor, so record the model
    # that answered.
    model = (response.model_version or settings["model"]).rsplit("/", 1)[-1]
    return TranscriptionResult(text=text, model=model, usage=counts)


# --- Errors -----------------------------------------------------------------

def _name(value) -> str:
    return str(getattr(value, "value", value))


def _redact(text: str) -> str:
    for name in _KEY_NAMES:
        key = os.environ.get(name, "").strip()
        if key:
            text = text.replace(key, "[API key]")
    return re.sub(r"\b(AIza|AQ\.)[\w.-]{10,}", "[API key]", text)


def _error_details(exc: errors.APIError) -> list[dict]:
    body = exc.details if isinstance(exc.details, dict) else {}
    body = body.get("error", body)
    details = body.get("details") if isinstance(body, dict) else None
    return [d for d in details if isinstance(d, dict)] if isinstance(details, list) else []


def _suggested_delay(exc: Exception) -> float | None:
    """The wait in seconds that the API asked for, if it did."""
    if not isinstance(exc, errors.APIError):
        return None
    values = [d.get("retryDelay") for d in _error_details(exc)]
    headers = getattr(exc.response, "headers", None)
    if headers is not None:
        values.append(headers.get("retry-after"))
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s?", text)
        if match:
            return float(match[1])
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    return None


def _setting(key: str, settings: dict) -> str:
    value = settings.get(key)
    return f'"{_LABELS[key]}" (now {"empty" if value in (None, "") else value})'


def _explain(exc: Exception, settings: dict, example_count: int, tries: int) -> GeminiError:
    """Turn any exception from the request into a message for the user."""
    tried = f" The request was tried {tries} times." if tries > 1 else ""
    if isinstance(exc, GeminiError):
        return exc
    if isinstance(exc, errors.APIError):
        return _explain_api_error(exc, settings, example_count, tried)
    if isinstance(exc, _TIMEOUT_ERRORS) and not isinstance(exc, _NO_CONNECTION_ERRORS):
        return GeminiError(
            f"Gemini did not answer within {settings['request_timeout_s']} seconds.{tried} "
            f'Try again later, or raise the setting "{_LABELS["request_timeout_s"]}".',
            retryable=True)
    if isinstance(exc, _CONNECTION_ERRORS):
        return GeminiError("Gemini could not be reached. Check the internet connection." + tried,
                           retryable=True, account=isinstance(exc, _NO_CONNECTION_ERRORS))
    if isinstance(exc, auth_exceptions.GoogleAuthError):
        return GeminiError("Signing in to Google Cloud failed. Check the Google Cloud "
                           f"credentials on this computer. Details: {_redact(str(exc))}", account=True)
    return GeminiError("The request to Gemini failed unexpectedly. "
                       f"Details: {type(exc).__name__}: {_redact(str(exc))}")


def _explain_api_error(exc: errors.APIError, settings: dict, example_count: int,
                       tried: str) -> GeminiError:
    code = exc.code
    message = _redact(str(exc.message or exc.status or "no details")).strip()
    said = f" Google's message: {message}"
    low = message.lower()
    reasons = {d.get("reason") for d in _error_details(exc)}

    if code == 429:
        return GeminiError(
            f"The usage limit of your Google account was reached.{tried} Wait a while and try "
            f'again, or lower the setting "{_LABELS["concurrency"]}".{said}', retryable=True, account=True)
    if code in RETRYABLE_CODES:
        return GeminiError(f"Gemini is overloaded or has a temporary problem (error {code})."
                           f"{tried} Try again later.{said}", retryable=True)
    if code == 401 or "API_KEY_INVALID" in reasons or "api key not valid" in low \
            or "api key expired" in low:
        return GeminiError("Google did not accept the API key. Check the key on the "
                           f"settings page.{said}", account=True)
    if code == 402:
        return GeminiError("The prepaid credit of your Google account is used up. Add credit "
                           f"in Google AI Studio.{said}", account=True)
    if code == 403:
        return GeminiError("Google refused access. The API key may be blocked, or your Google "
                           f"project may need attention in Google AI Studio.{said}", account=True)
    if code == 404:
        return GeminiError(
            f'Google does not offer the model "{settings["model"]}" to you. It may be misspelled '
            f'or withdrawn. Check the setting "{_LABELS["model"]}".{said}')
    if code == 413 or "payload size" in low or "request size" in low:
        return GeminiError(
            f'The request is too large. Lower the setting "{_LABELS["max_examples"]}", or make '
            f"the images smaller in the image processing settings.{said}")
    if "token count" in low and "exceed" in low:
        return GeminiError("The request has more tokens than the model accepts. Lower the "
                           f'setting "{_LABELS["max_examples"]}".{said}')

    resolution = ["media_resolution"] if settings.get("media_resolution") else []
    if example_count and settings.get("example_media_resolution"):
        resolution.append("example_media_resolution")
    if code == 400:
        for pattern, keys in (
                (r"media.?resolution", resolution or ["media_resolution"]),
                (r"thinking", ["thinking_level"]),
                (r"temperature", ["temperature"]),
                (r"max.?output.?tokens", ["max_output_tokens"])):
            if re.search(pattern, low):
                names = " or ".join(_setting(k, settings) for k in keys)
                return GeminiError(f'The model "{settings["model"]}" does not accept the value of '
                                   f"a setting. Change {names}.{said}")
        if exc.status == "INVALID_ARGUMENT":
            # Google often does not say which argument it means.
            keys = resolution + [k for k in ("thinking_level", "temperature", "max_output_tokens")
                                 if settings.get(k) not in (None, "")]
            hint = ""
            if keys:
                hint = (" If the message does not name the cause, a setting may have a value that "
                        "this model does not accept. Try changing these one at a time: "
                        + ", ".join(_setting(k, settings) for k in keys) + ".")
            return GeminiError(f"Google rejected the request.{said}{hint}")
        if exc.status == "FAILED_PRECONDITION":
            return GeminiError(f"Google rejected the request (error {code}).{said}", account=True)
    return GeminiError(f"Google rejected the request (error {code}).{said}")


# --- Fake mode --------------------------------------------------------------

_FAKE_DATES = ["3 March 2019", "Tuesday, 14 May", "21.09.2020", "Nov 2nd", "7 January 2018"]
_FAKE_FOODS = ["éclairs", "jalapeños", "crème fraîche", "smørrebrød", "rosé", "pâté"]
_FAKE_GUESSES = ["harbour", "Thursday", "receipt", "Margaret", "lantern", "seventeen"]
_FAKE_PLACES = ["the library", "the ferry", "the old market", "the station", "the workshop"]
_FAKE_DRAWINGS = ["a bicycle", "a teapot", "a map of a garden", "a cat on a chair",
                  "a diagram with arrows"]


async def _fake_transcribe(system_prompt: str, image_jpeg: bytes,
                           examples: list[Example], settings: dict) -> TranscriptionResult:
    await _sleep(0.3)
    if "FAKE_ERROR" in system_prompt:
        raise GeminiError("This is a made-up error, because the prompt contains FAKE_ERROR.")
    count = len(examples)
    page = hashlib.sha256(image_jpeg).digest()
    both = hashlib.sha256(page + str(count).encode()).digest()
    first = both[0] % len(_FAKE_GUESSES)
    second = (first + 1 + both[1] % (len(_FAKE_GUESSES) - 1)) % len(_FAKE_GUESSES)
    text = f"""\
# {_FAKE_DATES[page[0] % len(_FAKE_DATES)]}

Walked to {_FAKE_PLACES[page[1] % len(_FAKE_PLACES)]} before the rain. \
Note number {int.from_bytes(page[2:5])}. Somebody had left a {{?{_FAKE_GUESSES[first]}?}} on the bench.

- Things to do
    - Buy {_FAKE_FOODS[page[5] % len(_FAKE_FOODS)]} and {both[2] % 20 + 2} envelopes
        - Ask about the {{?{_FAKE_GUESSES[second]}?}}
    - Return the books to {{??}}
- Letters to answer: {count}

[Illustration: {_FAKE_DRAWINGS[page[6] % len(_FAKE_DRAWINGS)]}]

Slept early.
"""
    prompt_tokens = 900 + 1120 * (count + 1)
    return TranscriptionResult(text=text, model=settings["model"], usage={
        "prompt_tokens": prompt_tokens, "output_tokens": 120, "thinking_tokens": 0,
        "cached_tokens": 0, "total_tokens": prompt_tokens + 120})

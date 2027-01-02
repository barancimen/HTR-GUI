import asyncio
import os
import re
import stat
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors, types

from htr import config, defaults, gemini

KEY = "AIzaTestKey-0123456789"
VARIABLES = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
             "GOOGLE_GENAI_USE_ENTERPRISE", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
             "GOOGLE_GENAI_API_VERSION", "HTR_FAKE_MODEL")


@pytest.fixture(autouse=True)
def env_file(tmp_path, monkeypatch):
    saved = dict(os.environ)
    for name in VARIABLES:
        os.environ.pop(name, None)
    path = tmp_path / ".env"
    os.environ["HTR_ENV_FILE"] = str(path)
    monkeypatch.setattr(gemini, "_client", None)
    monkeypatch.setattr(gemini, "_client_key", None)
    gemini._from_file.clear()
    yield path
    gemini._from_file.clear()
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def sleeps(monkeypatch):
    delays = []

    async def sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(gemini, "_sleep", sleep)
    return delays


def settings(**changes):
    return {**defaults.DEFAULT_SETTINGS, **changes}


def answer(text="# 1 May\n\nHello", finish="STOP", **extra):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(
            content=types.Content(role="model", parts=[
                types.Part(text="a thought", thought=True), types.Part(text=text)]),
            finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10, candidates_token_count=5, total_token_count=15),
        **extra)


def api_error(code, message="bad", status="X", details=None):
    return errors.APIError(code, {"error": {
        "code": code, "message": message, "status": status, "details": details or []}})


@pytest.fixture
def stub(monkeypatch, sleeps):
    """Replaces genai.Client. Put the outcomes of successive calls in `outcomes`."""
    os.environ["GEMINI_API_KEY"] = KEY
    state = SimpleNamespace(outcomes=[], calls=[], clients=[], sleeps=sleeps)

    async def generate_content(**kwargs):
        state.calls.append(kwargs)
        outcome = state.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def client(**kwargs):
        state.clients.append(kwargs)
        return SimpleNamespace(aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content)))

    monkeypatch.setattr(gemini.genai, "Client", client)
    return state


def run(examples=(), prompt="Transcribe.", image=b"image", **changes):
    return asyncio.run(gemini.transcribe(
        system_prompt=prompt, image_jpeg=image, examples=list(examples),
        settings=settings(**changes)))


def failure(**kwargs):
    with pytest.raises(gemini.GeminiError) as info:
        run(**kwargs)
    assert KEY not in str(info.value)
    assert info.value.__context__ is None and info.value.__cause__ is None
    return info.value


# --- Fake mode

def test_fake_page(sleeps):
    os.environ["HTR_FAKE_MODEL"] = "1"
    result = run()
    assert result.text.startswith("# ")
    assert re.search(r"^    - ", result.text, re.M) and re.search(r"^        - ", result.text, re.M)
    assert re.search(r"[^\x00-\x7f]", result.text)
    assert len(re.findall(r"\{\?[^?]+\?\}", result.text)) == 2
    assert result.text.count("{??}") == 1
    assert len(re.findall(r"^\[Illustration: [^\]|]+\]$", result.text, re.M)) == 1
    assert set(result.usage) == {"prompt_tokens", "output_tokens", "thinking_tokens",
                                 "cached_tokens", "total_tokens"}
    assert result.model == defaults.DEFAULT_SETTINGS["model"]
    assert sleeps == [0.3]


def test_fake_page_depends_only_on_the_input(sleeps):
    os.environ["HTR_FAKE_MODEL"] = "1"
    example = gemini.Example(b"x", "y")
    assert run().text == run().text
    texts = {run(image=bytes([i]), examples=[example] * n).text
             for i in range(10) for n in range(3)}
    assert len(texts) == 30


def test_fake_error(sleeps):
    os.environ["HTR_FAKE_MODEL"] = "1"
    assert "FAKE_ERROR" in str(failure(prompt="x FAKE_ERROR x"))


# --- Contents and config

def test_build_contents():
    contents = gemini.build_contents(
        b"page", [gemini.Example(b"one", "first"), gemini.Example(b"two", "second")],
        settings(media_resolution="ultra_high", example_media_resolution="low"))
    assert [c.role for c in contents] == ["user", "model", "user", "model", "user"]
    assert [c.parts[0].inline_data.data for c in contents[::2]] == [b"one", b"two", b"page"]
    assert [c.parts[1].text for c in contents[::2]] == [defaults.USER_INSTRUCTION] * 3
    assert [c.parts[0].text for c in contents[1::2]] == ["first", "second"]
    assert [c.parts[0].media_resolution.level.value for c in contents[::2]] == [
        "MEDIA_RESOLUTION_LOW", "MEDIA_RESOLUTION_LOW", "MEDIA_RESOLUTION_ULTRA_HIGH"]


def test_build_contents_without_resolution():
    [turn] = gemini.build_contents(b"page", [], settings(media_resolution=""))
    assert turn.parts[0].media_resolution is None


def test_unknown_resolution_names_the_setting():
    with pytest.raises(gemini.GeminiError, match="Image resolution for the page"):
        gemini.build_contents(b"page", [], settings(media_resolution="huge"))


def test_request_options(stub):
    stub.outcomes = [answer(), answer()]
    run(temperature=0, thinking_level="medium", request_timeout_s=20)
    run(temperature=None, thinking_level="", max_output_tokens=None)
    first, second = (c["config"] for c in stub.calls)
    assert stub.calls[0]["model"] == "gemini-3.1-flash-lite"
    assert first.system_instruction == "Transcribe."
    assert first.temperature == 0
    assert first.max_output_tokens == 16384
    assert first.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert first.http_options.timeout == 20_000
    assert first.http_options.retry_options.attempts == 1
    assert second.temperature is None and second.max_output_tokens is None
    assert second.thinking_config is None


# --- Answers

def test_success(stub):
    stub.outcomes = [answer(model_version="gemini-3.1-flash-lite")]
    result = run()
    assert result.text == "# 1 May\n\nHello"
    assert result.model == "gemini-3.1-flash-lite"
    assert result.usage == {"prompt_tokens": 10, "output_tokens": 5, "thinking_tokens": 0,
                            "cached_tokens": 0, "total_tokens": 15}


@pytest.mark.parametrize("response, expected", [
    (answer(finish="MAX_TOKENS"), "Maximum output tokens"),
    (answer(finish="SAFETY"), "SAFETY"),
    (answer(finish="IMAGE_SAFETY"), "content filters"),
    (answer(finish="RECITATION"), "RECITATION"),
    (answer(finish="OTHER"), "OTHER"),
    (answer(text=" \n"), "empty"),
    (types.GenerateContentResponse(candidates=[]), "no answer"),
    (types.GenerateContentResponse(candidates=[types.Candidate(finish_reason="STOP")]), "empty"),
    (types.GenerateContentResponse(candidates=[types.Candidate(
        finish_reason="OTHER", finish_message=f"bad {KEY}")]), "[API key]"),
    (types.GenerateContentResponse(prompt_feedback=types.GenerateContentResponsePromptFeedback(
        block_reason="PROHIBITED_CONTENT", block_reason_message="blocked note")), "blocked note"),
])
def test_unusable_answers(stub, response, expected):
    stub.outcomes = [response]
    assert expected in str(failure())
    assert len(stub.calls) == 1


# --- Retries

@pytest.mark.parametrize("error", [
    *(api_error(code) for code in (429, 500, 502, 503, 504)),
    TimeoutError(), ConnectionResetError(), httpx.ReadTimeout("x"), httpx.ConnectError("x"),
    *([gemini.httpx2.ReadTimeout("x"), gemini.httpx2.ConnectError("x")]
      if gemini.httpx2 else []),
], ids=repr)
def test_retry_then_success(stub, error):
    stub.outcomes = [error, answer()]
    assert run().text
    assert len(stub.calls) == 2
    assert len(stub.sleeps) == 1


def test_retries_run_out(stub):
    stub.outcomes = [api_error(503, "overloaded") for _ in range(4)]
    error = failure(max_retries=3)
    assert error.retryable
    assert "tried 4 times" in str(error) and "overloaded" in str(error)
    for delay, base in zip(stub.sleeps, (1, 2, 4), strict=True):
        assert base / 2 <= delay <= base


def test_no_retries(stub):
    stub.outcomes = [api_error(503)]
    failure(max_retries=0)
    assert stub.sleeps == []


def test_suggested_delay_is_honoured(stub):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    delay = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34.5s"}]
    from_header = api_error(429)
    from_header.response = httpx.Response(429, headers={"Retry-After": "20"})
    from_date = api_error(429)
    future = datetime.now(timezone.utc) + timedelta(seconds=15)
    from_date.response = httpx.Response(429, headers={"Retry-After": format_datetime(future, usegmt=True)})
    stub.outcomes = [api_error(429, details=delay), from_header, from_date, answer()]
    run()
    assert 34.5 <= stub.sleeps[0] <= 35.5
    assert 20 <= stub.sleeps[1] <= 21
    assert 12 <= stub.sleeps[2] <= 17


def test_very_long_suggested_delay_gives_up(stub):
    stub.outcomes = [api_error(429, details=[{"retryDelay": "7200s"}])]
    assert failure().retryable
    assert stub.sleeps == []


def test_timeout_message(stub):
    stub.outcomes = [httpx.ReadTimeout("x")] * 2
    error = failure(max_retries=1)
    assert error.retryable
    assert "180 seconds" in str(error) and "Request timeout in seconds" in str(error)


def test_whole_call_is_limited(stub, monkeypatch):
    async def hang(**kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(gemini, "_get_client", lambda: SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=hang))))
    assert "did not answer" in str(failure(request_timeout_s=-4.99, max_retries=0))


@pytest.mark.parametrize("code, message, status, expected", [
    (400, "media_resolution is not supported", "INVALID_ARGUMENT",
     "Image resolution for the page being transcribed\" (now ultra_high)"),
    (400, "Thinking level is not supported", "INVALID_ARGUMENT", "Thinking level"),
    (400, "Request contains an invalid argument.", "INVALID_ARGUMENT", "(now ultra_high)"),
    (400, "API key not valid. Please pass a valid API key.", "INVALID_ARGUMENT", "the API key"),
    (400, f"Consumer 'api_key:{KEY}' is odd", "FAILED_PRECONDITION", "[API key]"),
    (402, "credits depleted", "RESOURCE_EXHAUSTED", "credit"),
    (403, f"Consumer 'api_key:{KEY}' suspended", "PERMISSION_DENIED", "refused access"),
    (404, "not found", "NOT_FOUND", "Gemini model"),
    (413, "too big", None, "Largest number of example pages"),
])
def test_rejected_requests_are_not_retried(stub, code, message, status, expected):
    stub.outcomes = [api_error(code, message, status)]
    error = failure()
    assert expected in str(error)
    assert not error.retryable
    assert len(stub.calls) == 1 and stub.sleeps == []


def test_example_resolution_is_named_only_with_examples(stub):
    stub.outcomes = [api_error(400, "bad media resolution") for _ in range(2)]
    label = "Image resolution for example pages"
    assert label not in str(failure())
    assert label in str(failure(examples=[gemini.Example(b"x", "y")]))


def test_unexpected_exception(stub):
    stub.outcomes = [ValueError(f"odd {KEY}")]
    assert "ValueError" in str(failure())


@pytest.mark.parametrize("error, account", [
    (api_error(429), True), (api_error(401), True), (api_error(402), True), (api_error(403), True),
    (api_error(400, "API key not valid."), True),
    (api_error(400, "User location is not supported", status="FAILED_PRECONDITION"), True),
    (httpx.ConnectError("x"), True),
    (httpx.ConnectTimeout("x"), True), (api_error(400), False), (api_error(404), False),
    (api_error(503), False), (httpx.ReadTimeout("x"), False), (httpx.ReadError("x"), False),
], ids=repr)
def test_errors_that_every_page_would_get(stub, error, account):
    stub.outcomes = [error]
    assert failure(max_retries=0).account is account


def test_missing_connection_is_not_called_a_slow_answer(stub):
    stub.outcomes = [httpx.ConnectTimeout("x")]
    assert "could not be reached" in str(failure(max_retries=0))


def test_full_disk_is_not_called_a_connection_problem(stub):
    stub.outcomes = [OSError(28, "No space left on device")]
    error = failure()
    assert "No space left on device" in str(error) and "internet" not in str(error)
    assert not error.retryable


# --- Credentials

def test_no_credential():
    assert gemini.credential_status() == {"configured": False, "source": None}
    error = failure()
    assert "No Gemini API key" in str(error) and error.account


def test_client_reads_the_env_file_itself(env_file, monkeypatch):
    with pytest.raises(gemini.GeminiError, match="No Gemini API key"):
        gemini._get_client()
    env_file.write_text("GEMINI_API_KEY=inside\n")
    monkeypatch.setattr(gemini.genai, "Client", lambda **kwargs: kwargs["api_key"])
    assert gemini._get_client() == "inside"


def test_credential_sources(env_file):
    os.environ["GOOGLE_API_KEY"] = "outside"
    assert gemini.credential_status()["source"] == "environment"
    del os.environ["GOOGLE_API_KEY"]
    env_file.write_text("GEMINI_API_KEY=inside\n")
    for _ in range(2):
        assert gemini.credential_status() == {"configured": True, "source": "env_file"}
    env_file.write_text("GEMINI_API_KEY=edited\n")
    gemini.credential_status()
    assert os.environ["GEMINI_API_KEY"] == "edited"
    env_file.unlink()
    assert not gemini.credential_status()["configured"]
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"
    assert gemini.credential_status()["source"] == "vertex"
    os.environ["HTR_FAKE_MODEL"] = "1"
    assert gemini.credential_status()["source"] == "fake"


def test_environment_wins_over_env_file(env_file):
    env_file.write_text("GEMINI_API_KEY=inside\n")
    os.environ["GEMINI_API_KEY"] = "outside"
    assert gemini.credential_status()["source"] == "environment"
    assert os.environ["GEMINI_API_KEY"] == "outside"


def test_save_api_key(env_file):
    env_file.write_text("# note\nOTHER=1\nexport GEMINI_API_KEY='old'\nLAST=2\nGEMINI_API_KEY=old2\n")
    env_file.chmod(0o644)
    assert gemini.save_api_key(f"  {KEY}\n") is True
    assert env_file.read_text() == f"# note\nOTHER=1\nGEMINI_API_KEY={KEY}\nLAST=2\n"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert list(env_file.parent.iterdir()) == [env_file]
    assert os.environ["GEMINI_API_KEY"] == KEY
    assert gemini.credential_status()["source"] == "env_file"


def test_key_from_the_environment_stays_in_use_after_saving(env_file):
    os.environ["GEMINI_API_KEY"] = "outside"
    assert gemini.save_api_key(KEY) is False
    assert env_file.read_text() == f"GEMINI_API_KEY={KEY}\n"
    assert os.environ["GEMINI_API_KEY"] == "outside"
    assert gemini.credential_status()["source"] == "environment"
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
    assert gemini.save_api_key("outside") is False


def test_empty_variable_counts_as_not_set(env_file):
    os.environ["GEMINI_API_KEY"] = ""
    env_file.write_text("GEMINI_API_KEY=inside\n")
    assert gemini.credential_status()["source"] == "env_file"
    assert os.environ["GEMINI_API_KEY"] == "inside"
    os.environ["GEMINI_API_KEY"] = ""
    assert gemini.save_api_key(KEY) is True


def test_app_variables_are_only_read_at_the_start(env_file, monkeypatch):
    monkeypatch.setenv("HTR_EXPORT_DIR", "/outside")
    monkeypatch.setenv("HTR_DATA_DIR", "")
    monkeypatch.setenv("HTR_PORT", "")
    env_file.write_text("HTR_DATA_DIR=/inside\nHTR_EXPORT_DIR=/inside\nGEMINI_API_KEY=k\nOTHER_THING=1\n")
    gemini.credential_status()
    assert os.environ["GEMINI_API_KEY"] == "k"
    assert (config.data_dir(), config.port()) == (config.ROOT / "data", 8000)
    config.load_env()
    assert (str(config.data_dir()), str(config.export_dir())) == ("/inside", "/outside")
    assert "OTHER_THING" not in os.environ


def test_save_api_key_creates_the_file(env_file):
    gemini.save_api_key(KEY)
    assert env_file.read_text() == f"GEMINI_API_KEY={KEY}\n"


@pytest.mark.parametrize("value", ["", "  ", "two words", "a\nOTHER=1", "ké"])
def test_save_api_key_refuses_nonsense(env_file, value):
    with pytest.raises(gemini.GeminiError):
        gemini.save_api_key(value)
    assert not env_file.exists()


def test_client_is_reused_until_the_key_changes(stub):
    os.environ["GOOGLE_API_KEY"] = "other"
    stub.outcomes = [answer() for _ in range(4)]
    run()
    run()
    assert [c["api_key"] for c in stub.clients] == [KEY]
    assert stub.clients[0]["http_options"].api_version == "v1beta"
    os.environ["GEMINI_API_KEY"] = "newkey"
    run()
    assert [c["api_key"] for c in stub.clients] == [KEY, "newkey"]
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
    run()
    assert [c["http_options"].timeout for c in stub.clients] == [60_000] * 3
    assert set(stub.clients[2]) == {"http_options"}


def test_beta_api_version_is_normalized(stub):
    os.environ["GOOGLE_GENAI_API_VERSION"] = " beta "
    stub.outcomes = [answer()]
    run()
    assert stub.clients[0]["http_options"].api_version == "v1beta"


def test_aclose_closes_sync_and_async_clients(monkeypatch):
    closed = []

    async def aclose():
        closed.append("aio")

    monkeypatch.setattr(gemini, "_client", SimpleNamespace(
        aio=SimpleNamespace(aclose=aclose), close=lambda: closed.append("sync")))
    monkeypatch.setattr(gemini, "_client_key", ("k",))
    asyncio.run(gemini.aclose())
    assert closed == ["aio", "sync"]
    assert gemini._client is None and gemini._client_key is None

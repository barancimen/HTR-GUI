"""Paths and environment. Everything is read at call time so tests can
override it through environment variables."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "static"


def _path(env: str, default: Path) -> Path:
    value = os.environ.get(env)
    return Path(value).expanduser().resolve() if value else default


def data_dir() -> Path:
    """Database and image cache."""
    return _path("HTR_DATA_DIR", ROOT / "data")


def db_path() -> Path:
    return data_dir() / "htr.sqlite3"


def cache_dir() -> Path:
    return data_dir() / "cache"


def export_dir() -> Path:
    return _path("HTR_EXPORT_DIR", ROOT / "export")


def default_library_dir() -> Path:
    """Used while the library_dir setting is empty."""
    return _path("HTR_LIBRARY_DIR", ROOT / "scans")


def env_file() -> Path:
    """Holds GEMINI_API_KEY. Never committed."""
    return _path("HTR_ENV_FILE", ROOT / ".env")


def host() -> str:
    return os.environ.get("HTR_HOST", "127.0.0.1")


def port() -> int:
    return int(os.environ.get("HTR_PORT", "8000"))


def fake_model() -> bool:
    """With HTR_FAKE_MODEL=1 no request leaves the machine and a made-up
    transcription is returned. For tests and for trying out the interface."""
    return os.environ.get("HTR_FAKE_MODEL") == "1"

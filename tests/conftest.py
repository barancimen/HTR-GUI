"""Every test gets its own data, scans and export folders and env file, and the
made-up model, so no test touches the user's files or the network."""

import time
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image

_CREDENTIAL_VARIABLES = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI")


def make_png(path: Path, seed: int = 0, size: tuple[int, int] = (160, 120)) -> Path:
    """A light page with a few dark strokes that depend on the seed."""
    rng = np.random.default_rng(seed)
    page = np.full((size[1], size[0]), 235, np.uint8)
    for y in range(15, size[1] - 10, 15):
        page[y:y + 3, 10:int(rng.integers(40, size[0] - 10))] = 40
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(page).save(path)
    return path


def make_pdf(path: Path, pages: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            document.new_page(width=200, height=280).insert_text((20, 40), f"Page {number}")
        document.save(path)
    return path


def make_tiff(path: Path, frames: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("L", (80, 60), 200 + i) for i in range(frames)]
    images[0].save(path, save_all=True, append_images=images[1:])
    return path


@pytest.fixture(autouse=True)
def folders(tmp_path_factory, monkeypatch):
    """The temporary folders, as {"data", "library", "export", "env"}."""
    root = tmp_path_factory.mktemp("htr")
    paths = {"data": root / "data", "library": root / "library",
             "export": root / "export", "env": root / "env"}
    paths["library"].mkdir()
    monkeypatch.setenv("HTR_DATA_DIR", str(paths["data"]))
    monkeypatch.setenv("HTR_LIBRARY_DIR", str(paths["library"]))
    monkeypatch.setenv("HTR_EXPORT_DIR", str(paths["export"]))
    monkeypatch.setenv("HTR_ENV_FILE", str(paths["env"]))
    monkeypatch.setenv("HTR_FAKE_MODEL", "1")
    for name in _CREDENTIAL_VARIABLES:
        # Set first, so the variable is also restored when it did not exist.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return paths


@pytest.fixture
def database(folders):
    from htr import db
    db.init()
    return db


@pytest.fixture
def scans(folders) -> Path:
    """A library with a PDF of three pages and a folder of three images."""
    make_pdf(folders["library"] / "book.pdf", 3)
    for seed, name in enumerate(("img1.png", "img2.png", "img10.png")):
        make_png(folders["library"] / "notes" / name, seed)
    return folders["library"]


@pytest.fixture
def client(folders):
    from fastapi.testclient import TestClient
    from htr.app import create_app
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def library_client(scans, client):
    """The client with the sample scans already in the library."""
    response = client.post("/api/library/scan")
    assert response.status_code == 200, response.text
    return client


@pytest.fixture
def wait_for_jobs(client):
    def wait(timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            summary = client.get("/api/jobs").json()
            if not summary["active"]:
                return summary
            time.sleep(0.05)
        raise AssertionError(f"The queue did not finish: {summary}")
    return wait

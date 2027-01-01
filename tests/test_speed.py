"""The lists must stay fast with thousands of pages. The limits are generous,
because tests may share the processor with other work."""

import json
import time

import pytest

from htr import db

DOCUMENTS, PAGES = 50, 100
LINE = "A line of ordinary handwriting about the day and what was bought at the market."


@pytest.fixture
def large_library(client):
    """5000 pages with two versions each. Every fifth page is corrected."""
    with db.tx() as conn:
        page_id = version_id = 0
        for d in range(1, DOCUMENTS + 1):
            conn.execute("INSERT INTO documents (id, path, kind, name, page_count, added_at) "
                         "VALUES (?, ?, 'pdf', ?, ?, '')", (d, f"book{d}.pdf", f"book{d}.pdf", PAGES))
            for number in range(1, PAGES + 1):
                page_id += 1
                status = "corrected" if page_id % 5 == 0 else "transcribed"
                conn.execute(
                    "INSERT INTO pages (id, document_id, page_number, source_file, source_index, status, "
                    "current_version_id, version_seq, style, is_example) VALUES (?, ?, ?, ?, ?, ?, ?, 2, ?, ?)",
                    (page_id, d, number, f"book{d}.pdf", number - 1, status, version_id + 2,
                     f"style {page_id % 7}", status == "corrected" and page_id % 25 == 0))
                for v in (1, 2):
                    version_id += 1
                    lines = [f"{LINE} {page_id} {i}" for i in range(25)]
                    text = "\n".join(lines + ["{?maybe?} {??}"] * (page_id % 3 == 0))
                    original = text.replace("market", "markt")
                    conn.execute(
                        "INSERT INTO versions (id, page_id, number, source, text, original_text, "
                        "example_page_ids, created_at, updated_at) VALUES (?, ?, ?, 'model', ?, ?, ?, '', '')",
                        (version_id, page_id, v, text, original, json.dumps([5, 10])))
                conn.execute("INSERT INTO jobs (page_id, status, created_at, finished_at) "
                             "VALUES (?, ?, '', '')", (page_id, "error" if page_id % 10 == 0 else "done"))
    return client


@pytest.mark.parametrize("path", [
    "/api/documents", "/api/documents/7", "/api/pages", "/api/pages?limit=5000",
    "/api/pages?has_uncertain=1", "/api/pages/next?filter=uncertain&after=2500",
    "/api/pages/next?filter=review&after=2500", "/api/pages/2500", "/api/pages/2500/examples",
    "/api/styles", "/api/examples/overview", "/api/search?q=market+4[0-9]*1+2", "/api/jobs"])
def test_answers_in_reasonable_time(large_library, path):
    started = time.perf_counter()
    response = large_library.get(path)
    seconds = time.perf_counter() - started
    print(f"{seconds * 1000:7.0f} ms  {path}")
    assert response.status_code == 200
    assert seconds < 5


def test_examples_are_quicker_the_second_time(large_library, monkeypatch):
    """The error rates are only worked out for texts that were not seen before."""
    from htr import textops
    monkeypatch.setattr(textops, "_CER_ANSWERS", {})
    seconds = []
    for _ in range(2):
        started = time.perf_counter()
        assert large_library.get("/api/examples/overview").status_code == 200
        seconds.append(time.perf_counter() - started)
    print(f"{seconds[0] * 1000:7.0f} ms, then {seconds[1] * 1000:.0f} ms")
    assert seconds[1] < seconds[0] / 2

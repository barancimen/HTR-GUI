import io
import json
import sqlite3
import time

import numpy as np
import pytest
from PIL import Image

from htr import db, defaults, patterns, services
from tests.conftest import make_pdf, make_png

SUMMARY = {"id", "document_id", "document_name", "page_number", "source_file", "status", "style",
           "is_example", "missing", "current_version_id", "version_count", "uncertain_count",
           "job_status", "job_batch"}
DOCUMENT = {"id", "path", "kind", "name", "page_count", "missing", "preprocess", "counts",
            "continue_page_number", "queue_count", "batch_count", "sendable_count"}
VERSION_META = {"id", "page_id", "number", "source", "model", "created_at", "updated_at", "edited",
                "is_current", "prompt_id", "example_count", "uncertain_count", "cer"}
VERSION = VERSION_META | {"text", "original_text", "params", "example_page_ids", "usage", "prompt_text"}


@pytest.fixture
def api(library_client):
    return library_client


@pytest.fixture
def ids(api):
    """Page ids in library order: three of book.pdf, three of notes."""
    return [page["id"] for page in api.get("/api/pages").json()["pages"]]


def add(api, page_id, text="text"):
    response = api.post(f"/api/pages/{page_id}/versions", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()


def add_model(page_id, text="text", **values):
    return services.add_version(page_id, text, "model", model="m", **values)


def page(api, page_id):
    return api.get(f"/api/pages/{page_id}").json()


def patch(api, page_id, **changes):
    return api.patch(f"/api/pages/{page_id}", json=changes)


def refused(response, status=400):
    assert response.status_code == status, response.text
    assert isinstance(response.json()["detail"], str)
    return response.json()["detail"]


# --- Shapes -----------------------------------------------------------------

def test_shapes(api, ids):
    documents = api.get("/api/documents").json()
    assert [d["path"] for d in documents] == ["book.pdf", "notes"]
    assert set(documents[0]) == DOCUMENT
    assert documents[0]["counts"] == {"new": 3, "transcribed": 0, "corrected": 0}
    assert documents[0]["missing"] is False
    document = api.get(f"/api/documents/{documents[0]['id']}").json()
    assert set(document) == DOCUMENT | {"pages"}
    assert [p["page_number"] for p in document["pages"]] == [1, 2, 3]
    assert set(document["pages"][0]) == SUMMARY

    version = add(api, ids[1], "a {?b?} {??}")
    assert set(version) == VERSION
    assert (version["source"], version["example_page_ids"], version["params"]) == ("manual", [], None)
    assert version["created_at"].endswith("Z")
    detail = page(api, ids[1])
    assert set(detail) == SUMMARY | {"document", "prev_page_id", "next_page_id", "versions",
                                     "preprocess", "job"}
    assert detail["document"] == {"id": documents[0]["id"], "name": "book.pdf", "path": "book.pdf",
                                  "kind": "pdf", "page_count": 3}
    assert (detail["prev_page_id"], detail["next_page_id"]) == (ids[0], ids[2])
    assert (detail["version_count"], detail["uncertain_count"], detail["job"]) == (1, 2, None)
    assert set(detail["versions"][0]) == VERSION_META
    assert set(detail["preprocess"]) == {"effective", "page", "document", "global"}


def test_previous_and_next_run_on_into_other_documents(api, ids):
    assert [page(api, id_)["prev_page_id"] for id_ in ids] == [None, *ids[:-1]]
    assert [page(api, id_)["next_page_id"] for id_ in ids] == [*ids[1:], None]


def test_page_by_number(api, ids):
    book, notes = (document["id"] for document in api.get("/api/documents").json())

    def at(document_id, number):
        return api.get(f"/api/documents/{document_id}/pages/{number}").json()["page_id"]

    assert [at(book, number) for number in (1, 2, 3)] == ids[:3]
    assert at(notes, 2) == ids[4]
    # A number the document does not have gives its nearest page.
    assert (at(book, 0), at(book, 99), at(notes, 10 ** 30)) == (ids[0], ids[2], ids[5])
    refused(api.get("/api/documents/99/pages/1"), 404)
    refused(api.get(f"/api/documents/{book}/pages/two"), 422)


def test_where_to_continue(api, ids):
    def numbers():
        return [document["continue_page_number"] for document in api.get("/api/documents").json()]

    assert numbers() == [1, 1]
    for id_ in ids[:2] + ids[3:]:
        add(api, id_)
        assert patch(api, id_, status="corrected").status_code == 200
    # The first page that is not corrected, or the first page when all are.
    assert numbers() == [3, 1]


def test_errors_are_readable(api, ids):
    for path in ("documents/99", "pages/99", "versions/99", "jobs/99", "prompts/99", "pages/99/image",
                 "pages/99/examples", "documents/99/export.md", "diff?a=99&b=98"):
        refused(api.get(f"/api/{path}"), 404)
    refused(api.get("/api/pages/abc"), 422)
    refused(api.patch(f"/api/pages/{ids[0]}", json={"nonsense": 1}), 422)
    refused(api.patch(f"/api/pages/{ids[0]}", json={"style": None}), 422)
    refused(api.put("/api/prompt", content="{"), 422)


@pytest.mark.parametrize("number", [2 ** 63, 10 ** 30, -2 ** 63 - 1])
def test_numbers_that_the_database_cannot_hold(api, ids, number):
    for path in ("documents/{}", "documents/{}/pages/1", "documents/{}/export.md", "pages/{}", "pages/{}/image",
                 "pages/{}/examples", "versions/{}", "jobs/{}", "prompts/{}", "pages?document_id={}",
                 "pages/next?after={}"):
        answer = api.get("/api/" + path.format(number))
        assert 400 <= answer.status_code < 500, path
        refused(answer, answer.status_code)
    refused(patch(api, ids[0], current_version_id=number))
    refused(api.delete(f"/api/versions/{number}"))
    refused(api.post(f"/api/batches/{number}/cancel"))
    refused(api.post(f"/api/pages/{ids[0]}/versions", json={"copy_of": number}))
    refused(api.post("/api/transcribe", json={"document_id": number}))
    refused(api.post("/api/transcribe", json={"page_ids": [number]}), 404)
    refused(api.post("/api/export", json={"document_id": number}), 400)
    assert api.get(f"/api/pages?offset={number}").status_code in (200, 422)


def test_half_characters_are_refused(api, ids):
    """Such as the first half of an emoji, which JSON can name on its own."""
    version = add(api, ids[0], "text")
    before = page(api, ids[0])

    def send(method, path, body):
        return refused(api.request(method, "/api/" + path, content=body,
                                   headers={"Content-Type": "application/json"}), 400)

    for method, path, body in (
            ("PUT", f"versions/{version['id']}", r'{"text": "a\ud800"}'),
            ("PUT", f"versions/{version['id']}", b'{"text": "a\xed\xa0\x80"}'),
            ("POST", f"pages/{ids[0]}/versions", r'{"text": "\udc80"}'),
            ("PATCH", f"pages/{ids[0]}", r'{"style": "\ud800"}'),
            ("POST", "pages/bulk", r'{"page_ids": [%d], "style": "\ud800"}' % ids[0]),
            ("PUT", "prompt", r'{"text": "\ud800"}'),
            ("PUT", "settings", r'{"model": "\ud800"}'),
            ("PUT", "settings", r'{"library_dir": "\udc80"}'),
            ("PUT", "settings", r'{"uncertain_regex": "\ud800"}')):
        assert "cannot be stored" in send(method, path, body) or "library_dir" in body, body
    send("PUT", "settings", r'{"\ud800": 1}')  # an answer that repeats the name
    refused(api.patch(f"/api/pages/{ids[0]}", content=r'{"\ud800": 1}',
                      headers={"Content-Type": "application/json"}), 422)
    assert page(api, ids[0]) == before
    # A whole emoji is fine, also as two halves.
    answer = api.put(f"/api/versions/{version['id']}", content=r'{"text": "\ud83d\ude00"}',
                     headers={"Content-Type": "application/json"})
    assert answer.json()["text"] == "\U0001F600"


def test_index_and_static_files(api):
    assert "<html" in api.get("/").text
    response = api.get("/static/js/app.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


# --- Page status and versions -----------------------------------------------

def test_first_version_makes_the_page_transcribed(api, ids):
    assert page(api, ids[0])["status"] == "new"
    version = add(api, ids[0])
    detail = page(api, ids[0])
    assert (detail["status"], detail["current_version_id"]) == ("transcribed", version["id"])


def test_only_a_page_with_a_version_can_be_corrected(api, ids):
    refused(patch(api, ids[0], status="corrected"))
    refused(patch(api, ids[0], status="transcribed"))
    assert page(api, ids[0])["status"] == "new"
    add(api, ids[0])
    refused(patch(api, ids[0], status="new"), 422)
    assert patch(api, ids[0], status="corrected").json()["status"] == "corrected"
    assert patch(api, ids[0], status="transcribed").json()["status"] == "transcribed"


def test_new_version_becomes_current_unless_corrected(api, ids):
    add_model(ids[0], "one")
    second = add_model(ids[0], "two")
    assert page(api, ids[0])["current_version_id"] == second
    patch(api, ids[0], status="corrected")
    add_model(ids[0], "three")
    add(api, ids[0], "four")
    detail = page(api, ids[0])
    assert (detail["status"], detail["current_version_id"]) == ("corrected", second)
    assert [v["number"] for v in detail["versions"]] == [1, 2, 3, 4]
    assert [v["is_current"] for v in detail["versions"]] == [False, True, False, False]


def test_a_late_transcription_does_not_replace_own_text(api, ids):
    def current():
        return page(api, ids[0])["current_version_id"]

    blank = add(api, ids[0], " \n")["id"]
    assert current() == blank
    first = add_model(ids[0], "one")
    assert current() == first
    api.put(f"/api/versions/{first}", json={"text": "one, corrected by hand"})
    second = add_model(ids[0], "two")
    detail = page(api, ids[0])
    assert (detail["status"], detail["current_version_id"]) == ("transcribed", first)
    assert detail["versions"][-1]["id"] == second
    # The user can still choose it, and as long as it is unchanged the next one replaces it.
    assert patch(api, ids[0], current_version_id=second).json()["current_version_id"] == second
    assert add_model(ids[0], "three") == current()
    # A version made by hand becomes the current one as before, and then stays.
    own = add(api, ids[0], "typed")["id"]
    assert current() == own
    add_model(ids[0], "four")
    assert current() == own
    api.put(f"/api/versions/{own}", json={"text": ""})  # emptied by the user
    add_model(ids[0], "five")
    assert current() == own


def test_changing_the_current_version_clears_corrected(api, ids):
    first, second = add(api, ids[0]), add(api, ids[0])
    patch(api, ids[0], status="corrected")
    same = patch(api, ids[0], current_version_id=second["id"]).json()
    assert same["status"] == "corrected"
    other = patch(api, ids[0], current_version_id=first["id"]).json()
    assert (other["status"], other["current_version_id"]) == ("transcribed", first["id"])
    both = patch(api, ids[0], current_version_id=second["id"], status="corrected").json()
    assert (both["status"], both["current_version_id"]) == ("corrected", second["id"])
    foreign = add(api, ids[1])
    refused(patch(api, ids[0], current_version_id=foreign["id"]))


def test_deleting_versions(api, ids):
    first, second, third = (add(api, ids[0], text) for text in "abc")
    patch(api, ids[0], status="corrected")
    detail = api.delete(f"/api/versions/{first['id']}").json()
    assert (detail["status"], detail["current_version_id"]) == ("corrected", third["id"])
    detail = api.delete(f"/api/versions/{third['id']}").json()
    assert (detail["status"], detail["current_version_id"]) == ("transcribed", second["id"])
    assert add(api, ids[0])["number"] == 4
    for version in page(api, ids[0])["versions"]:
        detail = api.delete(f"/api/versions/{version['id']}").json()
    assert (detail["status"], detail["current_version_id"], detail["versions"]) == ("new", None, [])
    assert add(api, ids[0])["number"] == 5


def test_saving_text_completes_labels_and_keeps_the_original(api, ids):
    version = add(api, ids[3], "[Illustration: a cat]")
    label = "[Illustration: a cat | notes/img1.png | p. 1]"
    assert (version["text"], version["original_text"], version["edited"]) == (label, label, False)
    saved = api.put(f"/api/versions/{version['id']}",
                    json={"text": "x\r\n[illustration: a dog | old.pdf | p. 9]"}).json()
    assert saved["text"] == "x\n[Illustration: a dog | notes/img1.png | p. 1]"
    assert (saved["original_text"], saved["edited"]) == (label, True)


def test_a_stale_text_does_not_overwrite_a_newer_one(api, ids, scans):
    version = add(api, ids[4], "[Illustration: a cat]\none")
    url = f"/api/versions/{version['id']}"

    def put(text, **base):
        return api.put(url, json={"text": text, **base})

    # The client may send the label as it was typed or as it came back.
    first = put("[Illustration: a cat]\ntwo", base=version["text"]).json()["text"]
    second = put("[Illustration: a cat]\nthree", base="[Illustration: a cat]\r\ntwo").json()["text"]
    assert "changed somewhere else" in refused(put("stale", base=first), 409)
    assert api.get(url).json()["text"] == second
    assert put(second, base=first).status_code == 200  # the same text again does no harm

    (scans / "notes" / "img1.png").unlink()
    (scans / "notes" / "img3.png").write_bytes((scans / "notes" / "img2.png").read_bytes())
    (scans / "notes" / "img2.png").unlink()
    api.post("/api/library/scan")
    renumbered = api.get(url).json()["text"]
    assert renumbered != second and "img3.png" in renumbered
    assert "stale" not in put("four", base=second).json()["text"]
    assert put("five").json()["text"] == "five"  # without a base nothing is compared
    refused(put("six", base=None), 422)


def test_editing_keeps_a_page_corrected(api, ids):
    version = add(api, ids[0], "a")
    patch(api, ids[0], status="corrected")
    api.put(f"/api/versions/{version['id']}", json={"text": "b"})
    assert page(api, ids[0])["status"] == "corrected"


def test_blank_and_copied_versions(api, ids):
    blank = api.post(f"/api/pages/{ids[0]}/versions", json={}).json()
    assert (blank["text"], blank["source"]) == ("", "manual")
    model = add_model(ids[0], "from the model")
    copy = api.post(f"/api/pages/{ids[0]}/versions", json={"copy_of": model}).json()
    assert (copy["text"], copy["source"], copy["model"]) == ("from the model", "manual", None)
    refused(api.post(f"/api/pages/{ids[1]}/versions", json={"copy_of": model}))
    refused(api.post(f"/api/pages/{ids[0]}/versions", json={"copy_of": 999}), 404)
    refused(api.post(f"/api/pages/{ids[0]}/versions", json={"copy_of": model, "text": "a"}))


def test_error_rate(api, ids):
    model = add_model(ids[0], "abcdefghij")
    assert page(api, ids[0])["versions"][0]["cer"] is None
    api.put(f"/api/versions/{model}", json={"text": "abcdefghiX"})
    patch(api, ids[0], status="corrected")
    manual = add(api, ids[0], "abcdefghXX")
    api.put(f"/api/versions/{manual['id']}", json={"text": "abcdefgXXX"})
    assert [v["cer"] for v in page(api, ids[0])["versions"]] == [pytest.approx(0.1), pytest.approx(0.2)]
    add_model(ids[0], "abcdefgXiX")
    overview = api.get("/api/examples/overview").json()
    assert overview["pages"][0]["model_cer"] == pytest.approx(0.1)
    assert overview["pages"][0]["model_version_number"] == 3


def test_diff(api, ids):
    a = add(api, ids[0], "one two")
    b = add(api, ids[0], "one three")
    result = api.get(f"/api/diff?a={a['id']}&b={b['id']}").json()
    assert set(result) == {"ops", "a_label", "b_label", "cer"}
    assert result["ops"][0] == {"op": "equal", "text": "one "}
    assert (result["a_label"], result["b_label"]) == ("Version 1", "Version 2")
    api.put(f"/api/versions/{a['id']}", json={"text": "changed"})
    result = api.get(f"/api/diff?a={a['id']}:original&b={a['id']}").json()
    assert result["ops"] == [{"op": "delete", "text": "one two"}, {"op": "insert", "text": "changed"}]
    refused(api.get("/api/diff?a=x&b=1"))


# --- Lists ------------------------------------------------------------------

def test_page_filters(api, ids):
    add(api, ids[1], "{?a?}")
    add(api, ids[4], "clear")
    patch(api, ids[4], style="fast", is_example=True)

    def found(**query):
        result = api.get("/api/pages", params=query).json()
        assert result["total"] == len(result["pages"]) or "limit" in query
        return [p["id"] for p in result["pages"]]
    assert found() == ids
    assert found(status="transcribed") == [ids[1], ids[4]]
    assert found(style="fast") == [ids[4]] == found(is_example=1)
    assert found(style="") == ids
    assert found(style="__none__") == ids[:4] + ids[5:]
    assert found(is_example=0, status="transcribed") == [ids[1]]
    assert found(has_uncertain=1) == [ids[1]]
    assert found(limit=2, offset=1) == ids[1:3]
    assert api.get("/api/pages?limit=2").json()["total"] == 6
    document_id = page(api, ids[3])["document_id"]
    assert found(document_id=document_id) == ids[3:]
    assert api.get("/api/styles").json() == ["fast"]


def test_next_page(api, ids):
    def following(**query):
        return api.get("/api/pages/next", params=query).json()["page_id"]
    assert following(filter="review") is None
    add(api, ids[1], "{??}")
    add(api, ids[4], "clear")
    assert following(filter="review") == ids[1]
    assert following(filter="review", after=ids[1]) == ids[4]
    assert following(filter="review", after=ids[4]) == ids[1]
    assert following(filter="uncertain", after=ids[3]) == ids[1]
    assert following(filter="uncertain", after=ids[1]) is None
    assert following(filter="new", after=ids[0]) == ids[2]
    refused(api.get("/api/pages/next?filter=x"), 422)


def test_bulk_changes(api, ids):
    add(api, ids[0])
    bulk = lambda **body: api.post("/api/pages/bulk", json=body).json()
    assert bulk(page_ids=ids, style=" slow ", is_example=True) == {"updated": 6}
    assert bulk(page_ids=ids, status="corrected") == {"updated": 1}
    assert page(api, ids[0])["status"] == "corrected"
    assert page(api, ids[1])["style"] == "slow"
    assert bulk(page_ids=ids[:2], preprocess={"gamma": 2}) == {"updated": 2}
    assert page(api, ids[1])["preprocess"]["page"] == {"gamma": 2.0}
    assert bulk(page_ids=ids[:2], preprocess=None) == {"updated": 2}
    assert page(api, ids[1])["preprocess"]["page"] is None


def test_pages_of_missing_files_are_marked(api, ids, scans):
    (scans / "book.pdf").unlink()
    api.post("/api/library/scan")
    assert api.get("/api/documents").json()[0]["missing"] is True
    assert page(api, ids[0])["missing"] is True
    assert "book.pdf" in refused(api.get(f"/api/pages/{ids[0]}/image"), 404)


# --- Images and preprocessing -----------------------------------------------

def image(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    return Image.open(io.BytesIO(response.content))


def test_preprocessing_layers(api, ids):
    document_id = page(api, ids[0])["document_id"]
    api.put("/api/settings", json={"preprocess": {"gamma": 1.5, "sharpen": 1}})
    answer = api.patch(f"/api/documents/{document_id}",
                       json={"preprocess": {"gamma": 2, "rotate": 90.0}})
    assert answer.json()["preprocess"] == {"gamma": 2.0, "rotate": 90}
    patch(api, ids[0], preprocess={"gamma": 3})
    layers = page(api, ids[0])["preprocess"]
    assert layers["page"] == {"gamma": 3.0}
    assert layers["document"] == {"gamma": 2.0, "rotate": 90}
    assert layers["global"]["gamma"] == 1.5
    effective = layers["effective"]
    assert (effective["gamma"], effective["rotate"], effective["sharpen"]) == (3.0, 90, 1.0)
    assert set(effective) == set(defaults.DEFAULT_PREPROCESS)
    assert patch(api, ids[0], preprocess=None).json()["preprocess"]["effective"]["gamma"] == 2.0
    assert patch(api, ids[0], preprocess={}).json()["preprocess"]["page"] is None


@pytest.mark.parametrize("key, value", [
    ("gamma", 99), ("gamma", 10 ** 400), ("gamma", 0), ("gamma", "2"), ("gamma", None), ("gamma", True), ("denoise", 1.5),
    ("rotate", 45), ("rotate", False), ("rotate", [90]), ("clahe", 1), ("nonsense", 1)])
def test_bad_image_settings_are_refused(api, ids, key, value):
    before = page(api, ids[0])["preprocess"]
    values = {"sharpen": 1, key: value}
    label = next((entry["label"] for entry in defaults.PREPROCESS_SPEC if entry["key"] == key), key)
    for answer in (patch(api, ids[0], style="new", preprocess=values),
                   api.post("/api/pages/bulk", json={"page_ids": ids, "preprocess": values}),
                   api.patch(f"/api/documents/{page(api, ids[0])['document_id']}", json={"preprocess": values}),
                   api.put("/api/settings", json={"preprocess": values})):
        assert label in refused(answer)
    assert (page(api, ids[0])["preprocess"], page(api, ids[0])["style"]) == (before, "")
    # A preview of unsaved values still shows what it can.
    url = f"/api/pages/{ids[3]}/image"
    assert api.get(url, params={"params": json.dumps(values)}).status_code == 200


def test_every_value_the_controls_allow_is_accepted(api, ids):
    for pick in ("min", "max"):
        values = {entry["key"]: entry.get(pick, entry.get("choices", [True])[-1])
                  for entry in defaults.PREPROCESS_SPEC}
        stored = patch(api, ids[0], preprocess=values).json()["preprocess"]["page"]
        assert stored == values
        assert patch(api, ids[0], preprocess=stored).json()["preprocess"]["page"] == stored


def test_images(api, ids, folders):
    url = f"/api/pages/{ids[3]}/image"
    response = api.get(url)
    assert image(response).size == (160, 120)
    assert response.headers["cache-control"] == "private, no-cache"
    assert image(api.get(url, params={"variant": "original", "v": "7"})).mode == "RGB"
    assert max(image(api.get(f"/api/pages/{ids[0]}/image?variant=thumb")).size) == 320
    patch(api, ids[3], preprocess={"rotate": 90})
    for variant in ("processed", "original", "thumb"):
        assert image(api.get(url, params={"variant": variant})).size == (120, 160)
    files = lambda: {p for p in (folders["data"] / "cache").rglob("*") if p.is_file()}
    before = files()
    assert before
    preview = api.get(url, params={"params": json.dumps({"rotate": 0, "binarize": True})})
    assert image(preview).size == (160, 120)
    assert np.asarray(image(preview)).std() > 0
    assert files() == before  # previews leave nothing behind
    refused(api.get(url, params={"params": "{"}))
    refused(api.get(url, params={"params": "[1]"}))
    refused(api.get(url, params={"variant": "x"}), 422)


def test_unreadable_image_gives_a_message(api, ids, scans):
    (scans / "notes" / "img1.png").write_bytes(b"broken")
    refused(api.get(f"/api/pages/{ids[3]}/image"), 422)


# --- Examples ---------------------------------------------------------------

def make_example(api, page_id, text="text", style=""):
    add(api, page_id, text)
    patch(api, page_id, status="corrected", is_example=True, style=style)


def test_which_examples_are_chosen(api, ids, scans):
    def chosen():
        result = api.get(f"/api/pages/{ids[0]}/examples").json()
        return [e["page_id"] for e in result["examples"]], result["available"]
    make_example(api, ids[0])                  # the page itself
    make_example(api, ids[1], "   \n\t")       # no text
    make_example(api, ids[2], style="a")
    make_example(api, ids[3], style="b")
    make_example(api, ids[4], style="b")
    make_example(api, ids[5], style="a")
    assert chosen() == ([ids[2], ids[3], ids[4], ids[5]], 4)
    patch(api, ids[3], status="transcribed")
    assert chosen() == ([ids[2], ids[4], ids[5]], 3)
    patch(api, ids[3], status="corrected", is_example=False)
    assert chosen() == ([ids[2], ids[4], ids[5]], 3)
    patch(api, ids[3], is_example=True)

    api.put("/api/settings", json={"max_examples": 3})
    # The same document first, then the latest changes, and sorted by id.
    assert chosen() == ([ids[2], ids[4], ids[5]], 4)
    time.sleep(0.002)  # times are stored in milliseconds
    version = page(api, ids[3])["current_version_id"]
    api.put(f"/api/versions/{version}", json={"text": "corrected later"})
    assert chosen() == ([ids[2], ids[3], ids[5]], 4)
    patch(api, ids[0], style="b")              # the same style before the same document
    assert chosen() == ([ids[2], ids[3], ids[4]], 4)
    api.put("/api/settings", json={"examples_prefer_same_style": False})
    assert chosen() == ([ids[2], ids[3], ids[5]], 4)
    patch(api, ids[0], style="")
    api.put("/api/settings", json={"max_examples": 0})
    assert chosen() == ([], 4)
    api.put("/api/settings", json={"max_examples": 8})
    (scans / "notes" / "img1.png").unlink()
    api.post("/api/library/scan")
    assert chosen() == ([ids[2], ids[4], ids[5]], 3)
    first = api.get(f"/api/pages/{ids[0]}/examples").json()["examples"][0]
    assert first == {"page_id": ids[2], "document_name": "book.pdf", "page_number": 3, "style": "a"}


def test_examples_overview(api, ids):
    for page_id, text, style in ((ids[0], "abcdefghij", "a"), (ids[1], "abcdefghXX", "a")):
        version = add_model(page_id, text, example_page_ids=[7, 8])
        api.put(f"/api/versions/{version}", json={"text": "abcdefghij"})
        patch(api, page_id, status="corrected", style=style)
    make_example(api, ids[3])
    add(api, ids[4])
    overview = api.get("/api/examples/overview").json()
    assert set(overview) == {"pages", "styles", "max_examples"}
    assert [p["id"] for p in overview["pages"]] == [ids[0], ids[1], ids[3]]
    assert set(overview["pages"][0]) == SUMMARY | {"model_cer", "model_version_number",
                                                   "model_example_count"}
    assert [p["model_cer"] for p in overview["pages"]] == [0, pytest.approx(0.2), None]
    assert [p["model_example_count"] for p in overview["pages"]] == [2, 2, None]
    assert overview["styles"] == [
        {"style": "", "corrected": 1, "examples": 1, "mean_cer": None, "measured": 0},
        {"style": "a", "corrected": 2, "examples": 0, "mean_cer": pytest.approx(0.1), "measured": 2}]


# --- Prompt, settings, credential -------------------------------------------

def test_prompt(api):
    first = api.get("/api/prompt").json()
    assert set(first) == {"id", "text", "created_at", "default_text", "history"}
    assert first["text"] == first["default_text"] == defaults.DEFAULT_PROMPT
    assert api.put("/api/prompt", json={"text": first["text"]}).json() == first
    second = api.put("/api/prompt", json={"text": "x" * 200}).json()
    assert [entry["id"] for entry in second["history"]] == [second["id"], first["id"]]
    assert second["history"][0]["preview"] == "x" * 120
    refused(api.put("/api/prompt", json={"text": " \n"}))
    assert set(api.get(f"/api/prompts/{first['id']}").json()) == {"id", "text", "created_at"}


def test_settings(api, folders):
    settings = api.get("/api/settings").json()
    assert set(settings) == {"values", "defaults", "spec", "preprocess_spec", "library_dir"}
    assert settings["values"] == settings["defaults"] == defaults.DEFAULT_SETTINGS
    assert settings["library_dir"] == str(folders["library"])
    changed = api.put("/api/settings", json={
        "temperature": 1, "max_output_tokens": None, "concurrency": 2.0,
        "preprocess": {"gamma": 3, "flatten_kernel": 30}}).json()["values"]
    assert (changed["temperature"], changed["max_output_tokens"], changed["concurrency"]) == (1, None, 2)
    assert changed["preprocess"]["gamma"] == 3
    assert changed["preprocess"]["flatten_kernel"] % 2 == 1
    assert changed["preprocess"]["clahe"] is True
    assert defaults.DEFAULT_PREPROCESS["gamma"] == 1.0


def test_sliders_reach_their_largest_value():
    for entry in defaults.PREPROCESS_SPEC + defaults.SETTINGS_SPEC:
        if "step" in entry:
            steps = (entry["max"] - entry["min"]) / entry["step"]
            assert steps == pytest.approx(round(steps)), entry["key"]


@pytest.mark.parametrize("key, value", [
    ("nonsense", 1), ("model", ""), ("model", 3), ("model", None), ("concurrency", 0),
    ("concurrency", 1.5), ("concurrency", 10 ** 400), ("concurrency", "3"), ("concurrency", True), ("temperature", 3),
    ("thinking_level", "huge"), ("examples_prefer_same_style", 1), ("uncertain_regex", "("),
    ("uncertain_regex", "a*"), ("uncertain_regex", "a{99999999999999999999}"),
    ("uncertain_regex", "(" * 5000 + ")" * 5000), ("preprocess", None), ("library_dir", "run.sh")])
def test_bad_settings_are_refused(api, key, value):
    before = api.get("/api/settings").json()
    message = refused(api.put("/api/settings", json={"max_retries": 1, key: value}))
    label = next((e["label"] for e in defaults.SETTINGS_SPEC if e["key"] == key), key)
    assert label in message
    assert api.get("/api/settings").json() == before


def test_uncertain_pattern_is_used(api, ids):
    add(api, ids[0], "<<a>> {?b?} <<c>>")
    api.put("/api/settings", json={"uncertain_regex": "<<.*?>>"})
    assert page(api, ids[0])["uncertain_count"] == 2


def test_slow_patterns_are_stopped(api, ids, monkeypatch):
    monkeypatch.setattr(patterns, "LIMIT_S", 0.3)
    monkeypatch.setattr(patterns, "_paused", {})
    slow = "(a+)+$"
    api.put("/api/settings", json={"uncertain_regex": slow})  # harmless while there is no text
    version = add(api, ids[0], "a" * 40 + "b")
    assert version["uncertain_count"] == 0
    assert "too long" in refused(api.get("/api/pages?has_uncertain=1"))
    assert api.get("/api/pages").json()["total"] == 6
    assert "too long" in refused(api.get("/api/search", params={"q": slow}))
    assert api.get("/api/search?q=b").json()["total"] == 1
    for pattern in (defaults.UNCERTAIN_REGEX, "b"):
        assert api.put("/api/settings", json={"uncertain_regex": pattern}).status_code == 200
    assert "too long" in refused(api.put("/api/settings", json={"uncertain_regex": slow}))
    assert page(api, ids[0])["uncertain_count"] == 1


def test_a_slow_pattern_check_does_not_hold_up_writing(api, ids, monkeypatch):
    def check(pattern, texts):
        assert not db.connect().in_transaction
        return False

    monkeypatch.setattr(patterns, "check_marks", check)
    answer = api.put("/api/settings", json={"uncertain_regex": "<<.*?>>", "preprocess": {"gamma": 2}})
    assert answer.json()["values"]["uncertain_regex"] == "<<.*?>>"
    answer = api.put("/api/settings", json={"preprocess": {"sharpen": 1}})
    stored = answer.json()["values"]["preprocess"]
    assert stored == {**defaults.DEFAULT_PREPROCESS, "gamma": 2, "sharpen": 1}


def test_credential(api, folders, monkeypatch):
    assert api.get("/api/credential").json() == {"configured": True, "source": "fake"}
    monkeypatch.delenv("HTR_FAKE_MODEL")
    assert api.get("/api/credential").json() == {"configured": False, "source": None}
    refused(api.put("/api/credential", json={"api_key": " "}))
    refused(api.put("/api/credential", json={"api_key": "two words"}))
    answer = api.put("/api/credential", json={"api_key": "made-up-value"}).json()
    assert answer == {"configured": True, "source": "env_file", "used": True}
    assert "made-up-value" in folders["env"].read_text()
    # A key from the environment comes before the saved one.
    monkeypatch.setenv("GEMINI_API_KEY", "another-made-up-value")
    answer = api.put("/api/credential", json={"api_key": "made-up-value-2"}).json()
    assert answer == {"configured": True, "source": "environment", "used": False}


# --- Search and export ------------------------------------------------------

def test_search(api, ids):
    add(api, ids[0], "Hello {?word?}\nnothing\nhello \U0001F600 hello")
    add(api, ids[4], "HELLO")
    add(api, ids[5], "hello")
    add(api, ids[5], "only the current version is searched")
    result = api.get("/api/search", params={"q": "hello"}).json()
    assert (result["total"], result["truncated"]) == (3, False)
    assert set(result["matches"][0]) == {"page_id", "document_id", "document_name", "page_number",
                                         "version_id", "line_number", "line", "spans"}
    assert [(m["page_id"], m["line_number"]) for m in result["matches"]] == [
        (ids[0], 1), (ids[0], 3), (ids[4], 1)]
    # The emoji counts as two, as it does in JavaScript.
    assert result["matches"][1]["spans"] == [[0, 5], [9, 14]]
    assert api.get("/api/search?q=hello&case=1").json()["total"] == 1
    # An accent that was typed as a character of its own is found as well.
    add(api, ids[2], "caf\u00e9")
    assert api.get("/api/search", params={"q": "cafe\u0301"}).json()["total"] == 1
    limited = api.get("/api/search?q=hello&limit=1").json()
    assert (limited["total"], limited["truncated"], len(limited["matches"])) == (3, True, 1)
    assert api.get("/api/search", params={"q": defaults.UNCERTAIN_REGEX}).json()["total"] == 1
    assert "pattern" in refused(api.get("/api/search?q=("))
    assert api.get("/api/search?q=").json() == {"total": 0, "truncated": False, "matches": []}


def test_search_in_one_document_and_beyond_the_first_matches(api, ids):
    add(api, ids[0], "a line\n" * 1200)
    add(api, ids[4], "a line")
    found = lambda **query: api.get("/api/search", params={"q": "line", **query}).json()
    first = found()
    assert (first["total"], first["truncated"], len(first["matches"])) == (1201, True, 500)
    more = found(limit=5000)
    assert (more["total"], more["truncated"], len(more["matches"])) == (1201, False, 1201)
    assert more["matches"][:500] == first["matches"]
    only = found(document_id=page(api, ids[4])["document_id"])
    assert (only["total"], [match["page_id"] for match in only["matches"]]) == (1, [ids[4]])
    for query in ("line", ""):
        refused(api.get(f"/api/search?q={query}&document_id=99"), 404)


def test_export(api, ids, folders):
    add(api, ids[0], "first")
    add(api, ids[2], "\nthird\n")
    document_id = page(api, ids[0])["document_id"]
    response = api.get(f"/api/documents/{document_id}/export.md")
    expected = "<!-- book.pdf p. 1 -->\n\nfirst\n\n<!-- book.pdf p. 3 -->\n\nthird\n"
    assert response.text == expected
    assert response.headers["content-type"].startswith("text/markdown")
    assert "attachment" in response.headers["content-disposition"]
    result = api.post("/api/export", json={}).json()
    assert result == {"dir": str(folders["export"]), "written": ["book.pdf.md"]}
    assert (folders["export"] / "book.pdf.md").read_text() == expected
    add(api, ids[3], "note")
    other = page(api, ids[3])["document_id"]
    assert api.post("/api/export", json={"document_id": other}).json()["written"] == ["notes.md"]


def test_export_names_do_not_collide(client, folders):
    make_pdf(folders["library"] / "a" / "b.pdf", 1)
    make_pdf(folders["library"] / "a_b.pdf", 1)
    client.post("/api/library/scan")
    for entry in client.get("/api/pages").json()["pages"]:
        add(client, entry["id"])
    written = client.post("/api/export", json={}).json()["written"]
    assert sorted(written) == ["a_b.pdf (2).md", "a_b.pdf.md"]


# --- Upload -----------------------------------------------------------------

def upload(api, *files, **data):
    return api.post("/api/upload", files=[("files", file) for file in files], data=data)


def test_upload(api, folders, tmp_path):
    png = make_png(tmp_path / "x.png").read_bytes()
    answer = upload(api, ("img1.png", png), ("new.PNG", png), folder="notes").json()
    assert (answer["added_pages"], answer["added_documents"]) == (2, 0)
    names = {path.name for path in (folders["library"] / "notes").iterdir()}
    assert names == {"img1.png", "img1 (2).png", "img2.png", "img10.png", "new.PNG"}
    pdf = make_pdf(tmp_path / "x.pdf", 2).read_bytes()
    assert upload(api, ("letters.pdf", pdf)).json()["added_pages"] == 2
    assert upload(api, ("a.png", png), folder="Lettres été 1").json()["added_documents"] == 1


def test_upload_refuses_bad_names(api, folders, tmp_path):
    png = make_png(tmp_path / "x.png").read_bytes()
    files = lambda: sorted(str(path) for path in folders["library"].parent.rglob("*.*"))
    before = files()
    assert "notes.txt" in refused(upload(api, ("fine.png", png), ("notes.txt", b"text")))
    for name in ("../out.png", "a/b.png", "a\\b.png", ".hidden.png", "/etc/x.png"):
        refused(upload(api, (name, png)))
    for folder in ("..", "a/b", "../out", ".hidden", "/tmp"):
        refused(upload(api, ("a.png", png), folder=folder))
    (folders["library"] / "link").symlink_to(tmp_path)
    refused(upload(api, ("a.png", png), folder="link"))
    assert not (tmp_path / "a.png").exists()
    (folders["library"] / "link").unlink()
    refused(upload(api, ("a.png", png), folder="book.pdf"))  # a file, not a folder
    assert files() == before


def test_stopping_moves_all_work_into_the_main_file(scans, folders, tmp_path):
    from fastapi.testclient import TestClient
    from htr.app import create_app
    with TestClient(create_app()) as api:
        assert api.post("/api/library/scan").status_code == 200
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes((folders["data"] / "htr.sqlite3").read_bytes())
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 6

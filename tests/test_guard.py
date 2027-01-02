"""Requests from other websites are refused, and everybody else is let through."""

import socket

import pytest

from htr import guard

SCAN = "/api/library/scan"


def headers(host, origin=None, site=None):
    values = {"Host": host, "Origin": origin, "Sec-Fetch-Site": site}
    return {name: value for name, value in values.items() if value is not None}


@pytest.mark.parametrize("host", [
    "localhost", "localhost:8000", "LOCALHOST:8000", "localhost.", "127.0.0.1:8000", "192.168.1.20:8000",
    "10.0.0.1", "[::1]:8000", "[::1]", "[fe80::1]:8000", "[2001:db8::7]:80", "testserver",
    socket.gethostname(), f"{socket.gethostname().split('.')[0]}.local:8000", "scans.example:8000",
    "other.example", "bound.example:8000"])
def test_own_names_are_accepted(client, monkeypatch, host):
    monkeypatch.setenv("HTR_HOST", "bound.example")
    monkeypatch.setenv("HTR_ALLOWED_HOSTS", "Scans.Example, other.example:8000,")
    for path in ("/", "/static/js/app.js", "/api/documents"):
        assert client.get(path, headers=headers(host)).status_code == 200
    # A browser on another computer sends the address it was opened with. It
    # says nothing about the site unless the connection is a safe one.
    for site in (None, "same-origin"):
        assert client.post(SCAN, headers=headers(host, f"http://{host}", site)).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.evil.example", "",
    f"{socket.gethostname()}.evil.example", "[::1", "::1", "[evil.example]", "localhost:80:80", "a b"])
def test_other_names_are_refused(client, host):
    # As after DNS rebinding, when the browser takes the site for the app.
    sent = headers(host, f"http://{host}", "same-origin")
    for answer in (client.get("/api/documents", headers=sent), client.get("/", headers=sent),
                   client.put("/api/credential", json={"api_key": "x"}, headers=sent)):
        assert answer.status_code == 403
        assert "HTR_ALLOWED_HOSTS" in answer.text
    assert "HTR_ALLOWED_HOSTS" in client.get("/api/documents", headers=sent).json()["detail"]


@pytest.mark.parametrize("site", ["cross-site", "same-site", "unheard-of"])
def test_other_sites_cannot_use_the_api(client, site):
    sent = headers("localhost:8000", site=site)
    for answer in (client.get("/api/documents", headers=sent), client.post(SCAN, headers=sent)):
        assert answer.status_code == 403
        assert "other websites" in answer.json()["detail"]
    # A link to the app works from anywhere.
    for path in ("/", "/static/js/app.js"):
        assert client.get(path, headers=sent).status_code == 200


@pytest.mark.parametrize("host, origin", [
    ("192.168.1.20:8000", "https://evil.example"), ("192.168.1.20:8000", "null"),
    ("192.168.1.20:8000", "http://192.168.1.20:8001"), ("192.168.1.20:8000", "http://192.168.1.20"),
    ("192.168.1.20:8000", ""), ("[::1]:8000", "http://[::1]:8001"), ("localhost:8000", "http://127.0.0.1:8000")])
def test_changes_from_another_origin_are_refused(client, host, origin):
    sent = headers(host, origin)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert client.request(method, SCAN, headers=sent).status_code == 403
    assert client.get("/api/documents", headers=sent).status_code == 200
    image = ("files", ("x.png", b"x"))
    assert client.post("/api/upload", files=[image], headers=sent).status_code == 403


def test_what_the_browser_and_tools_send(client):
    own = headers("192.168.1.20:8000", "http://192.168.1.20:8000")
    assert client.post(SCAN, headers=own).status_code == 200
    assert client.post(SCAN, headers=headers("localhost:8000", "HTTP://LocalHost:8000", "same-origin")
                       ).status_code == 200
    # An address typed into the browser, and curl.
    assert client.get("/api/documents", headers=headers("localhost:8000", site="none")).status_code == 200
    assert client.put("/api/settings", json={"concurrency": 2},
                      headers=headers("localhost:8000")).status_code == 200


def test_a_request_without_a_host_is_let_through():
    """HTTP/1.0 has no Host, and no browser uses it."""
    from starlette.datastructures import Headers
    assert guard._refusal("GET", "/api/documents", Headers({})) is None
    assert guard._refusal("POST", SCAN, Headers({})) is None
    assert guard._refusal("POST", SCAN, Headers({"origin": "http://evil.example"}))

"""Serving the ROTORLINK web app: the build check, the routes a static host would give it,
and the localhost guards."""
from __future__ import annotations

import http.client
import socket

import pytest

from opendj.platform import webapp

PAGE = '<!doctype html><script type="module">import("/ROTORLINK/_app/immutable/entry/start.js")</script>'


@pytest.fixture
def build(tmp_path):
    root = tmp_path / "build"
    (root / "_app" / "immutable" / "entry").mkdir(parents=True)
    (root / "about").mkdir()
    (root / "index.html").write_text(PAGE, encoding="utf-8")
    (root / "fallback.html").write_text(PAGE.replace("doctype", "doctype fallback"), encoding="utf-8")
    (root / "about" / "index.html").write_text("<p>about</p>", encoding="utf-8")
    (root / "_app" / "immutable" / "entry" / "start.js").write_text("export {}", encoding="utf-8")
    (root / "_app" / "version.json").write_text('{"version":"1"}', encoding="utf-8")
    (root / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (root / "service-worker.js").write_text("self.x=1", encoding="utf-8")
    return root


@pytest.fixture
def server(build):
    srv = webapp.WebAppServer(build, port=0)
    srv.start()
    yield srv
    srv.stop()


def get(srv, path, host=None, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.request(method, path, headers={"Host": host or f"127.0.0.1:{srv.port}"})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r, body


def test_check_build_wants_both_pages_and_the_base_path(build, tmp_path):
    assert webapp.check_build(build) is None
    other = tmp_path / "other"
    other.mkdir()
    (other / "index.html").write_text("x", encoding="utf-8")
    assert "fallback.html" in webapp.check_build(other)
    (other / "fallback.html").write_text('<script src="/_app/start.js">', encoding="utf-8")
    assert "another base path" in webapp.check_build(other)


def test_find_build_walks_the_candidates(build, tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "candidates", lambda: [tmp_path / "missing", build])
    assert webapp.find_build() == build and webapp.available()
    monkeypatch.setattr(webapp, "candidates", lambda: [tmp_path / "missing"])
    with pytest.raises(webapp.WebAppMissing) as exc:
        webapp.find_build()
    assert webapp.BUILD_COMMAND in exc.value.hint and not webapp.available()


def test_candidates_honour_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(webapp.ENV_BUILD, str(tmp_path))
    c = webapp.candidates()
    assert c[0] == tmp_path and c[-1].parts[-3:] == ("host", "web", "build")


def test_pages_assets_and_redirects(server):
    r, body = get(server, "/ROTORLINK/")
    assert r.status == 200 and body.startswith(b"<!doctype html>")
    assert r.getheader("Content-Type") == "text/html; charset=utf-8"
    assert r.getheader("Cache-Control") == "no-cache" and r.getheader("X-Content-Type-Options") == "nosniff"
    assert r.getheader(webapp.MARK_HEADER) == "1"

    for path, to in (("/", "/ROTORLINK/"), ("/ROTORLINK", "/ROTORLINK/"),
                     ("/ROTORLINK/about", "/ROTORLINK/about/"), ("/?x=1", "/ROTORLINK/?x=1")):
        r, _ = get(server, path)
        assert (r.status, r.getheader("Location")) == (301, to), path
    r, body = get(server, "/ROTORLINK/about/")
    assert r.status == 200 and body == b"<p>about</p>"

    r, body = get(server, "/ROTORLINK/_app/immutable/entry/start.js")
    assert r.status == 200 and r.getheader("Content-Type").startswith("text/javascript")
    assert "immutable" in r.getheader("Cache-Control")
    r, _ = get(server, "/ROTORLINK/_app/version.json")
    assert r.status == 200 and r.getheader("Cache-Control") == "no-cache"
    r, _ = get(server, "/ROTORLINK/manifest.webmanifest")
    assert r.getheader("Content-Type") == "application/manifest+json"


def test_unknown_routes_get_the_fallback_and_missing_files_a_404(server):
    for route in ("/ROTORLINK/mod/github.com/o/r/v1.2.0", "/ROTORLINK/mod/local/", "/ROTORLINK/app/"):
        r, body = get(server, route)
        assert r.status == 200 and b"doctype fallback" in body, route
    for missing in ("/ROTORLINK/_app/immutable/nope.js", "/ROTORLINK/missing.png", "/other/", "/ROTORLINKx/"):
        r, _ = get(server, missing)
        assert r.status == 404, missing


def test_traversal_foreign_hosts_and_writes_are_refused(server, tmp_path):
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    for bad in ("/ROTORLINK/../secret.txt", "/ROTORLINK/%2e%2e/secret.txt",
                "/ROTORLINK/a/..%2f..%2fsecret.txt"):
        r, body = get(server, bad)
        assert r.status in (400, 404) and b"no" != body, bad
    r, _ = get(server, "/ROTORLINK/", host=f"evil.example:{server.port}")
    assert r.status == 403
    r, _ = get(server, "/ROTORLINK/", host=f"localhost:{server.port}")
    assert r.status == 200
    r, _ = get(server, "/ROTORLINK/", method="POST")
    assert r.status == 405
    r, body = get(server, "/ROTORLINK/", method="HEAD")
    assert r.status == 200 and body == b""


def test_a_busy_port_falls_back_to_another(build):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    try:
        srv = webapp.WebAppServer(build, port=blocker.getsockname()[1])
        url = srv.start()
        try:
            assert srv.port != blocker.getsockname()[1] and url == f"http://127.0.0.1:{srv.port}/ROTORLINK/"
        finally:
            srv.stop()
    finally:
        blocker.close()


def test_serve_reuses_one_server_and_another_companions(build, monkeypatch):
    monkeypatch.setattr(webapp, "adb_server_running", lambda timeout=0.3: True)
    webapp.stop()
    try:
        a = webapp.serve(port=0, root=build)
        b = webapp.serve(port=0, root=build)
        assert a.here and a.url == b.url
        d = a.as_dict()
        assert d["adb_server_running"] is True and "adb kill-server" in d["adb_warning"]
        port = int(a.url.split(":")[2].split("/")[0])
        assert webapp.serving_elsewhere(port) == a.url          # what a second Companion sees
    finally:
        webapp.stop()
    assert webapp.serving_elsewhere(0) is None


def test_adb_server_running_is_a_plain_tcp_probe(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", str(listener.getsockname()[1]))
        assert webapp.adb_server_port() == listener.getsockname()[1]
        assert webapp.adb_server_running() is True
    finally:
        listener.close()
    monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", "not a port")
    assert webapp.adb_server_port() == 5037

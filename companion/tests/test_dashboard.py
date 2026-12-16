"""The local dashboard: state-changing requests only from its own page."""
import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendj.core.events import EventBus
from opendj.dashboard import server
from opendj.device.detect import DeviceState

WEB = Path(server.__file__).resolve().parent / "web"


class _Registry:
    busy = False
    current_op = None

    def __init__(self):
        self.calls = []

    def install(self, pid):
        self.calls.append(("install", pid))

    def stop(self, pid):
        self.calls.append(("stop", pid))

    def statuses(self):
        return {}


@pytest.fixture
def dash():
    reg = _Registry()
    pctx = SimpleNamespace(detect=lambda: DeviceState(), paths=SimpleNamespace(web=WEB))
    d = server.Dashboard(reg, pctx, EventBus())
    hosts = set()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._handler_class(d, WEB, hosts))
    port = httpd.server_address[1]
    hosts |= server.allowed_hosts("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield SimpleNamespace(port=port, reg=reg)
    httpd.shutdown()
    httpd.server_close()


def _req(port, method, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=b"" if method == "POST" else None, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, (json.loads(body) if r.getheader("Content-Type") == "application/json" else body)


def _own(port):
    return {"Origin": f"http://127.0.0.1:{port}", server.REQUEST_HEADER: "1"}


INSTALL = "/api/plugins/sim_display/install"


def test_dashboard_page_request_is_accepted(dash):
    assert _req(dash.port, "POST", INSTALL, _own(dash.port))[0] == 202
    time.sleep(0.2)
    assert dash.reg.calls == [("install", "sim_display")]


@pytest.mark.parametrize("headers", [
    {},                                                    # plain cross-site form/fetch POST
    {"Origin": "https://evil.example", server.REQUEST_HEADER: "1"},
    {"Origin": "null", server.REQUEST_HEADER: "1"},
])
def test_cross_site_posts_are_refused(dash, headers):
    assert _req(dash.port, "POST", INSTALL, headers)[0] == 403
    time.sleep(0.1)
    assert dash.reg.calls == []


def test_dns_rebinding_host_is_refused(dash):
    evil = {"Host": f"evil.example:{dash.port}", "Origin": f"http://evil.example:{dash.port}",
            server.REQUEST_HEADER: "1"}
    assert _req(dash.port, "POST", INSTALL, evil)[0] == 403
    assert _req(dash.port, "GET", "/api/state", {"Host": f"evil.example:{dash.port}"})[0] == 403
    assert dash.reg.calls == []


def test_localhost_name_is_accepted(dash):
    status, body = _req(dash.port, "GET", "/api/state", {"Host": f"localhost:{dash.port}"})
    assert status == 200 and body["present"] is False


def test_busy_registry_answers_409(dash):
    dash.reg.busy = True
    dash.reg.current_op = {"op": "install", "plugin": "sim_display"}
    status, body = _req(dash.port, "POST", INSTALL, _own(dash.port))
    assert status == 409 and body["current"]["op"] == "install"


def test_bad_log_cursor_is_a_400_not_a_crash(dash):
    assert _req(dash.port, "GET", "/api/logs?after=abc")[0] == 400
    assert _req(dash.port, "GET", "/api/logs?after=0")[0] == 200


def test_wildcard_bind_skips_the_host_list():
    assert server.allowed_hosts("0.0.0.0", 8765) == set()
    assert "localhost:8765" in server.allowed_hosts("127.0.0.1", 8765)
    assert server.browser_url("0.0.0.0", 8765, token="abc") == "http://127.0.0.1:8765/?token=abc"


def test_stop_is_accepted_even_while_registry_is_busy(dash):
    dash.reg.busy = True
    status, _ = _req(dash.port, "POST", "/api/plugins/sim_display/stop", _own(dash.port))
    assert status == 202
    time.sleep(0.1)
    assert ("stop", "sim_display") in dash.reg.calls


def test_oversized_post_body_is_rejected(dash):
    hdrs = dict(_own(dash.port), **{"Content-Length": str(server.MAX_BODY_BYTES + 100)})
    conn = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=5)
    conn.putrequest("POST", INSTALL)
    for k, v in hdrs.items():
        conn.putheader(k, v)
    conn.endheaders()
    r = conn.getresponse()
    r.read()
    conn.close()
    assert r.status == 413


def test_token_gated_server_requires_token():
    reg = _Registry()
    pctx = SimpleNamespace(detect=lambda: DeviceState(), paths=SimpleNamespace(web=WEB))
    httpd, url = server.create_server(reg, pctx, EventBus(), host="127.0.0.1", port=0, token="s3cr3t")
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert "?token=s3cr3t" in url
        assert _req(port, "GET", "/api/state")[0] == 401
        assert _req(port, "GET", "/api/state", {server.TOKEN_HEADER: "s3cr3t"})[0] == 200
        post_hdrs = dict(_own(port), **{server.TOKEN_HEADER: "s3cr3t"})
        assert _req(port, "POST", INSTALL, post_hdrs)[0] == 202
    finally:
        httpd.shutdown()
        httpd.server_close()


class _Goggles(_Registry):
    def session_start(self):
        self.calls.append(("session", "start"))

    def session_stop(self):
        self.calls.append(("session", "stop"))

    def session_restart(self):
        self.calls.append(("session", "restart"))

    def set_boot_mode(self, mode):
        self.calls.append(("boot", mode))


@pytest.fixture
def goggles_dash():
    reg = _Goggles()
    pctx = SimpleNamespace(detect=lambda: DeviceState(), paths=SimpleNamespace(web=WEB),
                           rld_status=lambda: None, handed_off=False)
    d = server.Dashboard(reg, pctx, EventBus())
    hosts = set()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._handler_class(d, WEB, hosts))
    port = httpd.server_address[1]
    hosts |= server.allowed_hosts("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield SimpleNamespace(port=port, reg=reg)
    httpd.shutdown()
    httpd.server_close()


def test_rotorlink_session_and_boot_routes(goggles_dash):
    port = goggles_dash.port
    for path in ("/api/rotorlink/start", "/api/rotorlink/stop", "/api/boot/never"):
        assert _req(port, "POST", path, _own(port))[0] == 202
        time.sleep(0.15)
    assert goggles_dash.reg.calls == [("session", "start"), ("session", "stop"), ("boot", "never")]
    assert _req(port, "POST", "/api/boot/sometimes", _own(port))[0] == 404
    assert _req(port, "POST", "/api/rotorlink/start", {})[0] == 403          # cross-site
    code, st = _req(port, "GET", "/api/startup")
    assert code == 200 and st["rotorlink"] is None and "web_app" in st


def test_open_app_route(goggles_dash, monkeypatch):
    from opendj.platform import webapp

    port = goggles_dash.port
    monkeypatch.setattr(webapp, "serve", lambda: webapp.Launch("http://127.0.0.1:1/ROTORLINK/", True, True))
    code, body = _req(port, "POST", "/api/app", _own(port))
    assert code == 200 and body["url"].endswith("/ROTORLINK/") and "adb kill-server" in body["adb_warning"]

    def missing():
        raise webapp.WebAppMissing("The ROTORLINK web app is not built.", hint=webapp.build_hint())

    monkeypatch.setattr(webapp, "serve", missing)
    code, body = _req(port, "POST", "/api/app", _own(port))
    assert code == 409 and webapp.BUILD_COMMAND in body["hint"]
    assert _req(port, "POST", "/api/app", {})[0] == 403

"""A dependency-free local dashboard server.

Endpoints
---------
``GET  /``                         the dashboard page (static files under web/)
``GET  /api/state``                device snapshot (detect)
``GET  /api/plugins``              all plugins + status
``GET  /api/logs?after=<seq>``     log/progress/status events since ``seq``
``GET  /api/op``                   the currently running operation, if any
``POST /api/plugins/<id>/install`` start install (background; 202)
``POST /api/plugins/<id>/uninstall``
``POST /api/plugins/<id>/start``   begin streaming
``POST /api/plugins/<id>/stop``
``GET  /api/menu``                 the on-goggles menu: open?, rows, cursor, hint
``GET  /api/menu/layer.png``       the menu as the goggles show it (404 when closed)
``POST /api/menu/<key>``           up|down|left|right|ok|back|open|close
``GET  /api/fonts``                font packs and the one in use
``POST /api/fonts/<id>/select``    use a pack for the menu and the OSD
``GET  /api/stream``               stream settings, live stats, and the PiP's state
``POST /api/stream/bitrate/<mbit>``  save; a running stream changes bitrate live
``POST /api/stream/keyframe/<s>``  1-10 s; a running stream changes key-frame period live
``POST /api/pip/<show|hide>``      picture-in-picture on/off (PC-side; never the goggles)
``POST /api/pip/corner/<corner>``  move it (top-left|top-right|bottom-left|bottom-right)
``POST /api/pip/size/<percent>``   resize it (20|28|36|44)
``GET  /api/startup``              start on USB plug-in, and ROTORLINK on the goggles (rld)
``POST /api/startup``              ``{"auto_rearm": bool, "auto_stream": bool}``
``POST /api/rotorlink/<start|stop|restart>``  the mods on the goggles (background; 202)
``POST /api/boot/<on|off|never>``  start at power-on (background; 202)
``POST /api/app``                  serve the ROTORLINK web app; its URL and whether adb is in the way

One plugin operation runs at a time (a second request gets 409). All progress
and log lines flow through the event bus into a :class:`LogRing` the browser
polls, so the page shows the same live feed as the GUI.

Security
--------
A POST here changes the goggles, so a web page in the same browser must not be
able to send one:

- every POST needs the ``X-OPENDJ-Request`` header. A page on another origin
  cannot add a custom header without a CORS preflight, which this server never
  approves, so a plain cross-site form/fetch POST is refused;
- the ``Host`` header must name this server (``127.0.0.1``/``localhost``/
  ``[::1]`` and the bound host, with its port). That defeats DNS rebinding, where
  an attacker's domain is pointed at 127.0.0.1 to look same-origin;
- an ``Origin`` header, when present, must match ``Host``.

Binding to a wildcard address (``0.0.0.0``) is an explicit choice to expose the
dashboard on the network; the ``Host`` allow-list is then not applied, the other
two checks still are.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from ..core.logging_setup import LogRing
from ..device.auto_connect import AutoConnectController

#: Header the dashboard page sends with every POST (see the module docstring).
REQUEST_HEADER = "X-ROTORLINK-Request"
LEGACY_REQUEST_HEADER = "X-OPENDJ-Request"
TOKEN_HEADER = "X-ROTORLINK-Token"
LEGACY_TOKEN_HEADER = "X-OPENDJ-Token"
TOKEN_COOKIE = "rotorlink_token"
LEGACY_TOKEN_COOKIE = "opendj_token"
MAX_BODY_BYTES = 4096
_WILDCARD_HOSTS = {"", "0.0.0.0", "::"}
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def is_loopback_host(host: str) -> bool:
    return (host or "").strip().lower() in _LOOPBACK_HOSTS


def allowed_hosts(host: str, port: int) -> set:
    """``Host`` header values this server answers to, or an empty set for "any"
    (wildcard bind)."""
    if host in _WILDCARD_HOSTS:
        return set()
    bare = host.strip("[]")
    names = {"127.0.0.1", "localhost", "[::1]", f"[{bare}]" if ":" in bare else host}
    hosts = {f"{n}:{port}" for n in names}
    if port == 80:
        hosts |= names
    return {h.lower() for h in hosts}


def browser_url(host: str, port: int, token: Optional[str] = None) -> str:
    """A URL a local browser can actually open (never ``0.0.0.0`` or ``::``)."""
    if host in ("", "0.0.0.0"):
        shown = "127.0.0.1"
    elif host == "::":
        shown = "[::1]"
    elif ":" in host and not host.startswith("["):
        shown = f"[{host}]"
    else:
        shown = host
    suffix = f"?token={token}" if token else ""
    return f"http://{shown}:{port}/{suffix}"


class Dashboard:
    """Shared state for the handler: registry, context, bus, log ring, op lock."""

    def __init__(self, registry, pctx, bus):
        self.registry = registry
        self.pctx = pctx
        self.bus = bus
        self.ring = LogRing(4000)
        self.ring.attach(bus)
        self._op_lock = threading.Lock()
        self.current_op = None          # {"op": "install", "plugin": "sim_display"}
        self.autoconnect = AutoConnectController(registry, pctx, bus)

    def run_op(self, op: str, plugin_id: str) -> tuple:
        """Start a plugin operation on a background thread. Returns (status_code, body)."""
        if op == "stop":
            def _stop_work():
                try:
                    self.registry.stop(plugin_id)
                except Exception as exc:  # noqa: BLE001
                    self.bus.log(f"stop {plugin_id} failed: {exc}", level="error", source=plugin_id)

            threading.Thread(target=_stop_work, name="opendj-op-stop", daemon=True).start()
            return 202, {"accepted": True, "op": "stop", "plugin": plugin_id}

        if self.registry.busy or not self._op_lock.acquire(blocking=False):
            return 409, {"error": "another operation is already running",
                         "current": self.current_op or self.registry.current_op}
        self.current_op = {"op": op, "plugin": plugin_id}

        def _work():
            try:
                if op == "install":
                    self.registry.install(plugin_id)
                elif op == "uninstall":
                    self.registry.uninstall(plugin_id)
                elif op == "start":
                    self.registry.start(plugin_id)
            except Exception as exc:  # noqa: BLE001 - reported via the bus already
                self.bus.log(f"{op} {plugin_id} failed: {exc}", level="error", source=plugin_id)
            finally:
                self.current_op = None
                self._op_lock.release()

        threading.Thread(target=_work, name=f"opendj-op-{op}", daemon=True).start()
        return 202, {"accepted": True, "op": op, "plugin": plugin_id}

    def startup_state(self) -> dict:
        from ..platform import webapp

        cfg = getattr(self.pctx, "config", None)
        s = self.pctx.rld_status() if hasattr(self.pctx, "rld_status") else None
        return {
            "auto_rearm": bool(getattr(cfg, "auto_rearm", False)),
            "auto_stream": bool(getattr(cfg, "auto_stream", False)),
            "rotorlink": s.as_dict() if s else None,
            "boot": s.boot_mode if s else None,
            "web_app": webapp.available(),
            "handed_off": bool(getattr(self.pctx, "handed_off", False)),
        }

    def update_startup(self, raw_body: bytes) -> tuple:
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except ValueError:
            return 400, {"error": "invalid JSON body"}
        if not isinstance(payload, dict):
            return 400, {"error": "JSON object expected"}
        changes = {k: bool(payload[k]) for k in ("auto_rearm", "auto_stream") if k in payload}
        if not changes:
            return 400, {"error": "expected auto_rearm and/or auto_stream"}
        upd = getattr(self.pctx, "update_startup", None)
        if not callable(upd):
            return 409, {"error": "startup settings unavailable"}
        if changes.get("auto_rearm") or changes.get("auto_stream"):
            if getattr(self.pctx, "config", None) is not None:
                self.pctx.config.accepted_risk = True
            self.autoconnect.reset()
        upd(**changes)
        return 200, self.startup_state()

    def run_rld_op(self, action: str) -> tuple:
        """start | stop | restart | boot-on | boot-off | boot-never, on a worker thread."""
        if self.registry.busy or not self._op_lock.acquire(blocking=False):
            return 409, {"error": "another operation is already running",
                         "current": self.current_op or self.registry.current_op}
        self.current_op = {"op": action, "plugin": "goggles"}

        def _work():
            try:
                if action.startswith("boot-"):
                    self.registry.set_boot_mode(action[len("boot-"):])
                elif action == "start":
                    self.registry.session_start()
                elif action == "stop":
                    self.registry.session_stop()
                else:
                    self.registry.session_restart()
            except Exception as exc:  # noqa: BLE001
                msg = getattr(exc, "message", None) or str(exc)
                self.bus.log(f"{action} failed: {msg}", level="error", source="rotorlink")
            finally:
                self.current_op = None
                self._op_lock.release()

        threading.Thread(target=_work, name=f"opendj-{action}", daemon=True).start()
        return 202, {"accepted": True, "op": action}

    def open_app(self) -> tuple:
        """Serve the ROTORLINK web app (the page opens it in a new tab)."""
        from ..core.errors import OpendjError
        from ..platform import webapp

        try:
            return 200, webapp.serve().as_dict()
        except OpendjError as exc:
            return 409, {"error": exc.message, "hint": exc.hint}

    def backups_state(self) -> dict:
        fn = getattr(self.registry, "backup_list", None)
        items = fn() if callable(fn) else []
        return {"backups": items, "count": len(items)}

    def run_backup_create(self) -> tuple:
        if self.registry.busy or not self._op_lock.acquire(blocking=False):
            return 409, {"error": "another operation is already running",
                         "current": self.current_op or self.registry.current_op}
        self.current_op = {"op": "backup-create", "plugin": "goggles"}

        def _work():
            try:
                summary = self.registry.backup_create()
                self.bus.log(
                    f"backup complete: {len(summary.partitions)} partitions -> {summary.backup_dir}",
                    source="backup",
                )
            except Exception as exc:  # noqa: BLE001
                self.bus.log(f"backup create failed: {exc}", level="error", source="backup")
            finally:
                self.current_op = None
                self._op_lock.release()

        threading.Thread(target=_work, name="opendj-backup-create", daemon=True).start()
        return 202, {"accepted": True, "op": "backup-create"}

    def sparrow2_state(self) -> dict:
        from ..device.sparrow2 import Sparrow2ProbeReport, probe_sparrow2

        st = self.pctx.detect()
        if not st.adb_ready:
            return Sparrow2ProbeReport().as_dict()
        try:
            return probe_sparrow2(self.pctx.adb_for(st)).as_dict()
        except Exception as exc:  # noqa: BLE001
            rep = Sparrow2ProbeReport()
            rep.notes.append(f"probe error: {exc}")
            return rep.as_dict()

    # -- the on-goggles menu and font packs (PC-side; never the goggles) ----
    MENU_KEYS = ("up", "down", "left", "right", "ok", "back")

    def _menu(self):
        return self.registry.get("osd_menu").controller(self.pctx)

    def menu_state(self) -> dict:
        installed = self.pctx.is_recorded_installed("osd_menu")
        view = self._menu().view() if installed else None
        return {"installed": installed, "open": view is not None,
                "view": view.as_dict() if view else None}

    def menu_key(self, key: str) -> tuple:
        if not self.pctx.is_recorded_installed("osd_menu"):
            return 409, {"error": "install the On-goggles Menu first"}
        ctl = self._menu()
        if key == "open":
            ctl.open()
        elif key == "close":
            ctl.close()
        elif key in self.MENU_KEYS:
            ctl.press(key)
        else:
            return 404, {"error": f"unknown menu key '{key}'"}
        return 200, self.menu_state()

    def fonts_state(self) -> dict:
        return {"current": self.pctx.config.osd.font,
                "enabled": self.pctx.is_recorded_installed("osd_font"),
                "packs": [i.as_dict() for i in self.pctx.fonts.list()]}

    def select_font(self, pack_id: str) -> tuple:
        from ..core.errors import OpendjError
        try:
            self.pctx.fonts.load(pack_id)
        except OpendjError as exc:
            return 400, {"error": exc.message}
        self.pctx.update_osd(font=pack_id)
        return 200, self.fonts_state()

    # -- stream settings and picture-in-picture (PC-side; never the goggles) --
    def _plugin(self, plugin_id: str):
        try:
            return self.registry.get(plugin_id)
        except Exception:  # noqa: BLE001 - a registry without it
            return None

    #: At most this many live numbers per plugin card.
    LIVE_KEYS = 8

    def plugin_statuses(self) -> dict:
        """Every plugin's status, plus ``live``: a running plugin's own
        telemetry (numbers and short text only) for its card."""
        out = self.registry.statuses()
        for pid, st in out.items():
            if not st.get("running"):
                continue
            live = {}
            for k, v in list(self.registry.plugin_telemetry(pid).items())[:self.LIVE_KEYS]:
                if isinstance(v, float):
                    v = round(v, 2)
                elif not isinstance(v, (int, str, bool)):
                    continue
                live[str(k)[:24]] = v if not isinstance(v, str) else v[:40]
            st["live"] = live
        return out

    def stream_state(self, note: Optional[str] = None) -> dict:
        from ..media.streamer import MBIT_MAX, MBIT_MIN

        s = self.pctx.config.stream
        sim = self._plugin("sim_display")
        streaming = bool(sim and sim.is_running())
        stats = {}
        if streaming and getattr(sim, "streamer", None) is not None:
            stats = sim.streamer.stats.as_dict()
        pip = self._plugin("pip")
        p = self.pctx.config.pip
        return {
            "settings": {"source": s.source, "device": s.device, "mbit": s.mbit,
                         "keyframe_s": s.keyframe_s, "fps": s.fps},
            "limits": {"mbit_min": MBIT_MIN, "mbit_max": MBIT_MAX},
            "streaming": streaming, "stats": stats,
            "live_busy": bool(sim and sim.live.busy()) if sim else False,
            "pip": {"installed": self.pctx.is_recorded_installed("pip"),
                    "running": bool(pip and pip.is_running()),
                    "source": p.source, "corner": p.corner, "size": p.size},
            "note": note,
        }

    def set_stream(self, key: str, raw: str) -> tuple:
        from ..media.streamer import clamp_mbit

        try:
            value = float(raw)
        except ValueError:
            return 400, {"error": f"'{raw}' is not a number"}
        if value != value or value in (float("inf"), float("-inf")):
            return 400, {"error": f"'{raw}' is not a number"}
        if key == "bitrate":
            changes = {"mbit": clamp_mbit(value)}
        elif key == "keyframe":
            if value != int(value) or not 1 <= value <= 10:
                return 400, {"error": "the key-frame period is a whole number of seconds, 1 to 10"}
            changes = {"keyframe_s": int(value)}
        else:
            return 404, {"error": f"unknown stream setting '{key}'"}
        note = self.pctx.apply_stream(**changes) or "Saved · applies when the stream starts"
        return 200, self.stream_state(note)

    def pip_op(self, op: str, arg: Optional[str] = None) -> tuple:
        from ..core.errors import OpendjError
        from ..media import pip as pipm

        pip = self._plugin("pip")
        if pip is None:
            return 404, {"error": "picture-in-picture is not available"}
        if not self.pctx.is_recorded_installed("pip"):
            return 409, {"error": "install Picture-in-picture first"}
        note = None
        try:
            if op == "show" and arg is None:
                self.registry.start("pip")
                note = "✓ PiP on"
            elif op == "hide" and arg is None:
                self.registry.stop("pip")
                note = "✓ PiP off"
            elif op == "corner" and arg in pipm.CORNERS:
                note = pip.update(self.pctx, corner=arg) or "Saved"
            elif op == "size" and arg is not None and arg.isdigit() and int(arg) in pipm.SIZES:
                note = pip.update(self.pctx, size=int(arg)) or "Saved"
            else:
                return 404, {"error": f"unknown PiP request '{op}'"}
        except OpendjError as exc:
            return 400, {"error": exc.message, "hint": exc.hint}
        return 200, self.stream_state(note)


def _handler_class(dash: Dashboard, web_dir, hosts: set, token: Optional[str] = None):
    mime = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".ico": "image/x-icon"}
    csp = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'"

    class Handler(BaseHTTPRequestHandler):
        server_version = "ROTORLINK-dashboard"
        timeout = 10

        def log_message(self, *a):            # keep the console clean; use the bus
            return

        def _host_ok(self) -> bool:
            if not hosts:
                return True                   # wildcard bind: exposed on purpose (token-gated)
            return (self.headers.get("Host") or "").strip().lower() in hosts

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True                   # not a browser cross-origin request
            host = (self.headers.get("Host") or "").strip().lower()
            return origin.strip().lower() == f"http://{host}"

        def _token_matches(self, candidate: Optional[str]) -> bool:
            return bool(token and candidate and hmac.compare_digest(candidate, token))

        def _auth_ok(self, qs: Optional[dict] = None) -> tuple:
            """Returns ``(authorized, set_cookie_token)``."""
            if not token:
                return True, None
            hdr = self.headers.get(TOKEN_HEADER) or self.headers.get(LEGACY_TOKEN_HEADER)
            if self._token_matches(hdr):
                return True, None
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer ") and self._token_matches(auth[7:].strip()):
                return True, None
            raw_cookie = self.headers.get("Cookie")
            if raw_cookie:
                jar = SimpleCookie()
                try:
                    jar.load(raw_cookie)
                    morsel = jar.get(TOKEN_COOKIE) or jar.get(LEGACY_TOKEN_COOKIE)
                    if morsel and self._token_matches(morsel.value):
                        return True, None
                except Exception:  # noqa: BLE001
                    pass
            if qs is not None:
                qtok = (qs.get("token") or [None])[0]
                if self._token_matches(qtok):
                    return True, token
            return False, None

        def _refuse(self, why: str, status=HTTPStatus.FORBIDDEN):
            dash.bus.log(f"refused {self.command} {urlparse(self.path).path}: {why}",
                         level="warning", source="dashboard")
            return self._send_json(status, {"error": why})

        def _send_json(self, code, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, ctype: str):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _send_file(self, path, cookie_token: Optional[str] = None):
            fp = web_dir / path
            if not fp.is_file():
                self._send_json(404, {"error": "not found"})
                return
            data = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime.get(fp.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if fp.suffix == ".html":
                self.send_header("Content-Security-Policy", csp)
            if cookie_token:
                self.send_header("Set-Cookie",
                                 f"{TOKEN_COOKIE}={cookie_token}; HttpOnly; SameSite=Strict; Path=/")
            self.end_headers()
            self.wfile.write(data)

        # -- GET ------------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._refuse("unexpected Host header")
            u = urlparse(self.path)
            path, qs = u.path, parse_qs(u.query)
            ok_auth, cookie_tok = self._auth_ok(qs if path in ("/", "/index.html") else None)
            if not ok_auth:
                return self._refuse("authentication required", status=HTTPStatus.UNAUTHORIZED)
            if path in ("/", "/index.html"):
                return self._send_file("index.html", cookie_token=cookie_tok)
            if path in ("/app.js", "/style.css"):
                return self._send_file(path.lstrip("/"))
            if path == "/api/state":
                st = dash.pctx.detect()
                dash.autoconnect.on_state(st)
                return self._send_json(200, st.as_dict())
            if path == "/api/startup":
                return self._send_json(200, dash.startup_state())
            if path == "/api/plugins":
                return self._send_json(200, dash.plugin_statuses())
            if path == "/api/op":
                return self._send_json(200, {"current": dash.current_op or dash.registry.current_op})
            if path == "/api/menu":
                return self._send_json(200, dash.menu_state())
            if path == "/api/menu/layer.png":
                from ..osd.preview import layer_png
                data = layer_png(dash.pctx.overlay, "menu")
                if data is None:
                    return self._send_json(404, {"error": "the menu is closed"})
                return self._send_bytes(data, "image/png")
            if path == "/api/fonts":
                return self._send_json(200, dash.fonts_state())
            if path == "/api/stream":
                return self._send_json(200, dash.stream_state())
            if path == "/api/backups":
                return self._send_json(200, dash.backups_state())
            if path == "/api/sparrow2":
                return self._send_json(200, dash.sparrow2_state())
            if path == "/api/logs":
                try:
                    after = int((qs.get("after") or ["0"])[0])
                except ValueError:
                    return self._send_json(400, {"error": "'after' must be an integer"})
                events = dash.ring.recent(limit=300, after=after)
                return self._send_json(200, {"events": events, "last_seq": dash.ring.last_seq})
            return self._send_json(404, {"error": "not found"})

        # -- POST -----------------------------------------------------------
        def do_POST(self):
            if not self._host_ok():
                return self._refuse("unexpected Host header")
            if not self._origin_ok():
                return self._refuse("cross-origin request")
            ok_auth, _ = self._auth_ok()
            if not ok_auth:
                return self._refuse("authentication required", status=HTTPStatus.UNAUTHORIZED)
            if (self.headers.get(REQUEST_HEADER) != "1"
                    and self.headers.get(LEGACY_REQUEST_HEADER) != "1"):
                return self._refuse(f"missing {REQUEST_HEADER} header")
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            if length < 0 or length > MAX_BODY_BYTES:
                return self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                       {"error": "request body too large"})
            raw_body = b""
            if length:
                try:
                    raw_body = self.rfile.read(length)
                except OSError:
                    return
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            # /api/plugins/<id>/<op>
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "plugins":
                plugin_id, op = parts[2], parts[3]
                if op in ("install", "uninstall", "start", "stop"):
                    code, body = dash.run_op(op, plugin_id)
                    return self._send_json(code, body)
            # /api/startup
            if parts == ["api", "startup"]:
                code, body = dash.update_startup(raw_body)
                return self._send_json(code, body)
            # /api/rotorlink/<start|stop|restart>  and  /api/boot/<on|off|never>
            if (len(parts) == 3 and parts[:2] == ["api", "rotorlink"]
                    and parts[2] in ("start", "stop", "restart")):
                code, body = dash.run_rld_op(parts[2])
                return self._send_json(code, body)
            if len(parts) == 3 and parts[:2] == ["api", "boot"] and parts[2] in ("on", "off", "never"):
                code, body = dash.run_rld_op(f"boot-{parts[2]}")
                return self._send_json(code, body)
            if parts == ["api", "app"]:
                code, body = dash.open_app()
                return self._send_json(code, body)
            # /api/backups/create
            if parts == ["api", "backups", "create"]:
                code, body = dash.run_backup_create()
                return self._send_json(code, body)
            # /api/menu/<key>
            if len(parts) == 3 and parts[:2] == ["api", "menu"]:
                code, body = dash.menu_key(parts[2])
                return self._send_json(code, body)
            # /api/fonts/<id>/select
            if len(parts) == 4 and parts[:2] == ["api", "fonts"] and parts[3] == "select":
                code, body = dash.select_font(parts[2])
                return self._send_json(code, body)
            # /api/stream/<bitrate|keyframe>/<value>
            if len(parts) == 4 and parts[:2] == ["api", "stream"]:
                code, body = dash.set_stream(parts[2], parts[3])
                return self._send_json(code, body)
            # /api/pip/<show|hide>  and  /api/pip/<corner|size>/<value>
            if len(parts) in (3, 4) and parts[:2] == ["api", "pip"]:
                code, body = dash.pip_op(parts[2], parts[3] if len(parts) == 4 else None)
                return self._send_json(code, body)
            return self._send_json(404, {"error": "not found"})

    return Handler


def create_server(registry, pctx, bus, host="127.0.0.1", port=8765,
                  token: Optional[str] = None) -> tuple:
    """Bind a ``ThreadingHTTPServer`` and return ``(httpd, open_url)``."""
    dash = Dashboard(registry, pctx, bus)
    web_dir = pctx.paths.web
    eff_token = token
    if eff_token is None and not is_loopback_host(host):
        eff_token = (
            os.environ.get("ROTORLINK_DASHBOARD_TOKEN")
            or os.environ.get("OPENDJ_DASHBOARD_TOKEN")
            or secrets.token_urlsafe(24)
        )
    httpd = ThreadingHTTPServer((host, port), _handler_class(dash, web_dir, set(), token=eff_token))
    actual_port = httpd.server_address[1]
    httpd.RequestHandlerClass = _handler_class(
        dash, web_dir, allowed_hosts(host, actual_port), token=eff_token)
    url = browser_url(host, actual_port, token=eff_token)
    return httpd, url


def start_background_server(registry, pctx, bus, host="127.0.0.1", port=8765) -> tuple:
    """Bind the dashboard synchronously and serve it on a daemon thread."""
    httpd, url = create_server(registry, pctx, bus, host=host, port=port)
    bus.status("dashboard", "serving", f"http://{host}:{httpd.server_address[1]}/")
    t = threading.Thread(target=httpd.serve_forever, name="rotorlink-dashboard", daemon=True)
    t.start()
    return httpd, url


def serve(registry, pctx, bus, host="127.0.0.1", port=8765) -> int:
    """Blocking: run the dashboard until Ctrl+C."""
    httpd, url = create_server(registry, pctx, bus, host=host, port=port)
    bind_url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"\nROTORLINK dashboard on {url}  (Ctrl+C to stop)")
    bus.status("dashboard", "serving", bind_url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        bus.status("dashboard", "stopped", bind_url)
    return 0

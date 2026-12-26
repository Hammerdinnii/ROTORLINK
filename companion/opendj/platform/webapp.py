"""Serve the ROTORLINK web app on this PC and open it in the browser.

The app is the static SvelteKit build of ``host/web`` made for the base path ``/ROTORLINK``
(``pnpm rl web --build --base=/ROTORLINK``). It talks to the goggles itself over WebUSB, so
it needs a secure context (``http://127.0.0.1`` is one) and the goggles' USB interface:
an adb server running on this PC holds that interface, and the browser cannot claim it
until the server is stopped (:func:`adb_server_running`, ``adb kill-server``).

The server binds to ``127.0.0.1`` only and prefers one fixed port, because the browser
keeps the app's storage, its service worker and the WebUSB permission per origin
(scheme, host *and* port).
"""
from __future__ import annotations

import http.server
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional
from urllib.parse import unquote, urlsplit

from ..core.errors import OpendjError
from .contract import WEB_BASE

#: Preferred port; another one is taken when it is in use by something else.
DEFAULT_PORT = 47391
ENV_BUILD = "ROTORLINK_WEB_BUILD"
BUILD_COMMAND = f"pnpm rl web --build --base={WEB_BASE}"
#: Response header that marks this server (another Companion process can reuse it).
MARK_HEADER = "X-ROTORLINK-Companion"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
    ".zip": "application/zip",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
#: A missing path with one of these endings is a missing file (404), not an app route:
#: routes can contain dots too (a mod's release tag, ``v1.2.0``).
ASSET_SUFFIXES = frozenset(MIME) - {".html"}


class WebAppMissing(OpendjError):
    """No usable build of the web app was found."""


# --------------------------------------------------------------------------- #
# Finding the build
# --------------------------------------------------------------------------- #
def candidates() -> List[Path]:
    """Where a build is looked for, in order: ``$ROTORLINK_WEB_BUILD``, the packaged copy
    (``opendj/assets/web``), the source checkout's ``host/web/build``."""
    pkg = Path(__file__).resolve().parent.parent
    out: List[Path] = []
    env = os.environ.get(ENV_BUILD)
    if env:
        out.append(Path(env))
    out.append(pkg / "assets" / "web")
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        out.append(Path(sys._MEIPASS) / "opendj" / "assets" / "web")  # noqa: SLF001
    out.append(pkg.parent.parent / "host" / "web" / "build")
    return out


def check_build(root: Path) -> Optional[str]:
    """Why ``root`` is not a usable build, or None."""
    if not (root / "index.html").is_file():
        return f"{root} has no index.html"
    fallback = root / "fallback.html"
    if not fallback.is_file():
        return f"{root} has no fallback.html"
    try:
        text = fallback.read_text("utf-8", "replace")
    except OSError as exc:
        return f"{fallback}: {exc}"
    if f"{WEB_BASE}/_app/" not in text:
        return f"{root} was built for another base path than {WEB_BASE}"
    return None


def build_hint() -> str:
    return (f"Build it in a ROTORLINK source checkout with '{BUILD_COMMAND}' (needs Node and "
            "'pnpm install'); the Companion finds host/web/build there by itself. For a packaged "
            f"Companion, copy that folder to opendj/assets/web or point {ENV_BUILD} at it.")


def find_build() -> Path:
    problems = []
    for root in candidates():
        if not root.exists():
            continue
        why = check_build(root)
        if why is None:
            return root
        problems.append(why)
    detail = f" ({'; '.join(problems)})" if problems else ""
    raise WebAppMissing(f"The ROTORLINK web app is not built{detail}.", hint=build_hint())


def available() -> bool:
    try:
        find_build()
        return True
    except WebAppMissing:
        return False


# --------------------------------------------------------------------------- #
# adb holds the goggles' USB interface
# --------------------------------------------------------------------------- #
def adb_server_port() -> int:
    try:
        return int(os.environ.get("ANDROID_ADB_SERVER_PORT") or 5037)
    except ValueError:
        return 5037


def adb_server_running(timeout: float = 0.3) -> bool:
    """Whether an adb server listens on this PC (a TCP connect; nothing is started)."""
    try:
        with socket.create_connection(("127.0.0.1", adb_server_port()), timeout=timeout):
            return True
    except OSError:
        return False


ADB_WARNING = ("An adb server is running on this PC. It holds the goggles' USB interface, so the "
               "ROTORLINK app in the browser cannot connect to them until it is stopped "
               "('adb kill-server').")


# --------------------------------------------------------------------------- #
# The server
# --------------------------------------------------------------------------- #
class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "ROTORLINK-Companion"
    protocol_version = "HTTP/1.1"
    root: Path = Path(".")
    port: int = 0

    def log_message(self, fmt, *args):  # noqa: D401 - quiet
        return

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
              headers: Optional[dict] = None, cache: str = "no-cache") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(MARK_HEADER, "1")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self._send(301, b"", headers={"Location": location})

    def _host_ok(self) -> bool:
        # a page on another site may not read this one through a DNS name pointed at 127.0.0.1
        host = (self.headers.get("Host") or "").lower()
        return host in {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._send(403, b"forbidden host\n")
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = f"?{url.query}" if url.query else ""
        if path in ("", "/", WEB_BASE):
            return self._redirect(f"{WEB_BASE}/{query}")
        if not path.startswith(f"{WEB_BASE}/"):
            return self._send(404, b"not found\n")
        rel = path[len(WEB_BASE) + 1:]
        parts = [p for p in rel.split("/") if p]
        if any(p in (".", "..") or "\\" in p or "\0" in p for p in parts):
            return self._send(400, b"bad path\n")
        target = self.root.joinpath(*parts) if parts else self.root
        try:
            target.resolve().relative_to(self.root.resolve())
        except (ValueError, OSError):
            return self._send(400, b"bad path\n")
        if target.is_dir():
            if not path.endswith("/"):         # pages are folders (trailingSlash "always")
                return self._redirect(f"{path}/{query}")
            target = target / "index.html"
        if target.is_file():
            return self._file(target, rel)
        last = parts[-1] if parts else ""
        if rel.startswith("_app/") or Path(last).suffix.lower() in ASSET_SUFFIXES:
            return self._send(404, b"not found\n")
        return self._file(self.root / "fallback.html", "fallback.html")

    def _file(self, target: Path, rel: str) -> None:
        try:
            body = target.read_bytes()
        except OSError:
            return self._send(404, b"not found\n")
        ctype = MIME.get(target.suffix.lower(), "application/octet-stream")
        # hashed file names never change; everything else is checked on every load, so a new
        # build (and the service worker's update check) is seen at once
        cache = "public, max-age=31536000, immutable" if rel.startswith("_app/immutable/") else "no-cache"
        self._send(200, body, ctype, cache=cache)

    def do_POST(self):  # noqa: N802
        self._send(405, b"method not allowed\n", headers={"Allow": "GET, HEAD"})

    do_PUT = do_DELETE = do_PATCH = do_POST


class WebAppServer:
    """The build at ``root`` under ``http://127.0.0.1:<port>/ROTORLINK/``, on a daemon thread."""

    def __init__(self, root: Optional[Path] = None, port: int = DEFAULT_PORT):
        self.root = Path(root) if root is not None else find_build()
        self.port_wanted = port
        self._httpd: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{WEB_BASE}/"

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> str:
        if self._httpd:
            return self.url
        handler = type("Handler", (_Handler,), {"root": self.root})
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", self.port_wanted), handler)
        except OSError:
            if not self.port_wanted:
                raise
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True
        handler.port = httpd.server_address[1]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="rotorlink-webapp", daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()


def serving_elsewhere(port: int = DEFAULT_PORT, timeout: float = 1.0) -> Optional[str]:
    """The app's URL when another Companion process already serves it on ``port``."""
    if not port:
        return None
    url = f"http://127.0.0.1:{port}{WEB_BASE}/"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=timeout) as r:
            return url if r.headers.get(MARK_HEADER) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


_lock = threading.Lock()
_server: Optional[WebAppServer] = None


@dataclass
class Launch:
    url: str
    #: served by this process (False: another Companion process serves it)
    here: bool
    adb_server_running: bool

    def as_dict(self) -> dict:
        return {"url": self.url, "here": self.here, "adb_server_running": self.adb_server_running,
                "adb_warning": ADB_WARNING if self.adb_server_running else ""}


def serve(port: int = DEFAULT_PORT, root: Optional[Path] = None) -> Launch:
    """Serve the app (once per process; later calls reuse the server) and say where."""
    global _server
    with _lock:
        if _server is None or not _server.running:
            other = serving_elsewhere(port) if root is None else None
            if other:
                return Launch(other, False, adb_server_running())
            srv = WebAppServer(root, port)
            srv.start()
            _server = srv
        return Launch(_server.url, True, adb_server_running())


def stop() -> None:
    global _server
    with _lock:
        if _server:
            _server.stop()
            _server = None


def open_browser(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except Exception:  # noqa: BLE001 - no browser is not an error: the URL is shown
        return False

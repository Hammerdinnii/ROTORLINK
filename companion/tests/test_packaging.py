"""The packaged app's own adb/FFmpeg, the bundled libusb, `doctor`, and check serialisation."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendj.__main__ import main
from opendj.core import bundled
from opendj.core.errors import OpendjError
from opendj.device import adb as adb_mod
from opendj.device import usb_link
from opendj.media import encoder
from opendj.platform import webapp


@pytest.fixture
def frozen_app(tmp_path, monkeypatch):
    """Pretend to run from a PyInstaller build whose tools/ holds adb and ffmpeg."""
    exe = ".exe" if sys.platform == "win32" else ""
    for name in ("adb", "ffmpeg"):
        d = tmp_path / "tools" / name
        d.mkdir(parents=True)
        (d / f"{name}{exe}").write_text("")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.delenv("OPENDJ_ADB", raising=False)
    monkeypatch.delenv("OPENDJ_FFMPEG", raising=False)
    return tmp_path


def test_no_bundled_tools_when_running_from_source():
    assert bundled.tools_dir() is None and bundled.bundled_tool("adb") is None


def test_the_packaged_app_prefers_its_own_adb_and_ffmpeg(frozen_app, monkeypatch):
    monkeypatch.setattr(adb_mod.shutil, "which", lambda _n: "/usr/bin/somewhere-else")
    monkeypatch.setattr(encoder.shutil, "which", lambda _n: "/usr/bin/somewhere-else")
    assert adb_mod.find_adb().startswith(str(frozen_app / "tools" / "adb"))
    assert encoder.find_ffmpeg().startswith(str(frozen_app / "tools" / "ffmpeg"))
    # An explicit choice still wins over the bundled copy.
    assert encoder.find_ffmpeg(sys.executable) == str(sys.executable)


def test_bundled_libusb_backend_is_passed_to_pyusb(monkeypatch):
    seen = {}
    usb = SimpleNamespace(core=SimpleNamespace(find=lambda **kw: seen.update(kw) or []))
    backend = object()
    monkeypatch.setattr(usb_link, "_backend", lambda: backend)
    usb_link._find(usb, find_all=True)
    assert seen["backend"] is backend
    monkeypatch.setattr(usb_link, "_backend", lambda: None)
    seen.clear()
    usb_link._find(usb, find_all=True)
    assert "backend" not in seen                        # pyusb's own search


def test_doctor_reports_what_it_found(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    monkeypatch.setenv("OPENDJ_ADB", sys.executable)     # any runnable file will do
    monkeypatch.setenv("OPENDJ_FFMPEG", sys.executable)
    monkeypatch.setenv("ROTORLINK_WEB_BUILD", str(tmp_path / "no-web-build"))
    monkeypatch.setattr(webapp, "candidates", lambda: [tmp_path / "no-web-build"])
    assert main(["doctor"]) == 0                        # USB/GUI/web app optional without --strict
    out = capsys.readouterr().out
    assert "from source" in out and "web app" in out and "pnpm rl web --build --base=/ROTORLINK" in out
    assert out.count("ok ") >= 2
    assert main(["doctor", "--strict"]) == 1            # --strict needs the web app


def test_doctor_finds_a_web_app_build(tmp_path, monkeypatch, capsys):
    build = tmp_path / "web"
    (build / "_app").mkdir(parents=True)
    page = '<script type="module">import("/ROTORLINK/_app/immutable/start.js")</script>'
    (build / "index.html").write_text(page, encoding="utf-8")
    (build / "fallback.html").write_text(page, encoding="utf-8")
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENDJ_ADB", sys.executable)
    monkeypatch.setenv("OPENDJ_FFMPEG", sys.executable)
    monkeypatch.setattr(webapp, "candidates", lambda: [build])
    assert main(["doctor"]) == 0
    line = next(ln for ln in capsys.readouterr().out.splitlines() if "web app" in ln)
    assert line.split()[0] == "ok" and str(build) in line


def test_doctor_fails_when_ffmpeg_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    monkeypatch.setenv("OPENDJ_ADB", sys.executable)
    monkeypatch.delenv("OPENDJ_FFMPEG", raising=False)
    monkeypatch.setattr(encoder.shutil, "which", lambda _n: None)
    monkeypatch.setattr(encoder, "_FFMPEG_COMMON", [])
    assert main(["doctor"]) == 1
    assert "FAIL FFmpeg" in capsys.readouterr().out


def test_check_never_overlaps_another_operation(tmp_path, monkeypatch):
    from opendj.core.config import AppContext
    from opendj.core.events import EventBus
    from opendj.plugins import build_registry
    from opendj.plugins.context import PluginContext

    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    ctx = AppContext.build()
    reg = build_registry(PluginContext(ctx.config, ctx.paths, EventBus()))
    with reg._operation("install", "sim_display"):
        with pytest.raises(OpendjError, match="Another operation"):
            reg.check_device()
    assert not reg.busy


def test_spec_packages_the_web_app_only_when_it_was_built():
    spec = (Path(__file__).resolve().parents[1] / "packaging" / "rotorlink.spec").read_text(encoding="utf-8")
    assert '"opendj/assets/web"' in spec and '(WEB_APP / "index.html").is_file()' in spec
    assert "assets/goggles" not in spec and "assets/boot" not in spec
    ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "/opendj/assets/web/" in ignore.splitlines()


def test_spec_and_fetcher_agree_on_the_tools_layout():
    here = os.path.join(os.path.dirname(__file__), "..", "packaging")
    spec = open(os.path.join(here, "rotorlink.spec"), encoding="utf-8").read()
    fetch = open(os.path.join(here, "fetch_tools.py"), encoding="utf-8").read()
    assert 'f"tools/{name}"' in spec and "tools/<name>/" in bundled.__doc__
    assert 'out / "adb"' in fetch and 'out / "ffmpeg"' in fetch


def test_fetch_tools_verifies_sha256_digests():
    import hashlib
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "packaging" / "fetch_tools.py"
    spec = importlib.util.spec_from_file_location("fetch_tools", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    payload = b"trusted-archive-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    mod.verify_digest(payload, digest, "test")
    with pytest.raises(SystemExit, match="SHA-256 mismatch"):
        mod.verify_digest(payload, "0" * 64, "test")


def test_setup_logging_rotates_log_files(tmp_path):
    from opendj.core.events import EventBus
    from opendj.core.logging_setup import setup_logging

    bus = EventBus()
    handle = setup_logging(bus, log_dir=tmp_path, bridge_stdlib=False)
    try:
        bus.log("hello rotation")
        assert handle.log_path is not None and "hello rotation" in handle.log_path.read_text(encoding="utf-8")
    finally:
        handle.close()


# --------------------------------------------------------------------------- #
# the Windows installer and icon
# --------------------------------------------------------------------------- #
WINDOWS = Path(__file__).resolve().parents[1] / "packaging" / "windows"


def test_the_windows_icon_has_every_size_windows_asks_for():
    import struct

    data = (WINDOWS / "rotorlink.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    sizes = set()
    for i in range(count):
        w, h, _c, _r, _planes, bpp, size, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        assert bpp == 32 and offset + size <= len(data)
        sizes.add(w or 256)
    assert {16, 24, 32, 48, 256} <= sizes


def test_installer_spec_and_workflow_agree():
    """The installer wraps what PyInstaller builds, and CI uploads what it writes."""
    iss = (WINDOWS / "rotorlink.iss").read_text(encoding="utf-8")
    spec = (WINDOWS.parent / "rotorlink.spec").read_text(encoding="utf-8")
    workflow = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "build.yml").read_text(
        encoding="utf-8")
    assert all(ord(c) < 128 for c in iss), "ISCC reads a file without a BOM as ANSI: keep it ASCII"

    assert 'name="ROTORLINK"' in spec and '#define AppExe "ROTORLINK.exe"' in iss
    assert 'SPEC_DIR / "windows" / "rotorlink.ico"' in spec and "SetupIconFile=rotorlink.ico" in iss
    assert '#define AppSourceDir "..\\..\\dist\\ROTORLINK"' in iss
    # adb lives where the spec puts it, so setup can stop its server before replacing files
    assert 'f"tools/{name}"' in spec and '#define AdbExe "_internal\\tools\\adb\\adb.exe"' in iss
    assert "PrivilegesRequired=lowest" in iss                     # no administrator rights

    assert "OutputBaseFilename=ROTORLINK-Setup-windows-x64" in iss
    assert "packaging\\windows\\rotorlink.iss" in workflow
    assert "companion/installer/ROTORLINK-Setup-windows-x64.exe" in workflow
    assert "out/*.exe" in workflow                                # attached to releases
    assert "/DAppSourceDir=" in workflow and "/DOutputDir=$PWD\\installer" in workflow


def _ico_sizes(data: bytes):
    import struct
    count = struct.unpack_from("<H", data, 4)[0]
    return [struct.unpack_from("<B", data, 6 + 16 * i)[0] or 256 for i in range(count)]


def test_icon_tool_writes_the_committed_icons_sizes():
    """tools/make_app_icon.py draws the window's icon into the .ico. Needs PySide6."""
    pytest.importorskip("PySide6.QtGui", exc_type=ImportError)
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "tools" / "make_app_icon.py"
    spec = importlib.util.spec_from_file_location("make_app_icon", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    built = mod.build_ico()
    assert _ico_sizes(built) == _ico_sizes((WINDOWS / "rotorlink.ico").read_bytes()) == list(mod.SIZES)

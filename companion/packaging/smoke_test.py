"""Check a freshly built app before it is published (run by CI after PyInstaller).

    python packaging/smoke_test.py [dist-dir]

It runs the *built* program, not the source:

1. ``doctor --strict``: adb, FFmpeg, the ROTORLINK web app's build, USB and the
   GUI are all present, and adb and FFmpeg are the copies inside the app;
2. ``stream --test``: a real encode with the bundled FFmpeg over the loopback;
3. ``check`` with no goggles attached: a clean error, never a traceback;
4. the window opens and closes (offscreen) through the console program, then
   through the windowed one.

Failures are printed and also written as ``::error`` lines, which GitHub Actions
shows on the run's summary page.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"

# The built app (and the adb/FFmpeg it drives) can emit bytes this console's code
# page cannot encode; on Windows that default is cp1252, which raised
# UnicodeEncodeError the moment we printed a captured U+FFFD. Make our OWN stdout/
# stderr UTF-8 and lossy so a smoke check can always print what it saw. (We set
# PYTHONIOENCODING for the child processes separately, in main().)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def programs(dist: Path):
    """(console program, windowed program, the folder the app lives in)."""
    if MAC:
        exe = dist / "ROTORLINK.app" / "Contents" / "MacOS" / "ROTORLINK"
        return exe, exe, dist / "ROTORLINK.app"
    suffix = ".exe" if WIN else ""
    root = dist / "ROTORLINK"
    return root / f"rotorlink-cli{suffix}", root / f"ROTORLINK{suffix}", root


def annotate(title: str, text: str) -> None:
    tail = text.strip().splitlines()[-25:]
    body = "%0A".join(ln.replace("%", "%25").replace("\r", "") for ln in tail)
    print(f"::error title={title}::{body}", flush=True)


def run(args, env, timeout=120):
    try:
        p = subprocess.run([str(a) for a in args], capture_output=True, text=True, env=env,
                           timeout=timeout, encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"") + (exc.stderr or b"")
        out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
        return None, out + f"\n(timed out after {timeout} s)"


def main(argv=None) -> int:
    dist = Path((argv or sys.argv[1:] or [str(HERE.parent / "dist")])[0]).resolve()
    cli, gui, app_dir = programs(dist)
    for p in (cli, gui):
        if not p.is_file():
            annotate("smoke: missing program", f"{p} was not built")
            return 1

    home = Path(tempfile.mkdtemp(prefix="rotorlink-smoke-"))
    env = dict(os.environ, ROTORLINK_HOME=str(home), QT_QPA_PLATFORM="offscreen",
               PYTHONIOENCODING="utf-8")
    for var in ("ROTORLINK_ADB", "ROTORLINK_FFMPEG", "OPENDJ_ADB", "OPENDJ_FFMPEG"):
        env.pop(var, None)

    failures = 0

    def check(title, ok, output):
        nonlocal failures
        print(f"--- {title}: {'ok' if ok else 'FAILED'}\n{output.rstrip()}\n", flush=True)
        if not ok:
            failures += 1
            annotate(f"smoke: {title}", output)

    code, out = run([cli, "doctor", "--strict"], env)
    bundled = [ln for ln in out.splitlines() if ln.strip().startswith("ok")
               and ln.split()[1:2] in (["adb"], ["FFmpeg"]) and str(app_dir) in ln]
    check("doctor (bundled adb + FFmpeg, web app, USB, GUI)", code == 0 and len(bundled) == 2, out)

    code, out = run([cli, "stream", "--test", "--seconds", "2"], env, timeout=180)
    check("stream self-test with the bundled FFmpeg", code == 0 and "PASS" in out, out)

    code, out = run([cli, "check"], env)
    check("check without goggles fails cleanly", code == 1 and "ERROR:" in out
          and "Traceback" not in out, out)

    smoke_env = dict(env, ROTORLINK_SMOKE_TEST="3")
    code, out = run([cli, "gui"], smoke_env, timeout=90)
    check("window opens (console program)", code == 0 and "Traceback" not in out, out)
    if gui != cli:
        code, out = run([gui], smoke_env, timeout=90)
        check("window opens (windowed program)", code == 0, out or "(no output)")

    adb = app_dir / ("Contents/Frameworks" if MAC else "_internal") / "tools" / "adb" / \
        ("adb.exe" if WIN else "adb")
    if adb.is_file():
        run([adb, "kill-server"], env, timeout=30)    # don't leave the daemon running

    print("SMOKE TEST", "PASSED" if not failures else f"FAILED ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

"""Fetch the adb and FFmpeg that the packaged app ships, for the build machine's OS.

    python packaging/fetch_tools.py              # download into packaging/tools/
    python packaging/fetch_tools.py --local      # copy the adb/ffmpeg on PATH instead

Layout written (what ``opendj.core.bundled`` and ``opendj.spec`` expect)::

    tools/adb/adb[.exe] (+ AdbWinApi.dll, AdbWinUsbApi.dll on Windows), NOTICE.txt
    tools/ffmpeg/ffmpeg[.exe], LICENSE.txt
    tools/SOURCES.txt         where each file came from, with its SHA-256

Every remote archive is pinned to an immutable versioned URL and verified by
SHA-256 *before* extraction or execution. Zip members are read by name and
written out by this script; nothing in an archive chooses where a file lands.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Tuple

HERE = Path(__file__).resolve().parent
UA = "opendj-build"

# Pinned Android SDK Platform-Tools r37.0.3 (Apache-2.0).
ADB_ARCHIVES: Dict[str, Tuple[str, str]] = {
    "windows": (
        "https://dl.google.com/android/repository/platform-tools_r37.0.3-win.zip",
        "89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d",
    ),
    "darwin": (
        "https://dl.google.com/android/repository/platform-tools_r37.0.3-darwin.zip",
        "df21339b9371fef9b19264404338dc686f59a88a1dce634b963da344909001d6",
    ),
    "linux": (
        "https://dl.google.com/android/repository/platform-tools_r37.0.3-linux.zip",
        "214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1",
    ),
}

# Pinned BtbN end-of-month release-branch Windows x64 GPL static build (retained 2 years).
FFMPEG_WINDOWS_ARCHIVE: Tuple[str, str] = (
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/"
    "autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-win64-gpl-8.1.zip",
    "69f58130894c67902d03a475cc3faec8ed621118f803b32a954d430035762264",
)

# Pinned macOS arm64 static FFmpeg 6.1.1 release (eugeneware/ffmpeg-static b6.1.1).
FFMPEG_MACOS_GZ: Tuple[str, str, str] = (
    "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffmpeg-darwin-arm64.gz",
    "8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa",  # .gz sha256
    "a90e3db6a3fd35f6074b013f948b1aa45b31c6375489d39e572bea3f18336584",  # decompressed sha256
)
FFMPEG_MACOS_LICENSE: Tuple[str, str] = (
    "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/darwin-arm64.LICENSE",
    "cb48bf09a11f5fb576cddb0431c8f5ed0a60157a9ec942adffc13907cbe083f2",
)


def log(msg: str) -> None:
    print(f"[fetch-tools] {msg}", flush=True)


def fail(msg: str) -> "SystemExit":
    # The ::error line makes GitHub Actions show the reason on the run's summary.
    print(f"::error title=fetch_tools::{msg}", flush=True)
    return SystemExit(f"fetch_tools: {msg}")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def verify_digest(data: bytes, expected_sha256: str, label: str) -> None:
    got = sha256_bytes(data)
    want = expected_sha256.strip().lower()
    if got != want:
        raise fail(f"SHA-256 mismatch for {label}: got {got}, expected {want}")


def download_verified(url: str, expected_sha256: str, token: str = "") -> bytes:
    if not url.startswith("https://"):
        raise fail(f"refusing non-HTTPS download URL: {url}")
    headers = {"User-Agent": UA}
    if token and ("github.com" in url or "api.github.com" in url):
        headers["Authorization"] = f"Bearer {token}"
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=180) as r:
                data = r.read()
            verify_digest(data, expected_sha256, url)
            log(f"downloaded and verified {len(data) // 1024} KB from {url}")
            return data
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - retried, then reported
            last = exc
            time.sleep(2 ** attempt)
    raise fail(f"could not download {url}: {last}")


def extract(zdata: bytes, wanted: dict, dest: Path) -> None:
    """Write zip members to ``dest``. ``wanted`` maps a regex (matched against the
    member's full path) to the file name to write; every regex must match once."""
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(zdata)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        for pattern, out_name in wanted.items():
            hits = [n for n in names if re.fullmatch(pattern, n)]
            if len(hits) != 1:
                raise fail(f"expected one archive member matching {pattern!r}, found {hits[:5]}")
            target = dest / out_name
            target.write_bytes(z.read(hits[0]))
            make_executable(target)


def make_executable(p: Path) -> None:
    if p.suffix.lower() in ("", ".exe"):
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# -- adb ---------------------------------------------------------------------- #
def fetch_adb(os_name: str, dest: Path) -> str:
    if os_name not in ADB_ARCHIVES:
        raise fail(f"unsupported OS for adb archive: {os_name}")
    url, want_sha = ADB_ARCHIVES[os_name]
    data = download_verified(url, want_sha)
    if os_name == "windows":
        wanted = {r"platform-tools/adb\.exe": "adb.exe",
                  r"platform-tools/AdbWinApi\.dll": "AdbWinApi.dll",
                  r"platform-tools/AdbWinUsbApi\.dll": "AdbWinUsbApi.dll",
                  r"platform-tools/NOTICE\.txt": "NOTICE.txt"}
    else:
        wanted = {r"platform-tools/adb": "adb", r"platform-tools/NOTICE\.txt": "NOTICE.txt"}
    extract(data, wanted, dest)
    return f"{url} (sha256={want_sha})"


# -- FFmpeg ------------------------------------------------------------------- #
def fetch_ffmpeg_windows(dest: Path, token: str) -> str:
    """Pinned release-branch win64 GPL static build from FFmpeg-Builds."""
    url, want_sha = FFMPEG_WINDOWS_ARCHIVE
    data = download_verified(url, want_sha, token)
    extract(data, {r"[^/]+/bin/ffmpeg\.exe": "ffmpeg.exe",
                   r"[^/]+/LICENSE\.txt": "LICENSE.txt"}, dest)
    return f"{url} (sha256={want_sha})"


def fetch_ffmpeg_macos(dest: Path, token: str = "") -> str:
    url, want_gz_sha, want_bin_sha = FFMPEG_MACOS_GZ
    lic_url, want_lic_sha = FFMPEG_MACOS_LICENSE
    gz_data = download_verified(url, want_gz_sha, token)
    raw = gzip.decompress(gz_data)
    verify_digest(raw, want_bin_sha, f"{url} (decompressed)")
    lic_data = download_verified(lic_url, want_lic_sha, token)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / "ffmpeg"
    target.write_bytes(raw)
    make_executable(target)
    (dest / "LICENSE.txt").write_bytes(lic_data)
    return f"{url} (sha256={want_gz_sha})"


# -- local copies (builds where the download hosts are not reachable) --------- #
def copy_local(name: str, dest: Path) -> str:
    src = shutil.which(name)
    if not src:
        raise fail(f"--local: no {name} on PATH")
    real = Path(os.path.realpath(src))
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / (name + (".exe" if sys.platform == "win32" else ""))
    shutil.copy2(real, target)
    make_executable(target)
    return f"local copy of {real}"


def adhoc_sign(p: Path) -> None:
    """macOS on Apple Silicon only runs signed code; ad-hoc sign anything that is not."""
    if sys.platform != "darwin":
        return
    if subprocess.run(["codesign", "-v", str(p)], capture_output=True).returncode != 0:
        subprocess.run(["codesign", "--force", "-s", "-", str(p)], check=True)
        log(f"ad-hoc signed {p.name}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=HERE / "tools")
    ap.add_argument("--local", action="store_true", help="copy adb/ffmpeg from PATH instead")
    args = ap.parse_args(argv)

    out: Path = args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    token = os.environ.get("GITHUB_TOKEN", "")

    if args.local:
        sources = {"adb": copy_local("adb", out / "adb"), "ffmpeg": copy_local("ffmpeg", out / "ffmpeg")}
    elif sys.platform == "win32":
        sources = {"adb": fetch_adb("windows", out / "adb"),
                   "ffmpeg": fetch_ffmpeg_windows(out / "ffmpeg", token)}
    elif sys.platform == "darwin":
        if platform.machine() != "arm64":
            raise fail("the macOS build targets Apple Silicon (arm64)")
        sources = {"adb": fetch_adb("darwin", out / "adb"),
                   "ffmpeg": fetch_ffmpeg_macos(out / "ffmpeg", token)}
    else:
        sources = {"adb": fetch_adb("linux", out / "adb"), "ffmpeg": copy_local("ffmpeg", out / "ffmpeg")}

    for name in ("adb", "ffmpeg"):
        exe = out / name / (name + (".exe" if sys.platform == "win32" else ""))
        if not exe.is_file():
            raise fail(f"{exe} is missing after fetching")
        adhoc_sign(exe)

    lines = ["Programs bundled with this build of the OPENDJ Companion.", ""]
    for name, src in sources.items():
        lines.append(f"{name}: {src}")
        for f in sorted((out / name).iterdir()):
            lines.append(f"  {f.name}  sha256={sha256(f)}")
    lines += ["", "adb: Android SDK Platform-Tools, Apache License 2.0 (adb/NOTICE.txt).",
              "FFmpeg: GPL build; see ffmpeg/LICENSE.txt. Source: https://ffmpeg.org/"]
    (out / "SOURCES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("wrote " + str(out / "SOURCES.txt"))
    print((out / "SOURCES.txt").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the ROTORLINK Companion apps.

    python packaging/fetch_tools.py                       # adb + FFmpeg for this OS
    pyinstaller packaging/rotorlink.spec --noconfirm      # -> dist/

Output (a folder build, not one file: it starts faster, and Qt's libraries stay
separate files as its LGPL licence expects):

- Windows: ``dist/ROTORLINK/ROTORLINK.exe`` (the window) and ``rotorlink-cli.exe`` (the
  same program with a console, for ``doctor``, ``check`` and the other commands).
- macOS:   ``dist/ROTORLINK.app``. Commands: ``ROTORLINK.app/Contents/MacOS/ROTORLINK check``.
- Linux:   ``dist/ROTORLINK/`` like Windows (used to test this recipe).

On Windows both programs carry ROTORLINK's icon (``windows/rotorlink.ico``, written by
``tools/make_app_icon.py``) and its name and version in Properties > Details.
``windows/rotorlink.iss`` then wraps ``dist/ROTORLINK`` in a one-file installer,
``ROTORLINK-Setup-windows-x64.exe`` (see that file).

adb and FFmpeg from ``packaging/tools`` (or ``$OPENDJ_TOOLS_DIR``) go into
``tools/<name>/``, where :mod:`opendj.core.bundled` finds them. Set
``OPENDJ_REQUIRE_TOOLS=1`` to fail the build when they are missing.
"""
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs

SPEC_DIR = Path(SPECPATH)                       # noqa: F821 - provided by PyInstaller
ROOT = SPEC_DIR.parent                          # companion/
REPO = ROOT.parent
TOOLS = Path(os.environ.get("OPENDJ_TOOLS_DIR") or SPEC_DIR / "tools")
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"',
                    (ROOT / "opendj" / "version.py").read_text(encoding="utf-8")).group(1)


def tool_files():
    """adb and FFmpeg: programs and libraries as binaries (so macOS signs them),
    licence texts as data, all under tools/<name>/."""
    binaries, datas, found = [], [], set()
    for name in ("adb", "ffmpeg"):
        d = TOOLS / name
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if not f.is_file():
                continue
            is_code = f.suffix.lower() in (".exe", ".dll") or (not f.suffix and os.access(f, os.X_OK))
            (binaries if is_code else datas).append((str(f), f"tools/{name}"))
            if f.stem == name:
                found.add(name)
    if (TOOLS / "SOURCES.txt").is_file():
        datas.append((str(TOOLS / "SOURCES.txt"), "tools"))
    missing = {"adb", "ffmpeg"} - found
    if missing:
        msg = f"bundled tools missing from {TOOLS}: {', '.join(sorted(missing))}"
        if os.environ.get("OPENDJ_REQUIRE_TOOLS"):
            raise SystemExit(msg + " (run packaging/fetch_tools.py)")
        print("WARNING:", msg, "- the app will look for them on the user's system")
    return binaries, datas


tool_binaries, tool_datas = tool_files()


def windows_version_info():
    """Name, version and licence for Properties > Details of the Windows programs."""
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )
    nums = tuple(([int(n) for n in re.findall(r"\d+", VERSION)] + [0, 0, 0, 0])[:4])
    strings = [StringStruct(k, v) for k, v in (
        ("CompanyName", "Hammerdinnii"),
        ("FileDescription", "ROTORLINK Companion"),
        ("FileVersion", VERSION),
        ("InternalName", "ROTORLINK"),
        ("LegalCopyright", "Free software, AGPL-3.0-or-later"),
        ("OriginalFilename", "ROTORLINK.exe"),
        ("ProductName", "ROTORLINK Companion"),
        ("ProductVersion", VERSION),
    )]
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums, mask=0x3F, flags=0x0, OS=0x40004,
                          fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[StringFileInfo([StringTable("040904B0", strings)]),
              VarFileInfo([VarStruct("Translation", [1033, 1200])])],
    )


ICON = SPEC_DIR / "windows" / "rotorlink.ico"
win_extras = {"icon": str(ICON), "version": windows_version_info()} if WIN else {}

# The ROTORLINK web app (built with --base=/ROTORLINK); CI copies it here before this
# spec runs. A local build without it still works: 'rotorlink app' then says how to build it.
WEB_APP = ROOT / "opendj" / "assets" / "web"

datas = [
    (str(ROOT / "opendj" / "dashboard" / "web"), "opendj/dashboard/web"),
    *([(str(WEB_APP), "opendj/assets/web")] if (WEB_APP / "index.html").is_file() else []),
    *[(str(REPO / f), "licenses") for f in ("LICENSE", "NOTICE", "THIRD_PARTY.md")
      if (REPO / f).is_file()],
    *tool_datas,
]
binaries = [*collect_dynamic_libs("libusb_package"), *tool_binaries]

a = Analysis(                                   # noqa: F821
    [str(SPEC_DIR / "launch.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["usb.backend.libusb1", "usb.backend.libusb0", "usb.backend.openusb",
                   "opendj.gui.app"],
    excludes=["tkinter", "pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia"],
    noarchive=False,
)
pyz = PYZ(a.pure)                               # noqa: F821

gui = EXE(                                      # noqa: F821
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ROTORLINK",
    console=False,                              # the window; no console on Windows
    upx=False,
    argv_emulation=False,
    codesign_identity=None,                     # macOS: ad-hoc
    **win_extras,
)
programs = [gui]
if not MAC:
    programs.append(EXE(                        # noqa: F821
        pyz, a.scripts, [],
        exclude_binaries=True,
        name="rotorlink-cli",
        console=True,
        upx=False,
        **win_extras,
    ))

coll = COLLECT(                                 # noqa: F821
    *programs, a.binaries, a.datas,
    strip=False, upx=False,
    name="ROTORLINK",
)

if MAC:
    app = BUNDLE(                               # noqa: F821
        coll,
        name="ROTORLINK.app",
        bundle_identifier="org.rotorlink.companion",
        version=VERSION,
        info_plist={
            "CFBundleName": "ROTORLINK",
            "CFBundleDisplayName": "ROTORLINK Companion",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )

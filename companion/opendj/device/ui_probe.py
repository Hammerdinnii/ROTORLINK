"""Copy what is needed to map DJI's own menu classes off the goggles, reading only.

ROTORLINK 0.4's native menu rows were built from DJI's own Embedded Wizard classes
inside ``dji_glasses`` (``goggles/src/ew_oem_menu.h`` in the v0.4.x tags). Which classes exist, how
they are laid out and which key code the 5D joystick sends can only be read
from the program files of the firmware that is on the goggles. This module
collects them into one folder and one ``.zip`` on the PC:

- the ``dji_glasses`` program and the libraries it has loaded that belong to
  DJI's UI (``libew_gls.so`` and its relatives), each checked against the
  size and SHA-256 the goggles report;
- the list of every library the UI has loaded (so a missing one can be asked
  for by name: ``--lib``);
- the model, firmware and kernel version (no serial number);
- which input device carries which keys (``getevent -pl``);
- the end of ROTORLINK's own log.

The collection writes, starts, stops and changes nothing on the goggles: the
commands used are ``getprop``, ``uname``, ``pidof``, ``readlink``, ``cat``,
``stat``, ``wc``, ``sha256sum``, ``find``, ``getevent -pl`` and ``tail``, and a
test pins that. Like every command that talks to the goggles it needs their
developer mode (adb); the caller switches that on first when it is off, exactly
as an install does.

The files are DJI's. They are for mapping the UI on the owner's own goggles;
they must not be published or committed to the repository.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from ..core.errors import OpendjError
from ..version import __version__
from . import firmware as fw_mod
from . import profiles
from .adb import Adb

Log = Callable[[str], None]

UI_PROCESS = "dji_glasses"
#: Always wanted, wherever the firmware keeps it.
CORE_LIBS = ("libew_gls.so",)
#: Libraries of DJI's UI, by name: Embedded Wizard, the glasses app, display, input, fonts.
RELATED_RE = re.compile(r"ew|gls|glass|dji|duss|disp|menu|gui|font|input|key", re.IGNORECASE)
#: ROTORLINK's own files (already in the repository) are listed but not copied.
OWN_RE = re.compile(r"/(rotorlink|natartos|opendj)[^/]*/|/data/local/tmp/"
                    r"|/(rotorlink|natartos|opendj|hook_|mod_)[^/]*$", re.IGNORECASE)
#: Only paths made of these characters are put into a shell command.
SAFE_PATH_RE = re.compile(r"^/[A-Za-z0-9_./+@-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

MAX_FILE_BYTES = 96 * 1024 * 1024
MAX_TOTAL_BYTES = 400 * 1024 * 1024
#: Identity without anything personal: no serial number, no MAC address.
PROPS = ("ro.product.device", "ro.product.model", "ro.dji.build.version", "ro.build.version.release",
         "ro.build.version.sdk", "ro.build.fingerprint", "ro.boot.hw_version", "ro.product.cpu.abi")
LOG_REMOTE = "/data/local/tmp/rotorlink.log"

README = """ROTORLINK UI probe
==================

What this is
  A copy of the DJI goggles' own UI program files, taken with
  `rotorlink dji-ui probe`, plus a few facts about the firmware. It is used to
  map DJI's menu classes so ROTORLINK's menu can be built from them.

What to do with it
  Upload the .zip next to this folder to whoever is doing the mapping.

Keep it private
  The files under files/ are DJI's. Do not publish them and do not commit
  them to the ROTORLINK repository.

Making this copy wrote nothing to the goggles and changed no setting on them.
"""


class UiProbeError(OpendjError):
    """The UI files could not be collected."""
    default_hint = "Nothing was written to the goggles."


@dataclass
class PulledFile:
    remote: str
    local: str                  # path inside the probe folder
    size: int
    sha256: str
    verified: bool              # size and SHA-256 match what the goggles report


@dataclass
class UiProbeReport:
    product: str = ""
    firmware: str = ""
    kernel: str = ""
    ui_pid: str = ""
    ui_exe: str = ""
    files: List[PulledFile] = field(default_factory=list)
    skipped: List[dict] = field(default_factory=list)       # {"remote", "reason"}
    loaded_libs: List[str] = field(default_factory=list)    # everything the UI has mapped
    own_hooks: List[str] = field(default_factory=list)      # ROTORLINK's files among them
    notes: List[str] = field(default_factory=list)
    out_dir: str = ""
    archive: str = ""

    def has(self, basename: str) -> bool:
        return any(f.remote.rsplit("/", 1)[-1] == basename for f in self.files)

    @property
    def ok(self) -> bool:
        """The two files the mapping cannot start without are here and intact."""
        exe = self.ui_exe.rsplit("/", 1)[-1] or UI_PROCESS
        need = [f for f in self.files if f.remote.rsplit("/", 1)[-1] in (exe,) + CORE_LIBS]
        return self.has(exe) and all(self.has(n) for n in CORE_LIBS) and all(f.verified for f in need)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = self.ok
        return d


def _safe(path: str) -> bool:
    return bool(SAFE_PATH_RE.match(path)) and ".." not in path.split("/")


def parse_maps(text: str) -> List[str]:
    """The files a process has mapped, in first-seen order (``/proc/<pid>/maps``)."""
    seen, out = set(), []
    for line in text.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        path = parts[5].strip()
        if path.endswith(" (deleted)"):
            path = path[: -len(" (deleted)")]
        if path.startswith("/") and path not in seen:
            seen.add(path)
            out.append(path)
    return out


def _is_lib(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".so") or ".so." in name


def choose_files(exe: str, mapped: Iterable[str], all_libs: bool = False,
                 extra: Iterable[str] = ()) -> List[str]:
    """Which remote files to copy: the program, DJI's UI libraries, and any asked for by name."""
    wanted = {n.strip() for n in extra if n and n.strip()}
    out: List[str] = []
    if exe:
        out.append(exe)
    for path in mapped:
        if path == exe or path in out or not _is_lib(path) or OWN_RE.search(path):
            continue
        name = path.rsplit("/", 1)[-1]
        if all_libs or name in CORE_LIBS or name in wanted or path in wanted or RELATED_RE.search(name):
            out.append(path)
    return out


def _first_token(text: str) -> str:
    parts = text.split()
    return parts[0] if parts else ""


def _remote_size(adb: Adb, path: str) -> int:
    tok = _first_token(adb.shell(f"stat -c %s {path} 2>/dev/null || wc -c < {path} 2>/dev/null"))
    return int(tok) if tok.isdigit() else -1


def _remote_sha(adb: Adb, path: str) -> str:
    tok = _first_token(adb.shell(
        f"sha256sum {path} 2>/dev/null || busybox sha256sum {path} 2>/dev/null", timeout=180)).lower()
    return tok if SHA_RE.match(tok) else ""


def _pull(adb: Adb, remote: str, root: Path, rep: UiProbeReport, budget: List[int], log: Log) -> None:
    if not _safe(remote):
        rep.skipped.append({"remote": remote,
                            "reason": "path has characters this tool will not pass to a shell"})
        return
    size = _remote_size(adb, remote)
    if size <= 0:
        rep.skipped.append({"remote": remote, "reason": "not readable over adb"})
        return
    if size > MAX_FILE_BYTES:
        rep.skipped.append({"remote": remote,
                            "reason": f"larger than {MAX_FILE_BYTES >> 20} MB ({size} bytes)"})
        return
    if size > budget[0]:
        rep.skipped.append({"remote": remote, "reason": "total size limit reached (ask for it with --lib)"})
        return
    want_sha = _remote_sha(adb, remote)
    data = b""
    for _attempt in (1, 2):                       # one retry for a read cut short on USB
        data = adb.exec_out(f"cat {remote}", timeout=600)
        if len(data) == size and (not want_sha or hashlib.sha256(data).hexdigest() == want_sha):
            break
    got_sha = hashlib.sha256(data).hexdigest()
    if len(data) != size:
        rep.skipped.append({"remote": remote, "reason": f"short read ({len(data)} of {size} bytes)"})
        return
    if want_sha and got_sha != want_sha:
        rep.skipped.append({"remote": remote, "reason": "checksum differs from the goggles' own"})
        return
    local = Path("files") / remote.lstrip("/")
    dest = root / local
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    budget[0] -= size
    rep.files.append(PulledFile(remote=remote, local=local.as_posix(), size=size, sha256=got_sha,
                                verified=bool(want_sha)))
    log(f"  copied {remote}  ({size} bytes{'' if want_sha else ', size checked only'})")


def _find_fallback(adb: Adb) -> List[str]:
    """Where the firmware keeps the UI files when the running UI cannot be asked."""
    names = " -o ".join(f"-name {n}" for n in (UI_PROCESS,) + CORE_LIBS)
    out = adb.shell(f"find /system /vendor \\( {names} \\) -type f 2>/dev/null", timeout=120)
    return [p.strip() for p in out.splitlines() if p.strip().startswith("/")]


def default_out_dir(base: Path, firmware: str, now: Optional[float] = None) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    fw = re.sub(r"[^0-9A-Za-z.]+", "_", firmware or "unknown")
    return Path(base) / f"rotorlink-ui-probe-{fw}-{stamp}"


def collect_ui_files(adb: Adb, out_dir: Optional[Path] = None, *, all_libs: bool = False,
                     libs: Iterable[str] = (), keymap_file: Optional[Path] = None,
                     log: Log = print, now: Optional[float] = None) -> UiProbeReport:
    """Copy DJI's UI program files and a few facts about the firmware into ``out_dir`` (+ ``.zip``).

    Only reads from the goggles. Raises :class:`UiProbeError` when the connected device is not
    a supported headset; a file that cannot be read is listed under ``skipped`` instead.
    """
    rep = UiProbeReport()
    rep.product = adb.shell("getprop ro.product.device").strip()
    if not profiles.is_supported_product(rep.product):
        raise UiProbeError(
            f"The connected device reports '{rep.product or 'unknown'}', "
            "not a supported DJI Goggles 3 or N3.",
            hint="Nothing was read from it.")
    rep.firmware = fw_mod.detect(adb, product=rep.product).version or ""
    rep.kernel = adb.shell("uname -r").strip()

    root = Path(out_dir) if out_dir else default_out_dir(Path.cwd(), rep.firmware, now)
    if root.exists() and any(root.iterdir()):
        raise UiProbeError(f"The folder {root} already exists and is not empty.",
                           hint="Choose another with -o, or remove it first.")
    (root / "info").mkdir(parents=True, exist_ok=True)

    # -- what the running UI has loaded -------------------------------------
    rep.ui_pid = _first_token(adb.shell(
        f"pidof {UI_PROCESS} 2>/dev/null || busybox pidof {UI_PROCESS} 2>/dev/null"))
    mapped: List[str] = []
    if rep.ui_pid.isdigit():
        rep.ui_exe = adb.shell(f"readlink /proc/{rep.ui_pid}/exe 2>/dev/null").strip()
        mapped = parse_maps(adb.shell(f"cat /proc/{rep.ui_pid}/maps 2>/dev/null", timeout=120))
        if not mapped:
            rep.notes.append("The UI's list of loaded libraries could not be read over adb.")
    else:
        rep.ui_pid = ""
        rep.notes.append(f"{UI_PROCESS} is not running, so the files were searched for by name.")
    if not rep.ui_exe or not mapped:
        found = _find_fallback(adb)
        if not rep.ui_exe:
            rep.ui_exe = next((p for p in found if p.rsplit("/", 1)[-1] == UI_PROCESS), "")
        mapped = mapped + [p for p in found if p not in mapped and p != rep.ui_exe]
    rep.loaded_libs = [p for p in mapped if _is_lib(p)]
    rep.own_hooks = [p for p in rep.loaded_libs if OWN_RE.search(p)]

    # -- copy ----------------------------------------------------------------
    log(f"Copying DJI's UI files from {rep.product} (firmware {rep.firmware or 'unknown'}), read-only")
    budget = [MAX_TOTAL_BYTES]
    for remote in choose_files(rep.ui_exe, mapped, all_libs=all_libs, extra=libs):
        _pull(adb, remote, root, rep, budget, log)
    asked = {n.strip() for n in libs if n and n.strip()}
    have = {f.remote for f in rep.files} | {f.remote.rsplit("/", 1)[-1] for f in rep.files}
    for name in sorted(asked - have):
        if not any(s["remote"] == name or s["remote"].endswith("/" + name) for s in rep.skipped):
            rep.skipped.append({"remote": name, "reason": "the UI has no library of that name loaded"})

    # -- facts ---------------------------------------------------------------
    info = root / "info"
    have_props = dict(re.findall(r"^\s*\[([^\]]*)\]:\s*\[([^\]]*)\]", adb.shell("getprop 2>/dev/null"),
                                 flags=re.MULTILINE))
    props = [f"{k}={have_props.get(k, '').strip()}" for k in PROPS]
    (info / "firmware.txt").write_text("\n".join(props + [f"kernel={rep.kernel}"]) + "\n", encoding="utf-8")
    (info / "loaded_libs.txt").write_text("\n".join(rep.loaded_libs) + "\n", encoding="utf-8")
    (info / "input_devices.txt").write_text(
        adb.shell("getevent -pl 2>&1", timeout=30), encoding="utf-8")
    (info / "rotorlink_log_tail.txt").write_text(
        adb.shell(f"tail -n 300 {LOG_REMOTE} 2>/dev/null"), encoding="utf-8")
    if keymap_file and Path(keymap_file).is_file():
        shutil.copyfile(keymap_file, info / "buttons.json")
    else:
        rep.notes.append("No learned button map on this PC (run `rotorlink buttons --learn` to add one).")

    if not rep.ok:
        missing = [n for n in ((rep.ui_exe.rsplit("/", 1)[-1] or UI_PROCESS),) + CORE_LIBS if not rep.has(n)]
        if missing:
            rep.notes.append("Not copied: " + ", ".join(missing) + ". The mapping cannot start without them.")

    rep.out_dir = str(root)
    rep.archive = str(root.with_name(root.name + ".zip"))
    manifest = rep.as_dict()
    manifest.update(tool="rotorlink dji-ui probe", tool_version=__version__,
                    taken=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)))
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (root / "README.txt").write_text(README, encoding="utf-8")
    with zipfile.ZipFile(rep.archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            zf.write(path, (Path(root.name) / path.relative_to(root)).as_posix())
    return rep


def format_report(rep: UiProbeReport) -> str:
    lines = [
        f"goggles   {rep.product}  firmware {rep.firmware or 'unknown'}  kernel {rep.kernel or 'unknown'}",
        f"DJI UI    {rep.ui_exe or 'not found'}" + (f"  (pid {rep.ui_pid})" if rep.ui_pid else ""),
        f"loaded    {len(rep.loaded_libs)} libraries, {len(rep.own_hooks)} of them ROTORLINK's own",
        "",
        f"copied    {len(rep.files)} files, {sum(f.size for f in rep.files) / 1048576:.1f} MB",
    ]
    for f in rep.files:
        lines.append(f"  {f.remote}  {f.size} bytes" + ("" if f.verified else "  (size checked only)"))
    if rep.skipped:
        lines += ["", f"skipped   {len(rep.skipped)}"]
        lines += [f"  {s['remote']}: {s['reason']}" for s in rep.skipped]
    if rep.notes:
        lines += [""] + [f"note      {n}" for n in rep.notes]
    lines += [
        "",
        f"folder    {rep.out_dir}",
        f"archive   {rep.archive}",
        "",
        ("Complete: upload the archive for the menu mapping." if rep.ok else
         "Incomplete: the files needed for the menu mapping are missing (see above)."),
        "These are DJI's files. Keep the archive private: do not publish or commit it.",
        "Nothing was written to the goggles.",
    ]
    return "\n".join(lines)

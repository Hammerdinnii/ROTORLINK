"""An in-memory fake of :class:`opendj.device.adb.Adb` for tests.

It models just enough of DJI Goggles 3 to run the Companion's device code with no hardware:

- the ``e3t_zv902`` product gate and a firmware string in ``getprop``;
- the SELinux ``selinux_state`` word: reads reflect enforcing/permissive, the single-byte
  write flips it (the read-back matches), and host/core's devmem script does the same on a
  firmware whose address is known (:attr:`selinux_known`);
- kernel memory for the ``/dev/mem`` scanner (:meth:`set_memory`);
- ``rld`` on the goggles (:attr:`rld_installed`): ``status`` as rld.c's ``status_text`` prints it
  (or the JSON of 0.5.0 and older, :attr:`old_rld`) and ``log``;
- ``core.link``'s server (:meth:`connect_server`), which makes SELinux permissive or refuses, and
  answers the control protocol's requests (:attr:`requests` records them);
- files of the 0.4 runtime (:attr:`files`, :attr:`dirs`, :attr:`legacy_procs`): removal by
  name, ``rmdir`` of empty directories, and ``/vendor`` that may be written only while
  remounted read-write.

Every shell command is recorded in :attr:`cmds` for assertions.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from opendj.device.adb import ServerNotReady
from opendj.platform import link as l

ADDR = 0x17B6648                     # KNOWN_BUILDS["01.00.1400"]
ENFORCING_WORD = 0x01000100
PERMISSIVE_WORD = 0x01000000

RLD = "/vendor/rotorlink/current/bin/rld"
LINK = "/vendor/rotorlink/current/core/bin/rotorlink_link"


class FakeAdb:
    def __init__(self, serial: str = "FAKEZV902", product: str = "e3t_zv902",
                 fw: str = "01.00.1400", present: bool = True):
        self.adb = "fake-adb"
        self.serial = serial
        self.product = product
        self.fw = fw
        self.build = "10.00.67.17"       # ro.dji.build.version
        self.present = present
        self.enforcing = True
        self.selinux_known = True        # host/core's devmem script finds selinux_state
        self.files: Dict[str, str] = {}  # remote path -> sha256
        self.file_contents: Dict[str, bytes] = {}
        self.dirs: set = set()           # directories that exist (for rmdir / [ -d ])
        self.forwarded = set()
        self.forward_map = {}            # local port -> remote port
        self.vendor_rw = False
        self.remount_fails = False
        self.mounts: Optional[str] = None
        self.vendor_df: Optional[str] = None
        self.props = None                # extra getprop lines (None = just the firmware)
        self.iomem = ""                  # /proc/iomem text
        self.mem: Optional[Tuple[int, bytearray]] = None   # (base, bytes) behind /dev/mem
        self.kernel = "4.14.180-dji"
        self.legacy_procs: Dict[int, str] = {}   # pid -> command line of a 0.4 process
        self.old_ui = False              # dji_glasses runs the 0.4 loader
        self.ui_restarts = 0
        # rld
        self.rld_installed = False
        self.old_rld = False             # 0.5.0 or older: JSON answers, no control protocol 2
        self.rld_version = "0.5.0"
        self.mods: List[Tuple[str, str, str]] = [("core.display", "0.5.0", "core"),
                                                 ("pcdisplay", "1.0.0", "mod")]
        self.ram = False
        self.armed = False
        self.disabled = False
        self.session_running = False
        self.healthy = False
        self.ui_pid = 0
        self.start_fails = False         # the session ends before its health check
        self.last_crash: Optional[str] = None
        self.rld_config: Dict[str, Dict[str, str]] = {}
        self.rld_log: List[str] = ["2026-01-01T00:00:00 rld: boot start off"]
        self.requests: List[str] = []    # what the control link was asked, by name
        self.fail_request: Dict[str, str] = {}   # request name -> the error it answers with
        self.cmds: List[str] = []

    # -- helpers for tests ---------------------------------------------------
    def reboot(self) -> None:
        """Power-cycle: everything in RAM resets; files stay."""
        self.enforcing = True
        self.forwarded.clear()
        self.forward_map.clear()
        self.legacy_procs.clear()
        self.old_ui = False
        self.vendor_rw = False
        self.session_running = self.armed and not self.disabled and self.rld_installed
        self.healthy = self.session_running
        if self.session_running:
            self.enforcing = False
            self.ui_pid += 100

    def add_file(self, path: str, data: bytes = b"x") -> None:
        self.files[path] = hashlib.sha256(data).hexdigest()
        self.file_contents[path] = data
        parent = path.rsplit("/", 1)[0]
        while parent and parent not in ("/", "/vendor", "/data"):
            self.dirs.add(parent)
            parent = parent.rsplit("/", 1)[0]

    def set_memory(self, base: int, data: bytes, iomem: str = "") -> None:
        self.mem = (base, bytearray(data))
        self.iomem = iomem

    def _mem_range(self, addr: int, n: int):
        if self.mem is None:
            return None
        base, data = self.mem
        off = addr - base
        return (data, off) if 0 <= off and off + n <= len(data) else None

    # -- discovery ----------------------------------------------------------
    def start_server(self):
        return None

    def kill_server(self):
        return None

    def devices(self) -> List[Tuple[str, str]]:
        return [(self.serial, "device")] if self.present else []

    def product_of(self, serial: str) -> str:
        return self.product if serial == self.serial else ""

    def online(self) -> bool:
        return self.present

    def find_goggles(self, allowed_products=("e3t_zv902", "e3t_zv300")) -> str:
        if not self.present:
            from opendj.core.errors import DeviceNotFound
            raise DeviceNotFound("no device")
        if self.product not in allowed_products:
            from opendj.core.errors import UnsupportedModel
            raise UnsupportedModel("unsupported headset")
        return self.serial

    # -- file / port --------------------------------------------------------
    def push(self, local, remote: str) -> None:
        self.add_file(remote, Path(local).read_bytes())

    def forward(self, port: int, remote_port: Optional[int] = None) -> None:
        self.forwarded.add(port)
        self.forward_map[port] = port if remote_port is None else remote_port

    def remove_forward(self, port: int) -> None:
        self.forwarded.discard(port)
        self.forward_map.pop(port, None)

    # -- exec-out (the /dev/mem scan path; not used for known firmware) -----
    def exec_out(self, cmd: str, timeout: int = 120) -> bytes:
        self.cmds.append(cmd)
        m = re.search(r"dd if=/dev/mem bs=4096 skip=(\d+) count=(\d+)", cmd)
        if not m or self.mem is None:
            return b""
        base, data = self.mem
        start = int(m.group(1)) * 4096 - base
        end = start + int(m.group(2)) * 4096
        if start < 0:
            return b""
        return bytes(data[start:end])

    # -- rld ------------------------------------------------------------------
    def _session_info(self) -> Optional[str]:
        if not self.session_running:
            return None
        return (f"mode=start rld=4000 ui={self.ui_pid} started=1700000000000 "
                f"healthy={1 if self.healthy else 0} dir=/vendor/rotorlink/v{self.rld_version}")

    def rld_status(self) -> str:
        if self.old_rld:
            return json.dumps({
                "ok": True, "rld": self.rld_version, "installed": True, "version": self.rld_version,
                "mods": [{"id": i, "version": v, "kind": k} for i, v, k in self.mods],
                "ram": self.ram, "armed": self.armed, "disabled": self.disabled, "attempts": 0,
                "usb": {"enabled": False, "active": False}, "last_crash": self.last_crash,
                "session": {"running": self.session_running, "info": self._session_info()},
                "vendor_ro": True})

        def yn(x) -> str:
            return "yes" if x else "no"

        version_dir = f"v{self.rld_version}-0123456789ab"
        return "\n".join([
            f"rld: {self.rld_version}", "installed: yes", f"version: {self.rld_version}",
            f"dir: {version_dir}",
            "mods: " + ", ".join(f"{i} {v}" + (" (core)" if k == "core" else "") for i, v, k in self.mods),
            "other_versions: -", "tree: -", f"ram: {yn(self.ram)}", "boot_start_installed: yes",
            f"boot_trigger: {'not readable' if self.enforcing else yn(self.armed)}",
            f"armed: {yn(self.armed)}", f"disabled: {yn(self.disabled)}", "attempts: 0 of 2",
            "usb: off at boot start, not active now",
            f"build: {self.build}", f"build_installed: {self.build}",
            "last_boot: -", f"last_crash: {self.last_crash or '-'}", "battery: 80%, 31.5 C",
            f"session: start, rld 4000 ({self.rld_version}), ui {self.ui_pid}, "
            f"{'healthy' if self.healthy else 'not yet healthy'}, dir {version_dir}"
            if self.session_running else "session: -",
            f"health: ui {self.ui_pid}, 3 of 3 modules, 10 frames, 4 s"
            if self.session_running else "health: -",
            f"stock_ui: {'stopped' if self.session_running else 'running'}", "vendor_ro: yes",
            json.dumps({"ok": False, "error": "rotorlink on the goggles needs a newer web app"})])

    # -- core.link ------------------------------------------------------------
    def connect_server(self, cmd: str, ready: str, name: str, timeout: float = 15.0) -> "FakeServer":
        self.cmds.append(cmd)
        assert cmd == f"'{LINK}' --socket {name}" and ready == f"listening {name}"
        if self.enforcing and not self.selinux_known:
            raise ServerNotReady("the goggles' server ended before it was ready", "enforcing")
        self.enforcing = False
        return FakeServer(self)

    def handle_request(self, name: str, q: dict) -> Tuple[int, str, bytes]:
        """``(code, message, body)`` of the Response, as device/core/link answers."""
        self.requests.append(name)
        if name in self.fail_request:
            return 6, self.fail_request[name], b""
        if name == "stop":
            self.session_running = self.healthy = False
        elif name == "start":
            if self.session_running:
                return 5, "the mods are running already", b""
            if self.disabled:
                return 6, "the kill switch is on: no session starts (boot start on or off lifts it)", b""
            self._start_ui()
        elif name == "reload":
            if not self.session_running:
                return 4, "no session runs", b""
            self._start_ui()
        elif name == "boot":
            mode = l.get_int(q, 1)
            self.armed, self.disabled = mode == 1, mode == 3
            if mode == 3:
                self.session_running = self.healthy = False
        elif name in ("get_config", "set_config"):
            mod = l.get_str(q, 1)
            if not any(i == mod for i, _v, _k in self.mods):
                return 9, f"{mod} has no settings in the installed version", b""
            conf = self.rld_config.setdefault(mod, {})
            if name == "set_config":
                for x in q.get(2, []):
                    p = l.parse(x)
                    conf[l.get_str(p, 1)] = l.get_str(p, 2)
                return 0, "", l.f_bytes(7, l.f_varint(2, True), keep_empty=True)
            values = b"".join(l.f_bytes(2, l.f_str(1, k) + l.f_str(2, v)) for k, v in conf.items())
            return 0, "", l.f_bytes(6, l.f_bytes(1, l.f_str(1, mod) + values))
        return 0, "", b""

    def _start_ui(self) -> None:
        self.ui_pid = self.ui_pid + 1 if self.ui_pid else 2000
        self.session_running = self.healthy = not self.start_fails
        if self.start_fails:
            self.last_crash = "2026-01-01 crash loop; suspect=pcdisplay; signal 11"

    def _rld(self, args: List[str]) -> str:
        if not self.rld_installed:
            return ""
        if args[:2] == ["log", "-n"]:
            text = "\n".join(self.rld_log[-int(args[2]):])
            return json.dumps({"ok": True, "log": text}) if self.old_rld else text
        raise AssertionError(f"the Companion asks rld itself only for status and log, not {args}")

    # -- the shell dispatcher ---------------------------------------------------
    def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
        self.cmds.append(cmd)
        c = cmd

        # ---- rld ----
        if c.startswith(f"if [ -x '{RLD}' ]; then {RLD} status 2>&1; else echo RL_NO_RLD; fi"):
            return self.rld_status() + "\n" if self.rld_installed else "RL_NO_RLD\n"
        if c.startswith(f"if [ -x '{RLD}' ]; then {RLD} log ") and c.endswith(" 2>&1; fi"):
            return self._rld(shlex.split(c.split(f"then {RLD} ", 1)[1][:-len(" 2>&1; fi")])) + "\n"

        # ---- SELinux ----
        if c.startswith("for A in 0x17b6648 0x17e6888; do V=$(busybox devmem $A 32"):
            if self.selinux_known:
                self.enforcing = False
            return ""
        wm = re.search(r"busybox devmem 0x([0-9A-Fa-f]+)\s+(\d+)\s+0x([0-9A-Fa-f]+)", c)
        if wm:
            width, val = int(wm.group(2)), int(wm.group(3), 16)
            hit = self._mem_range(int(wm.group(1), 16), width // 8)
            if hit:
                data, off = hit
                data[off:off + width // 8] = val.to_bytes(width // 8, "little")
            if width == 8 and val == 0:
                self.enforcing = False
            elif (width == 8 and val == 1) or (width == 32 and val == ENFORCING_WORD):
                self.enforcing = True
            return ""
        if c == "getenforce 2>&1 || cat /sys/fs/selinux/enforce 2>&1":
            return "Enforcing\n" if self.enforcing else "Permissive\n"
        if "getenforce" in c or "/sys/fs/selinux/enforce" in c:
            return "Permissive\n0" if not self.enforcing else "Enforcing\n1"
        rm = re.search(r"busybox devmem 0x([0-9A-Fa-f]+)\s+(\d+)\s+2>/dev/null", c)
        if rm:
            width = int(rm.group(2))
            hit = self._mem_range(int(rm.group(1), 16), width // 8)
            if hit:
                data, off = hit
                return "0x%0*X" % (width // 4, int.from_bytes(data[off:off + width // 8], "little"))
            if width == 32:
                return "0x%08X" % (ENFORCING_WORD if self.enforcing else PERMISSIVE_WORD)
            if width == 8:
                return "0x01" if self.enforcing else "0x00"
            return ""

        # ---- the 0.4 runtime (platform/legacy.py) ----
        if c.startswith("for f in ") and "[ -e \"$f\" ]" in c:
            return self._legacy_scan(c)
        if "grep -ls" in c and "/proc/[0-9]*/cmdline" in c and "kill -9 $p" in c:
            self.legacy_procs.clear()
            out = ""
            if "rotorlink_loade[r].so" in c and self.old_ui:
                self.old_ui = False
                out = "restart\n"
            return out
        if c == "start dji_glasses 2>/dev/null; true":
            self.ui_restarts += 1
            return ""
        if c.startswith("rm -rf ") or c.startswith("rm -f ") or c.startswith("rmdir "):
            self._remove(c)
            return ""
        if c == "mount -o remount,rw /vendor 2>&1; echo rc=$?":
            if self.remount_fails or self.enforcing:
                return "mount: '/vendor' not user mountable in fstab\nrc=1\n"
            self.vendor_rw = True
            return "rc=0\n"
        if c.startswith("mount -o remount,ro /vendor"):
            self.vendor_rw = False
            return ""
        if c == "grep ' /vendor ' /proc/mounts":
            return f"/dev/block/dm-1 /vendor ext4 {'rw' if self.vendor_rw else 'ro'},seclabel,relatime 0 0\n"

        # ---- queries ----
        if "getprop ro.product.device" in c:
            return self.product
        if c == "getprop ro.dji.build.version":
            return self.build + "\n"
        if c.strip().startswith("uname -r"):
            return self.kernel
        if c.strip().startswith("getprop"):
            extra = self.props if self.props is not None else ""
            return f"[ro.fw.version]: [{self.fw}]\n[ro.build.type]: [user]\n{extra}"
        if "cat /proc/iomem" in c:
            return self.iomem
        if "cat /proc/mounts" in c:
            return self.mounts or ""
        if "sha256sum" in c:
            m = re.search(r"sha256sum (\S+)", c)
            path = m.group(1) if m else ""
            return f"{self.files[path]}  {path}" if path in self.files else ""
        if "df" in c and "/vendor" in c:
            if self.vendor_df is not None:
                return self.vendor_df
            return "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/x 200000 1000 190000 1% /vendor"
        if c.startswith("cat ") and c.split()[1] in self.file_contents:
            return self.file_contents[c.split()[1]].decode("utf-8", "replace")
        return ""

    # -- 0.4 runtime helpers ----------------------------------------------------
    def _exists(self, p: str) -> bool:
        return p in self.files or p in self.dirs

    def _legacy_scan(self, c: str) -> str:
        out = []
        for m in re.finditer(r"for f in (.*?); do \[ (-[ed]) \"\$f\" \] && echo \"(\w) \$f\"; done;", c):
            test, tag = m.group(2), m.group(3)
            for p in shlex.split(m.group(1)):
                if (p in self.dirs) if test == "-d" else self._exists(p):
                    out.append(f"{tag} {p}")
        if "grep -ls" in c:
            for pid, line in sorted(self.legacy_procs.items()):
                out.append(f"P {pid} {line.split()[-1].rsplit('/', 1)[-1]}")
        if "[ -d '/vendor/natartos' ] && echo N" in c and "/vendor/natartos" in self.dirs:
            out.append("N")
        return "\n".join(out) + ("\n" if out else "")

    def _remove(self, c: str) -> None:
        for part in c.split(";"):
            words = shlex.split(part.strip()) if part.strip() else []
            if not words or words[0] not in ("rm", "rmdir"):
                continue
            if words[0] == "rm":
                recursive = "-rf" in words[1:2]
                for p in (w for w in words[2:] if not w.startswith("2>")):
                    if p.startswith("/system"):
                        raise AssertionError(f"rm under /system: {c}")
                    if p.startswith("/vendor") and not self.vendor_rw:
                        continue
                    if recursive:
                        for f in [f for f in self.files if f == p or f.startswith(p + "/")]:
                            self.files.pop(f)
                            self.file_contents.pop(f, None)
                        self.dirs = {d for d in self.dirs if not (d == p or d.startswith(p + "/"))}
                    else:
                        self.files.pop(p, None)
                        self.file_contents.pop(p, None)
            else:
                for p in (w for w in words[1:] if not w.startswith("2>")):
                    if p.startswith("/vendor") and not self.vendor_rw:
                        continue
                    empty = not any(x.startswith(p + "/") for x in list(self.files) + list(self.dirs))
                    if empty:
                        self.dirs.discard(p)


class FakeServer:
    """The pipe to ``rotorlink_link --socket``: one Hello, then the requests of :class:`FakeAdb`."""

    NAMES = {l.R_GET_CONFIG: "get_config", l.R_SET_CONFIG: "set_config", l.R_RELOAD: "reload",
             l.R_START: "start", l.R_STOP: "stop", l.R_BOOT: "boot"}

    def __init__(self, goggles: FakeAdb, protocol: int = l.PROTOCOL):
        self.goggles, self.protocol = goggles, protocol
        self.frames = l.FrameReader()
        self.out = bytearray()
        self.closed = False

    def write(self, data: bytes, timeout_ms: int) -> None:
        for _channel, payload in self.frames.feed(data):
            top = l.parse(payload)
            if 1 in top:
                self.out += l.frame(l.f_bytes(1, l.f_varint(1, self.protocol)
                                              + l.f_str(2, self.goggles.rld_version)))
                continue
            q = l.get_msg(top, 2)
            field_no = next(k for k in q if k != 1)
            code, message, body = self.goggles.handle_request(self.NAMES[field_no], l.get_msg(q, field_no))
            rid = l.f_varint(1, l.get_int(q, 1))
            self.out += l.frame(l.f_bytes(3, l.f_bytes(5, rid + l.f_str(2, "a step"))))
            self.out += l.frame(l.f_bytes(2, rid + l.f_varint(2, code) + l.f_str(3, message) + body))

    def read(self, size: int, timeout_ms: int) -> bytes:
        data = bytes(self.out[:size])
        del self.out[:size]
        return data

    def close(self) -> None:
        self.closed = True

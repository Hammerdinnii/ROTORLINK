"""An in-memory fake of :class:`opendj.device.adb.Adb` for tests.

It models just enough of DJI Goggles 3 to run the Companion's device code with no hardware:

- the ``e3t_zv902`` product gate and a firmware string in ``getprop``;
- the SELinux ``selinux_state`` word: reads reflect enforcing/permissive, the single-byte
  write flips it (the read-back matches), and host/core's devmem script does the same on a
  firmware whose address is known (:attr:`selinux_known`);
- kernel memory for the ``/dev/mem`` scanner (:meth:`set_memory`);
- ``rld`` on the goggles (:attr:`rld_installed`): ``status`` shaped like rld.c's
  ``cmd_status``, ``start --detach`` (only through ``runcon`` while permissive), ``stop``,
  ``arm``/``disarm``/``safe``, ``config get|set``, ``log``, ``journal`` and ``reload.req``;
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

ADDR = 0x17B6648                     # KNOWN_BUILDS["01.00.1400"]
ENFORCING_WORD = 0x01000100
PERMISSIVE_WORD = 0x01000000

RLD = "/vendor/rotorlink/current/bin/rld"
RUNCON = "runcon u:r:dji_services:s0 "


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
        self.journal: List[str] = []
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

    def rld_status(self) -> dict:
        return {
            "ok": True, "rld": self.rld_version, "installed": True, "version": self.rld_version,
            "dir": f"/vendor/rotorlink/v{self.rld_version}",
            "mods": [{"id": i, "version": v, "kind": k} for i, v, k in self.mods],
            "tree": None, "ram": self.ram, "other_versions": [],
            "boot_start_installed": True, "boot_trigger": self.armed if not self.enforcing else None,
            "armed": self.armed, "disabled": self.disabled, "attempts": 0, "attempts_max": 2,
            "usb": {"enabled": False, "active": False},
            "build": {"current": self.build, "installed": self.build},
            "last_boot": None, "last_crash": self.last_crash,
            "session": {"running": self.session_running, "info": self._session_info(),
                        "health": (f"pid={self.ui_pid} loaded=3 expected=3 frames=10 t=4"
                                   if self.session_running else None)},
            "stock_ui": "stopped" if self.session_running else "running",
            "vendor_ro": True,
        }

    def _rld(self, args: List[str], domain: bool) -> str:
        if not self.rld_installed:
            return f"/system/bin/sh: {RLD}: not found"
        if domain and self.enforcing:
            return "runcon: invalid context: u:r:dji_services:s0: Permission denied"
        cmd = args[0] if args else ""

        def ok(**kw) -> str:
            return json.dumps({"ok": True, **kw})

        def fail(msg: str) -> str:
            return json.dumps({"ok": False, "error": msg})

        if cmd == "status":
            return json.dumps(self.rld_status())
        if cmd == "stop":
            self.session_running = self.healthy = False
            return ok(stopped=True)
        if cmd == "start":
            if not domain:
                return fail("start: not in the session's domain")
            if self.disabled:
                return fail("the kill switch is on (rld safe off first)")
            self.ui_pid = self.ui_pid + 1 if self.ui_pid else 2000
            if self.start_fails:
                self.session_running = self.healthy = False
                self.last_crash = "2026-01-01 crash loop; suspect=pcdisplay; signal 11"
            else:
                self.session_running = self.healthy = True
            return ok(detached=True)
        if cmd == "arm":
            if self.enforcing:
                return fail("cannot write /cache: Permission denied")
            if self.disabled:
                return fail("the kill switch is on (rld safe off first)")
            if self.ram:
                return fail("boot start needs a real install, not a RAM one")
            self.armed = True
            return ok(armed=True)
        if cmd == "disarm":
            self.armed = False
            return ok(armed=False)
        if cmd == "safe" and len(args) > 1:
            self.disabled = args[1] == "on"
            return ok(disabled=self.disabled)
        if cmd == "log":
            n = int(args[2]) if len(args) > 2 and args[1] == "-n" else 50
            return ok(log="\n".join(self.rld_log[-n:]))
        if cmd == "journal":
            self.journal.append(" ".join(args[1:]))
            return ok()
        if cmd == "config" and len(args) >= 3:
            mod = args[2]
            if not any(i == mod for i, _v, _k in self.mods):
                return fail(f"no mod \"{mod}\"")
            conf = self.rld_config.setdefault(mod, {})
            if args[1] == "get":
                return ok(mod=mod, config=conf)
            if args[1] == "set":
                for pair in args[3:]:
                    k, eq, v = pair.partition("=")
                    if not eq or not k:
                        return fail(f"expected key=value, got \"{pair}\"")
                    conf[k] = v
                return ok(mod=mod, reload=self.session_running, config=conf)
        return fail(f"unknown command {cmd}")

    # -- the shell dispatcher ---------------------------------------------------
    def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
        self.cmds.append(cmd)
        c = cmd

        # ---- rld ----
        if c.startswith(f"if [ -x '{RLD}' ]; then {RLD} status 2>&1; else echo RL_NO_RLD; fi"):
            return json.dumps(self.rld_status()) + "\n" if self.rld_installed else "RL_NO_RLD\n"
        for prefix, domain in ((RUNCON + RLD + " ", True), (RLD + " ", False)):
            if c.startswith(prefix) and c.endswith(" 2>&1"):
                return self._rld(shlex.split(c[len(prefix):-len(" 2>&1")]), domain) + "\n"
        if c == "echo host > '/data/rotorlink/run/reload.req'":
            if self.session_running:
                self.ui_pid += 1
                self.healthy = not self.start_fails
                self.session_running = self.healthy
            return ""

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

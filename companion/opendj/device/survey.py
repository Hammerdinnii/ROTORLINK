"""``opendj survey``: a read-only look at what the goggles expose, for the research tracks.

Native video (docs/legacy/NATIVE_VIDEO.md), Real View in the PiP (docs/legacy/PIP_AND_BITRATE.md)
and the analog study (docs/legacy/ANALOG_VRX.md) all start with the same questions:
which video devices, codec drivers and USB functions does this firmware have,
which processes hold them, which ports listen, where does the DVR write? This
module asks them and nothing else.

Read-only, enforced twice:

- every command comes from :data:`PROBES` (or a :data:`FOLLOW_UPS` template
  filled with a process id parsed as an integer) and is checked by
  :func:`assert_read_only` right before it is sent: only reading programs
  (``getprop``, ``ls``, ``cat``, ``grep``, ``find``, ...), joined only by pipes,
  no redirection except ``2>/dev/null``, no ``find -exec/-delete``;
- a test runs the whole survey against a recording fake and checks every
  command it sent.

Serial numbers are redacted from the report, so it can be attached to an issue.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

MAX_OUTPUT = 64 * 1024                  # per probe; the rest is cut

READ_PROGRAMS = {"getprop", "ls", "cat", "grep", "find", "ps", "uname", "head", "sort", "ip",
                 "readlink", "wc"}
_FIND_FORBIDDEN = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"}
_FORBIDDEN_CHARS = ("`", "$(", "${", "\n", "\r")


class NotReadOnly(ValueError):
    """A survey command that is not provably a read. Never sent."""


def _stages(text: str) -> List[List[str]]:
    """Split a command into pipeline stages, honouring quotes. Any shell
    operator other than a single ``|`` is refused."""
    lex = shlex.shlex(text, posix=True, punctuation_chars="|&;<>()")
    lex.whitespace_split = True
    stages: List[List[str]] = [[]]
    try:
        for tok in lex:
            if tok == "|":
                stages.append([])
            elif tok and set(tok) <= set("|&;<>()"):
                raise NotReadOnly(f"shell operator {tok!r} is not allowed: {text}")
            else:
                stages[-1].append(tok)
    except ValueError as exc:
        raise NotReadOnly(f"cannot parse {text!r}: {exc}") from exc
    return stages


def assert_read_only(cmd: str) -> None:
    """Raise :class:`NotReadOnly` unless ``cmd`` only reads."""
    for bad in _FORBIDDEN_CHARS:
        if bad in cmd:
            raise NotReadOnly(f"{bad!r} is not allowed in a survey command: {cmd}")
    text = cmd.replace(" 2>/dev/null", " ")
    for words in _stages(text):
        if not words:
            raise NotReadOnly(f"empty pipeline stage in {cmd}")
        prog = words[0]
        if prog not in READ_PROGRAMS:
            raise NotReadOnly(f"'{prog}' is not a reading program: {cmd}")
        if prog == "find" and _FIND_FORBIDDEN.intersection(words):
            raise NotReadOnly(f"find may only list: {cmd}")
        if prog == "ip" and (len(words) < 2 or words[-1] not in ("addr", "link", "route")
                             or any(w in ("add", "del", "set", "flush", "change", "replace")
                                    for w in words)):
            raise NotReadOnly(f"ip may only show: {cmd}")
        if prog == "sort" and any(w == "-o" or w.startswith("-o") or w.startswith("--output")
                                  for w in words[1:]):
            raise NotReadOnly(f"sort may not write a file: {cmd}")


@dataclass(frozen=True)
class Probe:
    id: str
    title: str
    cmd: str


_VIDEO_WORDS = "video|vdec|venc|vpu|codec|v4l|uvc|isp|camera|mipi|csi|dvr|live|h264|hevc|enc|dec"

PROBES: Tuple[Probe, ...] = (
    Probe("kernel", "Kernel", "uname -a"),
    Probe("props", "System properties", "getprop"),
    Probe("dev", "Device nodes", "ls -l /dev 2>/dev/null"),
    Probe("dev_video", "Video and media nodes",
          "ls -l /dev/video* /dev/v4l-subdev* /dev/media* /dev/dri/* /dev/fb* 2>/dev/null"),
    Probe("v4l2", "V4L2 device names", "grep -H . /sys/class/video4linux/*/name 2>/dev/null"),
    Probe("modules", "Loaded kernel modules", "cat /proc/modules 2>/dev/null"),
    Probe("device_tree", "Device-tree nodes (names only)",
          "find /proc/device-tree -maxdepth 2 2>/dev/null | head -n 600"),
    Probe("udc", "USB device controller", "grep -H . /sys/class/udc/*/state "
          "/sys/class/udc/*/current_speed /sys/class/udc/*/maximum_speed 2>/dev/null"),
    Probe("gadget", "USB gadget configuration (configfs)",
          "find /config/usb_gadget /sys/kernel/config/usb_gadget -maxdepth 4 2>/dev/null "
          "| head -n 400"),
    Probe("gadget_values", "USB gadget values",
          "grep -rH . /config/usb_gadget/*/UDC /config/usb_gadget/*/idVendor "
          "/config/usb_gadget/*/idProduct /config/usb_gadget/*/configs/*/strings/*/configuration "
          "2>/dev/null"),
    Probe("processes", "Processes", "ps -A 2>/dev/null"),
    Probe("video_fds", "Open video / codec device files",
          "ls -l /proc/[0-9]*/fd 2>/dev/null | grep -E '^/proc/|video|vdec|venc|vpu|codec|"
          "dma_heap|ion|dri|fb[0-9]|media'"),
    Probe("video_maps", "Processes that load codec / camera libraries",
          "grep -lE 'vcodec|venc|vdec|vpu|camera|mpp|liblive|dvr|h264|hevc' "
          "/proc/[0-9]*/maps 2>/dev/null | head -n 60"),
    Probe("libs", "Codec / camera libraries on the system",
          "ls /system/lib /system/lib64 /vendor/lib /vendor/lib64 /usr/lib /lib 2>/dev/null "
          f"| grep -iE '{_VIDEO_WORDS}|rtsp|rtp|rndis|ncm'"),
    Probe("graphics", "Display (DRM / framebuffer)",
          "grep -H . /sys/class/drm/*/status /sys/class/drm/*/modes "
          "/sys/class/graphics/fb*/name /sys/class/graphics/fb*/virtual_size 2>/dev/null"),
    Probe("net_dev", "Network interfaces", "cat /proc/net/dev 2>/dev/null"),
    Probe("net_addr", "Network addresses", "ip -o addr 2>/dev/null"),
    Probe("tcp", "TCP sockets", "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null"),
    Probe("udp", "UDP sockets", "cat /proc/net/udp /proc/net/udp6 2>/dev/null"),
    Probe("mounts", "Mounted filesystems", "cat /proc/mounts 2>/dev/null"),
    Probe("dcim", "Recording folders (DCIM)",
          "find /storage /mnt /sdcard /data/media -maxdepth 4 -type d -iname DCIM 2>/dev/null "
          "| head -n 20"),
    Probe("sdr_dev", "SDR / radio / baseband device nodes",
          "find /dev -maxdepth 2 2>/dev/null "
          "| grep -iE 'sdr|modem|rf|iq|ar9|pigeon|cp_|dsp|rpmsg|spidev' | head -n 120"),
    Probe("sdr_sys", "SDR / radio platform drivers & sysfs classes",
          "find /sys/bus/platform/drivers /sys/class -maxdepth 2 2>/dev/null "
          "| grep -iE 'sdr|modem|rf|iq|ar9|pigeon|dsp|rpmsg' | head -n 160"),
    Probe("usb_host", "USB OTG host bus devices",
          "grep -H . /sys/bus/usb/devices/*/idVendor /sys/bus/usb/devices/*/idProduct "
          "/sys/bus/usb/devices/*/product 2>/dev/null"),
    Probe("sdr_libs", "SDR / DUSS / OSD shared libraries",
          "ls /vendor/lib /vendor/lib64 /system/lib /system/lib64 2>/dev/null "
          "| grep -iE 'sdr|duss|duml|radio|modem|ar9|pigeon|osd|font'"),
    Probe("osd_assets", "Stock OSD / font / UI assets on vendor & system",
          "find /vendor /system/etc /system/usr -maxdepth 4 2>/dev/null "
          "| grep -iE 'font|osd|glyph|ttf|otf|qss|qml' | head -n 160"),
)

#: Run once per process found by ``video_maps``/``video_fds``; ``{pid}`` is an int.
FOLLOW_UPS: Tuple[Probe, ...] = (
    Probe("cmdline", "Command line", "cat /proc/{pid}/cmdline 2>/dev/null"),
    Probe("libs", "Codec / camera libraries it loads",
          "grep -oE '/[^ ]*(vcodec|venc|vdec|vpu|camera|mpp|live|dvr|h264|hevc|isp)[^ ]*' "
          "/proc/{pid}/maps 2>/dev/null | sort -u | head -n 40"),
)
MAX_FOLLOW_UPS = 12

DCIM_FOLLOW_UP = "ls -lt {dir} 2>/dev/null | head -n 8"
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_./-]+$")


# --------------------------------------------------------------------------- #
# parsing (pure; unit-tested)
# --------------------------------------------------------------------------- #
_SERIAL_PROP = re.compile(r"^\[([^\]]*serial[^\]]*)\]: \[.*\]$", re.I | re.M)
_SERIAL_ARG = re.compile(r"(serial(?:no|number)?=)\S+", re.I)


def redact(text: str) -> str:
    text = _SERIAL_PROP.sub(lambda m: f"[{m.group(1)}]: [<redacted>]", text)
    return _SERIAL_ARG.sub(r"\1<redacted>", text)


def parse_props(text: str) -> Dict[str, str]:
    return dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]$", text, re.M))


def listening_ports(text: str) -> List[int]:
    """Ports in LISTEN state (``0A``) in ``/proc/net/tcp`` / ``tcp6``."""
    ports = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) > 3 and ":" in parts[1] and parts[3] == "0A":
            try:
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
            except ValueError:
                pass
    return sorted(ports)


def bound_udp_ports(text: str) -> List[int]:
    ports = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) > 2 and ":" in parts[1] and parts[0].rstrip(":").isdigit():
            try:
                p = int(parts[1].rsplit(":", 1)[1], 16)
            except ValueError:
                continue
            if p:
                ports.add(p)
    return sorted(ports)


_VIDEO_DEV = re.compile(r"video|vdec|venc|vpu|codec|dma_heap|ion|dri|fb\d|media|v4l")


def video_fd_holders(text: str) -> Dict[int, List[str]]:
    """``{pid: [device targets]}`` from ``ls -l /proc/*/fd`` filtered output."""
    out: Dict[int, List[str]] = {}
    pid = None
    for line in text.splitlines():
        m = re.match(r"^/proc/(\d+)/fd:?$", line.strip())
        if m:
            pid = int(m.group(1))
            continue
        if pid is not None and "->" in line:
            target = line.split("->", 1)[1].strip()
            if target.startswith("/dev/") and _VIDEO_DEV.search(target):
                out.setdefault(pid, [])
                if target not in out[pid]:
                    out[pid].append(target)
    return out


def map_pids(text: str) -> List[int]:
    return sorted({int(m) for m in re.findall(r"/proc/(\d+)/maps", text)})


def process_names(text: str) -> Dict[int, str]:
    """``{pid: name}`` from ``ps -A`` (toybox or busybox layout)."""
    lines = text.splitlines()
    if not lines:
        return {}
    head = lines[0].split()
    try:
        pi = head.index("PID")
    except ValueError:
        return {}
    out = {}
    for line in lines[1:]:
        parts = line.split()
        if len(parts) > pi and parts[pi].isdigit():
            out[int(parts[pi])] = parts[-1]
    return out


def gadget_functions(text: str) -> List[str]:
    """Function instances (``uvc.0``, ``rndis.usb0``...) in the configfs listing."""
    return sorted({m for m in re.findall(r"/functions/([^/\s]+)$", text, re.M)})


def matching_modules(text: str) -> List[str]:
    words = re.compile(r"uvc|v4l|video|vpu|venc|vdec|codec|gadget|usb_f_|rndis|ncm|g_|isp|mipi|csi")
    return [ln.split()[0] for ln in text.splitlines() if ln.split() and words.search(ln.split()[0])]


# --------------------------------------------------------------------------- #
# the survey
# --------------------------------------------------------------------------- #
@dataclass
class SurveyReport:
    serial_redacted: bool = True
    sections: Dict[str, dict] = field(default_factory=dict)     # id -> {title, cmd, output}
    processes: Dict[str, dict] = field(default_factory=dict)    # pid -> {name, cmdline, libs, devices}
    findings: List[str] = field(default_factory=list)
    commands: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"serial_redacted": self.serial_redacted, "findings": self.findings,
                "processes": self.processes, "sections": self.sections,
                "commands": self.commands}


def run_survey(adb, log: Callable[[str], None] = lambda _m: None) -> SurveyReport:
    """Run every probe over ``adb`` (anything with ``shell(cmd, timeout=)``). Read-only."""
    rep = SurveyReport()

    def ask(cmd: str, timeout: int = 30) -> str:
        assert_read_only(cmd)
        rep.commands.append(cmd)
        try:
            out = adb.shell(cmd, timeout=timeout) or ""
        except Exception as exc:  # noqa: BLE001 - one failed probe must not end the survey
            out = f"<failed: {exc}>"
        if len(out) > MAX_OUTPUT:
            out = out[:MAX_OUTPUT] + f"\n<cut: {len(out) - MAX_OUTPUT} more bytes>"
        return redact(out)

    for p in PROBES:
        log(f"reading {p.title.lower()}")
        rep.sections[p.id] = {"title": p.title, "cmd": p.cmd, "output": ask(p.cmd)}

    out = {k: v["output"] for k, v in rep.sections.items()}
    names = process_names(out["processes"])
    holders = video_fd_holders(out["video_fds"])
    pids = sorted(set(map_pids(out["video_maps"])) | set(holders))[:MAX_FOLLOW_UPS]
    for pid in pids:
        pid = int(pid)                                  # only ever an integer in a command
        entry = {"name": names.get(pid, "?"), "devices": holders.get(pid, [])}
        for f in FOLLOW_UPS:
            text = ask(f.cmd.format(pid=pid))
            entry[f.id] = text.replace("\x00", " ").strip() if f.id == "cmdline" else \
                [ln for ln in text.splitlines() if ln.strip()]
        rep.processes[str(pid)] = entry

    dcim = [d for d in out["dcim"].splitlines() if _SAFE_PATH.match(d.strip())][:4]
    for d in dcim:
        rep.sections[f"dcim:{d.strip()}"] = {"title": f"Newest in {d.strip()}",
                                            "cmd": DCIM_FOLLOW_UP.format(dir=d.strip() + "/*"),
                                            "output": ask(DCIM_FOLLOW_UP.format(dir=d.strip() + "/*"))}

    rep.findings = _findings(rep, out, dcim)
    return rep


def _findings(rep: SurveyReport, out: Dict[str, str], dcim: List[str]) -> List[str]:
    f: List[str] = []
    props = parse_props(out["props"])
    fw = props.get("ro.build.version.incremental") or props.get("ro.build.display.id")
    if fw:
        f.append(f"build: {fw}")
    nodes = sorted(set(re.findall(r"(/dev/)?\b(video\d+|media\d+|v4l-subdev\d+)\b", out["dev_video"])))
    nodes = sorted({n for _, n in nodes})
    f.append(f"V4L2/media nodes: {', '.join(nodes) if nodes else 'none'}")
    v4l = [ln.split(":", 1)[1].strip() for ln in out["v4l2"].splitlines() if ":" in ln]
    if v4l:
        f.append(f"V4L2 device names: {', '.join(sorted(set(v4l)))}")
    funcs = gadget_functions(out["gadget"])
    if funcs:
        uvc = [x for x in funcs if x.startswith("uvc")]
        f.append(f"USB gadget functions: {', '.join(funcs)}"
                 + (" (a UVC video function exists)" if uvc else " (no UVC video function)"))
    else:
        f.append("USB gadget functions: none visible in configfs")
    sdr_nodes = [ln.strip() for ln in out.get("sdr_dev", "").splitlines() if ln.strip()]
    if sdr_nodes:
        f.append(f"SDR/RF device nodes: {', '.join(sdr_nodes[:10])}")
    usb_hosts = [ln.split(":", 1)[1].strip() for ln in out.get("usb_host", "").splitlines()
                 if ln.endswith(":product") or "/product:" in ln]
    if usb_hosts:
        f.append(f"USB OTG host devices: {', '.join(sorted(set(usb_hosts))[:8])}")
    sdr_libs = [ln.strip() for ln in out.get("sdr_libs", "").splitlines() if ln.strip()]
    if sdr_libs:
        f.append(f"SDR/DUSS/OSD libraries: {', '.join(sorted(set(sdr_libs))[:10])}")
    osd_files = [ln.strip() for ln in out.get("osd_assets", "").splitlines() if ln.strip()]
    if osd_files:
        f.append(f"stock OSD/font assets: {len(osd_files)} found ({', '.join(osd_files[:4])})")
    mods = matching_modules(out["modules"])
    if mods:
        f.append(f"video/USB modules: {', '.join(mods)}")
    lst = listening_ports(out["tcp"])
    f.append(f"listening TCP ports: {', '.join(map(str, lst)) if lst else 'none'}")
    udp = bound_udp_ports(out["udp"])
    if udp:
        f.append(f"bound UDP ports: {', '.join(map(str, udp))}")
    ifaces = [ln.split(":")[0].strip() for ln in out["net_dev"].splitlines()[2:] if ":" in ln]
    if ifaces:
        f.append(f"network interfaces: {', '.join(ifaces)}")
    for pid, e in rep.processes.items():
        bits = []
        if e.get("devices"):
            bits.append("holds " + ", ".join(e["devices"][:6]))
        if e.get("libs"):
            bits.append("loads " + ", ".join(sorted({x.rsplit('/', 1)[-1] for x in e["libs"]})[:6]))
        if bits:
            f.append(f"process {pid} {e.get('name', '?')}: " + "; ".join(bits))
    if dcim:
        f.append(f"recording folders: {', '.join(d.strip() for d in dcim)}")
    return f


def format_report(rep: SurveyReport) -> str:
    lines = ["OPENDJ survey (read-only; serial numbers redacted)", ""]
    lines += [f"  - {x}" for x in rep.findings]
    lines += ["", f"{len(rep.commands)} read-only commands sent. Full output: opendj survey -o survey.json"]
    return "\n".join(lines)


def follow_up_commands(pid: int) -> List[str]:
    """The commands run for one process (for tests and the docs)."""
    return [f.cmd.format(pid=int(pid)) for f in FOLLOW_UPS]


def all_static_commands() -> List[str]:
    return [p.cmd for p in PROBES]


def probe(probe_id: str) -> Optional[Probe]:
    return next((p for p in PROBES if p.id == probe_id), None)

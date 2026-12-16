"""``opendj survey``: read-only by construction, and what it makes of the answers."""
import json

import pytest

from opendj.__main__ import main
from opendj.device import survey as sv
from opendj.plugins.context import PluginContext

PS = """USER           PID  PPID     VSZ    RSS WCHAN            ADDR S NAME
root             1     0   12345   2345 0                   0 S init
root           412     1   55555   9999 0                   0 S dji_glasses
system         733     1   44444   8888 0                   0 S dji_vdec
"""

FDS = """/proc/1/fd:
lrwx------ 1 root root 64 2026-01-01 00:00 0 -> /dev/null
/proc/412/fd:
lrwx------ 1 root root 64 2026-01-01 00:00 17 -> /dev/fb0
/proc/733/fd:
lrwx------ 1 root root 64 2026-01-01 00:00 5 -> /dev/vdec
lrwx------ 1 root root 64 2026-01-01 00:00 6 -> /dev/vdec
lrwx------ 1 root root 64 2026-01-01 00:00 9 -> /dev/ion
"""

TCP = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:A5B4 00000000:0000 0A 00000000:00000000 00:00:00000000 00000000     0        0 1 1
   1: 0100007F:1F90 0100007F:9C40 01 00000000:00000000 00:00:00000000 00000000     0        0 2 1
"""

GADGET = """/config/usb_gadget/g1
/config/usb_gadget/g1/functions
/config/usb_gadget/g1/functions/ffs.adb
/config/usb_gadget/g1/functions/rndis.usb0
/config/usb_gadget/g1/configs/b.1
"""

NET = """Inter-|   Receive                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets
    lo: 1 1 0 0 0 0 0 0 1 1 0 0 0 0 0 0
 rndis0: 2 2 0 0 0 0 0 0 2 2 0 0 0 0 0 0
"""


class ScriptedAdb:
    """Answers survey commands from a table of (command prefix, output)."""

    serial = "FAKE"

    def __init__(self, answers):
        self.answers = answers
        self.cmds = []

    def shell(self, cmd, check=False, timeout=60):
        self.cmds.append(cmd)
        for prefix, out in self.answers:
            if cmd.startswith(prefix):
                if isinstance(out, Exception):
                    raise out
                return out
        return ""


def goggles():
    return ScriptedAdb([
        ("getprop", "[ro.build.display.id]: [V01.00.1400]\n[ro.serialno]: [3GXCK7B0012345]\n"
                    "[ro.product.device]: [e3t_zv902]\n"),
        ("uname", "Linux localhost 4.9.0 #1 SMP PREEMPT aarch64\n"),
        ("ls -l /dev/video*", "crw-rw---- 1 system camera 81, 0 2026-01-01 00:00 /dev/video0\n"),
        ("grep -H . /sys/class/video4linux", "/sys/class/video4linux/video0/name:vdec-dec\n"),
        ("cat /proc/modules", "usb_f_rndis 20480 1 - Live 0x0\nvpu_drv 81920 2 - Live 0x0\nsnd 1 0 - Live\n"),
        ("find /config/usb_gadget", GADGET),
        ("ps -A", PS),
        ("ls -l /proc/[0-9]*/fd", FDS),
        ("grep -lE", "/proc/733/maps\n/proc/1;reboot/maps\n"),
        ("cat /proc/733/cmdline", "/system/bin/dji_vdec\x00--live\x00"),
        ("grep -oE", "/system/lib64/libvcodec.so\n/system/lib64/libdji_live.so\n"),
        ("cat /proc/net/tcp", TCP),
        ("cat /proc/net/dev", NET),
        ("cat /proc/412/cmdline", RuntimeError("adb: device offline")),
        ("find /storage", "/storage/sdcard0/DCIM\n/storage/../etc; reboot\n"),
        ("ls -lt /storage/sdcard0/DCIM/*", "-rw-rw---- 1 root root 104857600 DJI_0001.MOV\n"),
    ])


def test_every_command_it_can_send_is_a_read():
    for cmd in sv.all_static_commands() + sv.follow_up_commands(42) \
            + [sv.DCIM_FOLLOW_UP.format(dir="/storage/sdcard0/DCIM/*")]:
        sv.assert_read_only(cmd)


@pytest.mark.parametrize("cmd", [
    "rm -rf /data", "setprop sys.usb.config uvc", "echo 1 > /sys/class/udc/x/soft_connect",
    "cat /proc/modules; reboot", "cat a && reboot", "cat a || reboot", "cat a & reboot",
    "find / -delete", "find / -exec rm {} ;", "cat $(reboot)", "cat `reboot`", "cat a >> b",
    "cat < /dev/mem", "dd if=/dev/mem bs=4 count=1", "ip link set rndis0 down", "sort -o /x a",
    "ls | sh", "insmod /x.ko", "(reboot)", "cat a\nreboot", "mount -o remount,rw /system",
])
def test_anything_else_is_refused(cmd):
    with pytest.raises(sv.NotReadOnly):
        sv.assert_read_only(cmd)


def test_survey_sends_only_reads_and_reports_what_it_found():
    adb = goggles()
    rep = sv.run_survey(adb)
    assert adb.cmds == rep.commands
    for cmd in adb.cmds:
        sv.assert_read_only(cmd)
    # process follow-ups: only integer pids, never the junk line from the maps grep
    assert "cat /proc/733/cmdline 2>/dev/null" in adb.cmds
    assert not any("reboot" in c for c in adb.cmds)
    assert set(rep.processes) == {"412", "733"}
    p = rep.processes["733"]
    assert p["name"] == "dji_vdec" and p["devices"] == ["/dev/vdec", "/dev/ion"]
    assert p["cmdline"] == "/system/bin/dji_vdec --live"
    assert "<failed: adb: device offline>" in rep.processes["412"]["cmdline"]   # one failure, survey goes on
    text = "\n".join(rep.findings)
    assert "build: V01.00.1400" in text and "video0" in text and "vdec-dec" in text
    assert "rndis.usb0" in text and "no UVC video function" in text
    assert "listening TCP ports: 42420" in text and "rndis0" in text
    assert "usb_f_rndis" in text and "vpu_drv" in text and "snd" not in text.split("modules:")[1]
    assert "libvcodec.so" in text and "recording folders: /storage/sdcard0/DCIM" in text
    assert rep.sections["dcim:/storage/sdcard0/DCIM"]["output"].endswith("DJI_0001.MOV\n")


def test_serial_numbers_are_redacted():
    rep = sv.run_survey(goggles())
    blob = json.dumps(rep.as_dict())
    assert "3GXCK7B0012345" not in blob and "[ro.serialno]: [<redacted>]" in blob
    assert sv.redact("console=ttyS0 androidboot.serialno=ABC123 quiet") == \
        "console=ttyS0 androidboot.serialno=<redacted> quiet"


def test_output_is_capped():
    adb = ScriptedAdb([("getprop", "x" * (sv.MAX_OUTPUT + 500))])
    rep = sv.run_survey(adb)
    assert rep.sections["props"]["output"].endswith("<cut: 500 more bytes>")


def test_parsers():
    assert sv.listening_ports(TCP) == [42420]
    assert sv.video_fd_holders(FDS) == {412: ["/dev/fb0"], 733: ["/dev/vdec", "/dev/ion"]}
    assert sv.process_names(PS)[733] == "dji_vdec"
    assert sv.gadget_functions(GADGET) == ["ffs.adb", "rndis.usb0"]
    assert sv.map_pids("/proc/12/maps\n/proc/x/maps\n") == [12]
    assert sv.bound_udp_ports("  sl local\n   0: 00000000:14E9 00000000:0000 07\n") == [5353]


def test_cli_survey_saves_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    adb = goggles()
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    out = tmp_path / "survey.json"
    assert main(["survey", "-o", str(out)]) == 0
    text = capsys.readouterr().out
    assert "read-only" in text and "listening TCP ports: 42420" in text
    data = json.loads(out.read_text())
    assert data["serial_redacted"] and data["commands"] == adb.cmds

"""Firmware gate, the /dev/mem scanner's region handling, and the read-only check."""
import re
import struct

import pytest
from fake_adb import ADDR, FakeAdb

from opendj.__main__ import main
from opendj.core.errors import UnsupportedFirmware
from opendj.device import check, selinux
from opendj.device import firmware as fw
from opendj.plugins.context import PluginContext

KDATA_BASE = 0x01700000            # a 2 MB "Kernel data" region holding ADDR (the 1400 address)
KDATA_SIZE = 2 << 20
OTHER = 0x01712340                 # a second, unrelated struct-shaped spot in that region


def kernel_memory(base, size, at=(), enforcing=1):
    """Zero-filled memory (zeros never match) with a selinux_state at each address in ``at``."""
    blob = bytearray(size)
    for addr in at:
        off = addr - base
        struct.pack_into("<BBBB", blob, off, 0, enforcing, 0, 1)
        for i in range(8):
            blob[off + 4 + i] = 1                              # policycap[8]
        struct.pack_into("<QQ", blob, off + 16, 0xFFFF800012340000, 0xFFFF8000ABCD0000)
    return blob


def iomem(base=KDATA_BASE, size=KDATA_SIZE):
    return (f"00080000-0154ffff : Kernel code\n"
            f"{base:08x}-{base + size - 1:08x} : Kernel data\n")


def goggles(fw_version="01.00.1600", at=(ADDR,), mem_size=KDATA_SIZE, iomem_text=None):
    adb = FakeAdb(fw=fw_version)
    adb.set_memory(KDATA_BASE, kernel_memory(KDATA_BASE, mem_size, at),
                   iomem=iomem() if iomem_text is None else iomem_text)
    return adb


# -- the firmware gate ------------------------------------------------------ #
def test_supported_list_holds_the_target_and_the_verified_build():
    assert "01.00.1600" in fw.SUPPORTED_FIRMWARE and "01.00.1400" in fw.SUPPORTED_FIRMWARE
    fw.require_supported(fw.classify("01.00.1600"))


@pytest.mark.parametrize("version", ["01.00.1500", "01.00.1700", None])
def test_other_or_unreadable_firmware_is_refused(version):
    with pytest.raises(UnsupportedFirmware):
        fw.require_supported(fw.classify(version))


def test_disagreeing_version_properties_read_as_unknown():
    adb = FakeAdb(fw="01.00.1600")
    adb.props = "[ro.other.version]: [01.00.1300]\n"
    assert fw.version_props(adb) == {"ro.fw.version": "01.00.1600", "ro.other.version": "01.00.1300"}
    assert fw.firmware_of(adb) is None
    adb.props = "[ro.other.version]: [01.00.1600]\n"           # agreeing duplicates are fine
    assert fw.firmware_of(adb) == "01.00.1600"


# -- the scanner's region handling ----------------------------------------- #
def test_kernel_data_region_parsing():
    assert selinux.kernel_data_region(iomem()) == (KDATA_BASE, KDATA_BASE + KDATA_SIZE)
    assert selinux.kernel_data_region("00000000-00000000 : Kernel data\n") is None   # masked
    assert selinux.kernel_data_region("") is None


def test_a_kernel_data_region_under_4mb_is_searched():
    # The old code refused any read under 4 MB, so a typical 2 MB data region
    # could never yield an address and the scanner always refused.
    res = selinux.scan_kernel(goggles())
    assert (res.region, res.refused, res.candidates) == ("iomem", "", [ADDR])


def test_a_short_read_is_refused_not_searched():
    res = selinux.scan_kernel(goggles(mem_size=1 << 20))      # region says 2 MB, 1 MB comes back
    assert res.candidates == [] and "short read" in res.refused


def test_masked_iomem_falls_back_to_the_low_memory_window():
    lo, hi = selinux.FALLBACK_WINDOW
    adb = FakeAdb(fw="01.00.1600")
    adb.set_memory(lo, kernel_memory(lo, hi - lo, [ADDR]), iomem="00000000-00000000 : Kernel data\n")
    res = selinux.scan_kernel(adb)
    assert (res.region, res.candidates) == ("fallback", [ADDR])


# -- the read-only check ---------------------------------------------------- #
READ_ONLY = [
    r"getprop( ro\.product\.device)?( 2>/dev/null)?",
    r"uname -r 2>/dev/null",
    r"getenforce 2>(/dev/null|&1); cat /sys/fs/selinux/enforce 2>(/dev/null|&1)",
    r"cat /proc/iomem 2>/dev/null",
    r"busybox devmem 0x[0-9A-F]+ 32 2>/dev/null",
    r"busybox dd if=/dev/mem bs=4096 skip=\d+ count=\d+ 2>/dev/null",
]


def assert_read_only(adb):
    for cmd in adb.cmds:
        assert any(re.fullmatch(p, cmd) for p in READ_ONLY), f"not a read: {cmd!r}"
    assert adb.enforcing and adb.files == {} and not adb.session_running


def test_check_on_the_target_firmware_is_read_only_and_ready():
    adb = goggles()
    r = check.run_check(adb)
    assert_read_only(adb)
    assert (r.firmware, r.supported, r.selinux) == ("01.00.1600", True, "enforcing")
    assert (r.verdict, r.address, r.address_source) == (check.READY, ADDR, "scan")
    assert f"0x{ADDR + 1:X}" in r.reason
    text = check.format_report(r)
    assert "READY" in text and "not yet confirmed on hardware" in text


def test_check_on_the_verified_build_cross_checks_table_and_scan():
    r = check.run_check(goggles(fw_version="01.00.1400"))
    assert (r.verdict, r.address_source) == (check.READY, "table")
    assert r.scan.candidates == [ADDR]
    table = next(x for x in r.readings if x.source == "table 01.00.1400")
    assert table.looks == "enforcing"


def test_check_refuses_two_candidates():
    adb = goggles(at=(ADDR, OTHER))
    r = check.run_check(adb)
    assert_read_only(adb)
    assert r.verdict == check.REFUSE and "2 candidates" in r.reason


def test_check_reports_an_unsupported_firmware_but_still_scans():
    r = check.run_check(goggles(fw_version="01.00.1700"))
    assert r.verdict == check.REFUSE and "not in the supported list" in r.reason
    assert r.scan.candidates == [ADDR]                         # the data is still collected


def test_check_on_already_permissive_goggles():
    adb = goggles()
    adb.mem[1][ADDR - KDATA_BASE + 1] = 0                     # an earlier session's write
    adb.enforcing = False
    r = check.run_check(adb)
    assert r.verdict == check.ALREADY and r.scan.candidates == [ADDR]


def test_check_command_prints_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    adb = goggles()
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    assert main(["check"]) == 0
    assert "READY" in capsys.readouterr().out
    assert main(["check", "--json"]) == 0
    assert '"verdict": "ready"' in capsys.readouterr().out


def test_check_reads_table_before_scan_and_retries_transient_empty_devmem():
    """Ensure 0x17B6648 is read before the 30.7 MB scan and survives a transient empty read."""
    adb = goggles(fw_version="01.00.1400")
    orig_shell = adb.shell
    dropped_once = {"done": False}

    def flaky_shell(cmd, check=False, timeout=60):
        if cmd == f"busybox devmem 0x{ADDR:X} 32 2>/dev/null" and not dropped_once["done"]:
            dropped_once["done"] = True
            adb.cmds.append(cmd)
            return ""
        return orig_shell(cmd, check=check, timeout=timeout)

    adb.shell = flaky_shell
    r = check.run_check(adb)
    assert_read_only(adb)
    assert r.verdict == check.READY
    assert r.address == ADDR and r.address_source == "table"
    idx_devmem = next(i for i, c in enumerate(adb.cmds) if f"devmem 0x{ADDR:X} 32" in c)
    idx_dd = next(i for i, c in enumerate(adb.cmds) if "dd if=/dev/mem" in c)
    assert idx_devmem < idx_dd


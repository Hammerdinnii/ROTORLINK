"""``opendj check``: a read-only report on the connected goggles.

Run this first on a firmware OPENDJ has not been tested on (``01.00.1600``
until someone has). It reads the firmware version, the SELinux state and the
kernel memory where the SELinux switch lives, and says what an install would
do there, without changing anything:

- every command it sends to the goggles is a read (``getprop``, ``getenforce``,
  ``/proc/iomem``, ``dd`` *from* ``/dev/mem``, ``devmem`` reads); a test
  asserts that nothing else is sent;
- it applies the same rules as the install (supported firmware, address
  provenance, read-before-write), so "ready" here means an install would make
  its single SELinux write at the address shown, and "refuse" means it would
  stop before that.

The one thing that can change on the way in is developer mode (adb), which the
caller enables over USB if it is off, exactly as Install does first.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import firmware as fw_mod
from . import selinux as sel

READY = "ready"                    # an install would make its one write at `address`
ALREADY = "already-permissive"     # SELinux already permissive: an install writes nothing there
REFUSE = "refuse"                  # an install would stop before any write


@dataclass
class AddressReading:
    """The 4 bytes at one physical address that might be ``selinux_state``."""
    address: int
    source: str                     # "table <fw>" | "unverified" | "scan"
    word: Optional[int]             # None if unreadable

    @property
    def looks(self) -> str:
        if self.word is None:
            return "unreadable"
        if self.word == fw_mod.SELINUX_ENFORCING:
            return "enforcing"
        if self.word == fw_mod.SELINUX_PERMISSIVE:
            return "permissive"
        return "other"


@dataclass
class CheckReport:
    serial: Optional[str] = None
    product: str = ""
    kernel: str = ""
    firmware: Optional[str] = None
    version_props: Dict[str, str] = field(default_factory=dict)
    supported: bool = False
    confidence: str = "unknown"
    selinux: Optional[str] = None
    scan: sel.ScanResult = field(default_factory=sel.ScanResult)
    readings: List[AddressReading] = field(default_factory=list)
    address: Optional[int] = None   # where an install would write (enforcing byte at +1)
    address_source: str = ""        # "table" | "scan" | ""
    verdict: str = REFUSE
    reason: str = ""
    enabled_service_mode: bool = False

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["scan"] = dict(self.scan.__dict__)
        d["readings"] = [dict(r.__dict__, looks=r.looks) for r in self.readings]
        return d


def run_check(adb) -> CheckReport:
    """Read everything an install depends on and decide what it would do. Read-only."""
    r = CheckReport(serial=getattr(adb, "serial", None))
    r.product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    r.kernel = (adb.shell("uname -r 2>/dev/null") or "").strip()
    r.version_props = fw_mod.version_props(adb)
    fw = fw_mod.detect(adb, product=r.product)
    r.firmware = fw.version
    r.confidence = fw.confidence
    r.supported = fw_mod.is_supported(fw, product=r.product)
    r.selinux = sel.read_state(adb)

    seen = set()

    def read(addr: int, source: str) -> None:
        if addr not in seen:
            seen.add(addr)
            r.readings.append(AddressReading(addr, source, sel.devmem_read(adb, addr, 32)))

    # Read 4-byte table addresses BEFORE the 30.7 MB /dev/mem exec-out scan so a
    # USB bulk-pipe reset at the end of exec-out never drops the 0x17B6648 read.
    if r.product in ("", "e3t_zv902"):
        for version, addr in fw_mod.KNOWN_BUILDS.items():
            read(addr, f"table {version}")
        for addr in fw_mod.UNVERIFIED_ADDRS:
            read(addr, "unverified")

    # Scan even when the table has an address: agreement between the two is the
    # evidence a table entry needs, and on a new firmware the scan is all there is.
    r.scan = sel.scan_kernel(adb, enforcing_byte=0 if r.selinux == "permissive" else 1)
    for addr in r.scan.candidates:
        read(addr, "scan")

    _decide(r, fw)
    return r


def _decide(r: CheckReport, fw: fw_mod.FirmwareInfo) -> None:
    """Mirror the install's gates (firmware, provenance, read-before-write)."""
    table = None if os.environ.get(fw_mod.SELINUX_SCAN_ENV) else fw.known_address
    if table is not None:
        r.address, r.address_source = table, "table"
    elif len(r.scan.candidates) == 1 and not r.scan.refused:
        r.address, r.address_source = r.scan.candidates[0], "scan"

    if not r.supported:
        allowed = fw_mod.SUPPORTED_BY_PRODUCT.get(r.product, fw_mod.SUPPORTED_FIRMWARE)
        r.verdict = REFUSE
        r.reason = ("the firmware version could not be read unambiguously" if not r.firmware
                    else f"firmware {r.firmware} is not in the supported list "
                         f"({', '.join(allowed)})")
        return
    if r.selinux == "permissive" and r.address is None:
        r.verdict, r.reason = ALREADY, "SELinux is already permissive; no write would be needed"
        return
    if r.address is None:
        r.verdict = REFUSE
        r.reason = (f"the scan was not searched: {r.scan.refused}" if r.scan.refused
                    else f"the scan found {len(r.scan.candidates)} candidates; exactly one is needed")
        return
    word = next((x.word for x in r.readings if x.address == r.address), None)
    if r.selinux == "permissive" and word == fw_mod.SELINUX_PERMISSIVE:
        r.verdict, r.reason = ALREADY, "SELinux is already permissive; no write would be needed"
    elif r.selinux == "enforcing" and word == fw_mod.SELINUX_ENFORCING:
        r.verdict = READY
        r.reason = f"one single-byte write at 0x{r.address + 1:X} ({r.address_source} address)"
    else:
        r.verdict = REFUSE
        r.reason = (f"the bytes at 0x{r.address:X} read "
                    f"{'nothing' if word is None else f'0x{word:08X}'}, which does not match "
                    f"the kernel's SELinux state ({r.selinux or 'unknown'})")


def format_report(r: CheckReport) -> str:
    """The report as plain text for the terminal."""
    def hx(v: Optional[int]) -> str:
        return "-" if v is None else f"0x{v:08X}"

    header = ("OPENDJ check (developer mode was enabled over USB; nothing else on the goggles was changed)"
              if r.enabled_service_mode
              else "OPENDJ check (read-only: nothing on the goggles was changed)")
    lines = [
        header,
        "",
        f"  device     {r.product or '?'} (serial {r.serial or '?'})",
        f"  kernel     {r.kernel or '?'}",
        f"  firmware   {r.firmware or 'unreadable'} ({r.confidence}; "
        f"{'supported' if r.supported else 'NOT supported'})",
    ]
    for name, value in r.version_props.items():
        lines.append(f"               [{name}] = {value}")
    if len(set(r.version_props.values())) > 1:
        lines.append("               these disagree, so the version counts as unreadable")
    lines += [
        f"  SELinux    {r.selinux or 'unknown'}",
        "",
        f"  scan       {r.scan.region} region 0x{r.scan.start:X}-0x{r.scan.end:X} "
        f"({r.scan.size // 1024} KB), read {r.scan.bytes_read // 1024} KB",
    ]
    if r.scan.refused:
        lines.append(f"             not searched: {r.scan.refused}")
    else:
        lines.append(f"             {len(r.scan.candidates)} candidate(s)")
    lines.append("")
    lines.append("  address      source              bytes        looks like")
    for x in r.readings:
        lines.append(f"  0x{x.address:08X}   {x.source:<18}  {hx(x.word)}   {x.looks}")
    lines += [
        "",
        f"  verdict    {r.verdict.upper()}: {r.reason}",
    ]
    if r.verdict == READY and r.address_source == "scan":
        lines.append("             (found by the scanner, not yet confirmed on hardware:")
        lines.append("              keep the cable in and watch the log on the first install)")
    return "\n".join(lines)

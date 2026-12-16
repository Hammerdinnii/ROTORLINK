"""Read the goggles' SELinux state, and find ``selinux_state`` by its shape (read-only).

``rotorlink check`` uses these to report whether this firmware's ``selinux_state``
is where :data:`~opendj.device.firmware.KNOWN_BUILDS` says; nothing here writes.
Switching SELinux is the platform's: ``rld`` at boot, and :mod:`opendj.platform.rld`
(busybox ``devmem`` at a matrix address, as the web app does) when a host connects.

The shape scanner is ported from Shramko Goggles Link
``orchestrator/deploy_goggles3.py`` (AGPL-3.0).
"""
from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

Log = Callable[[str], None]


class SelinuxWriteMismatch(Exception):
    """The one ``/dev/mem`` write did not read back. Callers must NOT retry."""


# --------------------------------------------------------------------------- #
# Pure byte-shape search (no I/O — unit-testable)
# --------------------------------------------------------------------------- #
def _is_kernel_pointer(v: int) -> bool:
    return (v >> 48) == 0xFFFF and (v & 7) == 0 and v < 0xFFFFFFFFFFFFF000


def scan_memory(data: bytes, base: int, enforcing_byte: int = 1) -> List[int]:
    """Physical addresses in ``data`` that have the shape of ``selinux_state``.

    The struct begins (little-endian) with::

        bool disabled = 0
        bool enforcing            # == enforcing_byte (0 if the device is already permissive)
        bool checkreqprot         # 0 or 1
        bool initialized = 1
        bool policycap[4..12]     # each 0 or 1
        (padding to 8)
        struct *avc               # kernel pointer
        struct *ss                # kernel pointer, != avc

    ``base`` is the physical address ``data`` was read from. Returns every match.
    """
    found: List[int] = []
    n = len(data)
    for off in range(0, n - 64, 8):
        if data[off] != 0 or data[off + 1] != enforcing_byte \
                or data[off + 2] not in (0, 1) or data[off + 3] != 1:
            continue
        for ncap in range(4, 13):
            if any(c not in (0, 1) for c in data[off + 4:off + 4 + ncap]):
                break
            p = (off + 4 + ncap + 7) & ~7
            if any(data[off + 4 + ncap:p]):
                continue
            if p + 16 > n:
                break
            avc, ss = struct.unpack_from("<QQ", data, p)
            if _is_kernel_pointer(avc) and _is_kernel_pointer(ss) and avc != ss:
                found.append(base + off)
                break
    return found


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #
def is_permissive(adb) -> bool:
    out = adb.shell("getenforce 2>/dev/null; cat /sys/fs/selinux/enforce 2>/dev/null")
    low = out.lower()
    return "permissive" in low or out.strip().endswith("0")


_SEL_WORDS = {"enforcing": "enforcing", "1": "enforcing", "permissive": "permissive", "0": "permissive"}


def read_state(adb) -> Optional[str]:
    """'permissive', 'enforcing', or None (doubt). Whole-line matches, plus DJI's
    enforcing-mode ``selinuxfs`` denial.

    On physical DJI Goggles 3 (``e3t_zv902``), SELinux policy blocks even ``u:r:su:s0``
    from reading ``/sys/fs/selinux/enforce`` while enforcing (printing
    ``/sys/fs/selinux/enforce: Permission denied``), whereas permissive mode never
    returns ``EACCES`` and prints ``0``. Empty or unrelated output still returns ``None``.
    """
    try:
        out = adb.shell("getenforce 2>&1; cat /sys/fs/selinux/enforce 2>&1")
    except Exception:  # noqa: BLE001
        return None
    lines = [ln.strip().lower() for ln in (out or "").splitlines()]
    seen = {_SEL_WORDS[w] for w in lines if w in _SEL_WORDS}
    if len(seen) == 1:
        return seen.pop()
    if not seen and any("/sys/fs/selinux/enforce: permission denied" in ln for ln in lines):
        return "enforcing"
    return None


def devmem_read(adb, addr: int, width: int) -> Optional[int]:
    """Value read by ``busybox devmem`` at a physical address (width 8 or 32), or None."""
    cmd = f"busybox devmem 0x{addr:X} {width} 2>/dev/null"
    out = adb.shell(cmd).strip()
    if not out:
        time.sleep(0.05)
        out = adb.shell(cmd).strip()
    try:
        return int(out.split()[-1], 16)
    except (IndexError, ValueError):
        return None


#: Searched when ``/proc/iomem`` does not show the kernel data region (it can be
#: unreadable, or masked to zeros, while SELinux enforces). Stops at 0x01E80000
#: (30,720 KB read from 0x00080000), right below the Goggles 3 reserved carveout.
FALLBACK_WINDOW = (0x00080000, 0x01E80000)
#: Never read more than this from /dev/mem in one scan.
MAX_SCAN_BYTES = 64 << 20


@dataclass
class ScanResult:
    """What one scan of kernel memory read and found (for logs and ``opendj check``)."""
    region: str = "none"                  # "iomem" (Kernel data) | "fallback" window
    start: int = 0
    end: int = 0
    bytes_read: int = 0
    candidates: List[int] = field(default_factory=list)
    refused: str = ""                     # why the data was not searched; "" if it was

    @property
    def size(self) -> int:
        return self.end - self.start


def kernel_data_region(iomem: str) -> Optional[Tuple[int, int]]:
    """Page-aligned ``[start, end)`` of the "Kernel data" entry in ``/proc/iomem``,
    or None when it is missing or masked (shown as zeros to unprivileged readers)."""
    m = re.search(r"([0-9a-fA-F]+)-([0-9a-fA-F]+)\s*:\s*Kernel data", iomem or "")
    if not m:
        return None
    lo, hi = int(m.group(1), 16), int(m.group(2), 16)
    if lo == 0 or hi <= lo:
        return None
    return lo & ~0xFFF, (hi + 0x1000) & ~0xFFF


def scan_kernel(adb, enforcing_byte: int = 1) -> ScanResult:
    """Read the kernel data area over ``/dev/mem`` and shape-search it (see scan_memory).

    Reads only. The whole region must come back: a short read is refused rather
    than searched, because "exactly one candidate" means nothing over part of it.
    """
    try:
        region = kernel_data_region(adb.shell("cat /proc/iomem 2>/dev/null"))
    except Exception:  # noqa: BLE001 - unreadable: use the conservative window
        region = None
    res = ScanResult(region="iomem" if region else "fallback")
    res.start, res.end = region or FALLBACK_WINDOW
    if not 0 < res.size <= MAX_SCAN_BYTES:
        res.refused = f"implausible region size ({res.size} bytes)"
        return res
    data = adb.exec_out("busybox dd if=/dev/mem bs=4096 skip=%d count=%d 2>/dev/null"
                        % (res.start // 4096, res.size // 4096))
    res.bytes_read = len(data)
    if res.bytes_read != res.size:
        res.refused = f"short read ({res.bytes_read} of {res.size} bytes)"
        return res
    res.candidates = scan_memory(data, res.start, enforcing_byte)
    return res


def scan_candidates(adb, enforcing_byte: int = 1) -> List[int]:
    """Candidate ``selinux_state`` addresses from :func:`scan_kernel` ([] if refused)."""
    return scan_kernel(adb, enforcing_byte).candidates

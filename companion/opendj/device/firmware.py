"""Firmware identity and the per-build SELinux address table.

These constants are **device-safety critical**. They are transcribed exactly
from Shramko Goggles Link (AGPL-3.0) and are the values that have been validated
on real hardware upstream. OPENDJ never invents an address: a firmware with no
verified entry is handled only by the *structural scanner* in
:mod:`opendj.device.selinux`, which finds the ``selinux_state`` struct by its
shape and acts only when exactly one candidate matches and its bytes read back
as expected.

Provenance (see RE.md):

- ``01.00.1400`` → ``0x017B6648`` is **verified**: on that firmware the scanner
  independently finds this same address and nothing else.
- The user's stated target ``01.00.1600`` is **NOT** in the table — there is no
  published, verified address for it. OPENDJ uses the scanner there. Do not add
  an address here without validating it on that firmware.

Installs are allowed only on :data:`SUPPORTED_FIRMWARE`. Any other version, or
one that cannot be read, is refused before anything on the goggles changes.
The read-only check works on any firmware. Uninstall stops the receiver and
restores the stock UI on any firmware, but makes the SELinux write it needs to
remove the files from ``/vendor`` only on :data:`SUPPORTED_FIRMWARE`, or on
another readable version once the user has explicitly agreed (the structural
scan and every guard still apply).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Optional

# --------------------------------------------------------------------------- #
# Verified per-firmware physical address of the kernel's ``selinux_state``.
# The ``enforcing`` field is one byte, at address + 1.
# --------------------------------------------------------------------------- #
KNOWN_BUILDS = {
    "01.00.1400": 0x017B6648,
    "10.00.67.17": 0x017B6648,  # e3t_zv902 kernel 5.4.123-rt59-g4d0cc6697013-ab38460 (ro.dji.build.version)
}

#: Addresses seen but NOT confirmed on a live device. Used only for diagnostic
#: reporting; never written to except through the full read-back gate.
UNVERIFIED_ADDRS = [0x017E6888]

#: The 4 bytes at a correct ``selinux_state`` start: (disabled=0, enforcing=1,
#: checkreqprot, initialized=1) packed little-endian.
SELINUX_ENFORCING = 0x01000100
SELINUX_PERMISSIVE = 0x01000000

#: Set this env var (to any value) to force the structural scanner even when the
#: firmware is in KNOWN_BUILDS — used for validating new builds.
SELINUX_SCAN_ENV = "OPENDJ_SELINUX_SCAN"

#: Firmware versions OPENDJ will install on:
#: - Goggles 3 (e3t_zv902): ``01.00.1600`` (scanner), ``01.00.1400`` and ``10.00.67.17`` (verified address).
#: - Goggles N3 (e3t_zv300): ``01.00.0900`` (ADB root / structural scanner).
#: Every other version is refused before the first change (see require_supported).
SUPPORTED_FIRMWARE = ("01.00.1600", "01.00.1400", "10.00.67.17", "01.00.0900")

SUPPORTED_BY_PRODUCT = {
    "e3t_zv902": ("01.00.1600", "01.00.1400", "10.00.67.17"),
    "e3t_zv300": ("01.00.0900",),
}

#: A firmware version string: NN.NN.NNNN, or DJI's 4-octet ro.dji.build.version (NN.NN.NN.NN).
_FW_RE = re.compile(r"\d{2}\.\d{2}\.\d{4}")
_DJI_BUILD_PROP = "ro.dji.build.version"
_DJI_BUILD_RE = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{2}")


@dataclass(frozen=True)
class FirmwareInfo:
    """What OPENDJ knows about the connected firmware."""
    version: Optional[str]              # e.g. "01.00.1400", or None if unreadable
    known_address: Optional[int]        # verified selinux_state addr, or None
    in_table: bool                      # version is a KNOWN_BUILDS key for this product
    product: Optional[str] = None       # e.g. "e3t_zv902" or "e3t_zv300"

    @property
    def confidence(self) -> str:
        if self.in_table:
            return "verified"            # we have a validated address
        if self.version:
            return "scanner"             # recognised version string, address via scan
        return "unknown"                 # firmware string not readable

    @property
    def summary(self) -> str:
        v = self.version or "unreadable"
        if self.in_table:
            return f"{v} (verified address 0x{self.known_address:X})"
        return f"{v} (no table entry — SELinux address found by scan)"


def classify(version: Optional[str], product: Optional[str] = None) -> FirmwareInfo:
    # KNOWN_BUILDS holds Goggles 3 (e3t_zv902) physical kernel addresses only.
    # Never apply a Goggles 3 physical address to a Goggles N3 kernel.
    g3_table_ok = product in (None, "", "e3t_zv902")
    addr = KNOWN_BUILDS.get(version or "") if g3_table_ok else None
    in_table = bool(g3_table_ok and (version in KNOWN_BUILDS))
    return FirmwareInfo(version=version or None, known_address=addr,
                        in_table=in_table, product=product or None)


def firmware_of(adb, timeout: int = 20) -> Optional[str]:
    """Firmware version like ``'01.00.1400'`` or ``'10.00.67.17'`` from ``getprop``, or None. Read-only.

    Any property whose name contains 'version' and whose value matches NN.NN.NNNN
    is accepted first (matching upstream behaviour). When no NN.NN.NNNN property is
    present — on Goggles 3 ``getprop`` exposes ``ro.dji.build.version`` as NN.NN.NN.NN
    (while ``ro.boot.hw_version`` is hardware PCB revision) — ``ro.dji.build.version``
    is used. If several candidate properties disagree, None is returned rather than a guess.
    """
    values = set(version_props(adb, timeout=timeout).values())
    return values.pop() if len(values) == 1 else None


def version_props(adb, timeout: int = 20) -> Dict[str, str]:
    """Every ``getprop`` property carrying a firmware version, in ``getprop`` order.
    Read-only; ``{}`` if getprop cannot be read."""
    try:
        dump = adb.shell("getprop 2>/dev/null", timeout=timeout)
    except Exception:  # noqa: BLE001
        return {}
    found: Dict[str, str] = {}
    dji_build: Optional[str] = None
    for ln in (dump or "").splitlines():
        m = re.match(r"\s*\[([^\]]*)\]:\s*\[([^\]]*)\]", ln)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if "version" in key and _FW_RE.fullmatch(val):
            found[key] = val
        elif key == _DJI_BUILD_PROP and _DJI_BUILD_RE.fullmatch(val):
            dji_build = val
    if not found and dji_build is not None:
        found[_DJI_BUILD_PROP] = dji_build
    return found


def detect(adb, timeout: int = 20, product: Optional[str] = None) -> FirmwareInfo:
    """Read the firmware and classify it in one call."""
    return classify(firmware_of(adb, timeout=timeout), product=product)


def is_supported(fw: FirmwareInfo, product: Optional[str] = None) -> bool:
    prod = product or fw.product
    if prod and prod in SUPPORTED_BY_PRODUCT:
        return fw.version in SUPPORTED_BY_PRODUCT[prod]
    return fw.version in SUPPORTED_FIRMWARE


def require_supported(fw: FirmwareInfo, product: Optional[str] = None) -> None:
    """Refuse an install on any firmware not in :data:`SUPPORTED_FIRMWARE`.

    Called before the first change to the goggles, so a refusal leaves them as
    they were."""
    prod = product or fw.product
    if is_supported(fw, product=prod):
        return
    from ..core.errors import UnsupportedFirmware
    allowed = SUPPORTED_BY_PRODUCT.get(prod, SUPPORTED_FIRMWARE) if prod else SUPPORTED_FIRMWARE
    supported = ", ".join(allowed)
    if not fw.version:
        raise UnsupportedFirmware(
            "Could not read the goggles' firmware version, so nothing was installed.",
            hint="Reconnect the goggles and try again. If it keeps happening, run "
                 "'opendj check' and share its report.")
    raise UnsupportedFirmware(
        f"Firmware {fw.version} is not supported (supported: {supported}). "
        "Nothing was installed.",
        hint="Use the DJI Fly app or DJI Assistant 2 to put the goggles on a supported "
             "firmware. Nothing on the goggles was changed.")


if __name__ == "__main__":
    assert classify("01.00.1400").confidence == "verified"
    assert classify("01.00.1600").confidence == "scanner"   # target: NOT verified
    assert classify(None).confidence == "unknown"
    assert classify("01.00.1400").known_address == 0x017B6648
    print("firmware self-check OK:", classify("01.00.1400").summary)
    print("target 1600:", classify("01.00.1600").summary)

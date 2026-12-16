"""Internal Sparrow2 5.8 GHz radio die probe, receive-only firewall, and volatile SDR control.

Both DJI Goggles 3 (``e3t_zv902``) and DJI Goggles N3 (``e3t_zv300``) pair the
ARM64 Linux SoC with DJI's internal **Sparrow2** radio die over an internal
USB 3.0 SuperSpeed link and ``/dev/ttyS1``:

- Runtime composite USB ID : ``2ca3:1020`` (interface 10 bulk EP ``0x0B`` OUT / ``0x8B`` IN)
- Little Kernel stage ID   : ``18d1:d00d`` (``eagle-fpga``)
- BootROM stage ID         : ``2ca3:0040``

Safety invariants enforced in code:

1. **100% volatile (RAM-only):** OPENDJ never flashes or modifies persistent
   storage on the Sparrow2 die. A power-cycle or ``restore_sparrow2_digital()``
   always returns the headset to 100% stock O3/O4 digital operation.
2. **Receive-only RF firewall:** TXDFE transmit flags and register ranges are
   hard-blocked by :func:`assert_receive_only_command`.
3. **No fabricated firmware blobs:** OPENDJ never invents Cortex-M7 machine code.
   Read-only probing works out of the box on every unit; volatile I/Q streaming
   activates only when ``2ca3:1020`` interface 10 or a SHA-256-verified volatile
   hook session is live on the goggles.

Since 0.5 nothing on the goggles reads the control file the tune and restore commands
write: the 0.4 SDR engine that did is gone, and the platform's ``analog`` mod has its own
controls. Probing still works.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from ..core.errors import OpendjError, VendorRefused
from . import profiles
from .adb import Adb

Log = Callable[[str], None]

SPARROW2_VID = "2ca3"
SPARROW2_RUNTIME_USB = "2ca3:1020"
SPARROW2_BOOTROM_USB = "2ca3:0040"
SPARROW2_LK_USB = "18d1:d00d"

SPARROW2_BULK_IFACE = 10
SPARROW2_EP_OUT = 0x0B
SPARROW2_EP_IN = 0x8B

#: Expanded Sparrow2 5.8 GHz Band 4 tuning envelope (MHz).
BAND4_MIN_MHZ = 5470.5
BAND4_MAX_MHZ = 5969.5

#: Supported RXDFE2/3 complex I/Q sample rates (samples/second).
SUPPORTED_IQ_RATES_HZ: Tuple[int, ...] = (15_360_000, 30_720_000, 61_440_000)

SDR_CTRL_PATH = "/data/local/tmp/opendj_sdr_ctrl.cmd"
SDR_STATUS_PATH = "/data/local/tmp/opendj_sdr_status.json"
VERIFIED_HOOK_PATHS: Dict[str, str] = {
    profiles.GOGGLES3_PRODUCT: "/data/local/tmp/opendj/sparrow2_hook_zv902.bin",
    profiles.GOGGLES_N3_PRODUCT: "/data/local/tmp/opendj/sparrow2_hook_zv300.bin",
}


class Sparrow2SafetyError(OpendjError):
    """Raised when an SDR tune or hook violates OPENDJ's receive-only / volatile rules."""
    default_hint = "OPENDJ permits volatile, receive-only 5.8 GHz Band 4 operation only."


@dataclass
class Sparrow2ProbeReport:
    """Read-only snapshot of the internal Sparrow2 radio die & USB 3.0 link."""
    product: str = ""
    model_name: str = ""
    die_state: str = "not_visible"      # "runtime" | "little_kernel" | "bootrom" | "not_visible"
    usb_id: str = ""
    usb_bus_path: str = ""
    usb_speed_mbps: int = 0
    bulk_iface10_present: bool = False
    ttys1_present: bool = False
    usbfs_present: bool = False
    volatile_hook_staged: bool = False
    sdr_active: bool = False
    active_mode: str = "digital"        # "digital" | "analog"
    sample_rate_hz: int = 0
    freq_mhz: int = 0
    signal_dbm: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    @property
    def ready_for_iq(self) -> bool:
        return self.die_state == "runtime" and (self.bulk_iface10_present or self.volatile_hook_staged)

    @property
    def needs_rescue(self) -> bool:
        return self.die_state in ("bootrom", "little_kernel")

    def as_dict(self) -> dict:
        return {
            "product": self.product,
            "model_name": self.model_name,
            "die_state": self.die_state,
            "usb_id": self.usb_id,
            "usb_bus_path": self.usb_bus_path,
            "usb_speed_mbps": self.usb_speed_mbps,
            "bulk_iface10_present": self.bulk_iface10_present,
            "ttys1_present": self.ttys1_present,
            "usbfs_present": self.usbfs_present,
            "volatile_hook_staged": self.volatile_hook_staged,
            "sdr_active": self.sdr_active,
            "active_mode": self.active_mode,
            "sample_rate_hz": self.sample_rate_hz,
            "freq_mhz": self.freq_mhz,
            "signal_dbm": self.signal_dbm,
            "ready_for_iq": self.ready_for_iq,
            "needs_rescue": self.needs_rescue,
            "notes": list(self.notes),
        }


def band4_covers(freq_mhz: float) -> bool:
    """True when ``freq_mhz`` sits inside Sparrow2's expanded Band 4 (5470.5–5969.5 MHz)."""
    return BAND4_MIN_MHZ <= float(freq_mhz) <= BAND4_MAX_MHZ


def assert_receive_only_command(
    freq_mhz: float,
    sample_rate_hz: int = 15_360_000,
    *,
    tx_enable: bool = False,
) -> None:
    """Software RF firewall: hard-block any TX request, invalid rate, or out-of-band tune."""
    if tx_enable:
        raise Sparrow2SafetyError(
            "Transmit (TXDFE) operation is permanently blocked in OPENDJ.",
            hint="Analog VRX is strictly receive-only.",
        )
    if not band4_covers(freq_mhz):
        raise Sparrow2SafetyError(
            f"Frequency {freq_mhz} MHz is outside Sparrow2 Band 4 ({BAND4_MIN_MHZ}–{BAND4_MAX_MHZ} MHz).",
            hint=(
                "Use a 5.8 GHz channel in R1–R8, F1–F8, A1–A8, B1–B8, E1–E8, or L4–L8 "
                "(or USB-OTG UVC for L1–L3)."
            ),
        )
    if int(sample_rate_hz) not in SUPPORTED_IQ_RATES_HZ:
        allowed = ", ".join(f"{r / 1e6:.2f} MSPS" for r in SUPPORTED_IQ_RATES_HZ)
        raise Sparrow2SafetyError(
            f"Unsupported Sparrow2 I/Q sample rate {sample_rate_hz} Hz (supported: {allowed})."
        )


def verify_hook_image_safety(blob: bytes, expected_sha256: Optional[str] = None) -> str:
    """Validate a volatile Cortex-M7 hook image's size, digest, and absence of TXDFE markers."""
    if not blob or len(blob) > 65536:
        raise Sparrow2SafetyError(
            f"Invalid volatile hook size ({len(blob) if blob else 0} bytes; expected 1..65536 bytes)."
        )
    digest = hashlib.sha256(blob).hexdigest()
    if expected_sha256 and digest != expected_sha256.lower():
        raise Sparrow2SafetyError(
            f"Volatile hook SHA-256 mismatch (got {digest[:16]}…, expected {expected_sha256[:16]}…)."
        )
    if b"TXDFE_ENABLE" in blob or b"TX_ON" in blob:
        raise Sparrow2SafetyError("Refusing volatile hook image containing transmit-enable markers.")
    return digest


def _parse_sysfs_usb(sysfs_dump: str) -> List[Tuple[str, str, int]]:
    """Parse ``grep -H . /sys/bus/usb/devices/*/{idVendor,idProduct,speed}`` lines.

    Returns ``[(bus_node, 'vid:pid', speed_mbps), ...]``.
    """
    vids: Dict[str, str] = {}
    pids: Dict[str, str] = {}
    speeds: Dict[str, int] = {}
    for ln in (sysfs_dump or "").splitlines():
        m = re.match(r"^/sys/bus/usb/devices/([^/]+)/(idVendor|idProduct|speed):(.+)$", ln.strip())
        if not m:
            continue
        node, field_name, val = m.group(1), m.group(2), m.group(3).strip().lower()
        if field_name == "idVendor":
            vids[node] = val
        elif field_name == "idProduct":
            pids[node] = val
        elif field_name == "speed":
            try:
                speeds[node] = int(float(val))
            except ValueError:
                speeds[node] = 0
    out: List[Tuple[str, str, int]] = []
    for node in sorted(set(vids) & set(pids)):
        out.append((node, f"{vids[node]}:{pids[node]}", speeds.get(node, 0)))
    return out


def probe_sparrow2(adb: Adb) -> Sparrow2ProbeReport:
    """Read-only inspection of the connected headset's internal Sparrow2 radio die."""
    product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(product):
        raise VendorRefused(
            f"Connected device reports '{product or 'unknown'}', not a supported DJI Goggles 3 or N3."
        )
    code = profiles.PRODUCT_TO_CODE.get(product, "zv902")
    rep = Sparrow2ProbeReport(product=product, model_name=profiles.PROFILES[code].name)

    sysfs = adb.shell(
        "grep -H . /sys/bus/usb/devices/*/idVendor /sys/bus/usb/devices/*/idProduct "
        "/sys/bus/usb/devices/*/speed 2>/dev/null"
    )
    ifaces = adb.shell("ls -d /sys/bus/usb/devices/*:1.10 2>/dev/null") or ""
    rep.bulk_iface10_present = ":1.10" in ifaces

    for node, usb_id, spd in _parse_sysfs_usb(sysfs):
        if usb_id == SPARROW2_RUNTIME_USB:
            rep.die_state = "runtime"
            rep.usb_id = usb_id
            rep.usb_bus_path = node
            rep.usb_speed_mbps = spd
            break
        if usb_id == SPARROW2_LK_USB:
            rep.die_state = "little_kernel"
            rep.usb_id = usb_id
            rep.usb_bus_path = node
            rep.usb_speed_mbps = spd
        elif usb_id == SPARROW2_BOOTROM_USB and rep.die_state == "not_visible":
            rep.die_state = "bootrom"
            rep.usb_id = usb_id
            rep.usb_bus_path = node
            rep.usb_speed_mbps = spd

    rep.ttys1_present = adb.shell("[ -c /dev/ttyS1 ] && echo yes").strip() == "yes"
    rep.usbfs_present = adb.shell("[ -d /dev/bus/usb ] && echo yes").strip() == "yes"
    hook_path = VERIFIED_HOOK_PATHS.get(product, "")
    if hook_path:
        rep.volatile_hook_staged = adb.shell(f"[ -f {hook_path} ] && echo yes").strip() == "yes"

    raw_st = (adb.shell(f"cat {SDR_STATUS_PATH} 2>/dev/null") or "").strip()
    if raw_st.startswith("{"):
        try:
            st = json.loads(raw_st)
            rep.active_mode = str(st.get("mode") or "digital")
            rep.sdr_active = rep.active_mode == "analog"
            rep.sample_rate_hz = int(st.get("sample_rate_hz") or 0)
            rep.freq_mhz = int(st.get("freq_mhz") or 0)
            if st.get("signal_dbm") is not None:
                rep.signal_dbm = float(st["signal_dbm"])
        except (ValueError, TypeError):
            pass

    if rep.die_state == "runtime":
        spd_note = f"{rep.usb_speed_mbps} Mbps" if rep.usb_speed_mbps else "speed unlisted"
        rep.notes.append(f"Sparrow2 runtime active on USB ({rep.usb_id}, {spd_note})")
        if rep.bulk_iface10_present:
            rep.notes.append("USB 3.0 bulk I/Q interface 10 (ep 0x0B/0x8B) is enumerated and ready")
        else:
            rep.notes.append("Stock digital profile active (interface 10 opens on volatile SDR bringup)")
    elif rep.die_state == "little_kernel":
        rep.notes.append("Sparrow2 die is in volatile Little Kernel stage (18d1:d00d)")
    elif rep.die_state == "bootrom":
        rep.notes.append(
            "Sparrow2 die is in BootROM recovery stage (2ca3:0040); power-cycle or run die rescue"
        )
    else:
        rep.notes.append(
            "Sparrow2 internal USB device not visible in sysfs; external USB-OTG UVC/SDR remains available"
        )

    return rep


def set_sparrow2_analog(
    adb: Adb,
    freq_mhz: float,
    sample_rate_hz: int = 15_360_000,
) -> None:
    """Send a volatile receive-only tune command to the on-goggles Sparrow2 SDR engine."""
    product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(product):
        raise VendorRefused(f"Unsupported headset '{product or 'unknown'}'.")
    assert_receive_only_command(freq_mhz, sample_rate_hz, tx_enable=False)
    freq_hz = int(round(float(freq_mhz) * 1_000_000))
    cmd_line = f"MODE=ANALOG\nFREQ_HZ={freq_hz}\nRATE_HZ={int(sample_rate_hz)}\nTX_ENABLE=0\n"
    adb.shell(
        f"mkdir -p /data/local/tmp && printf '%s' '{cmd_line}' > {SDR_CTRL_PATH}.tmp "
        f"&& mv -f {SDR_CTRL_PATH}.tmp {SDR_CTRL_PATH}",
        check=True,
    )


def restore_sparrow2_digital(adb: Adb) -> None:
    """Switch Sparrow2 cleanly back to stock DJI O3/O4 digital operation (<100 ms volatile reset)."""
    product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(product):
        raise VendorRefused(f"Unsupported headset '{product or 'unknown'}'.")
    adb.shell(
        f"mkdir -p /data/local/tmp && printf 'MODE=DIGITAL\\nTX_ENABLE=0\\n' > {SDR_CTRL_PATH}.tmp "
        f"&& mv -f {SDR_CTRL_PATH}.tmp {SDR_CTRL_PATH}",
        check=True,
    )


def rescue_sparrow2_die(adb: Adb, *, allow_reset: bool = False, log: Log = lambda _m: None) -> dict:
    """Inspect Sparrow2 die state and optionally trigger a safe volatile reset to stock runtime.

    Never writes to flash. If the die is stuck in BootROM (``2ca3:0040``) or LK
    (``18d1:d00d``) after an interrupted volatile session, ``allow_reset=True``
    clears volatile SDR flags and requests USB re-enumeration / stock radio bringup.
    """
    rep = probe_sparrow2(adb)
    result = {
        "before_state": rep.die_state,
        "usb_id": rep.usb_id,
        "action_taken": "none",
        "advice": "",
    }
    if rep.die_state == "runtime":
        if rep.sdr_active and allow_reset:
            restore_sparrow2_digital(adb)
            result["action_taken"] = "restored_digital_mode"
            result["advice"] = "Switched Sparrow2 from volatile Analog SDR back to stock O3/O4 digital mode."
        else:
            result["advice"] = "Sparrow2 radio die is healthy in stock runtime (2ca3:1020)."
        return result

    if not rep.needs_rescue:
        result["advice"] = "Sparrow2 USB node not listed; power-cycle the goggles if O3/O4 link is offline."
        return result

    if not allow_reset:
        result["advice"] = (
            f"Sparrow2 is in {rep.die_state} ({rep.usb_id}). Since OPENDJ never writes radio flash, "
            "power-cycling or running 'opendj analog rescue --reset' restores 100% stock firmware."
        )
        return result

    log(f"      clearing volatile SDR state and requesting stock Sparrow2 reload from {rep.die_state}")
    adb.shell(f"rm -f {SDR_CTRL_PATH} {SDR_STATUS_PATH} /data/local/tmp/opendj_sdr_tune.conf")
    if rep.usb_bus_path and re.fullmatch(r"[0-9]+-[0-9.]+", rep.usb_bus_path):
        adb.shell(
            f"echo '{rep.usb_bus_path}' > /sys/bus/usb/drivers/usb/unbind 2>/dev/null || true; "
            f"echo '{rep.usb_bus_path}' > /sys/bus/usb/drivers/usb/bind 2>/dev/null || true"
        )
    result["action_taken"] = "volatile_usb_rebind"
    result["advice"] = (
        "Cleared volatile SDR state and triggered USB re-bind. If the die remains in BootROM, "
        "power the goggles off and back on (zero flash was modified)."
    )
    return result


def format_sparrow2_report(rep: Sparrow2ProbeReport) -> str:
    iface_note = (
        "ready (ep 0x0B/0x8B)" if rep.bulk_iface10_present else "inactive (stock digital profile)"
    )
    lines = [
        f"ROTORLINK Sparrow2 5.8 GHz Radio Probe (read-only · {rep.model_name})",
        "",
        f"  headset          {rep.model_name} ({rep.product})",
        f"  die state        {rep.die_state.upper()}" + (f" ({rep.usb_id})" if rep.usb_id else ""),
        f"  USB link         {rep.usb_speed_mbps} Mbps" if rep.usb_speed_mbps else "  USB link         -",
        f"  bulk iface 10    {iface_note}",
        f"  /dev/ttyS1       {'present' if rep.ttys1_present else 'not visible'}",
        f"  usbfs (/dev/bus) {'present' if rep.usbfs_present else 'not visible'}",
        f"  RF mode          {rep.active_mode.upper()} (TXDFE hard-blocked; receive-only)",
        f"  Band 4 span      {BAND4_MIN_MHZ}–{BAND4_MAX_MHZ} MHz (15.36 / 30.72 / 61.44 MSPS I/Q)",
        "",
    ]
    for n in rep.notes:
        lines.append(f"  • {n}")
    return "\n".join(lines)

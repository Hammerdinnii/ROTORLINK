"""Enter service mode over USB: enable the goggles' ADB with one DUML packet.

Stock DJI Goggles 3 expose a vendor USB interface (VID ``0x2CA3`` / PID
``0x0020``) that speaks DUML. OPENDJ sends the documented handshake, confirms
the device really is a Goggles 3, then sends the single "enable ADB" command
(cmd_set ``0x07`` / cmd_id ``0x64`` / payload ``01``). The goggles drop off USB
and re-enumerate exposing an ADB interface; everything after that is plain adb.

Safety rule 1 is enforced here too: a device that is *not* confirmed as zv902 is
never sent the enable packet. The classification/decision logic is a pure
function (:func:`decide`) so it is unit-tested without USB or hardware.

pyusb (the libusb binding) is imported lazily. If it is missing, OPENDJ says so
with a clear install hint instead of failing to import.

Grounded in Shramko Goggles Link / grom-labs toolya (AGPL-3.0).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from ..core.errors import ServiceModeError, UnsupportedModel
from . import duml, profiles

Log = Callable[[str], None]


# --------------------------------------------------------------------------- #
# Pure decision logic (no I/O)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EnableDecision:
    """What to do with a DUML device before sending anything that changes it."""
    send_enable: bool
    model_code: Optional[str]
    reason: str


def decide(bus_name: Optional[str], tags: dict, identity_code: Optional[str]) -> EnableDecision:
    """Decide whether the enable packet may be sent.

    Inputs: the USB product/bus name, the interface ``tags`` map, and the model
    code parsed from the device's identity reply (or None if not read yet).

    Rules:
    - If the identity reply names a non-zv902 model → never enable.
    - Else if USB classification says zv902 (by name) or identity confirmed zv902 → enable.
    - Else (including unclassified USB devices that did not answer zv902) → refuse.
    """
    if identity_code and identity_code != "zv902":
        name = profiles.PROFILES[identity_code].name if identity_code in profiles.PROFILES else identity_code
        return EnableDecision(False, identity_code, f"identity reports {name}, not Goggles 3")
    code, verdict = profiles.classify_usb(bus_name, tags)
    if verdict == "zv902" or identity_code == "zv902":
        return EnableDecision(True, "zv902", "confirmed DJI Goggles 3")
    if verdict == "unknown":
        return EnableDecision(False, None, "unclassified DJI device did not identify as Goggles 3 (zv902)")
    return EnableDecision(False, code, "device is not a DJI Goggles 3")


# --------------------------------------------------------------------------- #
# USB I/O (pyusb / libusb)
# --------------------------------------------------------------------------- #
def _usb():
    try:
        import usb
        import usb.core  # noqa: F401
        import usb.util  # noqa: F401
        return usb
    except Exception as exc:  # noqa: BLE001
        raise ServiceModeError(
            "USB access needs the 'pyusb' package and a libusb backend, which are not available.",
            hint="Install them with:  pip install pyusb   (and libusb/WinUSB drivers; "
                 "see docs/legacy/INSTALL.md)",
        ) from exc


def _backend():
    """The libusb backend from the ``libusb-package`` wheel, if installed.

    That wheel carries its own libusb library, so the packaged Windows/macOS app
    needs no separate libusb install. None (pyusb's own search) when absent."""
    try:
        import libusb_package
    except ImportError:
        return None
    try:
        return libusb_package.get_libusb1_backend()
    except Exception:  # noqa: BLE001 - fall back to pyusb's own search
        return None


def usb_status() -> Tuple[bool, str]:
    """(usable, description) of USB access, for ``opendj doctor``. Sends nothing."""
    try:
        _usb()
    except ServiceModeError:
        return False, "pyusb is not installed"
    backend = _backend()
    if backend is not None:
        return True, "pyusb with the bundled libusb"
    try:
        import usb.backend.libusb1 as libusb1
        if libusb1.get_backend() is not None:
            return True, "pyusb with the system libusb"
    except Exception:  # noqa: BLE001
        pass
    return False, "pyusb is installed but no libusb library was found"


def _find(usb, **kwargs):
    """``usb.core.find`` with a missing libusb backend reported like a missing pyusb."""
    backend = _backend()
    if backend is not None:
        kwargs.setdefault("backend", backend)
    try:
        return usb.core.find(**kwargs)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "NoBackendError":
            raise ServiceModeError(
                "USB access needs a libusb backend, which was not found.",
                hint="Install libusb (Windows: the WinUSB driver via Zadig); see docs/legacy/INSTALL.md.",
            ) from exc
        raise


@dataclass
class DumlDevice:
    """A detected stock DUML device (presence only; nothing has been sent)."""
    bus_name: Optional[str]
    serial: Optional[str]
    tags: dict


#: The interface subclass of ROTORLINK's USB mode (control 0, control 1, video: contract/device.json usb).
ROTORLINK_SUBCLASS = 0x54


def in_rotorlink_mode(tags: dict) -> bool:
    """The goggles run ROTORLINK's USB mode: ADB is on already, and the DUML enable would
    reconfigure USB and end the mode, so nothing may be sent."""
    return "rotorlink" in tags.values()


def _iface_tags(usb, dev) -> dict:
    """Best-effort interface tag map from the active configuration descriptors."""
    tags = {}
    try:
        cfg = dev.get_active_configuration()
    except Exception:  # noqa: BLE001
        return tags
    for intf in cfg:
        cls, sub, proto = intf.bInterfaceClass, intf.bInterfaceSubClass, intf.bInterfaceProtocol
        if cls == 0xE0:
            tag = "rndis"
        elif cls == 0x08:
            tag = "storage"
        elif cls == 0xFF and (sub, proto) == (0x42, 0x01):
            tag = "adb"
        elif cls == 0xFF and sub == ROTORLINK_SUBCLASS:
            tag = "rotorlink"
        elif cls == 0xFF:
            tag = "bulk"
        else:
            tag = "other"
        tags.setdefault(intf.bInterfaceNumber, tag)
    return tags


def probe() -> List[DumlDevice]:
    """List stock DUML goggles present on USB. **Sends nothing** — enumeration only."""
    usb = _usb()
    out: List[DumlDevice] = []
    for dev in _find(usb, find_all=True, idVendor=duml.VID, idProduct=duml.PID) or []:
        name = serial = None
        try:
            name = usb.util.get_string(dev, dev.iProduct) if dev.iProduct else None
        except Exception:  # noqa: BLE001
            pass
        try:
            serial = usb.util.get_string(dev, dev.iSerialNumber) if dev.iSerialNumber else None
        except Exception:  # noqa: BLE001
            pass
        out.append(DumlDevice(bus_name=name, serial=serial, tags=_iface_tags(usb, dev)))
    return out


def _read_until_reply(dev, ep_in, expect: bytes, tries: int = 8, timeout_ms: int = 300) -> bytes:
    buf = bytearray()
    for _ in range(tries):
        try:
            chunk = dev.read(ep_in, 4096, timeout=timeout_ms)
        except Exception:  # noqa: BLE001 - timeout is normal while the device thinks
            continue
        if chunk:
            buf.extend(bytes(chunk))
            if expect in bytes(buf):
                break
    return bytes(buf)


def enable_adb(bus_name: Optional[str] = None, settle_s: float = 8.0, log: Log = print) -> str:
    """Send the DUML handshake + enable packet to a connected Goggles 3.

    Returns the confirmed model code (``'zv902'``) on success. Raises
    :class:`UnsupportedModel` if the device is not a Goggles 3 (no enable sent),
    :class:`~opendj.device.profiles.TwoGoggles` if multiple candidate goggles are
    present, or :class:`ServiceModeError` if USB is unavailable or no device answers.
    """
    usb = _usb()
    raw = _find(usb, find_all=True, idVendor=duml.VID, idProduct=duml.PID)
    devs = list(raw) if raw is not None else []
    if not devs:
        raise ServiceModeError("No DJI DUML device (2CA3:0020) is on USB.")

    inspected = []
    for d in devs:
        d_name = d_serial = None
        try:
            d_name = usb.util.get_string(d, d.iProduct) if getattr(d, "iProduct", 0) else None
        except Exception:  # noqa: BLE001
            pass
        if d_name is None and len(devs) == 1:
            d_name = bus_name
        try:
            d_serial = usb.util.get_string(d, d.iSerialNumber) if getattr(d, "iSerialNumber", 0) else None
        except Exception:  # noqa: BLE001
            pass
        d_tags = _iface_tags(usb, d)
        _, verdict = profiles.classify_usb(d_name, d_tags)
        inspected.append((d, d_name, d_serial, d_tags, verdict))

    if any(in_rotorlink_mode(item[3]) for item in inspected):
        for item in inspected:
            try:
                usb.util.dispose_resources(item[0])
            except Exception:  # noqa: BLE001
                pass
        raise ServiceModeError(
            "The goggles are in ROTORLINK's USB mode, where ADB is already on. Nothing was sent.",
            hint="Check that adb lists them ('adb devices'); restarting the goggles leaves the mode.")
    candidates = [item for item in inspected if item[4] in ("zv902", "unknown")]
    if len(candidates) > 1:
        labels = [c[2] or c[1] or f"usb#{i + 1}" for i, c in enumerate(candidates)]
        for item in inspected:
            try:
                usb.util.dispose_resources(item[0])
            except Exception:  # noqa: BLE001
                pass
        raise profiles.TwoGoggles(labels)
    if not candidates:
        _, d_name, _, d_tags, _ = inspected[0]
        pre = decide(d_name, d_tags, identity_code=None)
        for item in inspected:
            try:
                usb.util.dispose_resources(item[0])
            except Exception:  # noqa: BLE001
                pass
        raise UnsupportedModel(f"Connected DJI device is not a Goggles 3 ({pre.reason}). Nothing was sent.")

    dev, name, _serial, tags, _ = candidates[0]
    for item in inspected:
        if item[0] is not dev:
            try:
                usb.util.dispose_resources(item[0])
            except Exception:  # noqa: BLE001
                pass

    plan = duml.enable_plan()
    try:
        try:
            dev.get_active_configuration()
        except Exception:  # noqa: BLE001
            try:
                dev.set_configuration()
            except Exception:  # noqa: BLE001 - already configured is fine
                pass

        identity_code: Optional[str] = None
        sent = False
        access_denied_ifaces: List[int] = []
        for idx, port in enumerate(plan["ports"]):
            try:
                if dev.is_kernel_driver_active(port.iface):
                    dev.detach_kernel_driver(port.iface)
            except Exception:  # noqa: BLE001 - not all platforms/ifaces support this
                pass

            # Safety rule 1: ask for identity first and parse the model. If this
            # endpoint will not even take that write, it is not the DUML pipe on
            # this unit: move on to the documented fallback interface instead of
            # sending the handshake into a dead endpoint.
            try:
                dev.write(port.ep_out, duml.identity_pkt(), timeout=300)
            except Exception as exc:  # noqa: BLE001
                err_txt = str(exc).lower()
                if (getattr(exc, "errno", None) == 13
                        or "access denied" in err_txt
                        or "insufficient permissions" in err_txt):
                    access_denied_ifaces.append(port.iface)
                log(f"      iface {port.iface} (ep 0x{port.ep_out:02X}) did not accept a write "
                    f"({exc}); trying the next interface")
                continue
            reply = b""
            try:
                reply = _read_until_reply(dev, port.ep_in, duml.EXPECT)
                identity_code = duml.parse_identity(reply) or duml.parse_version(reply)[0]
                if isinstance(identity_code, str):
                    identity_code = profiles.code_of(identity_code)
            except Exception:  # noqa: BLE001 - some firmware won't answer identity; name-gate still applies
                identity_code = None

            if idx > 0 and access_denied_ifaces and not reply:
                log(f"      fallback iface {port.iface} accepted write but gave no DUML reply after "
                    f"permission denial on iface {access_denied_ifaces[0]}; skipping silent pipe")
                continue

            decision = decide(name, tags, identity_code)
            log(f"      service-mode decision on iface {port.iface}: "
                f"{'enable' if decision.send_enable else 'refuse'} ({decision.reason})")
            if not decision.send_enable:
                raise UnsupportedModel(f"Not sending the enable packet: {decision.reason}.")

            # Handshake, then the documented enable (cmd 0x64).
            for pkt in plan["handshake"]:
                try:
                    dev.write(port.ep_out, pkt, timeout=300)
                except Exception:  # noqa: BLE001
                    pass
            try:
                dev.write(port.ep_out, plan["enable"], timeout=500)
                log(f"      enable packet sent on iface {port.iface} (ep 0x{port.ep_out:02X})")
            except Exception:  # noqa: BLE001 - the device may already be dropping off USB
                pass
            sent = True
            break
        if not sent:
            if access_denied_ifaces:
                import sys
                iface_no = access_denied_ifaces[0]
                if sys.platform == "darwin":
                    hint = (
                        "Close DJI Assistant 2 / Android File Transfer if open, or enable developer "
                        "mode once in Terminal with: "
                        "sudo /Applications/ROTORLINK.app/Contents/MacOS/ROTORLINK check "
                        "(once on, the ROTORLINK app connects normally over ADB without sudo)."
                    )
                elif sys.platform.startswith("win"):
                    hint = (
                        "Install the WinUSB driver on the Goggles 3 DUML interface using Zadig "
                        "(see docs/legacy/INSTALL.md)."
                    )
                else:
                    hint = (
                        "Add a udev rule for USB vendor 2ca3 or run the one-time enable with sudo "
                        "(see docs/legacy/INSTALL.md)."
                    )
                raise ServiceModeError(
                    f"USB permission denied on DJI Goggles 3 interface {iface_no} "
                    "(could not send developer-mode enable).",
                    hint=hint,
                )
            raise ServiceModeError("The goggles did not accept DUML packets on any known USB interface.")
    finally:
        try:
            usb.util.dispose_resources(dev)
        except Exception:  # noqa: BLE001
            pass

    # The goggles now re-enumerate with an ADB interface; give USB time to settle.
    time.sleep(settle_s)
    return "zv902"

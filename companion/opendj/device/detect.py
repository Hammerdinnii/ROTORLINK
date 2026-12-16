"""High-level goggles detection and the service-mode bring-up step.

:func:`detect` is a **read-only** snapshot the GUI/CLI/dashboard show: is a
device present, over which transport (plain USB/DUML, or ADB already enabled),
which model, which firmware, and the SELinux state. Nothing is sent that changes
the device.

:func:`ensure_developer_mode` is the one step that *does* act: if a stock
Goggles 3 is on USB but ADB is not up yet, it sends the enable packet
(:mod:`opendj.device.usb_link`) and waits for the adb device to appear. Deploy
calls it; detection never does.
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..core.errors import DeviceNotFound, ServiceModeError, ToolNotFound, UnsupportedModel
from . import firmware as fw_mod
from . import profiles, selinux, usb_link
from .adb import Adb, find_adb

Log = Callable[[str], None]


@dataclass
class DeviceState:
    """A snapshot of what is connected. JSON-serialisable for the dashboard."""
    present: bool = False
    transport: Optional[str] = None            # "adb" | "duml" | None
    model_code: Optional[str] = None
    model_name: Optional[str] = None
    product: Optional[str] = None              # ro.product.device (adb only)
    firmware_version: Optional[str] = None
    firmware_confidence: Optional[str] = None  # verified | scanner | unknown
    selinux: Optional[str] = None              # enforcing | permissive | None
    adb_ready: bool = False                    # a Goggles 3 answers adb (e3t_zv902)
    service_mode_needed: bool = False          # stock on USB, ADB not up yet
    supported: bool = False                    # OPENDJ can work with it
    serial: Optional[str] = None
    bus_name: Optional[str] = None
    adb_available: bool = True                 # the adb executable was found
    usb_available: bool = True                 # pyusb/libusb is importable
    detail: str = "No goggles detected."

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def detect(adb_path: Optional[str] = None, log: Log = lambda *_: None) -> DeviceState:
    """Read-only snapshot of the connected goggles (if any)."""
    st = DeviceState()

    # 1) Is a supported DJI headset (Goggles 3 or Goggles N3) already reachable over adb?
    adb: Optional[Adb] = None
    try:
        adb = Adb(find_adb(adb_path))
        adb.start_server()
        found = [
            (serial, prod)
            for serial, state in adb.devices()
            if state == "device" and (prod := adb.product_of(serial)) in profiles.SUPPORTED_PRODUCTS
        ]
        if len(found) > 1:
            err = profiles.TwoGoggles([s for s, _ in found])
            st.present = True
            st.transport = "adb"
            st.supported = False
            st.detail = f"{err.message} {err.hint}"
            return st
        if len(found) == 1:
            serial, prod = found[0]
            code = profiles.PRODUCT_TO_CODE.get(prod, "zv902")
            prof = profiles.PROFILES[code]
            st.present = True
            st.transport = "adb"
            st.adb_ready = True
            st.supported = True
            st.model_code = code
            st.model_name = prof.name
            st.product = prod
            st.serial = serial
            dev_adb = Adb(adb.adb, serial=serial)
            info = fw_mod.detect(dev_adb, product=prod)
            st.firmware_version = info.version
            st.firmware_confidence = info.confidence
            try:
                st.selinux = selinux.read_state(dev_adb)
            except Exception:  # noqa: BLE001
                st.selinux = None
            st.detail = (f"{prof.name} ready (developer mode on). Firmware "
                         f"{info.summary}; SELinux {st.selinux or 'unknown'}.")
            return st
    except ToolNotFound:
        st.adb_available = False
    except Exception as exc:  # noqa: BLE001 - adb hiccups shouldn't block USB probing
        log(f"adb probe: {exc}")

    # 2) Is a stock DUML goggles on USB (ADB not yet enabled)?
    try:
        devs = usb_link.probe()
    except ServiceModeError:
        st.usb_available = False
        devs = []
    except Exception as exc:  # noqa: BLE001
        log(f"usb probe: {exc}")
        devs = []

    if devs:
        classified = [(d, *profiles.classify_usb(d.bus_name, d.tags)) for d in devs]
        candidates = [(d, code, verdict) for d, code, verdict in classified
                      if verdict in ("zv902", "unknown") or code == "zv300"]
        if len(candidates) > 1:
            labels = [d.serial or d.bus_name or f"usb#{i + 1}" for i, (d, _, _) in enumerate(candidates)]
            err = profiles.TwoGoggles(labels)
            st.present = True
            st.transport = "duml"
            st.supported = False
            st.detail = f"{err.message} {err.hint}"
            return st
        d, code, verdict = candidates[0] if candidates else classified[0]
        st.present = True
        st.transport = "duml"
        st.bus_name = d.bus_name
        st.serial = d.serial
        st.model_code = code
        st.model_name = (profiles.PROFILES[code].name if code else "DJI device (unclassified)")
        if usb_link.in_rotorlink_mode(d.tags):
            st.service_mode_needed = False
            st.supported = True
            st.detail = ("DJI Goggles 3 in ROTORLINK's USB mode, but adb does not see them yet. "
                         "Nothing will be sent over DUML; check 'adb devices', or restart the goggles.")
        elif verdict == "zv902":
            st.service_mode_needed = True
            st.supported = True
            st.detail = ("DJI Goggles 3 on USB (stock). OPENDJ will enable developer mode "
                         "when you install a plugin.")
        elif code == "zv300":
            st.service_mode_needed = False
            st.supported = True
            st.detail = ("DJI Goggles N3 on USB (stock). Start an ADB root session on N3 first; "
                         "OPENDJ never sends Goggles 3 DUML 0x64 packets to N3.")
        elif verdict == "unknown":
            st.service_mode_needed = True
            st.supported = True
            st.detail = ("DJI device on USB (stock). OPENDJ will confirm it is a Goggles 3 "
                         "before enabling developer mode.")
        else:
            st.supported = False
            st.detail = (f"{st.model_name} on USB — not supported by this version "
                         f"(Goggles 3 and Goggles N3 only). Nothing will be sent to it.")
        return st

    # 3) Nothing.
    if not st.adb_available and not st.usb_available:
        st.detail = ("Neither adb nor USB access is available yet. Install Android "
                     "platform-tools and the USB backend (see docs/legacy/INSTALL.md).")
    elif not st.adb_available:
        st.detail = "adb was not found. Install Android platform-tools (see docs/legacy/INSTALL.md)."
    return st


def ensure_developer_mode(adb: Adb, state: Optional[DeviceState] = None,
                          log: Log = print, timeout_s: float = 40.0) -> Adb:
    """Guarantee an adb-ready Goggles 3, entering service mode first if needed.

    Returns an :class:`Adb` bound to the goggles' serial. Raises
    :class:`DeviceNotFound` / :class:`ServiceModeError` / ``UnsupportedModel`` /
    :class:`~opendj.device.profiles.TwoGoggles`.
    """
    # Already up?
    try:
        serial = adb.find_goggles()
        adb.serial = serial
        log(f"      developer mode already on (serial {serial})")
        return adb
    except profiles.TwoGoggles:
        raise                          # never guess which of two goggles to act on
    except Exception:  # noqa: BLE001 - not up over adb (yet): enable it over USB
        pass

    log("      enabling developer mode over USB (service mode)...")
    bus_name = state.bus_name if state else None
    usb_link.enable_adb(bus_name=bus_name, log=log)     # sends the gated enable packet

    # Wait for the adb device to appear and pass the e3t_zv902 gate. While the
    # goggles re-enumerate and adbd boots, getprop can come back empty (reads as
    # "not a Goggles 3") or time out, and another adb device may be attached:
    # keep polling until the deadline rather than failing on the first miss.
    adb.start_server()
    deadline = time.monotonic() + timeout_s
    last: Optional[Exception] = None
    while time.monotonic() < deadline:
        try:
            serial = adb.find_goggles()
            adb.serial = serial
            log(f"      developer mode is up (serial {serial})")
            return adb
        except profiles.TwoGoggles:
            raise
        except (DeviceNotFound, UnsupportedModel, subprocess.SubprocessError, OSError) as exc:
            last = exc
        time.sleep(1.0)
    if isinstance(last, UnsupportedModel):
        raise last
    raise ServiceModeError("Developer mode did not come up after enabling it over USB.")


if __name__ == "__main__":
    # Safe to run anywhere: with no hardware it reports "nothing detected".
    s = detect()
    print("detect():", s.detail)
    print("  present=%s transport=%s adb=%s usb=%s" %
          (s.present, s.transport, s.adb_available, s.usb_available))

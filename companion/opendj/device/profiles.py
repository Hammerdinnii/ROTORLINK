"""Device registry: which DJI goggles OPENDJ may touch, and how.

The single source of truth for model tables. Pure data and lookups — no USB, no
adb, no device I/O. Every other module imports model facts from here and keeps
no list of its own.

**Device-safety rule 1.** Service mode (DUML cmd 0x64) and the Goggles 3
handshake are allowed only for a device identified as ``zv902`` (DJI Goggles 3).
Everything else is refused for service mode. Goggles 2 / Integra are marked for
a separate "bridge" path that this release does not implement.

Ported from Shramko Goggles Link ``orchestrator/device_profiles.py`` (AGPL-3.0),
which in turn credits Zethrus for the conservative-registry idea.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.errors import TwoGogglesError

ROADMAP = "https://github.com/hammerdinnii/rotorlink"


@dataclass(frozen=True)
class Profile:
    """One known model.

    ``path``:
      ``receiver`` — service mode, then adb and the ROTORLINK platform (Goggles 3);
      ``bridge``   — DJI Virtual Flight path, no service mode (not implemented);
      ``refused``  — nothing beyond identification is ever sent.
    ``service_mode_allowed`` gates the DUML 0x64 enable + the adb gate.
    ``why`` is one calm line for the user.
    """
    code: str
    name: str
    path: str
    service_mode_allowed: bool
    supported: bool
    why: str = ""


PROFILES = {
    "zv902": Profile("zv902", "DJI Goggles 3", "receiver", True, True),
    "zv901": Profile("zv901", "DJI Goggles Integra", "bridge", False, False,
                     "Goggles Integra is not supported yet; follow progress: " + ROADMAP),
    "zv900": Profile("zv900", "DJI Goggles 2", "bridge", False, False,
                     "Goggles 2 is not supported yet; follow progress: " + ROADMAP),
    "zv300": Profile("zv300", "DJI Goggles N3", "standalone", False, True,
                     "Goggles N3 is supported over ADB root (standalone menu, fonts, Analog VRX & backup)."),
}

SUPPORTED_TEXT = "This version of ROTORLINK supports DJI Goggles 3 (zv902) and DJI Goggles N3 (zv300)."

#: ``ro.product.device`` of a Goggles 3 — required for G3 DUML service mode & Eyepiece Sim Display.
GOGGLES3_PRODUCT = "e3t_zv902"

#: ``ro.product.device`` of a Goggles N3 — supported over ADB root for standalone, SDR & backup.
GOGGLES_N3_PRODUCT = "e3t_zv300"

#: All ``ro.product.device`` strings ROTORLINK accepts over ADB.
SUPPORTED_PRODUCTS = (GOGGLES3_PRODUCT, GOGGLES_N3_PRODUCT)

PRODUCT_TO_CODE = {
    GOGGLES3_PRODUCT: "zv902",
    GOGGLES_N3_PRODUCT: "zv300",
}


def is_supported_product(product: str) -> bool:
    """True when ``ro.product.device`` names a supported DJI headset."""
    return (product or "").strip() in SUPPORTED_PRODUCTS


class TwoGoggles(TwoGogglesError):
    """More than one supported DJI goggles on USB and none chosen explicitly.

    An :class:`~opendj.core.errors.OpendjError`, so front ends show its
    message and recovery hint instead of a generic failure."""

    def __init__(self, names):
        self.names = list(names)
        super().__init__("Two or more DJI goggles are connected (" + ", ".join(self.names) + ").")


def code_of(device_id) -> "str | None":
    """Model code (e.g. ``'zv902'``) found in a device id / product / version string.

    Ambiguous strings (more than one model named) never resolve, to avoid acting
    on a conflicting identity.
    """
    if not device_id:
        return None
    low = str(device_id).lower()
    hits = [code for code in PROFILES if code in low]
    return hits[0] if len(hits) == 1 else None


def _unknown(device_id) -> Profile:
    shown = device_id or "no identity"
    return Profile("", f"unknown device ({shown})", "refused", False, False,
                   f"ROTORLINK does not recognise device {shown}, so nothing is sent to it.")


def lookup(device_id) -> Profile:
    """Profile for an id such as ``'e3t_zv902'`` or a ``</dji>`` id attribute.

    Unknown / empty / ambiguous ids yield a refused profile (empty code).
    """
    code = code_of(device_id)
    return PROFILES[code] if code else _unknown(device_id)


def model_names() -> dict:
    """``code -> marketing name`` for display tables."""
    return {code: p.name for code, p in PROFILES.items()}


# --------------------------------------------------------------------------- #
# USB-descriptor classification (before any packet is sent)
# --------------------------------------------------------------------------- #
# Goggles 2 / Integra (ZV900/ZV901) expose MI_00 RNDIS + MI_02 mass storage;
# Goggles 3 exposes MI_00 serial + MI_02 ADB in service mode, but in *stock*
# mode some Goggles 3 firmware shows the same RNDIS+storage layout as the
# Integra. So the bus/product *name* decides zv902, and the adb gate
# (getprop e3t_zv902) is the real guard — never the interface layout alone.
def _name_code(bus_name) -> "str | None":
    low = (bus_name or "").split("-")[0].lower().replace(" ", "").replace("_", "")
    if "integra" in low:
        return "zv901"
    if "n3" in low:
        return "zv300"
    if re.search(r"goggles3(?!\d)", low):
        return "zv902"
    if re.search(r"goggles2(?!\d)", low):
        return "zv900"
    return None


def classify_usb(bus_name, tags: dict):
    """``(code, verdict)`` for one DJI USB device before any packet is sent.

    ``tags`` maps interface number -> tag ('rndis', 'storage', 'adb', ...).
    ``verdict``:
      ``'zv902'``     — Goggles 3 by name (layout not checked; see note above);
      ``'not_zv902'`` — another model by name or by the bridge layout; send nothing;
      ``'unknown'``   — may receive only the identity request (00/ff).
    """
    code = _name_code(bus_name)
    bridge_layout = tags.get(0) == "rndis" or tags.get(2) == "storage"
    if code == "zv902":
        return code, "zv902"
    if bridge_layout or code:
        return code, "not_zv902"
    return None, "unknown"


def dispatch(verdict: str) -> str:
    """Which launcher path a device takes from its ``classify_usb`` verdict.

    ``'receiver'`` for a Goggles 3 (or an unclassifiable device, which the
    receiver path then asks for its identity and refuses unless it answers
    zv902); ``'refused'`` for anything known not to be a Goggles 3.
    """
    return "receiver" if verdict in ("zv902", "unknown") else "refused"


if __name__ == "__main__":
    assert code_of("e3t_zv902") == "zv902"
    assert code_of("E3T ZV900") == "zv900"
    assert code_of("zv902 zv900") is None            # ambiguous
    assert lookup("e3t_zv902").service_mode_allowed is True
    assert lookup("e3t_zv900").service_mode_allowed is False
    assert classify_usb("Goggles3-ABC", {}) == ("zv902", "zv902")
    assert classify_usb("Integra-ABC", {0: "rndis"}) == ("zv901", "not_zv902")
    assert classify_usb(None, {0: "rndis"}) == (None, "not_zv902")
    assert classify_usb(None, {}) == (None, "unknown")
    print("profiles self-check OK")

"""Platform values the Companion needs, copied from ``contract/device.json`` and
``contract/firmware.json``.

The packaged Companion ships without the source tree, so the values live here;
``tests/test_platform.py`` compares them with the contract whenever the checkout has it.
"""
from __future__ import annotations

VENDOR_MOUNT = "/vendor"
VENDOR_ROOT = "/vendor/rotorlink"
CURRENT = "/vendor/rotorlink/current"
BOOT_RC = "/vendor/rotorlink/boot.rc"
DATA_ROOT = "/data/rotorlink"
RUN = "/data/rotorlink/run"
LEGACY_NATARTOS = "/vendor/natartos"

RLD = f"{CURRENT}/bin/rld"
RELOAD_REQ = f"{RUN}/reload.req"
#: init.session_domain: ``su`` may ``runcon`` into it only while SELinux is permissive
SESSION_DOMAIN = "u:r:dji_services:s0"

#: firmware.json: tried on every firmware; the enforce byte is written only where the
#: 32-bit word matches a signature
SELINUX_STATE = ("0x17b6648", "0x17e6888")
SELINUX_ENFORCE_OFFSET = 1
SELINUX_SIGNATURE = ("0x01000100", "0x01000000")
#: ro.dji.build.version → formal firmware version (firmware.json ``build``)
FIRMWARE_BUILDS = {"10.00.67.17": "01.00.1600"}

#: The base path the web app is built for (``./rl web --build --base=/ROTORLINK``).
WEB_BASE = "/ROTORLINK"

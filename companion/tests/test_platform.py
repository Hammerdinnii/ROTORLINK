"""The Companion's copy of platform values matches the repository's contract."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from opendj.media import pcdisplay
from opendj.platform import contract as c
from opendj.platform import link

CONTRACT = Path(__file__).resolve().parents[2] / "contract"


def _load(name: str) -> dict:
    p = CONTRACT / name
    if not p.is_file():
        pytest.skip(f"no {name} in this checkout")
    return json.loads(p.read_text(encoding="utf-8"))


def test_paths_match_device_json():
    d = _load("device.json")
    paths, files = d["paths"], d["files"]
    assert c.VENDOR_MOUNT == paths["vendor_mount"]
    assert c.VENDOR_ROOT == paths["vendor_root"]
    assert c.CURRENT == paths["current"]
    assert c.BOOT_RC == paths["boot_rc"]
    assert c.DATA_ROOT == paths["data_root"]
    assert c.RLD == f"{paths['current']}/{files['rld']}"
    assert c.LINK == f"{paths['current']}/{files['link']}"


def test_link_values_match_the_contract():
    limits = _load("device.json")["limits"]
    assert link.PAYLOAD_MAX == limits["link_payload_max"]
    assert link.STREAM_CHUNK == limits["link_stream_chunk"]
    assert link.READY_MAX_MS == limits["link_ready_max_ms"]
    assert pcdisplay.USB_LINK_PROTOCOL == _load("device.json")["usb"]["link_protocol"]
    proto = CONTRACT / "rotorlink-control.proto"
    if proto.is_file():
        versions = re.findall(r"PROTOCOL_V(\d+) =", proto.read_text(encoding="utf-8"))
        assert link.PROTOCOL == max(map(int, versions))


def test_selinux_and_builds_match_firmware_json():
    f = _load("firmware.json")
    goggles3 = f["platforms"]["zv902"]
    assert list(c.SELINUX_STATE) == goggles3["selinux_state"]
    assert c.SELINUX_ENFORCE_OFFSET == f["selinux_enforce_offset"]
    assert list(c.SELINUX_SIGNATURE) == f["selinux_signature"]
    builds = {e["build"]: v for v, e in goggles3["firmware"].items() if e.get("build")}
    assert c.FIRMWARE_BUILDS == builds


def test_legacy_cleanup_never_names_the_platform_or_system():
    from opendj.platform import legacy

    named = legacy.VENDOR_FILES + legacy.VENDOR_DIRS + legacy.DATA_DIRS + legacy.DATA_FILES
    platform = (c.VENDOR_ROOT, c.CURRENT, c.BOOT_RC, c.DATA_ROOT)
    for p in named:
        assert not p.startswith("/system")
        assert p not in platform and not p.startswith(c.CURRENT + "/")
        assert not p.startswith(c.DATA_ROOT + "/") and not p.startswith(c.VENDOR_ROOT + "/v")
        assert "*" not in p and ".." not in p

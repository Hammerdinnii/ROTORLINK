"""The Companion's copy of platform values matches the repository's contract."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendj.platform import contract as c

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
    assert c.RUN == paths["run"]
    assert c.LEGACY_NATARTOS == paths["legacy_natartos"]
    assert c.RLD == f"{paths['current']}/{files['rld']}"
    assert c.RELOAD_REQ == f"{paths['run']}/{files['reload_req']}"
    assert c.SESSION_DOMAIN == d["init"]["session_domain"]


def test_selinux_and_builds_match_firmware_json():
    f = _load("firmware.json")
    assert list(c.SELINUX_STATE) == f["selinux_state"]
    assert c.SELINUX_ENFORCE_OFFSET == f["selinux_enforce_offset"]
    assert list(c.SELINUX_SIGNATURE) == f["selinux_signature"]
    builds = {e["build"]: v for v, e in f["firmware"].items() if e.get("build")}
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

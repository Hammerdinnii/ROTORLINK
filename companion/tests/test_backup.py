"""Tests for double-verified partition backup, offline/live verification, and 9-gate safe restore."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from pathlib import Path
from typing import Dict

import pytest

from opendj.__main__ import main
from opendj.core.config import AppPaths, Config
from opendj.core.errors import BackupError, VendorRefused
from opendj.core.events import EventBus
from opendj.device import backup as bk
from opendj.device.detect import DeviceState
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.context import PluginContext


class PartitionFakeAdb:
    """In-memory ADB fake modeling /dev/block/by-name partitions, mounts, staging, and dd."""

    def __init__(
        self,
        product: str = "e3t_zv902",
        fw: str = "01.00.1400",
        serial: str = "UNIT-G3-0001",
    ):
        self.adb = "fake-adb"
        self.product = product
        self.fw = fw
        self.serial = serial
        self.kernel = "4.14.180-dji"
        self.mounts = "/dev/block/mmcblk0p5 /vendor ext4 rw,relatime 0 0\n"
        self.partitions: Dict[str, bytearray] = {
            "boot_a": bytearray(b"BOOT_HEADER_V1" + b"\x11" * 4082),
            "vendor_a": bytearray(b"VENDOR_EXT4_V1" + b"\x22" * 8178),
            "system_a": bytearray(b"SYSTEM_VERITY_" + b"\x33" * 4082),
            "userdata": bytearray(b"USER_PRIVATE__" + b"\x44" * 4082),
        }
        self.dev_map = {
            "boot_a": "/dev/block/mmcblk0p3",
            "vendor_a": "/dev/block/mmcblk0p5",
            "system_a": "/dev/block/mmcblk0p4",
            "userdata": "/dev/block/mmcblk0p9",
        }
        self.tmp_files: Dict[str, bytes] = {}
        self.mutate_during_read = False
        self.corrupt_staged_push = False
        self.dd_writes = 0
        self.cmds = []

    def _by_dev(self, dev: str) -> str:
        for name, d in self.dev_map.items():
            if d == dev:
                return name
        return ""

    def push(self, local, remote: str) -> None:
        data = Path(local).read_bytes()
        if self.corrupt_staged_push:
            data = b"CORRUPTED" + data[9:]
        self.tmp_files[remote] = data

    def exec_out(self, cmd: str, timeout: int = 120) -> bytes:
        self.cmds.append(cmd)
        m = re.search(r"dd if=(\S+)", cmd)
        if not m:
            return b""
        pname = self._by_dev(m.group(1))
        if not pname:
            return b""
        out = bytes(self.partitions[pname])
        if self.mutate_during_read:
            self.partitions[pname][0] ^= 0xFF
        return out

    def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
        self.cmds.append(cmd)
        c = cmd.strip()
        if c.startswith("getprop ro.product.device"):
            return self.product
        if c.startswith("getprop ro.serialno"):
            return self.serial
        if c.startswith("getprop ro.boot.serialno"):
            return self.serial
        if c.startswith("uname -r"):
            return self.kernel
        if c.startswith("getprop"):
            return f"[ro.fw.version]: [{self.fw}]\n"
        if c.startswith("ls -l /dev/block/by-name"):
            return "\n".join(
                f"lrwxrwxrwx 1 root root 21 2026-01-01 00:00 {name} -> {dev}"
                for name, dev in self.dev_map.items()
            )
        if c.startswith("cat /proc/partitions"):
            lines = ["major minor  #blocks  name"]
            for name, dev in self.dev_map.items():
                kb = len(self.partitions[name]) // 1024
                lines.append(f" 179   1   {kb} {dev.rsplit('/', 1)[-1]}")
            return "\n".join(lines)
        if c.startswith("blockdev --getsize64 "):
            target = c.split()[2]
            pname = self._by_dev(target)
            return str(len(self.partitions[pname])) if pname else ""
        if c.startswith("cat /proc/mounts"):
            return self.mounts
        if c == "mount -o remount,ro /vendor":
            self.mounts = self.mounts.replace(" rw,", " ro,")
            return ""
        if c.startswith("sha256sum "):
            target = c.split()[1]
            if target in self.tmp_files:
                h = hashlib.sha256(self.tmp_files[target]).hexdigest()
                return f"{h}  {target}"
            pname = self._by_dev(target)
            if pname:
                h = hashlib.sha256(self.partitions[pname]).hexdigest()
                return f"{h}  {target}"
            return ""
        if c.startswith("dd if=/data/local/tmp/"):
            m = re.search(r"dd if=(\S+) of=(\S+)", c)
            if m:
                src, dst = m.group(1), m.group(2)
                pname = self._by_dev(dst)
                if src in self.tmp_files and pname:
                    self.partitions[pname] = bytearray(self.tmp_files[src])
                    self.dd_writes += 1
                    return ""
            if check:
                raise RuntimeError("dd failed")
        if c.startswith("rm -f "):
            for tok in c.split()[2:]:
                if tok.startswith("/data/local/tmp/"):
                    self.tmp_files.pop(tok, None)
            return ""
        return ""


def test_backup_creates_double_verified_archive_skips_userdata_and_redacts_raw_serial(tmp_path):
    adb = PartitionFakeAdb(serial="SECRET-SERIAL-999")
    out = tmp_path / "bkp"
    summary = bk.create_backup(adb, out)

    names = [p.name for p in summary.partitions]
    assert names == ["boot_a", "vendor_a", "system_a"] or set(names) == {"boot_a", "vendor_a", "system_a"}
    assert "userdata" not in names

    # Raw serial number must never appear anywhere in manifest.json
    manifest_text = (out / "manifest.json").read_text(encoding="utf-8")
    assert "SECRET-SERIAL-999" not in manifest_text
    assert summary.serial_sha256 == bk.serial_fingerprint("SECRET-SERIAL-999")

    # Offline & live verification both pass
    v_off = bk.verify_backup(out)
    assert v_off.ok is True and v_off.checked_files == 3

    v_live = bk.verify_backup(out, adb=adb)
    assert v_live.ok is True and v_live.live_device_matched is True
    assert v_live.live_states["vendor_a"] == "unchanged"

    # Mutating vendor_a on the device is detected by live verify
    adb.partitions["vendor_a"][10] ^= 0x55
    v_mod = bk.verify_backup(out, adb=adb)
    assert v_mod.ok is True and v_mod.live_states["vendor_a"] == "modified"


def test_backup_aborts_if_partition_mutates_mid_read(tmp_path):
    adb = PartitionFakeAdb()
    adb.mutate_during_read = True
    with pytest.raises(BackupError, match="SHA-256 mismatch"):
        bk.create_backup(adb, tmp_path / "bad_bkp")


def test_nine_gate_safe_restore_enforces_every_gate_and_restores_cleanly(tmp_path):
    adb = PartitionFakeAdb()
    bdir = tmp_path / "verified_bkp"
    orig_vendor = bytes(adb.partitions["vendor_a"])
    bk.create_backup(adb, bdir)

    # Modify vendor_a on the goggles (simulating an installed /vendor mod)
    adb.partitions["vendor_a"][:16] = b"MODIFIED_VENDOR_"
    assert bytes(adb.partitions["vendor_a"]) != orig_vendor

    # Gate 1: missing confirm=True
    with pytest.raises(BackupError, match="Gate 1"):
        bk.restore_backup(adb, bdir, partitions=["vendor_a"], confirm=False)

    # Gate 3: model mismatch (e.g. Goggles N3 trying to flash a Goggles 3 backup)
    wrong_model = PartitionFakeAdb(product="e3t_zv300", serial=adb.serial)
    with pytest.raises(VendorRefused, match="Gate 3"):
        bk.restore_backup(wrong_model, bdir, partitions=["vendor_a"], confirm=True)

    # Gate 4: different physical Goggles 3 unit (serial fingerprint mismatch)
    other_unit = PartitionFakeAdb(product="e3t_zv902", serial="DIFFERENT-G3-UNIT")
    with pytest.raises(VendorRefused, match="Gate 4"):
        bk.restore_backup(other_unit, bdir, partitions=["vendor_a"], confirm=True)

    # Gate 5: dm-verity system_a is permanently blocked from automated restore
    with pytest.raises(VendorRefused, match="Gate 5"):
        bk.restore_backup(adb, bdir, partitions=["system_a"], confirm=True)

    # Gate 6: partition size mismatch on device
    adb.partitions["vendor_a"].append(0x00)
    with pytest.raises(BackupError, match="Gate 6"):
        bk.restore_backup(adb, bdir, partitions=["vendor_a"], confirm=True)
    adb.partitions["vendor_a"].pop()

    # Gate 8: USB glitch corrupting staged file in /data/local/tmp must NOT touch flash!
    adb.corrupt_staged_push = True
    with pytest.raises(BackupError, match="Gate 8"):
        bk.restore_backup(adb, bdir, partitions=["vendor_a"], confirm=True)
    assert adb.dd_writes == 0
    assert adb.partitions["vendor_a"][:16] == b"MODIFIED_VENDOR_"
    adb.corrupt_staged_push = False

    # All 9 gates pass -> remounts /vendor RO (Gate 7), verifies stage (Gate 8), writes & reads back (Gate 9)
    rep = bk.restore_backup(adb, bdir, partitions=["vendor_a", "boot_a"], confirm=True)
    assert len(rep.gates_passed) == 9
    assert rep.restored == ["vendor_a"]
    assert rep.skipped_unchanged == ["boot_a"]  # boot_a already matched -> idempotent skip!
    assert bytes(adb.partitions["vendor_a"]) == orig_vendor
    assert " ro," in adb.mounts


def test_backup_cli_create_list_verify_and_restore(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path / "home"))
    adb = PartitionFakeAdb(product="e3t_zv300", fw="01.00.0900", serial="N3-UNIT-42")
    dev = DeviceState(
        present=True, transport="adb", serial=adb.serial, product=adb.product,
        model_code="zv300", model_name="DJI Goggles N3", supported=True, adb_ready=True,
        firmware_version=adb.fw, firmware_confidence="scanner", selinux="permissive",
    )
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: dev)
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, *a, **k: adb)
    monkeypatch.setattr(PluginContext, "adb_for", lambda self, *a, **k: adb)

    assert main(["backup", "create", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    bdir = created["backup_dir"]
    assert created["product"] == "e3t_zv300"

    assert main(["backup", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["backups"]) == 1

    assert main(["backup", "verify", bdir, "--live", "--json"]) == 0
    vout = json.loads(capsys.readouterr().out)
    assert vout["ok"] is True

    # Mutate vendor_a and restore via CLI
    adb.partitions["vendor_a"][0] ^= 0xFF
    assert main(["backup", "restore", bdir, "--partitions", "vendor_a", "--yes", "--json"]) == 0
    rout = json.loads(capsys.readouterr().out)
    assert rout["restored"] == ["vendor_a"]

    # Also check Registry serialization
    paths = dataclasses.replace(
        AppPaths.resolve(),
        data=tmp_path / "home",
        logs=tmp_path / "home" / "logs",
        config_file=tmp_path / "home" / "config.json",
    )
    reg = build_registry(PluginContext(Config(), paths, EventBus()))
    assert len(reg.backup_list()) == 1

"""Double-verified partition backup, offline/live verification, and 9-gate safe restore.

Gives DJI Goggles 3 (``e3t_zv902``) and DJI Goggles N3 (``e3t_zv300``) owners a
verifiable snapshot of their headset's partitions before any ``/vendor`` mod is
installed, and a strictly gated recovery path:

- **Read-only backup (:func:`create_backup`)**: enumerates ``/dev/block/by-name``,
  hashes each partition on the goggles *before* and *after* streaming it over
  ``adb exec-out``, verifies the local image byte length and SHA-256 match both
  on-device reads, and writes an atomic ``manifest.json`` + ``SHA256SUMS.txt``.
  Raw serial numbers are never stored in plain text — only a salted SHA-256
  fingerprint so restores remain locked to the exact same physical unit.
- **Verification (:func:`verify_backup`)**: checks every image's size and
  SHA-256 offline, and optionally compares against a connected headset's live
  partitions (reporting ``unchanged`` vs ``modified`` partitions).
- **9-Gate Safe Restore (:func:`restore_backup`)**: refuses to write a single
  byte unless all 9 gates pass (explicit consent, archive integrity, model
  match, same-unit serial fingerprint, safe restorable allowlist, exact byte
  size match, mount safety, on-device staged SHA-256 pre-check before ``dd``,
  and post-write read-back SHA-256 verification).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from ..core.config import write_json_atomic
from ..core.errors import BackupError, VendorRefused
from . import firmware as fw_mod
from . import profiles
from .adb import Adb

Log = Callable[[str], None]
Step = Callable[[str], None]

BACKUP_SCHEMA = "opendj-backup/1"
_SERIAL_SALT = "opendj-unit-binding-v1:"
_PART_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,48}$")
_DEV_PATH_RE = re.compile(r"^/dev/block/[A-Za-z0-9_./-]+$")

#: Transient or user-media partitions skipped by default during read-only backups.
SKIPPED_BY_DEFAULT = frozenset({
    "userdata",
    "cache",
    "metadata",
    "blackbox",
    "dji_log",
    "log",
    "udisk",
})

#: Partitions permanently blocked from automated restore (dm-verity / per-unit calibration / bootrom).
PROTECTED_NEVER_RESTORE = frozenset({
    "system", "system_a", "system_b",
    "userdata", "cache", "metadata",
    "persist", "persist_a", "persist_b",
    "cali", "calibration", "factory", "nvram", "efs",
    "otp", "rpmb", "sec", "keymaster", "keystore",
    "bootloader", "bootloader_a", "bootloader_b",
    "uboot", "uboot_a", "uboot_b", "spl", "sbl", "tz", "trustzone",
})

#: Partitions eligible for 9-gate safe restore when every gate passes.
SAFE_RESTORE_ALLOWLIST = frozenset({
    "vendor", "vendor_a", "vendor_b",
    "boot", "boot_a", "boot_b",
    "dtbo", "dtbo_a", "dtbo_b",
    "vbmeta", "vbmeta_a", "vbmeta_b",
    "oem", "oem_a", "oem_b",
    "recovery", "recovery_a", "recovery_b",
})


@dataclass(frozen=True)
class PartitionSpec:
    """One block partition discovered on the goggles."""
    name: str
    device: str          # e.g. /dev/block/mmcblk0p12
    size_bytes: int


@dataclass
class PartitionRecord:
    """Metadata recorded in ``manifest.json`` for one backed-up image."""
    name: str
    filename: str
    device: str
    size_bytes: int
    sha256: str

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "filename": self.filename,
            "device": self.device,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


@dataclass
class BackupSummary:
    """Result returned by :func:`create_backup`."""
    backup_dir: Path
    product: str
    model_name: str
    firmware: Optional[str]
    kernel: str
    serial_sha256: str
    created_utc: str
    partitions: List[PartitionRecord] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(p.size_bytes for p in self.partitions)

    def as_dict(self) -> dict:
        return {
            "schema": BACKUP_SCHEMA,
            "backup_dir": str(self.backup_dir),
            "product": self.product,
            "model_name": self.model_name,
            "firmware": self.firmware,
            "kernel": self.kernel,
            "serial_sha256": self.serial_sha256,
            "created_utc": self.created_utc,
            "total_bytes": self.total_bytes,
            "partitions": [p.as_dict() for p in self.partitions],
        }


@dataclass
class BackupVerifyReport:
    """Offline and optional live-device verification report."""
    backup_dir: Path
    ok: bool = False
    product: str = ""
    model_name: str = ""
    firmware: Optional[str] = None
    created_utc: str = ""
    checked_files: int = 0
    total_bytes: int = 0
    errors: List[str] = field(default_factory=list)
    live_device_matched: Optional[bool] = None
    live_states: Dict[str, str] = field(default_factory=dict)   # name -> "unchanged" | "modified" | ...

    def as_dict(self) -> dict:
        return {
            "backup_dir": str(self.backup_dir),
            "ok": self.ok,
            "product": self.product,
            "model_name": self.model_name,
            "firmware": self.firmware,
            "created_utc": self.created_utc,
            "checked_files": self.checked_files,
            "total_bytes": self.total_bytes,
            "errors": list(self.errors),
            "live_device_matched": self.live_device_matched,
            "live_states": dict(self.live_states),
        }


@dataclass
class RestoreReport:
    """Outcome of a 9-gate safe restore run."""
    backup_dir: Path
    product: str
    gates_passed: List[str] = field(default_factory=list)
    restored: List[str] = field(default_factory=list)
    skipped_unchanged: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "backup_dir": str(self.backup_dir),
            "product": self.product,
            "gates_passed": list(self.gates_passed),
            "restored": list(self.restored),
            "skipped_unchanged": list(self.skipped_unchanged),
        }


def serial_fingerprint(raw_serial: str) -> str:
    """Salted SHA-256 unit fingerprint (redacts raw serial while binding backups to one headset)."""
    clean = (raw_serial or "").strip()
    if not clean:
        return ""
    return hashlib.sha256((_SERIAL_SALT + clean).encode("utf-8")).hexdigest()


def _read_unit_serial(adb: Adb) -> str:
    for prop in ("ro.serialno", "ro.boot.serialno"):
        val = (adb.shell(f"getprop {prop} 2>/dev/null") or "").strip()
        if val and val.lower() != "unknown":
            return val
    return (adb.serial or "").strip()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _remote_sha256(adb: Adb, dev_path: str, timeout: int = 180) -> str:
    toks = (adb.shell(f"sha256sum {dev_path} 2>/dev/null", timeout=timeout) or "").split()
    digest = toks[0].lower() if toks else ""
    if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
        return digest
    return ""


def _parse_proc_partitions(text: str) -> Dict[str, int]:
    """Map block basename (e.g. ``mmcblk0p12``) -> size in bytes from ``/proc/partitions``."""
    sizes: Dict[str, int] = {}
    for ln in (text or "").splitlines():
        parts = ln.split()
        if len(parts) == 4 and parts[2].isdigit():
            sizes[parts[3].strip()] = int(parts[2]) * 1024
    return sizes


def discover_partitions(
    adb: Adb,
    include_userdata: bool = False,
    only: Optional[Sequence[str]] = None,
) -> List[PartitionSpec]:
    """Read-only enumeration of named partitions on an ADB-ready DJI headset."""
    product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(product):
        raise VendorRefused(
            f"Connected device reports '{product or 'unknown'}', not a supported DJI Goggles 3 or N3.",
            hint="Nothing was read or changed.",
        )

    ls_out = adb.shell(
        "ls -l /dev/block/by-name /dev/block/platform/*/by-name /dev/block/platform/*/*/by-name 2>/dev/null"
    )
    proc_parts = _parse_proc_partitions(adb.shell("cat /proc/partitions 2>/dev/null"))
    wanted = {n.strip() for n in only if n.strip()} if only else None

    seen: Dict[str, str] = {}
    for ln in (ls_out or "").splitlines():
        if "->" not in ln:
            continue
        left, _, right = ln.partition("->")
        left_toks = left.split()
        if not left_toks:
            continue
        name = left_toks[-1].strip().rsplit("/", 1)[-1]
        target = right.strip()
        if not _PART_NAME_RE.fullmatch(name):
            continue
        if not target.startswith("/"):
            target = f"/dev/block/{target.rsplit('/', 1)[-1]}"
        if not _DEV_PATH_RE.fullmatch(target):
            continue
        if wanted is not None:
            if name not in wanted:
                continue
        elif not include_userdata and name.lower() in SKIPPED_BY_DEFAULT:
            continue
        seen.setdefault(name, target)

    if wanted is not None:
        missing = sorted(wanted - set(seen))
        if missing:
            raise BackupError(
                f"Requested partition(s) not found on device: {', '.join(missing)}.",
                hint="Run 'opendj backup list --device' or omit --partitions to back up all safe partitions.",
            )

    specs: List[PartitionSpec] = []
    for name in sorted(seen):
        dev = seen[name]
        base = dev.rsplit("/", 1)[-1]
        raw_sz = (adb.shell(f"blockdev --getsize64 {dev} 2>/dev/null") or "").strip()
        size = int(raw_sz) if raw_sz.isdigit() else proc_parts.get(base)
        if not size or size <= 0:
            raise BackupError(
                f"Could not determine exact byte size for partition '{name}' ({dev}).",
                hint="Refusing partial or unverified partition dump.",
            )
        specs.append(PartitionSpec(name=name, device=dev, size_bytes=size))

    if not specs:
        raise BackupError(
            "No named block partitions were discovered under /dev/block/by-name.",
            hint="Confirm the goggles have an active root ADB shell.",
        )
    return specs


def default_backup_dir(backups_root: Path, product: str, firmware: Optional[str]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    code = profiles.PRODUCT_TO_CODE.get(product, product or "goggles")
    fw_tag = (firmware or "unknown").replace(".", "_")
    return Path(backups_root) / f"{stamp}-{code}-{fw_tag}"


def create_backup(
    adb: Adb,
    out_dir: Path,
    *,
    only: Optional[Sequence[str]] = None,
    include_userdata: bool = False,
    step: Step = lambda _s: None,
    log: Log = lambda _m: None,
) -> BackupSummary:
    """Create a double-verified read-only SHA-256 backup of goggles partitions."""
    step("Checking DJI goggles identity & partition table (read-only)")
    product = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(product):
        raise VendorRefused(
            f"Connected device reports '{product or 'unknown'}', not a supported DJI Goggles 3 or N3."
        )
    code = profiles.PRODUCT_TO_CODE.get(product, "zv902")
    model_name = profiles.PROFILES[code].name
    fw = fw_mod.detect(adb, product=product)
    kernel = (adb.shell("uname -r 2>/dev/null") or "").strip()
    unit_fp = serial_fingerprint(_read_unit_serial(adb))
    if not unit_fp:
        raise BackupError("Could not read a stable device serial number for unit binding.")

    specs = discover_partitions(adb, include_userdata=include_userdata, only=only)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    created_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    records: List[PartitionRecord] = []

    for idx, sp in enumerate(specs, start=1):
        step(f"Backing up partition {idx}/{len(specs)}: {sp.name} ({sp.size_bytes // 1024} KB)")
        size_mb = max(1, sp.size_bytes // (1024 * 1024))
        sha_timeout = max(180, size_mb // 2 + 180)
        dd_timeout = max(300, size_mb + 300)
        sha_pre = _remote_sha256(adb, sp.device, timeout=sha_timeout)
        if not sha_pre:
            raise BackupError(f"Could not compute pre-read SHA-256 on goggles for {sp.name} ({sp.device}).")

        raw = adb.exec_out(f"dd if={sp.device} bs=1048576 2>/dev/null", timeout=dd_timeout)
        if len(raw) != sp.size_bytes:
            raise BackupError(
                f"Partition '{sp.name}' short/mismatched read: "
                f"expected {sp.size_bytes} bytes, got {len(raw)}.",
                hint="Check the USB-C cable and try the backup again.",
            )
        local_sha = hashlib.sha256(raw).hexdigest()

        sha_post = _remote_sha256(adb, sp.device, timeout=sha_timeout)
        if local_sha != sha_pre or local_sha != sha_post:
            raise BackupError(
                f"SHA-256 mismatch while backing up '{sp.name}' "
                f"(pre={sha_pre[:12]}, local={local_sha[:12]}, post={sha_post[:12]}).",
                hint="The partition changed during read or USB corrupted data; backup aborted safely.",
            )

        fname = f"{sp.name}.img"
        tmp_img = out_dir / f"{fname}.tmp"
        final_img = out_dir / fname
        tmp_img.write_bytes(raw)
        tmp_img.replace(final_img)
        log(f"      verified {fname} ({sp.size_bytes} B, sha256={local_sha[:16]}…)")
        records.append(PartitionRecord(
            name=sp.name,
            filename=fname,
            device=sp.device,
            size_bytes=sp.size_bytes,
            sha256=local_sha,
        ))

    step("Writing SHA256SUMS.txt and manifest.json")
    sums_txt = "".join(f"{r.sha256} *{r.filename}\n" for r in records)
    (out_dir / "SHA256SUMS.txt").write_bytes(sums_txt.encode("utf-8"))

    summary = BackupSummary(
        backup_dir=out_dir,
        product=product,
        model_name=model_name,
        firmware=fw.version,
        kernel=kernel,
        serial_sha256=unit_fp,
        created_utc=created_utc,
        partitions=records,
    )
    write_json_atomic(out_dir / "manifest.json", summary.as_dict())
    return summary


def verify_backup(backup_dir: Path, adb: Optional[Adb] = None) -> BackupVerifyReport:
    """Verify a backup folder's manifest, SHA256SUMS.txt, image sizes, and hashes."""
    bdir = Path(backup_dir)
    rep = BackupVerifyReport(backup_dir=bdir)
    manifest_path = bdir / "manifest.json"
    sums_path = bdir / "SHA256SUMS.txt"

    if not manifest_path.is_file():
        rep.errors.append(f"manifest.json is missing in {bdir}")
        return rep
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        rep.errors.append(f"manifest.json is unreadable: {exc}")
        return rep

    if not isinstance(manifest, dict) or manifest.get("schema") != BACKUP_SCHEMA:
        rep.errors.append(f"unsupported backup schema: {manifest.get('schema')!r}")
        return rep

    rep.product = str(manifest.get("product") or "")
    rep.model_name = str(manifest.get("model_name") or "")
    rep.firmware = manifest.get("firmware")
    rep.created_utc = str(manifest.get("created_utc") or "")
    serial_fp = str(manifest.get("serial_sha256") or "")
    if len(serial_fp) != 64:
        rep.errors.append("manifest.json is missing a valid 64-hex serial_sha256 fingerprint")

    sums_map: Dict[str, str] = {}
    if not sums_path.is_file():
        rep.errors.append("SHA256SUMS.txt is missing")
    else:
        for ln in sums_path.read_text(encoding="utf-8").splitlines():
            toks = ln.split()
            if len(toks) == 2:
                sums_map[toks[1].lstrip("*")] = toks[0].lower()

    parts = manifest.get("partitions")
    if not isinstance(parts, list) or not parts:
        rep.errors.append("manifest.json lists no partitions")
        return rep

    for entry in parts:
        if not isinstance(entry, dict):
            rep.errors.append("corrupt partition entry in manifest.json")
            continue
        name = str(entry.get("name") or "")
        fname = str(entry.get("filename") or "")
        want_sha = str(entry.get("sha256") or "").lower()
        want_sz = entry.get("size_bytes")
        if not _PART_NAME_RE.fullmatch(name) or fname != f"{name}.img":
            rep.errors.append(f"invalid partition filename mapping: {name!r} -> {fname!r}")
            continue
        img_path = bdir / fname
        if not img_path.is_file():
            rep.errors.append(f"missing image file: {fname}")
            continue
        actual_sz = img_path.stat().st_size
        if not isinstance(want_sz, int) or actual_sz != want_sz:
            rep.errors.append(f"{fname}: size {actual_sz} != manifest {want_sz}")
            continue
        actual_sha = _sha256_file(img_path)
        if actual_sha != want_sha:
            rep.errors.append(f"{fname}: SHA-256 mismatch (got {actual_sha[:12]}, expected {want_sha[:12]})")
            continue
        if sums_map and sums_map.get(fname) != want_sha:
            rep.errors.append(f"{fname}: SHA256SUMS.txt entry disagrees with manifest.json")
            continue
        rep.checked_files += 1
        rep.total_bytes += actual_sz

    if adb is not None and not rep.errors:
        live_prod = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
        live_fp = serial_fingerprint(_read_unit_serial(adb))
        rep.live_device_matched = (live_prod == rep.product and live_fp == serial_fp)
        if not rep.live_device_matched:
            rep.errors.append(
                "connected goggles do not match this backup's model or unit serial fingerprint"
            )
        else:
            live_specs = {
                s.name: s for s in discover_partitions(adb, include_userdata=True)
            }
            for entry in parts:
                name = entry["name"]
                sp = live_specs.get(name)
                if sp is None:
                    rep.live_states[name] = "missing_on_device"
                elif sp.size_bytes != entry["size_bytes"]:
                    rep.live_states[name] = "size_mismatch"
                else:
                    live_sha = _remote_sha256(adb, sp.device)
                    rep.live_states[name] = (
                        "unchanged" if live_sha == entry["sha256"].lower() else "modified"
                    )

    rep.ok = len(rep.errors) == 0
    return rep


def list_backups(backups_root: Path) -> List[dict]:
    """List backup snapshots under ``<data>/backups/``, newest first."""
    root = Path(backups_root)
    if not root.is_dir():
        return []
    items: List[dict] = []
    for child in sorted(root.iterdir(), reverse=True):
        mf = child / "manifest.json"
        if not child.is_dir() or not mf.is_file():
            continue
        try:
            raw = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict) and raw.get("schema") == BACKUP_SCHEMA:
            parts = raw.get("partitions") if isinstance(raw.get("partitions"), list) else []
            items.append({
                "id": child.name,
                "backup_dir": str(child),
                "product": raw.get("product", ""),
                "model_name": raw.get("model_name", ""),
                "firmware": raw.get("firmware"),
                "created_utc": raw.get("created_utc", ""),
                "partition_count": len(parts),
                "total_bytes": sum(
                    int(p.get("size_bytes", 0)) for p in parts if isinstance(p, dict)
                ),
            })
    return items


def restore_backup(
    adb: Adb,
    backup_dir: Path,
    *,
    partitions: Optional[Sequence[str]] = None,
    confirm: bool = False,
    step: Step = lambda _s: None,
    log: Log = lambda _m: None,
) -> RestoreReport:
    """9-Gate Safe Partition Restore. Refuses before any write if any gate fails."""
    bdir = Path(backup_dir)
    gates: List[str] = []

    # Gate 1: Explicit user confirmation token
    if not confirm:
        raise BackupError(
            "Safe restore requires explicit confirmation (Gate 1: explicit_consent).",
            hint="Pass --yes on the CLI or confirm in the dialog after verifying the backup.",
        )
    gates.append("1:explicit_consent")

    # Gate 2: Local archive manifest + SHA-256 integrity
    step("Gate 2/9: Verifying backup archive manifest & SHA-256 digests")
    vrep = verify_backup(bdir)
    if not vrep.ok:
        raise BackupError(
            "Backup archive failed integrity verification (Gate 2: archive_integrity): "
            + "; ".join(vrep.errors[:3])
        )
    manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    gates.append("2:archive_integrity")

    # Gate 3: Supported headset & exact model match
    step("Gate 3/9: Checking connected headset model")
    live_prod = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
    if not profiles.is_supported_product(live_prod) or live_prod != manifest["product"]:
        raise VendorRefused(
            f"Model mismatch (Gate 3: supported_model_match): backup is for "
            f"'{manifest['product']}', connected device is '{live_prod or 'unknown'}'."
        )
    gates.append("3:supported_model_match")

    # Gate 4: Same-unit cryptographic serial fingerprint match
    step("Gate 4/9: Verifying same-unit serial fingerprint")
    live_fp = serial_fingerprint(_read_unit_serial(adb))
    if not live_fp or live_fp != manifest["serial_sha256"]:
        raise VendorRefused(
            "Serial fingerprint mismatch (Gate 4: unit_serial_binding): this backup was "
            "taken from a different physical headset. Cross-unit restores are refused."
        )
    gates.append("4:unit_serial_binding")

    by_name = {entry["name"]: entry for entry in manifest["partitions"]}
    target_names = [n.strip() for n in partitions if n.strip()] if partitions else sorted(by_name)
    if not target_names:
        raise BackupError("No partitions selected for restore.")

    # Gate 5: Protected blocklist & safe-restore allowlist
    step("Gate 5/9: Checking restorable partition allowlist")
    for name in target_names:
        low = name.lower()
        if low in PROTECTED_NEVER_RESTORE or low not in SAFE_RESTORE_ALLOWLIST:
            raise VendorRefused(
                f"Partition '{name}' is blocked from automated restore (Gate 5: restorable_allowlist).",
                hint=f"Allowed partitions: {', '.join(sorted(SAFE_RESTORE_ALLOWLIST))}.",
            )
        if name not in by_name:
            raise BackupError(f"Partition '{name}' is not present in {bdir}/manifest.json.")
    gates.append("5:restorable_allowlist")

    # Gate 6: On-device partition existence & exact byte size match
    step("Gate 6/9: Verifying on-device partition nodes & exact byte sizes")
    live_specs = {s.name: s for s in discover_partitions(adb, include_userdata=True)}
    for name in target_names:
        entry = by_name[name]
        sp = live_specs.get(name)
        if sp is None:
            raise BackupError(f"Partition '{name}' does not exist on connected goggles (Gate 6).")
        if sp.size_bytes != entry["size_bytes"]:
            raise BackupError(
                f"Partition '{name}' byte size mismatch on device (Gate 6): "
                f"device has {sp.size_bytes} B, image has {entry['size_bytes']} B."
            )
    gates.append("6:partition_size_match")

    # Gate 7: Active mount / RW safety check
    step("Gate 7/9: Checking mounted filesystems for read-only safety")
    mounts = adb.shell("cat /proc/mounts 2>/dev/null") or ""
    for ln in mounts.splitlines():
        cols = ln.split()
        if len(cols) >= 4:
            mnt_pt, opts = cols[1], cols[3].split(",")
            if mnt_pt == "/vendor" and any(n.startswith("vendor") for n in target_names) and "rw" in opts:
                adb.shell("mount -o remount,ro /vendor", check=True)
    gates.append("7:mount_safety")

    # Gates 8 & 9: Staged on-device SHA-256 verification before dd + post-write read-back
    restored: List[str] = []
    skipped: List[str] = []
    adb.shell("mkdir -p /data/local/tmp")

    for name in target_names:
        entry = by_name[name]
        sp = live_specs[name]
        want_sha = entry["sha256"].lower()
        cur_sha = _remote_sha256(adb, sp.device)
        if cur_sha == want_sha:
            log(f"      {name}: already matches backup SHA-256 ({want_sha[:12]}…), skipping write")
            skipped.append(name)
            continue

        step(f"Gate 8/9: Staging & hash-verifying {name}.img in /data/local/tmp")
        stage_remote = f"/data/local/tmp/opendj_restore_{name}_{int(time.time())}.img"
        try:
            adb.push(bdir / entry["filename"], stage_remote)
            staged_sha = _remote_sha256(adb, stage_remote)
            if staged_sha != want_sha:
                raise BackupError(
                    f"Staged image for '{name}' failed on-device SHA-256 check (Gate 8); "
                    "flash was NOT touched."
                )
            adb.shell(
                f"dd if={stage_remote} of={sp.device} bs=1048576 conv=fsync 2>/dev/null && sync",
                check=True,
                timeout=300,
            )
        finally:
            adb.shell(f"rm -f {stage_remote} 2>/dev/null || true")

        step(f"Gate 9/9: Verifying post-write read-back SHA-256 for {name}")
        after_sha = _remote_sha256(adb, sp.device)
        if after_sha != want_sha:
            raise BackupError(
                f"Post-write read-back SHA-256 mismatch on '{name}' (Gate 9): "
                f"got {after_sha[:12] or 'unreadable'}, expected {want_sha[:12]}."
            )
        restored.append(name)
        log(f"      restored & verified {name} ({sp.size_bytes} B, sha256={after_sha[:16]}…)")

    gates.append("8:staged_transfer_verified")
    gates.append("9:post_write_readback")
    return RestoreReport(
        backup_dir=bdir,
        product=live_prod,
        gates_passed=gates,
        restored=restored,
        skipped_unchanged=skipped,
    )


def format_backup_report(summary: BackupSummary) -> str:
    mb = summary.total_bytes / (1024 * 1024)
    lines = [
        f"ROTORLINK partition backup ({BACKUP_SCHEMA})",
        "",
        f"  folder       {summary.backup_dir}",
        f"  headset      {summary.model_name} ({summary.product})",
        f"  firmware     {summary.firmware or 'unknown'} (kernel {summary.kernel or '?'})",
        f"  unit binding {summary.serial_sha256[:16]}… (salted SHA-256; raw serial redacted)",
        f"  partitions   {len(summary.partitions)} verified ({mb:.2f} MiB)",
        "",
    ]
    for p in summary.partitions:
        lines.append(f"    {p.name:<14} {p.size_bytes:>10} B  sha256={p.sha256[:16]}…  ({p.device})")
    return "\n".join(lines)


def format_verify_report(rep: BackupVerifyReport) -> str:
    verdict = "VERIFIED OK" if rep.ok else "FAILED"
    lines = [
        f"ROTORLINK backup verification: {verdict}",
        "",
        f"  folder       {rep.backup_dir}",
        f"  headset      {rep.model_name or '?'} ({rep.product or '?'}) · fw {rep.firmware or '?'}",
        f"  created      {rep.created_utc or '?'}",
        f"  images       {rep.checked_files} verified ({rep.total_bytes / (1024 * 1024):.2f} MiB)",
    ]
    if rep.live_device_matched is not None:
        lines.append(f"  live unit    {'matched' if rep.live_device_matched else 'MISMATCH'}")
        for name, st in sorted(rep.live_states.items()):
            lines.append(f"    {name:<14} {st}")
    if rep.errors:
        lines.append("")
        lines.append("  errors:")
        for e in rep.errors:
            lines.append(f"    - {e}")
    return "\n".join(lines)

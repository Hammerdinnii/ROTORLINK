"""`rotorlink dji-ui probe`: copy DJI's UI program files off the goggles, reading only.

The goggles are a small in-memory stand-in: a file table, a process with a
``/proc/<pid>/maps`` and the handful of read-only tools the collector uses.
Any command outside that list makes the stand-in fail the test.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendj.device import ui_probe as up

FW = "10.00.67.17"
EXE = "/system/bin/dji_glasses"
EW = "/system/lib64/libew_gls.so"

#: What a command sent to the goggles may start with. Nothing here writes.
READ_ONLY = re.compile(
    r"^(getprop|uname -r|pidof |readlink /proc/\d+/exe|cat /|stat -c %s /|sha256sum /|find /system /vendor |"
    r"getevent -pl|tail -n \d+ /)")
WRITES = re.compile(r"(^|[\s;&|])(rm|mv|cp|dd|mkdir|touch|chmod|chown|kill|pkill|setsid|mount|setenforce|"
                    r"setprop|echo|tee|reboot|sh|su|am|pm|svc|start|stop|insmod)\s")


def maps_line(path: str, addr: int = 0x7000000000) -> str:
    return f"{addr:x}-{addr + 0x1000:x} r-xp 00000000 fd:00 1234    {path}"


class ProbeAdb:
    def __init__(self, product: str = "e3t_zv902", fw: str = FW):
        self.product = product
        self.fw = fw
        self.pid = "812"
        self.exe = EXE
        self.files = {
            EXE: b"\x7fELF" + b"glasses" * 3000,
            EW: b"\x7fELF" + b"embedded wizard" * 5000,
            "/system/lib64/libdji_display.so": b"\x7fELF" + b"disp" * 100,
            "/system/lib64/libc.so": b"\x7fELF" + b"libc" * 100,
            "/vendor/rotorlink/hook_dji_theme.so": b"\x7fELF" + b"ours" * 10,
            "/data/local/tmp/rotorlink.log": b"[rotorlink] line one\n[rotorlink] line two\n",
        }
        self.mapped = [EXE, EW, EW, "/system/lib64/libdji_display.so", "/system/lib64/libc.so",
                       "/vendor/rotorlink/hook_dji_theme.so", "/dev/ashmem/dalvik (deleted)"]
        self.short = set()          # paths whose `cat` comes back cut short
        self.corrupt = set()        # paths whose `cat` comes back altered
        self.has_sha = True
        self.cmds = []

    # -- helpers ---------------------------------------------------------
    def _note(self, cmd: str) -> None:
        assert READ_ONLY.match(cmd), f"not a read-only command: {cmd}"
        assert not WRITES.search(cmd), f"a command that changes the goggles: {cmd}"
        assert ">" not in cmd.replace("2>/dev/null", "").replace("2>&1", ""), f"redirects output: {cmd}"
        self.cmds.append(cmd)

    def maps(self) -> str:
        lines = [maps_line(p, 0x7000000000 + i * 0x10000) for i, p in enumerate(self.mapped)]
        return "\n".join(lines + ["7ffc000000-7ffc021000 rw-p 00000000 00:00 0    [stack]",
                                  "7ffc100000-7ffc101000 rw-p 00000000 00:00 0 "]) + "\n"

    # -- the Adb surface the collector uses -----------------------------
    def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
        self._note(cmd)
        c = cmd.split(" 2>", 1)[0].split(" || ", 1)[0].strip()
        if c == "getprop ro.product.device":
            return self.product + "\n"
        if c == "getprop":
            return (f"[ro.dji.build.version]: [{self.fw}]\n[ro.product.device]: [{self.product}]\n"
                    "[ro.product.model]: [DJI Goggles 3]\n[ro.serialno]: [SECRETSERIAL123]\n"
                    "[ro.boot.serialno]: [SECRETSERIAL123]\n")
        if c == "uname -r":
            return "4.14.180\n"
        if c.startswith("pidof "):
            return (self.pid + "\n") if self.pid else ""
        if c.startswith("readlink /proc/"):
            return self.exe + "\n"
        if c.startswith("cat /proc/") and c.endswith("/maps"):
            return self.maps()
        if c.startswith("stat -c %s "):
            data = self.files.get(c.split()[-1])
            return f"{len(data)}\n" if data is not None else ""
        if c.startswith("sha256sum "):
            path = c.split()[-1]
            if not self.has_sha or path not in self.files:
                return ""
            return f"{hashlib.sha256(self.files[path]).hexdigest()}  {path}\n"
        if c.startswith("find /system /vendor "):
            names = ("dji_glasses", "libew_gls.so")
            return "\n".join(p for p in self.files if p.rsplit("/", 1)[-1] in names) + "\n"
        if c.startswith("getevent -pl"):
            return 'add device 1: /dev/input/event0\n  name:     "gpio-keys"\n    KEY (0001): KEY_BACK\n'
        if c.startswith("tail -n "):
            return self.files.get(c.split()[-1], b"").decode()
        raise AssertionError(f"unexpected command: {cmd}")

    def exec_out(self, cmd: str, timeout: int = 120) -> bytes:
        self._note(cmd)
        assert cmd.startswith("cat /"), cmd
        path = cmd.split()[-1]
        data = self.files.get(path, b"")
        if path in self.short:
            return data[: len(data) // 2]
        if path in self.corrupt:
            return b"X" + data[1:]
        return data


def quiet(_msg: str) -> None:
    pass


# -- parsing -----------------------------------------------------------------
def test_maps_are_parsed_into_file_paths_once_each():
    text = ProbeAdb().maps()
    assert up.parse_maps(text) == [EXE, EW, "/system/lib64/libdji_display.so", "/system/lib64/libc.so",
                                   "/vendor/rotorlink/hook_dji_theme.so", "/dev/ashmem/dalvik"]
    assert up.parse_maps("") == []
    assert up.parse_maps("garbage\n7f00-7f01 r--p 0 0:0 0\n") == []


def test_the_program_and_dji_ui_libraries_are_chosen_and_our_own_hooks_are_not():
    mapped = up.parse_maps(ProbeAdb().maps())
    chosen = up.choose_files(EXE, mapped)
    assert chosen == [EXE, EW, "/system/lib64/libdji_display.so"]
    assert "/system/lib64/libc.so" in up.choose_files(EXE, mapped, all_libs=True)
    assert "/system/lib64/libc.so" in up.choose_files(EXE, mapped, extra=["libc.so"])
    for own in ("/vendor/rotorlink/hook_dji_theme.so", "/data/local/tmp/x.so", "/vendor/lib/hook_menu.so",
                "/data/opendj/mod_opendj.so", "/vendor/natartos/rotorlink_overlay.so"):
        assert up.choose_files(EXE, [own], all_libs=True) == [EXE]


# -- the collection ----------------------------------------------------------
def test_a_probe_copies_verified_files_and_writes_a_folder_and_a_zip(tmp_path):
    adb = ProbeAdb()
    keymap = tmp_path / "buttons.json"
    keymap.write_text('{"right": 106}', encoding="utf-8")
    out = tmp_path / "probe"
    rep = up.collect_ui_files(adb, out, keymap_file=keymap, log=quiet)

    assert rep.ok and rep.product == "e3t_zv902" and rep.firmware == FW and rep.kernel == "4.14.180"
    assert rep.ui_pid == "812" and rep.ui_exe == EXE
    assert [f.remote for f in rep.files] == [EXE, EW, "/system/lib64/libdji_display.so"]
    for f in rep.files:
        assert f.verified and (out / f.local).read_bytes() == adb.files[f.remote]
        assert f.sha256 == hashlib.sha256(adb.files[f.remote]).hexdigest()
        assert f.size == len(adb.files[f.remote])
    assert rep.own_hooks == ["/vendor/rotorlink/hook_dji_theme.so"] and not rep.skipped
    assert "/system/lib64/libc.so" in rep.loaded_libs

    info = out / "info"
    fw_txt = (info / "firmware.txt").read_text()
    assert f"ro.dji.build.version={FW}" in fw_txt and "kernel=4.14.180" in fw_txt
    assert "KEY_BACK" in (info / "input_devices.txt").read_text()
    assert "line two" in (info / "rotorlink_log_tail.txt").read_text()
    assert json.loads((info / "buttons.json").read_text()) == {"right": 106}
    assert "/system/lib64/libc.so" in (info / "loaded_libs.txt").read_text()
    assert "Do not publish" in (out / "README.txt").read_text()

    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["ok"] is True and manifest["firmware"] == FW
    assert manifest["tool"] == "rotorlink dji-ui probe"
    assert [f["remote"] for f in manifest["files"]] == [f.remote for f in rep.files]

    assert rep.archive == str(out) + ".zip"
    with zipfile.ZipFile(rep.archive) as zf:
        names = set(zf.namelist())
        assert zf.read("probe/files/system/lib64/libew_gls.so") == adb.files[EW]
    assert {"probe/manifest.json", "probe/README.txt", "probe/info/firmware.txt",
            "probe/files/system/bin/dji_glasses"} <= names

    text = up.format_report(rep)
    assert "Complete" in text and "Keep the archive private" in text and str(out) in text


def test_no_serial_number_leaves_the_goggles_in_the_probe(tmp_path):
    out = tmp_path / "probe"
    rep = up.collect_ui_files(ProbeAdb(), out, log=quiet)
    for path in [p for p in out.rglob("*") if p.is_file() and "files" not in p.relative_to(out).parts]:
        assert "SECRETSERIAL123" not in path.read_text(errors="replace"), path
    assert "SECRETSERIAL123" not in json.dumps(rep.as_dict())


def test_every_command_sent_to_the_goggles_only_reads(tmp_path):
    adb = ProbeAdb()
    up.collect_ui_files(adb, tmp_path / "a", all_libs=True, libs=["libc.so"], log=quiet)
    adb.pid = ""                                    # the search-by-name path too
    up.collect_ui_files(adb, tmp_path / "b", log=quiet)
    assert adb.cmds and all(READ_ONLY.match(c) for c in adb.cmds)
    assert any(c.startswith("find /system /vendor ") for c in adb.cmds)


def test_a_file_cut_short_or_altered_on_the_way_is_refused(tmp_path):
    adb = ProbeAdb()
    adb.short.add(EW)
    rep = up.collect_ui_files(adb, tmp_path / "short", log=quiet)
    assert not rep.ok and not rep.has("libew_gls.so")
    assert not (tmp_path / "short" / "files" / EW.lstrip("/")).exists()
    assert any(s["remote"] == EW and "short read" in s["reason"] for s in rep.skipped)
    assert any("libew_gls.so" in n and "cannot start" in n for n in rep.notes)
    assert "Incomplete" in up.format_report(rep)
    assert sum(1 for c in adb.cmds if c == f"cat {EW}") == 2          # tried once more before giving up

    adb = ProbeAdb()
    adb.corrupt.add(EXE)
    rep = up.collect_ui_files(adb, tmp_path / "bad", log=quiet)
    assert not rep.ok and any(s["remote"] == EXE and "checksum" in s["reason"] for s in rep.skipped)


def test_without_a_checksum_tool_files_are_kept_but_marked_size_checked_only(tmp_path):
    adb = ProbeAdb()
    adb.has_sha = False
    rep = up.collect_ui_files(adb, tmp_path / "probe", log=quiet)
    assert rep.has("libew_gls.so") and not any(f.verified for f in rep.files)
    assert not rep.ok                              # intact-ness of the two needed files is not proven
    assert "size checked only" in up.format_report(rep)


def test_a_stopped_ui_is_found_by_name_instead(tmp_path):
    adb = ProbeAdb()
    adb.pid = ""
    rep = up.collect_ui_files(adb, tmp_path / "probe", log=quiet)
    assert rep.ok and rep.ui_pid == "" and rep.ui_exe == EXE
    assert {f.remote for f in rep.files} == {EXE, EW}
    assert any("not running" in n for n in rep.notes)


def test_libraries_can_be_asked_for_by_name_and_a_wrong_name_is_reported(tmp_path):
    rep = up.collect_ui_files(ProbeAdb(), tmp_path / "probe", libs=["libc.so", "libnope.so"], log=quiet)
    assert rep.has("libc.so")
    assert {"remote": "libnope.so", "reason": "the UI has no library of that name loaded"} in rep.skipped


def test_paths_with_shell_characters_are_never_put_in_a_command(tmp_path):
    adb = ProbeAdb()
    evil = "/system/lib64/libew_$(reboot).so"
    adb.mapped.append(evil)
    adb.files[evil] = b"x"
    rep = up.collect_ui_files(adb, tmp_path / "probe", log=quiet)
    assert any(s["remote"] == evil for s in rep.skipped)
    assert not any("reboot" in c for c in adb.cmds)


def test_size_limits_skip_a_file_instead_of_filling_the_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_FILE_BYTES", 1000)
    rep = up.collect_ui_files(ProbeAdb(), tmp_path / "one", log=quiet)
    assert any(s["remote"] == EW and "larger than" in s["reason"] for s in rep.skipped)
    monkeypatch.setattr(up, "MAX_FILE_BYTES", 1 << 30)
    monkeypatch.setattr(up, "MAX_TOTAL_BYTES", len(ProbeAdb().files[EXE]) + 10)
    rep = up.collect_ui_files(ProbeAdb(), tmp_path / "two", log=quiet)
    assert rep.has("dji_glasses") and any("total size limit" in s["reason"] for s in rep.skipped)


def test_another_device_is_refused_before_anything_is_read(tmp_path):
    adb = ProbeAdb(product="pixel_7")
    with pytest.raises(up.UiProbeError) as err:
        up.collect_ui_files(adb, tmp_path / "probe", log=quiet)
    assert "pixel_7" in err.value.message and adb.cmds == ["getprop ro.product.device"]
    assert not (tmp_path / "probe").exists()


def test_an_existing_folder_is_not_overwritten(tmp_path):
    out = tmp_path / "probe"
    out.mkdir()
    (out / "keep.txt").write_text("mine")
    with pytest.raises(up.UiProbeError):
        up.collect_ui_files(ProbeAdb(), out, log=quiet)
    assert (out / "keep.txt").read_text() == "mine"


def test_the_default_folder_name_carries_firmware_and_time(tmp_path):
    name = up.default_out_dir(tmp_path, FW, now=0).name
    assert re.fullmatch(r"rotorlink-ui-probe-10\.00\.67\.17-\d{8}-\d{6}", name)
    assert up.default_out_dir(tmp_path, "", now=0).name.startswith("rotorlink-ui-probe-unknown-")


# -- the command -------------------------------------------------------------
def _wire(monkeypatch, tmp_path, adb):
    from opendj.plugins.context import PluginContext

    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    monkeypatch.setattr(PluginContext, "detect", lambda self, max_age=1.0: SimpleNamespace(
        present=True, adb_ready=True, supported=True, service_mode_needed=False,
        serial="FAKE", detail="ready"))


def test_cli_probe_writes_the_archive_and_says_where(tmp_path, monkeypatch, capsys):
    from opendj.__main__ import main

    adb = ProbeAdb()
    _wire(monkeypatch, tmp_path, adb)
    out = tmp_path / "out"
    assert main(["dji-ui", "probe", "-o", str(out), "--lib", "libc.so"]) == 0
    text = capsys.readouterr().out
    assert "Complete" in text and str(out) + ".zip" in text and "libc.so" in text
    assert Path(str(out) + ".zip").is_file()

    assert main(["dji-ui", "probe", "-o", str(tmp_path / "out2"), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["firmware"] == FW


def test_cli_probe_reports_an_incomplete_copy_and_a_refusal(tmp_path, monkeypatch, capsys):
    from opendj.__main__ import main

    adb = ProbeAdb()
    adb.short.add(EW)
    _wire(monkeypatch, tmp_path, adb)
    assert main(["dji-ui", "probe", "-o", str(tmp_path / "out")]) == 2
    assert "Incomplete" in capsys.readouterr().out

    _wire(monkeypatch, tmp_path, ProbeAdb(product="pixel_7"))
    assert main(["dji-ui", "probe", "-o", str(tmp_path / "out3")]) == 1
    assert "ERROR" in capsys.readouterr().out


def test_probe_output_is_ignored_by_git():
    ignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_text()
    assert "rotorlink-ui-probe*/" in ignore and "rotorlink-ui-probe*.zip" in ignore

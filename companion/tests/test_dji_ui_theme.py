"""DJI Base UI colours and fonts: the font validator, the recolor engine, the preview and the
PC-only plugin."""
from __future__ import annotations

import dataclasses
import os
import struct

import pytest
from fake_adb import FakeAdb

from opendj.__main__ import main
from opendj.core.config import AppPaths, Config, DjiUiPrefs
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus
from opendj.device.detect import DeviceState
from opendj.dji_ui.fonts import (
    BUILTIN_DJI_FONTS,
    STOCK_DJI_FONT,
    DjiFontStore,
    build_builtin_ttf,
    validate_sfnt_bytes,
    validate_sfnt_file,
)
from opendj.dji_ui.presets import DJI_PRESETS, recolor_rgba_bytes, render_dji_ui_preview
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.context import PluginContext


# --------------------------------------------------------------------------- #
# 1. 7-Gate SFNT (.ttf / .otf) Font Safety Validator & Built-in FPV Fonts
# --------------------------------------------------------------------------- #
def test_7_gate_sfnt_validator_accepts_builtins_and_rejects_corrupt_or_symlinks(tmp_path):
    store = DjiFontStore(tmp_path / "dji_fonts")
    fonts = store.list()
    ids = [f.id for f in fonts]
    assert ids == [STOCK_DJI_FONT, *(b[0] for b in BUILTIN_DJI_FONTS)]

    # Every built-in .ttf passes 7-gate validation and loads cleanly in FreeType (Qt QFontDatabase)
    for info in fonts[1:]:
        assert info.path is not None and info.path.is_file()
        raw = validate_sfnt_file(info.path)
        assert len(raw) >= 1024
        try:
            from PySide6.QtGui import QFontDatabase
            from PySide6.QtWidgets import QApplication

            if QApplication.instance() is None:
                os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
                QApplication([])
            fid = QFontDatabase.addApplicationFont(str(info.path))
            assert fid >= 0
            fams = QFontDatabase.applicationFontFamilies(fid)
            assert len(fams) >= 1 and "ROTORLINK" in fams[0]
            QFontDatabase.removeApplicationFont(fid)
        except ImportError:
            pass

    # Built-in fonts cannot be deleted
    with pytest.raises(OpendjError, match="Built-in font"):
        store.remove("rotorlink-tactical")

    # Gate 1: Symlink rejected
    real_ttf = store.resolve("rotorlink-mono").path
    sym_ttf = tmp_path / "linked.ttf"
    sym_ttf.symlink_to(real_ttf)
    with pytest.raises(OpendjError, match="symbolic links are blocked"):
        store.import_file(sym_ttf)

    # Gate 2: Tiny (< 512 B) truncated file rejected
    tiny = tmp_path / "tiny.ttf"
    tiny.write_bytes(b"\x00\x01\x00\x00" * 10)
    with pytest.raises(OpendjError, match="too small"):
        store.import_file(tiny)

    # Gate 3: Bad SFNT magic header rejected
    bad_magic = bytearray(build_builtin_ttf("rotorlink-tactical"))
    bad_magic[0:4] = b"BAD!"
    with pytest.raises(OpendjError, match="unrecognized font header"):
        validate_sfnt_bytes(bytes(bad_magic))

    # Gate 5: Out-of-bounds SFNT table offset rejected
    oob = bytearray(build_builtin_ttf("rotorlink-tactical"))
    # First table entry starts at byte 12: [tag:4][csum:4][offset:4][length:4]
    struct.pack_into(">II", oob, 20, len(oob) - 4, 128)
    with pytest.raises(OpendjError, match="extends past end of file"):
        validate_sfnt_bytes(bytes(oob))

    # Gate 6: Corrupt head.magicNumber (!= 0x5F0F3CF5) rejected
    bad_head = bytearray(build_builtin_ttf("rotorlink-bold"))
    magic_bytes = struct.pack(">I", 0x5F0F3CF5)
    idx = bad_head.find(magic_bytes)
    assert idx > 0
    bad_head[idx : idx + 4] = b"\xde\xad\xbe\xef"
    with pytest.raises(OpendjError, match="invalid SFNT head magic"):
        validate_sfnt_bytes(bytes(bad_head))

    # Importing a clean user .ttf succeeds and can be removed cleanly
    user_src = tmp_path / "MyPilotHUD.ttf"
    user_src.write_bytes(build_builtin_ttf("rotorlink-bold"))
    imported = store.import_file(user_src)
    assert imported.id == "mypilothud" and imported.builtin is False
    store.remove("mypilothud")
    assert "mypilothud" not in [f.id for f in store.list()]


# --------------------------------------------------------------------------- #
# 2. 5-Bucket Warning-Safe Recolor Engine & Live HUD Preview
# --------------------------------------------------------------------------- #
def test_recolor_preserves_video_alpha_and_flight_warnings():
    # 5 RGBA test pixels:
    # px0: alpha == 0 over camera VIDEO0 (must NEVER change)
    # px1: critical RED battery alert (228, 38, 38, 255)
    # px2: caution AMBER link alert (234, 152, 16, 255)
    # px3: stock DJI blue highlight (32, 136, 255, 240) -> remaps to Cyber Cyan accent
    # px4: dark translucent DJI card (18, 20, 26, 220) -> blends toward panel tint
    # px5: stock DJI OEM yellow highlight (#FACC15 = 250, 204, 21, 255) -> remaps to Cyber Cyan accent!
    src = bytes([
        99, 140, 210, 0,
        228, 38, 38, 255,
        234, 152, 16, 255,
        32, 136, 255, 240,
        18, 20, 26, 220,
        250, 204, 21, 255,
    ])

    prefs_safe = DjiUiPrefs(
        enabled=True,
        preset="cyber_cyan",
        preserve_warnings=True,
        tint_strength=80,
    )
    out_safe = recolor_rgba_bytes(src, prefs_safe)
    assert out_safe[0:4] == src[0:4]    # VIDEO0 transparent pixel 100% untouched!
    assert out_safe[4:8] == src[4:8]    # RED low-battery pixel 100% preserved!
    assert out_safe[8:12] == src[8:12]  # AMBER RC-link warning 100% preserved!
    # DJI blue & DJI OEM yellow highlights both shift to Cyber Cyan (#38BDF8)
    assert list(out_safe[12:16]) == [56, 189, 248, 240]
    assert list(out_safe[20:24]) == [56, 189, 248, 255]
    # Dark translucent card tinted toward #0B1324 while keeping alpha 220 and never getting brighter
    assert out_safe[19] == 220 and out_safe[16:19] != src[16:19]
    assert max(out_safe[16:19]) <= max(src[16:19])
    # Stock white text lands exactly on the theme's text colour (#E0F2FE)
    assert recolor_rgba_bytes(bytes([255, 255, 255, 255]), prefs_safe) == bytes([224, 242, 254, 255])

    # When pilot explicitly turns preserve_warnings OFF, red/amber recolor to accent too
    prefs_mono = dataclasses.replace(prefs_safe, preserve_warnings=False)
    out_mono = recolor_rgba_bytes(src, prefs_mono)
    assert out_mono[0:4] == src[0:4]    # VIDEO0 alpha==0 STILL untouched!
    assert out_mono[4:8] != src[4:8]    # Red recolored to cyan monochrome

    # Stock preset bypasses recoloring completely
    prefs_stock = dataclasses.replace(prefs_safe, preset="stock")
    assert recolor_rgba_bytes(src, prefs_stock) == src

    # Live preview renders valid PNGs across presets
    for pid in DJI_PRESETS:
        png = render_dji_ui_preview(DjiUiPrefs(preset=pid), size=(320, 180))
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 2000


# --------------------------------------------------------------------------- #
# 3. The plugin: PC-side studio only (no ROTORLINK mod applies the theme yet)
# --------------------------------------------------------------------------- #
def test_dji_ui_theme_plugin_is_pc_only_and_refuses_install_honestly(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("ROTORLINK_HOME", str(home))
    paths = dataclasses.replace(AppPaths.resolve(), data=home, logs=home / "logs",
                                config_file=home / "config.json")
    adb = FakeAdb()
    dev = DeviceState(present=True, transport="adb", serial=adb.serial, product=adb.product,
                      model_name="DJI Goggles 3", supported=True, adb_ready=True,
                      firmware_version="01.00.1600", firmware_confidence="verified",
                      selinux="enforcing", adb_available=True, usb_available=True)
    ctx = PluginContext(Config(), paths, EventBus())
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: dev)
    monkeypatch.setattr(ctx, "open_goggles", lambda *a, **k: adb)
    monkeypatch.setattr(ctx, "adb_for", lambda *a, **k: adb)
    reg = build_registry(ctx)

    ctx.update_dji_ui(preset="tactical_amber", font="rotorlink-tactical")
    st = reg.status("dji_ui_theme")
    assert st.installed is False and st.data["installable"] is False
    assert "Tactical Amber" in st.detail and "no rotorlink mod" in st.detail.lower()
    with pytest.raises(OpendjError) as exc:
        reg.install("dji_ui_theme")
    assert "cannot go on the goggles" in exc.value.message
    assert not ctx.is_recorded_installed("dji_ui_theme")
    reg.uninstall("dji_ui_theme")                       # nothing on the goggles: a no-op
    assert adb.cmds == [] and adb.files == {}

    assert main(["dji-ui", "presets"]) == 0
    assert "Cyber Cyan" in capsys.readouterr().out
    assert main(["dji-ui", "set", "--preset", "rotor_green", "--font", "rotorlink-bold"]) == 0
    capsys.readouterr()
    preview_png = tmp_path / "preview.png"
    assert main(["dji-ui", "preview", "-o", str(preview_png)]) == 0
    assert preview_png.is_file() and preview_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_dji_ui_gui_panel_and_studio_dialog(tmp_path):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None

    from opendj.gui.dji_ui_dialog import DjiUiDialog, DjiUiPanel

    paths = dataclasses.replace(
        AppPaths.resolve(),
        data=tmp_path / "gui_data",
        logs=tmp_path / "gui_data" / "logs",
        config_file=tmp_path / "gui_data" / "config.json",
    )
    ctx = PluginContext(Config(), paths, EventBus())
    reg = build_registry(ctx)

    panel = DjiUiPanel(ctx, reg)
    idx = panel.preset_combo.findData("tactical_amber")
    assert idx >= 0
    panel.preset_combo.setCurrentIndex(idx)
    assert ctx.config.dji_ui.preset == "tactical_amber"
    assert panel.preview.pixmap() is not None and not panel.preview.pixmap().isNull()

    dlg = DjiUiDialog(ctx)
    f_idx = dlg.font_combo.findData("rotorlink-tactical")
    assert f_idx >= 0
    dlg.font_combo.setCurrentIndex(f_idx)
    assert ctx.config.dji_ui.font == "rotorlink-tactical"
    dlg.tint_slider.setValue(60)
    assert ctx.config.dji_ui.tint_strength == 60
    dlg._on_reset_stock()
    assert ctx.config.dji_ui.preset == "stock" and ctx.config.dji_ui.font == "stock"
    dlg.close()
    panel.close()


def test_python_recolor_rgba_is_strictly_idempotent_and_preserves_black_shadows():
    # Representative DJI UI pixels in RGBA:
    #   0: transparent video pass-through (10, 20, 30, 0)
    #   1: critical red alert (228, 38, 38, 255)
    #   2: DJI OEM yellow highlight (250, 204, 21, 255)
    #   3: DJI blue highlight (40, 140, 250, 255)
    #   4: crisp white text (242, 242, 242, 255)
    #   5: dark charcoal menu panel (34, 37, 42, 230)
    #   6: pure black drop shadow (0, 0, 0, 180)
    raw = bytes([
        10, 20, 30, 0,
        228, 38, 38, 255,
        250, 204, 21, 255,
        40, 140, 250, 255,
        242, 242, 242, 255,
        34, 37, 42, 230,
        0, 0, 0, 180,
    ])

    for pid in DJI_PRESETS:
        if pid == "stock":
            continue
        cfg = DjiUiPrefs(enabled=True, preset=pid, tint_strength=80, preserve_warnings=True)
        pass1 = recolor_rgba_bytes(raw, cfg)
        pass2 = recolor_rgba_bytes(pass1, cfg)
        pass3 = recolor_rgba_bytes(pass2, cfg)
        assert pass2 == pass1, f"preset {pid} drifted on 2nd dirty-rect pass: {list(pass1)} vs {list(pass2)}"
        assert pass3 == pass1
        # Pure black drop-shadow (px 6) must never brighten into a glowing colored rectangle
        assert list(pass1[24:28]) == [0, 0, 0, 180]
        # Critical red warning (px 1) must stay untouched
        assert list(pass1[4:8]) == [228, 38, 38, 255]

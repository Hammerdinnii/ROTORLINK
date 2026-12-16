"""CLI commands for the PC-drawn menu, font packs, the DJI UI studio and the goggles' buttons.

::

    rotorlink fonts list                       # installed packs; * marks the one in use
    rotorlink fonts import PATH [--cell 12x18] # a pack folder, a .zip, or one PNG glyph sheet
    rotorlink fonts select ID                  # use it for the menu and the OSD
    rotorlink fonts remove ID
    rotorlink fonts preview [ID] -o out.png    # a specimen, drawn as the stream shows it
    rotorlink menu preview -o out.png [--keys down,ok] [--full]
    rotorlink buttons                          # the key map in use
    rotorlink buttons --watch                  # print the goggles' button events (read-only)
    rotorlink buttons --learn                  # record the joystick's codes into buttons.json
    rotorlink buttons --reset                  # back to the default codes
    rotorlink dji-ui probe [-o DIR]            # copy DJI's UI program files to the PC (read-only)

``buttons --watch/--learn`` only read input events over adb (see
:mod:`opendj.device.buttons`). Nothing here writes to the goggles.
"""
from __future__ import annotations

import argparse
import queue
import re
import time
from pathlib import Path


def _cell(text: str):
    m = re.fullmatch(r"\s*(\d{1,3})\s*[xX×]\s*(\d{1,3})\s*", text)
    if not m:
        raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, for example 12x18")
    return int(m.group(1)), int(m.group(2))


def _codepoint(text: str) -> int:
    m = re.fullmatch(r"(?:[Uu]\+|0x)?([0-9A-Fa-f]{1,6})", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("use a number or U+XXXX")
    return int(m.group(1), 16) if not text.strip().isdigit() else int(text)


def add_parsers(sub, context_and_registry, fail) -> None:
    """Register ``fonts``, ``menu`` and ``buttons`` on the main parser."""

    # -- fonts ----------------------------------------------------------------
    def fonts_list(args) -> int:
        _, _, pctx, _ = context_and_registry(console=False)
        current = pctx.config.osd.font
        enabled = pctx.is_recorded_installed("osd_font")
        print()
        for info in pctx.fonts.list():
            mark = "*" if info.id == current else " "
            state = "" if info.ok else "  [cannot be used]"
            print(f" {mark} {info.id:<24} {info.name}{state}\n     {info.detail}")
        print()
        if not enabled and current != "stock":
            print("note: the OSD / Font Engine is not installed, so the goggles use the stock font.")
        return 0

    def fonts_import(args) -> int:
        _, _, pctx, _ = context_and_registry(console=False)
        try:
            info = pctx.fonts.import_path(Path(args.path), cell=args.cell, columns=args.columns,
                                          first=args.first, name=args.name or "",
                                          pack_id=args.id or "")
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        print(f"imported '{info.id}': {info.detail}")
        if args.select:
            pctx.update_osd(font=info.id)
            print(f"'{info.id}' is now used for the menu and the OSD")
        return 0

    def fonts_select(args) -> int:
        _, _, pctx, _ = context_and_registry(console=False)
        try:
            pctx.fonts.load(args.id)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        pctx.update_osd(font=args.id)
        print(f"'{args.id}' is now used for the menu and the OSD")
        return 0

    def fonts_remove(args) -> int:
        _, _, pctx, _ = context_and_registry(console=False)
        try:
            pctx.fonts.remove(args.id)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        if pctx.config.osd.font == args.id:
            pctx.update_osd(font="stock")
        print(f"removed '{args.id}'")
        return 0

    def fonts_preview(args) -> int:
        from .osd.preview import font_specimen
        from .osd.theme import theme_for

        _, _, pctx, _ = context_and_registry(console=False)
        pack = args.id or pctx.config.osd.font
        try:
            font = pctx.fonts.load(pack)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        osd = pctx.config.osd
        img = font_specimen(font, text_px=args.px, theme=theme_for(osd.theme, osd.accent))
        Path(args.output).write_bytes(img.to_png())
        print(f"wrote {args.output} ({img.width}x{img.height}, {font.summary()})")
        return 0

    fp = sub.add_parser("fonts", help="font packs for the PC-drawn menu and OSD")
    fsub = fp.add_subparsers(dest="fonts_cmd", required=True)
    fsub.add_parser("list", help="installed packs").set_defaults(func=fonts_list)
    sp = fsub.add_parser("import", help="import a pack folder, .zip, or PNG glyph sheet")
    sp.add_argument("path")
    sp.add_argument("--cell", type=_cell, help="glyph cell size for a PNG sheet, e.g. 12x18")
    sp.add_argument("--columns", type=int, help="glyphs per row in a PNG sheet")
    sp.add_argument("--first", type=_codepoint, help="codepoint of the sheet's first cell (U+0020)")
    sp.add_argument("--name", help="display name for a PNG sheet")
    sp.add_argument("--id", help="pack id for a PNG sheet")
    sp.add_argument("--select", action="store_true", help="use it right away")
    sp.set_defaults(func=fonts_import)
    sp = fsub.add_parser("select", help="use a pack for the menu and the OSD")
    sp.add_argument("id")
    sp.set_defaults(func=fonts_select)
    sp = fsub.add_parser("remove", help="remove a pack from this PC")
    sp.add_argument("id")
    sp.set_defaults(func=fonts_remove)
    sp = fsub.add_parser("preview", help="write a specimen PNG")
    sp.add_argument("id", nargs="?")
    sp.add_argument("-o", "--output", default="font-preview.png")
    sp.add_argument("--px", type=int, default=36, help="line height on the 1080p panel")
    sp.set_defaults(func=fonts_preview)

    # -- menu -----------------------------------------------------------------
    def menu_preview(args) -> int:
        from .osd.menu import Key
        from .osd.preview import compose, layer_png

        _, _, pctx, reg = context_and_registry(console=False)
        ctl = reg.get("osd_menu").controller(pctx)
        ctl._run_async = False                 # a preview runs each change before drawing
        ctl.open()
        for k in [k for k in (args.keys or "").split(",") if k.strip()]:
            try:
                ctl.press(Key(k.strip().lower()))
            except ValueError:
                print(f"unknown key '{k}' (use up, down, left, right, ok, back)")
                return 2
        if args.full:
            data = compose(pctx.overlay).to_png()
        else:
            data = layer_png(pctx.overlay, "menu")
        if data is None:
            print("the menu is closed after those keys; nothing to draw")
            return 1
        Path(args.output).write_bytes(data)
        view = ctl.view()
        print(f"wrote {args.output}: {view.title if view else 'menu'}")
        return 0

    mp = sub.add_parser("menu", help="the PC-drawn menu in the Sim Display stream")
    msub = mp.add_subparsers(dest="menu_cmd", required=True)
    sp = msub.add_parser("preview", help="draw the menu to a PNG, as the goggles show it")
    sp.add_argument("-o", "--output", default="menu-preview.png")
    sp.add_argument("--keys", help="keys to press first, e.g. down,down,ok (changes apply!)")
    sp.add_argument("--full", action="store_true", help="the whole 1920x1080 frame")
    sp.set_defaults(func=menu_preview)

    # -- buttons --------------------------------------------------------------
    def _reader(pctx, on_event):
        from .device.adb import find_adb
        from .device.buttons import ButtonReader

        def serial():
            st = pctx.detect(max_age=2.0)
            return st.serial if st.adb_ready else None
        return ButtonReader(find_adb(pctx.config.adb_path()), serial, on_event,
                            log=lambda m: print(f"  ({m})"))

    def buttons(args) -> int:
        from .osd.input import KEY_BACK, VERIFIED_CODES
        from .osd.menu import Key

        _, _, pctx, _ = context_and_registry(console=False)
        store = pctx.keymaps
        if args.reset:
            store.reset()
            print("button map reset to the default codes")
            return 0
        if not (args.watch or args.learn):
            km = store.load()
            print(f"\nbutton map ({'learned' if km.learned else 'default codes'}; {store.path}):")
            def tag(code):
                if code in VERIFIED_CODES:
                    return "verified"
                return "learned" if km.learned else "assumed"

            for key, codes in km.describe().items():
                shown = ", ".join(f"{c} ({tag(c)})" for c in codes) or "-"
                print(f"  {key:<6} {shown}")
            print("\nopen the menu: press Back twice, quickly. With no PC attached that opens the "
                  "goggles' own menu\n(also under More > ROTORLINK Menu); while Sim Display streams "
                  "it opens the PC-drawn one.\n")
            return 0

        events: "queue.Queue" = queue.Queue()
        try:
            reader = _reader(pctx, events.put)
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        print("\nReading the goggles' buttons (read-only). The goggles must be connected with "
              "Sim Display running;\notherwise their own UI holds the buttons and nothing shows up.")
        reader.start()
        try:
            if args.watch:
                print("Press buttons on the goggles. Ctrl+C to stop.\n")
                while True:
                    try:
                        ev = events.get(timeout=0.5)
                    except queue.Empty:
                        if reader.state == "unavailable":
                            print(f"cannot read buttons: {reader.detail}")
                            return 1
                        continue
                    print(f"  {ev.device or '?':<20} code {ev.code:>4} (0x{ev.code:03x})  "
                          f"{({0: 'up', 1: 'down', 2: 'repeat'}).get(ev.value, ev.value)}")
            km = store.load()
            for key in (Key.UP, Key.DOWN, Key.LEFT, Key.RIGHT, Key.OK):
                print(f"Push the joystick {key.value.upper()} (or press it in, for OK) …", flush=True)
                code = _next_press(events, reader, exclude={KEY_BACK}, timeout=args.timeout)
                if code is None:
                    print("no press seen; nothing was saved")
                    return 1
                km.learn(key, code)
                print(f"  {key.value} = code {code}")
            store.save(km)
            print(f"saved to {store.path}. The menu uses it from the next start.")
            return 0
        except KeyboardInterrupt:
            print()
            return 0
        finally:
            reader.stop()

    def _next_press(events, reader, exclude, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if reader.state == "unavailable":
                print(f"cannot read buttons: {reader.detail}")
                return None
            try:
                ev = events.get(timeout=0.5)
            except queue.Empty:
                continue
            if ev.value == 1 and ev.code not in exclude:
                return ev.code
        return None

    sp = sub.add_parser("buttons", help="the goggles' button map (read-only over adb)")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--watch", action="store_true", help="print button events as they happen")
    g.add_argument("--learn", action="store_true", help="record the joystick's codes")
    g.add_argument("--reset", action="store_true", help="forget learned codes")
    sp.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for each press")
    sp.set_defaults(func=buttons)

    # -- dji-ui (the DJI Base UI theme & font studio, PC-side) ---------------
    def cmd_dji_ui(args) -> int:
        import json as _json

        from .dji_ui.fonts import STOCK_DJI_FONT
        from .dji_ui.presets import DJI_PRESETS, preset_for, render_dji_ui_preview

        sub_cmd = getattr(args, "dji_cmd", None) or "status"
        if sub_cmd == "probe":
            from .device.ui_probe import format_report

            as_json = bool(getattr(args, "json", False))
            _, _, _, reg = context_and_registry(console=not as_json)
            try:
                rep = reg.ui_probe(out_dir=Path(args.output) if args.output else None,
                                   all_libs=bool(args.all_libs), libs=tuple(args.lib or ()))
            except Exception as exc:  # noqa: BLE001
                return fail(exc)
            if as_json:
                print(_json.dumps(rep.as_dict(), indent=2))
            else:
                print()
                print(format_report(rep))
                print()
            return 0 if rep.ok else 2

        _, _, pctx, _ = context_and_registry(console=False)
        d = pctx.config.dji_ui

        if sub_cmd == "status":
            p = preset_for(d.preset)
            f = pctx.dji_fonts.resolve(d.font)
            payload = {
                "enabled": d.enabled,
                "preset": p.id,
                "preset_name": p.name,
                "accent_hex": d.accent_hex,
                "text_hex": d.text_hex,
                "panel_hex": d.panel_hex,
                "tint_strength": d.tint_strength,
                "preserve_warnings": d.preserve_warnings,
                "font": f.id,
                "font_name": f.name,
            }
            if getattr(args, "json", False):
                print(_json.dumps(payload, indent=2))
            else:
                print(f"\nDJI Base UI: {'ENABLED' if d.enabled else 'DISABLED'} (PC preview)")
                print(f"  preset   : {p.name} ({p.id})")
                print(
                    f"  colors   : accent={d.accent_hex}  text={d.text_hex}  "
                    f"panel={d.panel_hex} ({d.tint_strength}% tint)"
                )
                wstate = "PROTECTED (red/amber preserved)" if d.preserve_warnings else "recolored"
                print(f"  warnings : {wstate}")
                print(f"  font     : {f.name} ({f.id})\n")
            return 0

        if sub_cmd == "presets":
            for p in DJI_PRESETS.values():
                mark = "*" if p.id == d.preset else " "
                print(f" {mark} {p.id:<16} {p.name:<20} accent={p.accent_hex}  {p.summary}")
            return 0

        if sub_cmd == "fonts":
            for f in pctx.dji_fonts.list():
                mark = "*" if f.id == d.font else " "
                tag = "built-in" if f.builtin else "imported"
                print(f" {mark} {f.id:<22} {f.name:<28} [{tag}]")
            return 0

        if sub_cmd == "import-font":
            try:
                info = pctx.dji_fonts.import_file(Path(args.path), font_id=args.id)
            except Exception as exc:  # noqa: BLE001
                return fail(exc)
            print(f"imported verified SFNT font '{info.id}' ({info.size_bytes} B)")
            if args.select:
                pctx.update_dji_ui(font=info.id)
                print(f"'{info.id}' is now active for Base DJI UI")
            return 0

        if sub_cmd == "remove-font":
            try:
                pctx.dji_fonts.remove(args.id)
            except Exception as exc:  # noqa: BLE001
                return fail(exc)
            if pctx.config.dji_ui.font.lower() == args.id.lower():
                pctx.update_dji_ui(font=STOCK_DJI_FONT)
            print(f"removed Base DJI UI font '{args.id}'")
            return 0

        if sub_cmd == "set":
            changes = {}
            if args.preset:
                changes["preset"] = args.preset
            if args.accent:
                changes["accent_hex"] = args.accent
            if args.text_color:
                changes["text_hex"] = args.text_color
            if args.panel_color:
                changes["panel_hex"] = args.panel_color
            if args.tint is not None:
                changes["tint_strength"] = max(0, min(100, int(args.tint)))
            if args.warnings:
                changes["preserve_warnings"] = args.warnings == "keep"
            if args.font:
                resolved = pctx.dji_fonts.resolve(args.font)
                if resolved.id.lower() != args.font.lower():
                    print(f"ERROR: unknown DJI Base UI font '{args.font}' (run 'rotorlink dji-ui fonts')")
                    return 2
                changes["font"] = resolved.id
            if args.enabled:
                changes["enabled"] = args.enabled == "on"
            if not changes:
                print("nothing changed (pass --preset, --font, --accent, --tint, or --warnings)")
                return 0
            pctx.update_dji_ui(**changes)
            print("updated Base DJI UI:", ", ".join(f"{k}={v}" for k, v in changes.items()))
            return 0

        if sub_cmd == "reset":
            pctx.update_dji_ui(
                enabled=True,
                preset="stock",
                font=STOCK_DJI_FONT,
                preserve_warnings=True,
                tint_strength=75,
            )
            print("reset Base DJI UI to factory Stock DJI colors and font")
            return 0

        if sub_cmd == "preview":
            finfo = pctx.dji_fonts.resolve(pctx.config.dji_ui.font)
            png = render_dji_ui_preview(pctx.config.dji_ui, font_path=finfo.path)
            Path(args.output).write_bytes(png)
            print(f"wrote Base DJI UI preview to {args.output} ({len(png)} bytes)")
            return 0

        return 2

    dp = sub.add_parser("dji-ui", help="design and preview DJI UI colours and .ttf/.otf fonts (PC-side)")
    dp.set_defaults(func=cmd_dji_ui, dji_cmd="status", json=False)
    dsub = dp.add_subparsers(dest="dji_cmd")
    dsp = dsub.add_parser("status", help="show current Base DJI UI theme, colors & font")
    dsp.add_argument("--json", action="store_true")
    dsp.set_defaults(func=cmd_dji_ui)
    dsub.add_parser("presets", help="list built-in Base DJI UI color presets").set_defaults(func=cmd_dji_ui)
    dsub.add_parser("fonts", help="list built-in & imported SFNT (.ttf/.otf) Base DJI UI fonts"
                    ).set_defaults(func=cmd_dji_ui)
    dsp = dsub.add_parser("import-font", help="7-gate validate & import a .ttf or .otf font")
    dsp.add_argument("path")
    dsp.add_argument("--id", help="optional custom font id")
    dsp.add_argument("--select", action="store_true", help="activate this font immediately")
    dsp.set_defaults(func=cmd_dji_ui)
    dsp = dsub.add_parser("remove-font", help="remove an imported custom .ttf/.otf font")
    dsp.add_argument("id")
    dsp.set_defaults(func=cmd_dji_ui)
    dsp = dsub.add_parser("set", help="change Base DJI UI preset, colors, warning safety or font")
    dsp.add_argument("--preset", choices=["stock", "cyber_cyan", "tactical_amber", "rotor_green",
                                          "night_red", "stealth_violet", "custom"])
    dsp.add_argument("--accent", help="custom highlight hex color, e.g. #38BDF8")
    dsp.add_argument("--text-color", dest="text_color", help="custom text hex color, e.g. #E0F2FE")
    dsp.add_argument("--panel-color", dest="panel_color", help="custom panel hex color, e.g. #0B1324")
    dsp.add_argument("--tint", type=int, help="translucent panel tint percentage (0..100)")
    dsp.add_argument("--warnings", choices=["keep", "recolor"],
                     help="keep (default) or recolor red/amber low-battery & link alerts")
    dsp.add_argument("--font", help="font id from 'rotorlink dji-ui fonts'")
    dsp.add_argument("--enabled", choices=["on", "off"])
    dsp.set_defaults(func=cmd_dji_ui)
    dsub.add_parser("reset", help="revert Base DJI UI to factory Stock DJI").set_defaults(func=cmd_dji_ui)
    dsp = dsub.add_parser("preview", help="render a live Base DJI UI HUD preview PNG")
    dsp.add_argument("-o", "--output", default="dji-ui-preview.png")
    dsp.set_defaults(func=cmd_dji_ui)
    dsp = dsub.add_parser(
        "probe", help="copy DJI's own UI program files off the goggles for the native-menu mapping "
                      "(reads only; keep the result private)")
    dsp.add_argument("-o", "--output", help="folder to write (default: rotorlink-ui-probe-<firmware>-<time>)")
    dsp.add_argument("--all-libs", action="store_true",
                     help="copy every library the UI has loaded, not only DJI's UI ones")
    dsp.add_argument("--lib", action="append", metavar="NAME",
                     help="also copy this loaded library (file name or full path); repeatable")
    dsp.add_argument("--json", action="store_true")
    dsp.set_defaults(func=cmd_dji_ui)

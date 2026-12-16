"""ROTORLINK Companion entry point: GUI by default, a full CLI for everything else.

    rotorlink                        # launch the Companion GUI (needs PySide6)
    rotorlink app [--port N]         # serve the ROTORLINK web app on this PC and open it
    rotorlink detect                 # find goggles; print model, firmware, state
    rotorlink status [<plugin>]      # ROTORLINK on the goggles (rld), or one plugin
    rotorlink start|stop|restart     # start / end / reload the mods on the goggles
    rotorlink boot [on|off|never]    # start at power-on; boot auto-rearm: start on USB connect
    rotorlink config <mod> [k=v ...] # a mod's settings on the goggles
    rotorlink logs [-n N]            # rld's log on the goggles
    rotorlink legacy clean [--yes]   # remove what the 0.4 Companion left (dry run by default)
    rotorlink check                  # read-only: firmware and SELinux of the goggles
    rotorlink doctor                 # which adb / FFmpeg / USB / GUI / web app this copy uses
    rotorlink plugins                # list plugins (built-in and third-party) and their status
    rotorlink plugins new|trust|untrust|folder         # add your own plugins
    rotorlink install|uninstall <id> # a plugin (the goggles' mods: in the ROTORLINK app)
    rotorlink watch [--stream]       # wait for USB connect and start the mods
    rotorlink stream [--test]        # start the Sim Display stream (or a no-hardware self-test)
    rotorlink dashboard              # serve the local web dashboard
    rotorlink fonts list|import|select|remove|preview   # font packs (PC only)
    rotorlink menu preview -o menu.png                  # draw the PC-drawn menu
    rotorlink buttons [--watch|--learn|--reset]         # the goggles' button map
    rotorlink devices                                   # cameras / capture cards / USB receivers
    rotorlink stream --device NAME [--device-mode 720x480@30]   # stream a camera / receiver
    rotorlink pip status|set|preview                    # picture-in-picture (PC window)
    rotorlink native analyze|receive|tap|selftest       # native video (research)
    rotorlink survey [--json] [-o FILE]                 # read-only goggles survey (research)
    rotorlink version

``opendj`` is the same program under its 0.4 name.
"""
from __future__ import annotations

import argparse
import json
import sys

from .core.config import AppContext
from .core.events import EventBus
from .core.logging_setup import setup_logging
from .plugins import build_registry
from .plugins.context import PluginContext
from .version import __version__


def _context_and_registry(console=True):
    ctx_app = AppContext.build()
    bus = EventBus()
    setup_logging(bus, log_dir=ctx_app.paths.logs, console=console, level="info")
    pctx = PluginContext(ctx_app.config, ctx_app.paths, bus)
    return ctx_app, bus, pctx, build_registry(pctx)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_detect(args) -> int:
    _, _, pctx, _ = _context_and_registry()
    st = pctx.detect()
    print("\nDevice:", st.detail)
    print(f"  present={st.present} transport={st.transport} supported={st.supported}")
    if st.model_name:
        print(f"  model={st.model_name} firmware={st.firmware_version or '?'} "
              f"({st.firmware_confidence or '?'}) selinux={st.selinux or '?'}")
    if st.adb_ready:
        s = pctx.rld_status(state=st)
        print(f"  ROTORLINK: {s.summary() if s else 'not installed (install it with: rotorlink app)'}")
    if st.service_mode_needed:
        print("  -> developer mode will be enabled automatically when needed.")
    if not st.adb_available:
        print("  note: adb not found — install Android platform-tools (docs/legacy/INSTALL.md).")
    if not st.usb_available:
        print("  note: USB backend (pyusb/libusb) not available — see docs/legacy/INSTALL.md.")
    return 0


def cmd_check(args) -> int:
    """Read-only report: firmware, SELinux, the scanner's view, and the verdict."""
    from .device.check import format_report

    _, _, _, reg = _context_and_registry(console=not args.json)
    try:
        report = reg.check_device()        # enables developer mode first if it is off
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    if args.json:
        print(json.dumps(report.as_dict(), indent=2))
    else:
        print()
        print(format_report(report))
        print()
    return 0


def _first_line(cmd) -> str:
    import subprocess

    from .core.subproc import TEXT, no_window
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=20, **TEXT, **no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        return f"does not run ({exc})"
    lines = [ln.strip() for ln in (out.stdout or out.stderr or "").splitlines() if ln.strip()]
    return lines[0] if lines else f"exit code {out.returncode}"


def cmd_doctor(args) -> int:
    """What this copy of the Companion has to work with. Talks to no device."""
    from .core.errors import OpendjError
    from .device.adb import find_adb
    from .device.usb_link import usb_status
    from .media.encoder import find_ffmpeg
    from .platform import webapp

    ctx_app, _, _, _ = _context_and_registry(console=False)
    cfg, rows = ctx_app.config, []

    def row(name, ok, detail, required=True):
        rows.append((name, ok, detail, required))

    for name, find, version_args in (("adb", lambda: find_adb(cfg.adb_path()), ["version"]),
                                     ("FFmpeg", lambda: find_ffmpeg(cfg.ffmpeg_path()), ["-version"])):
        try:
            path = find()
            row(name, True, f"{path}  [{_first_line([path, *version_args])}]")
        except OpendjError as exc:
            row(name, False, exc.message)
    try:
        row("web app", True, str(webapp.find_build()), required=args.strict)
    except OpendjError as exc:
        row("web app", False, f"{exc.message} {webapp.BUILD_COMMAND}", required=args.strict)
    usb_ok, usb_detail = usb_status()
    row("USB", usb_ok, usb_detail, required=args.strict)
    try:
        import PySide6
        row("GUI", True, f"PySide6 {PySide6.__version__}", required=args.strict)
    except Exception as exc:  # noqa: BLE001
        row("GUI", False, f"PySide6 not available ({exc})", required=args.strict)

    print(f"\nROTORLINK Companion {__version__} "
          f"({'packaged app' if getattr(sys, 'frozen', False) else 'from source'})\n")
    for name, ok, detail, required in rows:
        mark = "ok  " if ok else ("FAIL" if required else "--  ")
        print(f"  {mark} {name:<9} {detail}")
    print()
    return 0 if all(ok for _, ok, _, required in rows if required) else 1


def cmd_install(args) -> int:
    _, _, _, reg = _context_and_registry()
    try:
        reg.install(args.plugin)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return 0


def cmd_uninstall(args) -> int:
    _, _, _, reg = _context_and_registry()
    try:
        reg.uninstall(args.plugin, allow_unverified_firmware=args.unverified_firmware)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return 0


def cmd_status(args) -> int:
    _, _, pctx, reg = _context_and_registry(console=False)
    if args.plugin:
        try:
            s = reg.status(args.plugin)
        except Exception as exc:  # noqa: BLE001 - e.g. an unknown plugin id
            return _fail(exc)
        if args.json:
            print(json.dumps(dict(id=args.plugin, **s.as_dict()), indent=2, default=str))
        else:
            print(f"{args.plugin}: installed={s.installed} running={s.running} "
                  f"available={s.available}\n  {s.detail}")
        return 0
    return _print_rld_status(pctx, args.json)


def _print_rld_status(pctx, as_json: bool) -> int:
    from .core.errors import OpendjError
    from .platform import rld

    dev = pctx.detect(max_age=0)
    if not dev.adb_ready:
        if as_json:
            print(json.dumps({"device": dev.as_dict(), "rotorlink": None}, indent=2))
            return 1
        return _fail(OpendjError(dev.detail if dev.present else "No goggles are ready over adb.",
                                 hint="Connect the goggles and turn them on; 'rotorlink detect' says more."))
    try:
        s = rld.status(pctx.adb_for(dev))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    if as_json:
        print(json.dumps({"device": dev.as_dict(), "rotorlink": s.as_dict() if s else None}, indent=2))
        return 0
    print(f"\n{dev.model_name or 'Goggles'} · firmware {dev.firmware_version or '?'} "
          f"· SELinux {dev.selinux or '?'}")
    if s is None:
        print("  ROTORLINK is not installed. Install it with the ROTORLINK app: rotorlink app\n")
        return 0
    print(f"  {s.summary()}")
    for m in s.mods:
        print(f"    {m.kind:<4}  {m.id:<18} {m.version}")
    if s.last_crash:
        print(f"  last crash: {s.last_crash}" + (f" (suspect: {s.suspect})" if s.suspect else ""))
    if s.tree:
        print(f"  tree: {s.tree}")
    print()
    return 0


# -- the ROTORLINK platform on the goggles ----------------------------------- #
def cmd_session(args) -> int:
    """start | stop | restart the mods on the goggles."""
    _, _, _, reg = _context_and_registry()
    try:
        if args.command == "stop":
            reg.session_stop()
            print("the mods stopped; the goggles' own UI is back")
            return 0
        s = reg.session_start() if args.command == "start" else reg.session_restart()
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    print(s.summary() if s else "started")
    return 0


def cmd_logs(args) -> int:
    _, _, _, reg = _context_and_registry(console=False)
    try:
        text = reg.rld_log(args.lines)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    print(text)
    return 0


def cmd_config(args) -> int:
    values = {}
    for pair in args.values:
        k, eq, v = pair.partition("=")
        if not eq or not k:
            print(f"\nERROR: expected key=value, got {pair!r}")
            return 2
        values[k] = v
    _, _, _, reg = _context_and_registry(console=False)
    try:
        r = reg.mod_config(args.mod, values or None)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    if args.json:
        print(json.dumps(r, indent=2))
        return 0
    for k, v in sorted((r.get("config") or {}).items()):
        print(f"  {k} = {v}")
    if values and r.get("reload"):
        print("saved; 'rotorlink restart' applies it to the running mods")
    elif values:
        print("saved")
    return 0


def cmd_legacy(args) -> int:
    _, _, _, reg = _context_and_registry(console=not args.json)
    yes = args.legacy_cmd == "clean" and args.yes
    try:
        res = reg.legacy_clean(yes=yes)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    if args.json:
        print(json.dumps(res.as_dict(), indent=2))
        return 0
    lines = res.scan.lines()
    if not lines:
        print("\nNothing of the 0.4 Companion is on these goggles.")
    elif res.dry_run:
        print("\nThe 0.4 Companion left this on the goggles (nothing was changed):\n")
        print("\n".join(f"  {ln}" for ln in lines))
        print("\nRemove it with: rotorlink legacy clean --yes")
    else:
        print(f"\nRemoved {len(res.removed)} item(s).")
        for p in res.kept:
            print(f"  kept: {p}")
    for note in res.notes:
        print(f"  note: {note}")
    print()
    return 0


def cmd_app(args) -> int:
    """Serve the ROTORLINK web app on this PC and open it in the browser."""
    import time

    from .platform import webapp

    try:
        launch = webapp.serve(port=webapp.DEFAULT_PORT if args.port is None else args.port)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    print(f"\nThe ROTORLINK app: {launch.url}")
    if launch.adb_server_running:
        print(f"\n{webapp.ADB_WARNING}")
        stop = args.kill_adb
        if stop is None and sys.stdin.isatty():
            stop = input("Stop the adb server now? [y/N] ").strip().lower() in ("y", "yes")
        if stop:
            try:
                from .device.adb import Adb, find_adb
                Adb(find_adb(AppContext.build().config.adb_path())).kill_server()
                print("adb server stopped.")
            except Exception as exc:  # noqa: BLE001
                print(f"could not stop it: {exc}")
    if not args.no_browser and not webapp.open_browser(launch.url):
        print("Open that address in Chrome or Edge (WebUSB).")
    if not launch.here:
        print("(served by another Companion window)")
        return 0
    print("Serving — press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        webapp.stop()
    return 0


def _apply_stream_opts(cfg, args) -> None:
    if args.fps:
        cfg.stream.fps = args.fps
    if args.mbit:
        cfg.stream.mbit = args.mbit
    if args.display is not None:
        cfg.stream.display = args.display
    if args.encoder:
        cfg.stream.encoder = args.encoder
    if args.opentrack_port is not None:
        cfg.stream.opentrack_port = args.opentrack_port
    if args.device:
        cfg.stream.source, cfg.stream.device = "device", args.device
    if args.source:
        cfg.stream.source = args.source
    if args.device_mode is not None:
        cfg.stream.device_mode = args.device_mode


def cmd_stream(args) -> int:
    if args.test:
        from .media.streamer import selftest
        _, bus, _, _ = _context_and_registry()
        res = selftest(bus, seconds=args.seconds)
        print("\nself-test result:", res)
        ok = res.get("received_videos", 0) > 0
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1

    ctx_app, _, pctx, reg = _context_and_registry()
    _apply_stream_opts(ctx_app.config, args)
    plugin = reg.get("sim_display")
    try:
        reg.start("sim_display")
        print("streaming — press Ctrl+C to stop")
        if plugin.streamer:
            plugin.streamer.wait()
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    finally:
        reg.stop("sim_display")
    return 0


def cmd_dashboard(args) -> int:
    from .dashboard.server import serve
    ctx_app, bus, pctx, reg = _context_and_registry()
    host = args.host or ctx_app.config.dashboard_host
    port = args.port or ctx_app.config.dashboard_port
    return serve(reg, pctx, bus, host=host, port=port)


def cmd_boot(args) -> int:
    sub_cmd = getattr(args, "boot_cmd", None) or "status"
    if sub_cmd == "status":
        ctx_app, _, pctx, _ = _context_and_registry(console=False)
        dev = pctx.detect()
        s = pctx.rld_status(state=dev) if dev.adb_ready else None
        payload = {
            "auto_rearm": ctx_app.config.auto_rearm,
            "auto_stream": ctx_app.config.auto_stream,
            "device_present": dev.present,
            "adb_ready": dev.adb_ready,
            "boot": s.boot_mode if s else None,
            "rotorlink": s.as_dict() if s else None,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2))
            return 0
        print(f"\nStartup (ROTORLINK Companion {__version__}):\n")
        if s is not None:
            print(f"  Start at power-on   {s.boot_mode}  (rotorlink boot on|off|never)")
        elif dev.adb_ready:
            print("  Start at power-on   ROTORLINK is not installed on these goggles")
        else:
            print("  Start at power-on   (connect the goggles to read it)")
        print(f"  Start on USB plug   {'on' if ctx_app.config.auto_rearm else 'off'}  "
              "(rotorlink boot auto-rearm on|off)")
        print(f"  Stream on USB plug  {'on' if ctx_app.config.auto_stream else 'off'}")
        print()
        return 0

    if sub_cmd == "auto-rearm":
        _, _, pctx, _ = _context_and_registry(console=False)
        changes = {"auto_rearm": args.state == "on"}
        if getattr(args, "stream", None) is not None:
            changes["auto_stream"] = args.stream == "on"
        elif args.state == "off":
            changes["auto_stream"] = False
        if changes.get("auto_rearm") or changes.get("auto_stream"):
            # CLI opt-in counts as explicit user consent on this PC.
            pctx.config.accepted_risk = True
        pctx.update_startup(**changes)
        print(f"start the mods on USB plug-in: {'on' if pctx.config.auto_rearm else 'off'} "
              f"(and stream: {'on' if pctx.config.auto_stream else 'off'})")
        return 0

    if sub_cmd in ("on", "off", "never"):
        _, _, _, reg = _context_and_registry()
        try:
            s = reg.set_boot_mode(sub_cmd)
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        print(f"start at power-on: {s.boot_mode}")
        return 0

    return 2


def cmd_watch(args) -> int:
    import time

    from .device.auto_connect import AutoConnectController

    ctx_app, bus, pctx, reg = _context_and_registry()
    ctx_app.config.accepted_risk = True
    ctx_app.config.auto_rearm = True
    if args.stream:
        ctx_app.config.auto_stream = True
    watcher = AutoConnectController(reg, pctx, bus)
    watcher.start()
    mode = "start the mods + stream" if ctx_app.config.auto_stream else "start the mods"
    print(f"\nWatching USB for DJI Goggles 3 ({mode}) — press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        reg.shutdown()
    return 0


def cmd_analog(args) -> int:
    from .device.sparrow2 import format_sparrow2_report
    from .plugins.analog_vrx.channels import BAND_ORDER, BANDS

    sub_cmd = getattr(args, "analog_cmd", None) or "status"
    if sub_cmd == "channels":
        print("\n5.8 GHz Analog FPV Frequency Table (48 channels):\n")
        for code in BAND_ORDER:
            b = BANDS[code]
            freqs = "  ".join(f"{code}{i}:{mhz}" for i, mhz in enumerate(b.frequencies_mhz, start=1))
            print(f"  {b.name:<10}  {freqs}")
        print()
        return 0

    if sub_cmd == "status":
        _, _, _, reg = _context_and_registry(console=False)
        st = reg.status("analog_vrx")
        if getattr(args, "json", False):
            print(json.dumps(st.as_dict(), indent=2, default=str))
        else:
            print(f"\nAnalog VRX: {st.detail}\n")
        return 0

    if sub_cmd == "probe":
        _, _, _, reg = _context_and_registry(console=not args.json)
        try:
            rep = reg.sparrow2_probe()
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        if args.json:
            print(json.dumps(rep.as_dict(), indent=2))
        else:
            print()
            print(format_sparrow2_report(rep))
            print()
        return 0

    if sub_cmd == "rescue":
        _, _, _, reg = _context_and_registry(console=not args.json)
        try:
            res = reg.sparrow2_rescue(allow_reset=bool(args.reset))
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"\nSparrow2 die state: {res['before_state']} ({res['usb_id'] or '-'})")
            print(f"  action: {res['action_taken']}")
            print(f"  {res['advice']}\n")
        return 0

    return 2


def cmd_backup(args) -> int:
    from .device.backup import format_backup_report, format_verify_report

    sub_cmd = getattr(args, "backup_cmd", None) or "list"
    if sub_cmd == "list":
        _, _, _, reg = _context_and_registry(console=False)
        items = reg.backup_list()
        if getattr(args, "json", False):
            print(json.dumps({"backups": items}, indent=2))
        elif not items:
            print(f"\nNo partition backups saved yet under {reg.backups_root}.\n"
                  "  Run: rotorlink backup create\n")
        else:
            print(f"\nSaved partition backups ({len(items)}):\n")
            for b in items:
                mb = b["total_bytes"] / (1024 * 1024)
                print(f"  {b['id']}  {b['model_name']} · fw {b['firmware'] or '?'} · "
                      f"{b['partition_count']} partitions ({mb:.2f} MiB)")
            print()
        return 0

    if sub_cmd == "create":
        _, _, _, reg = _context_and_registry(console=not args.json)
        only = [x.strip() for x in args.partitions.split(",") if x.strip()] if args.partitions else None
        try:
            summary = reg.backup_create(
                out_dir=args.out, only=only, include_userdata=bool(args.include_userdata)
            )
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        if args.json:
            print(json.dumps(summary.as_dict(), indent=2))
        else:
            print()
            print(format_backup_report(summary))
            print()
        return 0

    if sub_cmd == "verify":
        _, _, _, reg = _context_and_registry(console=False)
        try:
            rep = reg.backup_verify(args.dir, check_live=bool(args.live))
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        if args.json:
            print(json.dumps(rep.as_dict(), indent=2))
        else:
            print()
            print(format_verify_report(rep))
            print()
        return 0 if rep.ok else 1

    if sub_cmd == "restore":
        _, _, _, reg = _context_and_registry(console=not args.json)
        parts = [x.strip() for x in args.partitions.split(",") if x.strip()] if args.partitions else None
        try:
            rep = reg.backup_restore(args.dir, partitions=parts, confirm=bool(args.yes))
        except Exception as exc:  # noqa: BLE001
            return _fail(exc)
        if args.json:
            print(json.dumps(rep.as_dict(), indent=2))
        else:
            print(f"\n9-Gate Safe Restore complete ({len(rep.gates_passed)}/9 gates passed):")
            print(f"  restored  : {', '.join(rep.restored) or 'none'}")
            print(f"  unchanged : {', '.join(rep.skipped_unchanged) or 'none'}\n")
        return 0

    return 2


def cmd_version(args) -> int:
    print(f"ROTORLINK {__version__}")
    return 0


def cmd_gui(args) -> int:
    try:
        from .gui.app import main as gui_main
    except Exception as exc:  # noqa: BLE001
        print("The GUI needs PySide6 (pip install PySide6). Falling back to CLI help.\n"
              f"  ({exc})\n")
        return 2
    return gui_main()


def _fail(exc) -> int:
    from .core.errors import OpendjError
    if isinstance(exc, OpendjError):
        print(f"\nERROR: {exc.message}")
        if exc.hint:
            print(f"  → {exc.hint}")
    else:
        print(f"\nERROR: {exc}")
    return 1


# --------------------------------------------------------------------------- #
# Argument parser
# --------------------------------------------------------------------------- #
def _positive(kind):
    def parse(text: str):
        try:
            value = kind(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
        if value <= 0:
            raise argparse.ArgumentTypeError(f"must be greater than 0: {text!r}")
        return value
    return parse


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rotorlink",
        description="ROTORLINK Companion for DJI Goggles 3 & N3 (also invokable as 'opendj').",
    )
    p.set_defaults(func=cmd_gui)
    sub = p.add_subparsers(dest="command")

    def stream_opts(sp):
        sp.add_argument("--fps", type=_positive(int))
        sp.add_argument("--mbit", type=_positive(float))
        sp.add_argument("--display", type=int)
        sp.add_argument("--encoder", choices=["h264_nvenc", "h264_amf", "h264_qsv",
                                              "h264_vaapi", "h264_videotoolbox", "libx264"])
        sp.add_argument("--opentrack-port", type=int, dest="opentrack_port")
        sp.add_argument("--source", choices=["desktop", "device"],
                        help="the desktop (default) or a capture device")
        sp.add_argument("--device", help="stream this capture device (a camera, capture card or "
                                         "USB analog receiver; see: rotorlink devices)")
        sp.add_argument("--device-mode", dest="device_mode", metavar="WxH@FPS",
                        help="the device's capture mode, e.g. 720x480@30")

    sub.add_parser("detect", help="find goggles and print their state").set_defaults(func=cmd_detect)
    sp = sub.add_parser("doctor", help="show the adb, FFmpeg, USB, GUI and web app this copy uses")
    sp.add_argument("--strict", action="store_true", help="also require USB access, the GUI and the web app")
    sp.set_defaults(func=cmd_doctor)
    sp = sub.add_parser("check", help="read-only report: firmware and SELinux of the goggles")
    sp.add_argument("--json", action="store_true", help="print the report as JSON")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("app", help="serve the ROTORLINK web app on this PC and open it")
    sp.add_argument("--port", type=int, default=None,
                    help="port on 127.0.0.1 (default: a fixed one, so the browser keeps the app's "
                         "settings; 0 = any free port)")
    sp.add_argument("--no-browser", action="store_true", help="only print the address")
    sp.add_argument("--kill-adb", dest="kill_adb", action="store_true", default=None,
                    help="stop a running adb server without asking (it holds the goggles' USB)")
    sp.add_argument("--keep-adb", dest="kill_adb", action="store_false",
                    help="leave a running adb server alone")
    sp.set_defaults(func=cmd_app)

    sp = sub.add_parser("install", help="install a plugin (the goggles' mods: in the ROTORLINK app)")
    sp.add_argument("plugin")
    sp.set_defaults(func=cmd_install)

    sp = sub.add_parser("uninstall", help="remove a plugin (the goggles' mods: in the ROTORLINK app)")
    sp.add_argument("plugin")
    sp.add_argument("--unverified-firmware", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(func=cmd_uninstall)

    sp = sub.add_parser("status", help="ROTORLINK on the goggles, or the status of one plugin")
    sp.add_argument("plugin", nargs="?")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_status)

    for name, text in (("start", "start the mods on the goggles (as at power-on)"),
                       ("stop", "end the mods; the goggles' own UI comes back"),
                       ("restart", "reload the running mods (new settings), or start them")):
        sub.add_parser(name, help=text).set_defaults(func=cmd_session)

    sp = sub.add_parser("logs", help="rld's log on the goggles")
    sp.add_argument("-n", "--lines", type=_positive(int), default=300)
    sp.set_defaults(func=cmd_logs)

    sp = sub.add_parser("config", help="show or set a mod's settings on the goggles")
    sp.add_argument("mod")
    sp.add_argument("values", nargs="*", metavar="key=value")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_config)

    sp = sub.add_parser("legacy", help="what the 0.4 Companion left on the goggles")
    sp.set_defaults(func=cmd_legacy, legacy_cmd="scan", yes=False, json=False)
    lsub = sp.add_subparsers(dest="legacy_cmd")
    lsp = lsub.add_parser("scan", help="list it (reads only)")
    lsp.add_argument("--json", action="store_true")
    lsp.set_defaults(func=cmd_legacy)
    lsp = lsub.add_parser("clean", help="remove it by name (a dry run without --yes)")
    lsp.add_argument("--yes", action="store_true", help="remove it (else only list it)")
    lsp.add_argument("--json", action="store_true")
    lsp.set_defaults(func=cmd_legacy)

    sp = sub.add_parser("boot", help="start at power-on (on, off, never) and start on USB plug-in")
    sp.set_defaults(func=cmd_boot, boot_cmd="status", json=False)
    bsub = sp.add_subparsers(dest="boot_cmd")
    bsp = bsub.add_parser("status", help="show start at power-on and on USB plug-in")
    bsp.add_argument("--json", action="store_true")
    bsp.set_defaults(func=cmd_boot)
    bsub.add_parser("on", help="start the mods at every power-on").set_defaults(func=cmd_boot)
    bsub.add_parser("off", help="start them only by hand (rotorlink start, the app)"
                    ).set_defaults(func=cmd_boot)
    bsub.add_parser("never", help="the kill switch: no session at all until on or off"
                    ).set_defaults(func=cmd_boot)
    bsp = bsub.add_parser("auto-rearm", help="start the mods when the goggles connect to this PC")
    bsp.add_argument("state", choices=["on", "off"])
    bsp.add_argument("--stream", choices=["on", "off"], default=None,
                     help="also start the Sim Display stream on USB connect")
    bsp.set_defaults(func=cmd_boot)

    sp = sub.add_parser("watch", help="watch USB and start the mods when the goggles are plugged in")
    sp.add_argument("--stream", action="store_true", help="also start the PC stream on connect")
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("analog", help="Analog VRX state, the 5.8 GHz channel table, Sparrow2 probe")
    sp.set_defaults(func=cmd_analog, analog_cmd="status", json=False)
    asub = sp.add_subparsers(dest="analog_cmd")
    asp = asub.add_parser("status", help="whether the goggles have the analog mod")
    asp.add_argument("--json", action="store_true")
    asp.set_defaults(func=cmd_analog)
    asub.add_parser("channels", help="print the 48-channel 5.8 GHz FPV frequency table"
                    ).set_defaults(func=cmd_analog)
    asp = asub.add_parser("probe", help="read-only probe of the internal Sparrow2 5.8 GHz radio die")
    asp.add_argument("--json", action="store_true")
    asp.set_defaults(func=cmd_analog)
    asp = asub.add_parser("rescue", help="check Sparrow2 radio die health or trigger volatile reset")
    asp.add_argument("--reset", action="store_true", help="clear volatile SDR state and re-bind USB")
    asp.add_argument("--json", action="store_true")
    asp.set_defaults(func=cmd_analog)

    sp = sub.add_parser("backup", help="double-verified partition backup, verification & 9-gate restore")
    sp.set_defaults(func=cmd_backup, backup_cmd="list", json=False)
    ksub = sp.add_subparsers(dest="backup_cmd")
    ksp = ksub.add_parser("list", help="list saved partition backups")
    ksp.add_argument("--json", action="store_true")
    ksp.set_defaults(func=cmd_backup)
    ksp = ksub.add_parser("create", help="create a read-only double-SHA-256 verified partition backup")
    ksp.add_argument("--out", help="destination folder (default: <ROTORLINK data>/backups/<timestamp>)")
    ksp.add_argument("--partitions", help="comma-separated subset of partitions to back up")
    ksp.add_argument("--include-userdata", action="store_true")
    ksp.add_argument("--json", action="store_true")
    ksp.set_defaults(func=cmd_backup)
    ksp = ksub.add_parser("verify", help="verify a partition backup's manifest and SHA-256 digests")
    ksp.add_argument("dir", help="path to backup folder")
    ksp.add_argument("--live", action="store_true", help="also compare against connected goggles")
    ksp.add_argument("--json", action="store_true")
    ksp.set_defaults(func=cmd_backup)
    ksp = ksub.add_parser("restore", help="run 9-gate safe restore of allowlisted partitions")
    ksp.add_argument("dir", help="path to verified backup folder")
    ksp.add_argument("--partitions", required=True, help="comma-separated allowlisted partition names")
    ksp.add_argument("--yes", action="store_true", help="confirm Gate 1 explicit consent")
    ksp.add_argument("--json", action="store_true")
    ksp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("stream", help="start the Sim Display stream (or --test)")
    sp.add_argument("--test", action="store_true", help="no-hardware pipeline self-test")
    sp.add_argument("--seconds", type=float, default=3.0)
    stream_opts(sp)
    sp.set_defaults(func=cmd_stream)

    sp = sub.add_parser("dashboard", help="serve the local web dashboard")
    sp.add_argument("--host")
    sp.add_argument("--port", type=int)
    sp.set_defaults(func=cmd_dashboard)

    sub.add_parser("version").set_defaults(func=cmd_version)
    sub.add_parser("gui", help="launch the Companion GUI").set_defaults(func=cmd_gui)
    from .cli_osd import add_parsers
    add_parsers(sub, _context_and_registry, _fail)
    from .cli_media import add_parsers as add_media_parsers
    add_media_parsers(sub, _context_and_registry, _fail)
    from .cli_plugins import add_parsers as add_plugin_parsers
    add_plugin_parsers(sub, _context_and_registry, _fail, __version__)
    return p


def _force_utf8_output() -> None:
    """Never let the CLI die printing a non-ASCII character on a legacy console.

    A Windows console defaults to cp1252, which raised UnicodeEncodeError on the
    hint arrow ('->' shown as U+2192); a frozen PyInstaller build does not
    reliably honour PYTHONIOENCODING, so reconfigure in code. ``errors="replace"``
    keeps output flowing even for a character the console truly cannot show.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass            # no console (windowed build) or the stream is detached


def main(argv=None) -> int:
    _force_utf8_output()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

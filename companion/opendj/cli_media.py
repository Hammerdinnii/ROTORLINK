"""CLI commands for video sources, PiP, native video and the research survey.

::

    opendj devices                          # cameras, capture cards, USB analog receivers
    opendj pip status                       # PiP settings
    opendj pip set [--source S] [--url U] [--corner C] [--size N]
    opendj pip preview -o pip.png           # where the PiP sits in the goggles' picture
    opendj native analyze FILE [--fps N]    # codec, size, frame rate, bitrate of a stream/recording
    opendj native receive [--record F] [--relay URL]   # take a feed from a TCP port (research)
    opendj native tap [FILE | --test]       # serve a stream the way a goggles-side tap would
    opendj native selftest                  # the whole native receive path, no hardware
    opendj survey [--json] [-o FILE]        # read-only: what the goggles expose (research)

``devices``, ``pip`` and ``native`` never touch the goggles: ``native receive``
only reads a TCP port, ``native tap`` only serves one on this PC. ``survey``
only reads (it may turn on developer mode first, as ``check`` does).
"""
from __future__ import annotations


def add_parsers(sub, context_and_registry, fail) -> None:
    """Register ``devices``, ``pip``, ``native`` and ``survey`` on the main parser."""

    # -- devices --------------------------------------------------------------
    def devices(args) -> int:
        from .core.errors import ToolNotFound
        from .media import devices as dv
        from .media.encoder import find_ffmpeg

        ctx_app, _, pctx, _ = context_and_registry(console=False)
        try:
            ffmpeg = find_ffmpeg(ctx_app.config.ffmpeg_path())
        except ToolNotFound:
            ffmpeg = None
        backend = dv.backend_for_platform()
        found = dv.list_devices(ffmpeg, backend)
        s = ctx_app.config.stream
        print(f"\ncapture devices ({backend}):")
        if not found:
            need = "" if ffmpeg or backend == "v4l2" else " (FFmpeg is needed to list them)"
            print("  none found" + need)
        for d in found:
            mark = "*" if (s.source == "device" and dv.find_device([d], s.device)) else " "
            print(f" {mark} {d.name}" + (f"\n     {d.detail}" if d.detail and d.detail != d.name else ""))
        print("\nStream one into the goggles:  opendj stream --device \"NAME\" [--device-mode 720x480@30]")
        print("A USB 5.8 GHz analog receiver shows up here as a camera (docs/legacy/ANALOG_VRX.md).\n")
        return 0

    sp = sub.add_parser("devices", help="list cameras, capture cards and USB analog receivers")
    sp.set_defaults(func=devices)


    # -- pip -------------------------------------------------------------------
    def pip_cmd(args) -> int:
        from .core.errors import OpendjError
        from .media import pip as pipm

        _, _, pctx, reg = context_and_registry(console=False)
        p = pctx.config.pip
        if args.pip_cmd == "set":
            changes = {k: v for k, v in (("source", args.source), ("url", args.url),
                                         ("corner", args.corner), ("size", args.size)) if v is not None}
            if args.source == "realview":
                return fail(OpendjError("Real View is not available yet.", hint=pipm.REALVIEW_REASON))
            if not changes:
                print("nothing to change; see: opendj pip set --help")
                return 1
            pctx.update_pip(**changes)
            print("saved: " + ", ".join(f"{k}={v}" for k, v in changes.items()))
            print("The PiP shows from the PC-drawn menu (Plugins > PiP), the GUI or the dashboard.")
            return 0
        if args.pip_cmd == "preview":
            return _pip_preview(pctx, args)
        installed = pctx.is_recorded_installed("pip")
        print(f"\npicture-in-picture: {'installed' if installed else 'not installed'}")
        print(f"  corner  {p.corner}\n  size    {p.size}% of the picture's width")
        print(f"  source  {p.source}" + (f"  ({p.url})" if p.source == "url" and p.url else ""))
        print(f"  fps     {p.fps}")
        print(f"  Real View: research ({pipm.REALVIEW_REASON})\n")
        return 0

    def _pip_preview(pctx, args) -> int:
        from pathlib import Path

        from .media import pip as pipm
        from .osd.canvas import Canvas
        from .osd.surface import FRAME_H, FRAME_W, content_viewport
        from .osd.theme import theme_for

        p = pctx.config.pip
        vp = content_viewport(*args.screen) if args.screen else content_viewport(FRAME_W, FRAME_H)
        x, y, w, h = pipm.pip_rect((vp.x, vp.y, vp.w, vp.h), args.corner or p.corner, args.size or p.size)
        frame = Canvas(FRAME_W, FRAME_H, (0, 0, 0, 255))
        frame.fill_rect(vp.x, vp.y, vp.w, vp.h, (38, 48, 60, 255))            # the captured screen
        accent = theme_for(pctx.config.osd.theme, pctx.config.osd.accent).accent
        frame.fill_rect(x, y, w, h, tuple(accent[:3]) + (255,))
        b = pipm.BORDER
        bars = [(192, 192, 192), (192, 192, 0), (0, 192, 192), (0, 192, 0), (192, 0, 192),
                (192, 0, 0), (0, 0, 192)]
        iw = w - 2 * b
        for i, c in enumerate(bars):
            x0 = x + b + i * iw // len(bars)
            x1 = x + b + (i + 1) * iw // len(bars)
            frame.fill_rect(x0, y + b, x1 - x0, h - 2 * b, c + (255,))
        out = Path(args.output)
        out.write_bytes(frame.to_png())
        print(f"PiP at x={x} y={y}, {w}x{h} px of the 1920x1080 picture -> {out}")
        return 0

    sp = sub.add_parser("pip", help="picture-in-picture settings and preview")
    psub = sp.add_subparsers(dest="pip_cmd")
    psub.add_parser("status", help="show the PiP settings")
    ps = psub.add_parser("set", help="change the PiP settings")
    ps.add_argument("--source", help="test | url | a camera name from 'opendj devices'")
    ps.add_argument("--url", help="any address FFmpeg opens, e.g. udp://127.0.0.1:5600")
    ps.add_argument("--corner", choices=["top-left", "top-right", "bottom-left", "bottom-right"])
    ps.add_argument("--size", type=int, choices=[20, 28, 36, 44], help="percent of the width")
    pv = psub.add_parser("preview", help="draw where the PiP sits in the goggles' picture")
    pv.add_argument("-o", "--output", default="pip.png")
    pv.add_argument("--corner", choices=["top-left", "top-right", "bottom-left", "bottom-right"])
    pv.add_argument("--size", type=int, choices=[20, 28, 36, 44])
    pv.add_argument("--screen", type=_size, help="the captured screen's size, e.g. 1440x1080")
    sp.set_defaults(func=pip_cmd, pip_cmd="status")

    # -- native ------------------------------------------------------------------
    def native_cmd(args) -> int:
        import json

        from .core.errors import OpendjError

        try:
            if args.native_cmd == "analyze":
                return _native_analyze(args, json)
            if args.native_cmd == "receive":
                return _native_receive(args, json)
            if args.native_cmd == "tap":
                return _native_tap(args)
            if args.native_cmd == "selftest":
                return _native_selftest(args)
        except OpendjError as exc:
            return fail(exc)
        except OSError as exc:
            return fail(exc)
        print("usage: opendj native {analyze,receive,tap,selftest} --help")
        return 1

    def _ffmpeg_or_none():
        from .core.errors import ToolNotFound
        from .media.encoder import find_ffmpeg

        ctx_app, _, _, _ = context_and_registry(console=False)
        try:
            return find_ffmpeg(ctx_app.config.ffmpeg_path())
        except ToolNotFound:
            return None

    def _native_analyze(args, json) -> int:
        from pathlib import Path

        from .media import h26x, mp4

        path = Path(args.file)
        with open(path, "rb") as f:
            head = f.read(16)
        if mp4.looks_like_mp4(head):
            rep = mp4.analyze_path(path)
            if args.json:
                print(json.dumps(rep.as_dict(), indent=2))
            else:
                print("\n" + "\n".join(mp4.summary_lines(rep)) + "\n")
            return 0
        data = path.read_bytes()
        r = h26x.analyze(data, fps=args.fps)
        if args.json:
            print(json.dumps(r.as_dict(), indent=2))
            return 0 if r.codec else 1
        print()
        if r.codec is None:
            print(f"{path.name}: " + "; ".join(r.notes))
            print("Containers other than MP4/MOV: ffprobe tells more (part of FFmpeg).\n")
            return 1
        f = r.format
        print(f"codec       {r.codec.upper()}" + (f" {f.profile}, level {f.level}" if f else ""))
        if f:
            print(f"picture     {f.width}x{f.height}, {f.bit_depth}-bit {f.chroma}"
                  + (", interlaced" if f.interlaced else ""))
        fps = "not in the stream"
        if r.fps_used:
            fps = f"{r.fps_used:g} fps" + ("" if args.fps is None else " (given)")
        print(f"frame rate  {fps}")
        print(f"pictures    {r.pictures}, {r.keyframes} key frames"
              + (f", one every {r.gop:g} pictures" if r.gop else ""))
        print(f"sizes       mean {r.mean_picture / 1024:.1f} KiB, largest {r.max_picture / 1024:.1f} KiB")
        if r.mbit is not None:
            print(f"bitrate     {r.mbit:g} Mbit/s")
        for n in r.notes:
            print(f"note        {n}")
        print()
        return 0

    def _native_receive(args, json) -> int:
        import time

        from .media import native

        ff = _ffmpeg_or_none() if (args.record or args.relay) else None
        sinks = native.sinks_for(args.record, args.relay, ff)
        client = native.NativeFeedClient(args.host, args.port, codec=args.codec, sinks=sinks, log=print)
        print(f"connecting to {args.host}:{args.port} (Ctrl+C to stop)")
        client.start()
        t_end = time.monotonic() + args.seconds if args.seconds else None
        try:
            while not client.wait(1.0):
                if not args.json:
                    print("  " + client.stats.line())
                if t_end and time.monotonic() >= t_end:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            client.stop()
        if args.json:
            print(json.dumps(dict(client.stats.as_dict(), error=client.error), indent=2))
        else:
            print("  " + client.stats.line())
        if client.error:
            print(f"stopped: {client.error}")
            return 1
        return 0

    def _native_tap(args) -> int:
        import time

        from .core.errors import ToolNotFound
        from .media import native

        if args.file:
            source = native.file_source(args.file, fps=args.fps)
            what = args.file
        else:
            ff = _ffmpeg_or_none()
            if ff is None:
                raise ToolNotFound("ffmpeg")
            source = native.ffmpeg_source(native.ffmpeg_test_command(
                ff, args.codec, args.size, int(args.fps), args.mbit, 1))
            what = (f"an FFmpeg test card ({args.codec.upper()} {args.size} {args.fps:g} fps "
                    f"{args.mbit:g} Mbit/s)")
        with native.FakeTap(source, host="127.0.0.1", port=args.port) as tap:
            print(f"serving {what} on 127.0.0.1:{tap.port} (Ctrl+C to stop)")
            print(f"  take it:   opendj native receive --port {tap.port} --relay {native.RELAY_DEFAULT}")
            print(f"  show it:   opendj pip set --source url --url {native.RELAY_DEFAULT}")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        return 0

    def _native_selftest(args) -> int:
        import tempfile
        import time
        from pathlib import Path

        from .core.errors import ToolNotFound
        from .media import h26x, mp4, native

        ff = _ffmpeg_or_none()
        if ff is None:
            raise ToolNotFound("ffmpeg")
        w, h = (int(v) for v in args.size.split("x"))
        tmp = Path(args.keep) if args.keep else Path(tempfile.mkdtemp(prefix="opendj-native-"))
        tmp.mkdir(parents=True, exist_ok=True)
        raw = tmp / ("feed.h264" if args.codec == "h264" else "feed.hevc")
        rec = tmp / "feed.mp4"
        cmd = native.ffmpeg_test_command(ff, args.codec, args.size, 30, args.mbit, 1)
        print(f"selftest: {args.codec.upper()} {args.size} 30 fps {args.mbit:g} Mbit/s through a "
              f"local stand-in for a goggles-side tap, for {args.seconds:g} s")
        with native.FakeTap(native.ffmpeg_source(cmd)) as tap:
            sinks = native.sinks_for(str(raw), None, ff) + native.sinks_for(str(rec), None, ff)
            client = native.NativeFeedClient(port=tap.port, sinks=sinks, log=lambda m: print("  " + m))
            client.start()
            deadline = time.monotonic() + args.seconds
            while time.monotonic() < deadline and not client.wait(0.5):
                pass
            client.stop()
        print("  live: " + client.stats.line())
        r = h26x.analyze(raw.read_bytes())
        m = mp4.analyze_path(rec)
        v = m.video
        checks = [
            ("no receive error", client.error is None),
            ("codec", r.codec == args.codec),
            ("picture size", bool(r.format) and (r.format.width, r.format.height) == (w, h)),
            ("frame rate in the stream", bool(r.format) and r.format.fps == 30),
            ("recording starts on a key frame", r.first_key == 0),
            ("key frames every second", r.gop is not None and abs(r.gop - 30) <= 1),
            ("recording readable (MP4)", v is not None and v.samples > 0 and (v.width, v.height) == (w, h)),
            ("bitrate near the target", r.mbit is not None and 0.4 * args.mbit <= r.mbit <= 1.8 * args.mbit),
        ]
        for name, ok in checks:
            print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        if args.keep:
            print(f"  files in {tmp}")
        else:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        ok = all(c for _, c in checks)
        print("selftest " + ("passed" if ok else "FAILED"))
        return 0 if ok else 1

    sp = sub.add_parser("native", help="native-video research: analyse, receive, record, relay")
    nsub = sp.add_subparsers(dest="native_cmd")
    na = nsub.add_parser("analyze", help="what a raw H.264/HEVC stream or an MP4/MOV file holds")
    na.add_argument("file")
    na.add_argument("--fps", type=float, help="frame rate, if the stream carries none")
    na.add_argument("--json", action="store_true")
    nr = nsub.add_parser("receive", help="take a raw H.264/HEVC feed from a TCP port")
    nr.add_argument("--host", default="127.0.0.1")
    nr.add_argument("--port", type=int, default=42421)
    nr.add_argument("--codec", choices=["h264", "hevc"], help="default: detect")
    nr.add_argument("--record", help="file: .h264/.hevc as-is, or .mkv/.mp4/.ts via FFmpeg (no re-encode)")
    nr.add_argument("--relay", help="re-send as MPEG-TS, e.g. udp://127.0.0.1:5600 (for the PiP)")
    nr.add_argument("--seconds", type=float, help="stop after this long")
    nr.add_argument("--json", action="store_true")
    nt = nsub.add_parser("tap", help="serve a stream on this PC the way a goggles-side tap would")
    nt.add_argument("file", nargs="?", help="a raw .h264/.hevc file (looped); default: a test card")
    nt.add_argument("--port", type=int, default=42421)
    nt.add_argument("--fps", type=float, default=30.0)
    nt.add_argument("--codec", choices=["h264", "hevc"], default="h264")
    nt.add_argument("--size", default="1920x1080")
    nt.add_argument("--mbit", type=float, default=8.0)
    ns = nsub.add_parser("selftest", help="the whole receive path with no hardware")
    ns.add_argument("--codec", choices=["h264", "hevc"], default="h264")
    ns.add_argument("--size", default="1280x720")
    ns.add_argument("--mbit", type=float, default=6.0)
    ns.add_argument("--seconds", type=float, default=4.0)
    ns.add_argument("--keep", help="keep the received files in this folder")
    sp.set_defaults(func=native_cmd, native_cmd=None)

    # -- survey ------------------------------------------------------------------
    def survey(args) -> int:
        import json
        from pathlib import Path

        from .device.survey import format_report

        _, _, _, reg = context_and_registry(console=not args.json)
        try:
            rep = reg.survey_device()          # enables developer mode first if it is off
        except Exception as exc:  # noqa: BLE001
            return fail(exc)
        data = json.dumps(rep.as_dict(), indent=2)
        if args.output:
            Path(args.output).write_text(data, encoding="utf-8")
        if args.json:
            print(data)
        else:
            print()
            print(format_report(rep))
            if args.output:
                print(f"Saved the full report to {args.output}. Look it over before you share it.")
            print()
        return 0

    sp = sub.add_parser("survey", help="read-only: what the goggles expose (research tracks)")
    sp.add_argument("--json", action="store_true", help="print the whole report as JSON")
    sp.add_argument("-o", "--output", help="save the whole report as JSON")
    sp.set_defaults(func=survey)


def _size(text: str):
    import argparse
    import re

    m = re.fullmatch(r"\s*(\d{2,5})\s*[xX]\s*(\d{2,5})\s*", text)
    if not m:
        raise argparse.ArgumentTypeError(f"'{text}' is not a size like 1440x1080")
    return int(m.group(1)), int(m.group(2))

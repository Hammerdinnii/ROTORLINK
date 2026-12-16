"""Native video, PC side: take an H.264/HEVC feed over TCP, watch it, record it,
relay it. Research tooling for docs/legacy/NATIVE_VIDEO.md.

**Nothing on the goggles sends this feed today.** What exists:

- :class:`NativeFeedClient` connects to a TCP address that serves a raw Annex-B
  elementary stream (the simplest thing a goggles-side tap could serve, and what
  ``ffmpeg -f h264 tcp://...`` produces), splits it into pictures, and reports
  codec, size, frame rate, key frames and bitrate as it arrives.
- Sinks: :class:`RawFileSink` writes the stream as-is (no FFmpeg needed);
  :class:`FfmpegSink` copies it, without re-encoding, into a recording
  (``.mkv``/``.mp4``/``.ts``) and/or a relay (e.g. ``udp://127.0.0.1:5600``
  as MPEG-TS, which the PiP and any player can open).
- :class:`FakeTap` serves a recording or an FFmpeg test stream on a local port,
  the way a goggles-side tap would, so all of this runs and is tested with no
  hardware (``opendj native selftest``, ``opendj native tap``).

The default port, :data:`NATIVE_PORT`, is OPENDJ's own choice for a future
goggles-side tap, next to Sim Display's 42420. It is not a DJI port.
"""
from __future__ import annotations

import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Iterator, List, Optional

from ..core.errors import StreamError
from ..core.subproc import no_window
from . import h26x

NATIVE_PORT = 42421
RELAY_DEFAULT = "udp://127.0.0.1:5600"
_RAW_SUFFIXES = {".h264", ".264", ".avc", ".h265", ".265", ".hevc", ".bin"}


# --------------------------------------------------------------------------- #
# live statistics
# --------------------------------------------------------------------------- #
class FeedStats:
    """Rolling numbers for a feed: what the UI and ``receive`` print."""

    WINDOW_S = 2.0

    def __init__(self) -> None:
        self.codec: Optional[str] = None
        self.format: Optional[h26x.VideoFormat] = None
        self.bytes = 0
        self.pictures = 0
        self.keyframes = 0
        self.started = time.monotonic()
        self.last_key_at: Optional[float] = None
        self.key_gap_s: Optional[float] = None
        self._recent: deque = deque()              # (t, size)

    def add(self, au: h26x.AccessUnit, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        self.pictures += 1
        self.bytes += len(au.data)
        if au.key:
            self.keyframes += 1
            if self.last_key_at is not None:
                self.key_gap_s = round(now - self.last_key_at, 2)
            self.last_key_at = now
        self._recent.append((now, len(au.data)))
        while self._recent and now - self._recent[0][0] > self.WINDOW_S:
            self._recent.popleft()

    @property
    def fps(self) -> float:
        r = self._recent
        if len(r) < 2 or r[-1][0] <= r[0][0]:
            return 0.0
        return (len(r) - 1) / (r[-1][0] - r[0][0])

    @property
    def mbit(self) -> float:
        r = self._recent
        if len(r) < 2 or r[-1][0] <= r[0][0]:
            return 0.0
        return sum(s for _, s in list(r)[1:]) * 8 / (r[-1][0] - r[0][0]) / 1e6

    def as_dict(self) -> dict:
        f = self.format
        return {"codec": self.codec, "width": f.width if f else 0, "height": f.height if f else 0,
                "profile": f.profile if f else "", "level": f.level if f else "",
                "stream_fps": f.fps if f else None, "fps": round(self.fps, 1),
                "mbit": round(self.mbit, 2), "pictures": self.pictures,
                "keyframes": self.keyframes, "key_gap_s": self.key_gap_s,
                "megabytes": round(self.bytes / 1e6, 2),
                "seconds": round(time.monotonic() - self.started, 1)}

    def line(self) -> str:
        d = self.as_dict()
        size = f"{d['width']}x{d['height']}" if d["width"] else "size ?"
        key = f", key every {d['key_gap_s']} s" if d["key_gap_s"] else ""
        return (f"{(d['codec'] or '?').upper()} {size} {d['profile']} {d['level']}  "
                f"{d['fps']:.1f} fps  {d['mbit']:.1f} Mbit/s  {d['pictures']} pictures, "
                f"{d['keyframes']} key{key}")


# --------------------------------------------------------------------------- #
# sinks
# --------------------------------------------------------------------------- #
class Sink:
    """Receives whole pictures, from the first key frame on."""

    name = "sink"

    def open(self, codec: str, fmt: Optional[h26x.VideoFormat]) -> None:
        pass

    def write(self, au: h26x.AccessUnit) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class RawFileSink(Sink):
    """The elementary stream exactly as received (FFmpeg and VLC play it)."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.name = f"raw file {self.path.name}"
        self._f = None

    def open(self, codec, fmt) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "wb")

    def write(self, au) -> None:
        self._f.write(au.data)

    def close(self) -> None:
        if self._f:
            self._f.close()
            self._f = None


def ffmpeg_copy_command(ffmpeg: str, codec: str, fps: Optional[float], record: Optional[str] = None,
                        relay: Optional[str] = None) -> List[str]:
    """Copy (never re-encode) the stream from stdin into a file and/or a relay."""
    if not record and not relay:
        raise ValueError("nothing to write: give a recording, a relay, or both")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"]
    cmd += ["-framerate", f"{fps:g}"] if fps else ["-use_wallclock_as_timestamps", "1"]
    cmd += ["-f", codec, "-i", "pipe:0"]
    if record:
        fmt = {".mkv": "matroska", ".mp4": "mp4", ".mov": "mov", ".ts": "mpegts"}.get(
            Path(record).suffix.lower(), "matroska")
        cmd += ["-map", "0:v", "-c", "copy"]
        if fmt in ("mp4", "mov"):
            # fragmented: the file stays readable if the recording is cut short
            cmd += ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]
        cmd += ["-f", fmt, "-y", str(record)]
    if relay:
        out = relay
        if relay.startswith("udp://") and "pkt_size" not in relay:
            out += ("&" if "?" in relay else "?") + "pkt_size=1316"
        cmd += ["-map", "0:v", "-c", "copy", "-f", "mpegts", out]
    return cmd


class FfmpegSink(Sink):
    """A recording and/or a relay, by FFmpeg stream copy."""

    def __init__(self, ffmpeg: str, record: Optional[str] = None, relay: Optional[str] = None,
                 popen: Callable = subprocess.Popen) -> None:
        self.ffmpeg, self.record, self.relay = ffmpeg, record, relay
        self.name = " + ".join(x for x in (record and f"recording {record}", relay and f"relay {relay}")
                               if x)
        self._popen = popen
        self._proc: Optional[subprocess.Popen] = None
        self.cmd: List[str] = []

    def open(self, codec, fmt) -> None:
        self.cmd = ffmpeg_copy_command(self.ffmpeg, codec, fmt.fps if fmt else None,
                                       self.record, self.relay)
        try:
            self._proc = self._popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, **no_window())
        except OSError as exc:
            raise StreamError(f"Could not start FFmpeg for the {self.name}: {exc}") from exc

    def write(self, au) -> None:
        try:
            self._proc.stdin.write(au.data)
        except (BrokenPipeError, OSError, ValueError) as exc:
            err = b""
            try:
                err = self._proc.stderr.read(2000) if self._proc.poll() is not None else b""
            except Exception:  # noqa: BLE001
                pass
            msg = err.decode("utf-8", "replace").strip().splitlines()
            raise StreamError(f"FFmpeg stopped writing the {self.name}: "
                              + (msg[-1] if msg else str(exc))) from exc

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()                       # end of input: FFmpeg finishes the file
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


# --------------------------------------------------------------------------- #
# the client
# --------------------------------------------------------------------------- #
class NativeFeedClient:
    """Read a raw H.264/HEVC stream from ``host:port`` until stopped or it ends."""

    CHUNK = 1 << 16
    DETECT_LIMIT = 4 << 20                           # give up finding a codec after this much

    def __init__(self, host: str = "127.0.0.1", port: int = NATIVE_PORT, codec: Optional[str] = None,
                 sinks: Optional[List[Sink]] = None, connect: Callable = socket.create_connection,
                 connect_timeout: float = 5.0, log: Callable[[str], None] = lambda _m: None) -> None:
        self.host, self.port, self.codec = host, port, codec
        self.sinks = list(sinks or [])
        self._connect = connect
        self._timeout = connect_timeout
        self._log = log
        self.stats = FeedStats()
        self.error: Optional[str] = None
        self.ended = threading.Event()
        self._halt = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._opened: List[Sink] = []
        self._splitter: Optional[h26x.AccessUnitSplitter] = None

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        try:
            self._sock = self._connect((self.host, self.port), timeout=self._timeout)
        except OSError as exc:
            raise StreamError(f"Nothing answers on {self.host}:{self.port} ({exc}).",
                              hint="No goggles-side tap exists yet (docs/legacy/NATIVE_VIDEO.md). "
                                   "Try the path with no hardware: opendj native selftest") from exc
        self._sock.settimeout(1.0)
        self._thread = threading.Thread(target=self._run, name="opendj-native", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        if self._thread:
            self._thread.join(5)
        self._close_sinks()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self.ended.wait(timeout)

    # -- worker ---------------------------------------------------------------
    def _run(self) -> None:
        pending = bytearray()
        try:
            while not self._halt.is_set():
                try:
                    data = self._sock.recv(self.CHUNK)
                except socket.timeout:
                    continue
                if not data:
                    self._log("the feed ended")
                    break
                if self._splitter is None:
                    pending.extend(data)
                    codec = self.codec or h26x.detect_codec(bytes(pending))
                    if codec is None:
                        if len(pending) > self.DETECT_LIMIT:
                            raise StreamError("No H.264 or HEVC stream on this port.")
                        continue
                    self._begin(codec)
                    data, pending = bytes(pending), bytearray()
                self._handle(self._splitter.feed(data))
            if self._splitter is not None:
                self._handle(self._splitter.flush())
        except StreamError as exc:
            self.error = exc.message
        except OSError as exc:
            self.error = f"connection lost: {exc}"
        except Exception as exc:  # noqa: BLE001 - report, never die silently
            self.error = f"receiving failed: {exc}"
        finally:
            try:
                self._sock.close()
            except OSError:
                pass
            self._close_sinks()
            if self.error:
                self._log(self.error)
            self.ended.set()

    def _begin(self, codec: str) -> None:
        self.codec = self.stats.codec = codec
        self._splitter = h26x.AccessUnitSplitter(codec)
        self._log(f"receiving {codec.upper()}")

    def _handle(self, aus: List[h26x.AccessUnit]) -> None:
        for au in aus:
            if self.stats.format is None:
                self._read_format(au)
            self.stats.add(au)
            if au.key and not self._opened and self.sinks:
                for s in self.sinks:
                    s.open(self.codec, self.stats.format)
                    self._opened.append(s)
                    self._log(f"writing {s.name}")
            for s in self._opened:
                s.write(au)

    def _read_format(self, au: h26x.AccessUnit) -> None:
        vps_fps = None
        for _, nal in h26x.iter_nals(au.data):
            t = h26x.nal_type(self.codec, nal)
            try:
                if self.codec == h26x.H264 and t == h26x.H264_SPS:
                    self.stats.format = h26x.parse_h264_sps(nal)
                elif self.codec == h26x.HEVC and t == h26x.HEVC_SPS:
                    self.stats.format = h26x.parse_hevc_sps(nal)
                elif self.codec == h26x.HEVC and t == h26x.HEVC_VPS:
                    vps_fps = h26x.parse_hevc_vps(nal)
            except h26x.BitstreamError as exc:
                self._log(f"could not read the stream's parameters: {exc}")
        if self.stats.format and self.stats.format.fps is None and vps_fps:
            self.stats.format.fps = vps_fps

    def _close_sinks(self) -> None:
        opened, self._opened = self._opened, []
        for s in opened:
            try:
                s.close()
            except Exception as exc:  # noqa: BLE001 - close every sink
                self._log(f"closing {s.name} failed: {exc}")


def sinks_for(record: Optional[str], relay: Optional[str], ffmpeg: Optional[str]) -> List[Sink]:
    """Sinks for ``receive --record/--relay``. A raw-stream suffix (``.h264``,
    ``.hevc``...) records without FFmpeg; anything else needs it."""
    sinks: List[Sink] = []
    if record and Path(record).suffix.lower() in _RAW_SUFFIXES:
        sinks.append(RawFileSink(record))
        record = None
    if record or relay:
        if not ffmpeg:
            raise StreamError("FFmpeg is needed for this recording or relay.",
                              hint="Install FFmpeg, or record the raw stream: --record feed.h264")
        sinks.append(FfmpegSink(ffmpeg, record, relay))
    return sinks


# --------------------------------------------------------------------------- #
# a stand-in for a goggles-side tap
# --------------------------------------------------------------------------- #
def file_source(path, fps: float = 30.0, loop: bool = True) -> Callable[[], Iterator[bytes]]:
    """Serve a raw H.264/HEVC file picture by picture, paced at ``fps``."""
    data = Path(path).read_bytes()
    codec = h26x.detect_codec(data)
    if codec is None:
        raise StreamError(f"{path} is not a raw H.264 or HEVC stream.",
                          hint="Raw streams have no container: .h264 / .h265 / .hevc")
    sp = h26x.AccessUnitSplitter(codec)
    aus = [au.data for au in sp.feed(data) + sp.flush()]
    if not aus:
        raise StreamError(f"{path} holds no pictures.")

    def gen() -> Iterator[bytes]:
        t0, n = time.monotonic(), 0
        while True:
            for au in aus:
                delay = t0 + n / fps - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                n += 1
                yield au
            if not loop:
                return
    return gen


def ffmpeg_test_command(ffmpeg: str, codec: str = h26x.H264, size: str = "1920x1080",
                        fps: int = 30, mbit: float = 8.0, keyframe_s: int = 1) -> List[str]:
    """An FFmpeg test card encoded the way a camera feed might be: real time,
    constant-ish bitrate, raw Annex-B on stdout."""
    enc = "libx264" if codec == h26x.H264 else "libx265"
    gop = str(max(1, int(fps * keyframe_s)))
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-re",
           "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}",
           "-c:v", enc, "-preset", "ultrafast", "-tune", "zerolatency",
           "-b:v", f"{mbit:g}M", "-maxrate", f"{mbit:g}M", "-bufsize", f"{mbit / 2:g}M",
           "-g", gop, "-pix_fmt", "yuv420p"]
    if codec == h26x.HEVC:
        cmd += ["-x265-params", f"keyint={gop}:min-keyint={gop}:log-level=error"]
    return cmd + ["-f", "hevc" if codec == h26x.HEVC else "h264", "pipe:1"]


def ffmpeg_source(cmd: List[str], popen: Callable = subprocess.Popen) -> Callable[[], Iterator[bytes]]:
    def gen() -> Iterator[bytes]:
        proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **no_window())
        try:
            while True:
                chunk = proc.stdout.read1(1 << 16) if hasattr(proc.stdout, "read1") \
                    else proc.stdout.read(1 << 16)
                if not chunk:
                    return
                yield chunk
        finally:
            proc.kill()
            proc.wait(timeout=5)
    return gen


class FakeTap:
    """A TCP server on this PC that serves a stream the way a goggles-side tap
    would: one client at a time, raw Annex-B, no framing."""

    def __init__(self, source: Callable[[], Iterator[bytes]], host: str = "127.0.0.1",
                 port: int = 0) -> None:
        self._source = source
        self._srv = socket.create_server((host, port))
        self._srv.settimeout(0.5)
        self.host, self.port = host, self._srv.getsockname()[1]
        self._halt = threading.Event()
        self.clients = 0
        self._thread = threading.Thread(target=self._serve, name="opendj-fake-tap", daemon=True)

    def start(self) -> "FakeTap":
        self._thread.start()
        return self

    def _serve(self) -> None:
        while not self._halt.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.clients += 1
            gen = self._source()
            try:
                with conn:
                    for chunk in gen:
                        if self._halt.is_set():
                            break
                        conn.sendall(chunk)
            except OSError:
                pass                                   # the client went away
            finally:
                close = getattr(gen, "close", None)
                if close:
                    close()

    def stop(self) -> None:
        self._halt.set()
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(5)

    def __enter__(self) -> "FakeTap":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

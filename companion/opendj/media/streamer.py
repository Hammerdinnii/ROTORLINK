"""The transmitter: screen → FFmpeg (H.264) → the goggles.

Two transports carry the access units:

- ``usb`` (what the app uses): ROTORLINK's PC Display bridge on the goggles,
  started over the USB control link and fed over its video interface
  (:mod:`opendj.media.pcdisplay`). No adb.
- ``tcp``: the Eyepiece (EP) socket of :mod:`opendj.media.ep_protocol`, which
  only :class:`FakeReceiver` speaks now (``opendj stream --test`` and tests).

Pipeline, all on the PC:

1. FFmpeg grabs the screen and encodes raw Annex-B H.264 to its stdout
   (:mod:`opendj.media.encoder`).
2. :class:`AnnexBSplitter` cuts the byte stream into access units at each
   access-unit delimiter (we encode with ``-aud 1``).
3. Each access unit goes to the transport with its keyframe flag (set when it
   contains an IDR/SPS).
4. The goggles → PC direction carries head pose (→ opentrack) plus
   pong/frame/info stats.

The bitrate and the key-frame period can change while streaming
(:meth:`Streamer.reconfigure`): a second encoder starts with the new settings
and takes over at its first key frame, on the same connection, so the picture
does not drop. See docs/legacy/PIP_AND_BITRATE.md.

A :class:`FakeReceiver` mimics the goggles' side so the whole path can be
exercised on any machine (``opendj stream --test``) with no hardware.

Ported/trimmed from Shramko Goggles Link ``eyepiece-pc/eyepiece_pc.py`` (AGPL-3.0).
"""
from __future__ import annotations

import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from ..core.errors import StreamError, ToolNotFound
from ..core.events import EventBus
from ..core.subproc import no_window
from . import encoder as enc
from . import ep_protocol as ep
from . import pcdisplay as pcd
from .headtrack import PoseTracker

# --------------------------------------------------------------------------- #
# Annex-B access-unit splitter (pure, unit-tested)
# --------------------------------------------------------------------------- #
_VCL_KEY_NALS = {5, 7}       # IDR slice (5) or SPS (7) => keyframe access unit


def _resolved_starts(buf: bytearray) -> List[Tuple[int, int]]:
    """``[(start_code_index, nal_type)]`` for every fully-present NAL start in buf."""
    starts: List[Tuple[int, int]] = []
    n = len(buf)
    i = 0
    while True:
        j = buf.find(b"\x00\x00\x01", i)
        if j < 0 or j + 3 >= n:
            break
        start = j - 1 if (j > 0 and buf[j - 1] == 0) else j
        nal_type = buf[j + 3] & 0x1F
        starts.append((start, nal_type))
        i = j + 3
    return starts


class AnnexBSplitter:
    """Splits an Annex-B byte stream into access units at AUD (NAL type 9) boundaries."""

    #: Bytes kept when no AUD has been seen yet: a 4-byte start code (00 00 00 01)
    #: whose NAL header byte has not arrived. Bytes before the first AUD are never
    #: emitted, so dropping the rest keeps memory bounded if an encoder omits AUDs.
    _KEEP_WITHOUT_AUD = 4

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> List[Tuple[bytes, bool]]:
        """Append bytes; return ``[(access_unit, keyframe)]`` for every complete AU."""
        self.buf.extend(data)
        return self._drain(final=False)

    def flush(self) -> List[Tuple[bytes, bool]]:
        """Return the final access unit still buffered (call at end of stream)."""
        return self._drain(final=True)

    def _drain(self, final: bool) -> List[Tuple[bytes, bool]]:
        auds = [s for s, t in _resolved_starts(self.buf) if t == 9]
        out: List[Tuple[bytes, bool]] = []
        if not auds:
            if final:
                self.buf = bytearray()
            elif len(self.buf) > self._KEEP_WITHOUT_AUD:
                del self.buf[:-self._KEEP_WITHOUT_AUD]
            return out
        for k in range(len(auds) - 1):
            au = bytes(self.buf[auds[k]:auds[k + 1]])
            out.append((au, self._is_key(au)))
        tail = auds[-1]
        if final:
            au = bytes(self.buf[tail:])
            if au:
                out.append((au, self._is_key(au)))
            self.buf = bytearray()
        else:
            del self.buf[:tail]
        return out

    @staticmethod
    def _is_key(au: bytes) -> bool:
        return any(t in _VCL_KEY_NALS for _, t in _resolved_starts(bytearray(au)))


# --------------------------------------------------------------------------- #
# Stats
# --------------------------------------------------------------------------- #
@dataclass
class StreamStats:
    frames_sent: int = 0
    keyframes_sent: int = 0
    bytes_sent: int = 0
    frames_shown: int = 0            # reported by the receiver (EP_FRAME)
    dropped: int = 0
    decode_us: int = 0
    convert_us: int = 0              # NV12 -> screen copy per frame; 0 on the zero-copy tunnel
    pose_hz: int = 0
    rtt_ms: Optional[float] = None   # last EP_PING -> EP_PONG round trip (PC clock only)
    mbit: float = 0.0                # the encoder's target bitrate now
    keyframe_s: int = 0              # its key-frame period now
    handovers: int = 0               # live encoder changes (bitrate / key frame) so far
    started: float = field(default_factory=time.monotonic)

    @property
    def send_fps(self) -> float:
        dt = max(1e-3, time.monotonic() - self.started)
        return self.frames_sent / dt

    def as_dict(self) -> dict:
        return dict(frames_sent=self.frames_sent, keyframes_sent=self.keyframes_sent,
                    bytes_sent=self.bytes_sent, frames_shown=self.frames_shown,
                    dropped=self.dropped, decode_us=self.decode_us,
                    convert_us=self.convert_us, pose_hz=self.pose_hz,
                    rtt_ms=None if self.rtt_ms is None else round(self.rtt_ms, 1),
                    send_fps=round(self.send_fps, 1), mbit=self.mbit,
                    keyframe_s=self.keyframe_s, handovers=self.handovers)


# --------------------------------------------------------------------------- #
# The streamer
# --------------------------------------------------------------------------- #
#: Total time one ``sendall`` of an access unit may take before the link is
#: considered dead. Generous on purpose: adb forwarding can stall briefly, and a
#: short timeout here would end the whole stream on a momentary hiccup.
SEND_TIMEOUT_S = 5.0


#: Bitrates the live control accepts, Mbit/s. The goggles' decoder and the USB
#: link are the limits; the encoder itself would take more.
MBIT_MIN, MBIT_MAX = 5.0, 100.0

#: Fewest seconds between two encoder restarts for a keyframe the goggles asked for.
REKEY_MIN_INTERVAL_S = 2.0

#: How long a new encoder may take to produce its first key frame during a live
#: change. FFmpeg's start (capture + hardware encoder) is well under a second
#: on a working PC; anything slower counts as a failed handover.
HANDOVER_TIMEOUT_S = 6.0


def _now_us() -> int:
    """The clock EP_PING carries (and EP_PONG echoes back): perf_counter, in us."""
    return int(time.perf_counter() * 1e6)


def clamp_mbit(mbit: float) -> float:
    return round(min(MBIT_MAX, max(MBIT_MIN, float(mbit))), 1)


class _EncoderRun:
    """One FFmpeg process feeding the stream, and what became of it."""

    def __init__(self, proc: subprocess.Popen, mbit: float, keyframe_s: int):
        self.proc = proc
        self.mbit, self.keyframe_s = mbit, keyframe_s
        self.live = threading.Event()      # its access units go to the goggles now
        self.ended = threading.Event()     # its output is over (exit, error or retired)
        self.retired = False               # replaced by another run: end quietly
        self.reason = ""

    def kill(self) -> None:
        """End the process. A short grace period, then a hard kill: an encoder
        whose output nobody reads any more is blocked writing to the pipe and
        would not act on a polite request. Nothing is lost: the pipe is its
        only output."""
        proc = self.proc
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.3)
        except Exception:  # noqa: BLE001 - did not exit in time (or already gone)
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                pass


class Streamer:
    """Runs one Sim Display stream until stopped.

    The stream ends when :meth:`stop` is called *or* on its own (FFmpeg exits,
    the goggles close the socket, a send fails). Either way :meth:`stop` runs
    exactly once and releases everything: the socket, the FFmpeg process(es),
    and the opentrack socket.

    Exactly one encoder run is *live* (its access units go to the goggles). A
    live change (:meth:`reconfigure`) starts a *pending* run; it becomes live at
    its first key frame and the old run is retired. The switch happens under
    ``_route_lock``, so no access unit of the old encoder can follow the new
    encoder's first key frame.
    """

    def __init__(self, ffmpeg: str, host: str = "127.0.0.1", port: int = ep.EP_PORT,
                 fps: int = 100, mbit: float = 40.0, display: int = 0, keyframe_s: int = 3,
                 encoder: Optional[str] = None, capture: Optional[str] = None,
                 source: str = "desktop", opentrack_port: int = 4242,
                 zoom: float = 1.0, bus: Optional[EventBus] = None,
                 on_stop=None, device: str = "", device_mode: str = "",
                 transport: str = "tcp", usb_serial: Optional[str] = None, client: str = ""):
        if transport not in ("tcp", "usb"):
            raise ValueError(f"unknown transport {transport!r}")
        self.ffmpeg = ffmpeg
        self.transport, self.usb_serial = transport, usb_serial
        self.client = client or "ROTORLINK Companion"
        self.host, self.port = host, port
        self.fps, self.mbit, self.display, self.keyframe_s = fps, mbit, display, keyframe_s
        self.encoder, self.capture, self.source, self.zoom = encoder, capture, source, zoom
        self.device = device                    # source == "device": which camera / capture card
        self.device_mode = device_mode          # optional "WxH@fps" for it
        self.opentrack_port = opentrack_port
        self.bus = bus
        self._on_stop = on_stop
        self.stats = StreamStats()
        self.pose = PoseTracker(opentrack_port)
        self._stop = threading.Event()          # set as soon as the stream should end
        self._closed = False                    # teardown has run (guarded by _close_lock)
        self._close_lock = threading.Lock()
        self._end_reason = ""                   # why the stream ended on its own, if it did
        self._sock: Optional[socket.socket] = None
        self._run: Optional[_EncoderRun] = None       # the live encoder
        self._pending: Optional[_EncoderRun] = None   # a live change waiting for its key frame
        self._handing_over = False                     # a live change is in progress
        self._route_lock = threading.Lock()            # guards _run / _pending / _handing_over
        self._reconf_lock = threading.Lock()           # one live change at a time
        self._t0 = time.perf_counter()                 # pts origin, shared by every run
        self._send_lock = threading.Lock()
        self._threads: List[threading.Thread] = []
        self.receiver_info: Optional[dict] = None   # the receiver's EP_INFO, if it sent one
        self._session: Optional[pcd.PcDisplaySession] = None   # transport "usb"
        self._pipe = None                                      # its claimed video interface
        self._last_rekey = 0.0

    # -- logging helper -----------------------------------------------------
    def _log(self, msg: str, level: str = "info") -> None:
        if self.bus:
            self.bus.log(msg, level=level, source="stream")

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        if self.capture is None or self.encoder is None:
            cap, encd = enc.pick_pipeline(self.ffmpeg, self.source, self.display,
                                          self.encoder, self.capture, self.fps, log=self._log,
                                          device=self.device, device_mode=self.device_mode)
            self.capture = self.capture or cap
            self.encoder = self.encoder or encd
        self._log(f"pipeline: {self.capture} + {enc.ENCODER_NAMES.get(self.encoder, self.encoder)} "
                  f"@ {enc.WIDTH}x{enc.HEIGHT} {self.fps}fps {self.mbit}Mbit")

        # The bridge runs before FFmpeg: its first key frame must come after Configure.
        if self.transport == "usb":
            self._connect_usb()
        else:
            self._connect()
        self.stats.mbit, self.stats.keyframe_s = self.mbit, self.keyframe_s
        self._t0 = time.perf_counter()
        try:
            if self._sock is not None:
                with self._send_lock:
                    self._sock.sendall(ep.stream_msg(enc.WIDTH, enc.HEIGHT, self.fps))
            self._launch(self.mbit, self.keyframe_s, pending=False)
        except (OSError, ValueError) as exc:
            self.stop()
            raise StreamError(f"Could not start the stream: {exc}") from exc

        self.stats.started = time.monotonic()    # rate excludes connect + encoder probing
        if self._sock is not None:
            self._spawn(self._sock_loop, "sock")
            self._spawn(self._ping_loop, "ping")
        if self.bus:
            self.bus.status("stream", "streaming",
                            f"{self.capture}/{self.encoder} {self.fps}fps", **self.stats.as_dict())

    def _connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=5)
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock.settimeout(SEND_TIMEOUT_S)
        except OSError as exc:
            raise StreamError(f"Could not connect to the goggles receiver at {self.host}:{self.port}.",
                              hint="Install the Sim Display plugin first (it starts the receiver and "
                                   "forwards the port).") from exc

    def _connect_usb(self) -> None:
        callbacks = pcd.Callbacks(
            on_pose=self._on_usb_pose, on_frame=self._on_usb_frame,
            on_log=lambda line: self._log("goggles: " + line),
            on_keyframe_needed=self._on_keyframe_needed,
            on_closed=self._on_usb_closed,
            on_rtt=lambda rtt_us: setattr(self.stats, "rtt_ms", rtt_us / 1000.0))
        try:
            self._session, self._pipe = pcd.connect(
                self.client, pcd.CODEC_H264, callbacks,
                headtracking=bool(self.opentrack_port), serial=self.usb_serial)
        except pcd.PcDisplayError as exc:
            raise StreamError(f"Could not start PC Display on the goggles: {exc}",
                              hint="Install ROTORLINK with the app (Open the ROTORLINK app), "
                                   "start the mods, and connect the goggles over USB.") from exc
        info = self._session.state.info
        if info is not None:
            self.receiver_info = dict(version=info.version, fb_w=info.width, fb_h=info.height,
                                      decoder=info.decoder, headtrack=info.headtrack)

    def _on_usb_pose(self, p: "pcd.Pose") -> None:
        # The bridge's convention (+yaw right) goes to opentrack unchanged, as eyepiece-pc sends it.
        self.pose.update(dict(t_dev_us=p.device_us, yaw=p.yaw, pitch=p.pitch, roll=p.roll,
                              active=int(p.active), source=p.source))
        self.stats.pose_hz = self.pose.hz

    def _on_usb_frame(self, f: "pcd.FrameStats") -> None:
        self.stats.frames_shown += 1
        self.stats.dropped = f.dropped
        self.stats.decode_us = f.decode_us
        self.stats.convert_us = f.convert_us

    def _on_usb_closed(self, reason: str) -> None:
        # A failed write reports this from inside _route, which holds _route_lock;
        # stop() takes that lock too, so the teardown runs on its own thread.
        if reason != "closed":                    # "closed": our own stop()
            self._spawn(lambda: self._end(f"the goggles' PC Display link ended: {reason}"), "end")

    def _on_keyframe_needed(self) -> None:
        """The bridge lost sync (or a unit was too large). FFmpeg takes no "key frame
        now" request through a pipe, so a fresh encoder supplies one. Runs on the
        session's reader thread: the restart happens elsewhere."""
        now = time.monotonic()
        if self._stop.is_set() or now - self._last_rekey < REKEY_MIN_INTERVAL_S:
            return
        self._last_rekey = now
        self._spawn(self._rekey, "rekey")

    def _rekey(self) -> None:
        if not self._reconf_lock.acquire(blocking=False):
            return                                # a live change is starting a new encoder anyway
        try:
            if self._stop.is_set():
                return
            with self._route_lock:
                self._handing_over = True
            try:
                ok = (self._handover(self.mbit, self.keyframe_s, overlap=True,
                                     timeout=HANDOVER_TIMEOUT_S)
                      or self._handover(self.mbit, self.keyframe_s, overlap=False,
                                        timeout=HANDOVER_TIMEOUT_S))
            finally:
                with self._route_lock:
                    self._handing_over = False
                    live = self._run
            if not ok or live is None or live.ended.is_set() or not live.live.is_set():
                self._end("the encoder could not be restarted for a key frame")
        finally:
            self._reconf_lock.release()

    def _spawn(self, target, name: str) -> None:
        t = threading.Thread(target=target, name=f"opendj-{name}", daemon=True)
        t.start()
        self._threads.append(t)

    def _end(self, reason: str) -> None:
        """A worker found the stream over. Record why (the first reason wins; none
        if a stop was already asked for) and tear down."""
        with self._close_lock:
            if not self._closed and not self._end_reason:
                self._end_reason = reason
        self.stop()

    # -- encoder runs -------------------------------------------------------
    @property
    def _proc(self) -> Optional[subprocess.Popen]:
        """The live encoder's process (None before start)."""
        run = self._run
        return run.proc if run is not None else None

    def _command(self, mbit: float, keyframe_s: int) -> List[str]:
        return enc.encoder_command(self.ffmpeg, self.source, self.fps, mbit, self.display,
                                   keyframe_s, encoder=self.encoder, capture=self.capture,
                                   out="pipe:1", zoom=self.zoom, device=self.device,
                                   device_mode=self.device_mode)

    def _launch(self, mbit: float, keyframe_s: int, pending: bool) -> _EncoderRun:
        """Start one encoder. The first run is live at once; a pending run goes
        live at its first key frame (see :meth:`_route`)."""
        proc = subprocess.Popen(self._command(mbit, keyframe_s), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **no_window())
        run = _EncoderRun(proc, mbit, keyframe_s)
        with self._route_lock:
            if pending:
                self._pending = run
            else:
                self._run = run
                run.live.set()
        self._spawn(lambda: self._video_loop(run), "video")
        self._spawn(lambda: self._stderr_loop(run), "ffstderr")
        return run

    def _video_loop(self, run: _EncoderRun) -> None:
        splitter = AnnexBSplitter()
        proc = run.proc
        assert proc.stdout
        # read1, not read: a buffered read(n) blocks until n bytes arrive, which
        # holds back several encoded frames at once (added latency). read1
        # returns whatever FFmpeg has written so far.
        read = proc.stdout.read1
        reason = "the encoder (FFmpeg) exited"
        try:
            while not self._stop.is_set() and not run.retired:
                chunk = read(65536)
                if not chunk:
                    break
                for au, key in splitter.feed(chunk):
                    if self._route(run, au, key) is False:
                        reason = "sending video to the goggles failed"
                        return
            if not self._stop.is_set() and not run.retired:
                for au, key in splitter.flush():
                    self._route(run, au, key)
        except (OSError, ValueError) as exc:
            reason = f"video loop error: {exc}"
        finally:
            run.reason = reason
            run.ended.set()
            with self._route_lock:
                live = run is self._run
                holding = self._handing_over
            # A live change in progress decides for itself what a dead live
            # encoder means (see reconfigure); a retired run ends quietly.
            if live and not holding and not run.retired:
                self._end(reason)

    def _route(self, run: _EncoderRun, au: bytes, key: bool) -> Optional[bool]:
        """Send ``au`` if ``run`` is live. A pending run goes live at its first key
        frame. True: sent; None: dropped (not live); False: the link is gone.

        The lock is held across the send, so the old encoder can never slip an
        access unit in after the new encoder's first key frame."""
        with self._route_lock:
            if run is self._pending:
                if not key:
                    return None
                old = self._run
                self._run, self._pending = run, None
                if old is not None:
                    old.retired = True
                    old.live.clear()
                run.live.set()
            if run is not self._run or run.retired:
                return None
            return self._send_au(au, key)

    def _send_au(self, au: bytes, key: bool) -> bool:
        """Send one access unit. False if the link is gone (the stream must end)."""
        pts_us = int((time.perf_counter() - self._t0) * 1_000_000)
        session = self._session
        if session is not None:
            try:
                sent = session.send_video(pts_us, key, au)
            except pcd.PcDisplayError:
                return False
            if not sent:                          # held back until a key frame, or the link ended
                return session.closed is None
            self._count_sent(au, key)
            return True
        msg = ep.video_msg(au, pts_us, key)
        try:
            with self._send_lock:
                if self._sock is None:
                    return False
                self._sock.sendall(msg)
        except OSError:
            return False
        self._count_sent(au, key)
        return True

    def _count_sent(self, au: bytes, key: bool) -> None:
        self.stats.frames_sent += 1
        self.stats.bytes_sent += len(au)
        if key:
            self.stats.keyframes_sent += 1

    def _sock_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        reader = ep.Reader()
        reason = "the goggles closed the connection"
        try:
            while not self._stop.is_set():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue                      # quiet link; re-check _stop
                except OSError as exc:
                    reason = f"connection error: {exc}"
                    break
                if not data:
                    break
                try:
                    messages = reader.feed(data)
                except ValueError as exc:         # corrupt framing from the receiver
                    reason = f"protocol error from the goggles: {exc}"
                    break
                for mtype, _flags, payload in messages:
                    self._dispatch(mtype, payload)
        finally:
            self._end(reason)

    def _dispatch(self, mtype: int, payload: bytes) -> None:
        try:
            if mtype == ep.EP_POSE:
                pose = ep.parse_pose(payload)
                self.pose.update(pose)
                self.stats.pose_hz = self.pose.hz
            elif mtype == ep.EP_FRAME:
                fr = ep.parse_frame(payload)
                self.stats.frames_shown += 1
                self.stats.dropped = fr["dropped"]
                self.stats.decode_us = fr["decode_us"]
                self.stats.convert_us = fr["convert_us"]
            elif mtype == ep.EP_PONG:
                # Both stamps are the PC's own perf_counter (the goggles echo
                # ours back), so no clock sync is involved.
                sent_us = ep.parse_pong(payload)["t_pc_us"]
                rtt = (_now_us() - sent_us) / 1000.0
                if 0.0 <= rtt < 10_000.0:
                    self.stats.rtt_ms = rtt
            elif mtype == ep.EP_INFO:
                self.receiver_info = ep.parse_info(payload)
            elif mtype == ep.EP_LOG:
                self._log("goggles: " + payload.decode("utf-8", "replace").strip(), "info")
        except Exception as exc:  # noqa: BLE001
            self._log(f"bad {mtype:#x} message: {exc}", "warning")

    def _ping_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                with self._send_lock:
                    if self._sock:
                        self._sock.sendall(ep.ping_msg(_now_us()))
            except OSError:
                break

    def _stderr_loop(self, run: _EncoderRun) -> None:
        if run.proc.stderr is None:
            return
        for raw in iter(run.proc.stderr.readline, b""):
            if self._stop.is_set() or run.retired:
                break
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self._log("ffmpeg: " + line, "warning")

    def recenter(self) -> None:
        session = self._session
        if session is not None:
            try:
                session.recenter()
            except pcd.PcDisplayError:
                pass
            return
        with self._send_lock:
            if self._sock:
                try:
                    self._sock.sendall(ep.ctrl_msg(ep.EP_OP_RECENTER))
                except OSError:
                    pass

    # -- live changes ---------------------------------------------------------
    def reconfigure(self, mbit: Optional[float] = None, keyframe_s: Optional[int] = None,
                    timeout: float = HANDOVER_TIMEOUT_S) -> str:
        """Change the bitrate and/or key-frame period while streaming.

        Tries, in order:

        1. **seamless**: a second encoder starts with the new settings and goes
           live at its first key frame; the old one keeps the picture going
           until then. Needs the capture and the hardware encoder to run twice
           for a moment.
        2. **restart**: stop the old encoder, then start the new one. The
           picture holds its last frame for about the encoder's start time.
        3. If neither works, the old settings are started again and
           :class:`StreamError` is raised; if even that fails, the stream ends.

        Blocks for up to a few seconds: call it off the UI thread. Returns
        ``"seamless"``, ``"restarted"`` or ``"unchanged"``.
        """
        with self._reconf_lock:
            if not self.running():
                raise StreamError("Not streaming.")
            new = (self.mbit if mbit is None else clamp_mbit(mbit),
                   self.keyframe_s if keyframe_s is None else max(1, min(60, int(keyframe_s))))
            old = (self.mbit, self.keyframe_s)
            if new == old:
                return "unchanged"
            with self._route_lock:
                self._handing_over = True
            mode, error = "", None
            try:
                if self._handover(*new, overlap=True, timeout=timeout):
                    mode = "seamless"
                elif self._handover(*new, overlap=False, timeout=timeout):
                    mode = "restarted"
                elif self._handover(*old, overlap=False, timeout=timeout):
                    error = StreamError("The encoder did not start with the new settings; "
                                        "the stream continues with the old ones.")
                elif self._stop.is_set():
                    error = StreamError("The stream was stopped.")
                else:
                    error = StreamError("The encoder could not be restarted.")
            finally:
                with self._route_lock:
                    self._handing_over = False
                    live = self._run
                # The live encoder may have died while the change ran (its loop
                # left that decision to us).
                if live is None or live.ended.is_set() or not live.live.is_set():
                    self._end(live.reason if live and live.reason else
                              "the encoder could not be restarted")
            if error is not None:
                self._log(str(error), "warning")
                raise error
            self.mbit, self.keyframe_s = new
            self.stats.mbit, self.stats.keyframe_s = new
            self.stats.handovers += 1
            self._log(f"encoder now {new[0]:g} Mbit, key frame every {new[1]} s ({mode})")
            if self.bus:
                self.bus.status("stream", "streaming", f"{new[0]:g} Mbit ({mode})",
                                **self.stats.as_dict())
            return mode

    def _handover(self, mbit: float, keyframe_s: int, overlap: bool, timeout: float) -> bool:
        """One attempt to make an encoder with these settings the live one."""
        if self._stop.is_set():
            return False
        with self._route_lock:
            old = self._run
        if not overlap and old is not None:
            old.retired = True            # its loop ends quietly; the stream stays up
            old.kill()
        try:
            new = self._launch(mbit, keyframe_s, pending=True)
        except (OSError, ValueError) as exc:
            self._log(f"encoder change: could not start FFmpeg: {exc}", "warning")
            return False
        deadline = time.monotonic() + timeout
        while not new.live.wait(0.05):
            if new.ended.is_set() or self._stop.is_set() or time.monotonic() > deadline:
                with self._route_lock:
                    if self._pending is new:
                        self._pending = None
                    went_live = new.live.is_set()
                if went_live:             # it switched at the very last moment
                    break
                why = new.reason or ("no key frame in %.0f s" % timeout)
                self._log(f"encoder change ({'seamless' if overlap else 'restart'}) failed: {why}",
                          "warning")
                new.retired = True
                new.kill()
                return False
        if old is not None and old is not new:
            old.kill()                    # retired by _route at the switch
        return True

    def running(self) -> bool:
        return not self._stop.is_set()

    def telemetry(self) -> dict:
        """A snapshot of the counters, for the OSD readouts and the UI."""
        d = self.stats.as_dict()
        d.update(streaming=self.running(), headtrack_forwarding=self.pose.forwarding)
        return d

    def stop(self) -> None:
        """End the stream and release everything. Safe to call any number of
        times, from any thread, including after the stream ended on its own."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        self._close_socket()
        self._stop_encoder()
        self.pose.close()
        if self._end_reason:
            self._log(f"stream ended: {self._end_reason}", "warning")
        if self.bus:
            self.bus.status("stream", "stopped", self._end_reason, **self.stats.as_dict())
        if self._on_stop is not None:
            try:
                self._on_stop()
            except Exception:  # noqa: BLE001
                pass

    def _close_socket(self) -> None:
        session, pipe = self._session, self._pipe
        if session is not None:
            session.close(quit=True)              # the bridge was started for this stream: it exits
        if pipe is not None:
            pipe.close()
        sock = self._sock
        if sock is None:
            return
        # Polite QUIT if no send is in flight; never wait long for it.
        if self._send_lock.acquire(timeout=1.0):
            try:
                sock.settimeout(0.5)
                sock.sendall(ep.ctrl_msg(ep.EP_OP_QUIT))
            except OSError:
                pass
            finally:
                self._send_lock.release()
        try:
            sock.shutdown(socket.SHUT_RDWR)       # wakes a blocked recv/sendall in other threads
        except OSError:
            pass
        with self._send_lock:                     # no sender can be mid-call once we hold it
            self._sock = None
        try:
            sock.close()
        except OSError:
            pass

    def _stop_encoder(self) -> None:
        with self._route_lock:
            runs = [r for r in (self._run, self._pending) if r is not None]
        for run in runs:
            run.kill()

    def wait(self) -> None:
        try:
            while not self._stop.wait(0.2):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()


# --------------------------------------------------------------------------- #
# Fake receiver (self-test / unit tests — no hardware)
# --------------------------------------------------------------------------- #
class FakeReceiver(threading.Thread):
    """A localhost stand-in for the goggles receiver.

    Accepts one connection, parses EP messages, counts video access units and
    keyframes, answers PINGs with PONGs, and emits a slow synthetic head pose so
    the PC-side head-tracking path runs too.
    """

    def __init__(self, port: int = 0, emit_pose: bool = True):
        super().__init__(daemon=True)
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self.emit_pose = emit_pose
        self._halt = threading.Event()
        self.videos = 0
        self.keyframes = 0
        self.stream_header: Optional[dict] = None

    def run(self) -> None:
        self._srv.settimeout(0.5)
        conn = None
        while not self._halt.is_set():
            try:
                conn, _ = self._srv.accept()
                break
            except socket.timeout:
                continue
            except OSError:
                return
        if conn is None:
            return
        conn.settimeout(0.3)
        reader = ep.Reader()
        last_pose = 0.0
        yaw = 0.0
        while not self._halt.is_set():
            try:
                data = conn.recv(65536)
            except socket.timeout:
                data = None
            except OSError:
                break
            if data == b"":                     # the PC side closed: everything was read
                break
            if data:
                for mtype, flags, payload in reader.feed(data):
                    if mtype == ep.EP_STREAM:
                        w, h, codec, fps, _ = struct.unpack("<HHBBH", payload)
                        self.stream_header = dict(width=w, height=h, codec=codec, fps=fps)
                    elif mtype == ep.EP_VIDEO:
                        self.videos += 1
                        if flags & ep.EP_FLAG_KEY:
                            self.keyframes += 1
                    elif mtype == ep.EP_PING:
                        (t_pc,) = struct.unpack_from("<Q", payload, 0)
                        try:
                            conn.sendall(ep.header(ep.EP_PONG, 16)
                                         + struct.pack("<QQ", t_pc, int(time.monotonic() * 1e6)))
                        except OSError:
                            break
            if self.emit_pose and time.monotonic() - last_pose > 0.05:
                last_pose = time.monotonic()
                yaw = (yaw + 1.0) % 360.0
                try:
                    conn.sendall(ep.pose_msg(yaw, 0.0, 0.0, int(time.monotonic() * 1e6)))
                except OSError:
                    break
        try:
            conn.close()
        except OSError:
            pass

    def stop(self) -> None:
        self._halt.set()
        try:
            self._srv.close()
        except OSError:
            pass


def selftest(bus: Optional[EventBus] = None, seconds: float = 3.0) -> dict:
    """Run the full PC-side pipeline into a FakeReceiver and return stats.

    Uses FFmpeg's ``testsrc`` if FFmpeg is present; otherwise pushes synthetic
    access units so the protocol/head-tracking path is still exercised. Returns
    a dict of what the fake receiver saw.
    """
    rx = FakeReceiver()
    rx.start()
    try:
        try:
            ffmpeg = enc.find_ffmpeg()
        except ToolNotFound:
            ffmpeg = None

        if ffmpeg:
            s = Streamer(ffmpeg, host="127.0.0.1", port=rx.port, fps=60, mbit=20,
                         source="test", capture="test", encoder="libx264",
                         opentrack_port=0, bus=bus)
            s.start()
            time.sleep(seconds)
            s.stop()
            sent = s.stats.as_dict()
        else:
            # No FFmpeg: push a few synthetic access units straight through EP.
            sent = _synthetic_push(rx.port, bus)
        time.sleep(0.3)
        return dict(ffmpeg=bool(ffmpeg), sent=sent, received_videos=rx.videos,
                    received_keyframes=rx.keyframes, stream_header=rx.stream_header)
    finally:
        rx.stop()


def _synthetic_push(port: int, bus: Optional[EventBus]) -> dict:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(ep.stream_msg(enc.WIDTH, enc.HEIGHT, 60))
    aud = b"\x00\x00\x00\x01\x09\x30"
    sps = b"\x00\x00\x00\x01\x67\x64\x00\x34"
    idr = b"\x00\x00\x00\x01\x65" + b"\x00" * 64
    nonkey = b"\x00\x00\x00\x01\x61" + b"\x00" * 64
    n = 0
    for i in range(60):
        key = (i % 30 == 0)
        au = aud + (sps + idr if key else nonkey)
        sock.sendall(ep.video_msg(au, i * 16666, key))
        n += 1
        time.sleep(0.01)
    # Half-close, then drain until the receiver closes. Closing with the
    # receiver's unread poses still queued would send RST instead of FIN, and
    # the receiver could lose the last access units still in its buffer.
    try:
        sock.shutdown(socket.SHUT_WR)
        sock.settimeout(2.0)
        while sock.recv(65536):
            pass
    except OSError:
        pass
    finally:
        sock.close()
    if bus:
        bus.log(f"synthetic push sent {n} access units (FFmpeg not found)", source="stream")
    return dict(frames_sent=n, note="synthetic (no ffmpeg)")


if __name__ == "__main__":
    # Pure splitter self-check (no sockets, no ffmpeg).
    sp = AnnexBSplitter()
    stream = (b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x67ABC\x00\x00\x00\x01\x65IDR"
              b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x61SLICE"
              b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x61SLICE2")
    aus = sp.feed(stream)
    aus += sp.flush()
    kinds = [(len(au), key) for au, key in aus]
    assert kinds[0][1] is True, kinds       # first AU has SPS+IDR -> keyframe
    assert kinds[1][1] is False, kinds      # second AU is a plain slice
    assert len(aus) == 3, kinds
    print("streamer splitter self-check OK; access units:", kinds)

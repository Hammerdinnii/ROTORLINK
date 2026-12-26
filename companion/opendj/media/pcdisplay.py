"""PC Display client: the PC side of the ``pcdisplay`` mod's bridge (protocol version 4).

The goggles run ``pcdisplay_bridge`` (``mods/pcdisplay``). The PC starts it over the control
link (:mod:`opendj.platform.link`, on a link interface of ROTORLINK's USB mode) with a
``Launch`` request, then opens a stream to it on the same connection: records, each a u32
big-endian length and one protobuf ``Envelope`` (``mods/pcdisplay/eyepiece-rpc.proto``).

The byte vectors in the tests are upstream's (``mods/pcdisplay/test/wire.test.ts``). Rules that
are easy to get wrong, from the bridge's source: the PC writes first (a Ping), the bridge
answers ``Info`` and ``Pong``; video needs an acknowledged ``Configure`` with the same codec;
the first access unit after it must be a keyframe; one access unit may be at most 1 MiB; 5 s of
silence drops the client.
"""

from __future__ import annotations

import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..platform.link import (
    Link,
    LinkError,
    Pipe,
    f_bytes,
    f_varint,
    get_float,
    get_int,
    get_str,
    parse,
)

VID, PID = 0x2CA3, 0x0020
USB_CLASS, USB_SUBCLASS, USB_LINK_PROTOCOL = 0xFF, 0x54, 0x01

EP_VERSION = 4
MAX_RECORD = 4 << 20  # bridge.h EP_MAX_PAYLOAD
MAX_ACCESS_UNIT = 1 << 20  # hwdec.c: the decoder's stream buffers
PANEL = (1920, 1080)
ENTRY = "pcdisplay"  # the mod's app entry and its stream service

CODEC_H264, CODEC_HEVC = 0, 1
OP_RECENTER, OP_QUIT, OP_HEADTRACK = 1, 2, 3

# Envelope fields (eyepiece-rpc.proto)
F_ID = 1
F_LOG, F_POSE = 32, 33
F_VIDEO, F_PING, F_CONTROL = 50, 51, 52
F_PONG, F_FRAME, F_INFO = 57, 58, 59
F_CONFIGURE, F_CONFIGURE_ACK = 65, 66

CONFIGURE_STATUS = {0: "ready", 1: "invalid", 2: "failed", 3: "unsupported"}


class PcDisplayError(RuntimeError):
    """The bridge, the control link or the USB transport refused or failed."""


# --------------------------------------------------------------------------- bridge records


def record(env: bytes) -> bytes:
    return struct.pack(">I", len(env)) + env


def envelope(tag: int, body: bytes, msg_id: Optional[str] = None) -> bytes:
    """The oneof field is always present, even when its message is empty."""
    head = b"" if msg_id is None else f_bytes(F_ID, msg_id.encode(), keep_empty=True)
    return head + f_bytes(tag, body, keep_empty=True)


def ping(pc_us: int) -> bytes:
    return record(envelope(F_PING, f_varint(1, pc_us)))


def control(op: int, enabled: bool = False) -> bytes:
    return record(envelope(F_CONTROL, f_varint(1, op) + f_varint(2, enabled)))


def configure(msg_id: str, codec: int, layout: int = 0) -> bytes:
    return record(envelope(F_CONFIGURE, f_varint(1, codec) + f_varint(2, layout), msg_id))


def video(pts_us: int, codec: int, key: bool, au: bytes) -> bytes:
    if not au:
        raise PcDisplayError("an empty access unit is a protocol error")
    return record(
        envelope(F_VIDEO, f_varint(1, pts_us) + f_varint(2, codec) + f_varint(3, key) + f_bytes(4, au))
    )


@dataclass
class Info:
    version: int
    width: int
    height: int
    decoder: int  # 2 hardware, 0 none
    headtrack: int
    flags: int


@dataclass
class Pose:
    """Degrees. Bridge convention: +yaw right, +pitch up, +roll right ear down."""

    yaw: float
    pitch: float
    roll: float
    device_us: int
    active: bool
    source: int


@dataclass
class FrameStats:
    pts_us: int
    received_us: int
    shown_us: int
    decode_us: int
    convert_us: int
    queue_depth: int
    dropped: int


@dataclass
class Message:
    """One record from the bridge: which field it was, its id, and the decoded message."""

    kind: str
    msg_id: str = ""
    value: object = None


def decode_envelope(env: bytes) -> Message:
    top = parse(env)
    mid = get_str(top, F_ID)
    for fno, kind in (
        (F_INFO, "info"),
        (F_PONG, "pong"),
        (F_FRAME, "frame"),
        (F_POSE, "pose"),
        (F_LOG, "log"),
        (F_CONFIGURE_ACK, "configure_ack"),
    ):
        if fno not in top:
            continue
        raw = top[fno][-1]
        m = parse(raw if isinstance(raw, (bytes, bytearray)) else b"")
        if kind == "info":
            return Message(kind, mid, Info(*(get_int(m, i) for i in range(1, 7))))
        if kind == "pong":
            return Message(kind, mid, (get_int(m, 1), get_int(m, 2)))
        if kind == "frame":
            return Message(kind, mid, FrameStats(*(get_int(m, i) for i in range(1, 8))))
        if kind == "pose":
            yaw, pitch, roll = (get_float(m, i) for i in (1, 2, 3))
            pose = Pose(yaw, pitch, roll, get_int(m, 4), bool(get_int(m, 5)), get_int(m, 6))
            return Message(kind, mid, pose)
        if kind == "log":
            return Message(kind, mid, get_str(m, 1))
        return Message(kind, mid, get_int(m, 2))
    return Message("unknown", mid, sorted(top))  # newer bridges may add messages: ignored


class RecordReader:
    """Joins the stream's bytes into envelopes."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> List[bytes]:
        self._buf += data
        out = []
        while len(self._buf) >= 4:
            n = struct.unpack(">I", self._buf[:4])[0]
            if n == 0 or n > MAX_RECORD:
                raise PcDisplayError(
                    f"bridge record of {n} bytes: not a PC Display bridge (version {EP_VERSION})?"
                )
            if len(self._buf) < 4 + n:
                break
            out.append(bytes(self._buf[4 : 4 + n]))
            del self._buf[: 4 + n]
        return out


# --------------------------------------------------------------------------- USB


class UsbPipe:
    """The goggles' lowest free link interface, endpoints by direction (pyusb). The two are
    identical: one is the ROTORLINK app's or another program's while that is connected."""

    def __init__(self, serial: Optional[str] = None) -> None:
        try:
            import usb.core
            import usb.util
        except ImportError as e:  # pragma: no cover - depends on the machine
            raise PcDisplayError("USB access needs the 'pyusb' package and a libusb backend") from e
        self._usb = usb
        devs = [
            d
            for d in usb.core.find(find_all=True, idVendor=VID, idProduct=PID)
            if serial is None or _serial(d) == serial
        ]
        if not devs:
            raise PcDisplayError("no goggles on USB")
        busy: Optional[Exception] = None
        for dev in devs:
            for intf in dev.get_active_configuration():
                if (intf.bInterfaceClass, intf.bInterfaceSubClass, intf.bInterfaceProtocol) != (
                    USB_CLASS,
                    USB_SUBCLASS,
                    USB_LINK_PROTOCOL,
                ):
                    continue
                out, inn = (self._endpoint(intf, d) for d in (usb.util.ENDPOINT_OUT, usb.util.ENDPOINT_IN))
                if out is None or inn is None:
                    raise PcDisplayError("goggles interface without bulk endpoints")
                try:
                    usb.util.claim_interface(dev, intf.bInterfaceNumber)
                except usb.core.USBError as e:
                    busy = e
                    continue
                self._dev, self._num, self._out, self._in = dev, intf.bInterfaceNumber, out, inn
                self._max_packet = int(out.wMaxPacketSize) or 512
                return
        if busy is not None:
            raise PcDisplayError(
                f"the goggles' link interfaces are in use ({busy}): close the ROTORLINK app or eyepiece-pc"
            ) from busy
        raise PcDisplayError(
            "the goggles are not in ROTORLINK's USB mode (no link interface): "
            "install or update ROTORLINK with the app, start the mods, reconnect"
        )

    def _endpoint(self, intf, direction: int):
        util = self._usb.util
        return util.find_descriptor(
            intf, custom_match=lambda e: util.endpoint_direction(e.bEndpointAddress) == direction
        )

    def write(self, data: bytes, timeout_ms: int) -> None:
        self._out.write(data, timeout_ms)
        if len(data) % self._max_packet == 0:
            self._out.write(b"", timeout_ms)  # the transfer ends with a zero-length packet

    def read(self, size: int, timeout_ms: int) -> bytes:
        try:
            return bytes(self._in.read(size, timeout_ms))
        except self._usb.core.USBTimeoutError:
            return b""

    def close(self) -> None:
        try:
            self._usb.util.release_interface(self._dev, self._num)
        except Exception:  # noqa: BLE001 - the device may be gone already
            pass


def _serial(dev) -> Optional[str]:
    try:
        return dev.serial_number
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- session


@dataclass
class Callbacks:
    on_pose: Callable[[Pose], None] = lambda p: None
    on_frame: Callable[[FrameStats], None] = lambda f: None
    on_log: Callable[[str], None] = lambda s: None
    on_keyframe_needed: Callable[[], None] = lambda: None
    on_closed: Callable[[str], None] = lambda reason: None
    on_rtt: Callable[[int], None] = lambda rtt_us: None


@dataclass
class _State:
    info: Optional[Info] = None
    acks: Dict[str, int] = field(default_factory=dict)
    rtt_us: int = 1 << 62
    clock_offset_us: int = 0


class PcDisplaySession:
    """One session with a running bridge, over its stream."""

    def __init__(
        self,
        pipe: Pipe,
        codec: int = CODEC_H264,
        callbacks: Optional[Callbacks] = None,
        clock: Callable[[], int] = lambda: time.monotonic_ns() // 1000,
    ) -> None:
        self.pipe, self.codec, self.cb = pipe, codec, callbacks or Callbacks()
        self.clock = clock
        self.state = _State()
        self._wlock = threading.Lock()
        self._cv = threading.Condition()
        self._closed: Optional[str] = None
        self._need_key = True
        self._last_key_request = 0.0
        self._reader: Optional[threading.Thread] = None
        self._pinger: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # handshake -----------------------------------------------------------
    def open(self, headtracking: bool = True, info_timeout: float = 5.0) -> Info:
        self._write(ping(self.clock()))  # the bridge waits for the PC's first bytes
        self._reader = threading.Thread(target=self._read_loop, name="pcdisplay-read", daemon=True)
        self._reader.start()
        info = self._wait(lambda: self.state.info, info_timeout, "the bridge sent no Info")
        if info.version != EP_VERSION:
            self.close(quit=False)
            raise PcDisplayError(
                f"bridge protocol {info.version}, this Companion speaks {EP_VERSION}: update one of them"
            )
        self._write(configure("1", self.codec))
        status = self._wait(lambda: self.state.acks.get("1"), 5.0, "the bridge did not acknowledge Configure")
        if status != 0:
            self.close(quit=False)
            raise PcDisplayError(f"the bridge refused the stream: {CONFIGURE_STATUS.get(status, status)}")
        if headtracking:
            self._write(control(OP_HEADTRACK, True))
        self._need_key = True
        self._pinger = threading.Thread(target=self._ping_loop, name="pcdisplay-ping", daemon=True)
        self._pinger.start()
        return info

    def _wait(self, get, timeout: float, what: str):
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                v = get()
                if v is not None:
                    return v
                if self._closed:
                    raise PcDisplayError(f"{what}: {self._closed}")
                left = end - time.monotonic()
                if left <= 0:
                    raise PcDisplayError(what)
                self._cv.wait(left)

    # sending -------------------------------------------------------------
    def send_video(self, pts_us: int, key: bool, au: bytes) -> bool:
        """False when the unit was not sent (waiting for a keyframe, too large, closed)."""
        if self._closed:
            return False
        if len(au) > MAX_ACCESS_UNIT:
            self._request_key(f"access unit of {len(au)} bytes is over the goggles' 1 MiB decoder buffer")
            return False
        if self._need_key and not key:
            return False
        self._write(video(pts_us, self.codec, key, au))
        if key:
            self._need_key = False
        return True

    def recenter(self) -> None:
        self._write(control(OP_RECENTER))

    def set_headtracking(self, on: bool) -> None:
        self._write(control(OP_HEADTRACK, on))

    def _write(self, data: bytes) -> None:
        with self._wlock:
            try:
                self.pipe.write(data, 2000)
            except Exception as e:  # noqa: BLE001 - any transport error ends the session
                self._end(f"USB write failed: {e}")
                raise PcDisplayError(f"USB write failed: {e}") from e

    def _request_key(self, why: str) -> None:
        self._need_key = True
        now = time.monotonic()
        if now - self._last_key_request >= 0.25:  # eyepiece-pc's rate limit
            self._last_key_request = now
            self.cb.on_log(f"keyframe requested: {why}")
            self.cb.on_keyframe_needed()

    # receiving -----------------------------------------------------------
    def _read_loop(self) -> None:
        reader = RecordReader()
        try:
            while not self._stop.is_set():
                chunk = self.pipe.read(64 * 1024, 200)
                if not chunk:
                    continue
                for env in reader.feed(chunk):
                    self._handle(decode_envelope(env))
        except Exception as e:  # noqa: BLE001
            self._end(f"read failed: {e}")

    def _handle(self, m: Message) -> None:
        if m.kind == "info":
            with self._cv:
                self.state.info = m.value  # type: ignore[assignment]
                self._cv.notify_all()
        elif m.kind == "configure_ack":
            with self._cv:
                self.state.acks[m.msg_id] = int(m.value)  # type: ignore[arg-type]
                self._cv.notify_all()
        elif m.kind == "pong":
            pc_us, device_us = m.value  # type: ignore[misc]
            rtt = self.clock() - pc_us
            if rtt >= 0:
                self.cb.on_rtt(rtt)
            if 0 <= rtt < self.state.rtt_us:
                self.state.rtt_us = rtt
                self.state.clock_offset_us = device_us - (pc_us + rtt // 2)
        elif m.kind == "pose":
            self.cb.on_pose(m.value)  # type: ignore[arg-type]
        elif m.kind == "frame":
            self.cb.on_frame(m.value)  # type: ignore[arg-type]
        elif m.kind == "log":
            line = str(m.value)
            self.cb.on_log(line)
            if "keyframe" in line or "overflow" in line:  # the bridge resynced: it needs a keyframe
                self._request_key(line)

    def _ping_loop(self) -> None:
        while not self._stop.wait(1.0):  # the bridge drops a client silent for 5 s
            try:
                self._write(ping(self.clock()))
            except PcDisplayError:
                return

    # ending --------------------------------------------------------------
    def _end(self, reason: str) -> None:
        with self._cv:
            if self._closed:
                return
            self._closed = reason
            self._cv.notify_all()
        self._stop.set()
        self.cb.on_closed(reason)

    @property
    def closed(self) -> Optional[str]:
        return self._closed

    def close(self, quit: bool = True) -> None:
        """Stop; with ``quit`` the bridge exits too (send it only for a bridge this client started)."""
        if quit and not self._closed:
            try:
                self._write(control(OP_QUIT))
            except PcDisplayError:
                pass
        self._end("closed")
        for t in (self._reader, self._pinger):
            if t is not None and t is not threading.current_thread():
                t.join(timeout=1.0)


def connect(
    client: str,
    codec: int = CODEC_H264,
    callbacks: Optional[Callbacks] = None,
    headtracking: bool = True,
    serial: Optional[str] = None,
) -> "tuple[PcDisplaySession, Pipe]":
    """Start the bridge over the control link, connect to it, and open a session. The second
    value is the bridge's stream: closing it ends the connection and frees the interface."""
    link = Link(UsbPipe(serial))
    try:
        link.hello(client)
        # -1: this bridge ends with its one client. By pid: not an older one still listening
        stream = link.open_stream(ENTRY, link.launch(ENTRY, ["-1"]))
        session = PcDisplaySession(stream, codec, callbacks)
        session.open(headtracking=headtracking)
        return session, stream
    except LinkError as e:
        link.close()
        raise PcDisplayError(str(e)) from e
    except BaseException:
        link.close()
        raise

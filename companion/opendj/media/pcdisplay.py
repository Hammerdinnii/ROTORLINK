"""PC Display client: the PC side of the ``pcdisplay`` mod's bridge (protocol version 4).

The goggles run ``pcdisplay_bridge`` (``mods/pcdisplay``). The PC starts it over the control
link (USB interface class/subclass/protocol FF/54/02, "control 1", the PC app's) with a
``Launch`` request, then talks to it over the video interface (FF/54/03): a byte stream of
records, each a u32 big-endian length and one protobuf ``Envelope``
(``mods/pcdisplay/eyepiece-rpc.proto``). Both interfaces exist only in ROTORLINK's USB mode.

The protobuf is hand-coded (no dependency); the byte vectors in the tests are upstream's
(``mods/pcdisplay/test/wire.test.ts``). Rules that are easy to get wrong, from the bridge's
source: the PC writes first (a Ping), the bridge answers ``Info`` and ``Pong``; video needs an
acknowledged ``Configure`` with the same codec; the first access unit after it must be a
keyframe; one access unit may be at most 1 MiB; 5 s of silence drops the client.
"""

from __future__ import annotations

import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Protocol

VID, PID = 0x2CA3, 0x0020
USB_CLASS, USB_SUBCLASS = 0xFF, 0x54
PROTO_CONTROL0, PROTO_CONTROL1, PROTO_VIDEO = 0x01, 0x02, 0x03

EP_VERSION = 4
MAX_RECORD = 4 << 20  # bridge.h EP_MAX_PAYLOAD
MAX_ACCESS_UNIT = 1 << 20  # hwdec.c: the decoder's stream buffers
PANEL = (1920, 1080)

CODEC_H264, CODEC_HEVC = 0, 1
OP_RECENTER, OP_QUIT, OP_HEADTRACK = 1, 2, 3

# Envelope fields (eyepiece-rpc.proto)
F_ID = 1
F_LOG, F_POSE = 32, 33
F_VIDEO, F_PING, F_CONTROL = 50, 51, 52
F_PONG, F_FRAME, F_INFO = 57, 58, 59
F_CONFIGURE, F_CONFIGURE_ACK = 65, 66

CONFIGURE_STATUS = {0: "ready", 1: "invalid", 2: "failed", 3: "unsupported"}

# Control link (contract/rotorlink-control.proto): 'T', frame version 1, u16le flags, u32le length
LINK_MAGIC, LINK_VERSION, LINK_PAYLOAD_MAX = 0x54, 1, 16384
ROLE_PC_APP = 2
LINK_CODES = {
    0: "OK",
    1: "UNKNOWN_REQUEST",
    2: "INVALID",
    3: "NOT_INSTALLED",
    4: "NO_UI",
    5: "ALREADY_RUNNING",
    6: "FAILED",
    7: "TIMEOUT",
    8: "DENIED",
    9: "NOT_FOUND",
    10: "IO",
}


class PcDisplayError(RuntimeError):
    """The bridge, the control link or the USB transport refused or failed."""


# --------------------------------------------------------------------------- protobuf


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f_varint(field_no: int, value: int) -> bytes:
    """proto3: a zero or false scalar is left out."""
    return b"" if not value else varint(field_no << 3) + varint(int(value))


def f_bytes(field_no: int, data: bytes, keep_empty: bool = False) -> bytes:
    if not data and not keep_empty:
        return b""
    return varint(field_no << 3 | 2) + varint(len(data)) + bytes(data)


def parse(buf: bytes) -> Dict[int, List[object]]:
    """Fields of one message: ints for varints, bytes for everything else (floats: ``<f``)."""
    out: Dict[int, List[object]] = {}
    i = 0

    def rv() -> int:
        nonlocal i
        n = s = 0
        while True:
            if i >= len(buf):
                raise PcDisplayError("protobuf: truncated varint")
            b = buf[i]
            i += 1
            n |= (b & 0x7F) << s
            s += 7
            if not b & 0x80:
                return n

    while i < len(buf):
        key = rv()
        fno, wt = key >> 3, key & 7
        v: object
        if wt == 0:
            v = rv()
        elif wt == 1:
            v, i = buf[i : i + 8], i + 8
        elif wt == 2:
            n = rv()
            v, i = buf[i : i + n], i + n
        elif wt == 5:
            v, i = buf[i : i + 4], i + 4
        else:
            raise PcDisplayError(f"protobuf: wire type {wt}")
        if i > len(buf):
            raise PcDisplayError("protobuf: truncated field")
        out.setdefault(fno, []).append(v)
    return out


def _int(msg: Dict[int, List[object]], fno: int) -> int:
    v = msg.get(fno, [0])[-1]
    return v if isinstance(v, int) else 0


def _float(msg: Dict[int, List[object]], fno: int) -> float:
    v = msg.get(fno, [b""])[-1]
    return struct.unpack("<f", v)[0] if isinstance(v, (bytes, bytearray)) and len(v) == 4 else 0.0


def _str(msg: Dict[int, List[object]], fno: int) -> str:
    v = msg.get(fno, [b""])[-1]
    return bytes(v).decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else ""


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
    mid = _str(top, F_ID)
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
            return Message(kind, mid, Info(*(_int(m, i) for i in range(1, 7))))
        if kind == "pong":
            return Message(kind, mid, (_int(m, 1), _int(m, 2)))
        if kind == "frame":
            return Message(kind, mid, FrameStats(*(_int(m, i) for i in range(1, 8))))
        if kind == "pose":
            return Message(
                kind,
                mid,
                Pose(_float(m, 1), _float(m, 2), _float(m, 3), _int(m, 4), bool(_int(m, 5)), _int(m, 6)),
            )
        if kind == "log":
            return Message(kind, mid, _str(m, 1))
        return Message(kind, mid, _int(m, 2))
    return Message("unknown", mid, sorted(top))  # newer bridges may add messages: ignored


class RecordReader:
    """Joins the video interface's byte stream into envelopes."""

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


# --------------------------------------------------------------------------- control link


def link_frame(payload: bytes) -> bytes:
    if len(payload) > LINK_PAYLOAD_MAX:
        raise PcDisplayError("control link message too long")
    return struct.pack("<BBHI", LINK_MAGIC, LINK_VERSION, 0, len(payload)) + payload


def hello(client: str) -> bytes:
    body = f_varint(1, ROLE_PC_APP) + f_varint(2, 1) + f_bytes(3, client.encode()[:63])
    return link_frame(f_bytes(1, body, keep_empty=True))


def launch(
    req_id: int, entry: str, args: List[str], replace: bool = True, ready_timeout_ms: int = 10000
) -> bytes:
    body = f_bytes(1, entry.encode()) + b"".join(f_bytes(2, a.encode(), keep_empty=True) for a in args)
    body += f_varint(3, replace) + f_varint(4, ready_timeout_ms)
    return link_frame(f_bytes(2, f_varint(1, req_id) + f_bytes(2, body, keep_empty=True), keep_empty=True))


def parse_link_frame(data: bytes) -> Optional[bytes]:
    """The payload of one control link frame, or None for a frame to drop."""
    if len(data) < 8:
        return None
    magic, ver, flags, n = struct.unpack("<BBHI", data[:8])
    if magic != LINK_MAGIC or ver != LINK_VERSION or flags or len(data) < 8 + n:
        return None
    return data[8 : 8 + n]


@dataclass
class LinkReply:
    kind: str  # "welcome" | "response" | "event"
    req_id: int = 0
    code: int = 0
    message: str = ""
    pid: int = 0
    ready: bool = False
    version: str = ""


def decode_server_message(payload: bytes) -> LinkReply:
    top = parse(payload)
    if 1 in top:
        w = parse(top[1][-1])  # type: ignore[arg-type]
        return LinkReply("welcome", version=_str(w, 2))
    if 2 in top:
        r = parse(top[2][-1])  # type: ignore[arg-type]
        launched = parse(r[4][-1]) if 4 in r else {}  # type: ignore[arg-type]
        return LinkReply(
            "response", _int(r, 1), _int(r, 2), _str(r, 3), _int(launched, 1), bool(_int(launched, 2))
        )
    return LinkReply("event")


# --------------------------------------------------------------------------- transports


class Pipe(Protocol):
    """One claimed USB interface: bulk OUT and IN."""

    max_packet: int

    def write(self, data: bytes, timeout_ms: int) -> None: ...

    def read(self, size: int, timeout_ms: int) -> bytes: ...  # b"" on timeout

    def close(self) -> None: ...


class UsbPipe:
    """A goggles interface matched by class/subclass/protocol, endpoints by direction (pyusb)."""

    def __init__(self, protocol: int, serial: Optional[str] = None) -> None:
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
        for dev in devs:
            for intf in dev.get_active_configuration():
                if (intf.bInterfaceClass, intf.bInterfaceSubClass, intf.bInterfaceProtocol) == (
                    USB_CLASS,
                    USB_SUBCLASS,
                    protocol,
                ):
                    self._dev, self._num = dev, intf.bInterfaceNumber
                    out = usb.util.find_descriptor(
                        intf,
                        custom_match=lambda e: (
                            usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
                        ),
                    )
                    inn = usb.util.find_descriptor(
                        intf,
                        custom_match=lambda e: (
                            usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
                        ),
                    )
                    if out is None or inn is None:
                        raise PcDisplayError("goggles interface without bulk endpoints")
                    self._out, self._in = out, inn
                    self.max_packet = int(out.wMaxPacketSize) or 512
                    try:
                        usb.util.claim_interface(dev, self._num)
                    except usb.core.USBError as e:
                        raise PcDisplayError(
                            f"the goggles' interface {self._num} is in use ({e}): "
                            "close the ROTORLINK app, eyepiece-pc or Screen Cast"
                        ) from e
                    return
        raise PcDisplayError(
            "the goggles are not in ROTORLINK's USB mode (no PC Display interfaces): "
            "install ROTORLINK with the app, start the mods, reconnect"
        )

    def write(self, data: bytes, timeout_ms: int) -> None:
        self._out.write(data, timeout_ms)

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


def launch_bridge(
    pipe: Pipe,
    client: str,
    entry: str = "pcdisplay",
    args: Optional[List[str]] = None,
    ready_timeout_ms: int = 10000,
) -> LinkReply:
    """Hello, then Launch on the control link; returns the Launched response."""

    def send(frame: bytes) -> None:
        pipe.write(frame, 2000)
        if len(frame) % pipe.max_packet == 0:
            pipe.write(b"", 2000)  # the transfer ends with a zero-length packet

    def receive(deadline: float) -> Optional[LinkReply]:
        buf = b""
        while time.monotonic() < deadline:
            chunk = pipe.read(LINK_PAYLOAD_MAX + 8, 200)
            if not chunk:
                continue
            buf += chunk
            if len(buf) >= 8 and len(buf) >= 8 + struct.unpack("<I", buf[4:8])[0]:
                payload = parse_link_frame(buf)
                buf = b""
                if payload is not None:
                    return decode_server_message(payload)
        return None

    send(hello(client))
    deadline = time.monotonic() + 2.0
    while True:  # replies to an earlier client may still be queued: skip to Welcome
        reply = receive(deadline)
        if reply is None:
            raise PcDisplayError("the control link did not answer (is ROTORLINK running on the goggles?)")
        if reply.kind == "welcome":
            break
    send(launch(1, entry, args if args is not None else ["-1"], True, ready_timeout_ms))
    deadline = time.monotonic() + ready_timeout_ms / 1000 + 6
    while True:
        reply = receive(deadline)
        if reply is None:
            raise PcDisplayError("PC Display did not start in time")
        if reply.kind == "response" and reply.req_id == 1:
            if reply.code:
                raise PcDisplayError(
                    f"PC Display did not start: {LINK_CODES.get(reply.code, reply.code)} "
                    f"{reply.message}".strip()
                )
            return reply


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
    """One stream to a running bridge over a claimed video interface."""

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
        end = time.monotonic() + 0.5  # bytes of a previous session would break the framing
        while time.monotonic() < end and self.pipe.read(MAX_RECORD, 50):
            pass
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
                if len(data) % self.pipe.max_packet == 0:
                    self.pipe.write(b"", 2000)  # ends the transfer: the bridge reads 64 KiB at a time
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
) -> "tuple[PcDisplaySession, UsbPipe]":
    """Claim the video interface, start the bridge over control 1, and open a session."""
    video_pipe = UsbPipe(PROTO_VIDEO, serial)  # first, so a second client stops at "in use"
    try:
        ctl = UsbPipe(PROTO_CONTROL1, serial)
        try:
            launch_bridge(ctl, client)
        finally:
            ctl.close()
        session = PcDisplaySession(video_pipe, codec, callbacks)
        session.open(headtracking=headtracking)
        return session, video_pipe
    except BaseException:
        video_pipe.close()
        raise

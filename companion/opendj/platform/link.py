"""Client for the control link: ROTORLINK's control protocol, ``contract/rotorlink-control.proto``.

``core.link`` on the goggles serves the same frames on two kinds of connections: the link
interfaces of ROTORLINK's USB mode (:mod:`opendj.media.pcdisplay` streams over one), and a
socket forwarded by adb to a server a host starts (:mod:`.rld` changes the goggles through it).
Client and server must speak the same protocol version.

The protobuf is hand-coded (no dependency); the byte vectors in the tests come from the web
app's generated code. Nothing here has a thread of its own: whoever waits for an answer or
reads a stream also reads the pipe, so one thread reads at a time.
"""
from __future__ import annotations

import struct
import time
from typing import Callable, Dict, List, Optional, Protocol

PROTOCOL = 2                      # enum Protocol: PROTOCOL_V2
ROLE_PC_APP = 2

FRAME_MAGIC, FRAME_VERSION, FRAME_HEADER = 0x54, 1, 8
PAYLOAD_MAX = 16384               # contract limits.link_payload_max
STREAM_CHUNK = 65536              # contract limits.link_stream_chunk
READY_MAX_MS = 30000              # contract limits.link_ready_max_ms
#: One read asks for a whole stream frame, rounded up to bulk packets, and one packet more.
RECV_MAX = (-(-(FRAME_HEADER + STREAM_CHUNK) // 512) + 1) * 512

# Request.body fields
R_LAUNCH, R_GET_CONFIG, R_SET_CONFIG, R_RELOAD = 2, 4, 5, 9
R_START, R_STOP, R_BOOT = 12, 13, 14
R_STREAM_OPEN, R_STREAM_CLOSE = 37, 38
# Response.body fields
A_LAUNCHED, A_CONFIG, A_CONFIG_SET, A_STREAM_OPENED = 4, 6, 7, 20
# Event.body fields
E_CLOSING, E_PROGRESS, E_STREAM_CLOSED = 3, 5, 7

BOOT_MODES = {"on": 1, "off": 2, "never": 3}

CODES = {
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
    11: "ENDING",
    12: "BUSY",
}


class LinkError(RuntimeError):
    """The link, the transport below it, or a request on it failed (``code``: the request's)."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


class ProtocolMismatch(LinkError):
    """The goggles speak another version of the control protocol."""

    def __init__(self, protocol: int, version: str) -> None:
        what = "the goggles with the ROTORLINK app" if protocol < PROTOCOL else "the Companion"
        super().__init__(f"the goggles run ROTORLINK {version or '?'} (control protocol {protocol}), this "
                         f"Companion speaks protocol {PROTOCOL}: update {what}")
        self.protocol, self.version = protocol, version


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


def f_str(field_no: int, text: str) -> bytes:
    return f_bytes(field_no, text.encode())


def parse(buf: bytes) -> Dict[int, List[object]]:
    """Fields of one message: ints for varints, bytes for everything else (floats: ``<f``)."""
    out: Dict[int, List[object]] = {}
    i = 0

    def rv() -> int:
        nonlocal i
        n = s = 0
        while True:
            if i >= len(buf):
                raise LinkError("protobuf: truncated varint")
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
            raise LinkError(f"protobuf: wire type {wt}")
        if i > len(buf):
            raise LinkError("protobuf: truncated field")
        out.setdefault(fno, []).append(v)
    return out


def get_int(msg: Dict[int, List[object]], fno: int) -> int:
    v = msg.get(fno, [0])[-1]
    return v if isinstance(v, int) else 0


def get_float(msg: Dict[int, List[object]], fno: int) -> float:
    v = msg.get(fno, [b""])[-1]
    return struct.unpack("<f", v)[0] if isinstance(v, (bytes, bytearray)) and len(v) == 4 else 0.0


def get_str(msg: Dict[int, List[object]], fno: int) -> str:
    v = msg.get(fno, [b""])[-1]
    return bytes(v).decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else ""


def get_msg(msg: Dict[int, List[object]], fno: int) -> Dict[int, List[object]]:
    v = msg.get(fno, [b""])[-1]
    return parse(bytes(v)) if isinstance(v, (bytes, bytearray)) else {}


# --------------------------------------------------------------------------- framing


def frame(payload: bytes, channel: int = 0) -> bytes:
    """Channel 0 carries a control message, 1-255 a stream's bytes."""
    if len(payload) > (STREAM_CHUNK if channel else PAYLOAD_MAX):
        raise LinkError("control link message too long")
    return struct.pack("<BBBBI", FRAME_MAGIC, FRAME_VERSION, channel, 0, len(payload)) + payload


class FrameReader:
    """Joins reads into ``(channel, payload)``; drops what is not a frame."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> "List[tuple[int, bytes]]":
        self._buf += data
        out = []
        while len(self._buf) >= FRAME_HEADER:
            magic, ver, channel, zero, n = struct.unpack("<BBBBI", self._buf[:FRAME_HEADER])
            if (magic, ver, zero) != (FRAME_MAGIC, FRAME_VERSION, 0) or n > (
                STREAM_CHUNK if channel else PAYLOAD_MAX
            ):
                self._buf.clear()
                break
            if len(self._buf) < FRAME_HEADER + n:
                break
            out.append((channel, bytes(self._buf[FRAME_HEADER : FRAME_HEADER + n])))
            del self._buf[: FRAME_HEADER + n]
        return out


def hello(client: str) -> bytes:
    body = f_varint(1, ROLE_PC_APP) + f_varint(2, PROTOCOL) + f_bytes(3, client.encode()[:63])
    return frame(f_bytes(1, body))


def request(req_id: int, field_no: int, body: bytes = b"") -> bytes:
    return frame(f_bytes(2, f_varint(1, req_id) + f_bytes(field_no, body, keep_empty=True)))


# --------------------------------------------------------------------------- client


class Pipe(Protocol):
    """Bytes both ways: a claimed USB interface, or a socket forwarded by adb."""

    def write(self, data: bytes, timeout_ms: int) -> None: ...  # one frame

    def read(self, size: int, timeout_ms: int) -> bytes: ...  # b"" on timeout

    def close(self) -> None: ...


class Link:
    """One connection: Hello, requests one at a time, and streams to mods."""

    def __init__(self, pipe: Pipe, on_progress: Callable[[str], None] = lambda _s: None) -> None:
        self.pipe, self.on_progress = pipe, on_progress
        self.version = ""
        self._frames = FrameReader()
        self._id = 0
        self._welcome: Optional[dict] = None
        self._answers: Dict[int, dict] = {}
        self._streams: Dict[int, LinkStream] = {}
        self._lost: Optional[str] = None

    def hello(self, client: str, timeout_s: float = 5.0) -> None:
        self.pipe.write(hello(client), 2000)
        end = time.monotonic() + timeout_s
        # an answer to an earlier client may still be queued on a USB interface: read on to Welcome
        while self._welcome is None:
            self._pump(end, "the control link did not answer (is ROTORLINK running on the goggles?)")
        protocol = get_int(self._welcome, 1)
        self.version = get_str(self._welcome, 2)
        if protocol != PROTOCOL:
            raise ProtocolMismatch(protocol, self.version)
        self._lost = None

    def request(self, field_no: int, body: bytes, what: str, timeout_s: float) -> dict:
        """The Response's fields; raises :class:`LinkError` with its code when it is not OK."""
        self._id += 1
        rid = self._id
        self.pipe.write(request(rid, field_no, body), 2000)
        end = time.monotonic() + timeout_s
        while rid not in self._answers:
            self._pump(end, f"{what}: the goggles did not answer in time")
        r = self._answers.pop(rid)
        code = get_int(r, 2)
        if code:
            raise LinkError(get_str(r, 3) or f"{what}: {CODES.get(code, code)}", code)
        return r

    def launch(self, entry: str, args: List[str], ready_timeout_ms: int = READY_MAX_MS) -> int:
        """Start an app as a tap in the goggles' menu does (over a running one); its pid once ready."""
        body = f_str(1, entry) + b"".join(f_str(2, a) for a in args)
        body += f_varint(3, True) + f_varint(4, ready_timeout_ms)
        r = self.request(R_LAUNCH, body, f"start {entry}", ready_timeout_ms / 1000 + 6)
        return get_int(get_msg(r, A_LAUNCHED), 1)

    def open_stream(self, service: str, pid: int) -> "LinkStream":
        r = self.request(R_STREAM_OPEN, f_str(1, service) + f_varint(2, pid), f"connect to {service}", 8)
        channel = get_int(get_msg(r, A_STREAM_OPENED), 1)
        return self._streams.setdefault(channel, LinkStream(self, channel))

    def close(self) -> None:
        for channel in list(self._streams):
            # said, not left to the server: on USB it cannot see a client leave
            if self._streams.pop(channel).ended is None and self._lost is None:
                try:
                    self.request(R_STREAM_CLOSE, f_varint(1, channel), "close the stream", 1)
                except Exception:  # noqa: BLE001 - the goggles may be gone
                    pass
        self.pipe.close()

    # reading -------------------------------------------------------------
    def _pump(self, end: float, late: str) -> None:
        """Read once and hand on what came; ``late`` is the error once ``end`` has passed."""
        if self._lost is not None:
            raise LinkError(self._lost)
        left = end - time.monotonic()
        if left <= 0:
            raise LinkError(late, 7)
        self.pump(int(min(left, 0.2) * 1000) + 1)

    def pump(self, timeout_ms: int) -> None:
        for channel, payload in self._frames.feed(self.pipe.read(RECV_MAX, timeout_ms)):
            if channel:
                # setdefault: a mod's first bytes can come in the same read as StreamOpened
                self._streams.setdefault(channel, LinkStream(self, channel)).buf.extend(payload)
            else:
                self._message(parse(payload))

    def _message(self, top: dict) -> None:
        if 1 in top:
            # what came before it was for an earlier client of this interface
            self._answers.clear()
            self._streams.clear()
            self._welcome = get_msg(top, 1)
        elif 2 in top:
            r = get_msg(top, 2)
            self._answers[get_int(r, 1)] = r
        elif 3 in top:
            event = get_msg(top, 3)
            if E_PROGRESS in event:
                self.on_progress(get_str(get_msg(event, E_PROGRESS), 2))
            elif E_STREAM_CLOSED in event:
                closed = get_msg(event, E_STREAM_CLOSED)
                stream = self._streams.get(get_int(closed, 1))
                if stream is not None:
                    stream.ended = get_str(closed, 2) or "the mod closed the stream"
            elif E_CLOSING in event:
                self._lost = get_str(get_msg(event, E_CLOSING), 1) or "the goggles closed the link"
                for stream in self._streams.values():
                    stream.ended = stream.ended or self._lost


class LinkStream:
    """Bytes to and from a mod on its own channel of a :class:`Link`; a :class:`Pipe` itself."""

    def __init__(self, link: Link, channel: int) -> None:
        self.link, self.channel = link, channel
        self.buf = bytearray()
        self.ended: Optional[str] = None

    def write(self, data: bytes, timeout_ms: int) -> None:
        if self.ended is not None:
            raise LinkError(f"the stream ended: {self.ended}")
        for i in range(0, len(data), STREAM_CHUNK):
            self.link.pipe.write(frame(data[i : i + STREAM_CHUNK], self.channel), timeout_ms)

    def read(self, size: int, timeout_ms: int) -> bytes:
        if not self.buf:
            if self.ended is not None:
                raise LinkError(f"the stream ended: {self.ended}")
            self.link.pump(timeout_ms)
        out = bytes(self.buf[:size])
        del self.buf[:size]
        return out

    def close(self) -> None:
        self.link.close()

"""Eyepiece (EP) wire protocol — PC side.

One TCP connection on ``127.0.0.1:42420``, carried over USB by
``adb forward tcp:42420 tcp:42420``. Video goes PC → goggles; head pose and
stats come back on the same socket. Every message is an 8-byte little-endian
header (``'E' 'P' type flags u32 len``) followed by the payload.

Ported from Shramko Goggles Link ``eyepiece-pc/ep_protocol.py`` (AGPL-3.0),
grounded in natartos / Eyepiece (zuim).
"""
from __future__ import annotations

import struct

EP_PORT = 42420
EP_VERSION = 1
EP_MAX_PAYLOAD = 4 << 20

# PC -> goggles
EP_VIDEO = 0x01     # ep_video_t + Annex-B access unit; flags bit0 = keyframe
EP_PING = 0x02      # u64 t_pc_us
EP_CTRL = 0x03      # u8 op
EP_STREAM = 0x04    # width, height, codec, fps (sent before any video)
# goggles -> PC
EP_POSE = 0x81      # yaw/pitch/roll + device time
EP_PONG = 0x82      # echo of EP_PING + device time
EP_LOG = 0x83       # UTF-8 text
EP_FRAME = 0x84     # per-frame stats
EP_INFO = 0x85      # receiver info

EP_FLAG_KEY = 0x01

EP_CODEC_H264 = 0
EP_CODEC_HEVC = 1

EP_OP_RECENTER = 1
EP_OP_QUIT = 2
EP_OP_HEADTRACK = 3

_HDR = struct.Struct("<BBBBI")       # magic0, magic1, type, flags, len
HDR_SIZE = _HDR.size                  # 8
_VIDEO = struct.Struct("<QBBBB")      # pts_us, codec, rsv[3]
_STREAM = struct.Struct("<HHBBH")     # width, height, codec, fps, rsv
_POSE = struct.Struct("<QfffBBH")     # t_dev_us, yaw, pitch, roll, active, source, rsv
_FRAME = struct.Struct("<QQQIIII")    # pts, t_recv, t_shown, decode_us, convert_us, queue_depth, dropped
_PONG = struct.Struct("<QQ")          # t_pc_us (echo), t_dev_us
_INFO = struct.Struct("<IHHBBH")      # version, fb_w, fb_h, decoder, headtrack, rsv


def header(msg_type: int, length: int, flags: int = 0) -> bytes:
    return _HDR.pack(ord("E"), ord("P"), msg_type, flags, length)


def stream_msg(width: int, height: int, fps: int, codec: int = EP_CODEC_H264) -> bytes:
    body = _STREAM.pack(width, height, codec, fps, 0)
    return header(EP_STREAM, len(body)) + body


def video_msg(access_unit: bytes, pts_us: int, keyframe: bool, codec: int = EP_CODEC_H264) -> bytes:
    meta = _VIDEO.pack(pts_us & 0xFFFFFFFFFFFFFFFF, codec, 0, 0, 0)
    body = meta + bytes(access_unit)
    flags = EP_FLAG_KEY if keyframe else 0
    return header(EP_VIDEO, len(body), flags) + body


def ping_msg(t_pc_us: int) -> bytes:
    body = struct.pack("<Q", t_pc_us & 0xFFFFFFFFFFFFFFFF)
    return header(EP_PING, len(body)) + body


def ctrl_msg(op: int, arg=None) -> bytes:
    body = struct.pack("<B", op) + (struct.pack("<B", arg) if arg is not None else b"")
    return header(EP_CTRL, len(body)) + body


def pose_msg(yaw: float, pitch: float, roll: float, t_dev_us: int = 0,
             active: int = 1, source: int = 0) -> bytes:
    """Goggles → PC; provided so a fake receiver / test can emit poses."""
    body = _POSE.pack(t_dev_us & 0xFFFFFFFFFFFFFFFF, yaw, pitch, roll, active, source, 0)
    return header(EP_POSE, len(body)) + body


class Reader:
    """Incremental parser for the goggles → PC direction."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes):
        """Append bytes, yield ``(msg_type, flags, payload)`` per complete message."""
        self.buf.extend(data)
        out = []
        while len(self.buf) >= HDR_SIZE:
            m0, m1, mtype, flags, length = _HDR.unpack_from(self.buf, 0)
            if m0 != ord("E") or m1 != ord("P"):
                # resync: skip to the next b"EP" (keep a trailing b"E" that may start one)
                i = self.buf.find(b"EP", 1)
                if i < 0:
                    i = len(self.buf) - (1 if self.buf.endswith(b"E") else 0)
                del self.buf[:i]
                continue
            if length > EP_MAX_PAYLOAD:
                raise ValueError("EP payload too large: %d" % length)
            if len(self.buf) < HDR_SIZE + length:
                break
            payload = bytes(self.buf[HDR_SIZE:HDR_SIZE + length])
            del self.buf[:HDR_SIZE + length]
            out.append((mtype, flags, payload))
        return out


# Parsers accept payloads longer than the struct (a newer receiver may append
# fields); a shorter payload raises struct.error.
def parse_pose(payload: bytes) -> dict:
    t_dev_us, yaw, pitch, roll, active, source, _ = _POSE.unpack_from(payload)
    return dict(t_dev_us=t_dev_us, yaw=yaw, pitch=pitch, roll=roll, active=active, source=source)


def parse_pong(payload: bytes) -> dict:
    t_pc_us, t_dev_us = _PONG.unpack_from(payload, 0)
    return dict(t_pc_us=t_pc_us, t_dev_us=t_dev_us)


def parse_frame(payload: bytes) -> dict:
    pts, t_recv, t_shown, decode_us, convert_us, queue_depth, dropped = _FRAME.unpack_from(payload)
    return dict(pts=pts, t_recv=t_recv, t_shown=t_shown, decode_us=decode_us,
                convert_us=convert_us, queue_depth=queue_depth, dropped=dropped)


def parse_info(payload: bytes) -> dict:
    version, fb_w, fb_h, decoder, headtrack, _ = _INFO.unpack_from(payload)
    return dict(version=version, fb_w=fb_w, fb_h=fb_h, decoder=decoder, headtrack=headtrack)


if __name__ == "__main__":
    r = Reader()
    msgs = r.feed(stream_msg(1920, 1080, 100) + video_msg(b"\x00\x00\x00\x01\x65abc", 1234, True))
    assert [m[0] for m in msgs] == [EP_STREAM, EP_VIDEO]
    assert msgs[1][1] & EP_FLAG_KEY
    assert parse_pose(pose_msg(1.5, -2.0, 0.25, 99)[HDR_SIZE:]) == \
        dict(t_dev_us=99, yaw=1.5, pitch=-2.0, roll=0.25, active=1, source=0)
    print("ep_protocol self-check OK")

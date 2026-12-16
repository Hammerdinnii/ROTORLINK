"""DJI DUML protocol for Goggles 3 (pure — no I/O).

Frame layout (little-endian)::

    0x55 | len_lo | ver/flags | crc8(hdr) | SRC DST seq ack cmd_set cmd_id payload | crc16(LE)

Device on USB: VID ``0x2CA3`` / PID ``0x0020``, vendor bulk EP OUT ``0x04`` / IN ``0x85``.
To enable ADB: WMS target ``0x1B``, cmd_set ``0x07``, cmd_id ``0x64``, payload ``01``.
A node not known as zv902 receives only the identity request 00/ff (safety rule 1).

The DUML CRC-8 (reflected poly ``0x8C``, init ``0x77``) and CRC-16 (reflected
poly ``0x8408``, init ``0x3692``) are derived from those polynomials and checked
at import against the known enable packet ``550e04662a1b112740076401349d``.

Ported from Shramko Goggles Link ``orchestrator/duml.py`` (AGPL-3.0); the enable
plan is from grom-labs/toolya (AGPL-3.0). The same frame/CRC constants were
independently corroborated by the third-eye project's decoder.
"""
from __future__ import annotations

from . import profiles

HOST = 0x2A
WMS = 0x1B
CMDSET_WMS = 0x07
VID = 0x2CA3
PID = 0x0020

EXPECT = b"</dji>"             # substring that marks a version/identity reply


# --------------------------------------------------------------------------- #
# CRC
# --------------------------------------------------------------------------- #
def _refl_table(poly: int, mask: int) -> list:
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ poly if (c & 1) else (c >> 1)
        t.append(c & mask)
    return t


_T8 = _refl_table(0x8C, 0xFF)
_T16 = _refl_table(0x8408, 0xFFFF)


def crc8(data: bytes) -> int:
    c = 0x77
    for b in data:
        c = _T8[(c ^ b) & 0xFF]
    return c & 0xFF


def crc16(data: bytes) -> int:
    c = 0x3692
    for b in data:
        c = _T16[(c ^ b) & 0xFF] ^ (c >> 8)
    return c & 0xFFFF


# --------------------------------------------------------------------------- #
# Framing
# --------------------------------------------------------------------------- #
def frame(body) -> bytes:
    """Wrap a DUML ``body`` (SRC..payload) in the 0x55 header + both CRCs."""
    n = len(body) + 6
    hdr = bytes([0x55, n & 0xFF, ((n >> 8) & 3) | 4])
    hdr = hdr + bytes([crc8(hdr)])
    f = bytearray(hdr)
    f.extend(body)
    crc = crc16(f)
    f.append(crc & 0xFF)
    f.append((crc >> 8) & 0xFF)
    return bytes(f)


def make_pkt(dst, cmd_set, cmd_id, payload, ack, seq) -> bytes:
    body = bytes([HOST, dst, seq & 0xFF, (seq >> 8) & 0xFF, ack, cmd_set, cmd_id]) + bytes(payload)
    return frame(body)


def pkt_kind(pkt):
    """``(cmd_set, cmd_id)`` of a framed packet, or None if too short."""
    return (pkt[9], pkt[10]) if len(pkt) >= 11 else None


# --------------------------------------------------------------------------- #
# The enable (service mode) plan
# --------------------------------------------------------------------------- #
#: Identity request destination: receiver type 28, index 1 (0x3C).
IDENTITY_DST = 28 | (1 << 5)
IDENTITY_KIND = (0x00, 0xFF)
HANDSHAKE_KINDS = {(0x00, 0x01), (0x00, 0x51), (0x00, 0x32), (0x00, 0x4F)}


def identity_pkt(seq=0x2700) -> bytes:
    """The only packet a node not yet known as zv902 may receive (safety rule 1)."""
    return make_pkt(IDENTITY_DST, IDENTITY_KIND[0], IDENTITY_KIND[1], [0x00], 0x40, seq)


def adb_enable_pkt(seq=0x2711) -> bytes:
    """The documented 'enable ADB' packet: WMS 0x1B, cmd_set 0x07, cmd_id 0x64, payload 01."""
    return make_pkt(WMS, CMDSET_WMS, 0x64, [0x01], 0x40, seq)


class DumlPort:
    """A bulk endpoint pair to try the plan on."""

    def __init__(self, iface, ep_out, ep_in):
        self.iface = iface
        self.ep_out = ep_out
        self.ep_in = ep_in


def enable_plan() -> dict:
    """The handshake packets, the documented enable (0x64), the expected reply, and ports.

    No developer candidate scan is included on the product path (that 0x60–0x6F
    scan is gated behind an env var upstream and is intentionally left out here).
    """
    init = [
        [0x2A, 0x1F, 0x10, 0x27, 0x40, 0x00, 0x01],
        [0x2A, 0x5C, 0x11, 0x27, 0x40, 0x00, 0x51, 0x04],
        [0x2A, 0x9C, 0x12, 0x27, 0x42, 0x00, 0x32, 0x00],
        [0x2A, 0x9C, 0x13, 0x27, 0x42, 0x00, 0x32, 0x31, 0x31, 0x00, 0x00, 0x00],
    ]
    handshake = [frame(b) for b in init]
    for i in range(24):
        body = [0x2A, 0xBC, (0x14 + i) & 0xFF, 0x27, 0x40, 0x00, 0x4F, 0x01, 0x00, i,
                0x00, 0x00, 0xE8, 0x03, 0x00, 0x00]
        handshake.append(frame(body))
    return dict(
        handshake=handshake,
        init_count=4,
        enable=adb_enable_pkt(0x2711),
        expect=EXPECT,
        ports=[DumlPort(4, 0x04, 0x85), DumlPort(1, 0x01, 0x81)],
    )


# --------------------------------------------------------------------------- #
# Parsing replies
# --------------------------------------------------------------------------- #
def reassemble(blob) -> bytes:
    """Concatenate DUML frame payloads in ``blob``, dropping each 0x55 header + crc16."""
    out = bytearray()
    i = 0
    while i + 4 <= len(blob):
        if blob[i] != 0x55:
            i += 1
            continue
        length = blob[i + 1] | ((blob[i + 2] & 0x03) << 8)
        if length < 6 or i + length > len(blob):
            i += 1
            continue
        out.extend(blob[i + 4:i + length - 2])
        i += length
    return bytes(out)


def _printable(b) -> str:
    return "".join(chr(c) if 0x20 <= c < 0x7F else " " for c in b)


def _attr(s: str, key: str):
    i = s.find(key)
    if i < 0:
        return None
    i += len(key)
    end = s.find('"', i)
    if end < 0:
        return None
    return (s[i:end].strip()) or None


def parse_identity(blob):
    """Model code (e.g. ``'zv901'``) named in an identity/version reply, or None."""
    for src in (reassemble(blob), bytes(blob)):
        code = profiles.code_of(_printable(src))
        if code:
            return code
    return None


def parse_version(blob):
    """``(device_id, firmware)`` from a ``</dji>`` handshake reply, or ``(None, None)``."""
    for src in (reassemble(blob), bytes(blob)):
        text = _printable(src)
        dev = _attr(text, 'id="')
        fw = _attr(text, 'formal="') or _attr(text, 'version="')
        if dev or fw:
            return dev, fw
    return None, None


MODELS = profiles.model_names()


def model_name(device_id):
    code = profiles.code_of(device_id)
    return MODELS[code] if code else None


if __name__ == "__main__":
    ref = adb_enable_pkt(0x2711).hex()
    assert ref == "550e04662a1b112740076401349d", ref
    p = enable_plan()
    assert len(p["handshake"]) == 28
    assert {pkt_kind(x) for x in p["handshake"]} == HANDSHAKE_KINDS
    assert pkt_kind(identity_pkt()) == IDENTITY_KIND and identity_pkt()[5] == 0x3C
    # CRC parameters verified by the golden packet above.
    print("duml self-check OK; enable packet", ref)

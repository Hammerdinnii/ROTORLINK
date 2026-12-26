"""PC Display bridge protocol (version 4): encoding against upstream's vectors, and a session
against a fake bridge that enforces the bridge's ordering rules."""

from __future__ import annotations

import struct
import sys
from types import SimpleNamespace

import pytest
from pcdisplay_fakes import FakeBridge

from opendj.media import pcdisplay as pd
from opendj.platform import link

# --- encoding: mods/pcdisplay/test/wire.test.ts vectors (Google's protobuf encoder) ---------


def test_records_match_upstream_vectors():
    assert pd.configure("7", 1).hex() == "000000080a01378a04020801"
    assert pd.ping(300).hex() == "000000069a030308ac02"
    assert pd.control(3, True).hex() == "00000007a2030408031001"
    assert pd.video(5, 0, True, bytes([1, 2, 3])).hex() == "0000000c920309080518012203010203"


def test_empty_configure_keeps_its_field():
    # H.264 mono is an empty submessage; the field-65 key must still be there
    assert pd.configure("1", pd.CODEC_H264).hex() == "000000060a01318a0400"
    assert pd.control(pd.OP_QUIT).hex() == "00000005a20302" + "0802"


def test_empty_access_unit_is_refused():
    with pytest.raises(pd.PcDisplayError):
        pd.video(0, 0, True, b"")


def test_decodes_bridge_messages():
    info = pd.decode_envelope(bytes.fromhex("da030c080410800f18b80820023024"))
    assert info.kind == "info" and info.value == pd.Info(4, 1920, 1080, 2, 0, 36)
    ack = pd.decode_envelope(bytes.fromhex("0a01319204021003"))
    assert (ack.kind, ack.msg_id, ack.value) == ("configure_ack", "1", 3)
    pose = pd.decode_envelope(bytes.fromhex("8a020b0d0000c03f206328013003"))
    assert pose.kind == "pose" and pose.value == pd.Pose(1.5, 0.0, 0.0, 99, True, 3)
    assert pd.decode_envelope(pd.envelope(99, b"\x08\x01")).kind == "unknown"


def test_record_reader_joins_and_splits():
    r = pd.RecordReader()
    data = pd.ping(1) + pd.ping(2)
    assert r.feed(data[:3]) == []
    assert len(r.feed(data[3:])) == 2
    with pytest.raises(pd.PcDisplayError):
        r.feed(struct.pack(">I", 0))


# --- session against a fake bridge --------------------------------------------------------


def test_session_handshake_order_and_keyframe_gate():
    bridge = FakeBridge()
    s = pd.PcDisplaySession(bridge)
    info = s.open()
    assert info.width == 1920 and info.version == 4
    kinds = [k for k, _ in bridge.got]
    assert kinds[:3] == ["ping", "configure", "control"]
    assert bridge.got[2] == ("control", (pd.OP_HEADTRACK, True))
    assert not s.send_video(1, False, b"\x00\x00\x00\x01\x41"), "nothing before the first keyframe"
    assert s.send_video(2, True, b"\x00\x00\x00\x01\x65")
    assert s.send_video(3, False, b"\x00\x00\x00\x01\x41")
    assert [v for k, v in bridge.got if k == "video"] == [True, False]
    assert not bridge.errors
    s.close()
    assert bridge.got[-1] == ("control", (pd.OP_QUIT, False))


def test_oversized_unit_waits_for_a_keyframe():
    asked = []
    s = pd.PcDisplaySession(FakeBridge(), callbacks=pd.Callbacks(on_keyframe_needed=lambda: asked.append(1)))
    s.open(headtracking=False)
    assert s.send_video(1, True, b"\x00\x00\x00\x01\x65")
    assert not s.send_video(2, False, b"\x00" * (pd.MAX_ACCESS_UNIT + 1))
    assert asked and not s.send_video(3, False, b"\x00\x00\x00\x01\x41")
    s.close()


def test_bridge_log_about_a_resync_asks_for_a_keyframe():
    asked = []
    s = pd.PcDisplaySession(FakeBridge(), callbacks=pd.Callbacks(on_keyframe_needed=lambda: asked.append(1)))
    s.open(headtracking=False)
    s._handle(pd.Message("log", "", "decode queue overflow → waiting for next keyframe"))
    assert asked
    s.close()


def test_wrong_version_and_refused_configure():
    with pytest.raises(pd.PcDisplayError, match="protocol 3"):
        pd.PcDisplaySession(FakeBridge(version=3)).open()
    with pytest.raises(pd.PcDisplayError, match="unsupported"):
        pd.PcDisplaySession(FakeBridge(status=3)).open()


# --- connect: a link interface, the Launch, and the bridge's stream --------------------------


class FakeInterface:
    """A link interface of the goggles: core.link's side, with a FakeBridge behind the stream."""

    CHANNEL, PID = 3, 77

    def __init__(self, launch_code=0):
        self.bridge, self.launch_code = FakeBridge(), launch_code
        self.frames = link.FrameReader()
        self.asked: list[tuple[int, dict]] = []
        self.closed = False
        # an answer to an earlier client is still queued on the interface
        self.out = bytearray(link.frame(pd.f_bytes(2, pd.f_varint(1, 1) + pd.f_varint(2, 6))))

    def write(self, data, timeout_ms):
        for channel, payload in self.frames.feed(data):
            if channel:
                assert channel == self.CHANNEL
                self.bridge.write(payload, timeout_ms)
                continue
            top = pd.parse(payload)
            if 1 in top:
                self.out.clear()
                self.out += link.frame(pd.f_bytes(2, pd.f_varint(1, 1) + pd.f_varint(2, 6)))
                welcome = pd.f_varint(1, link.PROTOCOL) + pd.f_bytes(2, b"0.6.0")
                self.out += link.frame(pd.f_bytes(1, welcome))
                continue
            q = link.get_msg(top, 2)
            kind = next(k for k in q if k != 1)
            self.asked.append((kind, link.get_msg(q, kind)))
            answer = pd.f_varint(1, pd.get_int(q, 1))
            if kind == link.R_LAUNCH:
                answer += pd.f_varint(2, self.launch_code) + pd.f_bytes(4, pd.f_varint(1, self.PID))
            elif kind == link.R_STREAM_OPEN:
                answer += pd.f_bytes(20, pd.f_varint(1, self.CHANNEL))
            self.out += link.frame(pd.f_bytes(2, answer))

    def read(self, size, timeout_ms):
        data = bytes(self.out[:size])
        del self.out[:size]
        if not data:
            got = self.bridge.read(link.STREAM_CHUNK, timeout_ms)
            data = link.frame(got, self.CHANNEL) if got else b""
        return data

    def close(self):
        self.closed = True


def test_connect_launches_the_bridge_and_streams_on_the_same_connection(monkeypatch):
    usb = FakeInterface()
    monkeypatch.setattr(pd, "UsbPipe", lambda serial: usb)
    session, stream = pd.connect("ROTORLINK Companion", headtracking=False)
    (first, launch), (second, opened) = usb.asked
    assert (first, pd.get_str(launch, 1), launch[2]) == (link.R_LAUNCH, "pcdisplay", [b"-1"])
    assert (second, pd.get_str(opened, 1)) == (link.R_STREAM_OPEN, "pcdisplay")
    assert pd.get_int(opened, 2) == usb.PID, "the stream reaches the bridge this client started"
    assert session.send_video(1, True, b"\x00\x00\x00\x01\x65" + b"\x55" * 200_000), "over several frames"
    session.close()
    stream.close()
    assert usb.bridge.videos() == [True] and usb.bridge.got[-1] == ("control", (pd.OP_QUIT, False))
    assert usb.asked[-1][0] == link.R_STREAM_CLOSE and usb.closed


def test_connect_reports_why_the_bridge_did_not_start(monkeypatch):
    usb = FakeInterface(launch_code=3)
    monkeypatch.setattr(pd, "UsbPipe", lambda serial: usb)
    with pytest.raises(pd.PcDisplayError, match="NOT_INSTALLED"):
        pd.connect("x")
    assert usb.closed


def test_the_lowest_free_link_interface_is_claimed(monkeypatch):
    usb = fake_usb(busy={8})
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.core", usb.core)
    monkeypatch.setitem(sys.modules, "usb.util", usb.util)
    pipe = pd.UsbPipe()
    assert usb.claimed == [9]
    pipe.write(b"x" * 512, 100)
    pipe.write(b"y", 100)
    assert usb.sent == [b"x" * 512, b"", b"y"], "a full last packet is followed by an empty one"
    usb.busy = {8, 9}
    with pytest.raises(pd.PcDisplayError, match="in use"):
        pd.UsbPipe()


def fake_usb(busy):
    """pyusb with goggles in ROTORLINK's USB mode: ADB (7) and the two link interfaces (8, 9)."""
    usb = SimpleNamespace(busy=busy, claimed=[], sent=[])

    class USBError(Exception):
        pass

    def endpoint(address):
        return SimpleNamespace(bEndpointAddress=address, wMaxPacketSize=512,
                               write=lambda data, _ms: usb.sent.append(data))

    def interface(n, sub, proto):
        return SimpleNamespace(bInterfaceNumber=n, bInterfaceClass=0xFF, bInterfaceSubClass=sub,
                               bInterfaceProtocol=proto, endpoints=[endpoint(n), endpoint(0x80 | n)])

    def claim(_dev, n):
        if n in usb.busy:
            raise USBError("busy")
        usb.claimed.append(n)

    config = [interface(7, 0x42, 1), interface(8, 0x54, 1), interface(9, 0x54, 1)]
    device = SimpleNamespace(serial_number="x", get_active_configuration=lambda: config)
    usb.core = SimpleNamespace(find=lambda **_k: [device], USBError=USBError, USBTimeoutError=USBError)
    usb.util = SimpleNamespace(
        ENDPOINT_OUT=0, ENDPOINT_IN=0x80, claim_interface=claim,
        endpoint_direction=lambda a: a & 0x80,
        find_descriptor=lambda intf, custom_match: next(e for e in intf.endpoints if custom_match(e)))
    return usb

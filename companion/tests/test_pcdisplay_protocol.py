"""PC Display bridge protocol (version 4): encoding against upstream's vectors, and a session
against a fake bridge that enforces the bridge's ordering rules."""

from __future__ import annotations

import struct

import pytest
from pcdisplay_fakes import FakeBridge

from opendj.media import pcdisplay as pd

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


# --- control link: spec golden bytes ---------------------------------------------------------


def test_control_link_frames():
    assert pd.hello("rotorlink 0.4.2").hex() == (
        "54010000170000000a15080210011a0f726f746f726c696e6b20302e342e32"
    )
    assert pd.launch(1, "pcdisplay", ["-1"], True, 10000).hex() == (
        "540100001a0000001218080112140a09" + b"pcdisplay".hex() + "12022d31180120904e"
    )
    welcome = pd.decode_server_message(pd.f_bytes(1, pd.f_varint(1, 1) + pd.f_bytes(2, b"0.5.0")))
    assert (welcome.kind, welcome.version) == ("welcome", "0.5.0")
    resp = pd.decode_server_message(
        pd.f_bytes(2, pd.f_varint(1, 1) + pd.f_bytes(4, pd.f_varint(1, 42) + pd.f_varint(2, 1)))
    )
    assert (resp.kind, resp.req_id, resp.code, resp.pid, resp.ready) == ("response", 1, 0, 42, True)
    assert pd.parse_link_frame(b"X\x01\x00\x00\x00\x00\x00\x00") is None


class FakeControl:
    """Control 1: a stale reply first, then Welcome, then the Launch response."""

    max_packet = 512

    def __init__(self, code=0):
        self.code = code
        self.out: list[bytes] = []
        self.queue = [pd.link_frame(pd.f_bytes(2, pd.f_varint(1, 9)))]  # an earlier client's reply

    def write(self, data, timeout_ms):
        self.out.append(data)
        payload = pd.parse_link_frame(data) if data else None
        if payload is None:
            return
        top = pd.parse(payload)
        if 1 in top:
            self.queue.append(pd.link_frame(pd.f_bytes(1, pd.f_varint(1, 1) + pd.f_bytes(2, b"0.5.0"))))
        elif 2 in top:
            resp = (
                pd.f_varint(1, 1)
                + pd.f_varint(2, self.code)
                + pd.f_bytes(4, pd.f_varint(1, 77) + pd.f_varint(2, 1))
            )
            self.queue.append(pd.link_frame(pd.f_bytes(2, resp)))

    def read(self, size, timeout_ms):
        return self.queue.pop(0) if self.queue else b""

    def close(self):
        pass


def test_launch_skips_stale_replies_and_reports_the_pid():
    ctl = FakeControl()
    reply = pd.launch_bridge(ctl, "ROTORLINK Companion 0.5.0")
    assert reply.pid == 77 and reply.ready
    assert pd.parse(pd.parse_link_frame(ctl.out[0]))[1]  # Hello first


def test_launch_failure_names_the_code():
    with pytest.raises(pd.PcDisplayError, match="NOT_INSTALLED"):
        pd.launch_bridge(FakeControl(code=3), "x")


# --- session against a fake bridge --------------------------------------------------------


def test_session_handshake_order_and_keyframe_gate():
    bridge = FakeBridge(stale=b"\x00\x00\x00\x02zz")  # a previous session's leftovers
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

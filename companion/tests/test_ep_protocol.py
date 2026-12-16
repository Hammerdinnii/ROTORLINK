"""Eyepiece wire protocol: builders, incremental Reader, and parsers."""
import struct

import pytest

from opendj.media import ep_protocol as ep


def test_header_roundtrip():
    h = ep.header(ep.EP_VIDEO, 123, flags=ep.EP_FLAG_KEY)
    m0, m1, mtype, flags, length = struct.unpack("<BBBBI", h)
    assert (m0, m1) == (ord("E"), ord("P"))
    assert mtype == ep.EP_VIDEO and flags == ep.EP_FLAG_KEY and length == 123


def test_stream_and_video_messages_parse_in_order():
    r = ep.Reader()
    msgs = r.feed(ep.stream_msg(1920, 1080, 100)
                  + ep.video_msg(b"\x00\x00\x00\x01\x65abc", 1234, keyframe=True))
    assert [m[0] for m in msgs] == [ep.EP_STREAM, ep.EP_VIDEO]
    assert msgs[1][1] & ep.EP_FLAG_KEY                       # keyframe flag set


def test_reader_reassembles_across_byte_boundaries():
    payload = ep.stream_msg(1280, 720, 60) + ep.video_msg(b"\x00\x00\x00\x01\x61xy", 7, False)
    r = ep.Reader()
    got = []
    for b in payload:                                        # feed one byte at a time
        got.extend(r.feed(bytes([b])))
    assert [m[0] for m in got] == [ep.EP_STREAM, ep.EP_VIDEO]


def test_reader_resyncs_past_leading_junk():
    r = ep.Reader()
    msgs = r.feed(b"\xde\xad\xbe" + ep.ping_msg(42))
    assert len(msgs) == 1 and msgs[0][0] == ep.EP_PING


def test_reader_rejects_oversized_payload():
    r = ep.Reader()
    with pytest.raises(ValueError):
        r.feed(ep.header(ep.EP_VIDEO, ep.EP_MAX_PAYLOAD + 1))


def test_parse_pose_roundtrip():
    body = ep.pose_msg(1.5, -2.0, 0.25, t_dev_us=99)[ep.HDR_SIZE:]
    assert ep.parse_pose(body) == dict(t_dev_us=99, yaw=1.5, pitch=-2.0, roll=0.25,
                                       active=1, source=0)


def test_parse_pong_and_frame_and_info():
    pong = struct.pack("<QQ", 111, 222)
    assert ep.parse_pong(pong) == dict(t_pc_us=111, t_dev_us=222)

    frame = struct.pack("<QQQIIII", 1, 2, 3, 4, 5, 6, 7)
    fr = ep.parse_frame(frame)
    assert (fr["pts"], fr["decode_us"], fr["queue_depth"], fr["dropped"]) == (1, 4, 6, 7)

    info = struct.pack("<IHHBBH", 1, 1920, 1080, 2, 1, 0)
    assert ep.parse_info(info) == dict(version=1, fb_w=1920, fb_h=1080, decoder=2, headtrack=1)


def test_ctrl_message_ops():
    m = ep.ctrl_msg(ep.EP_OP_RECENTER)
    assert m[ep.HDR_SIZE:] == bytes([ep.EP_OP_RECENTER])


def test_parsers_accept_a_longer_payload_from_a_newer_receiver():
    body = ep.pose_msg(1.0, 2.0, 3.0, t_dev_us=5)[ep.HDR_SIZE:] + b"future-fields"
    assert ep.parse_pose(body)["yaw"] == 1.0
    with pytest.raises(struct.error):
        ep.parse_pose(body[:10])                             # a short one is still an error


def test_reader_resyncs_past_a_large_block_of_junk():
    r = ep.Reader()
    msgs = r.feed(b"\x00E" * 50_000 + ep.ping_msg(7))
    assert [m[0] for m in msgs] == [ep.EP_PING]

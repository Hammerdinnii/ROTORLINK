"""DUML framing, CRCs, the enable plan, and reply parsing (pure — no I/O)."""
from opendj.device import duml


def test_enable_packet_golden_hex():
    # The whole CRC-8/CRC-16 parameterisation is pinned by this one known packet.
    assert duml.adb_enable_pkt(0x2711).hex() == "550e04662a1b112740076401349d"


def test_frame_header_and_length():
    body = bytes([duml.HOST, 0x1B, 0x11, 0x27, 0x40, 0x07, 0x64, 0x01])
    f = duml.frame(body)
    n = len(body) + 6
    assert f[0] == 0x55
    assert f[1] == (n & 0xFF)
    assert f[2] == (((n >> 8) & 3) | 4)
    assert f[3] == duml.crc8(f[0:3])          # header CRC-8
    assert len(f) == n


def test_frame_crc16_roundtrips_through_reassemble():
    body = bytes([duml.HOST, 0x3C, 0x00, 0x27, 0x40, 0x00, 0xFF, 0x00])
    f = duml.frame(body)
    # reassemble strips the 4-byte header and 2-byte CRC-16, returning the body.
    assert duml.reassemble(f) == body


def test_pkt_kind_and_make_pkt():
    pkt = duml.make_pkt(0x1B, 0x07, 0x64, [0x01], ack=0x40, seq=0x2711)
    assert duml.pkt_kind(pkt) == (0x07, 0x64)
    assert pkt[4] == duml.HOST and pkt[5] == 0x1B      # SRC, DST


def test_identity_packet_is_the_only_safe_probe():
    p = duml.identity_pkt()
    assert duml.pkt_kind(p) == duml.IDENTITY_KIND == (0x00, 0xFF)
    assert p[5] == 0x3C                                 # receiver type 28, index 1


def test_enable_plan_shape():
    plan = duml.enable_plan()
    assert len(plan["handshake"]) == 28
    assert plan["init_count"] == 4
    assert plan["expect"] == b"</dji>"
    # exactly the two documented bulk endpoint pairs, in order
    ports = [(p.iface, p.ep_out, p.ep_in) for p in plan["ports"]]
    assert ports == [(4, 0x04, 0x85), (1, 0x01, 0x81)]
    # the handshake uses only the four known kinds
    assert {duml.pkt_kind(x) for x in plan["handshake"]} == duml.HANDSHAKE_KINDS


def test_enable_plan_contains_no_developer_scan():
    # Safety: the 0x60-0x6F developer candidate scan must not be on the product path.
    kinds = {duml.pkt_kind(x) for x in duml.enable_plan()["handshake"]}
    assert not any(0x60 <= cid <= 0x6F for _cs, cid in kinds)


def test_parse_version_and_identity_from_reply():
    blob = b'<dji devices><device id="e3t_zv902" formal="01.00.1600"/></dji>'
    dev, fw = duml.parse_version(blob)
    assert dev == "e3t_zv902" and fw == "01.00.1600"
    assert duml.parse_identity(blob) == "zv902"


def test_parse_version_handles_garbage():
    assert duml.parse_version(b"\x00\x01\x02nothing here") == (None, None)
    assert duml.parse_identity(b"\x00\x01\x02") is None

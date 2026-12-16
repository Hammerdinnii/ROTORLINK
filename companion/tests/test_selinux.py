"""SELinux: the pure shape-scanner and the state reader (read-only)."""
import os
import struct

from opendj.device import selinux


def _planted_blob(base=0x01700000, off=0x3648):
    blob = bytearray(os.urandom(1 << 20))
    struct.pack_into("<BBBB", blob, off, 0, 1, 0, 1)         # disabled,enforcing,checkreqprot,initialized
    for i in range(8):
        blob[off + 4 + i] = 1                                 # policycap[8] all set
    pad = (off + 4 + 8 + 7) & ~7
    for i in range(off + 4 + 8, pad):
        blob[i] = 0
    struct.pack_into("<QQ", blob, pad, 0xFFFF800012340000, 0xFFFF8000ABCD0000)
    return bytes(blob), base, off


def test_scan_memory_finds_exactly_one():
    blob, base, off = _planted_blob()
    assert selinux.scan_memory(blob, base) == [base + off]


def test_scan_memory_respects_enforcing_byte():
    # A device that is already permissive has enforcing==0; the scanner must find
    # it only when told to look for a 0 there.
    blob = bytearray(os.urandom(1 << 20))
    off = 0x2000
    struct.pack_into("<BBBB", blob, off, 0, 0, 0, 1)
    for i in range(8):
        blob[off + 4 + i] = 1
    pad = (off + 4 + 8 + 7) & ~7
    for i in range(off + 4 + 8, pad):
        blob[i] = 0
    struct.pack_into("<QQ", blob, pad, 0xFFFF800012340000, 0xFFFF8000ABCD0000)
    base = 0x01700000
    assert selinux.scan_memory(bytes(blob), base, enforcing_byte=0) == [base + off]
    assert selinux.scan_memory(bytes(blob), base, enforcing_byte=1) == []


def test_read_state_whole_line_only():
    class _A:
        def __init__(self, out): self.out = out
        def shell(self, cmd): return self.out
    assert selinux.read_state(_A("Enforcing\n1")) == "enforcing"
    assert selinux.read_state(_A("Permissive\n0")) == "permissive"
    assert selinux.read_state(_A("")) is None                # doubt, never "enforcing"
    assert selinux.read_state(_A("some error text")) is None
    assert selinux.read_state(_A(
        "getenforce: Couldn't get enforcing status: Permission denied\n"
        "cat: /sys/fs/selinux/enforce: Permission denied\n"
    )) == "enforcing"
    assert selinux.read_state(_A(
        "cat: /sys/fs/selinux/enforce: No such file or directory\n"
    )) is None


def test_scan_memory_matches_live_goggles3_ab38460_struct():
    blob = bytearray(128)
    words = (
        0x01000100, 0x00010101, 0x00000000, 0x00000000,
        0x117AD628, 0xFFFFFFC0, 0x117BB2D0, 0xFFFFFFC0,
    )
    struct.pack_into("<8I", blob, 8, *words)
    assert selinux.scan_memory(bytes(blob), 0x017B6640) == [0x017B6648]
    assert selinux.FALLBACK_WINDOW == (0x00080000, 0x01E80000)


def test_devmem_read_parses_hex():
    class _A:
        def shell(self, cmd): return "0x01000100\n"
    assert selinux.devmem_read(_A(), 0x17B6648, 32) == 0x01000100

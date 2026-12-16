"""MP4 / MOV files: what is in them, read from the box structure alone.

For the native-video research (docs/legacy/NATIVE_VIDEO.md): a goggles DVR file, a
recording made by ``opendj native receive``, or anything else. It answers the
questions that decide whether a file can be read *while it is still being
written* (path N2): is the index (``moov``) at the start or the end, is the file
fragmented (``moof`` boxes, readable as it grows), is the last box cut off?

Per track it reads the codec (``avc1``/``hvc1``/...), the picture size, the
duration, the number of samples, and from those the frame rate and bitrate.
No decoding, no FFmpeg. ISO/IEC 14496-12 box layout.
"""
from __future__ import annotations

import struct
from dataclasses import asdict, dataclass, field
from typing import BinaryIO, Dict, Iterator, List, Optional, Tuple

_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"mvex", b"udta"}
_VISUAL = {b"avc1", b"avc3", b"hvc1", b"hev1", b"mp4v", b"apcn", b"apch", b"jpeg", b"av01",
           b"vp09", b"dvh1", b"dvhe"}
CODEC_NAMES = {"avc1": "h264", "avc3": "h264", "hvc1": "hevc", "hev1": "hevc", "dvh1": "hevc",
               "dvhe": "hevc", "av01": "av1", "vp09": "vp9", "mp4a": "aac"}


class Mp4Error(ValueError):
    pass


@dataclass
class Box:
    type: str
    offset: int
    size: int                     # whole box, header included; to end of file for size 0
    truncated: bool = False       # the file ends before the box does


@dataclass
class Track:
    id: int = 0
    handler: str = ""             # vide | soun | meta | ...
    codec: str = ""               # sample entry fourcc
    width: int = 0
    height: int = 0
    timescale: int = 0
    duration: float = 0.0         # seconds
    samples: int = 0
    sample_bytes: int = 0

    @property
    def fps(self) -> Optional[float]:
        return round(self.samples / self.duration, 3) if self.duration and self.samples else None

    @property
    def mbit(self) -> Optional[float]:
        if self.duration and self.sample_bytes:
            return round(self.sample_bytes * 8 / self.duration / 1e6, 2)
        return None

    def as_dict(self) -> dict:
        d = asdict(self)
        d.update(fps=self.fps, mbit=self.mbit, codec_name=CODEC_NAMES.get(self.codec, self.codec))
        return d


@dataclass
class Mp4Report:
    brand: str = ""
    compatible: List[str] = field(default_factory=list)
    size: int = 0
    boxes: List[Box] = field(default_factory=list)        # top level
    moov_at: str = "missing"      # start | end | missing
    fragmented: bool = False
    fragments: int = 0
    truncated: bool = False
    duration: float = 0.0
    tracks: List[Track] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def video(self) -> Optional[Track]:
        return next((t for t in self.tracks if t.handler == "vide"), None)

    def as_dict(self) -> dict:
        return {"brand": self.brand, "compatible": self.compatible, "size": self.size,
                "boxes": [asdict(b) for b in self.boxes[:40]], "box_count": len(self.boxes),
                "moov_at": self.moov_at, "fragmented": self.fragmented,
                "fragments": self.fragments, "truncated": self.truncated,
                "duration": self.duration, "tracks": [t.as_dict() for t in self.tracks],
                "notes": self.notes}


def _read_header(f: BinaryIO, offset: int, end: int) -> Optional[Tuple[str, int, int]]:
    """``(type, header_size, box_size)`` at ``offset``, or None past the end."""
    if offset + 8 > end:
        return None
    f.seek(offset)
    raw = f.read(8)
    if len(raw) < 8:
        return None
    size, kind = struct.unpack(">I4s", raw)
    header = 8
    if size == 1:
        ext = f.read(8)
        if len(ext) < 8:
            return None
        size = struct.unpack(">Q", ext)[0]
        header = 16
    elif size == 0:
        size = end - offset
    if size < header:
        raise Mp4Error(f"box at {offset} claims {size} bytes")
    return kind.decode("latin-1"), header, size


def iter_boxes(f: BinaryIO, start: int, end: int) -> Iterator[Tuple[Box, int]]:
    """``(box, header_size)`` for each box between ``start`` and ``end``."""
    off = start
    while True:
        h = _read_header(f, off, end)
        if h is None:
            return
        kind, header, size = h
        yield Box(kind, off, size, truncated=off + size > end), header
        off += size
        if off >= end:
            return


def _payload(f: BinaryIO, box: Box, header: int, limit: int = 1 << 20) -> bytes:
    f.seek(box.offset + header)
    return f.read(min(box.size - header, limit))


def _full_box(data: bytes) -> Tuple[int, bytes]:
    return data[0], data[4:]


def _parse_tkhd(data: bytes, t: Track) -> None:
    ver, d = _full_box(data)
    t.id = struct.unpack(">I", d[16:20] if ver == 1 else d[8:12])[0]
    tail = d[-8:]
    t.width, t.height = struct.unpack(">I", tail[:4])[0] >> 16, struct.unpack(">I", tail[4:])[0] >> 16


def _parse_mdhd(data: bytes, t: Track) -> None:
    ver, d = _full_box(data)
    if ver == 1:
        t.timescale, dur = struct.unpack(">IQ", d[16:28])
    else:
        t.timescale, dur = struct.unpack(">II", d[8:16])
    if t.timescale and dur not in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        t.duration = round(dur / t.timescale, 3)


def _parse_stsd(data: bytes, t: Track) -> None:
    _, d = _full_box(data)
    if len(d) < 12:
        return
    kind = d[8:12]
    t.codec = kind.decode("latin-1")
    if kind in _VISUAL and len(d) >= 4 + 8 + 8 + 16 + 4:
        entry = d[12:]
        t.width, t.height = struct.unpack(">HH", entry[24:28])


def _parse_stsz(data: bytes, t: Track) -> None:
    _, d = _full_box(data)
    fixed, count = struct.unpack(">II", d[:8])
    t.samples = count
    if fixed:
        t.sample_bytes = fixed * count
    else:
        n = min(count, (len(d) - 8) // 4)
        t.sample_bytes = sum(struct.unpack(f">{n}I", d[8:8 + 4 * n])) if n else 0


def _walk_track(f: BinaryIO, start: int, end: int, t: Track) -> None:
    for box, header in iter_boxes(f, start, end):
        if box.truncated:
            return
        b = box.type.encode("latin-1")
        if b in _CONTAINERS:
            _walk_track(f, box.offset + header, box.offset + box.size, t)
        elif box.type == "tkhd":
            _parse_tkhd(_payload(f, box, header), t)
        elif box.type == "mdhd":
            _parse_mdhd(_payload(f, box, header), t)
        elif box.type == "hdlr":
            d = _payload(f, box, header)
            if d[4:8] != b"dhlr" and not t.handler:     # QuickTime's data handler is not the track's
                t.handler = d[8:12].decode("latin-1")
        elif box.type == "stsd":
            _parse_stsd(_payload(f, box, header), t)
        elif box.type == "stsz":
            _parse_stsz(_payload(f, box, header, limit=64 << 20), t)


def _parse_trex(data: bytes) -> Tuple[int, int, int]:
    """``(track_id, default_duration, default_size)``"""
    _, d = _full_box(data)
    tid, _desc, dur, size = struct.unpack(">IIII", d[:16])
    return tid, dur, size


def _walk_fragment(f: BinaryIO, moof: Box, header: int, defaults: Dict[int, Tuple[int, int]],
                   acc: Dict[int, List[int]]) -> None:
    """Add each track's samples, bytes and duration ticks in one ``moof``."""
    for traf, th in iter_boxes(f, moof.offset + header, moof.offset + moof.size):
        if traf.type != "traf" or traf.truncated:
            continue
        tid, dur, size = 0, 0, 0
        for box, bh in iter_boxes(f, traf.offset + th, traf.offset + traf.size):
            d = _payload(f, box, bh, limit=16 << 20)
            flags = int.from_bytes(d[1:4], "big")
            body = d[4:]
            if box.type == "tfhd":
                tid = struct.unpack(">I", body[:4])[0]
                dur, size = defaults.get(tid, (0, 0))
                pos = 4 + (8 if flags & 0x01 else 0) + (4 if flags & 0x02 else 0)
                if flags & 0x08:
                    dur = struct.unpack(">I", body[pos:pos + 4])[0]
                    pos += 4
                if flags & 0x10:
                    size = struct.unpack(">I", body[pos:pos + 4])[0]
            elif box.type == "trun":
                count = struct.unpack(">I", body[:4])[0]
                pos = 4 + (4 if flags & 0x01 else 0) + (4 if flags & 0x04 else 0)
                fields = [b for b in (0x100, 0x200, 0x400, 0x800) if flags & b]
                stride = 4 * len(fields)
                count_read = min(count, (len(body) - pos) // stride) if stride else count
                a = acc.setdefault(tid, [0, 0, 0])
                a[0] += count
                if stride:
                    for i in range(count_read):
                        rec = body[pos + i * stride: pos + (i + 1) * stride]
                        vals = dict(zip(fields, struct.unpack(f">{len(fields)}I", rec)))
                        a[1] += vals.get(0x200, size)
                        a[2] += vals.get(0x100, dur)
                else:
                    a[1] += size * count
                    a[2] += dur * count


def analyze_file(f: BinaryIO, size: int) -> Mp4Report:
    rep = Mp4Report(size=size)
    first_media = None
    defaults: Dict[int, Tuple[int, int]] = {}
    moofs: List[Tuple[Box, int]] = []
    for box, header in iter_boxes(f, 0, size):
        rep.boxes.append(box)
        rep.truncated = rep.truncated or box.truncated
        if box.type == "ftyp" and not box.truncated:
            d = _payload(f, box, header, 256)
            rep.brand = d[:4].decode("latin-1").strip()
            rep.compatible = [d[i:i + 4].decode("latin-1").strip() for i in range(8, len(d) - 3, 4)]
        elif box.type in ("mdat", "moof") and first_media is None:
            first_media = box.offset
        if box.type == "moof":
            rep.fragments += 1
        if box.type == "moov" and not box.truncated:
            rep.moov_at = "start" if first_media is None else "end"
            for sub, sh in iter_boxes(f, box.offset + header, box.offset + box.size):
                if sub.type == "mvhd":
                    ver, d = _full_box(_payload(f, sub, sh))
                    scale, dur = (struct.unpack(">IQ", d[16:28]) if ver == 1
                                  else struct.unpack(">II", d[8:16]))
                    rep.duration = round(dur / scale, 3) if scale else 0.0
                elif sub.type == "trak":
                    t = Track()
                    _walk_track(f, sub.offset + sh, sub.offset + sub.size, t)
                    rep.tracks.append(t)
                elif sub.type == "mvex":
                    rep.fragmented = True
                    for ex, eh in iter_boxes(f, sub.offset + sh, sub.offset + sub.size):
                        if ex.type == "trex" and not ex.truncated:
                            tid, dur, sz = _parse_trex(_payload(f, ex, eh))
                            defaults[tid] = (dur, sz)
        elif box.type == "moof" and not box.truncated:
            moofs.append((box, header))
    rep.fragmented = rep.fragmented or rep.fragments > 0
    acc: Dict[int, List[int]] = {}
    for box, header in moofs:
        try:
            _walk_fragment(f, box, header, defaults, acc)
        except (struct.error, Mp4Error):
            rep.notes.append(f"could not read the fragment at {box.offset}")
            break
    for t in rep.tracks:
        samples, nbytes, ticks = acc.get(t.id, (0, 0, 0))
        if samples:
            t.samples += samples
            t.sample_bytes += nbytes
            if t.timescale and ticks:
                t.duration = round(t.duration + ticks / t.timescale, 3)
    if acc and not rep.duration:
        rep.duration = max((t.duration for t in rep.tracks), default=0.0)
    if rep.boxes and rep.boxes[0].type not in ("ftyp", "wide", "free", "skip", "moov", "mdat"):
        rep.notes.append(f"starts with '{rep.boxes[0].type}': probably not an MP4/MOV file")
    if rep.truncated:
        rep.notes.append("the last box is cut off: the file was still being written, "
                         "or the copy is incomplete")
    if rep.moov_at == "missing" and not rep.fragmented:
        rep.notes.append("no index (moov): unreadable until the recorder finishes the file")
    elif rep.moov_at == "end":
        rep.notes.append("index at the end: readable only once the recording is finished")
    elif rep.fragmented:
        rep.notes.append(f"fragmented ({rep.fragments} fragments): readable while it grows")
    return rep


def analyze_path(path) -> Mp4Report:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        return analyze_file(f, size)


def looks_like_mp4(head: bytes) -> bool:
    return len(head) >= 8 and head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")


def summary_lines(rep: Mp4Report) -> List[str]:
    out = [f"container   MP4/MOV, brand '{rep.brand or '?'}'"
           + (f" ({', '.join(c for c in rep.compatible if c)})" if rep.compatible else ""),
           f"size        {rep.size / 1e6:.1f} MB, {len(rep.boxes)} top-level boxes",
           f"index       moov at {rep.moov_at}" + (", fragmented" if rep.fragmented else "")]
    if rep.duration:
        out.append(f"duration    {rep.duration:.2f} s")
    for t in rep.tracks:
        name = CODEC_NAMES.get(t.codec, t.codec)
        if t.handler == "vide":
            fps = f"{t.fps:g} fps" if t.fps else "? fps"
            rate = f", {t.mbit:g} Mbit/s" if t.mbit else ""
            out.append(f"video #{t.id}    {name} ({t.codec}) {t.width}x{t.height}, {fps}{rate}, "
                       f"{t.samples} frames")
        else:
            out.append(f"{(t.handler or 'track'):<6}#{t.id}   {name or '?'}")
    return out + [f"note        {n}" for n in rep.notes]


def summarize(path) -> Dict:
    return analyze_path(path).as_dict()

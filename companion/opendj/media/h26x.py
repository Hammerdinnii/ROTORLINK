"""H.264 / HEVC elementary streams: read them without decoding a single pixel.

Used by the native-video research tools (``opendj native analyze|receive``) to
say what a feed or a recording *is*: codec, profile, level, size, frame rate,
key-frame spacing and bitrate. Pure Python, no FFmpeg needed.

- :func:`iter_nals` finds NAL units in an Annex-B byte stream (``00 00 01`` /
  ``00 00 00 01`` start codes).
- :func:`unescape` removes emulation-prevention bytes (``00 00 03``) so the
  parameter sets can be read bit by bit with :class:`BitReader`.
- :func:`parse_h264_sps`, :func:`parse_hevc_sps` and :func:`parse_hevc_vps`
  read the fields that matter here (H.264 spec 7.3.2.1, HEVC spec 7.3.2.1/2).
- :class:`AccessUnitSplitter` groups NAL units into pictures (access units)
  *without* needing access-unit delimiters, which a camera's encoder may not
  write (FFmpeg's ``aud=1`` is OPENDJ's own choice for Sim Display).
- :func:`analyze` reports on a whole stream.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

H264, HEVC = "h264", "hevc"

# H.264 NAL types (Table 7-1)
H264_SLICE, H264_IDR, H264_SEI, H264_SPS, H264_PPS, H264_AUD = 1, 5, 6, 7, 8, 9
_H264_VCL = range(1, 6)
_H264_AU_PREFIX = {6, 7, 8, 9, 14, 15, 16, 17, 18}     # start a new AU when they follow a picture
# HEVC NAL types (Table 7-1)
HEVC_VPS, HEVC_SPS, HEVC_PPS, HEVC_AUD, HEVC_PREFIX_SEI = 32, 33, 34, 35, 39
_HEVC_VCL = range(0, 32)
_HEVC_IRAP = range(16, 24)                             # BLA, IDR, CRA: a decoder can start here
_HEVC_AU_PREFIX = {32, 33, 34, 35, 39, 41, 42, 43, 44} | set(range(48, 56))

NAL_NAMES = {
    H264: {1: "slice", 5: "IDR", 6: "SEI", 7: "SPS", 8: "PPS", 9: "AUD", 10: "end of seq",
           11: "end of stream", 12: "filler"},
    HEVC: {0: "TRAIL_N", 1: "TRAIL_R", 2: "TSA_N", 3: "TSA_R", 4: "STSA_N", 5: "STSA_R",
           6: "RADL_N", 7: "RADL_R", 8: "RASL_N", 9: "RASL_R", 16: "BLA_W_LP", 17: "BLA_W_RADL",
           18: "BLA_N_LP", 19: "IDR_W_RADL", 20: "IDR_N_LP", 21: "CRA", 32: "VPS", 33: "SPS",
           34: "PPS", 35: "AUD", 36: "end of seq", 37: "end of stream", 39: "prefix SEI",
           40: "suffix SEI"},
}

H264_PROFILES = {66: "Baseline", 77: "Main", 88: "Extended", 100: "High", 110: "High 10",
                 122: "High 4:2:2", 244: "High 4:4:4", 44: "CAVLC 4:4:4"}
HEVC_PROFILES = {1: "Main", 2: "Main 10", 3: "Main Still Picture", 4: "Range extensions"}
_H264_HIGH = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}


class BitstreamError(ValueError):
    """The bits do not parse as the syntax says (truncated or not this codec)."""


# --------------------------------------------------------------------------- #
# bytes and bits
# --------------------------------------------------------------------------- #
def iter_nals(data: bytes) -> Iterator[Tuple[int, bytes]]:
    """``(offset, nal)`` for each NAL unit in Annex-B ``data``; ``nal`` starts
    at the NAL header (no start code) and has its trailing zero bytes dropped.
    ``offset`` is where its start code begins."""
    n = len(data)
    pos = data.find(b"\x00\x00\x01")
    while 0 <= pos and pos + 3 <= n:
        start = pos - 1 if pos > 0 and data[pos - 1] == 0 else pos
        body = pos + 3
        nxt = data.find(b"\x00\x00\x01", body)
        end = n if nxt < 0 else nxt
        nal = data[body:end].rstrip(b"\x00") if nxt >= 0 else data[body:end]
        if nal:
            yield start, bytes(nal)
        pos = nxt


def unescape(nal: bytes) -> bytes:
    """Raw byte sequence payload: drop each ``03`` that follows ``00 00``."""
    if b"\x00\x00\x03" not in nal:
        return nal
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


class BitReader:
    """MSB-first bit reader with the Exp-Golomb codes H.264/HEVC use."""

    def __init__(self, data: bytes):
        self.data, self.pos = data, 0          # pos counts bits

    @property
    def left(self) -> int:
        return len(self.data) * 8 - self.pos

    def u(self, n: int) -> int:
        if n == 0:
            return 0
        if n > self.left:
            raise BitstreamError(f"wanted {n} bits, {self.left} left")
        v = 0
        for _ in range(n):
            byte = self.data[self.pos >> 3]
            v = (v << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v

    def flag(self) -> bool:
        return bool(self.u(1))

    def skip(self, n: int) -> None:
        if n > self.left:
            raise BitstreamError(f"wanted to skip {n} bits, {self.left} left")
        self.pos += n

    def ue(self) -> int:
        zeros = 0
        while not self.u(1):
            zeros += 1
            if zeros > 31:
                raise BitstreamError("Exp-Golomb code longer than 32 bits")
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


# --------------------------------------------------------------------------- #
# NAL headers and codec detection
# --------------------------------------------------------------------------- #
def nal_type(codec: str, nal: bytes) -> int:
    return (nal[0] >> 1) & 0x3F if codec == HEVC else nal[0] & 0x1F


def detect_codec(data: bytes) -> Optional[str]:
    """``"h264"``, ``"hevc"`` or None, from the first parameter set seen.

    HEVC parameter sets start ``40 01`` (VPS), ``42 01`` (SPS), ``44 01`` (PPS);
    an H.264 SPS starts ``x7`` with a non-zero ``nal_ref_idc`` (``27``/``47``/``67``).
    """
    for _, nal in iter_nals(data[:4 << 20]):
        if len(nal) < 2 or nal[0] & 0x80:
            continue
        if nal[0] in (0x40, 0x42, 0x44) and nal[1] == 0x01:
            return HEVC
        if nal[0] & 0x1F == H264_SPS and nal[0] & 0x60:
            return H264
    return None


# --------------------------------------------------------------------------- #
# parameter sets
# --------------------------------------------------------------------------- #
@dataclass
class VideoFormat:
    codec: str
    profile: str = ""
    level: str = ""
    width: int = 0
    height: int = 0
    fps: Optional[float] = None          # from the stream's timing info, if it carries any
    bit_depth: int = 8
    chroma: str = "4:2:0"
    interlaced: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


_CHROMA = {0: "mono", 1: "4:2:0", 2: "4:2:2", 3: "4:4:4"}
_SUB_WH = {0: (1, 1), 1: (2, 2), 2: (2, 1), 3: (1, 1)}


def _h264_scaling_list(r: BitReader, size: int) -> None:
    last = nxt = 8
    for _ in range(size):
        if nxt:
            nxt = (last + r.se() + 256) % 256
        last = nxt or last


def parse_h264_sps(nal: bytes) -> VideoFormat:
    """Size, profile, level, bit depth and (if the VUI has timing) frame rate."""
    r = BitReader(unescape(nal[1:]))
    profile_idc = r.u(8)
    r.skip(8)                                           # constraint flags + reserved
    level_idc = r.u(8)
    r.ue()                                              # seq_parameter_set_id
    chroma, separate, depth = 1, False, 8
    if profile_idc in _H264_HIGH:
        chroma = r.ue()
        if chroma == 3:
            separate = r.flag()
        depth = r.ue() + 8
        r.ue()                                          # bit_depth_chroma_minus8
        r.skip(1)                                       # qpprime_y_zero_transform_bypass
        if r.flag():                                    # seq_scaling_matrix_present
            for i in range(8 if chroma != 3 else 12):
                if r.flag():
                    _h264_scaling_list(r, 16 if i < 6 else 64)
    r.ue()                                              # log2_max_frame_num_minus4
    poc_type = r.ue()
    if poc_type == 0:
        r.ue()
    elif poc_type == 1:
        r.skip(1)
        r.se()
        r.se()
        for _ in range(r.ue()):
            r.se()
    r.ue()                                              # max_num_ref_frames
    r.skip(1)                                           # gaps_in_frame_num_allowed
    w_mbs, h_units = r.ue() + 1, r.ue() + 1
    frame_mbs_only = r.flag()
    if not frame_mbs_only:
        r.skip(1)                                       # mb_adaptive_frame_field
    r.skip(1)                                           # direct_8x8_inference
    crop = (0, 0, 0, 0)
    if r.flag():
        crop = (r.ue(), r.ue(), r.ue(), r.ue())
    array_type = 0 if separate else chroma
    sub_w, sub_h = _SUB_WH[array_type] if array_type else (1, 1)
    cx, cy = sub_w, sub_h * (2 - frame_mbs_only)
    width = w_mbs * 16 - cx * (crop[0] + crop[1])
    height = (2 - frame_mbs_only) * h_units * 16 - cy * (crop[2] + crop[3])
    fps = None
    if r.left and r.flag():                             # vui_parameters_present
        fps = _h264_vui_fps(r)
    level = f"{level_idc // 10}.{level_idc % 10}" if level_idc != 9 else "1b"
    return VideoFormat(H264, H264_PROFILES.get(profile_idc, f"profile {profile_idc}"), level,
                       width, height, fps, depth, _CHROMA.get(chroma, "?"), not frame_mbs_only)


def _h264_vui_fps(r: BitReader) -> Optional[float]:
    if r.flag():                                        # aspect_ratio_info_present
        if r.u(8) == 255:
            r.skip(32)
    if r.flag():                                        # overscan_info_present
        r.skip(1)
    if r.flag():                                        # video_signal_type_present
        r.skip(4)
        if r.flag():
            r.skip(24)
    if r.flag():                                        # chroma_loc_info_present
        r.ue()
        r.ue()
    if r.flag():                                        # timing_info_present
        tick, scale = r.u(32), r.u(32)
        if tick:
            return round(scale / (2 * tick), 3)
    return None


def _hevc_profile_tier_level(r: BitReader, max_sub_layers_minus1: int) -> Tuple[int, int, int]:
    r.skip(2)                                           # general_profile_space
    tier = r.u(1)
    profile_idc = r.u(5)
    r.skip(32)                                          # compatibility flags
    r.skip(4 + 43 + 1)                                  # source flags + reserved
    level_idc = r.u(8)
    present = [(r.flag(), r.flag()) for _ in range(max_sub_layers_minus1)]
    if max_sub_layers_minus1 > 0:
        r.skip(2 * (8 - max_sub_layers_minus1))
    for prof, lev in present:
        r.skip((88 if prof else 0) + (8 if lev else 0))
    return profile_idc, tier, level_idc


def _hevc_level(level_idc: int, tier: int) -> str:
    major, minor = divmod(level_idc // 3, 10)
    return f"{major}.{minor}" + (" High tier" if tier else "")


def _hevc_scaling_list_data(r: BitReader) -> None:
    for size_id in range(4):
        for _matrix in range(0, 6, 3 if size_id == 3 else 1):
            if not r.flag():                            # scaling_list_pred_mode_flag
                r.ue()
                continue
            if size_id > 1:
                r.se()
            for _ in range(min(64, 1 << (4 + (size_id << 1)))):
                r.se()


def _hevc_st_ref_pic_sets(r: BitReader, count: int) -> None:
    deltas: List[int] = []                              # NumDeltaPocs per set
    for idx in range(count):
        if idx and r.flag():                            # inter_ref_pic_set_prediction_flag
            r.skip(1)                                   # delta_rps_sign
            r.ue()                                      # abs_delta_rps_minus1
            n = 0
            for _ in range(deltas[idx - 1] + 1):
                used = r.flag()
                if used or r.flag():                    # use_delta_flag (1 when absent)
                    n += 1
            deltas.append(n)
        else:
            neg, pos = r.ue(), r.ue()
            if neg + pos > 32:
                raise BitstreamError("implausible reference picture set")
            for _ in range(neg + pos):
                r.ue()
                r.skip(1)
            deltas.append(neg + pos)


def _hevc_vui_fps(r: BitReader) -> Optional[float]:
    if r.flag():                                        # aspect_ratio_info_present
        if r.u(8) == 255:
            r.skip(32)
    if r.flag():                                        # overscan_info_present
        r.skip(1)
    if r.flag():                                        # video_signal_type_present
        r.skip(4)
        if r.flag():
            r.skip(24)
    if r.flag():                                        # chroma_loc_info_present
        r.ue()
        r.ue()
    r.skip(3)                                           # neutral_chroma, field_seq, frame_field_info
    if r.flag():                                        # default_display_window
        for _ in range(4):
            r.ue()
    if r.flag():                                        # vui_timing_info_present
        tick, scale = r.u(32), r.u(32)
        if tick:
            return round(scale / tick, 3)
    return None


def parse_hevc_sps(nal: bytes) -> VideoFormat:
    """Size, profile, level, bit depth and (if the VUI has timing) frame rate.
    Some encoders put the frame rate in the VPS instead (:func:`parse_hevc_vps`)."""
    r = BitReader(unescape(nal[2:]))
    r.skip(4)                                           # sps_video_parameter_set_id
    sub = r.u(3)
    r.skip(1)
    profile_idc, tier, level_idc = _hevc_profile_tier_level(r, sub)
    r.ue()                                              # sps_seq_parameter_set_id
    chroma = r.ue()
    if chroma == 3:
        r.skip(1)
    width, height = r.ue(), r.ue()
    if r.flag():                                        # conformance_window
        sub_w, sub_h = _SUB_WH.get(chroma, (1, 1))
        left, right, top, bottom = r.ue(), r.ue(), r.ue(), r.ue()
        width -= sub_w * (left + right)
        height -= sub_h * (top + bottom)
    depth = r.ue() + 8
    fmt = VideoFormat(HEVC, HEVC_PROFILES.get(profile_idc, f"profile {profile_idc}"),
                      _hevc_level(level_idc, tier), width, height, None, depth,
                      _CHROMA.get(chroma, "?"))
    try:
        fmt.fps = _hevc_sps_fps(r, sub)
    except BitstreamError:
        pass                                            # size etc. are still right
    return fmt


def _hevc_sps_fps(r: BitReader, sub: int) -> Optional[float]:
    r.ue()                                              # bit_depth_chroma_minus8
    poc_lsb_bits = r.ue() + 4
    ordering_all = r.flag()
    for _ in range(0 if ordering_all else sub, sub + 1):
        r.ue()
        r.ue()
        r.ue()
    for _ in range(6):                                  # coding / transform block sizes, depths
        r.ue()
    if r.flag() and r.flag():                           # scaling_list_enabled, data present
        _hevc_scaling_list_data(r)
    r.skip(2)                                           # amp, sample_adaptive_offset
    if r.flag():                                        # pcm_enabled
        r.skip(8)
        r.ue()
        r.ue()
        r.skip(1)
    _hevc_st_ref_pic_sets(r, r.ue())
    if r.flag():                                        # long_term_ref_pics_present
        for _ in range(r.ue()):
            r.skip(poc_lsb_bits + 1)
    r.skip(2)                                           # temporal_mvp, strong_intra_smoothing
    if r.flag():                                        # vui_parameters_present
        return _hevc_vui_fps(r)
    return None


def parse_hevc_vps(nal: bytes) -> Optional[float]:
    """The frame rate from the VPS timing info, or None if it has none."""
    r = BitReader(unescape(nal[2:]))
    r.skip(4 + 1 + 1 + 6)                               # id, base layer flags, max_layers
    sub = r.u(3)
    r.skip(1 + 16)                                      # temporal_id_nesting, reserved 0xffff
    _hevc_profile_tier_level(r, sub)
    ordering_all = r.flag()
    for _ in range(0 if ordering_all else sub, sub + 1):
        r.ue()
        r.ue()
        r.ue()
    max_layer_id = r.u(6)
    for _ in range(r.ue()):                             # num_layer_sets_minus1
        r.skip(max_layer_id + 1)
    if r.flag():                                        # vps_timing_info_present
        tick, scale = r.u(32), r.u(32)
        if tick:
            return round(scale / tick, 3)
    return None


# --------------------------------------------------------------------------- #
# access units
# --------------------------------------------------------------------------- #
@dataclass
class AccessUnit:
    data: bytes                       # Annex-B, start codes included
    key: bool                         # a decoder can start here (IDR / IRAP)
    types: Tuple[int, ...]


def _first_slice_of_picture(codec: str, nal: bytes) -> bool:
    if codec == HEVC:
        return len(nal) > 2 and bool(nal[2] & 0x80)     # first_slice_segment_in_pic_flag
    try:
        return BitReader(unescape(nal[1:8])).ue() == 0  # first_mb_in_slice == 0
    except BitstreamError:
        return True


def _is_vcl(codec: str, t: int) -> bool:
    return t in (_HEVC_VCL if codec == HEVC else _H264_VCL)


def _is_key(codec: str, t: int) -> bool:
    return t in _HEVC_IRAP if codec == HEVC else t == H264_IDR


class AccessUnitSplitter:
    """Groups a byte stream's NAL units into access units (one picture each).

    A new access unit begins at a parameter set, SEI or delimiter that follows
    a picture, or at a slice that starts a new picture (H.264 spec 7.4.1.2.3,
    HEVC 7.4.2.4.4). Works with or without access-unit delimiters.
    """

    MAX_BUFFER = 8 << 20                                # a single NAL larger than this is garbage

    def __init__(self, codec: str):
        if codec not in (H264, HEVC):
            raise ValueError(f"unknown codec {codec!r}")
        self.codec = codec
        self._buf = bytearray()
        self._au: List[Tuple[int, bytes]] = []          # (type, nal with start code)
        self._has_vcl = False

    def feed(self, data: bytes) -> List[AccessUnit]:
        self._buf.extend(data)
        out: List[AccessUnit] = []
        # Only NALs followed by another start code are complete.
        starts = []
        i = 0
        while True:
            j = self._buf.find(b"\x00\x00\x01", i)
            if j < 0:
                break
            starts.append(j)
            i = j + 3
        if len(starts) < 2:
            if len(self._buf) > self.MAX_BUFFER:
                del self._buf[:-4]
            return out
        for a, b in zip(starts, starts[1:]):
            self._nal(bytes(self._buf[a + 3:b]).rstrip(b"\x00"), out)
        del self._buf[:starts[-1]]
        return out

    def flush(self) -> List[AccessUnit]:
        out: List[AccessUnit] = []
        j = self._buf.find(b"\x00\x00\x01")
        if j >= 0:
            self._nal(bytes(self._buf[j + 3:]), out)
        self._buf = bytearray()
        self._emit(out)
        return out

    def _nal(self, nal: bytes, out: List[AccessUnit]) -> None:
        if not nal or nal[0] & 0x80:
            return
        t = nal_type(self.codec, nal)
        vcl = _is_vcl(self.codec, t)
        prefix = t in (_HEVC_AU_PREFIX if self.codec == HEVC else _H264_AU_PREFIX)
        if self._has_vcl and (prefix or (vcl and _first_slice_of_picture(self.codec, nal))):
            self._emit(out)
        self._au.append((t, b"\x00\x00\x00\x01" + nal))
        self._has_vcl = self._has_vcl or vcl

    def _emit(self, out: List[AccessUnit]) -> None:
        if not self._au:
            return
        types = tuple(t for t, _ in self._au)
        if self._has_vcl:
            out.append(AccessUnit(b"".join(n for _, n in self._au),
                                  any(_is_key(self.codec, t) for t in types), types))
        self._au, self._has_vcl = [], False


# --------------------------------------------------------------------------- #
# whole-stream report
# --------------------------------------------------------------------------- #
@dataclass
class StreamReport:
    codec: Optional[str]
    format: Optional[VideoFormat] = None
    bytes: int = 0
    pictures: int = 0
    keyframes: int = 0
    first_key: Optional[int] = None                     # picture index of the first key frame
    gop: Optional[float] = None                         # pictures between key frames (average)
    max_picture: int = 0                                # largest picture, bytes
    mean_picture: float = 0.0
    nal_counts: Dict[str, int] = field(default_factory=dict)
    fps_used: Optional[float] = None
    mbit: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["format"] = self.format.as_dict() if self.format else None
        return d


def analyze(data: bytes, codec: Optional[str] = None, fps: Optional[float] = None) -> StreamReport:
    """Report on an Annex-B stream. ``fps`` overrides the stream's own timing
    (raw streams often carry none); bitrate needs one or the other."""
    codec = codec or detect_codec(data)
    rep = StreamReport(codec, bytes=len(data))
    if codec is None:
        rep.notes.append("no H.264 or HEVC parameter sets found (not an Annex-B stream?)")
        return rep
    names = NAL_NAMES[codec]
    vps_fps = None
    for _, nal in iter_nals(data):
        if nal[0] & 0x80:
            continue
        t = nal_type(codec, nal)
        key = names.get(t, f"type {t}")
        rep.nal_counts[key] = rep.nal_counts.get(key, 0) + 1
        try:
            if codec == H264 and t == H264_SPS and rep.format is None:
                rep.format = parse_h264_sps(nal)
            elif codec == HEVC and t == HEVC_SPS and rep.format is None:
                rep.format = parse_hevc_sps(nal)
            elif codec == HEVC and t == HEVC_VPS and vps_fps is None:
                vps_fps = parse_hevc_vps(nal)
        except BitstreamError as exc:
            rep.notes.append(f"could not read the {key}: {exc}")
    if rep.format and rep.format.fps is None and vps_fps:
        rep.format.fps = vps_fps
    sp = AccessUnitSplitter(codec)
    aus = sp.feed(data) + sp.flush()
    keys = [i for i, au in enumerate(aus) if au.key]
    sizes = [len(au.data) for au in aus]
    rep.pictures, rep.keyframes = len(aus), len(keys)
    rep.first_key = keys[0] if keys else None
    if len(keys) > 1:
        rep.gop = round((keys[-1] - keys[0]) / (len(keys) - 1), 2)
    if sizes:
        rep.max_picture, rep.mean_picture = max(sizes), round(sum(sizes) / len(sizes), 1)
    rep.fps_used = fps or (rep.format.fps if rep.format else None)
    if rep.fps_used and rep.pictures:
        rep.mbit = round(sum(sizes) * 8 * rep.fps_used / rep.pictures / 1e6, 2)
    elif rep.pictures:
        rep.notes.append("the stream carries no frame rate: pass --fps for a bitrate")
    if rep.first_key is None and rep.pictures:
        rep.notes.append("no key frame: a decoder cannot start on this stream")
    elif rep.first_key:
        rep.notes.append(f"{rep.first_key} picture(s) before the first key frame cannot be decoded")
    return rep

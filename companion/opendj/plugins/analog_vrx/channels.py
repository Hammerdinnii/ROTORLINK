"""Canonical 48-channel 5.8 GHz analog FPV frequency table (Raceband, Fatshark, Boscam, Lowband)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class AnalogBand:
    code: str
    name: str
    frequencies_mhz: Tuple[int, ...]


BAND_ORDER: Tuple[str, ...] = ("R", "F", "A", "B", "E", "L")

BANDS: Dict[str, AnalogBand] = {
    "R": AnalogBand("R", "Raceband", (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917)),
    "F": AnalogBand("F", "Fatshark", (5740, 5760, 5780, 5800, 5820, 5840, 5860, 5880)),
    "A": AnalogBand("A", "Boscam A", (5865, 5845, 5825, 5805, 5785, 5765, 5745, 5725)),
    "B": AnalogBand("B", "Boscam B", (5733, 5752, 5771, 5790, 5809, 5828, 5847, 5866)),
    "E": AnalogBand("E", "Boscam E", (5705, 5685, 5665, 5645, 5885, 5905, 5925, 5945)),
    "L": AnalogBand("L", "Lowband", (5362, 5399, 5436, 5473, 5510, 5547, 5584, 5621)),
}


def channel_mhz(band: str, channel: int) -> int:
    """Return center frequency in MHz for ``(band, channel)`` (1-indexed channel 1..8)."""
    b = BANDS.get((band or "").strip().upper())
    if b is None or not (1 <= int(channel) <= 8):
        raise ValueError(f"Unknown analog FPV channel: {band}{channel}")
    return b.frequencies_mhz[int(channel) - 1]


def nearest_channel(freq_mhz: int) -> Tuple[str, int, int]:
    """Return ``(band_code, channel_1based, exact_mhz)`` closest to ``freq_mhz``."""
    best: Optional[Tuple[int, int, str, int, int]] = None
    for rank, code in enumerate(BAND_ORDER):
        b = BANDS[code]
        for idx, mhz in enumerate(b.frequencies_mhz, start=1):
            cand = (abs(mhz - int(freq_mhz)), rank, code, idx, mhz)
            if best is None or cand < best:
                best = cand
    assert best is not None
    _, _, code, ch, mhz = best
    return code, ch, mhz


def parse_tune_spec(spec: str) -> Tuple[str, int, int]:
    """Parse ``'R1'``, ``'f4'``, or a frequency ``'5800'`` -> ``(band, channel, mhz)``."""
    s = (spec or "").strip().upper()
    if len(s) == 2 and s[0] in BANDS and s[1].isdigit():
        ch = int(s[1])
        if 1 <= ch <= 8:
            return s[0], ch, channel_mhz(s[0], ch)
    if s.endswith("MHZ"):
        s = s[:-3].strip()
    if s.isdigit():
        mhz = int(s)
        if 5300 <= mhz <= 6000:
            code, ch, exact = nearest_channel(mhz)
            if abs(exact - mhz) <= 20:
                return code, ch, exact
    raise ValueError(
        f"Invalid channel or frequency '{spec}'. Use e.g. R1..R8, F1..F8, A1..A8, B1..B8, E1..E8, "
        "L1..L8, or a 5.8 GHz frequency like 5800."
    )


def all_channels() -> List[Dict[str, object]]:
    out: List[Dict[str, object]] = []
    for code in BAND_ORDER:
        b = BANDS[code]
        for ch, mhz in enumerate(b.frequencies_mhz, start=1):
            out.append({"id": f"{code}{ch}", "band": code, "band_name": b.name,
                        "channel": ch, "freq_mhz": mhz})
    return out

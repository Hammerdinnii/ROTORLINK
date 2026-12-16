"""Pilot profiles: named sets of stream and OSD settings, switched in one step.

A profile holds a subset of :class:`~opendj.core.config.StreamDefaults`
(fps, bitrate, key-frame period, head-tracking port) and of
:class:`~opendj.core.config.OsdPrefs` (font, theme, accent, opacity, text size,
side, readouts). Applying one copies those values into the config, through the
same type and range checks as ``config.json``, and reports which stream
settings changed: those take effect when the stream next starts.

Built-in profiles cannot be deleted or edited. A pilot's own profiles live in
``<data>/profiles.json``; deleting the file removes them all.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

from .config import Config, _merge, write_json_atomic

STREAM_KEYS = ("fps", "mbit", "keyframe_s", "opentrack_port")
OSD_KEYS = ("font", "theme", "accent", "opacity", "text_px", "menu_side", "readouts")
MAX_PROFILES = 32


@dataclass
class PilotProfile:
    id: str
    name: str
    stream: Dict = field(default_factory=dict)
    osd: Dict = field(default_factory=dict)
    builtin: bool = False

    def summary(self) -> str:
        s = self.stream
        parts = []
        if "fps" in s:
            parts.append(f"{s['fps']} fps")
        if "mbit" in s:
            parts.append(f"{s['mbit']:g} Mbit")
        if self.osd.get("theme"):
            parts.append(self.osd["theme"])
        return " · ".join(parts)


#: Parameter sets, described by what they are: none is claimed faster than another.
BUILTIN: Tuple[PilotProfile, ...] = (
    PilotProfile("default", "Default", {"fps": 100, "mbit": 40.0, "keyframe_s": 3}, builtin=True),
    PilotProfile("high-bitrate", "High bitrate", {"fps": 100, "mbit": 60.0, "keyframe_s": 3}, builtin=True),
    PilotProfile("light", "Light (60 fps)", {"fps": 60, "mbit": 20.0, "keyframe_s": 3}, builtin=True),
)


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32]
    return s or "profile"


class ProfileStore:
    def __init__(self, path):
        self.path = Path(path)

    # -- persistence --------------------------------------------------------
    def _user(self) -> List[PilotProfile]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        builtin_ids = {p.id for p in BUILTIN}
        for r in raw.get("profiles", []) if isinstance(raw, dict) else []:
            if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r["id"] in builtin_ids:
                continue
            stream = {k: v for k, v in (r.get("stream") or {}).items() if k in STREAM_KEYS}
            osd = {k: v for k, v in (r.get("osd") or {}).items() if k in OSD_KEYS}
            out.append(PilotProfile(id=r["id"], name=str(r.get("name") or r["id"])[:40],
                                    stream=stream, osd=osd))
        return out[:MAX_PROFILES]

    def _save(self, profiles: List[PilotProfile]) -> None:
        write_json_atomic(self.path, {"profiles": [
            {k: v for k, v in asdict(p).items() if k != "builtin"} for p in profiles]})

    # -- queries ------------------------------------------------------------
    def list(self) -> List[PilotProfile]:
        return list(BUILTIN) + self._user()

    def get(self, profile_id: str) -> PilotProfile:
        for p in self.list():
            if p.id == profile_id:
                return p
        raise KeyError(profile_id)

    # -- changes ------------------------------------------------------------
    def save_current(self, config: Config, name: str = "") -> PilotProfile:
        """Store the current settings as a new profile (named ``Profile N`` if no name)."""
        user = self._user()
        if len(user) >= MAX_PROFILES:
            raise ValueError(f"at most {MAX_PROFILES} profiles can be saved")
        taken = {p.id for p in self.list()}
        name = (name or "").strip()[:40] or f"Profile {len(user) + 1}"
        base = _slug(name)
        pid, n = base, 2
        while pid in taken:
            pid, n = f"{base}-{n}", n + 1
        prof = PilotProfile(pid, name,
                            stream={k: getattr(config.stream, k) for k in STREAM_KEYS},
                            osd={k: getattr(config.osd, k) for k in OSD_KEYS})
        self._save(user + [prof])
        return prof

    def delete(self, profile_id: str) -> None:
        if any(p.id == profile_id for p in BUILTIN):
            raise ValueError("built-in profiles cannot be deleted")
        self._save([p for p in self._user() if p.id != profile_id])

    def apply(self, profile_id: str, config: Config) -> List[str]:
        """Copy the profile into ``config`` (the caller saves it). Returns the
        stream settings that changed (they apply from the next stream start)."""
        prof = self.get(profile_id)
        before = {k: getattr(config.stream, k) for k in STREAM_KEYS}
        _merge(config.stream, prof.stream)
        _merge(config.osd, prof.osd)
        config.profile = prof.id
        return [k for k in STREAM_KEYS if getattr(config.stream, k) != before[k]]

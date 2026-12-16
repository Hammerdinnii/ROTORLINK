"""Native Video Output — research track (not shipped).

Goal: give the PC the goggles' own, already-encoded live-view picture instead of
nothing (Sim Display goes the other way: PC to goggles). OPENDJ is honest that
no goggles-side path exists yet, so this plugin cannot be installed. What does
exist, and works today without hardware, is everything on the PC side
(:mod:`opendj.media.native`, ``opendj native ...``):

- ``native analyze``: codec, size, frame rate, key frames and bitrate of a raw
  H.264/HEVC stream or an MP4/MOV file (e.g. a DVR recording);
- ``native receive``: take a raw H.264/HEVC feed from a TCP port, record it
  without re-encoding and relay it (e.g. into the PiP);
- ``native tap`` / ``native selftest``: a local stand-in for a goggles-side tap;
- ``opendj survey``: a read-only look at what the goggles expose.

The three candidate paths (stock USB live view at ~6–7 Mbit/s 1080p30 as the
third-eye project observed it; a tap at the decoder's input; reading the DVR
while it records) and the rules for each are in docs/legacy/NATIVE_VIDEO.md.
"""
from __future__ import annotations

from ..base import PluginInfo, ScaffoldPlugin


class NativeVideoPlugin(ScaffoldPlugin):
    info = PluginInfo(
        id="native_video",
        name="Native Video Output",
        summary="The goggles' own live-view feed on the PC over USB-C (research track).",
        order=4,
        maturity="research",
    )
    reason = ("Research track: no goggles-side path is demonstrated yet. The PC side works "
              "today without hardware (opendj native analyze|receive|selftest, opendj survey). "
              "See docs/legacy/NATIVE_VIDEO.md.")

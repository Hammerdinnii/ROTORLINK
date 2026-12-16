"""PC-side media: capture, H.264 encode, Eyepiece protocol, streaming, head tracking.

This is the "transmitter": it grabs the PC screen (or a test source), encodes it
with settings the goggles' hardware decoder accepts, frames the Annex-B stream
into the Eyepiece (EP) wire protocol, and sends it over a TCP socket that adb
forwards to the goggles. Head-pose that comes back is forwarded to opentrack so
a simulator can use it.

Ported from Shramko Goggles Link ``eyepiece-pc/`` (AGPL-3.0); the EP protocol is
grounded in natartos / Eyepiece (zuim, AGPL-3.0).
"""

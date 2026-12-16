"""The ROTORLINK Companion (package ``opendj``): the desktop side of ROTORLINK.

It streams a PC window into DJI Goggles 3 over USB with head tracking (Sim Display, to
the goggles' PC Display mod), serves the ROTORLINK web app that installs the platform and
its mods, and drives ``rld`` on the goggles (status, start, stop, start at power-on).
Built on, and crediting, Shramko Goggles Link and the natartos / Eyepiece projects
(see ../../NOTICE).

AGPL-3.0-or-later.

Layout
------
- ``opendj.core``    : event bus, typed errors, logging, config (no device I/O).
- ``opendj.device``  : goggles detection, DUML service mode, adb, SELinux, firmware.
- ``opendj.platform``: the ROTORLINK platform on the goggles (rld), the web app server,
  the 0.4 leftovers.
- ``opendj.media``   : capture, H.264 encode, Eyepiece protocol, streamer, head tracking.
- ``opendj.plugins`` : the modular plugin system and the feature plugins.
- ``opendj.gui``     : the PySide6 Companion.
- ``opendj.dashboard``: the local web dashboard.
"""
from .version import __version__

__all__ = ["__version__"]

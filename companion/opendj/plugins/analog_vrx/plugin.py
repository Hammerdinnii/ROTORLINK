"""Analog VRX: analog 5.8 GHz FPV video in the goggles.

The goggles side is the ``analog`` mod of the ROTORLINK platform: the goggles' own radio
receives analog video, ANALOG is one more aircraft in DJI's Select Aircraft menu, and the
channel list, band search and reception HUD are on the goggles. The ROTORLINK app installs
and removes it; its settings are on the app's Mods page or ``rotorlink config analog``.

The Companion keeps the PC-side channel table (``rotorlink analog channels``).
"""
from __future__ import annotations

from typing import List

from ...osd.menu import Info, Item
from ..base import PluginInfo
from ..context import PluginContext
from ..platform_mod import PlatformModPlugin

MOD_ID = "analog"


class AnalogVrxPlugin(PlatformModPlugin):
    info = PluginInfo(
        id="analog_vrx",
        name="Analog VRX",
        summary="Analog 5.8 GHz FPV video received by the goggles' own radio, with channel list, "
                "band search and a reception HUD. The goggles side is the analog mod, installed "
                "with the ROTORLINK app.",
        order=5,
        maturity="prototype",
    )
    mod_id = MOD_ID

    def menu_items(self, ctx: PluginContext) -> List[Item]:
        return [Info("Settings", value="in the ROTORLINK app",
                     hint="Or on the PC: rotorlink config analog key=value")]

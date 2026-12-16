"""DJI Base UI: design colours and a font for DJI's own goggles UI, and preview them.

The 0.4 Companion applied the theme with a hook in DJI's UI process. The ROTORLINK
platform has no mod for that yet, so this plugin is the PC-side studio only: presets,
custom colours, validated .ttf/.otf fonts (7 SFNT gates) and a preview that keeps
red/amber warnings and transparent video untouched. Nothing is sent to the goggles, and
install says so.
"""
from __future__ import annotations

from typing import List

from ...core.errors import OpendjError
from ...core.events import ProgressReporter
from ...dji_ui.fonts import STOCK_DJI_FONT
from ...dji_ui.presets import DJI_PRESETS, preset_for
from ...osd.menu import Action, Choice, Item, Number, Toggle
from ..base import Plugin, PluginInfo, PluginStatus
from ..context import PluginContext

NO_MOD = "No ROTORLINK mod applies DJI UI colours and fonts yet"


class DjiUiThemePlugin(Plugin):
    info = PluginInfo(
        id="dji_ui_theme",
        name="DJI Base UI",
        summary="Design colours and a TrueType/OpenType font for DJI's own goggles UI and preview "
                "them on this PC (warning-safe, camera video untouched).",
        order=7,
        maturity="prototype",
        pc_only=True,
    )
    install_steps = 0
    uninstall_steps = 1
    autostart = False

    def status(self, ctx: PluginContext) -> PluginStatus:
        d = ctx.config.dji_ui
        preset = preset_for(d.preset)
        finfo = ctx.dji_fonts.resolve(d.font)
        warn_note = "warnings kept" if d.preserve_warnings else "full monochrome"
        return PluginStatus(
            installed=False, running=False, available=True,
            detail=f"preview on this PC ({preset.name} · font: {finfo.name} · {warn_note}); "
                   f"{NO_MOD[0].lower()}{NO_MOD[1:]}",
            data={
                "preset": preset.id, "preset_name": preset.name, "font": finfo.id,
                "font_name": finfo.name, "preserve_warnings": bool(d.preserve_warnings),
                "tint_strength": int(d.tint_strength), "enabled": bool(d.enabled),
                "installable": False,
            },
        )

    def install(self, ctx: PluginContext, progress: ProgressReporter) -> None:
        raise OpendjError(f"{NO_MOD}, so the theme cannot go on the goggles.",
                          hint="Customize… (or 'rotorlink dji-ui preview') still designs and previews "
                               "it on this PC; nothing is sent to the goggles.")

    def uninstall(self, ctx: PluginContext, progress: ProgressReporter,
                  allow_unverified_firmware: bool = False) -> None:
        progress.step("Nothing of the DJI Base UI theme is on the goggles")

    def menu_items(self, ctx: PluginContext) -> List[Item]:
        d = lambda: ctx.config.dji_ui  # noqa: E731
        preset_opts = [(p.id, p.name) for p in DJI_PRESETS.values()]
        font_opts = [(f.id, f.name) for f in ctx.dji_fonts.list()]

        def reset_stock():
            ctx.update_dji_ui(
                enabled=True,
                preset="stock",
                font=STOCK_DJI_FONT,
                preserve_warnings=True,
                tint_strength=75,
            )
            return "✓ Stock DJI UI restored"

        return [
            Toggle(
                "Theme active",
                get=lambda: d().enabled,
                set=lambda v: ctx.update_dji_ui(enabled=bool(v)),
                hint="Use the theme in the preview",
            ),
            Choice(
                "Color preset",
                options=preset_opts,
                get=lambda: d().preset,
                set=lambda v: ctx.update_dji_ui(preset=v),
            ),
            Choice(
                "Base UI font",
                options=font_opts,
                get=lambda: d().font,
                set=lambda v: ctx.update_dji_ui(font=v),
                hint="A 7-gate validated .ttf/.otf",
            ),
            Toggle(
                "Keep red/amber warnings",
                get=lambda: d().preserve_warnings,
                set=lambda v: ctx.update_dji_ui(preserve_warnings=bool(v)),
                hint="Keep low-battery & weak-link flight alerts in their original red/amber colors",
            ),
            Number(
                "Panel tint",
                get=lambda: d().tint_strength,
                set=lambda v: ctx.update_dji_ui(tint_strength=int(v)),
                lo=0,
                hi=100,
                step=5,
                fmt="{}%",
            ),
            Action(
                "Reset to Stock DJI",
                confirm="Revert Base DJI UI colors & font to factory stock? OK again",
                run=reset_stock,
            ),
        ]

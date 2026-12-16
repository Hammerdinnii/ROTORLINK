"""What the on-goggles menu contains, built fresh from current state.

::

    ROTORLINK
    ├ <Installed Plugin 1> ›   dedicated folder for each installed plugin only
    ├ <Installed Plugin 2> ›   (Sim Display, OSD / Font Engine, Analog VRX, custom, …)
    ├ System ›                 Profile, Look, Stream, About
    └ Close menu

Only installed plugins appear on the home screen so the menu stays compact and
uncluttered over the flight view. Installing and removing plugins stays in the
Companion behind its confirmations.
"""
from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, Callable, List, Optional

from ...core.config import OsdPrefs
from ...media.streamer import MBIT_MAX, MBIT_MIN
from ...osd.fonts import STOCK_ID
from ...osd.menu import CLOSE, Action, Choice, Info, Item, Menu, Number, Submenu
from ...osd.theme import ACCENTS, SIDES, TEXT_SIZES, THEMES

if TYPE_CHECKING:
    from ..base import Plugin
    from ..context import PluginContext

FPS_CHOICES = (60, 72, 90, 100, 120)
LOOK_KEYS = ("theme", "accent", "opacity", "text_px", "menu_side", "menu_width")
SELF_ID = "osd_menu"


def folder_summary(ctx: "PluginContext", plugin: "Plugin") -> str:
    """Short glanceable right-hand value shown on each installed plugin folder."""
    if plugin.id == "osd_font":
        font, _ = ctx.fonts.resolve(ctx.osd_prefs().font)
        return font.name
    if plugin.id == "dji_ui_theme":
        from ...dji_ui.presets import preset_for

        d = ctx.config.dji_ui
        return preset_for(d.preset).name if d.enabled else "Stock (Off)"
    if plugin.id == "sim_display":
        try:
            if plugin.is_running():
                return "streaming"
        except Exception:  # noqa: BLE001
            pass
        return f"{ctx.config.stream.fps} fps"
    return plugin_state(ctx, plugin)


def build_root(ctx: "PluginContext") -> Menu:
    reg = ctx.registry
    items: List[Item] = []
    for p in (reg.all() if reg else []):
        if p.id == SELF_ID:
            continue
        ok, _ = p.available()
        if not ok or not ctx.is_recorded_installed(p.id):
            continue
        items.append(
            Submenu(
                p.info.name,
                value=(lambda p=p: folder_summary(ctx, p)),
                hint=p.info.summary,
                build=(lambda p=p: plugin_page(ctx, p)),
            )
        )
    items.append(
        Submenu(
            "System",
            value=lambda: THEMES.get(ctx.config.osd.theme, THEMES["midnight"]).name,
            hint="Profiles, menu look, stream & headset info",
            build=lambda: system_menu(ctx),
        )
    )
    items.append(
        Action("Close menu", hint="Or press BACK. Open again: double-press BACK",
               run=lambda: CLOSE)
    )
    return Menu("ROTORLINK", items)


def system_menu(ctx: "PluginContext") -> Menu:
    return Menu("System", [
        Submenu("Profile", value=lambda: _profile_name(ctx), hint="Switch pilot profile",
                build=lambda: profiles_menu(ctx)),
        Submenu("Look", hint="Colours, size, side and font of this menu",
                build=lambda: look_menu(ctx)),
        Submenu("Stream", hint="Frame rate, bitrate; restart to apply",
                build=lambda: stream_menu(ctx)),
        Submenu("About", build=lambda: about_menu(ctx)),
    ])


# --------------------------------------------------------------------------- #
# Plugins
# --------------------------------------------------------------------------- #
def plugin_state(ctx: "PluginContext", plugin: "Plugin") -> str:
    """A cheap one-word state: no device access (the menu redraws on every key)."""
    ok, _ = plugin.available()
    if not ok:
        return "n/a"
    if not ctx.is_recorded_installed(plugin.id):
        return "not installed"
    try:
        return "running" if plugin.is_running() else "installed"
    except Exception:  # noqa: BLE001
        return "?"


def plugins_menu(ctx: "PluginContext") -> Menu:
    reg = ctx.registry
    items: List[Item] = []
    for p in (reg.all() if reg else []):
        items.append(Submenu(p.info.name, value=(lambda p=p: plugin_state(ctx, p)),
                             hint=p.info.summary, build=(lambda p=p: plugin_page(ctx, p))))
    if not items:
        items.append(Info("No plugins", enabled=False))
    return Menu("Plugins", items)


def plugin_page(ctx: "PluginContext", plugin: "Plugin") -> Menu:
    items: List[Item] = [Info("State", value=lambda: plugin_state(ctx, plugin)),
                         Info("Maturity", value=plugin.info.maturity)]
    if getattr(plugin, "origin", "built-in") != "built-in":
        by = plugin.info.author or "unknown"
        items.append(Info("By", value=by[:16], hint=f"Third-party plugin {plugin.info.version}".strip()))
    ok, reason = plugin.available()
    if not ok:
        items.append(Info("Not available", hint=reason))
    elif not ctx.is_recorded_installed(plugin.id):
        items.append(Info("Install it in the Companion",
                          hint="The menu never installs or removes anything"))
    elif ctx.registry is not None:
        items += ctx.registry.menu_items(plugin.id)
        if plugin.id == "sim_display":
            items.append(
                Submenu(
                    "Stream",
                    value=lambda: f"{ctx.config.stream.fps} fps · {ctx.config.stream.mbit:g} Mb",
                    hint="Frame rate, bitrate & key frames",
                    build=lambda: stream_menu(ctx),
                )
            )
    return Menu(plugin.info.name, items)


# --------------------------------------------------------------------------- #
# Profiles
# --------------------------------------------------------------------------- #
def _profile_name(ctx: "PluginContext") -> str:
    try:
        return ctx.profiles.get(ctx.config.profile).name
    except KeyError:
        return "custom"


def _stream_running(ctx: "PluginContext") -> bool:
    reg = ctx.registry
    if reg is None:
        return False
    try:
        return reg.get("sim_display").is_running()
    except Exception:  # noqa: BLE001
        return False


def _restart_note(ctx: "PluginContext", changed) -> Optional[str]:
    """Push the settings a running stream can take now (bitrate, key frame);
    say so when the rest need a restart."""
    if not changed:
        return None
    return ctx.stream_changed(changed)


def profiles_menu(ctx: "PluginContext") -> Menu:
    items: List[Item] = []
    for prof in ctx.profiles.list():
        def apply(pid=prof.id, name=prof.name):
            changed = ctx.apply_profile(pid)
            return _restart_note(ctx, changed) or f"✓ {name}"
        items.append(Action(prof.name, hint=prof.summary() or "PC settings",
                            value=(lambda pid=prof.id: "✓" if ctx.config.profile == pid else ""),
                            run=apply))

    def save():
        return f"✓ saved as {ctx.save_profile().name}"
    items.append(Action("Save current as new", hint="Stores stream + look settings", run=save))
    return Menu("Profile", items)


# --------------------------------------------------------------------------- #
# Look
# --------------------------------------------------------------------------- #
def _osd_setter(ctx: "PluginContext", key: str) -> Callable[[object], Optional[str]]:
    def set_(value):
        ctx.update_osd(**{key: value})
        return None
    return set_


def font_item(ctx: "PluginContext") -> Item:
    """The font picker (also on the OSD / Font Engine page)."""
    if not ctx.is_recorded_installed("osd_font"):
        return Info("Font", value="Stock",
                    hint="Install OSD / Font Engine in the Companion for font packs")
    options = [(STOCK_ID, "Stock")] + [(i.id, i.name) for i in ctx.fonts.list()
                                       if i.ok and not i.builtin]
    return Choice("Font", options=options, get=lambda: ctx.config.osd.font,
                  set=_osd_setter(ctx, "font"), hint="Font packs are managed in the Companion")


def look_menu(ctx: "PluginContext") -> Menu:
    o = lambda: ctx.config.osd                                       # noqa: E731
    sizes = [(px, f"{label}  {px}px") for label, px in TEXT_SIZES.items()]

    def reset():
        defaults = OsdPrefs()
        ctx.update_osd(**{f.name: getattr(defaults, f.name) for f in fields(defaults)
                          if f.name in LOOK_KEYS})
        return "✓ look reset"

    return Menu("Look", [
        Choice("Theme", options=[(t.id, t.name) for t in THEMES.values()],
               get=lambda: o().theme, set=_osd_setter(ctx, "theme")),
        Choice("Accent", options=[("", "Theme")] + [(k, v[0]) for k, v in ACCENTS.items()],
               get=lambda: o().accent, set=_osd_setter(ctx, "accent")),
        Choice("Text size", options=sizes, get=lambda: o().text_px, set=_osd_setter(ctx, "text_px")),
        Number("Opacity", get=lambda: o().opacity, set=_osd_setter(ctx, "opacity"),
               lo=40, hi=100, step=5, fmt="{}%"),
        Choice("Side", options=[(s, s.capitalize()) for s in SIDES],
               get=lambda: o().menu_side, set=_osd_setter(ctx, "menu_side")),
        Number("Width", get=lambda: o().menu_width, set=_osd_setter(ctx, "menu_width"),
               lo=400, hi=800, step=40, fmt="{} px"),
        font_item(ctx),
        Action("Reset look", confirm="Reset theme, size and side? OK again", run=reset),
    ])


# --------------------------------------------------------------------------- #
# Stream
# --------------------------------------------------------------------------- #
def stream_menu(ctx: "PluginContext") -> Menu:
    s = lambda: ctx.config.stream                                    # noqa: E731

    def setter(key):
        def set_(value):
            return ctx.apply_stream(**{key: value})
        return set_

    def restart():
        reg = ctx.registry
        reg.stop("sim_display")
        reg.start("sim_display")
        return "✓ stream restarted"

    fps_opts = [(f, f"{f} fps") for f in FPS_CHOICES]
    return Menu("Stream", [
        Choice("Frame rate", options=fps_opts, get=lambda: s().fps, set=setter("fps")),
        Number("Bitrate", get=lambda: s().mbit, set=setter("mbit"), lo=int(MBIT_MIN),
               hi=int(MBIT_MAX), step=5, fmt="{:g} Mbit", hint="Applies live"),
        Number("Key frame", get=lambda: s().keyframe_s, set=setter("keyframe_s"), lo=1, hi=10,
               step=1, fmt="every {} s", hint="Applies live"),
        Info("Head-track port", value=lambda: str(s().opentrack_port) if s().opentrack_port else "off",
             hint="Change it in the Companion"),
        Action("Restart stream", enabled=lambda: _stream_running(ctx),
               confirm="Picture drops for a few seconds. OK again", run=restart,
               hint="Needed for a new frame rate"),
    ])


# --------------------------------------------------------------------------- #
# About
# --------------------------------------------------------------------------- #
def about_menu(ctx: "PluginContext") -> Menu:
    from ...version import __version__

    try:
        st = ctx.detect(max_age=10.0)          # a cached snapshot is fine here
        goggles = st.model_name or ("connected" if st.present else "not connected")
        firmware = st.firmware_version or "unknown"
    except Exception:  # noqa: BLE001
        goggles, firmware = "unknown", "unknown"
    font, _ = ctx.fonts.resolve(ctx.osd_prefs().font)
    keymap = ctx.keymaps.load()
    return Menu("About", [
        Info("OPENDJ", value=__version__),
        Info("Goggles", value=goggles),
        Info("Firmware", value=firmware),
        Info("Font", value=font.name),
        Info("Buttons", value="learned" if keymap.learned else "default codes",
             hint="Learn them: opendj buttons --learn"),
        Info("Open menu", value="BACK twice",
             hint="With no PC: BACK twice, or More > ROTORLINK Menu"),
    ])

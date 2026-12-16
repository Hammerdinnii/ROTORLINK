# On‑goggles menu and font engine

With these two plugins, the pilot can change ROTORLINK without taking the goggles off:

- **On‑goggles Menu** (`osd_menu`). The pilot double‑presses **Back** and a
  panel opens on the right of the view. Two menus answer that gesture:
  - **On the goggles alone.** The goggles draw their own menu over DJI's live
    view, with the USB cable unplugged. It also sits in DJI's **More** menu as
    **ROTORLINK Menu**. It holds what the goggles can do by themselves: menu
    look, OSD font, the analog receiver, picture‑in‑picture, the input shield.
    See [§0](#0-the-menu-with-no-pc-attached).
  - **With the PC.** While Sim Display streams the PC desktop, the PC draws a
    panel into that picture. It holds what needs the PC: plugins, pilot
    profiles and stream settings. Sections 1–3 describe it.
- **OSD / Font Engine** (`osd_font`). It draws all of that text, and an optional
  readout box (fps, bitrate, link time…), with **PNG font packs**. A built‑in
  stock font is always there as the fallback.

With goggles connected, installing either plugin puts ROTORLINK's standalone
runtime on them (`opendj_app`, `mod_opendj.so`, the icons, and settings in
`/data/opendj`; [SAFETY.md](SAFETY.md) lists every file) and syncs fonts and
settings to it. The PC‑drawn menu and readouts add nothing more: they reach the
goggles inside the picture Sim Display already streams.

---

## 0. The menu with no PC attached

`opendj_app menu` is the goggles' own menu. It is a first‑party C program
(`goggles/src/opendj_app.c`) that draws a full frame and hands it to
ROTORLINK's compositor (`rotorlink_overlay.so`, loaded into the goggles' UI
process), which puts it on the panel over DJI's live view and keeps DJI's UI
from receiving the joystick while the menu is up.

### How it opens

| Way | What happens |
|---|---|
| **Back twice** (two short presses within 450 ms) | `opendj_app daemon`, which the Companion starts when it arms the goggles, sees the two presses and starts `opendj_app menu`. |
| **More › ROTORLINK Menu** | `mod_opendj.so` adds the entry to DJI's own More menu. Selecting it starts `opendj_app menu`. |
| From the PC | `rotorlink menu gesture on\|off` switches the gesture; the menu itself has the same switch under **System › Open with 2× Back**. |

The gesture is deliberately cautious:

- The daemon only **listens**. It never takes the buttons away from DJI's UI,
  so a single Back still does what it always did, and the first press of a
  double press still reaches DJI's UI (Back there means "go back", which is
  harmless on the live view).
- It listens only when the menu plugin is installed, the gesture is on **and**
  the compositor is alive in the goggles' UI. With no compositor nothing could
  be drawn, so nothing is opened (the reason is written once to
  `/data/local/tmp/opendj_daemon.log`).
- Presses are ignored while a full‑screen ROTORLINK picture is up (Analog VRX,
  the menu itself, Sim Display) and for 0.8 s after it closes. Leaving the menu
  with Back, Back therefore cannot open it again, and while Sim Display streams
  only the PC's menu answers.
- A press held longer than 0.8 s is not part of a double press.

The More entry appears only when `osd_menu` or `pip` is in the plugin list the
Companion last synced, so goggles with neither plugin get no extra entry.

### What it contains

```
ROTORLINK
├ Analog VRX ›          launch, 48‑channel scan, band, channel, input, antenna, waterfall, aspect
├ OSD & Fonts ›         font pack, readouts, microSD font discovery
├ DJI Base UI ›         colour preset, font, warnings, tint, reset to stock
├ Sim Display ›         information only: the stream is controlled from the PC
├ Picture-in-picture ›  show, source, corner, size, state   (PIP_AND_BITRATE.md)
├ your plugins ›        information pages for installed community plugins
├ System ›              menu theme, text size, side, stock UI shield, colour order,
│                       Open with 2× Back
└ Return to DJI UI
```

A page is listed only when its plugin is installed. Changes are saved to
`/data/opendj/config.json` at once.

**The PC stays the master copy.** The Companion writes its own settings over
that file whenever it syncs (after an install, or when a setting changes on the
PC while the goggles are connected). A change made in the goggles' menu
therefore lasts until the next sync. To keep it, make the same change on the PC.

### How long it lasts

The Companion arms the goggles for one power session: it loads the hooks into
the goggles' UI and starts the daemon, then the cable can be unplugged. The
files stay on the goggles, but **after a power cycle the session is not armed**
until the goggles are connected again and Install is run again
(`rotorlink install osd_menu`). Boot persistence (`rotorlink boot`) would arm
it at power‑on, and is refused until a firmware has been verified on hardware
([SAFETY.md](SAFETY.md)).

### What has and has not been tested

Everything above runs in CI on a PC: the real `opendj_app`, `mod_opendj.so` and
`rotorlink_overlay.so` sources are built for the host and driven with recorded
button events and a stand‑in display (`companion/tests/test_standalone_pip_menu.py`).
**None of it has run on physical goggles.** Not known until someone tries it:

- which input node carries Back on each firmware (the daemon listens for key
  code 158 on `/dev/input/event0`–`event7`; the code is derived, see §8);
- whether DJI's More menu shows the entry on every supported firmware;
- **Goggles N3:** the N3 install stages the files but does not load the
  compositor into the goggles' UI, so neither the gesture nor the More entry
  can show a menu there yet.

---

## 1. Architecture

This section and the next two describe the **PC‑drawn** menu.

### Where the pixels are drawn: on the PC

The menu is drawn on the PC into the picture that Sim Display already streams.
The goggles show that picture the way they show any Sim Display frame
(`rotorlink_sim` decodes it; `rotorlink_overlay.so` keeps DJI's UI out of the
way). The PC‑drawn menu adds nothing on the goggles.

```
 goggles' buttons ──adb shell getevent (read-only)──► device/buttons.ButtonReader
                                                               │ InputEvent
                                                               ▼
                                              osd/input.GestureDetector (double Back = open)
                                                               │ Key
 GUI buttons · dashboard · CLI ──────────────────────────────► osd/controller.MenuController
                                                               │        ▲ rebuilds the tree
                                        changes run on a worker│        │ on every key
                                        thread (registry, config)       plugins/osd_menu/tree.py
                                                               ▼
                         osd/render.MenuRenderer (font pack + theme) ──► Layer("menu")
                         osd/readouts.Readouts (OsdRenderer)         ──► Layer("osd:stats")
                                                               │
                                                               ▼
                                         osd/surface.OverlayHub (ctx.overlay)
                                          │                         │
                      gui/overlay.QtOverlaySurface         dashboard / CLI previews
                      (click-through topmost window              (ImageSurface)
                       on the captured monitor)
                                          │
                     Sim Display capture ─┴─► H.264 ─► EP ─► rotorlink_sim ─► panel
```

Why this path, and not the alternatives:

| Option | Why not (now) |
|---|---|
| Draw on the goggles | That is the [standalone menu](#0-the-menu-with-no-pc-attached). It cannot reach the PC's plugins, profiles or encoder, so the PC menu stays for those. |
| A second FFmpeg input to burn the overlay into the video | Frame sync on a second input can hold back live video, which adds latency. |
| A window on the PC desktop that the capture picks up | **Chosen.** No new encoder work, no added latency, nothing new on the goggles, and the same pixels in the GUI, dashboard and CLI previews. |

The layout follows the encoder exactly. `osd/surface.content_viewport()` repeats
the encoder's `_fit_filter` (crop for zoom, scale to fit, pad to centre). Layers
are placed inside the part of the 1920×1080 frame that the screen fills, so they
never land in the black bars. `frame_rect_to_screen()` maps them back to
monitor pixels for the overlay window, with the DPI scale taken into account.

### Code map

```
opendj/osd/                 stdlib only, no Qt, no device I/O
  png.py          PNG decode/encode (all colour types and bit depths, CRC- and size-checked)
  canvas.py       straight-RGBA canvas: fill, blit, alpha-blit, crop, scale; NC01 icons
  stockfont.py    the built-in 5x7 font (ASCII + ° · … ‹ › → ✓ ■ □ ▲ ▶ ▼ ◀ ○ ●)
  fontpack.py     the "opendj-font/1" format: manifest parsing, validation, loading, sums
  fonts.py        FontStore: <data>/fonts, import (folder/.zip/PNG sheet), remove, resolve
  text.py         TextRenderer: measure, fit with …, draw; per-glyph fallback to stock
  menu.py         items (Info, Action, Toggle, Choice, Number, Submenu), Navigator, Key
  theme.py        MenuTheme, THEMES, ACCENTS, TEXT_SIZES, MenuStyle
  render.py       MenuRenderer (the panel), OsdRenderer (the readout box)
  surface.py      Layer, Viewport, OverlayHub, ImageSurface, frame <-> screen mapping
  input.py        getevent parsing, KeyMap + buttons.json, GestureDetector
  controller.py   MenuController: keys -> navigation -> changes -> pixels, on the bus
  readouts.py     Readouts: polls telemetry, draws the osd:stats layer
  preview.py      font specimens, composed frames, single-layer PNGs
opendj/device/buttons.py    ButtonReader: `adb -s SERIAL shell getevent`, read-only
opendj/core/pilot_profiles.py  PilotProfile, ProfileStore (<data>/profiles.json)
opendj/plugins/osd_menu/    the plugin + tree.py (what the menu contains)
opendj/plugins/osd_font/    the plugin (font store switch + readout runtime)
opendj/gui/overlay.py       QtOverlaySurface: one click-through window per layer
opendj/gui/menu_panel.py    the "On-goggles menu" card (drive the menu from the PC)
opendj/gui/fonts_dialog.py  the font pack manager
opendj/cli_osd.py           `rotorlink fonts|menu|buttons`
```

---

## 2. Key interfaces

### Plugin contract additions (`plugins/base.py`)

```python
class PluginInfo:            # new field
    pc_only: bool = False    # the GUI skips the goggles risk dialog for these

class Plugin:                # all optional, with safe defaults
    autostart = False                       # start the runtime with the app when installed
                                            # (PC-side runtimes only)
    def is_running(self) -> bool            # cheap, no device access (the menu redraws a lot)
    def menu_items(self, ctx) -> list[Item] # lines on this plugin's page in the menu
    def telemetry(self, ctx) -> dict        # live numbers for the OSD readouts
```

`menu_items` may only offer **runtime switches and PC settings**. A plugin page
never offers install or uninstall: those stay in the Companion, behind its
confirmations. Sim Display contributes *Link*, *Recenter view*,
*Head tracking* (pauses forwarding to opentrack for this stream) and
*Stop streaming* (asks for a second OK). It also contributes telemetry from
`Streamer.telemetry()`.

### Registry (`plugins/registry.py`)

```python
Registry.autostart()            # start installed plugins with autostart=True; never raises
Registry.menu_items(plugin_id)  # a plugin bug yields no items, not a broken menu
Registry.telemetry() -> dict    # every plugin's telemetry merged
```

From the menu, plugins are started and stopped through `registry.start` and
`registry.stop`, so a change made from the goggles goes through the same
one‑operation‑at‑a‑time lock as the GUI and the dashboard.

### PluginContext (`plugins/context.py`)

```python
ctx.registry                    # back-reference, set by Registry
ctx.overlay: OverlayHub         # everything drawn over the stream
ctx.fonts: FontStore            # <data>/fonts
ctx.profiles: ProfileStore      # <data>/profiles.json
ctx.keymaps: KeyMapStore        # <data>/buttons.json
ctx.osd_prefs()                 # config.osd, but font="stock" unless osd_font is installed
ctx.update_osd(**changes)       # checked like config.json, saved, StatusEvent("osd","style")
ctx.update_stream(**changes)    # checked, saved, applies from the next stream start
ctx.apply_profile(id) -> [changed stream keys]
ctx.save_profile(name="") -> PilotProfile
```

### Menu engine (`osd/menu.py`, `osd/controller.py`)

```python
Key: UP DOWN LEFT RIGHT OK BACK
Item(label, hint, enabled)                 # enabled may be a callable
Info(value) · Action(run, confirm, value) · Toggle(get, set) · Choice(options, get, set)
Number(get, set, lo, hi, step, fmt) · Submenu(build, value) · Menu(title, items)
CLOSE                                      # an action returning this closes the menu

Navigator(root).handle(key) -> Result(changed, call, label, closed)   # pure, no I/O
MenuController(bus, hub, fonts, prefs, root, keymap)
    .open() .close() .toggle() .press(key) .feed(InputEvent) .view() .restyle() .refresh()
```

The navigator never runs a change. It returns the change as a call, and the
controller runs it on a worker thread, because a change can be slow (stopping a
stream). While a change runs, keys are ignored except Back. A change that raises
shows its message in the footer. The menu is rebuilt from `tree.build_root(ctx)`
whenever it is shown, so values are always current.

### EventBus traffic

| Direction | Event | Meaning |
|---|---|---|
| out | `StatusEvent("menu", "open" / "closed")` | the menu opened or closed (GUI and dashboard follow it) |
| out | `LogEvent(source="menu")` | each change made from the menu, and its result |
| out | `StatusEvent("osd", "style" / "settings")` | look or stream settings changed (`ctx.update_*`) |
| out | `StatusEvent("profile", "applied" / "saved")` | a pilot profile was applied or saved |
| in | `StatusEvent("plugin:*")`, `"stream"`, `"profile"`, `"osd"` | the open menu redraws with fresh values |
| in | `StatusEvent("osd", "style")` | the renderer is rebuilt (theme, size, font) |
| in | `StatusEvent("stream", "stopped")` | the menu closes (no picture means the pilot cannot see it) |

---

## 3. The PC‑drawn menu

```
ROTORLINK
├ Plugins ›     Sim Display · On-goggles Menu · OSD / Font Engine · Native Video
│               each: state, maturity, then the plugin's own switches
├ Profile ›     Default · High bitrate · Light (60 fps) · your profiles · Save current as new
├ Look ›        Theme · Accent · Text size · Opacity · Side · Width · Font · Reset look
├ Stream ›      Frame rate · Bitrate · Key frame · Head-track port · Restart stream
├ About ›       version · goggles · firmware · font · button map · how to open
└ Close menu
```

| Key | Does |
|---|---|
| **Back twice** (quick, short presses) | open the menu: the PC‑drawn one while Sim Display streams, otherwise the [goggles' own](#0-the-menu-with-no-pc-attached) |
| Up / Down | move (wraps; greyed-out lines are skipped); hold to scroll |
| OK / Right | open a submenu, run an action, flip a switch, next choice, +step |
| Left | previous choice, −step, flip a switch; elsewhere: back |
| Back | back one level; at the top: close |

Themes: *Midnight*, *Daylight*, *Classic OSD*, *Night Amber*, *High Contrast*,
each with an optional accent colour. Text sizes S/M/L/XL are 30/36/44/54 px
line heights on the 1080p panel. Opacity is 40–100 % from the menu and 30–100 %
in `config.json`. Width is 400–800 px. The panel can sit on the right (the
default) or the left. *Reset look* asks for a second OK and restores the
defaults, as a way back from an unreadable choice.

Settings that need a new stream (frame rate, bitrate, key frame) are saved at
once and apply when the stream restarts. *Restart stream* does that from the
goggles. It asks for a second OK because the picture drops for a few seconds.

---

## 4. Font pack format (`opendj-font/1`)

A pack is a folder (or a `.zip` of one) holding `font.json` and its PNG files:

```json
{
  "format": "opendj-font/1",
  "id": "my-osd-font",                 // [a-z0-9][a-z0-9_-]{0,39}; also the folder name
  "name": "My OSD Font",
  "kind": "color",                     // "mask": coverage tinted by the theme; "color": own colours
  "mask_from": "alpha",                // mask packs: coverage from "alpha" or "luma"
  "cell": [12, 18],                    // glyph cell, px
  "baseline": 14,                      // px from the cell top
  "line_height": 18,                   // optional, default cell height
  "spacing": 1,                        // px between glyphs
  "uppercase_only": false,             // true: draw lower case as upper case (classic OSD fonts)
  "sheets": [                          // grids of cells, row by row
    {"file": "ascii.png", "columns": 16, "first": "U+0020", "count": 96},
    {"file": "symbols.png", "columns": 8, "codepoints": ["°", "U+2713", 9650]}
  ],
  "glyphs": {"U+00B0": "degree.png"},  // single glyphs; override sheet cells
  "advance": {"i": 6},                 // optional per-glyph advance
  "author": "…", "license": "CC0-1.0", "description": "…"
}
```

- **Codepoints** are written as `U+XXXX`, as the character itself, or as a
  number. A sheet's `first` takes a number or `U+XXXX`.
- **Empty cells are skipped**, so a sheet may have gaps. The space character
  does not need ink.
- **Limits**: at most 2048 glyphs, 64 files and 8 MB per PNG, and a total pixel
  budget. Every file must be a plain file inside the pack: no `..`, no links,
  no absolute paths. A `.zip` may hold at most 200 entries and 32 MB unpacked,
  with no links and no traversal.
- **Integrity**: on import, ROTORLINK writes `SHA256SUMS.txt`. Each load checks it.
  A pack changed on disk afterwards is refused and the stock font is used.
- **A lone PNG sheet** can be imported too. Common OSD layouts are recognised:
  a 16×16 grid, or one column of 256 or 512 cells. Otherwise the cell size is
  asked for (`--cell 12x18` on the CLI).
- **Colour packs** keep their own colours. The theme still sets the panel and
  the selection bar.

**Fallback, always.** A glyph a pack lacks is drawn from the stock font at about
the same size. Anything else becomes the stock font, with the reason logged
once: a missing pack, a broken pack, a changed pack, or the Font Engine not
installed. The renderer never fails for want of a font.

**Example:** [`docs/examples/fontpack-outline`](../examples/fontpack-outline) is a
colour pack built by `tools/make_example_fontpack.py`. A test keeps it up to
date. Copy it as a template.

---

## 5. OSD readouts

When `osd.readouts` is on and Sim Display is streaming, a small box in a corner
shows numbers the Companion actually measures. Rates are differences between
two polls, so nothing on screen is an estimate:

| Item | Source |
|---|---|
| `fps` | access units sent per second |
| `bitrate` | H.264 bytes sent per second |
| `link` | EP_PING → EP_PONG round trip (PC clock only, no clock sync) |
| `decode` | the receiver's last `EP_FRAME` decode time |
| `dropped` | frames the receiver reported dropped |
| `headtrack` | head-pose messages per second |
| `clock` | the PC's time of day |

Switch them on, choose which set to show and pick a corner in
**Plugins › OSD / Font Engine**, or set `osd.readout_items` in `config.json`.

---

## 6. Using it

- **GUI**: install *On‑goggles Menu* and *OSD / Font Engine*. With goggles
  connected, that also puts the standalone runtime on them. The
  *On‑goggles menu* card can open and drive the PC‑drawn menu from the PC.
  *Font packs…* imports, previews, chooses and removes packs.
- **CLI**:
  ```bash
  rotorlink fonts list
  rotorlink fonts import docs/examples/fontpack-outline --select
  rotorlink fonts preview -o font.png
  rotorlink menu preview -o menu.png --keys down,down,ok   # Look page; keys run changes!
  rotorlink menu gesture       # is "Back twice" on for the goggles' own menu?
  rotorlink menu gesture off   # More › ROTORLINK Menu still opens it
  rotorlink buttons            # the key map in use
  rotorlink buttons --watch    # see raw button events (Sim Display running)
  rotorlink buttons --learn    # record your joystick's codes into buttons.json
  rotorlink buttons --reset
  ```
- **Dashboard**: an *On‑goggles menu* card with the keys, a live picture of the
  menu, and a font picker. Routes: `GET /api/menu`, `GET /api/menu/layer.png`,
  `POST /api/menu/<key>`, `GET /api/fonts`, `POST /api/fonts/<id>/select`. The
  POSTs keep the `X-OPENDJ-Request`, Host, Origin and token checks.

---

## 7. Safety and reversibility

| | Changes on the goggles | Changes on the PC | Undo |
|---|---|---|---|
| Install `osd_menu` | goggles connected: the standalone runtime and `/data/opendj` settings ([SAFETY.md](SAFETY.md)); none connected: nothing | the plugin record | Uninstall |
| Install `osd_font` | the same runtime, plus the font packs under `/data/opendj/fonts` | the plugin record, `<data>/fonts/` | Uninstall (packs stay on the PC; remove them in the manager) |
| PC‑drawn menu running | reads input events with `getevent` | — | Stop |
| A change from the PC‑drawn menu | settings synced to `/data/opendj`; Stop/Restart stream use Sim Display's own start/stop | `config.json`, `profiles.json` | change it back, or *Reset look* |
| The goggles' own menu open | DJI's UI gets no keys while it is up; settings saved to `/data/opendj/config.json` | — | Back, or hold Back 1.5 s |
| A double press of Back | starts `opendj_app menu`; the daemon only reads the buttons | — | `rotorlink menu gesture off` |

- Neither menu installs or uninstalls anything. The PC‑drawn menu's only other
  goggles‑side effect is Sim Display's own Stop or Restart, the same as the
  buttons in the Companion.
- `ButtonReader` runs `getevent` and nothing else, and a test pins that. It
  never enters service mode: it waits until `detect()` reports an adb‑ready
  `e3t_zv902`.
- The PC acts on buttons only while Sim Display streams, because the pilot can
  see its menu only in the stream. That menu closes when the stream stops.
- If the goggles' own menu crashes or hangs, the compositor notices that its
  owner is gone and gives the screen and the keys back to DJI's UI within
  about a second. The daemon removes an overlay that has stopped drawing for
  15 s.

---

## 8. What is verified and what is assumed

| Claim | Status |
|---|---|
| Menu navigation, rendering, fonts, packs, profiles, plugins, dashboard routes | **tested** without hardware (`tests/test_osd_*.py`, `test_fontpack.py`) |
| The overlay window lands on the right part of the screen for the encoder's fit | **tested** (mapping round‑trip tests); the GUI was run offscreen |
| The goggles' own menu: double Back, the More entry, the picture‑in‑picture and System pages, the gesture's ignore rules | **tested** without hardware (`tests/test_standalone_pip_menu.py`: the real C sources, recorded button events, a stand‑in display); **not run on goggles yet** |
| `KEY_BACK` (158) on `/dev/input/event0` is the Back button | **derived** from the bundled overlay hook ([RE.md §8](RE.md)) |
| While the hooks are loaded, `getevent` sees the buttons (the UI's grab is a no‑op) | **derived** from the hook's `ioctl` detour; **not seen on hardware yet** |
| Joystick codes 103/108/105/106 and 28/352/353 | **assumed** (standard Linux codes). `rotorlink buttons --learn` records the real ones |
| `getevent` exists on the goggles and adb may read `/dev/input` | **assumed**; the reader reports `unavailable` with the reason if not |
| The capture includes a topmost click‑through window | **expected** for `ddagrab`/`gdigrab` (the composed desktop). A game in **exclusive fullscreen** covers it: run sims borderless |

### Known limitations

- **The goggles' own UI and the joystick.** While any full‑screen ROTORLINK
  picture is up (Sim Display, Analog VRX, the goggles' own menu),
  `rotorlink_overlay.so` drops key and touch events inside DJI's UI, so moving
  in a ROTORLINK menu no longer moves focus in the hidden stock UI. This is
  tested against a stand‑in for DJI's UI (`tests/test_overlay_ui_isolation.py`)
  and **not yet seen on hardware** (NEXT_STEPS).
- The goggles' own menu is a separate program from the PC‑drawn one. It shares
  the look (theme, size, side, font) but not the pages: plugins, profiles and
  stream settings are only in the PC‑drawn menu.
- Monitor numbering: `stream.display` 0 is the primary monitor in both the
  capture and the overlay. Other numbers follow Qt's order, which may differ
  from the capture's.
- The menu is drawn into the stream, so it is as sharp as the stream. At low
  bitrates, small text can blur: pick a larger size.

---

## 9. Native path

The first two steps of the native path are built: the goggles draw their own
menu ([§0](#0-the-menu-with-no-pc-attached)), and `mod_opendj.so` registers it
in DJI's More menu through the first‑party loader's `rotorlink_menu_register`.

Still open:

- `OverlayHub` takes any number of presenting sinks. A goggles‑side sink fed
  the PC's `Layer`s (RGBA plus position) would show the PC‑drawn menu without
  a video stream. The window file the goggles' picture‑in‑picture uses
  (`goggles/src/pip_window.h`) is a small non‑exclusive layer of that kind.
- All of it has to run on physical goggles before it can be called working.

### The menu inside DJI's own UI (not built)

The goggles' own menu above is a separate picture drawn over DJI's UI. The
rows ROTORLINK already adds to **Settings › Display** and **More** are different:
they are DJI's own menu rows, made from DJI's classes inside `dji_glasses`
(`goggles/src/hook_dji_theme.c`, `goggles/src/ew_oem_menu.h`). A whole ROTORLINK
menu built that way, opened with the joystick pushed right, needs more of
those classes mapped (a side panel, its tabs, sub-pages) and the key code the
joystick sends. Both can only be read from the program files of the firmware
on the goggles, and the result only counts once it has run there.

`rotorlink dji-ui probe` collects those files in one run:

```text
rotorlink dji-ui probe                 # writes rotorlink-ui-probe-<firmware>-<time>/ and a .zip beside it
rotorlink dji-ui probe -o DIR          # choose the folder
rotorlink dji-ui probe --lib NAME      # also copy a loaded library the default set left out
rotorlink dji-ui probe --all-libs      # copy every library the UI has loaded
```

| In the folder | What it is |
|---|---|
| `files/…` | `dji_glasses` and the UI libraries it has loaded (`libew_gls.so` and relatives), each checked against the size and SHA‑256 the goggles report |
| `info/loaded_libs.txt` | every library the UI has loaded, so a missing one can be asked for by name |
| `info/firmware.txt` | model, firmware and kernel version; no serial number |
| `info/input_devices.txt` | which input device carries which keys (`getevent -pl`) |
| `info/buttons.json` | the joystick codes learned with `rotorlink buttons --learn`, when there are any |
| `info/rotorlink_log_tail.txt` | the end of ROTORLINK's log on the goggles |
| `manifest.json` | the list above with sizes and checksums |

The collection only reads: `getprop`, `uname`, `pidof`, `readlink`, `cat`,
`stat`, `sha256sum`, `find`, `getevent -pl`, `tail` (pinned by
`companion/tests/test_ui_probe.py`). Like any command that talks to the
goggles it switches their developer mode on first when it is off. The files
under `files/` are DJI's: keep the folder and the `.zip` private. Git ignores
both, so they cannot be committed by accident.

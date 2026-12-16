# ROTORLINK architecture

ROTORLINK is a free, open-source, **plugin‑based mod platform** for the **DJI
Goggles 3**. The goal is a single downloadable app: plug the goggles in over
USB‑C and pick features, each a plugin with its own one‑click **Install** and
**Uninstall** that leaves the device exactly as it was. Everything else —
developer mode, the goggles‑side receiver, the video stream — happens
automatically. ROTORLINK's own features are plugins, and anyone can add more
([`PLUGINS.md`](PLUGINS.md)).

This document describes how the code is organised and why.

---

## 1. Layers

The Companion (`companion/opendj/`) is a layered Python package. Each layer
depends only on the ones above it; nothing low‑level imports a front end.

```
┌────────────────────────────────────────────────────────────────────┐
│  Front ends            gui/ (PySide6)   dashboard/ (localhost web) │
│                        __main__.py (CLI)                           │
├────────────────────────────────────────────────────────────────────┤
│  Plugins               plugins/ (registry + context + base)        │
│                        external · guard · scaffold (third-party)   │
│                        sim_display/  osd_menu/  osd_font/  pip/    │
│                        native_video/  analog_vrx/  (research)      │
├────────────────────────────────────────────────────────────────────┤
│  OSD                   osd/ png · canvas · fonts · text · menu     │
│                             render · surface · input · controller  │
├────────────────────────────────────────────────────────────────────┤
│  Media                 media/ ep_protocol · encoder · streamer     │
│                               headtrack · devices · pip            │
│                               h26x · mp4 · native                  │
├────────────────────────────────────────────────────────────────────┤
│  Device                device/ profiles · duml · adb · usb_link    │
│                                selinux · firmware · detect         │
│                                check · survey (read-only)          │
├────────────────────────────────────────────────────────────────────┤
│  Core                  core/ events · errors · config · logging    │
└────────────────────────────────────────────────────────────────────┘
```

### Core (`opendj/core/`)
Framework‑agnostic plumbing, safe to import anywhere.

- **events.py** — a tiny thread‑safe `EventBus`. The engine runs on worker
  threads and reports progress by publishing `LogEvent` / `ProgressEvent` /
  `StatusEvent`. Front ends subscribe: the GUI wraps a subscription in a Qt
  signal, the dashboard keeps a ring buffer the browser polls, the CLI prints.
  `ProgressReporter` drives a multi‑step operation (e.g. the 6‑step install).
- **errors.py** — one `OpendjError` base carrying a `message` **and a `hint`**
  (a recovery suggestion the UI shows). Typed subclasses: `DeviceNotFound`,
  `UnsupportedModel`, `ServiceModeError`, `VendorRefused`, `StreamError`, …
- **config.py** — per‑OS paths (`AppPaths`), user settings (`Config`), and the
  shared `AppContext`. The goggles panel is a fixed 1080p; stream defaults live
  in `StreamDefaults`.
- **logging_setup.py** — a rotating file log plus an in‑memory `LogRing` the
  dashboard serves.

### Device (`opendj/device/`)
Everything about *reaching* the goggles. Pure‑logic parts are separated from I/O
so they can be unit‑tested with no hardware.

- **profiles.py** — the single source of truth for which models ROTORLINK may
  touch. **Device‑safety rule 1:** service mode is allowed only for a device
  identified as `zv902` (Goggles 3); everything else is refused.
- **duml.py** — the DJI DUML wire protocol (pure, no I/O): framing, CRC‑8/‑16,
  the service‑mode enable plan, and reply parsing. See `PROTOCOL.md`.
- **usb_link.py** — the only module that sends DUML over libusb/pyusb. `probe()`
  enumerates and sends nothing; `enable_adb()` sends the gated enable packet.
- **adb.py** — a thin wrapper over the `adb` executable, gated on the
  `e3t_zv902` product string.
- **selinux.py** — the one delicate step: flip a single SELinux byte to
  permissive, reversibly, behind several safety gates. Includes a *pure*
  byte‑shape scanner (`scan_memory`) that is fully unit‑tested.
- **firmware.py** — firmware identity and the per‑build SELinux address table.
- **detect.py** — a read‑only snapshot (`detect`) the UI shows, and the one
  action step (`ensure_developer_mode`) that enters service mode when needed.
- **check.py / survey.py** — read‑only reports. `check` covers what an install
  would do. `survey` covers what the goggles expose for the research tracks:
  video nodes, codec drivers, USB gadget functions, listening ports. Every
  survey command passes a read‑only whitelist before it is sent.

### Media (`opendj/media/`)
The PC‑side video pipeline.

- **ep_protocol.py** — the Eyepiece (EP) wire protocol carried over the
  adb‑forwarded TCP socket. See `PROTOCOL.md`.
- **encoder.py** — builds the goggles‑tuned FFmpeg command and auto‑selects a
  working capture + encoder pipeline. The tuning (1 ref frame, no B‑frames, AUD
  per picture, CBR low‑latency, forced IDRs, exactly 1080p) is what the
  goggles' hardware decoder needs. See `RE.md`.
- **streamer.py** — the transmitter: FFmpeg → `AnnexBSplitter` → EP video
  frames → socket, plus a reader thread for head pose / stats. A `FakeReceiver`
  mirrors the goggles so the whole path runs on any machine.
- **headtrack.py** — forwards head pose to opentrack over UDP.
- **streamer.py: live changes.** `Streamer.reconfigure()` changes bitrate and
  key‑frame period while streaming. A second encoder goes live at its first
  key frame; otherwise the stream restarts, falling back to the old settings
  (PIP_AND_BITRATE.md).
- **devices.py** — capture devices (cameras, capture cards, USB analog
  receivers) for dshow / avfoundation / v4l2: listing, resolving a saved name,
  FFmpeg input arguments.
- **pip.py** — the PiP's placement and its FFmpeg source (raw RGBA frames).
- **h26x.py / mp4.py** — read H.264/HEVC streams and MP4/MOV files without
  decoding (size, frame rate, key frames, bitrate, index position).
- **native.py** — the native‑video PC side: a TCP feed client with live stats,
  raw and stream‑copy sinks, and a stand‑in tap (NATIVE_VIDEO.md).

### OSD (`opendj/osd/`)
The on‑goggles menu and the font engine, in pure Python (stdlib only, no Qt,
no device I/O): a PNG codec and RGBA canvas, the `opendj-font/1` font pack
format and store, a text renderer with per‑glyph stock fallback, the menu model
and navigator, themes, the renderers, the `OverlayHub` that front ends attach
display sinks to, button parsing and gestures, and the `MenuController` that
ties them to the bus. See [`MENU_AND_FONTS.md`](MENU_AND_FONTS.md).

### Plugins (`opendj/plugins/`)
Every feature is an independent, installable component, and the same contract
is open to third‑party plugins.

- **base.py** — the `Plugin` contract: `available()`, `status()`, `install()`,
  `uninstall()`, `start()`, `stop()`. Install/uninstall must be **idempotent**
  and **reversible**, and plugins never touch `/system`. Optional:
  `menu_items()` (lines in the on‑goggles menu), `telemetry()` (live numbers),
  `osd_lines()` (lines in the OSD readouts box), `is_running()`, `autostart`
  (PC‑side runtimes) and `info.pc_only`. `API_VERSION` is the contract's
  version.
- **context.py** — what a plugin is handed: config, paths, the bus, and device
  access (`open_goggles()` hides service mode). Owns `plugins.json`. Also the
  shared `overlay` hub, the font store, pilot profiles and the button map, and
  `update_osd()` / `update_stream()` / `apply_profile()` (checked, saved,
  announced on the bus).
- **registry.py** — registers the built‑in plugins and the third‑party ones,
  resolves dependency order, and drives the lifecycle with a
  `ProgressReporter`. It hands each third‑party plugin a `PluginScope` instead
  of the shared context, prefixes its telemetry keys, caps its OSD lines and
  clears its overlay layers when it stops.
- **external.py** — third‑party plugins: discovery (folders with
  `plugin.json`, and `opendj.plugins` entry points), the `TrustStore`
  (`trusted_plugins.json`, pinned to a folder digest or a package version),
  loading trusted ones, and placeholders for untrusted or broken ones, which
  run none of their code. `PluginScope` gives a plugin guarded goggles access,
  its own overlay layers (`ScopedOverlay`), `data_dir` and `goggles_dir`.
- **guard.py** — `GuardedAdb`: what a third‑party plugin's goggles connection
  refuses before sending (PLUGINS.md#what-plugins-may-not-do).
- **scaffold.py** — the template behind `rotorlink plugins new`
  (`docs/examples/plugin-flight-timer` is its output).
- **sim_display/** — the flagship feature (see below and `HOW_IT_WORKS.md`).
- **osd_menu/** — the on‑goggles menu. The PC half is here: its button reader
  and the menu tree (`tree.py`), drawn into the Sim Display stream. Install
  also puts the standalone runtime on connected goggles, whose own menu
  (`opendj_app menu`) opens with no PC attached (MENU_AND_FONTS.md §0).
- **osd_font/** — font packs and the OSD readouts (PC‑side), synced to the
  standalone runtime.
- **pip/** — picture‑in‑picture. The PC half is a live `OverlayHub` layer fed
  by `media/pip.py`; it stops with the stream. The goggles' own window
  (`opendj_app pip`) is only switched from here: `on_goggles` and
  `goggles_source` are synced settings (PIP_AND_BITRATE.md).
- **native_video/**, **analog_vrx/** — research features that advertise
  themselves as not‑yet‑available with an honest reason (NATIVE_VIDEO.md,
  ANALOG_VRX.md).

### Front ends
Three faces over the same registry + bus, so they always agree:

- **gui/** — the PySide6 Companion: a device card, a card per plugin with
  Install/Uninstall/Start/Stop (third‑party ones tagged), a big progress bar, and a live log. Engine work
  runs off the UI thread; events reach widgets through a Qt signal bridge. The
  overlay window (`overlay.py`) shows the menu and OSD on the captured monitor;
  the font pack manager is `fonts_dialog.py`.
- **dashboard/** — a dependency‑free localhost web UI (stdlib `http.server`),
  including the menu (keys, live picture), the font picker and a Stream card
  (live bitrate, key frame, PiP).
- **__main__.py** — the full CLI (`detect`, `install`, `stream`, `fly`, …);
  `cli_osd.py` adds `fonts`, `menu` and `buttons`; `cli_media.py` adds
  `devices`, `pip`, `native` and `survey`; `cli_plugins.py` adds
  `plugins` (list, `new`, `trust`, `untrust`, `folder`).

---

## 2. The plugin lifecycle

```
registry.install("sim_display")
   └─ resolve dependency order
   └─ for each plugin, best‑first:
        available()?  ── no ─► OpendjError(hint=reason)   (nothing sent)
        install(ctx, progress)        # idempotent, reversible
        record_installed(...)         # plugins.json
        bus.status("plugin:…","installed")
```

A plugin that is not ready in this build (research/scaffold) returns
`available() == (False, reason)`, so it shows up **greyed out** in the UI rather
than being hidden — the roadmap stays visible and honest.

Third‑party plugins are loaded when the registry is built:

```
build_registry(ctx)
   └─ register the built-in plugins
   └─ external.load_all():  for each folder / entry point
        manifest problems?  ── yes ─► "broken" placeholder    (no code run)
        trusted, and unchanged since?  ── no ─► "untrusted" placeholder
        import + build it  ── fails ─► "broken" placeholder (with the error)
        origin = "third-party"; it gets a PluginScope
```

A broken plugin never stops the app; every placeholder is listed with its
reason.

---

## 3. Threading & events

The engine never blocks the UI. Device detection and every
Install/Uninstall/Start/Stop run on a daemon thread and report **only** through
the `EventBus`. The GUI's `BusBridge` turns each event into a Qt signal (a queued
cross‑thread emission — the documented‑safe way to touch widgets from another
thread); the dashboard stores events in a `LogRing` the browser polls. The same
events produce the GUI log, the dashboard log, and the CLI output.

---

## 4. What lives on disk

| Path (per‑OS data dir) | Contents |
|---|---|
| `config.json` | user settings (`Config`) |
| `plugins.json` | which plugins are recorded installed |
| `plugins/<id>/` | third‑party plugin folders (`rotorlink plugins folder`) |
| `trusted_plugins.json` | which third‑party plugins may run, and what trust is pinned to |
| `plugin-data/<id>/` | each third‑party plugin's own files (`ctx.data_dir`) |
| `profiles.json` | the pilot's own profiles (built‑ins are in code) |
| `buttons.json` | goggles button codes learned with `rotorlink buttons --learn` |
| `fonts/<id>/` | imported font packs, each with its `SHA256SUMS.txt` |
| `logs/opendj.log` | rotating log |
| `opendj/assets/receiver/` | the bundled, hash‑verified goggles‑side binaries (packaged, read‑only) |

On the goggles, ROTORLINK writes only to `/vendor/natartos/…` and
`/data/local/tmp/…` — **never** `/system` (see `SAFETY.md`). Third‑party
plugins write only to `/data/local/tmp/opendj-plugins/<id>/`.

---

## 5. Licensing

ROTORLINK is **AGPL‑3.0**, because it builds on and bundles components from Shramko
Goggles Link (AGPL‑3.0) and the natartos / Eyepiece lineage. See `LICENSE`,
`NOTICE`, and `THIRD_PARTY.md` for full attribution and the corresponding source
of every bundled binary.

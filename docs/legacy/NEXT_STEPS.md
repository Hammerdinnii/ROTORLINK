# Next steps / roadmap

ROTORLINK is a plugin platform: every feature below is a plugin, and anyone can
add more (PLUGINS.md). The platform itself is tracked in section 0. The
features follow in priority order, with an honest account of what's done,
what's proven, and what isn't. Research features ship today as visible but
**unavailable** plugins so the roadmap is public and the UI can show them greyed
out with a reason.

---

## 0. The plugin platform — **PC side open** 🧩
[`PLUGINS.md`](PLUGINS.md).

**Done:**
- Third‑party plugins from a folder (`plugin.json` + Python) or a `pip`
  package (`opendj.plugins` entry point), on the same contract as ROTORLINK's
  own (`API_VERSION = 1`).
- Trust: nothing runs until trusted; trust pinned to the files or the package
  version. Untrusted and broken plugins are listed with the reason.
- A guarded goggles connection (`guard.py`), its own scratch and data
  folders, its own overlay layers, namespaced telemetry, OSD lines.
- `rotorlink plugins new | trust | untrust | folder`, a complete example
  (`docs/examples/plugin-flight-timer`), and third‑party tags in the GUI, the
  dashboard and the on‑goggles menu.

**Next — goggles‑side mods (needs design review and hardware validation):**
- **Mod runtime plugin.** Move the goggles‑side runtime out of Sim Display
  into its own plugin, which Sim Display then `requires`:
  - the natartos loader, inject, hooks;
  - the dead‑man watchdog;
  - the one SELinux byte.

  Same files, same verified install path. Only the ownership moves, so
  uninstalling Sim Display alone does not pull the runtime from under other
  mods. Existing installs must upgrade in place.
- **Declarative goggles mods.** A plugin ships a `.so` and declares it. The
  runtime installs it into `/vendor/natartos/mods/` with a
  `/vendor/natartos/enabled/` marker:
  - hash‑checked push;
  - covered by the watchdog;
  - removed exactly on uninstall.

  Third‑party code never writes `/vendor` itself.
- **What a mod may call** goes in RE.md first:
  - the loader's `natartos_mod_register` / `natartos_mod_init` /
    `natartos_health_signal`;
  - the hook ABI;
  - the loader's own safety files (`/data/.natartos_disabled`,
    `/data/.natartos_bootcount`, `/data/.natartos_status`). These are strings
    in the loader; what they do is not yet confirmed.

  Only what is verified on hardware is documented.
- A plugin index (a list of known plugins with their pinned digests) once
  there are plugins to list.

---

## 1. Sim Display — **working prototype** ✅
Stream a PC window/monitor to the goggles over USB, 1080p, 60–100+ fps, head
tracking. This is built and validated (device‑side against a faithful fake, PC
side against real FFmpeg + a fake receiver). See `HOW_IT_WORKS.md`.

**Remaining to call it "stable":**
- First bring‑up on **physical Goggles 3, firmware `01.00.1600`** — confirm the
  SELinux scanner finds exactly one address there, and the receiver runs.
- Measure true glass‑to‑glass latency and tune VBV / keyframe period against
  Visor and Shramko on the same hardware.
- Package the GUI as a one‑file installer (PyInstaller) for Windows/macOS so the
  "download one app" promise is literal.
- Per‑encoder latency presets surfaced in the GUI. (The live bitrate slider
  is done: PIP_AND_BITRATE.md.)
- On hardware: confirm a seamless bitrate change shows no glitch on the
  goggles, and which GPUs fall back to the restart path.

## 2. Native video output over USB‑C — **research; PC side built** 🔬
Goal: the goggles' own live‑view feed on the PC. Full plan: [`NATIVE_VIDEO.md`](NATIVE_VIDEO.md).

**Honest status:**
- DJI lists the radio link at up to 60 Mbps (Avata 2).
- The one independent data point for the stock USB live view (third‑eye) is
  about **6–7 Mbit/s, 1080p30**.
- The goggles' DVR is a 1080p ≤60 fps screen recording, not the air stream.

A high‑bitrate native path is therefore **not demonstrated**, and the plugin
stays a research entry.

**Done (PC side, no hardware needed):**
- `rotorlink native analyze`: H.264/HEVC and MP4/MOV, pure Python.
- `native receive`: live stats, record with no re‑encode, relay to the PiP.
- `native tap` and `native selftest`.
- `rotorlink survey`: read‑only.

**Next, in order:**
1. `rotorlink survey` on real goggles: which process holds `/dev/vdec0`, which
   codec libraries it loads, what the USB gadget exposes, which ports listen.
2. Capture the stock USB feed (path N0) and measure it with `native analyze`.
3. `native analyze` on DVR files (finished, and cut off): can it be read
   while it records (path N2)?
4. Prototype the decoder‑input tap (path N1) on the bench under the rules in
   NATIVE_VIDEO.md. Promote the plugin only once a stream above the stock rate
   is received and measured end to end. Never publish a bitrate that has not
   been measured.

## 3. On‑goggles menu + OSD / Font Engine — **prototype** 🧩
Done (tested without hardware; see [`MENU_AND_FONTS.md`](MENU_AND_FONTS.md)):
- PC‑side: a joystick menu on the right of the view (plugins, profiles, look,
  stream settings), the `opendj-font/1` PNG font pack format with a stock
  fallback, a pack manager (GUI, CLI, dashboard), OSD readouts from real stream
  counters, pilot profiles, and a read‑only button reader.
- On the goggles, no PC: the standalone menu (`opendj_app menu`) opens with a
  double press of Back (`opendj_app daemon` listens without taking the buttons)
  or from DJI's More menu (**ROTORLINK Menu**, registered by `mod_opendj.so`).
- Input isolation: `rotorlink_overlay.so` drops DJI's key and touch handling
  while a full‑screen ROTORLINK picture is up.

**Hardware bring‑up of the standalone menu (nothing below has been seen on goggles):**
1. After installing On‑goggles Menu: `adb shell cat /data/local/tmp/rotorlink_overlay.alive`
   names a live `dji_glasses` pid, and `opendj_app status` reports
   `"ui_hooks_alive": true`.
2. Double‑press Back on the live view. Does the menu open? If not,
   `/data/local/tmp/opendj_daemon.log` says whether the press was seen; if it
   was not, `getevent -l` shows which `/dev/input/event*` node and key code
   Back really uses.
3. Is **ROTORLINK Menu** in DJI's More menu, with its icon, and does it open
   the same menu?
4. With the menu open, does DJI's UI stay still while the joystick moves? Does
   leaving with Back, Back return to the live view without the menu reopening?

**Hardware bring‑up of the PC‑drawn menu, in this order:**
1. `rotorlink buttons --watch` with Sim Display streaming: do joystick presses show
   up (RE.md §8b)? Record what each direction sends; `rotorlink buttons --learn`.
2. Does the hidden stock UI react to the joystick while streaming? Check from
   the home screen and from inside a DJI menu. If it does (expected), this is the
   first native task below.
3. Is the overlay window in the captured picture with `ddagrab` and `gdigrab`,
   over a borderless sim? Is the text sharp enough at 20/40/60 Mbit?
4. Readouts: is the `link` time stable? Is `decode` the receiver's number?

**Next:**
- **Goggles N3**: its install does not load the compositor into the goggles'
  UI, so the standalone menu (and anything else drawn by the goggles) cannot
  show there. It needs an N3 loader path, verified on hardware.
- **Survive a power cycle**: the armed session ends at power‑off. Boot
  persistence exists but stays refused until a firmware is hardware‑verified.
- **More font sources**: import Betaflight `.mcm` (MAX7456) fonts and the common
  HD OSD sheets directly. Single‑column 256/512‑glyph PNG sheets already work.
- **Goggles‑side compositor** (only if the PC path falls short): another
  `OverlayHub` sink that sends layers to the receiver, so menus stay sharp at
  low bitrates.

## 4. Analog VRX — **study done; radio route not feasible** 🚫📻
[`ANALOG_VRX.md`](ANALOG_VRX.md): receiving analog with the goggles' own radio
would need raw samples from a closed, shared modem. That is a radio change,
and ROTORLINK never makes one. The track stays documentation and read‑only
observation (`rotorlink survey` lists the modem's driver and nodes, and sends it
nothing).

**Works today instead:** a USB (UVC) 5.8 GHz analog receiver on the PC:
- `rotorlink devices`, then `rotorlink stream --device NAME` for full screen;
- or the PiP for a corner.

**Next:** measure glass‑to‑glass latency with two or three common receivers
and publish the numbers (sellers quote 100–150 ms, unverified).

## 5. Picture‑in‑picture + live bitrate — **live bitrate working; PiP prototype**
[`PIP_AND_BITRATE.md`](PIP_AND_BITRATE.md).

**Done:**
- Bitrate and key‑frame period change while streaming. A second encoder takes
  over at its first key frame; if it cannot, the stream restarts, falling back
  to the old settings.
- Controls in the menu, the GUI and the dashboard.
- PiP (PC‑side) with a camera, capture card, USB analog receiver, any FFmpeg
  address (including the native‑video relay) or a test card. It is drawn as
  an overlay layer, so the sim's latency is unchanged.
- PiP drawn by the goggles, no PC (`opendj_app pip`): a window over DJI's
  live view with a test card or a USB‑C camera, switched from the goggles'
  menu or the PC and kept running by `opendj_app daemon`. Tested on a PC
  against a stand‑in display only.

**Hardware bring‑up of the goggles' own PiP (nothing below has been seen on goggles):**
1. Source **Test card**: does the window appear over the live view, in the
   right corner and size, without tearing or flicker, and does DJI's UI keep
   working around it? Does it vanish cleanly when switched off?
2. Does it hide while Analog VRX or the menu has the screen and come back
   afterwards?
3. Plug a UVC camera into the USB‑C port: does the kernel enumerate it
   (`ls /dev/video*`, `dmesg`), i.e. is there USB host mode and a `uvcvideo`
   driver? Does the window show it, and at what frame rate and CPU load
   (`opendj_app status` reports `pip_fps`)?

**Next:**
- On hardware: does the stock Real View double tap work while Sim Display
  streams? If yes, that covers most of the Real View need with no code.
- `rotorlink survey`: are the front cameras a V4L2 device? Only if so, a
  goggles‑side reader (same rules as native video's N1) could bring Real View
  to the PC.
- The live readouts (bitrate, latency, fps) already come from `EP_FRAME`
  stats; add the PiP's fps.

---

## Cross‑cutting engineering tasks
- **Installers**: PyInstaller bundles + a signed Windows build; a Zadig‑free
  path for the one‑time USB enable where possible.
- **Hardware CI is impossible**, so keep the fake‑device tests authoritative and
  expand them as the receiver protocol grows.
- **Firmware table**: as addresses are *verified* on real hardware, add them to
  `firmware.KNOWN_BUILDS` (with evidence in `RE.md`); never add an unverified
  one.
- **Account mode** (optional): the config already has a `mode` field for future
  parity features (plugin entitlements, sync); it is never required and local
  mode stays fully functional and free.

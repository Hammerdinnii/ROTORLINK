# Reverse‑engineering notes

This file records **every** reverse‑engineering finding ROTORLINK relies on, where
it came from, and how confident we are in it. The same notes appear inline in the
code next to the constants they justify. The guiding rule: **ROTORLINK never invents
a device address or a "magic" value** — a finding is either transcribed from a
project that validated it on real hardware, or derived structurally and checked
at run time.

## Confidence legend
- **verified** — validated on real Goggles 3 hardware upstream and transcribed
  exactly; ROTORLINK also re‑checks it at run time where possible.
- **derived/checked** — not a hard‑coded constant; computed from structure and
  verified at run time (e.g. the SELinux scanner's read‑before‑write).
- **assumed** — believed correct from a single source or by analogy; flagged to
  the user and guarded so a wrong value fails safe.
- **unverified** — recorded for diagnostics only; never written to.

## Sources
All AGPL‑3.0 unless noted; see `THIRD_PARTY.md` for the corresponding source of
every bundled binary.

- **Shramko Goggles Link** — primary. DUML framing/CRCs, the enable plan, the
  SELinux approach + the `01.00.1400` address, the EP transmitter, and the
  goggles‑tuned encoder settings are ported from here.
- **natartos / Eyepiece (zuim)** — the goggles‑side receiver (`eyepiece_bridge`,
  the hooks, the loader) and the EP protocol shape.
- **grom‑labs / toolya** — the service‑mode enable handshake.
- **ggurov/dji‑goggles3‑display‑unit**, **wllm‑rbnt/third‑eye**, and public
  **DJI Goggles 3 / N3 & Sparrow2 community hardware research** — independent
  protocol decoders and public hardware topology documentation (Sparrow2 USB
  VID:PID states, USB 3.0 bulk interface 10, Band 4 RF limits, Bionic API 28
  `LD_PRELOAD` linker constraints, and Goggles N3 `e3t_zv300` model/firmware
  identifiers). ROTORLINK's Python and C11 implementations are clean‑room original
  code.

---

## 1. Service mode (enable ADB over USB) — **verified (`zv902` only)**
DUML `cmd_set 0x07 / cmd_id 0x64`, payload `0x01`, to the window‑manager service
target `0x1B`, turns on ADB on a stock Goggles 3. The full frame is the golden
packet `550e04662a1b112740076401349d`, which also pins the CRC parameters (see
`PROTOCOL.md`). The 28‑packet handshake preceding it is from grom‑labs/toolya.

- **Safety gate:** only a device identified as `zv902` (`service_mode_allowed = True`
  in `profiles.py`) is sent the enable; any other node — including DJI Goggles N3
  (`zv300` / `e3t_zv300`, `service_mode_allowed = False`) — receives at most the
  read‑only identity request (`0x00/0xFF`). The optional developer‑candidate scan
  (`cmd_id 0x60–0x6F`) is **left off** ROTORLINK's product path.
- Corroboration: the frame/CRC constants independently match third‑eye's DUML
  decoder.

## 2. SELinux `selinux_state` — mixed confidence
To run the receiver on Goggles 3, the kernel's SELinux `enforcing` byte is set to
`0` (permissive) through an uncached `/dev/mem` mapping, then restored on exit.

### 2a. The struct shape — **derived/checked**
`selinux_state` begins (little‑endian):

```
bool disabled      = 0
bool enforcing            # the byte we clear (0 if already permissive)
bool checkreqprot         # 0 or 1
bool initialized   = 1
bool policycap[4..12]     # each 0 or 1
(padding to 8)
struct *avc               # kernel pointer  (0xFFFF… , 8‑aligned)
struct *ss                # kernel pointer, != avc
```

`selinux.scan_memory()` searches a dump of the kernel data region for exactly
this shape. It is a **pure function** with an exhaustive unit test
(`test_selinux.py`): on synthetic memory it finds the planted struct and nothing
else, and respects the `enforcing_byte` it is told to look for.

### 2b. Per‑headset & per‑firmware address — **verified on physical Goggles 3**
| Headset | Firmware / `ro.dji.build.version` | Address | Confidence |
|---------|-----------------------------------|---------|------------|
| Goggles 3 (`e3t_zv902`) | `01.00.1400` / `10.00.67.17` (`5.4.123-rt59-g4d0cc6697013-ab38460`) | `0x017B6648` | **verified on physical hardware** (table, strictly scoped to `e3t_zv902`) — live `devmem` dump confirmed `0x01000100`, `policycap = 0x00010101`, `*avc = 0xFFFFFFC0117AD628`, `*ss = 0xFFFFFFC0117BB2D0` |
| Goggles 3 (`e3t_zv902`) | `01.00.1600` | — | **scanner** — *no* published verified address; ROTORLINK uses the structural scanner (`0x00080000–0x01E80000`, below the `0x01E80000` SoC carveout) |
| Goggles N3 (`e3t_zv300`) | `01.00.0900` | — | **volatile `/data/local/tmp/opendj/`** — never uses G3's `KNOWN_BUILDS` physical address (`firmware.classify()` checks `product == "e3t_zv902"`) and never writes to `/vendor` |
| Diagnostic | `0x017E6888` | — | **unverified** — seen but never confirmed (`0x00000000` on `ab38460`); used only for diagnostic reporting, never written |

> **Hardware notes (`e3t_zv902`, `ab38460`):**
> - On physical Goggles 3, `getprop` exposes `[ro.dji.build.version]: [10.00.67.17]` (rather than a 3-group `01.00.xxxx` property), alongside `[ro.boot.hw_version]: [04.04.01.00]` (PCB revision).
> - While SELinux is enforcing, DJI's SELinux policy denies even `uid=0` (`u:r:su:s0`) read access to `/sys/fs/selinux/enforce` (`Permission denied`); once `0x017B6649` flips to `0x00` (permissive), `getenforce` / `/sys/fs/selinux/enforce` succeed normally.
> - Normal `/dev/mem` low RAM ends at `0x01E80000` (`30,720 KB` from `0x00080000`), where a reserved carveout begins.

> **Important and deliberate:** there is **no hard‑coded SELinux address for
> Goggles 3 `01.00.1600` or Goggles N3 `01.00.0900`.** Do not add one to
> `firmware.KNOWN_BUILDS_BY_PRODUCT` without validating it on that exact model
> and firmware.

### 2c. The write, guarded — **verified approach**
Every upstream safety gate is kept (`selinux.py`, `SAFETY.md`):
read‑before‑write (must read Enforcing), exactly one single‑byte write,
read‑back or **block all further writes**, and a cache‑eviction loop because the
kernel reads its own cached copy. Validated end‑to‑end against a faithful fake
device (`tests/fake_adb.py`, `test_selinux.py`).

## 3. EP / Eyepiece protocol — **verified (ported)**
The 8‑byte header, the message types, and the payload structs (`PROTOCOL.md`)
are ported from Shramko's EP transmitter and the natartos/Eyepiece receiver. The
PC side is exercised end‑to‑end against a `FakeReceiver` and, when FFmpeg is
present, with a real encode (`test_streamer.py`): 148 real frames encoded →
split → sent → received with the correct 1920×1080 stream header, one keyframe,
and a head‑pose round‑trip.

## 4. Goggles‑tuned H.264 — **verified (ported) + corroborated**
The Goggles 3 panel is a fixed **1920×1080** with no scaler, and its hardware
decoder requires: **1 reference frame, no B‑frames**, an **AUD before every
picture**, **CBR low‑latency**, and **real IDRs on a fixed period**. These are
ported from Shramko and encoded per‑encoder in `encoder.py`
(NVENC/AMF/QSV/VAAPI/VideoToolbox/x264), with a unit test asserting the critical
flags on every path.

- Corroboration: third‑eye decoded the goggles' **own** SPS as High@L5.2, 1 ref
  frame, CABAC — consistent with these encode settings.

## 5. The dead‑man watchdog — **verified (bundled)**
A goggles‑side watchdog (`natartos_watchdog.sh`) is started **before** the
SELinux write and handed the restore address, so a pulled cable or a dead PC
still restores stock behaviour. State is a small file in `/data/local/tmp`
(`watching` → `done`). Modelled and tested in `tests/fake_adb.py`.

## 6. Native high‑bitrate feed — **assumed low over stock USB; a tap point is derived**
- **Published:** DJI lists the Goggles 3's maximum video bitrate as **60 Mbps**
  with Avata 2, and says it varies with the environment. O4 Air Unit Pro:
  100 Mbps. O3 Air Unit: 50 Mbps. The DVR records **the screen** (OSD can be
  included) as MOV, 1920×1080, at most 60 fps. Spec pages are linked in
  `NATIVE_VIDEO.md`.
- **One source:** third‑eye documents the stock USB live‑view feed at roughly
  **6–7 Mbit/s, 1080p30**, not tens of Mbps.
- **Derived, from strings in the bundled `eyepiece_bridge`:** the hardware
  decoder is a **VC8000D at `/dev/vdec0`**, used through
  `duss_hal_attach_vdec`, `duss_hal_vdec_decstrm` and `duss_hal_detach_vdec`.
  Output goes to a display plane through `duss_hal_display_aquire_plane` /
  `_plane_blending_set`. The bridge's `-O plane[:M]` option ("zero‑copy
  scan‑out on the VIDEO0 plane of VOP mask M") reports a failed grab as
  "acquire VIDEO0 on vop %d: %d (**in use by live view?**)". So the stock live
  view is decoded by `vdec0` and shown on VIDEO0. The bitstream given to
  `duss_hal_vdec_decstrm` in the stock process is the natural point for a
  native tap (NATIVE_VIDEO.md path N1).
- **Not known:** which process feeds `vdec0` on stock firmware, and how the
  stream is chunked. `rotorlink survey` reads the first (read‑only).

High‑bitrate native output stays **unproven**. The `native_video` plugin is a
research entry until a stream is received and measured end to end.

## 7. Analog VRX & Internal Sparrow2 5.8 GHz SDR — **DSP/transport tested; hardware topology documented**
- **Standard 48‑channel 5.8 GHz FPV table:** `5362–5945 MHz` (`R/F/A/B/E/L`).
- **Internal Sparrow2 SoC topology (public community hardware research):**
  - Connected internally over USB 3.0 SuperSpeed (`5000 Mbps`) + `/dev/ttyS1`:
    - Stock runtime: `2ca3:1020`
    - Volatile Little Kernel stage: `18d1:d00d`
    - BootROM recovery stage: `2ca3:0040`
  - Volatile SDR transport uses USB bulk **interface 10** (`ep_out = 0x0B`,
    `ep_in = 0x8B`), streaming complex signed 16‑bit (`cs16`) I/Q at
    **`15.36`, `30.72`, or `61.44 MSPS`**.
  - **Band 4 hardware tuning envelope:** **`5470.5–5969.5 MHz`**, covering 45 of
    48 analog FPV channels (`R1–R8`, `F1–F8`, `A1–A8`, `B1–B8`, `E1–E8`,
    `L4–L8`). Lowband `L1–L3` (`5362–5436 MHz`) sit below Band 4 and use
    external USB‑OTG UVC receivers.
- **Clean‑room ROTORLINK implementation (`opendj/device/sparrow2.py`, `goggles/src/sparrow2_sdr.h`, `goggles/src/analog_vrx.h`):**
  - **Receive‑only RF firewall:** `TXDFE` transmit flags (`0x80` / `tx_enable`)
    and out‑of‑band frequencies are hard‑blocked in both Python and C11.
  - **No fabricated firmware:** ROTORLINK never ships guessed Cortex‑M7 machine code
    or flash writes. `opendj_app` opens USB `2ca3:1020` interface 10 via Linux
    `usbfs` when enumerated, decimates `15.36/30.72/61.44 MSPS -> 1.92 MSPS` via
    a Q14 LUT NCO frequency‑offset mixer + IIR DC blocker + boxcar integrator,
    runs a **256‑point Radix‑2 FFT + 48‑row thermal waterfall HUD**, demodulates
    quadrature FM NTSC/PAL video, and issues `ODJ_S2_CMD_RESTORE_DIG` on close
    (`<100 ms` switch back to stock digital mode).
  - External USB‑C OTG UVC (`/dev/video*`, skipping `/dev/vdec*`) and local TCP
    `cs16` I/Q (`127.0.0.1:1234` + `/data/local/tmp/opendj_sdr_tune.conf`) work
    in parallel and act as automatic fallbacks when `vrx_source = "auto"`.

## 8. Overlay and menu hooks — **derived from the bundled binaries**
These findings come from reading the two hooks in `opendj/assets/receiver/`
(strings, symbols and disassembly; natartos / Eyepiece, see `THIRD_PARTY.md`)
at these digests:

```
f7694142bd48a8bf3153cefcecdf2ca4b087cd1c30e1675ca3923101ea09d247  hook_overlay.so
f16e997d0623298c5a1d36cf95e25f95a38e1f559beab2c97c6bbf4bdd4c452c  hook_menu.so
```

Both tethered Sim Display and the standalone ARM64 runtime (`mod_opendj.so` +
`opendj_app` in `opendj/assets/goggles/`) build on 8a–8d.

### 8a. Back button and the long‑press exit — **derived**
`hook_overlay.so` opens `/dev/input/event0` and watches `EV_KEY` code **158**
(`KEY_BACK`). If Back is held for **1.5 s or more**, it leaves the overlay app:
it kills the overlay processes, removes its `/data/local/tmp` flag files and
restarts `dji_glasses` (visible in its shell strings). ROTORLINK's menu opens on
two *short* presses of Back, so it can never be mistaken for that exit
(`opendj/osd/input.py`, `goggles/src/opendj_app.c`).

### 8b. Stock‑UI `EVIOCGRAB` and ROTORLINK's Input Shield — **derived/checked**
`hook_overlay.so`'s `ioctl` detour inside `dji_glasses` reports success for
`EVIOCGRAB` (`0x40044590`) without passing it to the kernel, leaving
`/dev/input/event0` ungrabbed so external processes can read joystick buttons.
Previously, that meant `dji_glasses` also received every press behind an open
overlay.

Because `opendj_app` runs as a separate static ARM64 binary *outside*
`dji_glasses`'s `LD_PRELOAD` space, calling `ioctl(in->fd, EVIOCGRAB, 1)` inside
`opendj_app` (`input_shield = true`, default on) claims kernel‑level exclusive
`evdev` delivery for the duration of `menu` or `analog` overlays. `dji_glasses`
receives zero phantom button presses while an overlay is open, `opendj_app`
still honours the `1.5 s` long‑press Back emergency exit itself, and the kernel
automatically releases the grab if `opendj_app` closes or crashes.

The grab alone is not enough: `event0` (Back) is deliberately left ungrabbed so
the Back‑hold watcher keeps working, and some kernels refuse `EVIOCGRAB` to the
overlay app. So `rotorlink_overlay.so` (`goggles/src/rotorlink_overlay.c`) also
mutes DJI's UI from the inside. At load it rewrites the GOT slots through which
`dji_glasses` calls `EwBspGetKeyCommand`, `EwBspGetTouchEvent`,
`CoreRoot__DriveKeyboardHitting` and `CoreRoot__DoesNeedUpdate`
(`goggles/src/got_hook.h`). While `fb_override` or `opendj_input_mute` exists,
queued keys are drained and dropped before Embedded Wizard sees them. This used
to be done only by `hook_dji_theme.so`; the overlay no longer needs that mod,
and when both are loaded the hooks chain. `touch
/data/local/tmp/rotorlink_overlay_no_ew_hooks` and restart `dji_glasses` to
switch the overlay's hooks off.

**Leaving the overlay without a restart.** The overlay saves DJI's GUI planes
before it draws the first frame over them and copies them back on exit, then
asks Embedded Wizard for a full repaint from the UI thread (the root object is
learned in the `CoreRoot__DoesNeedUpdate` hook, the repaint is one
`CoreGroup__InvalidateArea` per main‑loop pass, three passes). `dji_glasses` is
restarted (a 2–3 s blink) only if no repaint is possible *and* DJI's UI drew
while it was covered, because then the saved pixels would be out of date.

**A crashed overlay app.** `opendj_app` writes `pid=<n>` into `fb_override`
and `opendj_input_mute`. Once a second the overlay checks that owner with
`kill(pid, 0)`; if the process is gone it restores DJI's UI and lifts the mute.
Holding Back for 1.5 s does the same by hand, also when only the mute file is
left.

*Checked on a host against a stand‑in UI that calls the same imports through its
GOT (`companion/tests/test_overlay_ui_isolation.py`); not yet checked on
goggles, where it depends on `dji_glasses` importing those four symbols.*

### 8c. The double‑buffered `fb_shared` layout — **derived from `inject_thread_fn` (`0x36fc`–`0x3950`)**
`/data/local/tmp/fb_shared` is **16,588,864 bytes**: a **64‑byte (`0x40`) header**
(`uint32_t counter` at offset `0`) followed by two `1920×1080×4` (`8,294,400`‑byte)
frame slots:

- `(counter & 1) == 0` reads slot 0 at offset `0x40`;
- `(counter & 1) == 1` reads slot 1 at offset `0x40 + 8,294,400`;
- `/data/local/tmp/fb_override` must exist while the overlay is active; removing
  `fb_override` and touching `/data/local/tmp/fb_stop` triggers `overlay_cleanup`
  and repaints `dji_glasses`.

Pixels with `A == 0` pass through transparently to the hardware `VIDEO0` plane
underneath (`goggles/src/fb_overlay.h`).

### 8d. The menu‑entry ABI of `hook_menu.so` — **derived from `mod_zuim_eyepiece.so` (`0x1494`)**
Used by `goggles/src/mod_opendj.c` (built freestanding with `-nostdlib -fPIC
-shared -Wl,-Bsymbolic`, zero `DT_NEEDED`):

- A mod is loaded by `natartos_loader.so` and gets `natartos_mod_register(resolver)`
  where `void *(*resolver)(void *handle, const char *sym)` resolves
  `resolver(NULL, "natartos_menu_register")`.
- `int natartos_menu_register(const entry *e)` takes a **56‑byte**
  `struct { const char *id, *title, *subtitle, *icon, *command; void *reserved; int32_t order, _pad; }`.
  There are at most **8** slots, 1192 bytes each. The call returns **−2** when
  the slots are full and **−1** on bad arguments. Slots are kept sorted by
  `order`, and registering an existing `id` updates that slot. `mod_opendj.so`
  registers `"ROTORLINK Menu"` (`order = 205`) and `"Analog VRX"` (`order = 206`)
  ahead of Eyepiece (`order = 210`).
- Entries are added to the stock **More** menu
  (`MxBindableAbstractMenu_AddItemFromData`). Choosing one runs
  `system(command)` inside `dji_glasses`. The `reserved` pointer is unused.
- Icons are **NC01** files: magic `"NC01"`, u32 width and u32 height
  (1..256, little‑endian), then RGBA (`opendj_menu.rgba` and
  `opendj_analog.rgba`, 64×48 = 12,300 bytes).

A struct layout is exactly what changes between hook versions; `deploy_standalone`
verifies that `hook_menu.so` and `hook_overlay.so` match their pinned SHA‑256
digests before enabling `mod_opendj.so`.

### 8e. Base DJI UI theme hook (`hook_dji_theme.so`) — **host‑tested; firmware layout checked at run time**
`goggles/src/hook_dji_theme.c` themes DJI's own UI in RAM, adds the Display /
More rows and swaps the UI font. Three parts of it depend on things the hook
cannot see, and each is built to fail towards the stock UI.

**Recolouring (`dji_theme_engine.h`).** The hook sees pixels, not widgets, so
the theme is a per‑pixel mapping. It is one continuous projection rather than a
set of colour classes: brightness `V = max(r,g,b)` is never raised, chroma is
clamped between the neutral tint (panel tint for dark pixels, text tint for
bright ones, cross‑faded) and the accent, hue depends on `(V, chroma)` only,
and `V` is limited to the brightness of the text colour (neutrals) or the accent
(saturated pixels). Stock white lands exactly on the text colour, a highlight at
least as saturated as the accent lands exactly on the accent, black stays
black. Two properties follow and are tested for every preset and for random
custom colours (`tests/test_dji_ui_theme_robustness.py`):

- a second pass returns the same bytes (Embedded Wizard reports one bounding
  rectangle for several redrawn regions, so pixels are handed in more than
  once), for opaque and for premultiplied pixels;
- neighbouring input colours give neighbouring output colours (at most a few
  levels per input step), so gradients and anti‑aliased icon rims are tinted
  evenly. The earlier classifier switched tint at luma / chroma thresholds,
  which showed as bands in gradients and as stock‑coloured rims on icons.

Red and amber flight alerts keep their colour (`WARNINGS=1`). On premultiplied
pixels the alert test scales its thresholds by alpha instead of dividing the
pixel by it; dividing a faint rim pixel made UI yellow test as "red" on some
pixels and not on their neighbours. `opendj/dji_ui/presets.py` is a bit‑exact
mirror, so the PC preview shows what the goggles draw. It is still a per‑pixel
mapping: a stock element that happens to use an alert colour for something
else keeps that colour.

**UI font.** Embedded Wizard loads and caches glyphs from the font file while
`dji_glasses` starts, and no font‑cache entry point of `libew_gls.so` has been
confirmed, so a font cannot be swapped inside a running UI. The hook makes the
change apply itself instead:

- the font is pinned per UI process at the first stock‑font open; later opens
  get the same font, so one UI never shows two fonts;
- when the configured font (after the 7‑gate SFNT check) differs from the
  pinned one, the hook waits `1.5 s` after the last change, never acts while
  `fb_override` or `opendj_input_mute` exists, writes `rotorlink_restart`
  (`ui_font_reload`, no crash strike) and sends itself `SIGTERM`.
  `rotorlink_inject.sh` relaunches the UI with the new font. Stepping through
  the list therefore causes one reload, after the pilot stops, and switching
  back cancels it;
- this happens only if the hook's parent is the pid in
  `/data/local/tmp/rotorlink_inject.pid`. Otherwise nothing is killed and the
  font applies at the next UI start;
- the same path covers a font set from the standalone menu or the PC app, and
  a font on an SD card that was mounted after the UI started;
- the dirty file carries `UI_FONT_APPLY=hook`, which stops the `opendj_app`
  daemon from restarting the UI on every selector step as it did before.

**Embedded Wizard object layout.** The menu injection reads and writes fields
of `MxBindableAbstractMenu` / `MxBindableMenuItemData` at offsets taken from
firmware `10.00.67.17` (`+584` data source, `+32` value, `+40` icon,
`+48..+127` outlets, `+128` / `+136` caption and subtitle). Before using any of
them the hook now checks that the layout still holds:

- memory is read through a pipe (`write()` returns `EFAULT` instead of the
  process taking `SIGSEGV`), so a moved field cannot crash `dji_glasses`;
- objects are identified by class: `EwCastObject` against
  `__vmt_MxBindableMenuDataSource` / `__vmt_MxBindableMenuItemData` /
  `__vmt_MxBindableAbstractMenuItemValue` when `libew_gls.so` exports them,
  otherwise by a readable class table that starts with the same word as every
  other resolved class table;
- if the menu's data source is not at `+584`, it is searched by class within
  ±160 bytes and used only when exactly one candidate is found (the offset is
  logged and remembered);
- a row is cloned only if its outlet block holds pointers or nothing, its
  caption / subtitle slots hold strings and its icon is a `ResourcesBitmap`;
  custom More icons are built only if a stock icon confirms the
  `ResourcesBitmap` fields;
- on any refuted check the stock menu is left exactly as DJI built it and one
  line per kind of failure goes to `/data/local/tmp/rotorlink.log`
  (`EW layout check failed (...)`). Theme colours and fonts keep working.

This turns "a future firmware could crash or corrupt the menu" into "a future
firmware shows the stock menu and says why in the log". It cannot make the rows
appear on a firmware whose layout really changed beyond the data‑source
offset; that still needs new offsets.

## 9. Freestanding Bionic API 28 `LD_PRELOAD` Guard & Render Watchdog — **derived/checked**
On Android Bionic API 28, calling `libc` `stdio`, `pthread`, or `opendir`
routines inside early `LD_PRELOAD` / `dlopen` init paths inside `dji_glasses`
risks re‑entering Bionic linker or stdio locks.

- `goggles/src/bionic_guard.h` (compiled into `mod_opendj.so` with `-nostdlib`
  and zero `DT_NEEDED`) executes **100% raw ARM64 Linux syscalls (`svc #0`)**:
  `faccessat` (`53`), `mkdirat` (`34`), `openat` (`56`), `flock` (`32`),
  `read` (`63`), `pwrite64` (`68`), `fsync` (`82`), and `close` (`57`).
- Before registering any More‑menu hooks, `odj_bionic_guard_enter()` checks SD
  / `/data/opendj` `OPENDJ_DISABLE` kill‑switches using fixed path probes (no
  `opendir`), acquires `LOCK_EX` on `/data/local/tmp/opendj_boot/mod_strikes`,
  increments + `fsync`s the strike byte (`'0'..'4'`), and **refuses to load** once
  strikes reach `4` (`'4'`), leaving `dji_glasses` completely unhooked.
- `opendj_app` writes `0` back to `mod_strikes` once its daemon and render loop
  run cleanly, and updates `/data/local/tmp/opendj_health` on every rendered
  frame; if `fb_override` stays up with a stale `opendj_health` timestamp
  (`> 5 s`), the daemon automatically clears `fb_override`, touches `fb_stop`,
  and releases `/data/local/tmp/opendj_input_mute` to self‑heal the DJI UI.

## 10. Double‑SHA‑256 Partition Backup & 9‑Gate Safe Restore — **derived/checked**
`opendj/device/backup.py` enumerates `/dev/block/by-name` + `blockdev --getsize64`
(skipping `userdata` by default for privacy and storing only a salted SHA‑256
device‑serial fingerprint in `manifest.json`), hashes each block device on the
goggles *before* and *after* streaming `dd` to detect mid‑read mutations, and
enforces 9 sequential gates on restore (consent, local SHA‑256, model match,
same‑unit serial fingerprint, dm‑verity `/system` blocklist, exact byte size,
`/vendor` RO remount, `/data/local/tmp` staged on‑device SHA‑256 check prior to
`dd`, and post‑write read‑back SHA‑256 verification).

---

## What is NOT yet verified on real hardware
Honesty matters for a tool that writes to a device:

- The device‑side install/uninstall chain, partition backup/9‑gate restore,
  Goggles N3 volatile deploy, Sparrow2 wideband decimation/FFT, and Bionic crash
  guard are validated against **faithful test harnesses** (`tests/fake_adb.py`,
  `tests/test_backup.py`, `tests/test_sparrow2_and_n3.py`,
  `tests/test_goggles_native.py`).
- The PC‑side protocol + encoder are validated against a **real FFmpeg** and a
  localhost `FakeReceiver`.
- The Base DJI UI theme hook (recolour projection, automatic UI‑font reload,
  Embedded Wizard layout checks, §8e) is validated on a host build against a
  mock Embedded Wizard runtime. Whether `libew_gls.so` exports `EwCastObject`
  and the two class tables on a given firmware, and how the new tint looks on
  the real panels, has not been seen on hardware.
- **End‑to‑end smoke tests on physical Goggles 3 (`01.00.1600`) and physical
  Goggles N3 (`01.00.0900`) hardware** should still be treated as hardware
  bring‑up: run `rotorlink check` and `rotorlink backup create` first, watch the log,
  and use `uninstall` (or power‑cycle on N3) to revert.

### Bring‑up on a new firmware: `rotorlink check`
`rotorlink check` (`opendj/device/check.py`) is read‑only: `getprop`, `getenforce`,
`/proc/iomem`, a `dd` *from* `/dev/mem`, and `devmem` reads. A test pins every
command it sends to that list. It reports:

- every `getprop` property that looks like a firmware version (the exact one is
  not pinned down yet; if they disagree, ROTORLINK treats the version as unreadable
  and refuses to install);
- the scan region (`Kernel data` from `/proc/iomem`, or the fallback window
  when it is unreadable or masked), how much was read, and every candidate;
- the 4 bytes at each candidate, at every table address and at the unverified
  address;
- the verdict an install would reach: `READY` (one write, at the address
  shown), `ALREADY-PERMISSIVE`, or `REFUSE` with the reason.

A firmware can go into `KNOWN_BUILDS` once `check` on it shows exactly one scan
candidate, that candidate reads as enforcing, and an install there switched
SELinux and back cleanly.

Scanner limits worth knowing: the whole region must be read (a short read is
refused, not searched), and the region is taken from `/proc/iomem` when it is
readable. Before this, a fixed 4 MB minimum made it refuse every `Kernel data`
region smaller than that, and kernel data regions are often smaller.

### Bring‑up for opt‑in boot persistence: `rotorlink boot check`
`opendj/device/boot.py` and `opendj/assets/boot/opendj_boot.sh` implement opt‑in
startup via `/vendor/etc/init/opendj_boot.rc`, guarded by Back‑button startup
bypass (`0x009e` on `/dev/input/event0`, §8a), `OPENDJ_DISABLE` on microSD, a
pinned firmware/kernel check, and a 2‑strike pre‑`/dev/mem` boot‑loop counter.

- **Status:** `BOOT_VERIFIED_BUILDS` is **empty (`{}`)** until validated on
  physical Goggles 3. `enable_boot()` refuses before any write on unverified
  builds; every shell path and safety gate is unit‑tested under `/bin/sh`
  (`tests/test_boot_persistence.py`).
- **To validate a firmware build:** run `rotorlink boot check` (read‑only; pinned
  by test) on physical goggles to record `/vendor/etc/init` presence,
  `/vendor/bin/sh`, `/dev/input/event0`, mounted SD paths, and existing vendor
  `seclabel` contexts, confirm which root vendor init `seclabel` may access
  `/dev/mem` at boot, and only then add a `BootSpec` entry to
  `BOOT_VERIFIED_BUILDS`.

# Safety, warranty, and recovery

**Read this before installing anything.** ROTORLINK enables developer features on
your **DJI Goggles 3 (`ZV902`)** and **DJI Goggles N3 (`ZV300`)** and runs
community plugins on them. It is designed to be careful and fully reversible,
but you are modifying hardware you own, at your own risk.

---

## ⚠️ Warranty
Enabling developer mode and running third‑party software on the goggles **may
void your warranty**. ROTORLINK is free software provided **with no warranty of any
kind** (see `LICENSE`, AGPL‑3.0, sections 15–16). Neither ROTORLINK nor the upstream
projects it builds on are affiliated with or endorsed by DJI.

## What ROTORLINK changes — and what it never touches
ROTORLINK makes the **smallest, most reversible** change that works.

| Change | Where | Reversible? |
|--------|-------|-------------|
| Enable developer mode (ADB on Goggles 3) | DJI's own service‑mode DUML command over USB (`zv902` only; never sent to Goggles N3) | yes — it is a device mode, not a flash |
| Receiver + hooks + loader (Goggles 3) | `/vendor/rotorlink/…` | yes — removed on uninstall. The files stay across reboots but do nothing until started |
| Standalone Runtime on Goggles N3 (`e3t_zv300`) | **volatile `/data/local/tmp/opendj/` only** (zero `/vendor` writes) | yes — cleared on uninstall or power‑cycle |
| Watchdog, 4‑strike Bionic guard & state | `/data/local/tmp/…` | yes — temporary storage, cleared |
| SELinux `enforcing` byte → permissive | kernel RAM, via `/dev/mem` | yes — restored on exit, and on reboot regardless |
| On‑goggles Standalone Runtime on Goggles 3 (Menu, OSD / Font Engine, Analog VRX, picture‑in‑picture window) | `/vendor/rotorlink/{mods/mod_opendj.so,apps/opendj/opendj_app,icons/…}` + `/data/opendj/` (and optional microSD `/OPENDJ/`) | yes — removed on uninstall (`rm -rf /data/opendj` + `/vendor/rotorlink/…`); microSD `OPENDJ_DISABLE` disables immediately |
| Internal Sparrow2 5.8 GHz Analog SDR | volatile RAM + USB 3.0 bulk interface 10 (`2ca3:1020`, Band 4 receive‑only) | yes — `<100 ms` `MODE=DIGITAL` restore on exit; power‑cycle always boots 100% stock radio flash |
| `rotorlink backup create`, `rotorlink backup verify` | PC backup folder (`manifest.json` + `SHA256SUMS.txt` + `*.img`); **reads only** on the goggles | n/a |
| `rotorlink backup restore --yes` | explicit disaster‑recovery restore of allowlisted partitions (`vendor_a/b`, `boot_a/b`, …) | guarded by **9 sequential safety gates** (below); never touches `system_*` |
| Picture‑in‑picture from the PC, live bitrate, capture devices | **this PC only** (`config.json`) | yes. Nothing is written to the goggles |
| Picture‑in‑picture drawn by the goggles | four settings in `/data/opendj/config.json` (synced only to goggles that already run the standalone runtime; the plugin adds no program) + temporary files `/data/local/tmp/rotorlink_pip`, `opendj_pip.*` | yes — switch it off, uninstall, or power‑cycle |
| `rotorlink survey`, `rotorlink check`, `rotorlink analog probe` | nothing: reads only | n/a |
| `rotorlink native …` | nothing on the goggles: analyse files, read a TCP port, serve one on this PC | n/a |
| Third‑party plugins | only what the plugin does, after you trust it: on the goggles, only `/data/local/tmp/opendj-plugins/<id>/` (enforced); on the PC, its folder, `plugin-data/<id>/`, `trusted_plugins.json` | its uninstall must undo it; untrust stops it running |

ROTORLINK **never**:

- writes to **`/system`** (`system_a` / `system_b` are dm‑verity protected and
  blocked even in explicit partition restore);
- flashes, downgrades, or modifies **firmware**, the **bootloader**, or any
  **partition** during plugin install, start, stop, or uninstall;
- enables RF **transmit (`TXDFE`)** on the internal Sparrow2 5.8 GHz radio —
  both Python (`sparrow2.assert_receive_only_command()`) and C11
  (`odj_s2_firewall_ok()`) permanently enforce receive‑only Band 4 operation
  (`5470.5–5969.5 MHz`) and never flash radio partitions;
- applies a Goggles 3 kernel physical address (`0x017B6648`) to a Goggles N3
  headset (`firmware.address_for()` strictly scopes known addresses by product);
- widens its own permissions beyond the one SELinux byte it needs.

## Partition Backup & 9‑Gate Safe Restore
Before modifying `/vendor` on Goggles 3, run **Goggles › Back up partitions**
(or `rotorlink backup create`). Backup is 100% read‑only on the headset:

- Hashes every block device on the goggles **before** and **after** reading, and
  verifies the streamed image hash on your PC so a mid‑read mutation or USB
  glitch aborts cleanly.
- Skips `userdata` by default for privacy and stores only a **salted SHA‑256
  fingerprint** of the headset serial number (never your raw serial in plain
  text).

If you ever run `rotorlink backup restore <DIR> --partitions vendor_a --yes`,
ROTORLINK requires **all 9 gates** to pass before a single byte touches flash:
1. Explicit confirmation (`--yes`).
2. Local `manifest.json` + `SHA256SUMS.txt` + image SHA‑256 verification.
3. Exact supported headset model match (`e3t_zv902` vs `e3t_zv300`).
4. Same‑unit cryptographic serial fingerprint match (cross‑unit restores are
   refused).
5. Protected blocklist & allowlist (`system_a/b`, `bootloader`, `persist`,
   `efs`, `nvram`, `cal` are permanently blocked).
6. On‑device partition node existence and exact `blockdev --getsize64` byte‑size
   match.
7. Mounted `/vendor` automatically remounted read‑only (`ro`) before writing.
8. Image staged in `/data/local/tmp/` and SHA‑256 verified **on the goggles**
   before `dd` runs (a USB transfer glitch never touches flash).
9. Post‑write `fsync` + full on‑device read‑back SHA‑256 verification.

## Firmware lock‑in — the honest version
ROTORLINK does **not** flash firmware, so it does not downgrade you or lock you to a
version. Two real caveats:

1. **Service mode is firmware‑dependent.** The enable path and the SELinux
   address are specific to the firmware you are on. A future DJI firmware update
   could change or close them, after which a given ROTORLINK version might not work
   until it is updated. That is a loss of the *feature*, not damage to the
   device.
2. **No verified SELinux address exists for Goggles 3 `01.00.1600` or Goggles N3
   `01.00.0900`.** On them, ROTORLINK finds the address by scanning kernel memory
   for the `selinux_state` struct shape and writes **only** if it finds exactly
   one match that reads back correctly. If it is unsure, it refuses. See `RE.md`.
3. **Installs only on known firmware.** ROTORLINK installs on Goggles 3
   `01.00.1600` / `01.00.1400` and Goggles N3 `01.00.0900`. Any other version,
   or one it cannot read clearly, is refused before anything on the goggles
   changes. `Uninstall` stops the receiver and brings back the stock UI on any
   firmware. Removing `/vendor` files on Goggles 3 needs the SELinux write, so
   `Uninstall` makes it only on supported versions (or with explicit
   `--unverified-firmware`); on Goggles N3, files live in `/data/local/tmp/opendj/`
   and vanish automatically on power‑cycle.

## Standalone on‑goggles runtime: menu, font packs, Bionic guard & Analog VRX
ROTORLINK supports both PC‑composited overlays during tethered Sim Display
streaming and a **standalone ARM64 on‑goggles runtime** (`mod_opendj.so` +
`opendj_app`) that runs directly on the headset after unplugging the USB cable
([`MENU_AND_FONTS.md`](MENU_AND_FONTS.md), [`ANALOG_VRX.md`](ANALOG_VRX.md)):

- **Untethered operation & watchdog lifecycle:** During `/vendor` deployment on
  Goggles 3, the temporary USB dead‑man watchdog guards the SELinux transition.
  Once `dji_glasses` (with `mod_opendj.so`) and `opendj_app daemon` come up
  healthy, the USB tether watchdog is cleanly disarmed so unplugging the PC
  leaves the More‑menu entries (**ROTORLINK Menu**, **Analog VRX**), the
  `2× Back` shortcut and the picture‑in‑picture window active in the field.
  This lasts for one power session: after a power cycle the files are still
  there, but nothing is loaded until the goggles are connected and the plugin
  is installed again (boot persistence stays refused until a firmware is
  hardware‑verified).
- **The `2× Back` shortcut only listens.** `opendj_app daemon` reads the
  buttons without `EVIOCGRAB` and without muting DJI's UI, so every press still
  reaches the stock UI. It opens the menu only when the On‑goggles Menu plugin
  is installed, the shortcut is on (`rotorlink menu gesture off` switches it
  off) and `rotorlink_overlay.so` is alive in `dji_glasses`; it ignores presses
  while a full‑screen ROTORLINK picture is up and for 0.8 s afterwards.
- **Picture‑in‑picture on the goggles** (`opendj_app pip`,
  [`PIP_AND_BITRATE.md`](PIP_AND_BITRATE.md)) draws one small window over
  DJI's live view and takes no input. It runs only while it is switched on,
  the PiP plugin is installed and the compositor is alive. It opens a camera
  only if the source is "USB‑C camera", only a `uvcvideo` device (never the
  goggles' internal capture nodes), and releases it while a full‑screen
  ROTORLINK picture is up. If the window's writer dies, the compositor erases
  the window and asks DJI's UI to repaint.
- **Freestanding Bionic API 28 Crash Guard & Self‑Healing Watchdog:**
  `mod_opendj.so` uses raw ARM64 syscalls (`goggles/src/bionic_guard.h` — zero
  `libc` / `pthread` / `dirent` calls) with `flock`‑locked strike counting
  (`/data/local/tmp/opendj_boot/mod_strikes`). Four startups that fail to reach
  a healthy render loop automatically disarm `mod_opendj.so` so `dji_glasses`
  runs unhooked. In addition, `opendj_app daemon` watches the render heartbeat
  (`/data/local/tmp/opendj_health`) and automatically tears down an overlay
  that has not drawn for 15 seconds.
- **Stock‑UI Input Shield (`EVIOCGRAB`):** While `opendj_app` displays the Menu
  or Analog VRX (`input_shield = true`, default on), it holds kernel
  `EVIOCGRAB` on `/dev/input/event0` so joystick navigation cannot click hidden
  stock DJI controls underneath. Holding **Back** (`1.5 s`) or closing/crashing
  `opendj_app` immediately releases the grab and returns control to DJI's UI.
  Keys the grab cannot cover (Back itself, or everything where the kernel
  refuses the grab) are dropped inside `dji_glasses` by `rotorlink_overlay.so`
  while the overlay is up; this does not depend on the DJI Base UI theme mod.
  If the overlay app dies, the overlay notices within about a second, puts
  DJI's UI back and lifts the mute ([RE.md §8b](RE.md)).
- **Zero `/system` touches:** Standalone config, button bindings, and synced
  `opendj-font/1` PNG font packs live in `/data/opendj/` (or volatile
  `/data/local/tmp/opendj/` on N3), with automatic read‑only discovery of
  `/OPENDJ/config.json` and `/OPENDJ/fonts/` on a microSD card. Putting
  `OPENDJ_DISABLE` on the microSD card immediately disarms ROTORLINK without a PC.

## Research & radio safety: survey, native video, analog
- **`rotorlink survey` and `rotorlink analog probe` only read.** Every `survey`
  command comes from a fixed read‑only whitelist enforced right before send
  (`getprop`, `ls`, `cat`, `grep`, `find`, `ps`, …; pipes only; no redirection
  except `2>/dev/null`; no `find -exec` or `-delete`). Serial numbers are
  redacted from survey reports.
- **Native video** is PC‑side today. The goggles‑side tap described in
  NATIVE_VIDEO.md (path N1) does **not** exist. If it is ever built, it has to
  meet the rules written there before anyone flies with it: never block the
  decoder, never change the bitstream, off unless asked, ground‑tested first,
  no radio changes.
- **Analog VRX (`analog_vrx`)** tunes the 48‑channel 5.8 GHz analog table
  (`5362–5945 MHz`, bands `R/F/A/B/E/L`) across internal volatile Sparrow2
  Band 4 SDR (`5470.5–5969.5 MHz`, USB `2ca3:1020` bulk interface 10, TXDFE
  hard‑blocked, `<100 ms` digital restore on close), external USB‑OTG UVC
  capture sticks (`/dev/video*`, skipping `/dev/vdec*`), and local TCP I/Q SDR
  bridges (`127.0.0.1:1234` + `/data/local/tmp/opendj_sdr_tune.conf`). Never
  ships guessed radio firmware or flash writes (`ANALOG_VRX.md`).
- **Picture‑in‑picture** stops by itself when the stream stops. A camera is
  never left running unseen.

## Third‑party plugins
ROTORLINK is a plugin platform, so other people's code can run in it. The rules
([`PLUGINS.md`](PLUGINS.md#what-plugins-may-not-do)):

- **Nothing runs until you trust it.** An untrusted plugin is listed, but not
  even its imports run. Trust is pinned to the plugin's files (or its package
  version). It lapses when they change, until you look at it again.
- **Its goggles access is guarded.** Before anything is sent, the connection a
  third‑party plugin gets refuses:
  - `/system`, `/vendor`, `/odm`, `/product`;
  - partitions and `/dev/mem`;
  - SELinux, mounts, reboots, flashing, kernel modules, package changes,
    persistent properties;
  - DJI's own processes;
  - any file write outside its own scratch folder.
- **It cannot change ROTORLINK's own picture.** Its overlay layers are its own:
  it cannot replace or hide the menu, the readouts or the PiP. Its readout
  keys are prefixed with its id, and it gets at most two short OSD lines.
- **It is not a sandbox.** A Python plugin runs with your rights on your PC.
  The guard catches mistakes, not malice. Trust a plugin only if you trust its
  author, or have read it.
- **No radio changes and no firmware flashing**, in plugins too. ROTORLINK will
  not list or promote a plugin that breaks these rules.

## The SELinux write — why it's safe
This is the one delicate step. Every gate from the upstream project is kept
(`opendj/device/selinux.py`):

- **Address provenance.** Verified table entry, or a structural scan that must
  return *exactly one* candidate. Never a guess.
- **Read before write.** The bytes are read first and must read as *Enforcing*.
  If they already read permissive, nothing is written.
- **One write, then read back.** Exactly **one** single‑byte write. It is read
  back; a mismatch **blocks every further write in the session** and tells you to
  power‑cycle. ROTORLINK does not retry a write that didn't take.
- **Confirmed by the kernel, or put back.** If `getenforce` never reports
  permissive after the write, the byte may not be the SELinux switch, so ROTORLINK
  writes the original value back (read‑back checked) instead of leaving it.
- **Cache coherency.** A few MB of memory are touched between polls to evict the
  stale cache line, so `getenforce` reflects reality.

Because it is a single byte in RAM, **a reboot or power‑cycle always restores
enforcing**, even if ROTORLINK never gets to clean up.

## Fail‑safe: the dead‑man watchdog
Before the SELinux byte is written, ROTORLINK starts a watchdog **on the goggles**
and hands it the restore value. If the PC crashes, the app is killed, or the USB
cable is pulled mid‑session, the watchdog restores stock behaviour on its own.

While the Companion runs it sends the watchdog a keep-alive every few seconds,
from the end of a successful install until you press `Stop` (so waiting before
pressing `Start` is fine). `Uninstall` restores stock immediately. After `Stop`,
closing the app, a crash or a pulled cable, the keep-alive stops and the
watchdog returns the goggles to stock on its own within about 20–45 seconds.

A reboot does the same in the default **session-only mode**: the SELinux byte,
the loader and the receiver live in memory only. The files stay on `/vendor`,
so the next `Start` re-arms the goggles (watchdog, SELinux, receiver) **without
rewriting any file**, and a repeat `Install` only writes to `/vendor` if a file
is missing or changed. If the files are out of date, `Start` refuses before
changing anything and asks for `Install`. Nothing runs at boot unless you
explicitly opt in (below).

## Startup modes: USB auto-rearm vs. opt-in boot persistence

ROTORLINK offers two convenience options in **Startup & Persistence** (`rotorlink boot`),
while keeping manual session-only mode as the default:

1. **PC USB auto-rearm (`rotorlink boot auto-rearm on` / `rotorlink watch`):**
   - Keeps the goggles **100 % stock on every reboot** (nothing runs at boot).
   - When an already-installed Goggles 3 is plugged into USB, the Companion
     wakes up the receiver in RAM (`write_vendor=False` — never touches
     `/vendor`) and optionally starts the stream (`--stream on`).
   - Edge-triggered once per plug-in: clicking `Stop` or hitting an error never
     loops until you unplug and reconnect.

2. **Opt-in on-goggles boot persistence (`rotorlink boot enable`, gated):**
   - Writes `/vendor/rotorlink/opendj_boot.sh`, `/vendor/rotorlink/boot.conf`, and
     `/vendor/etc/init/opendj_boot.rc` (**never** `/system`) so the loader, More
     menu entry and Sim Display receiver start automatically after
     `sys.boot_completed=1`.
   - **Gated on hardware verification (`BOOT_VERIFIED_BUILDS`):** `enable`
     refuses before any write until `rotorlink boot check` on physical hardware
     confirms the `/vendor/etc/init` SELinux label and shell path for that
     exact firmware (`RE.md`).
   - **Three standalone goggles-only recovery switches (no PC required):**
     - **Hold Back during startup** (~3 s window on `/dev/input/event0`,
       `KEY_BACK = 0x009e`) to skip ROTORLINK for that boot and enter stock mode.
     - **MicroSD kill-switch:** put an empty `OPENDJ_DISABLE` (or
       `OPENDJ_DISABLE.txt`) file on a microSD card to skip *and* permanently
       disarm boot start.
     - **Firmware lock + 2-strike boot-loop guard:** `boot.conf` pins the exact
       product, firmware and `uname -r` (any DJI update disarms before
       `/dev/mem` is touched), and `/data/local/tmp/opendj_boot/strikes` is
       incremented + `sync`ed *before* the SELinux write (aborting if
       unwritable). Two startups that fail to stay healthy for 30 s permanently
       disarm boot start.
   - `rotorlink boot disable` (or `Uninstall`) removes the boot hook and restores
     stock `enforcing` mode.

Closing the app while an `Install`, `Uninstall` or `Start` is still running
asks first (the default is to keep the app open): the work would stop
part-way, and during `Uninstall` the watchdog is already retired. If you close
anyway, power‑cycle the goggles, then run the operation again.

`/data/local/tmp` is shared with every app on the goggles, so ROTORLINK never acts
on a process ID read from a file there. It finds its own loader loop by its
command line (as the watchdog does), stops it itself, and creates the loop's
PID file empty, as root, before starting it. If another program already holds
that file, the receiver is not started.

## Uninstall leaves the device clean
`Uninstall` (GUI, dashboard, or `rotorlink uninstall sim_display`):

1. retires the on-goggles watchdog, then stops the receiver, the loader's
   restart loop and the loader (so the modified UI cannot come back),
2. removes the adb port forward and ROTORLINK's files in `/data/local/tmp`,
3. removes everything under `/vendor/rotorlink` (only if something is there, and
   only on a supported firmware: this is the step that needs the SELinux write),
4. restores SELinux to **enforcing**.

With nothing on `/vendor`, `Uninstall` changes no kernel memory at all. It
reports the goggles clean only after the kernel itself reads back as
**enforcing**; if it cannot confirm that, it says so and asks for a
power‑cycle, which always restores it.

Tests assert that after uninstall no `/vendor/rotorlink` files remain and SELinux
is enforcing again, and that an uninstall that cannot confirm both says so.

## Multiple goggles & wrong models
- If **two** Goggles 3 are on USB and you didn't pick one, ROTORLINK refuses rather
  than guess (`TwoGoggles`).
- A DJI device on USB gets the "enable developer mode" packet only once it is
  confirmed as a Goggles 3, by its USB name or its answer to an identity
  request. Anything else, including a device that does not answer, gets
  nothing beyond that identity request. After that, adb must also report
  `e3t_zv902` (`UnsupportedModel` / `VendorRefused`: the model gate).

## If something goes wrong
- **Picture is frozen or the app died:** unplug and replug, or power‑cycle the
  goggles. The SELinux byte resets on reboot; the watchdog restores stock.
- **ROTORLINK said "power the goggles off and on":** a SELinux read‑back failed and
  ROTORLINK stopped writing on purpose. Power‑cycle, then try again.
- **Goggles behaving oddly after use:** run `Uninstall`, then power‑cycle.
  A **factory reset** from DJI's own menu probably does **not** remove ROTORLINK's
  files: it normally clears user data, not `/vendor`. They are inactive after a
  reboot either way. If the Companion can no longer reach the goggles,
  re‑installing the firmware with DJI Assistant 2 should replace `/vendor`
  (not yet tested with ROTORLINK).
- **Never** unplug *during* an install if you can help it — wait for the step to
  finish or press `Stop`.

## Do this before your first run on hardware
This project has validated the full chain against a faithful fake device and the
PC pipeline against real FFmpeg, but **not yet on physical goggles on firmware
`01.00.1600`**. For the first hardware run:

1. Run `rotorlink check` first. It only reads (firmware, SELinux state, kernel
   memory) and says whether an install would write, and where, or refuse. The
   one thing it may turn on is developer mode, as `Install` does. Save its
   output (`rotorlink check --json`): it is the evidence a firmware needs.
2. If it says `READY`, install with the goggles charged and the cable in, and
   watch the log.
3. Know that `Uninstall` + power‑cycle reverts everything.

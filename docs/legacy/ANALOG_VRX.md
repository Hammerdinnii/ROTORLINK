# Analog VRX: standalone 5.8 GHz SDR, USB-OTG & FFT waterfall architecture

## Summary

- **Standalone on-goggles Analog VRX (`analog_vrx`, ARM64 native):** Runs directly on **DJI Goggles 3** (`/vendor/natartos/`) and **DJI Goggles N3** (100% volatile `/data/local/tmp/opendj/` with zero partition writes) once installed via `rotorlink install analog_vrx`. Adds **Analog VRX** to DJI's **More** menu and launches untethered in the field with no PC connected.
- **48-channel 5.8 GHz frequency tuner & sync-aware scanner:** Full 48-channel table across Raceband (`R1–R8`), Fatshark (`F1–F8`), Boscam (`A/B/E`), and Lowband (`L1–L8`) (`5362–5945 MHz`), steered by the goggles' 5D joystick (`Left/Right` = Channel, `Up/Down` = Band, `OK` = 48-ch Auto-Scan, `Hold Back 1.5 s` = instant exit to stock O3/O4 UI).
- **Live 256-point Radix-2 FFT Spectrum & 48-Row Thermal Waterfall HUD:** Real-time Hann-windowed 256-bin spectrum line, peak hold, dBm readout, and scrolling 48-row thermal waterfall rendered directly onto the `1920×1080` overlay (`goggles/src/sparrow2_sdr.h`). Toggleable live from the on-goggles menu, GUI, dashboard, or CLI (`--waterfall on|off`).
- **Four selectable RF / video input modes (`vrx_source`):**
  1. **`auto` (default):** Automatically selects the internal **Sparrow2 5.8 GHz SDR** when USB 3.0 bulk interface 10 (`2ca3:1020`, `ep 0x0B/0x8B`) is enumerated and the tuned channel is inside Band 4 (`5470.5–5969.5 MHz`), seamlessly falling back to USB-C OTG UVC (`/dev/video*`) or TCP I/Q (`127.0.0.1:1234`).
  2. **`sparrow2` (Internal 5.8 GHz Band 4 SDR):** Reads raw complex `cs16` I/Q samples at `15.36`, `30.72`, or `61.44 MSPS` over Linux `usbfs` from the headset's internal Sparrow2 baseband (`2ca3:1020`, interface 10), shifts frequency offset via a Q14 LUT NCO mixer, strips DC offset, boxcar-decimates to `1.92 MSPS`, and demodulates quadrature FM into NTSC/PAL composite video + OSD. Covers **45 of 48** standard analog channels (`R1–R8`, `F1–F8`, `A1–A8`, `B1–B8`, `E1–E8`, and `L4–L8`); Lowband `L1–L3` (`5362–5436 MHz`) sit below Band 4's `5470.5 MHz` hardware floor and use external USB-OTG UVC.
  3. **`uvc` (External USB-C OTG UVC 5.8 GHz receivers):** Captures V4L2 `YUYV` frames from `/dev/video*` (explicitly skipping hardware decoder nodes `/dev/vdec*`) across all 48 channels.
  4. **`sdr_iq` (USB-C OTG Wi-Fi / local TCP SDR bridge):** Demodulates `cs16` I/Q from `127.0.0.1:1234` and publishes live channel tune files to `/data/local/tmp/opendj_sdr_tune.conf`.

---

## Hardware & RF Safety Invariants

1. **Receive-Only TXDFE Firewall:** Both `companion/opendj/device/sparrow2.py` (`assert_receive_only_command()`, `verify_hook_image_safety()`) and `goggles/src/sparrow2_sdr.h` (`odj_s2_firewall_ok()`) permanently block any transmit (`TXDFE`) flag or out-of-band frequency (`< 5470.5 MHz` or `> 5969.5 MHz`). ROTORLINK never transmits RF in Analog VRX mode.
2. **100% Volatile RAM Radio State & `<100 ms` Digital Restore:** ROTORLINK never modifies or flashes Sparrow2 radio firmware partitions. Closing Analog VRX immediately sends `ODJ_S2_CMD_RESTORE_DIG` (`MODE=DIGITAL`, `TX_ENABLE=0`) and releases USB interface 10 in `<100 ms` so stock DJI O3/O4 digital flight works without rebooting. Power-cycling the headset always boots 100% stock DJI firmware from flash.
3. **No Fabricated Firmware Payloads:** ROTORLINK never ships guessed Cortex-M7 machine code or blind register pokes. If a verified volatile SDR hook is not active on the headset (`rotorlink analog probe`), `auto` mode stays completely passive on the internal radio and uses USB-OTG UVC / `sdr_iq`.
4. **Stock-UI Input Shield:** While Analog VRX or the ROTORLINK Menu is visible, `opendj_app` claims kernel `EVIOCGRAB` (`input_shield = true`) on the joystick / touch `evdev` nodes, and `rotorlink_overlay.so` drops whatever still reaches DJI's UI (the Back key, or everything on kernels that refuse the grab), so navigation cannot click hidden stock DJI controls underneath. Both release on exit; if the app crashes the overlay restores DJI's UI by itself within about a second.

---

## Using Standalone Analog VRX

### 1. Probe, configure & install from the PC
```bash
rotorlink analog probe                                       # read-only: inspect Sparrow2 USB 3.0 die & Band 4 state
rotorlink analog channels                                    # list all 48 5.8 GHz frequencies
rotorlink analog tune R1 --callsign PILOT1 --source auto \
    --waterfall on --input-shield on                      # configure channel, RF source, FFT waterfall & input shield
rotorlink install analog_vrx                                 # deploy ARM64 app, More-menu entry & OSD fonts
```
Once `install` finishes on Goggles 3 (or volatile session deploy on Goggles N3), **unplug the USB cable** (keep power connected on N3 so volatile RAM stays live).

### 2. Operate on the Goggles (no PC)
- Open DJI's **More** menu → select **Analog VRX** (or, with the On-goggles Menu plugin installed, double-press **Back** → **Analog VRX** → **Launch Analog VRX**).
- **Left / Right** on the 5D joystick: step Channel (`1..8`), retuning live and persisting to `/data/opendj/config.json`.
- **Up / Down** on the 5D joystick: switch Band (`Raceband R`, `Fatshark F`, `Boscam A/B/E`, `Lowband L`).
- **Press OK**: run **48-channel Auto-Scan** (weights horizontal video sync lock + carrier power so real NTSC/PAL video beats Wi-Fi bursts, renders spectrum bars, and locks onto the strongest VTX channel).
- **Short Back**: show or hide the quick-bar (it hides by itself after 10 s without input).
- **ROTORLINK Menu** (from DJI's live view, not from inside Analog VRX: double-press **Back** with the On-goggles Menu plugin installed, or **More › ROTORLINK Menu**): switch **Analog Input** (`AUTO` / `SPARROW2` / `UVC` / `SDR_IQ`), **FFT Waterfall** (`ON` / `OFF`), **Input Shield** (`ON` / `OFF`), OSD font pack, theme, or `4:3` / `16:9` aspect ratio. A double press is ignored while Analog VRX has the screen.
- **Quick-bar › Record**: records the analog picture to the microSD card (see [DVR recording](#dvr-recording-to-microsd)). The pill shows `REC mm:ss` only while frames are really being written, otherwise `REC READY`, `NO SD CARD`, `SD CARD FULL` or `SD WRITE ERROR`.
- **Hold Back (`1.5 s`)**: exit Analog VRX cleanly, restore Sparrow2 digital mode (`<100 ms`), release `EVIOCGRAB`, and return to DJI's stock O3/O4 UI.

### 3. Sparrow2 die diagnostics & volatile rescue
If an experimental volatile radio session is ever interrupted (leaving the internal radio in Little Kernel `18d1:d00d` or BootROM `2ca3:0040`):
```bash
rotorlink analog probe                 # inspect USB VID:PID, link speed, iface 10 & RF mode (read-only)
rotorlink analog rescue --reset        # clear volatile SDR state & re-bind USB to stock runtime (or power-cycle)
```

### 4. Swap settings & OSD font packs via microSD (no PC)
```bash
rotorlink analog export-sd /path/to/sdcard         # writes /OPENDJ/config.json + /OPENDJ/fonts/
```
Dropping an empty `OPENDJ_DISABLE` file onto the microSD card immediately disarms ROTORLINK without needing a PC.

---

## Internal Sparrow2 capture path & automatic recovery

The internal-radio picture used to freeze about a second after it appeared. Four separate faults caused that; each is fixed and covered by a host test.

| Fault | Fix | Where |
|---|---|---|
| A field transfer that timed out (`600 ms`) left its reply in the USB IN FIFO; the next command was sent on top of it and every later reply was read out of step, forever. | Field timeout is `1500 ms`. Any failed transfer marks the pipe dirty: the next command first drains the IN FIFO and waits for a **nonce-echoing `PING`** before anything else is sent. Three failures in a row (or `2.5 s` without a good field) close the interface, re-verify the hook, retune and reset the demodulator. | `odj_s2_usb_cmd()`, `odj_s2_usb_resync()` in `sparrow2_sdr.h`; `analog_worker_recover_s2()` in `opendj_app.c` |
| With two antennas enabled at `bw=4` the RXDFE dump clocks at `30.72 MHz` by repeating every sample, so half of all phase deltas were `0` and H-sync was twice as wide. Single-antenna `ANT3` / `RX1` also read the wrong word lane. | Fields are **always** captured with one antenna enabled (true `15.36 MSPS`, lane 0). `div` / `div12` are now *switched* diversity: a 2-subframe two-antenna RMS probe picks the stronger antenna, then the field is captured on that antenna alone. The probe runs on the first field, every 6th field and after a weak or empty field, with 12.5 % hysteresis. | `capture_active_field_window()`, `probe_diversity_pair()` in `s2_ap_hook.c` (hook generation `0x00040402`) |
| Once a frame had been decoded, scanlines with a noisy or missing sync returned early and kept the old pixels, so a fading signal looked like a frozen picture. | A row may be held for at most 2 fields; after that it is repainted from the flywheel-timed samples (noise looks like noise). `LIVE`/`LOCK` tags and frame publishing follow a sync-quality average, not RF energy, and the worker reports `NO SIGNAL` after `650 ms` without lock. | `odj_cvbs_decode_scanline()`, `odj_fm_cvbs_solid_lock()` in `fm_cvbs_demod.h` |
| When `dji.sdrs_agent_service` / the CP put the scan slots back to O4 hopping (`bw=5`), nothing restored the analog channel. | The hook remembers the tuned channel and `bw=4`, checks the L1C slots before every field and re-pins them (rate limited); the field that would have been wrong is returned empty with `ODJI_STATUS_REPIN`. `CMD_RESTORE_DIGITAL` clears the pin so stock O3/O4 is never held on an analog channel. Hooks older than generation 4 are re-pinned from the host once a second. | `l1c_repin_if_lost()` in `s2_ap_hook.c`; `odj_s2_usb_repin()` in `sparrow2_sdr.h` |

On top of that the UI thread watches the frame counter: if no new frame arrives for `800 ms` it shows `VIDEO STALLED - RECOVERING` instead of silently displaying the last picture.

OSD status tags you can see while this works: `S2 5.8G USB RESYNC...`, `S2 5.8G AUTO-RECOVERING...`, `S2 5.8G OFFLINE (RETRYING)`, `SIGNAL HOLD`, `NO SIGNAL`.

### What has and has not been verified

- **Host-verified (CI):** `goggles/src/sparrow2_hook/s2_ap_hook_hostsim.c` compiles the real hook source for the host and runs its command handlers against a simulated RXDFE dump DMA and L1C slot block (lanes, duplicated two-antenna samples, mute, DMA stall, slot reset, PING nonce, RF firewall) for both the Goggles 3 and N3 builds. `opendj_app selftest` drives the real USB transport code through cut, late and dead transfers and checks that the picture keeps refreshing through fades, lost sync and noise. See `companion/tests/test_analog_vrx_recovery.py`.
- **Not verified on hardware:** this change was developed without goggles on the bench. USB timing under real load, the two-antenna sample repetition as modelled, and how often the stock services reset the scan slots still need a flight-bench check with props off.

---

## DVR recording to microSD

Quick-bar **Record › On** writes what the analog receiver shows to the card:

- **Location:** `<card>/ROTORLINK/DVR/ANALOG_<YYYYmmdd_HHMMSS>_<band+channel>.avi` (for example `ANALOG_20261209_141502_R1.avi`). The card is the first SD root (or child of one) that is a real mount point or has a `DCIM` folder, is not RAM-backed and has at least 48 MiB free. Recordings are never written to internal storage or tmpfs.
- **Format:** Motion-JPEG in AVI, `640×480`, 30 fps, plays in VLC / mpv / ffmpeg and most editors. No audio. The decoded picture only is recorded, without the OSD or waterfall.
- **Signal loss:** the timeline keeps running. Missing fields repeat the previous picture; a lost signal is recorded as black, so the file length always matches real time.
- **Power loss:** the file header is rewritten and flushed every 2 s. Pulling the battery costs at most the last 2 s; the rest plays (it just has no seek index).
- **Long flights:** a new file is started just below 2 GB (`_01`, `_02`, … suffix). A recording is not started with less than 48 MiB free, and stops with `SD CARD FULL` once under 24 MiB remain.
- **Retune:** changing band or channel while recording finishes the file; the first picture on the new channel starts a new file tagged with that channel.

The recorder runs on its own thread, so a slow card cannot stall the picture. Its CPU cost on the goggles' SoC and the exact card mount path on each firmware have not been measured on hardware yet; if the pill shows `NO SD CARD` with a card inserted, set `OPENDJ_SD_ROOTS` to the card's mount directory and please report the path.

Developer check without goggles:

```bash
gcc -std=c11 -O2 -pthread goggles/src/opendj_app.c -o /tmp/opendj_app -lm
/tmp/opendj_app dvr-test /tmp/dvr 90        # writes a 3 s test recording and prints its name as JSON
```

---

## Bench Testing & Latency Caveats

- **Bench test with props off first:** Always measure end-to-end glass-to-glass latency and RF range on the bench before flying an aircraft.
- **Lowband `L1–L3` (`5362–5436 MHz`):** Because Sparrow2 Band 4 starts at `5470.5 MHz`, use an external USB-C OTG UVC 5.8 GHz receiver (`--source uvc` or `auto`) if you fly Lowband channels `L1–L3`.

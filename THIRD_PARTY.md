# Third-party software and attribution

ROTORLINK is distributed under **AGPL-3.0-or-later** (see [`LICENSE`](LICENSE)).
It incorporates and modifies AGPL-3.0 and GPL-3.0 software; the combined work is
therefore AGPL-3.0-or-later. This file records what the desktop Companion
(`companion/`) reuses, under which license, and — for redistributed binaries —
where the corresponding source is. The platform (`device/`, `mods/`, `host/`,
`contract/`) is a modified version of earlier free software: see [`NOTICE`](NOTICE) and
`THIRD-PARTY-NOTICES` for it.

## Primary basis of the Companion

### Shramko Goggles Link — AGPL-3.0-or-later
- Upstream: https://github.com/AndriiShramko/shramko-goggles-link
- Copyright (c) 2026 Andrii Shramko
- What ROTORLINK reuses (ported and reorganised, not copied verbatim):
  - the DUML "enable ADB" plan and CRC-8/CRC-16 definitions
    (`companion/opendj/device/duml.py`);
  - the DJI Goggles 3 device profile and `e3t_zv902` gate
    (`companion/opendj/device/profiles.py`);
  - the SELinux state reader, its `KNOWN_BUILDS` firmware table and the
    structural scanner (`companion/opendj/device/selinux.py`; read-only since
    0.5, which switches SELinux the way the platform's host code does);
  - the Eyepiece (EP) wire protocol (`companion/opendj/media/ep_protocol.py`,
    now the self-test's only);
  - the streamer and the goggles-tuned H.264 encoder arguments
    (`companion/opendj/media/streamer.py`, `companion/opendj/media/encoder.py`).

ROTORLINK 0.4 also took its `/vendor/rotorlink` deployment sequence
(`plugins/sim_display/deploy.py`), removed in 0.5 with the runtime it deployed.

## The PC Display client

`companion/opendj/media/pcdisplay.py` speaks the protocol of the platform's
`pcdisplay` mod: `mods/pcdisplay/eyepiece-rpc.proto`, from the platform's upstream and its
PC app, eyepiece-pc (AGPL-3.0-or-later).
It is written from that schema and the bridge's sources; no eyepiece-pc code is
copied.

## ROTORLINK 0.4's on-goggles runtime (removed in 0.5)

Up to `v0.4.x`, the Companion carried its own on-goggles runtime, compiled from
first-party C11 and POSIX shell source in `goggles/src/` by
`tools/build_goggles_native.py`. 0.5 replaced it with the platform and removed
the sources, the binaries and the build script; the `v0.4.x` tags keep them.
`rotorlink legacy clean` removes what it left on goggles. It consisted of:

| File | Role | First-party source |
|---|---|---|
| `rotorlink_loader.so` | Freestanding `LD_PRELOAD` mod loader for `dji_glasses` | `goggles/src/rotorlink_loader.c` |
| `rotorlink_overlay.so` | Freestanding `fb_shared` `dmabuf` compositor, picture-in-picture window layer, `EVIOCGRAB` neutralizer & 1.5 s `KEY_BACK` exit monitor | `goggles/src/rotorlink_overlay.c`, `goggles/src/pip_window.h` |
| `hook_dji_theme.so` | Embedded Wizard dirty-rect UI theme hook, FreeType font redirect & **More** menu injector | `goggles/src/hook_dji_theme.c` |
| `mod_opendj.so` | **More** menu registration module (**ROTORLINK Menu**, **Sim Display** & **Analog VRX**) | `goggles/src/mod_opendj.c` |
| `opendj_app` | Standalone ARM64 button daemon (double-Back menu, PiP supervision), OSD/menu engine, picture-in-picture window & 5.8 GHz Analog VRX | `goggles/src/opendj_app.c`, `goggles/src/pip_window.h` |
| `rotorlink_sim` | Android 9 Bionic ARM64 PIE hardware OMX receiver (`127.0.0.1:42420`; zero-copy tunnel, untunneled NV12 fallback) + 3-DOF headtracker | `goggles/src/rotorlink_sim.c`, `nv12_bgra.h`, `imu_pose.h` |
| `inject.sh` | Crash-guarded `dji_glasses` launcher under `rotorlink_loader.so` | `goggles/src/rotorlink_inject.sh` |
| `rotorlink_watchdog.sh` | Dead-man tether watchdog restoring stock UI on unexpected PC disconnect | `goggles/src/rotorlink_watchdog.sh` |

## MIT-licensed components

### OpenDJI — MIT
- Upstream: https://github.com/LAP87/OpenDJI
- Copyright (c) 2026 LAP87
- In 0.5: the Sparrow2 radio facts in `companion/opendj/device/sparrow2.py` (USB
  stages, Band 4 range, TXDFE receive-only ranges).
- What ROTORLINK 0.4's runtime (`goggles/`, removed in 0.5) incorporated and adapted:
  - Volatile Sparrow2 AP Cortex-M7 ITCM `usb0bulk10` SDR hook & linker script
    (`goggles/src/sparrow2_hook/s2_ap_hook.c`, `goggles/src/sparrow2_hook/s2_ap_hook.ld`,
    and compiled RAM blobs in `goggles/src/sparrow2_hook_blobs.h`), including on-chip
    `CMD_IQ_FIELD_FM_S8` (`1 B/sample`) discriminator, 2-antenna per-field diversity,
    `DMA_ZERO` detection, and `TXDFE` (`0x52080000..0x5209ffff`) hardware receive-only
    enforcement;
  - Volatile BootROM `brload` (`2ca3:0040`) → Little Kernel (`18d1:d00d`) `/dev/ttyS1`
    staging, `L1C` Band 4 `5470.5–5969.5 MHz` expansion, startup ping resynchronization,
    and `ODJI_MAGIC` USB 3.0 `RXDFE` I/Q & `FM-S8` capture/scan protocol
    (`goggles/src/sparrow2_sdr.h`);
  - Real-time NTSC/PAL FM-CVBS composite video & quadrature color demodulator
    (`goggles/src/fm_cvbs_demod.h`);
  - DJI `OMX.dji.video_decoder.{avc,hevc}.vc8000d` → `OMX.dji.iv_renderer.yuv.extra_blending`
    hardware OMX tunnel parameters (`0x0100000D` JSON URL & pre-tunnel `AllocateBuffer`
    sequencing adapted in `goggles/src/rotorlink_sim.c`).

```text
MIT License

Copyright (c) 2026 LAP87

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Reference / research only (no code or binaries bundled)

| Project | Upstream | Used for |
|---|---|---|
| natartos / Eyepiece (grom-labs / zuim, AGPL-3.0) | https://github.com/grom-labs/natartos | EP wire protocol (`127.0.0.1:42420`) & `fb_shared` double-buffer interoperability specs (`docs/legacy/RE.md`); the platform is based on it through its upstream (`NOTICE`) |
| OpenG3 (LeZed97, AGPL-3.0) | https://github.com/LeZed97/OpenG3 | Community Goggles 3 architecture reference |
| fuck-visor (mojavemesa-lgtm, MIT / GPL-3.0) | https://github.com/mojavemesa-lgtm/fuck-visor | Community Goggles 3/N3 safety & hardware research reference |
| toolya (grom-labs, AGPL-3.0) | https://github.com/grom-labs/toolya | DUML enable-plan documentation |
| goggles-bridge (Ammaar-Alam, GPL-3.0) | https://github.com/Ammaar-Alam/goggles-bridge | older-goggles Virtual-Flight path reference |
| dji-goggles3-pc-display (suhocki, MIT) | https://github.com/suhocki/dji-goggles3-pc-display | encoder-settings reference |
| dji-goggles3-display-unit (ggurov) | https://github.com/ggurov/dji-goggles3-display-unit | DUML/firmware/modem research-track reference |
| third-eye (wllm-rbnt) | https://github.com/wllm-rbnt/third-eye | native-video research-track reference |
| dji_protocol (samuelsadok) | https://github.com/samuelsadok/dji_protocol | protocol documentation |

## Separate programs (not linked — mere aggregation)

- **FFmpeg** — invoked as a separate executable for capture + hardware H.264
  encoding. Not linked. Ship it under its own license (GPL/LGPL per build).
- **Android platform-tools (`adb`)** — invoked as a separate executable, under
  the Android SDK Terms.

## What the packaged apps contain

The Windows and macOS downloads (`companion/packaging/`, built by
`.github/workflows/build.yml`) bundle, unmodified:

| Component | License | Where it comes from | In the app |
|-----------|---------|---------------------|------------|
| Python runtime | PSF License | python.org (via `actions/setup-python`) | `_internal/` |
| Qt 6 + PySide6 | LGPL-3.0 | PyPI wheels, version pinned in `packaging/requirements-build.txt` | separate shared libraries, replaceable (folder build, not one file) |
| pyusb | BSD-3-Clause | PyPI | `_internal/` |
| libusb (via `libusb-package`) | LGPL-2.1 | PyPI wheel | separate shared library |
| adb (Android SDK Platform-Tools r37.0.3) | Apache-2.0 (`tools/adb/NOTICE.txt`) | pinned `dl.google.com/android/repository/platform-tools_r37.0.3-*.zip` (SHA-256 verified) | `tools/adb/` |
| ROTORLINK web app | AGPL-3.0-or-later (this repository) | `host/web`, built by the workflow with this tree's mods | `opendj/assets/web/` |
| FFmpeg (GPL build) | GPL-3.0 (`tools/ffmpeg/LICENSE.txt`) | Windows: pinned [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds); macOS: pinned [ffmpeg-static](https://github.com/eugeneware/ffmpeg-static) (SHA-256 verified) | `tools/ffmpeg/` |

`tools/SOURCES.txt` in every build records the exact download URL and the
SHA-256 of each bundled program. FFmpeg's corresponding source is FFmpeg's own
release source (https://ffmpeg.org/download.html) plus the build scripts of the
builder named above. The repository's `LICENSE`, `NOTICE` and this file are
copied into the app's `licenses/` folder.

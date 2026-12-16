# How Sim Display works, end to end

Sim Display streams a window or monitor from your PC into the Goggles 3 over
USB‑C — 1080p, 60–100+ fps, with head tracking — aiming to match the latency of
the commercial Visor app and of Shramko Goggles Link, which ROTORLINK builds on.

This is the story of what one click of **Install** then **Start** actually does.
Code lives in `opendj/plugins/sim_display/` (`deploy.py`, `plugin.py`) and
`opendj/media/` (`encoder.py`, `streamer.py`).

---

## The one‑click path

```
Plug in Goggles 3 (USB‑C)
        │
        ▼
1  DETECT (read‑only)            device/detect.py
        │   model? firmware? SELinux? adb already up, or stock on USB?
        ▼
2  ENTER DEVELOPER MODE          device/usb_link.py  (only if stock)
        │   send the gated DUML 0x64 enable; wait for adb to re‑enumerate
        ▼
3  ARM THE WATCHDOG              sim_display/deploy.py  (BEFORE any write)
        │   push + start rotorlink_watchdog.sh on the goggles
        ▼
4  SELINUX → PERMISSIVE          device/selinux.py  (guarded, one byte)
        │   hand the restore value to the watchdog, then one /dev/mem write
        ▼
5  DEPLOY THE RECEIVER           → /vendor/rotorlink/… (never /system)
        │   remount rw · hash‑verified push · chmod · enable · remount ro
        ▼
6  START THE RECEIVER            inject.sh (loader) + rotorlink_sim
        │   confirm it is listening on 127.0.0.1:42420
        ▼
7  FORWARD THE PORT              adb forward tcp:42420 tcp:42420
        │
        ▼   ── Install done. Now Start ──
        │
8  PICK A PIPELINE               media/encoder.py
        │   probe capture × encoder, best first, until one really encodes
        ▼
9  STREAM                        media/streamer.py
    screen ─► FFmpeg (H.264) ─► AnnexBSplitter ─► EP_VIDEO ─► socket ─► goggles
                                                   ▲
                               head pose / stats ──┘  (EP_POSE → opentrack)
```

### 1 · Detect (nothing is sent that changes the device)
`detect()` answers four questions read‑only: is a device present, over which
transport (`adb` already up, or stock `duml` on USB), which model and firmware,
and the SELinux state. The GUI's device card and `rotorlink detect` show exactly
this.

### 2 · Developer mode (only if needed)
If a **stock** Goggles 3 is on USB, `ensure_developer_mode()` sends the single
gated DUML enable packet (`PROTOCOL.md` §1) and waits for the device to
re‑enumerate with ADB. If developer mode is already on, this is skipped
entirely. A device that is not `e3t_zv902` is refused here.

### 3 · Watchdog first — the fail‑safe
Before anything is modified, ROTORLINK pushes and starts a **dead‑man watchdog on
the goggles**. In step 4 it is handed the SELinux restore value *before* the
write happens, so if the cable is pulled or the PC dies at the worst possible
moment, the goggles restore themselves. (`SAFETY.md`.)

### 4 · SELinux → permissive (the one delicate byte)
The receiver can't run while SELinux enforces. ROTORLINK sets a **single byte** to
permissive through `/dev/mem`, behind every gate: a verified‑table or
scanner‑found address, read‑before‑write, exactly one write, read‑back or stop,
and a cache‑eviction loop. On firmware without a verified address (e.g.
`01.00.1600`) the address comes from the structural scanner and is used only if
there is exactly one confident match. Restored on exit; reset by any reboot.

### 5 · Deploy to `/vendor` (never `/system`)
`/vendor` is remounted read‑write, each receiver file is **pushed and verified
against its SHA‑256** (a mismatch aborts), files are `chmod`‑ed and enabled, and
`/vendor` is remounted read‑only again. Everything lands under
`/vendor/rotorlink/…`:

```
/vendor/rotorlink/rotorlink_loader.so
/vendor/rotorlink/mods/{hook_dji_theme.so, rotorlink_overlay.so, mod_opendj.so}
/vendor/rotorlink/apps/sim/rotorlink_sim
/vendor/rotorlink/icons/rotorlink_sim.rgba
/vendor/rotorlink/inject.sh
```

### 6 · Start the receiver
`inject.sh` loads the hooks into the goggles' UI process via the loader, then
`rotorlink_sim` is started. ROTORLINK confirms the receiver is **listening on
`127.0.0.1:42420`** (by reading `/proc/net/tcp`) before calling the install done.

### 7 · Forward the port
`adb forward tcp:42420 tcp:42420` bridges the PC's localhost socket to the
receiver over USB. This is the channel the stream uses.

### 8 · Pick a working pipeline
`pick_pipeline()` walks capture backends × H.264 encoders — NVENC, AMF, QSV,
VAAPI, VideoToolbox, then software x264 — and actually encodes 6 frames to
`null` for each until one works on *this* PC. That's why it "just works" across
machines.

### 9 · Stream
FFmpeg grabs the screen, fits it to exactly 1920×1080 `nv12`, and encodes
goggles‑tuned H.264 (1 ref, no B‑frames, AUD per picture, CBR, forced IDRs).
`AnnexBSplitter` cuts the byte stream at each AUD into access units;
each becomes one `EP_VIDEO` message (keyframe flag set on IDR/SPS) written to the
socket. A reader thread parses the return direction: **head pose** → opentrack,
plus pong/frame/info stats shown in the UI. `Recenter` and `Stop` are single
`EP_CTRL` messages.

---

## Why the latency is low
- **Exactly 1080p, no scaler work on the goggles.**
- **1 reference frame, no B‑frames** → the decoder never waits on future frames.
- **AUD per picture + flush‑packets** → each access unit is sent the moment it's
  complete.
- **CBR / ultra‑low‑latency / zerolatency** encoder presets, `TCP_NODELAY` on the
  socket.
- **Forced IDRs on a fixed period** so the receiver can lock on quickly without
  over‑spending bitrate on keyframes.

## On the goggles: from access unit to screen

`rotorlink_sim` (`goggles/src/rotorlink_sim.c`) decodes with the goggles' own
hardware decoder (`OMX.dji.video_decoder.{avc,hevc}.vc8000d`). There are two
ways for a decoded picture to reach the screen, and the receiver always tries
the cheaper one first.

| | Zero-copy tunnel | Untunneled |
|---|---|---|
| Path | decoder → `OMX.dji.iv_renderer.yuv.extra_blending` inside the hardware | decoder → NV12 buffer → BGRA copy into `fb_shared` → overlay compositor |
| CPU work per frame | none | one colour conversion of the whole picture (NEON) |
| `EP_INFO.decoder` | `1` | `2` |
| Needs | the video sink to be free | nothing but the decoder |

### When the video sink is busy
DJI's own UI process (`dji_glasses`) uses the same video sink. While it holds
it, building the tunnel fails. The receiver tells the cases apart and treats
them differently:

- **The sink refuses at once** (an OMX error such as `OMX_ErrorTimeout` or
  `OMX_ErrorInsufficientResources`). This is the short‑lived kind. The tunnel is
  tried up to 3 times within about 2.5 s. If it still fails the stream starts
  untunneled, and the tunnel is tried again at a later key frame: after 5 s,
  then 20 s, then 80 s. A successful attempt switches the stream to zero‑copy
  in place. The picture pauses for the length of one decoder restart.
- **The sink never answers.** Waiting costs the full time limit (4 s), so this
  is paid once. The stream runs untunneled and the sink is not asked again
  until the next stream.
- **The sink component does not exist or tunnelling is not supported.** Final;
  untunneled from then on.

Each failure names the step and the error. The same line reaches the PC log as
`goggles: …` and the goggles' `rotorlink_sim.log`:

```
hardware tunnel not available: sink to Idle failed with OMX ErrorTimeout (0x80001011) after 12 ms; will try again at a key frame in 5 s
hardware tunnel is available again: switched to zero-copy
```

### The untunneled path
The decoder must never wait for the screen. A presenter thread takes decoded
pictures; if a new one arrives while the previous is still being converted, the
older one is given back to the decoder unshown and counted as skipped. Latency
therefore stays at one frame however slow the conversion is, and the cost shows
up as a lower shown‑frame rate instead of a growing delay.

The conversion is measured on the goggles, per frame, and reported:

- `EP_FRAME.convert_us` for every shown frame (the *decode* readout on the
  goggles then reads `dec 4.1+2.3`: decode plus copy, in milliseconds;
  `convert_us` is also in the stream statistics);
- a summary line after the first 2 s and then every 30 s:

```
untunneled 1920x1080: 60.0 fps decoded, 60.0 shown, 0 skipped, convert 2.3 ms avg / 3.0 max
```

If the decoder announces a different output layout than first reported (stride
or slice height, OpenMAX `PortSettingsChanged`), the output port is disabled,
its buffers are re‑allocated for the new layout and decoding continues.

### Settings (environment of `rotorlink_sim`)

| Variable | Default | Meaning |
|---|---|---|
| `ROTORLINK_OMX_FORCE_UNTUNNELED` | unset | `1`: never try the tunnel |
| `ROTORLINK_OMX_TUNNEL_TRIES` | `3` | immediate attempts when the sink refuses (1–8) |
| `ROTORLINK_OMX_TUNNEL_RETRY_S` | `5` | wait before the first later attempt; ×4 for each further one, 3 at most; `0` = never try again |
| `ROTORLINK_OMX_STATE_TIMEOUT_MS` | `4000` | how long a component may take to change state |

## Head tracking on the goggles

The receiver sends `EP_POSE` (yaw, pitch, roll in degrees) 100 times a second.
The pose comes from one of two sources:

1. **A pose feed file**, `/data/local/tmp/rotorlink_pose.bin` (three
   little‑endian floats: yaw, pitch, roll). If something writes it, it wins.
2. **The goggles' own gyroscope and accelerometer**, read through the Linux IIO
   sysfs files (`/sys/bus/iio/devices/iio:deviceN/in_anglvel_*_raw`,
   `in_accel_*_raw`). The receiver looks through all IIO devices, prefers one
   that has both sensors, and uses the scale, offset and mount matrix the
   driver publishes. Angles come from a quaternion filter (`goggles/src/imu_pose.h`):
   the gyro is integrated, the accelerometer corrects pitch and roll, and the
   gyro's zero offset is measured whenever the goggles are still for 0.6 s
   (and again on *Recenter view*). Yaw has no absolute reference, so it can
   drift slowly; *Recenter view* sets the current direction to zero.

If the gyro's readings stop changing for 3 s or cannot be read, pose messages
stop and the PC log says why (`head tracking paused: …`); they resume on their
own.

### Checking it on your goggles

Which sensors a firmware exposes through IIO, and how they are oriented in the
headset, can only be seen on a device. One command does that, reading only:

```
rotorlink headtrack probe            # 6 s; --seconds N, --json
```

It lists the IIO devices, the scales and mount matrix, live readings twice a
second, the measured gyro offset and where gravity points, and ends with one of:

| Result | Meaning |
|---|---|
| `OK` | the sensor is found and its readings change |
| `NO_GYRO` | no IIO device offers a gyroscope: head tracking needs the pose feed file |
| `UNREADABLE` | the channels exist but reads fail |
| `NOT_UPDATING` | the channels read, but the values never change |

With the goggles level, as worn, gravity must read `+z (up)`. If it reads
another axis, set the axis map — the sensor axes that point right, forward and
up:

```
rotorlink headtrack axes x,-z,y      # stored in /data/local/tmp/rotorlink_imu_axes
rotorlink headtrack axes --clear
```

The receiver reads the map each time a stream connects, so stop and start the
stream to apply it. Then look up, tilt right and turn left: pitch, roll and yaw
must each go positive.

### What has not been run on real goggles
The receiver is tested on a PC against a stand‑in OpenMAX core and a fake IIO
tree (`companion/tests/test_sim_display_receiver.py`); the colour conversion's
NEON code is compared bit for bit with the reference under an ARM64 emulator.
Not yet observed on hardware: how DJI's sink reports that it is busy (which of
the cases above), the conversion time at 1080p on the goggles' CPU (the summary
line gives it once you run a stream), and whether the firmware exposes the IMU
through IIO at all (the probe answers that).

## Uninstall (the reverse, idempotent)
`Stop`/`Uninstall` restores the stock UI first (needs no write), remounts
`/vendor` rw to `rm -rf /vendor/rotorlink`, restores SELinux to **enforcing**,
removes the port forward, and signals the watchdog done. After it, tests confirm
no ROTORLINK files remain and SELinux is enforcing again.

## Try it with no hardware
`rotorlink stream --test` runs steps 8–9 into a built‑in `FakeReceiver`, so you can
see the encoder pick a pipeline and the EP protocol carry real frames on any
machine.

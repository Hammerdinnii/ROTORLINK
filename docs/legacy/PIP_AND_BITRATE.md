# Live bitrate and picture‑in‑picture

Two features from the roadmap row "PiP + live bitrate":

- **Live bitrate** works now.
- **Picture‑in‑picture from the PC** works now with a camera, capture card,
  USB analog receiver, network stream or test card. It needs Sim Display to be
  streaming.
- **Picture‑in‑picture drawn by the goggles** needs no PC: a window over DJI's
  live view showing a test card or a camera plugged into the goggles' USB‑C
  port. It is built and tested on a PC; **it has not run on physical goggles**
  ([below](#picture-in-picture-with-no-pc-attached)).
- **Real View** (the goggles' own front cameras) as a PiP source is
  **research**.

Live bitrate and the PC's PiP add no file, process or setting on the goggles.
The goggles' own PiP adds four settings to `/data/opendj/config.json` and runs
inside the standalone runtime that the On‑goggles Menu, OSD / Font Engine,
Analog VRX or DJI UI Theme plugin installs. The PiP plugin itself adds no
program.

## Live bitrate and key‑frame period

While Sim Display streams, you can change the bitrate (5–100 Mbit/s) and the
key‑frame period (1–10 s) without stopping the stream.

| Where | How |
|---|---|
| On‑goggles menu | **Stream › Bitrate** / **Key frame** (marked "Applies live") |
| Companion GUI | **Stream** card: bitrate slider (applies when you let go), key‑frame box |
| Dashboard | **Stream** card, or `POST /api/stream/bitrate/<mbit>` and `/api/stream/keyframe/<s>` |

### How a change is applied

`Streamer.reconfigure`, in `media/streamer.py`, tries three things in order:

1. **Seamless (make‑before‑break).** A second encoder starts with the new
   settings while the old one keeps sending. The new one takes over at its
   **first key frame**, so the goggles' decoder never sees a picture that
   depends on frames it never got. The old encoder then stops.
2. **Restart (break‑before‑make).** This is used if the capture or the
   hardware encoder cannot run twice at once (some GPUs allow only one
   session). The picture holds its last frame for roughly the encoder's
   start time.
3. **Fall back.** If the new settings will not start at all, the old ones are
   started again and the UI shows why. If even that fails, the stream ends
   with an error, as it would if the encoder died.

Requests are **debounced** (`plugins/sim_display/live.py`): four quick ▶
presses save every step but swap the encoder once, for the last value. The
stream stats show the bitrate in use, the key‑frame period and how many live
changes were made.

**The frame rate is not live.** The goggles' receiver is told the frame rate
once, when the stream starts (`EP_STREAM`, PROTOCOL.md), so changing it still
needs a restart. The UI says so ("Saved · restart the stream to apply").

## Picture‑in‑picture from the PC

A second picture in a corner of the goggles' view, over the sim. Install
**Picture‑in‑picture**, then show it from:

- the on‑goggles menu (**Plugins › PiP**);
- the GUI's Stream card;
- the dashboard (`POST /api/pip/show|hide`, `/api/pip/corner/<c>`,
  `/api/pip/size/<n>`).

Sources:

| Source | Example |
|---|---|
| Test card | to place the PiP before you have a camera |
| A camera / capture card / **USB 5.8 GHz analog receiver** | anything `rotorlink devices` lists ([ANALOG_VRX.md](ANALOG_VRX.md)) |
| An address | anything FFmpeg opens: `udp://`, `rtsp://`, `srt://`, a file, or the native‑video relay ([NATIVE_VIDEO.md](NATIVE_VIDEO.md)) |
| Real View | **research** (below) |

Corners: top‑left, top‑right, bottom‑left, bottom‑right. Sizes: 20, 28, 36 or
44 % of the picture's width.

```bash
rotorlink pip set --source "USB2.0 PC CAMERA" --corner top-right --size 28
rotorlink pip set --source url --url udp://127.0.0.1:5600
rotorlink pip preview -o pip.png --screen 2560x1440    # where it lands in the goggles' picture
```

### How the PiP is drawn, and why it adds no delay to the sim

The PiP is not mixed into the encoder. One FFmpeg process opens the source,
scales it, draws a thin accent‑coloured border and writes raw frames. Each
frame becomes a `live` layer on the same `OverlayHub` the menu uses. The GUI
shows that layer as a click‑through window on the captured monitor, and the
normal capture carries it to the goggles. The main stream's encoder settings
and latency do not change. The PiP is about as far behind as its source is.

The PiP stays inside the part of the frame the captured screen fills, so it
never lands in black bars. It **stops by itself when the stream stops**, so a
camera is never left running unseen. If the source fails (camera unplugged,
stream ends), it stops and says why.

## Picture-in-picture with no PC attached

The goggles draw this one themselves, over DJI's live view: flight feed, OSD
and menus stay as they are and keep all the buttons; one corner shows a second
picture.

### Switching it on

It needs two things on the goggles: the **Picture‑in‑picture** plugin in the
synced plugin list, and the standalone runtime armed for this power session
(install On‑goggles Menu, OSD / Font Engine, Analog VRX or DJI UI Theme with
the goggles connected; [MENU_AND_FONTS.md §0](MENU_AND_FONTS.md#0-the-menu-with-no-pc-attached)).

| Where | How |
|---|---|
| On the goggles | **Back twice** (or **More › ROTORLINK Menu**) › **Picture‑in‑picture** › **Show Window**, **Source**, **Corner**, **Size**. The page outlines where the window will sit, and **State** says what the window is doing. |
| PC, command line | `rotorlink pip set --goggles on --goggles-source uvc --corner top-right --size 28` · `rotorlink pip status` |
| PC, the PC‑drawn menu | **Plugins › PiP › On goggles (no PC)** and **Goggles source** |
| On the goggles, over adb | `opendj_app pip on` · `pip off` · `pip toggle` · `opendj_app status` |

Settings made on the PC are synced when the goggles are connected. The PC
stays the master copy: a change made in the goggles' menu lasts until the
Companion next syncs.

### Sources

| Source | What it shows |
|---|---|
| **Test card** (the default) | Colour bars and a marker that sweeps across every two seconds, at 20 fps. Use it to place the window and to check that the window works at all before a camera is involved. |
| **USB‑C camera** | A UVC device plugged into the goggles' USB‑C port: a webcam, a capture card, or a USB 5.8 GHz receiver. Up to 30 fps, `YUYV 4:2:2` only, scaled to fit the window with its aspect ratio kept. While none is found the window says "USB‑C camera not connected" and looks again every second. |

Corners and sizes are the PC PiP's: four corners; 20, 28, 36 or 44 % of the
panel's width (384×218, 536×304, 690×390 and 844×476 pixels on the 1920×1080
panel, with a 28 px margin and a 3 px border in the menu's accent colour).

### How it is drawn

```
opendj_app daemon ──starts, restarts, stops──► opendj_app pip
                                                   │ test card, or V4L2 YUYV from a uvcvideo device
                                                   ▼
                              /data/local/tmp/rotorlink_pip   (two frame slots + a counter;
                                                   │           goggles/src/pip_window.h)
                                                   ▼
        dji_glasses: rotorlink_overlay.so copies the window rectangle onto DJI's
        GUI surface after each frame DJI's UI pushes, and when a new PiP frame arrives
```

- **It is not a full‑screen overlay.** Only the window's rectangle is written.
  DJI's UI keeps drawing and keeps every key and touch. When the window moves
  or goes away, the compositor erases the old rectangle and asks DJI's UI for a
  repaint.
- **`opendj_app daemon` owns its life.** It starts `opendj_app pip` when the
  window is switched on, the plugin is installed and the compositor is alive;
  it restarts it if it dies (1 s, doubling to 30 s for one that keeps dying at
  once); it stops it when any of the three stops being true. A lock file keeps
  a second copy from running. What it did is in
  `/data/local/tmp/opendj_daemon.log`.
- **A full‑screen ROTORLINK picture wins.** While Analog VRX, the goggles' own
  menu or Sim Display has the screen, the window is not drawn and the camera
  is released, so the PiP never holds a USB receiver that Analog VRX wants. It
  comes back by itself afterwards.
- **A dead writer leaves nothing behind.** `opendj_app pip` hides the window
  when it exits. If it is killed, the compositor sees that the owner process
  is gone and erases the window.
- **Only USB cameras are opened.** A video device is used only if its driver
  is `uvcvideo`, so the goggles' internal capture nodes are never switched to
  streaming by the PiP.

### What it costs, and what it is not

The camera picture is converted and scaled on the CPU, one frame at a time. It
is a monitor picture, not a low‑latency flight view: fly on the main feed.
The window sits on DJI's GUI layer, so it covers whatever OSD element DJI draws
in that corner. Pick another corner if it is in the way.

### What has and has not been tested

On a PC, in CI (`companion/tests/test_standalone_pip_menu.py`): the real
`opendj_app` and `rotorlink_overlay.so` sources, built for the host, against a
stand‑in display — the window over a live UI, moving and hiding it, a
full‑screen app taking over and giving back, a dead writer, malformed window
files, camera colours from recorded `YUYV` frames in both pixel orders, the
daemon starting, restarting and stopping the window, and the geometry matching
the PC PiP's pixel for pixel. The ARM64 build passes its self‑test and writes
the same window under `qemu-aarch64`.

**Not tested: anything on physical goggles.** In particular, nobody has yet
seen:

- whether the goggles' USB‑C port powers and enumerates a camera (USB host
  mode) and whether their kernel has the `uvcvideo` driver. If not, the window
  stays on "not connected"; the test card does not depend on it;
- whether copying a rectangle onto DJI's real GUI surfaces looks right on the
  panel (tearing, flicker, which plane is on top);
- how much the camera path costs next to DJI's own video pipeline;
- **Goggles N3:** the N3 install does not load the compositor into the
  goggles' UI, so there is no window there. The daemon sees that and does not
  start the PiP.

## Real View in the PiP: research

Real View is the goggles' own feature:

- it uses the front‑mounted cameras, with a 44° field of view;
- it is toggled by tapping the right side of the goggles twice, or pressing
  the motion controller's dial twice;
- the flight feed stays in the upper left.

That stock feature is a picture‑in‑picture already, drawn by the goggles.

What ROTORLINK cannot do yet is read those camera frames, either to send them
**to the PC** and place them over a sim, or to show them in the goggles' own
PiP window. No path is known. To find one:

1. **Does stock Real View work while Sim Display streams?** If a double tap
   shows the cameras over the Sim Display picture, that covers the common
   need (look at the room without taking the goggles off) with no new code.
   This needs a hardware test.
2. `rotorlink survey`: are the front cameras a V4L2 device (`/dev/video*`,
   `v4l2` names), and which process holds them? This is read‑only.
3. If there is a V4L2 node, a goggles‑side reader could send frames to the PC
   the way NATIVE_VIDEO.md's path N1 would, or feed the goggles' own PiP
   window, which today refuses every device that is not a USB camera. It would
   follow the same rules: off unless asked, never blocking the stock UI,
   ground‑tested first.

Until then, Real View is listed in the PiP menu as "research" and cannot be
chosen (`REALVIEW_REASON` in `media/pip.py`).

## Sources

- DJI Goggles 3 (Real View; double tap on the right side; the flight feed in the upper left): <https://www.dji.com/goggles-3>
- DJI Goggles 3 user manual (Real View, the motion controller dial, Real View FOV 44°): <https://lensrentals.com/product-assets/b15a19dd-216d-49da-91cc-24cbe8b3e517/DJI_Goggles_3_User_Manual_EN%20(1).pdf>
- DJI Goggles 3 FAQ: <https://www.dji.com/my/goggles-3/faq>

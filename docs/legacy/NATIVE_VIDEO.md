# Native video output over USB‑C: plan and tools

**Status: research.** The PC side is built and tested. No path on the goggles
is demonstrated yet, so the **Native Video Output** plugin still cannot be
installed.

The goal is to get the goggles' own live‑view picture (the drone's feed) onto
the PC over the USB‑C cable, as a video stream a PC can record, re‑stream or
show. Sim Display does the opposite: it sends PC to goggles.

## What is known

| Fact | Source | Confidence |
|---|---|---|
| The radio link carries up to **60 Mbps** with Avata 2, and the rate "varies by operating environment". O4 Air Unit Pro: 100 Mbps. O3 Air Unit: 50 Mbps | DJI spec pages (links below) | published |
| The goggles' DVR records **the screen** (OSD can be included), as **MOV, 1920×1080, up to 60 fps**. A 100 fps camera setting records at 50 fps, and 120 fps records at 60 fps | DJI Goggles 3 specs / FAQ | published |
| The stock USB live‑view feed, as the third‑eye project captures it, is roughly **6–7 Mbit/s, 1080p30** | third‑eye (RE.md §6) | one source |
| The goggles' hardware decoder is a **VC8000D at `/dev/vdec0`**, driven through `duss_hal_attach_vdec` / `duss_hal_vdec_decstrm`. The decoded picture is scanned out on a **VIDEO0 display plane**, and the bridge's message for a failed plane grab reads "in use by live view?" | strings in the bundled `eyepiece_bridge` (RE.md §6) | derived |

So "native high bitrate" means **the bitstream the radio delivers, before
decoding**. A screen recording or the stock USB feed both carry less than that.

## Three candidate paths

### N0: the stock USB live view (what third‑eye uses)

- **What:** use the goggles' own USB live‑view output.
- **Bitrate:** about 6–7 Mbit/s at 1080p30, per third‑eye. That is far below
  the link rate, and no command is known that picks a higher mode.
- **Risk:** none on our side; it is a stock feature.
- **Next step:** confirm the figure on current firmware.
  `rotorlink native analyze` on a capture gives codec, size, frame rate, GOP and
  bitrate.

### N1: a tap at the decoder's input (the real "native" feed)

- **What:** inside the process that feeds `/dev/vdec0`, copy each buffer
  handed to `duss_hal_vdec_decstrm` to a TCP socket. The PC takes it with
  `rotorlink native receive`.
- **Bitrate:** whatever the radio delivered, up to 60 Mbps (more with
  O4 Pro). Not re‑encoded.
- **How it would be built:** the same way as Sim Display's existing hooks.
  `natartos_loader.so` already injects hooks into `dji_glasses`, so this is
  one more hook from the same loader, with no new kind of change.
- **Rules it must keep.** It runs inside the live view of an aircraft in
  flight, so a mistake costs a crash, not a glitch:
  1. **Never block the decoder.** Copy into a fixed ring buffer and return.
     A separate thread sends from the ring. If the PC is slow or gone, drop
     whole access units and never wait.
  2. **Never change the bitstream** and never change what the decoder gets.
     It is read‑only on the data path.
  3. **Off unless the Companion turns it on**, with a flag the Companion sets
     while it receives. A watchdog clears it when the PC goes away, as with
     Sim Display.
  4. **Ground first.** Its first runs are with the aircraft disarmed on the
     bench, and it stays labelled "not for flight" until a long ground soak
     shows no extra decode latency.
  5. **No radio changes,** ever. It reads what arrives.
- **Unknowns:** which process feeds `/dev/vdec0` on stock firmware (likely
  `dji_glasses`, unconfirmed), whether one call carries one access unit, and
  whether the data is Annex‑B. `rotorlink survey` answers the first: it lists
  the processes that hold `/dev/vdec*` and the codec libraries they load.
  The `AccessUnitSplitter` copes with any chunking, with or without
  delimiters.
- **Wire format:** raw Annex‑B H.264/HEVC on TCP, with no framing.
  `NATIVE_PORT` 42421 is ROTORLINK's own choice, next to Sim Display's 42420.
  It is not a DJI port, and nothing listens there today.

### N2: the DVR file while it records

- **What:** read the goggles' DVR recording over adb while it grows.
- **Picture:** this is the goggles' screen, with OSD, at 1080p and at most
  60 fps. It is not the air stream.
- **Can it be read before it finishes?** Only if the MOV is fragmented, or its
  index comes first. `rotorlink native analyze` on a DVR file says which
  (`index moov at start/end`, `fragmented`, `cut off`). An unfinished,
  unfragmented MOV has no index and cannot be read until it is closed.
- **Risk:** none (reads only). It is the fallback if N1 fails.

## What works today, with no hardware

```bash
rotorlink native selftest                       # H.264 through the whole receive path
rotorlink native selftest --codec hevc
rotorlink native analyze DJI_0001.MOV           # what a DVR (or any) recording holds
rotorlink native analyze capture.h264 --fps 30  # a raw stream; --fps if it carries none
rotorlink native tap --test                     # a local stand-in for a goggles-side tap
rotorlink native receive --record feed.mkv --relay udp://127.0.0.1:5600
rotorlink pip set --source url --url udp://127.0.0.1:5600   # show the relay in a PiP corner
rotorlink survey -o survey.json                 # read-only: what the goggles expose
```

- **`analyze`** reads raw H.264/HEVC (SPS/VPS, picture boundaries without
  delimiters, key‑frame spacing, bitrate) and MP4/MOV boxes (codec, size,
  frame rate, bitrate, index position, fragments, truncation). It is pure
  Python and needs no FFmpeg.
- **`receive`** takes a raw feed from a TCP port and shows live stats
  (codec, size, fps, Mbit/s, key‑frame gap). Recording starts at the first
  key frame, so the file always decodes:
  - `.h264` / `.hevc` files are written as received;
  - `.mkv` / `.mp4` / `.ts` go through FFmpeg **stream copy**, never
    re‑encoded. MP4 is fragmented, so a recording cut short stays readable.
  - `--relay` re‑sends the stream as MPEG‑TS for the PiP or any player.
- **`tap`** serves a file or an FFmpeg test card on this PC, the way a
  goggles‑side tap would.

## Next steps, in order

1. `rotorlink survey` on real goggles, idle and while flying (grounded, with
   props off). Record:
   - which process holds `/dev/vdec0`;
   - which codec libraries it loads;
   - what the USB gadget exposes;
   - which ports listen.
2. Capture N0 the way third‑eye does and check its numbers with
   `rotorlink native analyze`.
3. Run `rotorlink native analyze` on a DVR file pulled from the SD card
   (a recording that has finished, and one cut off by pulling power). This
   settles N2.
4. Only then prototype N1 on the bench, under the rules above. The plugin goes
   from `research` to `prototype` only once a stream above the stock rate has
   been received and measured end to end.

## Sources

- DJI Goggles 3 specs: <https://www.dji.com/my/goggles-3/specs>, <https://dji.com/goggles-3/specs>
- DJI Goggles 3 FAQ: <https://dji.com/goggles-3/faq>
- DJI O4 Air Unit specs: <https://www.dji.com/o4-air-unit/specs>
- DJI O3 Air Unit: <https://dji.com/o3-air-unit/info>
- DroneXL, DJI Goggles 3 guide (the DVR's OSD cannot be turned off): <https://dronexl.co/guides/dji-goggles-3/>
- third‑eye (independent USB live‑view decoder): see RE.md §Sources

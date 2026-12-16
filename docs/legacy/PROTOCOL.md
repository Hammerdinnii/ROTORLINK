# Wire protocols

ROTORLINK speaks two protocols. **DUML** (over raw USB) is used once, to turn on
developer mode. **EP / Eyepiece** (over an adb‑forwarded TCP socket) carries the
live video stream and head tracking. Everything here is implemented in
`opendj/device/duml.py` and `opendj/media/ep_protocol.py`, both pure modules with
import‑time self‑checks.

> Provenance and confidence for each finding are in `RE.md`.

---

## 1. DUML (DJI Universal Markup Language) — service mode

Used only by `opendj/device/usb_link.py` to enable ADB on a stock Goggles 3.

### USB identity
- Vendor `0x2CA3`, Product `0x0020`.
- Vendor bulk endpoints: OUT `0x04` / IN `0x85` (interface 4), with a fallback
  of OUT `0x01` / IN `0x81` (interface 1).

### Frame layout (little‑endian)

```
┌──────┬────────┬───────────┬─────────┬───────────────────────────────┬──────────┐
│ 0x55 │ len_lo │ ver/flags │ crc8(h) │ SRC DST seq_lo seq_hi ack      │ crc16 LE │
│      │        │           │         │ cmd_set cmd_id payload…        │          │
└──────┴────────┴───────────┴─────────┴───────────────────────────────┴──────────┘
  byte0   byte1     byte2      byte3    byte4 …                         last 2
```

- `len` is the **total** frame length; it occupies `len_lo` plus the low 2 bits
  of `ver/flags`, and the version nibble `4` is OR‑ed in → `((n>>8)&3)|4`.
- `crc8` covers the first 3 header bytes.
- `crc16` (little‑endian) covers everything from `0x55` up to but not including
  the CRC itself.
- `SRC` is the host (`0x2A`). `DST`, `cmd_set`, `cmd_id` identify the target and
  command.

### CRC parameters
Both are reflected CRCs:

| CRC | Poly (reflected) | Init |
|-----|------------------|------|
| CRC‑8 | `0x8C` | `0x77` |
| CRC‑16 | `0x8408` | `0x3692` |

The whole parameterisation is pinned by one golden packet — the documented
"enable ADB" message:

```
adb_enable_pkt(0x2711) == 550e04662a1b112740076401349d
```

`550e0466` is the header (`0x55`, len `0x0e`, ver/flags `0x04`, crc8 `0x66`);
`2a 1b 11 27 40 07 64 01` is `SRC=0x2A DST=0x1B seq=0x2711 ack=0x40
cmd_set=0x07 cmd_id=0x64 payload=0x01`; `349d` is the CRC‑16.

### The enable sequence (`enable_plan()`)

1. **Handshake** — 28 packets (4 init + 24 ranged), using only the kinds
   `(0x00,0x01)`, `(0x00,0x51)`, `(0x00,0x32)`, `(0x00,0x4F)`.
2. **Enable** — the single `cmd_set 0x07 / cmd_id 0x64` packet with payload
   `0x01`, sent to the window‑manager service target `0x1B`.
3. **Expect** — a reply containing `</dji>`.

**Safety:** a node not yet identified as `zv902` may receive **only** the
identity request `identity_pkt()` (`cmd 0x00/0xFF`, destination `0x3C` =
receiver type 28, index 1). The developer‑candidate scan (`cmd_id` in
`0x60–0x6F`) that some upstream tools gate behind an env var is **deliberately
left off the product path** — `test_duml.py` asserts no such kind appears in the
plan.

After the device acknowledges, it re‑enumerates with ADB available; ROTORLINK then
switches to `adb` and never sends DUML again for that session.

### Reply parsing
`reassemble()` concatenates frame payloads (dropping each header + crc16).
`parse_version()` pulls `id="…"` and `formal="…"`/`version="…"` out of the
`</dji>` reply; `parse_identity()` resolves the model code via
`profiles.code_of()`.

---

## 2. EP / Eyepiece — the video + telemetry link

One TCP connection on `127.0.0.1:42420`, carried over USB by
`adb forward tcp:42420 tcp:42420`. Video goes **PC → goggles**; head pose and
stats come back on the **same** socket.

### Message header (8 bytes, little‑endian)

```
struct { u8 'E'; u8 'P'; u8 type; u8 flags; u32 len; }   // payload follows
```

`Reader` is an incremental parser: it resynchronises past junk by dropping a
byte at a time until it sees `EP`, and refuses a payload larger than
`EP_MAX_PAYLOAD` (4 MiB).

### Message types

| Dir | Type | Name | Payload |
|-----|------|------|---------|
| PC→G | `0x01` | `EP_VIDEO` | `ep_video_t` + one Annex‑B access unit; `flags` bit0 = keyframe |
| PC→G | `0x02` | `EP_PING` | `u64 t_pc_us` |
| PC→G | `0x03` | `EP_CTRL` | `u8 op` (`1`=recenter, `2`=quit, `3`=head‑track toggle) |
| PC→G | `0x04` | `EP_STREAM` | width, height, codec, fps (sent once before any video) |
| G→PC | `0x81` | `EP_POSE` | yaw/pitch/roll + device time |
| G→PC | `0x82` | `EP_PONG` | echo of `EP_PING` + device time |
| G→PC | `0x83` | `EP_LOG` | UTF‑8 text |
| G→PC | `0x84` | `EP_FRAME` | per‑frame stats |
| G→PC | `0x85` | `EP_INFO` | receiver info (version, framebuffer, decoder, head‑track) |

### Payload structs (little‑endian)

```
ep_video_t   <Q B B B B>   pts_us, codec, rsv[3]            (then the access unit)
ep_stream_t  <H H B B H>   width, height, codec, fps, rsv
ep_pose_t    <Q f f f B B H> t_dev_us, yaw, pitch, roll, active, source, rsv
ep_frame_t   <Q Q Q I I I I> pts, t_recv, t_shown, decode_us, convert_us, queue_depth, dropped
ep_pong_t    <Q Q>         t_pc_us (echo), t_dev_us
ep_info_t    <I H H B B H> version, fb_w, fb_h, decoder, headtrack, rsv
```

Codecs: `0` = H.264, `1` = HEVC. ROTORLINK sends H.264 today.

### Access units
FFmpeg is told to emit an **access‑unit delimiter (AUD, NAL type 9) before every
picture**. `AnnexBSplitter` cuts the byte stream at those AUD boundaries; an
access unit is flagged a **keyframe** when it contains an IDR slice (NAL type 5)
or an SPS (type 7). Each access unit becomes one `EP_VIDEO` message with the
keyframe flag set accordingly — the receiver only *starts* decoding on a
keyframe.

`ep_info_t.decoder`: `0` none yet, `1` hardware zero‑copy tunnel, `2` hardware
decoder with a copy to the screen (untunneled). `ep_frame_t.convert_us` is the
time that copy took for this frame; it is `0` on the tunnel. `dropped` counts
access units the decoder could not take plus decoded pictures skipped because a
newer one was ready. (`HOW_IT_WORKS.md`, *On the goggles*.)

### Head tracking
`EP_POSE` messages are parsed and forwarded to **opentrack** as 6 doubles over
UDP (`headtrack.py`), so any opentrack‑aware sim can consume head movement.

Angles are in degrees, relative to the last *Recenter*: **yaw** positive when
turning left, **pitch** positive when looking up, **roll** positive when
tilting the head to the right. `source` is `1` for the pose feed file and `2`
for the goggles' IIO gyroscope/accelerometer; `active` is `0` when no source
delivers. `rotorlink headtrack probe` checks the sensor path on a device.

# Platform compatibility

Use the detected platform ID when selecting a bundle or declaring a mod's
supported firmware. The [firmware contract](../contract/firmware.json) determines
what the code supports. ROTORLINK publishes a bundle for the Goggles 3 only; one for the N3
is built with `pnpm rl dev build --platform=zv300` and is untested here.

| Feature | Goggles 3 (`zv902`) | Goggles N3 (`zv300`) |
|---|---|---|
| Firmware | `01.00.1600` supported | `01.00.0900` supported |
| Mod interface | Goggles menu and web app | Goggles menu and web app |
| Wi-Fi and Bluetooth | Both present | Neither available to mods on the tested unit |
| Display | 1920 × 1080 per eye, up to 100 Hz | Single 1920 × 1080 LCD, up to 60 Hz |
| Video output | Shared UI uses a 2048-byte NV12 stride at 1920 pixels | VOP 0, 256-byte row alignment, 2048-byte NV12 stride at 1920 pixels |
| Sound | Piezo buzzer | Piezo buzzer, no speaker or headphone output observed |
| Head tracking | MCU attitude stream through the hub | M7 MCU present, standalone head tracking unverified |
| SELinux during a session | Permissive | Enforcing |
| Persistent install | Versioned directories under `/vendor/rotorlink` | Flat vendor files and `/data/rotorlink/current` |
| Try until restart | Available | Unavailable |
| Start at power-on | Optional | Optional, off after installation |
| ROTORLINK USB mode | Available | Unavailable |

## Porting a mod

- Check the mod's dependencies as well as its firmware range. A network mod
  that needs a Wi-Fi hotspot cannot use the N3's USB network interface as a
  drop-in replacement.
- For display buffers, calculate stride in **bytes**. On the N3 a 384-pixel
  ARGB8888 row occupies 1536 bytes and is already aligned. A 336-pixel row
  occupies 1344 bytes and needs padding to 1536 bytes.
- Keep install and session decisions in the [host backend](../host/core/src/backend.ts).
  Use its capabilities to decide whether to offer a temporary install or USB mode.

## References

The [architecture guide](architecture.md) describes the two goggles layouts.
See [hardware validation](safety.md) for the limits of testing, the
[UI implementation](../device/lib/ui/ui.c) for stride, DJI's
[Goggles 3](https://www.dji.com/goggles-3/specs) and
[Goggles N3](https://www.dji.com/goggles-n3/specs) specifications for display
details, and the [OpenN3Display v0.4.2 hardware notes](https://github.com/nitinbngowda/OpenN3Display/blob/v0.4.2/docs/HARDWARE_AND_HEADTRACKING.md)
for observations on one N3.

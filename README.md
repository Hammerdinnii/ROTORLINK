<div align="center">

<img alt="ROTORLINK" src="docs/assets/ROTORLINK_Logo_dark.png" width="400">

### Mods for the DJI Goggles 3, installed from the browser or the desktop Companion

[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-informational)](LICENSE)

**[Open the app](https://rotorlink.dev/app/)** &nbsp;·&nbsp;
**[Write a mod](docs/mods.md)** &nbsp;·&nbsp;
**[Safety](docs/safety.md)** &nbsp;·&nbsp;
**[Issues](https://github.com/Hammerdinnii/ROTORLINK/issues)**

</div>

---

ROTORLINK installs, configures and runs mods on the DJI Goggles 3 over USB. Open the web app
in Chrome or Edge (desktop or Android), click **Install**, and the mods show up in the goggles'
own menu (*More → ROTORLINK*). The stock system partitions are never modified, and one click
puts the goggles back the way they were. The desktop Companion opens the same app on your
computer and keeps ROTORLINK's PC-side tools.

> [!WARNING]
> **Experimental software, not affiliated with, authorized, or endorsed by DJI.** ROTORLINK has
> been installed and run on **one pair of Goggles 3**, firmware `01.00.1600`. The ROTORLINK menu
> and the Screen Recorder work there; most other mods, and starting at power-on, have **no
> recorded check** with this build. **Do not update the goggles to firmware `01.00.1700`**: it is
> not supported yet. Goggles N3 is untested. Use at your own risk; read
> [docs/safety.md](docs/safety.md) first: it lists what was and was not tried.

## What runs on the goggles

- **A small supervisor, `rld`**, a preload loader and one directory per mod under
  `/vendor/rotorlink` (data and logs in `/data/rotorlink`). `/system` is never written and stock
  files stay untouched. If a new version does not come up healthy, ROTORLINK rolls back to the
  previous one or to the stock menu.
- **Mods**, all shipped with ROTORLINK itself (there is no mod store to trust):

| Mod | What it does |
|---|---|
| [PC Display](mods/pcdisplay) | A PC monitor on the goggles over USB, hardware-decoded, with head tracking (PC side: the web app's PC Display panel, or a compatible PC app; see its README). |
| [Background](mods/background) | The home screen background: bundled presets (`ROTORLINK`, `Horizon`, `Signal`, `Grid`) or your own picture. |
| [OSD Fonts](mods/osd_fonts) | Typeface and symbols of a Betaflight or INAV OSD, and of the goggles' own readouts. |
| [Sounds](mods/sounds) | Button clicks and buzzer volume *(experimental)*. |
| [Aircraft List](mods/aircraft_list) | Hide aircraft you don't fly from the Select Aircraft list. |
| [Analog FPV](mods/analog) | Analog 5.8 GHz video through the goggles' own radio: no receiver module, no PC *(experimental)*. |
| [Screen Cast](mods/screencast) | The goggles' live view on a PC, over USB or Wi-Fi *(experimental)*. |
| [Screen Recorder](mods/screenrec) | Record what the goggles show, menus included, with no aircraft linked: a switch in the ROTORLINK console, an MP4 on the SD card *(experimental)*. |
| [Network](mods/network) | Wi-Fi hotspot or client for other mods *(experimental)*. |
| Core ([display](device/core/display), [menu](device/core/menu), [settings](device/core/settings), [hub](device/core/hub), [link](device/core/link)) | Always installed: the *More* menu entry, settings pages, the console, the goggles' battery and chip temperatures on the screen, the control link and health monitoring. |

## Install

**In the browser.** Power on the goggles (firmware `01.00.1600`), connect them over USB, open
[the app](https://rotorlink.dev/app/) in Chrome or Edge, click **Connect**,
choose mods, then **Install** (or **Try** for a session that ends at the next restart). On
Windows the goggles' *BULK Interface (Interface 4)* needs the WinUSB driver once
([Zadig](https://zadig.akeo.ie)). iPhone and iPad cannot connect: iOS has no WebUSB.

**From the desktop Companion.** `rotorlink app` (or the *Open the ROTORLINK app* button) serves
the same app from your own computer and opens it in your browser; nothing is downloaded at run
time. It stops a running `adb` server first if you agree, because adb holds the goggles' USB
interface. The Companion's other tools (OSD font editing, PiP, recording) work as before; see
[companion/](companion).

**From the command line.** With Node.js 24, pnpm, git, `adb` and the Android NDK r27:

```sh
git clone https://github.com/Hammerdinnii/ROTORLINK
cd ROTORLINK
pnpm install
pnpm rl doctor     # this computer's tools and the goggles
pnpm rl adb        # turns on ADB over USB
pnpm rl install    # builds ROTORLINK and installs it with its default mods
```

`pnpm rl status`, `pnpm rl logs -f` and `pnpm rl uninstall` do what they say;
`pnpm rl --version` prints the version and the notices.

**Coming from ROTORLINK 0.4?** 0.4 pushed its own runtime from the Companion, and its start at
power-on (if you turned it on) still launches it. Remove it before installing a newer one: the
Companion's *Remove 0.4 leftovers…* on the Goggles page, or `rotorlink legacy clean` (it lists
what it would remove) and then `rotorlink legacy clean --yes`. Do not run an 0.4 Companion's
*Uninstall* after that: it deletes all of `/vendor/rotorlink`, the newer version included.

## Development

```sh
pnpm install          # Node.js >= 24
pnpm rl doctor           # adb, Android NDK, gh
pnpm rl web              # build and start the app at http://localhost:5173/app/
pnpm rl dev push         # build and run the working tree from RAM on the goggles
pnpm rl logs -f          # device, bridge and kernel logs
pnpm rl dev test         # host test suite (rld safety, install flow, planner, DUML)
cd companion && python -m pytest -q   # the desktop Companion
```

Documentation: [Development and releases](docs/dev.md) · [Writing a mod](docs/mods.md) ·
[Architecture](docs/architecture.md) · [Safety and hardware status](docs/safety.md) ·
[Agent instructions](AGENTS.md) · [ROTORLINK 0.4 documents](docs/legacy/README.md)

<details>
<summary><b>Repository layout</b></summary>

```text
contract/        device paths, labels, limits and the firmware matrix (single source of truth)
device/sdk/      mod SDK (rl.h) and the hardware hub interface (rl_hub.h)
device/runtime/  rld (launcher, supervisor, installer), preload loader, init .rc
device/core/     core.display, core.menu, core.settings, core.hub, core.link
mods/            the mods ROTORLINK ships
host/core/       TypeScript core shared by the web app and the CLI
host/cli/        the rl CLI
host/web/        the SvelteKit web app (static; rotorlink.dev)
companion/       the Python desktop Companion
tools/           brand_assets.py (the logo files)
```

</details>

## License and credits

AGPL-3.0-or-later; see [LICENSE](LICENSE) and [NOTICE](NOTICE).

ROTORLINK's platform (everything outside `companion/`) is a modified version of earlier free
software (Portions Copyright (c) 2026 Zuim), which builds on toolya — https://toolya.dev and
[natartos](https://github.com/grom-labs/natartos) by grom-labs; [NOTICE](NOTICE) names it and
keeps its notices. ROTORLINK's logo, colours, look and pictures are its own. The desktop
Companion's own credits (Shramko Goggles Link, OpenDJI and others) are in
[NOTICE](NOTICE) and [THIRD_PARTY.md](THIRD_PARTY.md); the platform's libraries and fonts are in
[THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).

Not affiliated with, authorized, or endorsed by DJI. DJI, Goggles 3 and related product names
are trademarks of SZ DJI Technology Co., Ltd.

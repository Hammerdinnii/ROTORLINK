# Installing ROTORLINK

> New to this? Read `SAFETY.md` first.

## The easy way: download the app

Ready-made builds for **Windows (x64)** and **macOS (Apple Silicon)** carry
everything they need (adb, FFmpeg, the USB library); no Python required.

- **Releases:** each version tag (`v0.2.0`, …) publishes
  `ROTORLINK-Setup-windows-x64.exe` (the Windows installer),
  `ROTORLINK-windows-x64.zip` (the same program, portable) and
  `ROTORLINK-macos-arm64.zip` on the GitHub Releases page.
- **Latest build:** the repository's **Actions** tab → *Build apps* → **Run workflow**,
  then that run → **Artifacts** (GitHub wraps each download in a zip there; kept 3 days).
  Pushes and pull requests only run the tests.

Each build is checked before it is published: the built program runs its
diagnostics (`doctor`), encodes a test stream with its own FFmpeg, and opens its
window (`companion/packaging/smoke_test.py`).

**Windows:** run `ROTORLINK-Setup-windows-x64.exe`. It installs for your user
only, with no administrator rights, in `%LOCALAPPDATA%\Programs\ROTORLINK`, and adds
*ROTORLINK Companion* to the Start menu and the desktop. *Settings → Apps*
uninstalls it; your settings, logs and plugins in `%LOCALAPPDATA%\ROTORLINK` stay.
(`setup /ALLUSERS` installs for everyone, as administrator.) Prefer no
installer? Unzip the whole `ROTORLINK` folder from the zip (keep `_internal` next
to the `.exe`) and run `ROTORLINK.exe`. Neither is code-signed yet, so SmartScreen
asks first: *More info → Run anyway*. For the one-time developer-mode enable, Windows
still needs the WinUSB driver on the goggles' DUML interface (Zadig, below).
Commands: `rotorlink-cli.exe doctor`, `rotorlink-cli.exe check`.

**macOS:** unzip, move `ROTORLINK.app` to Applications. It is ad-hoc signed, not
notarized, so the first launch is blocked: open it once, then *System Settings →
Privacy & Security → Open Anyway* (or `xattr -dr com.apple.quarantine
/Applications/ROTORLINK.app`). Allow *Screen Recording* when you first stream.
Commands: `/Applications/ROTORLINK.app/Contents/MacOS/OPENDJ check`.

**First run:** plug in the goggles and press **Check goggles**. It only reads,
and says whether an install would work on your firmware.

Building the apps yourself: `companion/packaging/` (`fetch_tools.py`, then
`pyinstaller packaging/opendj.spec`; Windows builds on Windows, macOS on macOS).
The Windows installer is then `iscc /DAppVersion=0.1.0 packaging\windows\opendj.iss`
([Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 or newer), which writes
`installer\ROTORLINK-Setup-windows-x64.exe`.

---

## From source

It works on Windows, macOS, and Linux.

---

## 1. Prerequisites

| Tool | Needed for | Notes |
|------|-----------|-------|
| **Python 3.9+** | everything | `python --version` |
| **adb** (Android platform‑tools) | talking to the goggles | on PATH, or set `OPENDJ_ADB` |
| **FFmpeg** | the Sim Display video stream | on PATH, or set `OPENDJ_FFMPEG` |
| **PySide6** | the desktop GUI (optional) | `pip install 'opendj[gui]'` |
| **pyusb + libusb** | first‑time developer‑mode enable (optional) | `pip install 'opendj[usb]'` |

Why `pyusb` is optional: it is only needed to send the one‑time service‑mode
enable to a **stock** goggles over USB. If developer mode is already on (or you
enable it another way), ROTORLINK talks to the goggles purely over `adb` and never
needs libusb.

### Installing the prerequisites

**Windows**
- Python: from python.org (tick "Add to PATH").
- adb: DJI/Android "platform‑tools" zip → unzip → add the folder to PATH.
- FFmpeg: a recent gyan.dev build → add `bin` to PATH (NVENC/AMF/QSV builds give
  the lowest latency).
- libusb (only for the one‑time enable): use **Zadig** to install the WinUSB
  driver on the goggles' DUML interface.

**macOS**
```bash
brew install python ffmpeg android-platform-tools libusb
```

**Linux (Debian/Ubuntu)**
```bash
sudo apt-get install -y python3 python3-pip ffmpeg android-tools-adb libusb-1.0-0
# x11grab capture needs an X display; VAAPI needs /dev/dri (add yourself to 'render')
```

---

## 2. Install the Companion

From the repository root:

```bash
cd companion
pip install -e .            # core CLI
# or, with extras:
pip install -e '.[all]'     # GUI + USB + head‑tracking
```

This installs an `opendj` command (and `python -m rotorlink`).

---

## 3. Fetch & verify the goggles‑side receiver

The goggles‑side binaries are AGPL‑3.0 and hash‑pinned. A copy is bundled under
`opendj/assets/receiver/`; to (re)fetch and verify them:

```bash
rotorlink fetch-receiver
```

This checks every file against the embedded SHA‑256 list and refuses anything
that doesn't match. See `THIRD_PARTY.md` for provenance and source.

---

## 4. Run it

**GUI (default):**
```bash
opendj            # or: rotorlink gui
```

**Command line:**
```bash
rotorlink detect                 # find goggles; show model, firmware, SELinux state
rotorlink check                  # read-only: would an install work here? (run this first)
rotorlink plugins                # list features and their status
rotorlink install sim_display    # enable dev mode + deploy the receiver
rotorlink stream                 # start the Sim Display stream
rotorlink fly                    # install + stream in one step
rotorlink uninstall sim_display  # remove everything, restore stock
rotorlink dashboard              # serve the local web UI on 127.0.0.1:8765
```

**No goggles? Prove the pipeline works anyway:**
```bash
rotorlink stream --test          # encode a test pattern into a built‑in fake receiver
```

---

## 5. Troubleshooting

- **"adb was not found"** — install platform‑tools and put `adb` on PATH, or set
  `OPENDJ_ADB=/full/path/to/adb`. `rotorlink detect` will say so.
- **"USB backend not available"** — install `pip install 'opendj[usb]'` and
  libusb. Only needed for the first‑time enable on a stock goggles.
- **"No working capture+encoder pipeline"** — FFmpeg is missing an encoder or a
  capture backend. Try a software baseline first:
  `rotorlink stream --encoder libx264`. On Linux, ensure `DISPLAY` is set
  (x11grab) or `/dev/dri` is accessible (VAAPI).
- **GUI won't start** — install PySide6 (`pip install 'opendj[gui]'`). On a
  headless Linux box you also need the Qt runtime libs
  (`libegl1 libgl1 libxkbcommon0`).
- **The stream connects but shows nothing** — make sure `install` ran first; it
  starts the receiver and sets `adb forward tcp:42420`.
- **Permissions on Linux USB** — add a udev rule for vendor `2ca3` or run the
  one‑time enable with sufficient privileges.

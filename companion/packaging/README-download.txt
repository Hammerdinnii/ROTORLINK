ROTORLINK Companion - DJI Goggles 3 & N3
========================================

Read SAFETY first: https://github.com/hammerdinnii/rotorlink/blob/main/docs/safety.md
ROTORLINK is free software with no warranty. Using it may void your warranty.

Everything it needs (adb, FFmpeg, the USB library) is inside this download.


Windows
-------
The easiest way is the installer, ROTORLINK-Setup-windows-x64.exe, from the same
Releases page: double-click it, click through, and start ROTORLINK Companion from
the Start menu or the desktop. It needs no administrator rights, and Settings >
Apps uninstalls it.

This zip is the same program without an installer (a "portable" copy):

1. Unzip the whole folder somewhere permanent (for example Documents\ROTORLINK).
   Keep the files together: ROTORLINK.exe needs the _internal folder next to it.
2. Double-click ROTORLINK.exe.

Either way, Windows may say "Windows protected your PC" because ROTORLINK is not
signed yet: click "More info", then "Run anyway".

First time only, for Goggles 3 that are not in developer mode yet: Windows needs
the WinUSB driver on the goggles' USB interface. Use Zadig
(https://zadig.akeo.ie/) on the DJI device. See docs/legacy/INSTALL.md.

Command line: rotorlink-cli.exe doctor, rotorlink-cli.exe check, rotorlink-cli.exe app, ...


macOS (Apple Silicon)
---------------------
1. Unzip and drag ROTORLINK.app to Applications.
2. The app is not signed by Apple yet, so the first launch is blocked:
   open it once, then go to System Settings > Privacy & Security and click
   "Open Anyway". If macOS still refuses, run this in Terminal:
       xattr -dr com.apple.quarantine /Applications/ROTORLINK.app
3. When you first stream, allow Screen Recording for ROTORLINK in
   System Settings > Privacy & Security.

Command line: /Applications/ROTORLINK.app/Contents/MacOS/ROTORLINK check


First run with goggles
----------------------
Plug the powered-on goggles in and press "Check goggles". It only reads, and
tells you whether ROTORLINK would work (READY) or not (REFUSE) on your
firmware. Use "Copy report" to share the result.

ROTORLINK itself and its mods are installed, updated and removed in the
ROTORLINK app: click "Open the ROTORLINK app" (or run "rotorlink-cli app").
The Companion serves the app on this PC and opens it in your browser (Chrome
or Edge: it reaches the goggles over WebUSB). Let the app have the goggles
when asked; "Take the goggles back" returns them to the Companion.

Goggles that ran ROTORLINK 0.4: "Remove 0.4 leftovers..." on the Goggles page
(or "rotorlink-cli legacy clean --yes") removes what it left on them.

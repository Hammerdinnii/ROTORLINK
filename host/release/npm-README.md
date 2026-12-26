# ROTORLINK

Mods for the DJI Goggles 3: the `rl` command installs, configures and runs them over USB, and serves the web app.
This package carries everything of its version (the device bundle and the web app); it needs only
[Node.js](https://nodejs.org) 24 or newer, and `adb` for the goggles.

```sh
npm i -g ./rotorlink-<version>.tgz   # puts `rl` on PATH
rl doctor                   # checks this computer's tools and the goggles
rl adb                      # turns on ADB over USB (the goggles on, plugged in)
rl install                  # installs this version with its default mods
rl web                      # the web app of this version on http://localhost:5199/app/
```

ROTORLINK is not published on npmjs.com: a package named so there is not from this project. `rl --help` lists the commands.

Experimental software, early and not made or supported by DJI. Use it at your own risk.
Source, documentation and issues: https://github.com/Hammerdinnii/ROTORLINK

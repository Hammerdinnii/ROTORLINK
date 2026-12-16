# Writing ROTORLINK plugins

ROTORLINK is a plugin platform for DJI Goggles 3. Everything it does is a plugin,
Sim Display included, and ROTORLINK's own plugins are written against the same
contract you use. This guide covers:

- how to start one, and what a plugin can add;
- how plugins are packaged and shared;
- how trust works;
- what plugins may not do.

**Contract version:** `API_VERSION = 1` (`opendj/plugins/base.py`). A plugin
declares the version it was written for. ROTORLINK does not load a plugin written
for another version, and shows it greyed out with the reason.

## Start in one minute

```bash
rotorlink plugins new flight_timer --author "Your name"
rotorlink install flight_timer
rotorlink plugins
```

`rotorlink plugins new` writes a working plugin into the plugins folder
(`rotorlink plugins folder` prints where), and trusts it **for development**:
it keeps running as you edit it. It is a flight timer that uses every
extension point below, so you can change it into your own feature rather than
start from nothing.

The same files are in [`examples/plugin-flight-timer`](../examples/plugin-flight-timer).
A test keeps them identical to what `rotorlink plugins new` writes.

Your plugin then shows up everywhere ROTORLINK's own plugins do:

- in the Companion window and the web dashboard, with a **third‑party** tag;
- in `rotorlink plugins`, `rotorlink install`, `rotorlink status` and `rotorlink uninstall`;
- on the goggles, under **Plugins** in the on‑goggles menu.

## Anatomy

```
plugins/flight_timer/
    plugin.json      who it is, and where its code starts
    plugin.py        the code (any number of modules is fine)
    README.md
```

### `plugin.json`

```json
{
  "id": "flight_timer",
  "name": "Flight timer",
  "summary": "A flight timer in the goggles' menu and OSD.",
  "version": "0.1.0",
  "author": "Your name",
  "api": 1,
  "entry": "plugin:FlightTimerPlugin",
  "maturity": "prototype",
  "pc_only": true,
  "order": 200
}
```

| Key | Meaning |
|---|---|
| `id` | 2–40 characters: `a-z`, `0-9`, `_`, starting with a letter. The folder must have the same name. It cannot be one of ROTORLINK's own ids. |
| `entry` | `module:Class`, relative to the folder. Modules in the folder import each other with relative imports (`from .helpers import x`). |
| `api` | The contract version it was written for. It must equal ROTORLINK's `API_VERSION`. |
| `name`, `summary`, `version`, `author` | Shown in the GUI, dashboard, CLI and menu. |
| `maturity` | `stable`, `prototype`, `scaffold` or `research`. |
| `pc_only` | `true` if install and uninstall change nothing on the goggles. |
| `order` | Where it is listed. ROTORLINK's own plugins use 1–99. |
| `requires` | Ids of plugins that must be installed first, e.g. `["sim_display"]`. |

### The class

```python
from opendj.plugins.base import Plugin, PluginInfo, PluginStatus

class FlightTimerPlugin(Plugin):
    info = PluginInfo(id="flight_timer", name="Flight timer",
                      summary="A flight timer in the goggles' menu and OSD.",
                      order=200, maturity="prototype", pc_only=True)
    install_steps = 1                 # for the progress bar
    uninstall_steps = 1

    def status(self, ctx):            # cheap; never touches the goggles
        return PluginStatus(installed=ctx.is_recorded_installed(self.id),
                            running=self.is_running(), detail="stopped")

    def install(self, ctx, progress):
        progress.step("Nothing to put on the goggles")

    def uninstall(self, ctx, progress, allow_unverified_firmware=False):
        progress.step("Switching it off")
        self.stop(ctx)
```

`info.id` must match the manifest's `id`. If `info` leaves `version` or
`author` empty, the values from `plugin.json` are used.

## The lifecycle

| Method | When | Rules |
|---|---|---|
| `available()` | listing | `(True, "")` or `(False, reason)`; the reason is shown |
| `status(ctx)` | often | cheap, no goggles access, never raises |
| `install(ctx, progress)` | **Install** | idempotent; report each step with `progress.step(...)` |
| `uninstall(ctx, progress, ...)` | **Uninstall** | must return the goggles to exactly how they were |
| `start(ctx)` / `stop(ctx)` | **Start** / **Stop**, app exit | optional runtime; `stop` must be safe to call twice |
| `is_running()` | the menu | cheap, no goggles access |

The registry runs one install, uninstall or start at a time, so two plugins
never change the goggles at once. It also records what is installed, and
installs `requires` first. Raise `opendj.core.errors.OpendjError(message,
hint=...)` to fail with a message the user can act on.

## What a plugin can add

### A page in the on‑goggles menu

```python
from opendj.osd.menu import Action, Choice, Info, Number, Toggle

def menu_items(self, ctx):
    return [
        Toggle("Timer", get=self.is_running, set=self._run, on_text="RUNNING", off_text="STOPPED"),
        Info("Elapsed", value=lambda: self._clock()),
        Action("Lap", run=self._lap),                   # return a short message to show it
        Choice("Beep", options=[(0, "off"), (30, "30 s")], get=..., set=...),
        Number("Warn at", get=..., set=..., lo=1, hi=30, step=1, fmt="{:g} min"),
    ]
```

The page is under **Plugins > (your plugin)** and appears once the plugin is
installed. The menu is for runtime switches only: it never installs or
uninstalls anything. A plugin whose `menu_items` raises gets an empty page,
not a broken menu.

### Lines in the OSD readouts box

```python
def osd_lines(self, ctx):
    return [f"T {self._clock()}"] if self.is_running() else []
```

You get at most 2 lines of 24 characters each, shown under the fps and
bitrate readouts while the OSD readouts are on. This is called about once a
second, so keep it cheap.

### Live numbers

```python
def telemetry(self, ctx):
    return {"seconds": 192.4, "laps": 3}
```

While the plugin runs, these show on its card in the web dashboard (up to 8
numbers or short texts). Other plugins read them through
`ctx.registry.telemetry()`. There, a third‑party plugin's keys are prefixed
with its id (`flight_timer.seconds`), so it can never change what a built‑in
readout shows.

### A layer drawn into the picture

```python
from opendj.osd.canvas import Canvas
from opendj.osd.surface import Layer

canvas = Canvas(200, 40, fill=(0, 0, 0, 160))      # RGBA
ctx.overlay.show(Layer("badge", canvas, x=40, y=40))
ctx.overlay.hide("badge")
```

- **Coordinates.** Layers use the 1920×1080 frame. `ctx.overlay.viewport()`
  is the part the goggles show.
- **Your own layers only.** A plugin's layer ids are kept under its own
  prefix (`plugin:flight_timer:badge`). It cannot replace or hide the menu,
  the readouts, the PiP or another plugin's layers.
- **Cleared on stop.** ROTORLINK removes a third‑party plugin's layers when it
  stops.
- **Sim Display.** Layers show while Sim Display streams.

### Its own folders

- `ctx.data_dir` is a folder on the PC for this plugin's settings and caches
  (`<ROTORLINK data>/plugin-data/<id>`).
- `ctx.goggles_dir` is the one place on the goggles where the plugin may
  write files (`/data/local/tmp/opendj-plugins/<id>`).

### The goggles

```python
adb = ctx.open_goggles()                       # finds them; raises a clear error if absent
model = adb.shell("getprop ro.product.device").strip()
adb.push("helper", f"{ctx.goggles_dir}/helper")
adb.forward(5600, 5600)
```

A third‑party plugin gets ROTORLINK's adb wrapped in a guard (see below). It
offers `shell`, `exec_out` and `push` (checked), plus `forward`,
`remove_forward`, `devices`, `online`, `serial` and `product_of`. Nothing
that could restart adb under ROTORLINK's own stream is offered. Reads, port
forwards and the plugin's own scratch folder all work.

### Everything else on `ctx`

| | |
|---|---|
| `ctx.log(msg, level="info", source=...)`, `ctx.logger(source)` | the activity log in the GUI and dashboard |
| `ctx.config` | ROTORLINK's settings (read them; change them through the `ctx.update_*` helpers) |
| `ctx.detect()` | what is on USB, without changing anything |
| `ctx.is_recorded_installed(id)` | what the registry recorded |
| `ctx.registry` | other plugins: `start`, `stop`, `status`, `get(id).is_running()` |
| `ctx.paths` | ROTORLINK's folders |

## Packaging and sharing

### A folder

Zip the folder, or put it in a git repository. To use one:

- **in the Companion window:** Plugins › **Add plugin** › *From a .zip file…*
  or *From a folder…*, or drop the `.zip` or folder on the window. ROTORLINK
  copies it to a temporary folder and shows what it is (name, version, author)
  and every file in it. Nothing in it runs. **Add and trust** puts it in the
  plugins folder, trusted and pinned to those files; its card then has
  **Install**. A newer version of a plugin you added replaces it the same way.
  The card's **⋯** menu opens its folder, stops trusting it, or removes it from
  the PC (after Uninstall);
- **on the command line:** copy it into the plugins folder
  (`rotorlink plugins folder`), read it, then run `rotorlink plugins trust ID`.

A `.zip` may hold the plugin's files at the top or in one folder. A zip with
paths outside itself, links, or more than 64 MB unpacked is refused.

### A Python package

Declare an entry point in the `opendj.plugins` group. The entry point's name
is the plugin id:

```toml
# pyproject.toml
[project]
name = "opendj-flight-timer"
version = "0.1.0"
dependencies = ["opendj"]

[project.entry-points."opendj.plugins"]
flight_timer = "opendj_flight_timer.plugin:FlightTimerPlugin"
```

After `pip install opendj-flight-timer`, the plugin is listed but not trusted,
under its id, with the package's summary and author. `rotorlink plugins trust
flight_timer` trusts that version. Once trusted, its own `PluginInfo` is shown.

## Trust

**ROTORLINK runs nothing from a third‑party plugin until you trust it.** An
untrusted plugin is listed, greyed out: "Nothing in it has run. Read it,
then: rotorlink plugins trust ID". Not even its imports have run. In the
Companion window its card says **Needs review** and has **Review and trust…**,
which shows its files before you trust it (pinned, like the command below).

| Command | What it trusts |
|---|---|
| `rotorlink plugins trust ID` | a folder: its exact files (a SHA‑256 over every file); a package: that name and version |
| `rotorlink plugins trust ID --dev` | the folder as it changes. Only for a plugin you are writing; `rotorlink plugins new` does this |
| `rotorlink plugins untrust ID` | nothing any more, from the next start |

Pinned trust lapses by itself:

- if any file in the folder changes;
- if the package is upgraded;
- if the plugin is moved to another place.

The plugin is then listed as untrusted again, with the reason, until you look
at it again. Trust is stored in `trusted_plugins.json` in ROTORLINK's data
folder.

A plugin that fails to load (bad manifest, import error, wrong API version,
wrong `info.id`) is listed as **broken**, with the error. A broken plugin
never stops ROTORLINK from starting.

## What plugins may not do

These are the project's rules (SAFETY.md), and for third‑party plugins they
are enforced in code (`opendj/plugins/guard.py`). The goggles connection a
third‑party plugin gets **refuses, before anything is sent**:

- anything under `/system`, `/vendor`, `/odm` and `/product`. ROTORLINK's runtime
  lives in `/vendor/natartos`; goggles‑side mods will go through ROTORLINK, not
  around it (see below);
- partitions and kernel memory: `/dev/block`, `/dev/mem`, `dd of=`;
- SELinux, mounts, reboots, flashing, kernel modules, package changes, and
  persistent system properties;
- stopping or killing DJI's own processes (`dji_*`);
- writing files anywhere but its own scratch folder, `ctx.goggles_dir`. This
  covers shell redirects, `rm`/`cp`/`mv`/`touch`/... and `push`.

A refused command raises `PluginBlocked` (an `OpendjError`) with the rule and
the command, and is logged.

Not covered by the guard, but still rules for every plugin:

- **No radio or RF changes, ever.**
- No firmware flashing.
- Never invent device addresses or values. Anything device‑specific must come
  from a documented, verified source (RE.md).
- Uninstall must leave the goggles exactly as they were.

### This is not a sandbox

The guard catches **mistakes**: a wrong path, a copied command. It is not a
security boundary. A Python plugin runs with your rights on your PC, and
could reach adb, your files or the network without going through ROTORLINK.
That is why trust exists: **trust a plugin only if you trust its author, or
have read it.** Pinned trust means a plugin cannot change after you read it
without you noticing.

## Goggles‑side mods (planned)

Today, third‑party plugins run on the PC:

- they draw into the picture Sim Display streams;
- they read the goggles;
- they run helpers from their scratch folder.

The goggles‑side runtime is installed by Sim Display today:

- natartos, the loader that injects mods into `dji_glasses`;
- its watchdog.

The next step is to make that runtime a shared **Mod runtime** plugin that
other plugins can build on:

- A plugin ships a `.so` mod plus a declaration of it.
- ROTORLINK installs the mod through the runtime's own verified path: a
  hash‑checked push, the `/vendor/natartos/enabled/` markers, and the
  watchdog.
- Uninstall removes exactly what was added.

The loader also carries its own safety files (`/data/.natartos_disabled`,
`/data/.natartos_bootcount`). Their exact behaviour will be confirmed on
hardware and written down in RE.md before anything relies on them.

This touches the verified install path, so it will be designed in the open
and validated on hardware before it ships. NEXT_STEPS.md tracks it.

## Checklist before you share a plugin

- [ ] `rotorlink plugins trust ID` (pinned) and run it once more, as a user would.
- [ ] Install, start, stop, uninstall, install again: no errors, nothing left
      behind (`rotorlink status ID`).
- [ ] `status`, `is_running`, `osd_lines` and `telemetry` are cheap and never
      touch the goggles.
- [ ] Nothing outside `ctx.goggles_dir` on the goggles; nothing outside
      `ctx.data_dir` on the PC.
- [ ] A README that says what it does on the goggles, if anything.

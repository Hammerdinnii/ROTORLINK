"""``opendj plugins new``: a working plugin to start from.

The template is a small, complete plugin (a flight timer) that uses every
extension point a PC-side plugin has: a page in the on-goggles menu, a line in
the OSD readouts, live numbers, and its own data folder. docs/examples/
plugin-flight-timer is this template's output, kept in step by a test.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict

from .base import API_VERSION
from .external import ID_RE, MANIFEST

PLUGIN_PY = '''"""{name}: a ROTORLINK plugin.

Made with `rotorlink plugins new`. It is a complete example of a PC-side plugin:

- a page in the on-goggles menu (Plugins > {name}): start/stop, lap, reset;
- a line in the OSD readouts box while it runs ("T 03:12");
- live numbers for the dashboard (`{id}.seconds`, `{id}.laps`);
- its laps saved in its own data folder (`ctx.data_dir`).

It changes nothing on the goggles (`pc_only=True`), so Install and Uninstall
only switch it on and off. Edit it freely; docs/legacy/PLUGINS.md explains every part.
"""
import json
import time

from opendj.osd.menu import Action, Info, Toggle
from opendj.plugins.base import Plugin, PluginInfo, PluginStatus


def _clock(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{{m:02d}}:{{s:02d}}"


class {cls}(Plugin):
    info = PluginInfo(
        id="{id}",
        name="{name}",
        summary="A flight timer in the goggles' menu and OSD (example plugin).",
        order=200,
        maturity="prototype",
        pc_only=True,
        version="0.1.0",
        author="{author}",
    )
    install_steps = 1
    uninstall_steps = 1

    def __init__(self):
        self._t0 = None          # time.monotonic() when started; None when stopped
        self._laps = []

    # -- what the Companion shows -------------------------------------------
    def status(self, ctx):
        installed = ctx.is_recorded_installed(self.id)
        detail = f"running {{_clock(self.elapsed())}}" if self.is_running() else "stopped"
        return PluginStatus(installed=installed, running=self.is_running(),
                            detail=detail if installed else "PC-side; changes nothing on the goggles",
                            data={{"laps": len(self._laps)}})

    # -- install / uninstall: nothing to put on the goggles ----------------------
    def install(self, ctx, progress):
        progress.step("Nothing to put on the goggles: this plugin runs on the PC")

    def uninstall(self, ctx, progress, allow_unverified_firmware=False):
        progress.step("Switching the timer off")
        self.stop(ctx)

    # -- runtime -----------------------------------------------------------------
    def start(self, ctx):
        self._t0 = time.monotonic()
        self._laps = []
        ctx.log("timer started", source=self.id)

    def stop(self, ctx):
        if self._t0 is not None:
            self._save(ctx)
        self._t0 = None

    def is_running(self):
        return self._t0 is not None

    def elapsed(self):
        return time.monotonic() - self._t0 if self._t0 is not None else 0.0

    def _save(self, ctx):
        (ctx.data_dir / "last_flight.json").write_text(
            json.dumps({{"seconds": round(self.elapsed(), 1), "laps": self._laps}}), encoding="utf-8")

    # -- the on-goggles menu (Plugins > {name}) -----------------------------------
    def menu_items(self, ctx):
        reg = ctx.registry

        def run(on):
            (reg.start if on else reg.stop)(self.id)
            return "✓ timer running" if on else "✓ timer stopped"

        def lap():
            if not self.is_running():
                return "Start the timer first"
            self._laps.append(round(self.elapsed(), 1))
            return f"✓ lap {{len(self._laps)}}: {{_clock(self._laps[-1])}}"

        return [
            Toggle("Timer", get=self.is_running, set=run, on_text="RUNNING", off_text="STOPPED"),
            Info("Elapsed", value=lambda: _clock(self.elapsed())),
            Action("Lap", run=lap, value=lambda: str(len(self._laps))),
        ]

    # -- live numbers and the OSD ---------------------------------------------------
    def telemetry(self, ctx):
        return {{"seconds": round(self.elapsed(), 1), "laps": len(self._laps)}} if self.is_running() else {{}}

    def osd_lines(self, ctx):
        return [f"T {{_clock(self.elapsed())}}"] if self.is_running() else []
'''

README = '''# {name}

A ROTORLINK plugin, made with `rotorlink plugins new {id}`.

    rotorlink plugins            # it is listed, trusted for development
    rotorlink install {id}       # switch it on (PC only)
    rotorlink plugins trust {id} # pin trust to the current files when you share it

Then, while Sim Display streams: double-press Back on the goggles, open
Plugins > {name}, start the timer. With the OSD readouts on, it shows as
"T 00:42" in the readout box.

See docs/legacy/PLUGINS.md in the ROTORLINK repository.
'''


def class_name(plugin_id: str) -> str:
    return "".join(part.capitalize() for part in plugin_id.split("_") if part) + "Plugin"


def render(plugin_id: str, name: str = "", author: str = "") -> Dict[str, str]:
    """The files of a new plugin: ``{filename: text}``."""
    if not ID_RE.match(plugin_id):
        raise ValueError("a plugin id is 2-40 characters: a-z, 0-9 and _, starting with a letter")
    name = (name or plugin_id.replace("_", " ").capitalize()).replace('"', "'")
    author = re.sub(r'["\\\n]', "", author or "you")
    cls = class_name(plugin_id)
    manifest = {"id": plugin_id, "name": name,
                "summary": "A flight timer in the goggles' menu and OSD (example plugin).",
                "version": "0.1.0", "author": author, "api": API_VERSION,
                "entry": f"plugin:{cls}", "maturity": "prototype", "pc_only": True, "order": 200}
    return {
        MANIFEST: json.dumps(manifest, indent=2) + "\n",
        "plugin.py": PLUGIN_PY.format(id=plugin_id, name=name, author=author, cls=cls),
        "README.md": README.format(id=plugin_id, name=name),
    }


def write(folder: Path, plugin_id: str, name: str = "", author: str = "") -> Path:
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError(f"{folder} already exists and is not empty")
    folder.mkdir(parents=True, exist_ok=True)
    for fname, text in render(plugin_id, name, author).items():
        (folder / fname).write_text(text, encoding="utf-8")
    return folder

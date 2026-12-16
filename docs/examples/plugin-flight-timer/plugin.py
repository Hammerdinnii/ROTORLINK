"""Flight timer: a ROTORLINK plugin.

Made with `rotorlink plugins new`. It is a complete example of a PC-side plugin:

- a page in the on-goggles menu (Plugins > Flight timer): start/stop, lap, reset;
- a line in the OSD readouts box while it runs ("T 03:12");
- live numbers for the dashboard (`flight_timer.seconds`, `flight_timer.laps`);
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
    return f"{m:02d}:{s:02d}"


class FlightTimerPlugin(Plugin):
    info = PluginInfo(
        id="flight_timer",
        name="Flight timer",
        summary="A flight timer in the goggles' menu and OSD (example plugin).",
        order=200,
        maturity="prototype",
        pc_only=True,
        version="0.1.0",
        author="ROTORLINK",
    )
    install_steps = 1
    uninstall_steps = 1

    def __init__(self):
        self._t0 = None          # time.monotonic() when started; None when stopped
        self._laps = []

    # -- what the Companion shows -------------------------------------------
    def status(self, ctx):
        installed = ctx.is_recorded_installed(self.id)
        detail = f"running {_clock(self.elapsed())}" if self.is_running() else "stopped"
        return PluginStatus(installed=installed, running=self.is_running(),
                            detail=detail if installed else "PC-side; changes nothing on the goggles",
                            data={"laps": len(self._laps)})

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
            json.dumps({"seconds": round(self.elapsed(), 1), "laps": self._laps}), encoding="utf-8")

    # -- the on-goggles menu (Plugins > Flight timer) -----------------------------------
    def menu_items(self, ctx):
        reg = ctx.registry

        def run(on):
            (reg.start if on else reg.stop)(self.id)
            return "✓ timer running" if on else "✓ timer stopped"

        def lap():
            if not self.is_running():
                return "Start the timer first"
            self._laps.append(round(self.elapsed(), 1))
            return f"✓ lap {len(self._laps)}: {_clock(self._laps[-1])}"

        return [
            Toggle("Timer", get=self.is_running, set=run, on_text="RUNNING", off_text="STOPPED"),
            Info("Elapsed", value=lambda: _clock(self.elapsed())),
            Action("Lap", run=lap, value=lambda: str(len(self._laps))),
        ]

    # -- live numbers and the OSD ---------------------------------------------------
    def telemetry(self, ctx):
        return {"seconds": round(self.elapsed(), 1), "laps": len(self._laps)} if self.is_running() else {}

    def osd_lines(self, ctx):
        return [f"T {_clock(self.elapsed())}"] if self.is_running() else []

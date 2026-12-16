"""Discover plugins, order them by dependency, and drive their lifecycle.

The registry is the one place front ends talk to: ``registry.install("sim_display")``
resolves dependencies, runs each plugin's ``install`` with a
:class:`~opendj.core.events.ProgressReporter`, records the result, and emits a
status event. Errors propagate as typed :class:`~opendj.core.errors.OpendjError`
so the GUI/CLI can show the message and its recovery hint.

Only one install/uninstall/start runs at a time, whichever front end asked
(the GUI and the dashboard share one registry): two device operations at once
could interleave writes to the goggles.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional

from ..core.errors import OpendjError
from ..core.events import ProgressReporter
from .base import Plugin, PluginStatus
from .context import PluginContext


class Registry:
    def __init__(self, ctx: PluginContext):
        self.ctx = ctx
        ctx.registry = self
        self._plugins: Dict[str, Plugin] = {}
        self._scopes: Dict[str, object] = {}
        self._op_lock = threading.Lock()
        #: ``{"op": ..., "plugin": ...}`` while an operation runs, else None.
        self.current_op: Optional[dict] = None

    # -- registration -------------------------------------------------------
    def register(self, plugin: Plugin) -> None:
        self._plugins[plugin.id] = plugin

    def get(self, plugin_id: str) -> Plugin:
        try:
            return self._plugins[plugin_id]
        except KeyError:
            raise OpendjError(f"Unknown plugin '{plugin_id}'.",
                              hint="Run 'rotorlink plugins' to list available plugins.")

    def all(self) -> List[Plugin]:
        return sorted(self._plugins.values(), key=lambda p: (p.info.order, p.info.id))

    def reload_third_party(self, plugin_id: str) -> Optional[Plugin]:
        """Load one third-party plugin again after it was added, trusted,
        untrusted or removed, so the change shows without restarting OPENDJ.

        Returns the plugin now registered under ``plugin_id`` (loaded, or a
        placeholder saying why not), or None once its folder is gone."""
        from .external import load_one

        current = self._plugins.get(plugin_id)
        if current is not None and getattr(current, "origin", "built-in") == "built-in":
            raise OpendjError(f"'{plugin_id}' is built into OPENDJ.")
        if (self.current_op or {}).get("plugin") == plugin_id:
            name = current.info.name if current is not None else plugin_id
            raise OpendjError(f"{name} is busy.", hint="Wait for it to finish.")
        if current is not None and current.is_running():
            raise OpendjError(f"Stop {current.info.name} first.")
        built_in = {p.id for p in self._plugins.values() if getattr(p, "origin", "built-in") == "built-in"}
        plugin = load_one(self.ctx.paths, plugin_id, reserved_ids=built_in,
                          log=lambda m: self.ctx.log(m, source="plugins"))
        if plugin is None:
            self._plugins.pop(plugin_id, None)
            self._scopes.pop(plugin_id, None)
        else:
            self.register(plugin)
        return plugin

    def context_for(self, plugin: Plugin):
        """The context a plugin's methods are called with: the shared one for
        OPENDJ's own plugins, a guarded :class:`~.external.PluginScope` for
        third-party ones."""
        if getattr(plugin, "origin", "built-in") == "built-in":
            return self.ctx
        scope = self._scopes.get(plugin.id)
        if scope is None:
            from .external import PluginScope
            scope = self._scopes[plugin.id] = PluginScope(self.ctx, plugin.id)
        return scope

    # -- status -------------------------------------------------------------
    def status(self, plugin_id: str) -> PluginStatus:
        plugin = self.get(plugin_id)
        try:
            return plugin.status(self.context_for(plugin))
        except Exception as exc:  # noqa: BLE001 - status must never raise
            return PluginStatus(available=plugin.available()[0], detail=f"status error: {exc}")

    def statuses(self) -> Dict[str, dict]:
        out = {}
        for p in self.all():
            st = self.status(p.id)
            d = st.as_dict()
            d.update(id=p.id, name=p.info.name, summary=p.info.summary,
                     order=p.info.order, maturity=p.info.maturity, requires=list(p.info.requires),
                     pc_only=p.info.pc_only, origin=getattr(p, "origin", "built-in"),
                     version=p.info.version, author=p.info.author,
                     managed_by_app=bool(getattr(p, "managed_by_app", False)))
            out[p.id] = d
        return out

    # -- dependency order ---------------------------------------------------
    def _install_order(self, plugin_id: str, seen=None) -> List[str]:
        seen = seen if seen is not None else []
        if plugin_id in seen:
            return seen
        for dep in self.get(plugin_id).info.requires:
            self._install_order(dep, seen)
        if plugin_id not in seen:
            seen.append(plugin_id)
        return seen

    # -- lifecycle ----------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._op_lock.locked()

    @contextmanager
    def _operation(self, op: str, plugin_id: str) -> Iterator[None]:
        if not self._op_lock.acquire(blocking=False):
            cur = self.current_op or {}
            raise OpendjError(
                f"Another operation ({cur.get('op', '?')} {cur.get('plugin', '')}) is still running.",
                hint="Wait for it to finish, then try again.")
        self.current_op = {"op": op, "plugin": plugin_id}
        try:
            yield
        finally:
            self.current_op = None
            self._op_lock.release()

    def install(self, plugin_id: str) -> None:
        """Install ``plugin_id`` and any dependencies not already installed."""
        with self._operation("install", plugin_id):
            try:
                self._install(plugin_id)
            finally:
                self.ctx.invalidate_detect()   # developer mode may have changed

    def _install(self, plugin_id: str) -> None:
        for pid in self._install_order(plugin_id):
            plugin = self.get(pid)
            ok, reason = plugin.available()
            if not ok:
                raise OpendjError(f"{plugin.info.name} cannot be installed in this build.", hint=reason)
            if pid != plugin_id and plugin.status(self.context_for(plugin)).installed:
                self.ctx.log(f"dependency '{pid}' already installed", source=pid)
                continue
            steps = getattr(plugin, "install_steps", 0)
            progress = ProgressReporter(self.ctx.bus, f"install:{pid}", total=steps, source=pid)
            try:
                plugin.install(self.context_for(plugin), progress)
                self.ctx.record_installed(pid, True, name=plugin.info.name)
                progress.finish(ok=True, message=f"{plugin.info.name} installed")
                self.ctx.bus.status(f"plugin:{pid}", "installed", plugin.info.name)
            except OpendjError as exc:
                progress.finish(ok=False, message=exc.message)
                self.ctx.bus.status(f"plugin:{pid}", "error", exc.message, hint=exc.hint)
                raise
            except Exception as exc:  # noqa: BLE001 - wrap unexpected errors
                progress.finish(ok=False, message=str(exc))
                self.ctx.bus.status(f"plugin:{pid}", "error", str(exc))
                raise OpendjError(f"Installing {plugin.info.name} failed unexpectedly.",
                                  hint=str(exc)) from exc

    def uninstall(self, plugin_id: str, allow_unverified_firmware: bool = False) -> None:
        """Remove ``plugin_id``. ``allow_unverified_firmware`` only after the user
        agreed to it (see :class:`~opendj.core.errors.FilesKeptOnUnverifiedFirmware`)."""
        plugin = self.get(plugin_id)
        with self._operation("uninstall", plugin_id):
            steps = getattr(plugin, "uninstall_steps", 0)
            progress = ProgressReporter(self.ctx.bus, f"uninstall:{plugin_id}", total=steps,
                                        source=plugin_id)
            try:
                pctx = self.context_for(plugin)
                if allow_unverified_firmware:
                    plugin.uninstall(pctx, progress, allow_unverified_firmware=True)
                else:                       # plugins written before the option keep working
                    plugin.uninstall(pctx, progress)
                self.ctx.record_installed(plugin_id, False)
                progress.finish(ok=True, message=f"{plugin.info.name} removed; device left clean")
                self.ctx.bus.status(f"plugin:{plugin_id}", "removed", plugin.info.name)
            except OpendjError as exc:
                progress.finish(ok=False, message=exc.message)
                self.ctx.bus.status(f"plugin:{plugin_id}", "error", exc.message, hint=exc.hint)
                raise
            except Exception as exc:  # noqa: BLE001 - wrap unexpected errors (e.g. adb timed out)
                progress.finish(ok=False, message=str(exc))
                self.ctx.bus.status(f"plugin:{plugin_id}", "error", str(exc))
                raise OpendjError(f"Removing {plugin.info.name} failed unexpectedly.",
                                  hint=str(exc)) from exc
            finally:
                self.ctx.invalidate_detect()

    def start(self, plugin_id: str) -> None:
        plugin = self.get(plugin_id)
        with self._operation("start", plugin_id):
            plugin.start(self.context_for(plugin))

    # -- the ROTORLINK platform on the goggles (rld) -------------------------
    def _goggles(self, op: str):
        pre = self.ctx.detect(max_age=0)
        return self.ctx.open_goggles(log=self.ctx.logger(op), state=pre if pre.present else None)

    def _rld_op(self, op: str, fn):
        """Run ``fn(adb, log)`` serialised with the other device operations."""
        with self._operation(op, "goggles"):
            try:
                return fn(self._goggles("rotorlink"), self.ctx.logger("rotorlink"))
            finally:
                self.ctx.invalidate_detect()

    def session_start(self):
        """Start the mods as at boot (``rld start``); waits for rld's health check."""
        from ..platform import rld
        s = self._rld_op("session-start", lambda adb, log: rld.start(adb, log=log))
        self.ctx.bus.status("rotorlink", "started", s.summary() if s else "")
        return s

    def session_stop(self) -> None:
        """End the session: the goggles' own UI comes back."""
        from ..platform import rld
        self._rld_op("session-stop", lambda adb, log: rld.stop(adb, log=log))
        self.ctx.bus.status("rotorlink", "stopped", "the goggles' own UI is back")

    def session_restart(self):
        """Reload a running session (new settings), or start one."""
        from ..platform import rld
        s = self._rld_op("session-restart", lambda adb, log: rld.restart(adb, log=log))
        self.ctx.bus.status("rotorlink", "started", s.summary() if s else "")
        return s

    def set_boot_mode(self, mode: str):
        """Start at power-on: ``on``, ``off`` or ``never`` (rld's kill switch)."""
        from ..platform import rld
        s = self._rld_op("boot", lambda adb, log: rld.set_boot_mode(adb, mode, log=log))
        self.ctx.bus.status("rotorlink", "boot", s.boot_mode)
        return s

    def mod_config(self, mod: str, values=None) -> dict:
        """A mod's settings on the goggles; with ``values`` set them first (``rld config``)."""
        from ..platform import rld

        def run(adb, _log):
            rld.require_status(adb)
            if values:
                return rld.config_set(adb, mod, values)
            return {"ok": True, "mod": mod, "config": rld.config_get(adb, mod)}
        return self._rld_op("config", run)

    def rld_log(self, lines: int = 300) -> str:
        from ..platform import rld

        def run(adb, _log):
            rld.require_status(adb)
            return rld.log(adb, lines)
        return self._rld_op("logs", run)

    def legacy_clean(self, yes: bool = False):
        """Find (and with ``yes`` remove) what the 0.4 Companion left on the goggles."""
        from ..platform import legacy
        res = self._rld_op("legacy-clean", lambda adb, log: legacy.clean(adb, yes=yes, log=log))
        if yes:
            self.ctx.bus.status("legacy", "cleaned", f"{len(res.removed)} removed, {len(res.kept)} kept")
        return res

    def check_device(self):
        """Read-only report on the connected goggles (:mod:`opendj.device.check`).

        Serialised with install/uninstall/start so its memory read never runs
        alongside a change to the goggles."""
        from ..device.check import run_check

        with self._operation("check", "goggles"):
            try:
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(log=self.ctx.logger("check"), state=pre if pre.present else None)
                report = run_check(adb)
                report.enabled_service_mode = bool(pre.service_mode_needed)
                return report
            finally:
                self.ctx.invalidate_detect()

    def survey_device(self):
        """Read-only survey of what the goggles expose (:mod:`opendj.device.survey`),
        for the research tracks. Serialised like :meth:`check_device`."""
        from ..device.survey import run_survey

        with self._operation("survey", "goggles"):
            try:
                pre = self.ctx.detect(max_age=0)
                log = self.ctx.logger("survey")
                adb = self.ctx.open_goggles(log=log, state=pre if pre.present else None)
                return run_survey(adb, log=log)
            finally:
                self.ctx.invalidate_detect()

    # -- partition backup & Sparrow2 radio health (serialised) --------------
    @property
    def backups_root(self):
        return self.ctx.paths.data / "backups"

    def backup_list(self) -> list:
        from ..device.backup import list_backups
        return list_backups(self.backups_root)

    def backup_create(self, out_dir=None, only=None, include_userdata: bool = False):
        """Double-verified read-only SHA-256 partition backup (:mod:`opendj.device.backup`)."""
        from pathlib import Path

        from ..device import firmware as fw_mod
        from ..device.backup import create_backup, default_backup_dir

        with self._operation("backup", "goggles"):
            progress = ProgressReporter(self.ctx.bus, "backup:create", total=4, source="backup")
            try:
                log = self.ctx.logger("backup")
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(log=log, state=pre if pre.present else None)
                if out_dir is None:
                    prod = (adb.shell("getprop ro.product.device 2>/dev/null") or "").strip()
                    fw = fw_mod.detect(adb, product=prod)
                    dest = default_backup_dir(self.backups_root, prod, fw.version)
                else:
                    dest = Path(out_dir)
                summary = create_backup(
                    adb, dest, only=only, include_userdata=include_userdata,
                    step=progress.step, log=log,
                )
                progress.finish(ok=True, message=f"Backed up {len(summary.partitions)} partitions")
                self.ctx.bus.status("backup", "created", str(summary.backup_dir))
                return summary
            except OpendjError as exc:
                progress.finish(ok=False, message=exc.message)
                self.ctx.bus.status("backup", "error", exc.message, hint=exc.hint)
                raise
            except Exception as exc:  # noqa: BLE001
                progress.finish(ok=False, message=str(exc))
                self.ctx.bus.status("backup", "error", str(exc))
                raise OpendjError("Partition backup failed unexpectedly.", hint=str(exc)) from exc
            finally:
                self.ctx.invalidate_detect()

    def backup_verify(self, backup_dir, check_live: bool = False):
        """Verify a backup archive offline or against connected goggles."""
        from pathlib import Path

        from ..device.backup import verify_backup

        if not check_live:
            return verify_backup(Path(backup_dir))
        with self._operation("backup-verify", "goggles"):
            try:
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(
                    log=self.ctx.logger("backup"), state=pre if pre.present else None
                )
                return verify_backup(Path(backup_dir), adb=adb)
            finally:
                self.ctx.invalidate_detect()

    def backup_restore(self, backup_dir, partitions=None, confirm: bool = False):
        """9-Gate Safe Partition Restore (:mod:`opendj.device.backup`)."""
        from pathlib import Path

        from ..device.backup import restore_backup

        with self._operation("backup-restore", "goggles"):
            progress = ProgressReporter(self.ctx.bus, "backup:restore", total=9, source="backup")
            try:
                log = self.ctx.logger("backup")
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(log=log, state=pre if pre.present else None)
                rep = restore_backup(
                    adb, Path(backup_dir), partitions=partitions, confirm=confirm,
                    step=progress.step, log=log,
                )
                progress.finish(ok=True, message=f"Restored {len(rep.restored)} partition(s)")
                self.ctx.bus.status("backup", "restored", ", ".join(rep.restored) or "unchanged")
                return rep
            except OpendjError as exc:
                progress.finish(ok=False, message=exc.message)
                self.ctx.bus.status("backup", "error", exc.message, hint=exc.hint)
                raise
            except Exception as exc:  # noqa: BLE001
                progress.finish(ok=False, message=str(exc))
                self.ctx.bus.status("backup", "error", str(exc))
                raise OpendjError("Partition restore failed unexpectedly.", hint=str(exc)) from exc
            finally:
                self.ctx.invalidate_detect()

    def sparrow2_probe(self):
        """Read-only probe of the headset's internal Sparrow2 5.8 GHz radio die."""
        from ..device.sparrow2 import probe_sparrow2

        with self._operation("sparrow2-probe", "goggles"):
            try:
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(
                    log=self.ctx.logger("sparrow2"), state=pre if pre.present else None
                )
                return probe_sparrow2(adb)
            finally:
                self.ctx.invalidate_detect()

    def ui_probe(self, out_dir=None, all_libs: bool = False, libs=()):
        """Copy DJI's own UI program files off the goggles for the menu mapping (reads only)."""
        from ..device.ui_probe import collect_ui_files

        with self._operation("ui-probe", "goggles"):
            try:
                log = self.ctx.logger("dji_ui")
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(log=log, state=pre if pre.present else None)
                return collect_ui_files(adb, out_dir, all_libs=all_libs, libs=libs,
                                        keymap_file=self.ctx.keymaps.path, log=log)
            finally:
                self.ctx.invalidate_detect()

    def sparrow2_rescue(self, allow_reset: bool = False) -> dict:
        """Inspect Sparrow2 die state and optionally trigger a volatile USB reset."""
        from ..device.sparrow2 import rescue_sparrow2_die

        with self._operation("sparrow2-rescue", "goggles"):
            try:
                log = self.ctx.logger("sparrow2")
                pre = self.ctx.detect(max_age=0)
                adb = self.ctx.open_goggles(log=log, state=pre if pre.present else None)
                return rescue_sparrow2_die(adb, allow_reset=allow_reset, log=log)
            finally:
                self.ctx.invalidate_detect()

    def stop(self, plugin_id: str) -> None:
        """Stop a plugin's runtime. Not serialised with the other operations:
        stopping is always safe and idempotent, and must work while one runs."""
        plugin = self.get(plugin_id)
        try:
            plugin.stop(self.context_for(plugin))
        finally:
            self._clear_layers(plugin)

    def _clear_layers(self, plugin: Plugin) -> None:
        """A stopped third-party plugin leaves nothing drawn in the picture."""
        if getattr(plugin, "origin", "built-in") != "built-in":
            from .external import layer_prefix
            self.ctx.overlay.hide_prefix(layer_prefix(plugin.id))

    def autostart(self) -> None:
        """Start the runtime of each installed plugin that asks for it
        (``Plugin.autostart``: PC-side runtimes only). Never raises."""
        for plugin in self.all():
            if not getattr(plugin, "autostart", False):
                continue
            try:
                if self.ctx.is_recorded_installed(plugin.id):
                    self.start(plugin.id)
            except Exception as exc:  # noqa: BLE001
                self.ctx.log(f"starting {plugin.id}: {exc}", level="warning", source=plugin.id)

    def menu_items(self, plugin_id: str) -> list:
        """A plugin's extra menu lines; a plugin bug yields none, not a broken menu."""
        try:
            plugin = self.get(plugin_id)
            return list(plugin.menu_items(self.context_for(plugin)) or [])
        except Exception as exc:  # noqa: BLE001
            self.ctx.log(f"menu items: {exc}", level="warning", source=plugin_id)
            return []

    def plugin_telemetry(self, plugin_id: str) -> dict:
        """One plugin's own live numbers, unprefixed (the dashboard shows them
        on its card). Best-effort: a plugin bug yields none."""
        try:
            plugin = self.get(plugin_id)
            return dict(plugin.telemetry(self.context_for(plugin)) or {})
        except Exception:  # noqa: BLE001
            return {}

    def telemetry(self) -> dict:
        """Every plugin's live numbers merged (the OSD readouts read this).
        A third-party plugin's keys are prefixed with its id (``flight_timer.s``),
        so it can never change what the built-in readouts show."""
        out: dict = {}
        for plugin in self.all():
            try:
                tel = plugin.telemetry(self.context_for(plugin)) or {}
            except Exception:  # noqa: BLE001 - telemetry is best-effort
                continue
            if getattr(plugin, "origin", "built-in") != "built-in":
                tel = {f"{plugin.id}.{k}": v for k, v in tel.items()}
            out.update(tel)
        return out

    #: At most this many OSD lines per plugin, this many characters each.
    OSD_LINES_PER_PLUGIN, OSD_LINE_CHARS = 2, 24

    def osd_lines(self) -> List[str]:
        """Short lines plugins add to the OSD readouts box (``Plugin.osd_lines``)."""
        out: List[str] = []
        for plugin in self.all():
            try:
                lines = plugin.osd_lines(self.context_for(plugin)) or []
            except Exception:  # noqa: BLE001 - the OSD must never break on a plugin
                continue
            out += [str(t)[:self.OSD_LINE_CHARS] for t in list(lines)[:self.OSD_LINES_PER_PLUGIN]]
        return out

    def shutdown(self) -> None:
        """Stop every plugin's runtime (app exit). Never raises."""
        for plugin in self.all():
            try:
                plugin.stop(self.context_for(plugin))
            except Exception as exc:  # noqa: BLE001
                self.ctx.log(f"stopping {plugin.id} on exit: {exc}", level="warning", source=plugin.id)
            self._clear_layers(plugin)


def builtin_plugins() -> List[Plugin]:
    """OPENDJ's own plugins. They use the same contract as anyone else's."""
    from .analog_vrx.plugin import AnalogVrxPlugin
    from .dji_ui_theme.plugin import DjiUiThemePlugin
    from .native_video.plugin import NativeVideoPlugin
    from .osd_font.plugin import OsdFontPlugin
    from .osd_menu.plugin import OsdMenuPlugin
    from .pip.plugin import PipPlugin
    from .sim_display.plugin import SimDisplayPlugin

    return [SimDisplayPlugin(), OsdMenuPlugin(), OsdFontPlugin(), NativeVideoPlugin(),
            AnalogVrxPlugin(), PipPlugin(), DjiUiThemePlugin()]


def build_registry(ctx: PluginContext, external: bool = True) -> Registry:
    """A registry with the built-in plugins and, unless ``external`` is False,
    every third-party plugin found (:mod:`.external`; untrusted ones are listed
    but not run)."""
    reg = Registry(ctx)
    for plugin in builtin_plugins():
        reg.register(plugin)
    if external:
        from .external import load_all
        for plugin in load_all(ctx.paths, reserved_ids=set(reg._plugins),
                               log=lambda m: ctx.log(m, source="plugins")):
            reg.register(plugin)
    return reg

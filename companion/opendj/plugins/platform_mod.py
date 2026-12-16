"""Built-in features whose goggles side is a mod of the ROTORLINK platform.

The mod is installed, updated and removed by the ROTORLINK app (it verifies the bundle and
keeps a rollback); the Companion shows whether the goggles have it, from ``rld status``,
and keeps its PC-side part (streaming, font design, channel planning).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.errors import ManagedByApp
from .base import Plugin, PluginStatus

if TYPE_CHECKING:
    from ..core.events import ProgressReporter
    from .context import PluginContext


class PlatformModPlugin(Plugin):
    #: The mod's id in the platform's index (``rld status`` mods)
    mod_id = ""
    managed_by_app = True
    install_steps = 0
    uninstall_steps = 0

    def install(self, ctx: "PluginContext", progress: "ProgressReporter") -> None:
        raise ManagedByApp(self.info.name, self.mod_id)

    def uninstall(self, ctx: "PluginContext", progress: "ProgressReporter",
                  allow_unverified_firmware: bool = False) -> None:
        raise ManagedByApp(self.info.name, self.mod_id)

    def pc_detail(self, ctx: "PluginContext") -> str:
        """What the PC side does now, added to the status line. Default: nothing."""
        return ""

    def pc_running(self) -> bool:
        return self.is_running()

    def status(self, ctx: "PluginContext") -> PluginStatus:
        dev = ctx.detect()
        data = {"mod": self.mod_id, "managed_by_app": True, "device": dev.as_dict()}
        running = self.pc_running()
        pc = self.pc_detail(ctx)
        recorded = ctx.is_recorded_installed(self.id)
        if not dev.adb_ready:
            where = dev.detail if dev.present else "goggles not connected"
            seen = f"; the {self.mod_id} mod was on them last time" if recorded else ""
            return PluginStatus(installed=recorded, running=running, available=True,
                                detail=_join(pc, where + seen), data=data)
        s = ctx.rld_status(state=dev)
        has = bool(s and s.has_mod(self.mod_id))
        if has != recorded:
            ctx.record_installed(self.id, has, name=self.info.name)
        if s is None:
            detail = "ROTORLINK is not installed on these goggles: install it with the ROTORLINK app"
        elif not has:
            detail = f"the {self.mod_id} mod is not installed: add it in the ROTORLINK app"
        else:
            data.update(version=s.mod_version(self.mod_id), session=s.session_state)
            ver = s.mod_version(self.mod_id) or ""
            detail = f"{self.mod_id} {ver} on the goggles; mods {s.session_state}"
        return PluginStatus(installed=has, running=running, available=True, detail=_join(pc, detail),
                            data=data)


def _join(*parts: str) -> str:
    return " · ".join(p for p in parts if p)

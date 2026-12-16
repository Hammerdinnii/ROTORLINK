"""Typed errors with user-facing recovery hints.

Every error OPENDJ raises for the user carries two things the GUI and dashboard
can show directly:

- ``message``: one calm sentence saying what went wrong, no jargon;
- ``hint``:    one calm sentence saying what to try next.

Catching code never has to invent recovery text — it is attached at the raise
site, close to the knowledge of what actually failed. This mirrors the
device-safety posture of the upstream project: fail closed, say why, and tell
the pilot exactly how to get back to a known-good state.
"""
from __future__ import annotations


class OpendjError(Exception):
    """Base class for every error meant to reach the user.

    ``message`` is shown as the headline; ``hint`` (optional) as the next-step
    line. ``str(err)`` is the two joined, so plain logging still reads well.
    """

    #: Shown when a subclass does not set its own.
    default_hint = ""

    def __init__(self, message: str, hint: str | None = None):
        self.message = message
        self.hint = hint if hint is not None else self.default_hint
        super().__init__(f"{message} — {self.hint}" if self.hint else message)

    def as_dict(self) -> dict:
        """JSON-serialisable form for the dashboard / API."""
        return {"error": type(self).__name__, "message": self.message, "hint": self.hint}


# ---- device detection ------------------------------------------------------

class DeviceNotFound(OpendjError):
    """No DJI goggles were found on USB."""
    default_hint = (
        "Plug the Goggles 3 into the PC with a USB-C data cable, power them on, "
        "and make sure no other DJI software is using them."
    )


class TwoGogglesError(OpendjError):
    """More than one supported goggles is connected and none was chosen."""
    default_hint = "Unplug all but the one you want to use, then try again."


class UnsupportedModel(OpendjError):
    """The connected device is not a supported DJI headset."""
    default_hint = (
        "This version of OPENDJ supports DJI Goggles 3 and DJI Goggles N3 only. "
        "Nothing was sent to the connected device."
    )


class UnsupportedFirmware(OpendjError):
    """The goggles firmware is not one OPENDJ knows how to enter safely."""
    default_hint = (
        "This firmware is not in OPENDJ's verified list. OPENDJ refused to touch "
        "the device rather than guess. See docs/legacy/SAFETY.md and RE.md."
    )


# ---- service mode / deployment ---------------------------------------------

class ServiceModeError(OpendjError):
    """Could not enable the temporary developer mode (ADB) over USB."""
    default_hint = (
        "Power the goggles off and on, wait until they show their own screen, "
        "reconnect the USB-C cable, and try again."
    )


class VendorRefused(OpendjError):
    """A device-safety gate refused to modify the goggles. Nothing was changed."""
    default_hint = (
        "OPENDJ stopped before changing the goggles because a safety check did "
        "not pass. The device was left untouched."
    )


class DeployError(OpendjError):
    """A step of installing or removing a plugin on the goggles failed."""
    default_hint = (
        "OPENDJ tried to roll the change back and restore the stock UI. If the "
        "goggles look wrong, power them off and on to return to stock."
    )


class FilesKeptOnUnverifiedFirmware(DeployError):
    """Uninstall stopped the receiver but kept OPENDJ's ``/vendor`` files: removing
    them needs the SELinux write on a firmware OPENDJ has not verified. The
    caller may run Uninstall again with ``allow_unverified_firmware=True`` once
    the user has agreed to that."""


class ManagedByApp(OpendjError):
    """A mod on the goggles is installed, updated and removed with the ROTORLINK app."""

    def __init__(self, name: str, mod_id: str = ""):
        what = f"the {mod_id} mod" if mod_id else name
        super().__init__(
            f"{name} on the goggles is {what}, which the ROTORLINK app installs and removes.",
            "Run 'rotorlink app' (or click 'Open the ROTORLINK app'), connect the goggles there "
            "and manage the mod on its Mods page.")


class BackupError(OpendjError):
    """A partition backup, verification, or 9-gate restore check failed safely."""
    default_hint = (
        "Keep the goggles connected over a reliable USB-C cable and run "
        "'opendj backup verify' before attempting any restore."
    )


# ---- media / streaming -----------------------------------------------------

class StreamError(OpendjError):
    """The PC-side capture/encode/stream pipeline failed."""
    default_hint = "Check that FFmpeg is installed and a supported encoder is available."


# ---- external tools --------------------------------------------------------

class ToolNotFound(OpendjError):
    """A required external program (ffmpeg or adb) was not found."""

    def __init__(self, tool: str, hint: str | None = None):
        self.tool = tool
        super().__init__(
            f"The external program '{tool}' was not found.",
            hint
            or (
                "Install Android platform-tools (adb) and put it on PATH, or set "
                "OPENDJ_ADB."
                if tool == "adb"
                else "Install FFmpeg and put it on PATH, or set OPENDJ_FFMPEG."
            ),
        )

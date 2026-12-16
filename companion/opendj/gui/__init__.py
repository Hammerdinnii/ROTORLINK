"""The PySide6 Companion GUI.

A polished, one-window app: a device card that auto-detects the goggles, a card
per plugin with Install / Uninstall / Start / Stop, a big progress bar with
status messages, and a live log. The engine runs off the UI thread; events reach
the UI through a Qt signal bridge over the same :class:`~opendj.core.events.EventBus`.

Import is lazy from the entry point so the CLI works without PySide6 installed.
"""

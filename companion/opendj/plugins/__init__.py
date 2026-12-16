"""The modular plugin system and the feature plugins.

Every OPENDJ feature is a :class:`~opendj.plugins.base.Plugin`: an independent,
installable component with its own ``install``, ``uninstall``, ``status`` and
(optionally) ``start``/``stop``. The :class:`~opendj.plugins.registry.Registry`
discovers them, orders them by dependency, and drives install/uninstall with
progress reporting. A plugin that is not ready in this build (a research or
planned feature) advertises itself as unavailable with a reason, so the UI can
show it greyed out rather than hiding the roadmap.
"""
from .base import Plugin, PluginInfo, PluginStatus
from .context import PluginContext
from .registry import Registry, build_registry

__all__ = ["Plugin", "PluginInfo", "PluginStatus", "PluginContext", "Registry", "build_registry"]

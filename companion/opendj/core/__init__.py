"""Device-independent core: events, errors, logging, config.

Nothing in this package touches USB, adb or the goggles. It is safe to import
from anywhere (GUI, dashboard, CLI, tests) without side effects.
"""
from .errors import (
    DeployError,
    DeviceNotFound,
    OpendjError,
    ServiceModeError,
    StreamError,
    ToolNotFound,
    TwoGogglesError,
    UnsupportedFirmware,
    UnsupportedModel,
    VendorRefused,
)
from .events import (
    Event,
    EventBus,
    LogEvent,
    ProgressEvent,
    ProgressReporter,
    StatusEvent,
)

__all__ = [
    "Event",
    "EventBus",
    "LogEvent",
    "ProgressEvent",
    "ProgressReporter",
    "StatusEvent",
    "OpendjError",
    "DeviceNotFound",
    "TwoGogglesError",
    "UnsupportedModel",
    "UnsupportedFirmware",
    "ServiceModeError",
    "VendorRefused",
    "DeployError",
    "StreamError",
    "ToolNotFound",
]

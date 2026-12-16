"""The local web dashboard: device status, plugin management, and live logs.

Served by the Companion on localhost using only the Python standard library
(``http.server``) — no web framework to install. The browser polls small JSON
endpoints; plugin install/uninstall/start/stop run on a background thread and
stream their progress through the same event bus the GUI uses.
"""

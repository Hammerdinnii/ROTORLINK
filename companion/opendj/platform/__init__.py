"""The Companion's side of the ROTORLINK platform on the goggles.

The goggles run ``rld`` (launcher, supervisor and installer) from
``/vendor/rotorlink/current``; the mods, installing and removing them, and start at
power-on belong to it and to the ROTORLINK web app. The Companion reads ``rld``'s
status and log, starts and stops a session, sets the boot start and mod settings
(:mod:`.rld`), serves the web app locally (:mod:`.webapp`), and removes what the 0.4
Companion left on the goggles (:mod:`.legacy`).
"""

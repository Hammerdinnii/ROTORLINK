rotorlink — release bundle
============================

Run the app from this folder (no internet, no build, no installs besides Node.js):

    node serve.mjs

then open http://localhost:5199/app/ in Chrome, Edge, Brave or Opera, plug in the goggles
and click Connect. (Another port: node serve.mjs 8080 — the browser's USB permission is
per address.)

What is in here
  site/          the web app, as on https://rotorlink.dev/app/
  serve.mjs      a small local server for site/ (Node.js only)
  bundle.json,
  files/         the goggles' side (mods, runtime): `rl install --bundle=<this zip>`
                 installs it without building (from a checkout, see docs/dev.md)

Experimental software, early and not made or supported by DJI. Use it at your own risk.
Source, docs and the checksums of this release: https://github.com/Hammerdinnii/ROTORLINK

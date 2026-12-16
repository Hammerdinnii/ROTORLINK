"""On-screen display for the goggles: the Font Engine and the on-goggles menu.

Framework-agnostic and standard-library only, like :mod:`opendj.core`:

- :mod:`.png`, :mod:`.canvas`  — a PNG codec and an RGBA canvas (+ NC01 icons);
- :mod:`.fontpack`, :mod:`.fonts`, :mod:`.stockfont`, :mod:`.text` — the Font
  Engine: pack format, pack store, stock fallback, text rendering;
- :mod:`.menu`, :mod:`.theme`, :mod:`.render`, :mod:`.input`, :mod:`.surface`,
  :mod:`.controller` — the on-goggles menu.

See docs/legacy/MENU_AND_FONTS.md.
"""

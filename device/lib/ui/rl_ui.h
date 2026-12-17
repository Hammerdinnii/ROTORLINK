/*
 * rl_ui — a small toolkit for full-screen apps on the goggles. A mod uses it by
 * adding "use": ["ui"] to a program in mod.json.
 *
 * While open, the app owns the screen and the buttons:
 *   - pixels: the app draws into a 1920x1080 BGRA canvas; rl_ui_present()
 *     converts it to NV12 and pushes it to the video plane, with the stock GUI
 *     hidden through core.display's lease (the GUI comes back when the app
 *     closes or dies);
 *   - buttons: the app reads the goggles' keys; the hidden GUI doesn't get
 *     them (grabbed where allowed, else filtered by core.display);
 *     rl_ui_key() returns them by name (the joystick's mirrored codes are
 *     handled through the contract's key map);
 *   - screenshots: `rl dev snap` gets the canvas while the app is in front.
 *
 * It runs outside dji_glasses: a crash ends the app, not the stock UI. Colors
 * are 0xAARRGGBB. Host builds (-DRL_HOST) render into files instead (tests).
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RL_UI_H_INCLUDED
#define RL_UI_H_INCLUDED

#include <stdint.h>
#include "icons.h"

#define RL_UI_W 1920
#define RL_UI_H 1080

enum rl_ui_key {
    RL_UI_NONE = 0,
    RL_UI_UP, RL_UI_DOWN, RL_UI_LEFT, RL_UI_RIGHT,
    RL_UI_OK,         /* joystick press */
    RL_UI_BACK,       /* back button click */
    RL_UI_EXIT,       /* back held 1.5 s, or a stop signal: leave the app */
};

/* BODY, STRONG, SMALL, TITLE and MONO are Atkinson Hyperlegible (made for reading), the faces mods
 * draw their own screens with. DISPLAY (the console's titles), BRAND (the wordmark: capitals only)
 * and LABEL (small capitals: category names, section headers; no lower case) are Saira, as on the web
 * app. New faces go last: a mod built earlier keeps its indexes. */
enum rl_ui_font { RL_FONT_BODY, RL_FONT_STRONG, RL_FONT_SMALL, RL_FONT_TITLE, RL_FONT_MONO, RL_FONT_DISPLAY, RL_FONT_BRAND,
                  RL_FONT_LABEL, RL_FONT_COUNT };

typedef struct rl_ui rl_ui;

/* Take the screen and the buttons. `app` names the log component. NULL (and a
 * log line) if the display, the lease or the fonts are unavailable. */
rl_ui *rl_ui_open(const char *app);
/* A popup instead: an opaque card with rounded corners over most of the screen, shown by the UI
 * itself (core.display), which stays visible and live around it;
 * the buttons are the app's as with rl_ui_open. Draw with the same calls (the
 * canvas starts transparent; rl_ui_pane and rl_ui_message draw the card). Falls back to
 * rl_ui_open's full screen when core.display can't show popups. */
rl_ui *rl_ui_open_popup(const char *app);
/* A popup of any size at (x, y), e.g. a bar at the screen's foot. Nothing is drawn for it: the
 * canvas outside the rectangle is never shown, inside it starts transparent. No full-screen
 * fallback: NULL when core.display can't show it (or the rectangle is off the screen). */
rl_ui *rl_ui_open_popup_at(const char *app, int x, int y, int w, int h);
/* Give everything back; the stock GUI shows again. */
void rl_ui_close(rl_ui *ui);

uint32_t *rl_ui_pixels(rl_ui *ui);                /* canvas, RL_UI_W x RL_UI_H */
int rl_ui_present(rl_ui *ui);                     /* 0 ok */
/* Next key, waiting up to timeout_ms (-1 = forever). RL_UI_NONE on timeout. */
int rl_ui_key(rl_ui *ui, int timeout_ms);
/* Enable key sounds through the stock UI, including any installed sounds mod. */
void rl_ui_key_sounds(rl_ui *ui);
/* Play the opening key sound when the key was handled before opening the UI. */
void rl_ui_key_sound(rl_ui *ui, int key);

/* ---- drawing ---------------------------------------------------------- */
void rl_ui_gradient(rl_ui *ui, uint32_t top, uint32_t bottom);
void rl_ui_rect(rl_ui *ui, int x, int y, int w, int h, int radius, uint32_t argb);
void rl_ui_outline(rl_ui *ui, int x, int y, int w, int h, int radius, int width, uint32_t argb);
/* Text (UTF-8; unknown characters draw as '?'); y is the top of the line.
 * Returns the advance width. */
int rl_ui_text(rl_ui *ui, int font, int x, int y, const char *s, uint32_t argb);
int rl_ui_text_width(rl_ui *ui, int font, const char *s);
int rl_ui_line_height(rl_ui *ui, int font);

/* ---- the two-pane screen ------------------------------------------------ */
enum rl_ui_item_kind {
    RL_ITEM_SUBMENU,
    RL_ITEM_TOGGLE,
    RL_ITEM_CHOICE,
    RL_ITEM_SLIDER,
    RL_ITEM_ACTION,
    RL_ITEM_HEADER,
    RL_ITEM_PICKER,
    RL_ITEM_HERO,         /* a compact live card: consecutive heroes share the row */
    RL_ITEM_LIVE,         /* one line of a status list: icon, label, reading; not selectable */
    RL_ITEM_ROW,          /* a slim reading: icon, label, value, tag; not selectable */
    RL_ITEM_ALERT,        /* a slim selectable line: level chip, text, time, an open chevron */
    RL_ITEM_NOTE,         /* a slim non-selectable line of text */
    RL_ITEM_FILTER,       /* a pill in the pane's filter strip; label is the current choice */
    RL_ITEM_BAR,          /* the apply bar, pinned under the pane's content */
    RL_ITEM_LOG,          /* label is the text, value the time, level the severity */
};
typedef struct {
    const char *label;
    const char *detail;   /* second line or NULL */
    const char *value;
    int kind;
    int pos, min, max;    /* slider only: the bar shows pos within min..max */
    int icon, level;      /* status glyph and signal strength; log severity on a log row */
    uint32_t dot;
    int danger;
    const char *tag;      /* a small chip beside the label ("live", "1 watching") or NULL */
} rl_ui_item;

#define RL_UI_DOT_GREY  0xff6b737eu
#define RL_UI_DOT_GREEN 0xff3ec46du
#define RL_UI_DOT_AMBER 0xffffb020u
#define RL_UI_DOT_RED   0xffe5484du
#define RL_UI_DOT_BLUE  0xff3b8cf6u

int rl_ui_move(const rl_ui_item *items, int n, int sel, int dir);
/* A centred message on the standard background (e.g. "Applying…"). */
void rl_ui_message(rl_ui *ui, const char *title, const char *text);

typedef struct {
    const char *label;
    int icon;
    uint32_t dot;         /* a status dot before the label, 0 for none */
    const char *value;    /* small text at the tile's right (a count, "up") or NULL */
} rl_ui_tab;

typedef struct {
    const char *label;
    const char *value;
    uint32_t dot;
} rl_ui_line;

typedef struct {
    const char *title;
    const char *note;     /* transient result, e.g. "Applied" */
    int note_failed;      /* draws the note red (e.g. "Not applied") */
    const char *status;   /* Home uptime and storage */
} rl_ui_head;

typedef struct {
    const rl_ui_tab *tabs;
    int ntabs, tab;
    int focus;            /* 0 the rail takes the keys, 1 the content */
    int dim_rail;         /* a page over the rail: it is shown but not reachable */
    rl_ui_head head;
    const rl_ui_line *live;  /* up to two live lines in the status bar */
    int nlive;
    const rl_ui_item *items;
    int n, sel;
    int pinned;           /* the last `pinned` items (before a trailing bar): read-only rows held at the pane's foot,
                           * above the bar, while the rows above them scroll; they scroll too if they need over half */
    const char *hint;     /* after the key hint, e.g. "BACK  close" */
} rl_ui_screen;

/* Draw a screen: a status bar (wordmark, live lines), a rail of categories, the content of the
 * focused one and a bar of key hints. Clears the canvas and draws the card. */
void rl_ui_pane(rl_ui *ui, const rl_ui_screen *s);
/* A list under the selected row of the last rl_ui_pane; returns the chosen index, -1 on Back, -2 on exit. */
int rl_ui_dropdown(rl_ui *ui, const char *title, const char *const *options, int n, int current);
/* A modal with all of `text`, wrapped, under `title`; Up and Down scroll, OK or Back closes it. `level` colours the
 * title like a log row (0 plain, 1 warning, 2 error). 0 when closed, -1 on exit. */
int rl_ui_detail(rl_ui *ui, const char *title, const char *text, int level);
/* A modal over the last screen: 1 for `ok`, 0 for `alt` (or Back), -1 on exit. */
int rl_ui_dialog(rl_ui *ui, const char *title, const char *text, const char *ok, const char *alt, int danger);

#endif

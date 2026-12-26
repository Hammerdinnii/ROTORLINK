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
#include "rl_palette.h"

#define RL_UI_W 1920
#define RL_UI_H 1080

enum rl_ui_key {
    RL_UI_NONE = 0,
    RL_UI_UP, RL_UI_DOWN, RL_UI_LEFT, RL_UI_RIGHT,
    RL_UI_OK,         /* joystick press */
    RL_UI_BACK,       /* back button click */
    RL_UI_EXIT,       /* back held 1.5 s, or a stop signal: leave the app */
    RL_UI_POINT,      /* rl_ui_pointer only: the pointer moved onto another target */
    RL_UI_CLICK,      /* rl_ui_pointer only: the trigger clicked; see rl_ui_hit */
};

enum rl_ui_zone {
    RL_UI_NOWHERE,
    RL_UI_TAB,        /* a category in the rail */
    RL_UI_ITEM,       /* a selectable item */
    RL_UI_CARD,       /* the screen's card, a dialog or a list, but none of its targets */
};
enum rl_ui_part {
    RL_UI_WHOLE,      /* the tab or item, outside its controls */
    RL_UI_PREV,       /* a choice's left arrow */
    RL_UI_TRACK,      /* a slider's bar; see at */
};
typedef struct {
    int zone;
    int index;        /* tab or item index */
    int part;
    int at;           /* RL_UI_TRACK: 0 at the bar's left end .. 1000 at its right */
} rl_ui_target;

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
/* The same, with `draw` drawing and presenting the first frame, so the popup comes up with its content
 * instead of an empty card. It is called again if the popup falls back to full screen. */
typedef void (*rl_ui_draw)(rl_ui *ui, void *ctx);
rl_ui *rl_ui_open_popup_drawn(const char *app, rl_ui_draw draw, void *ctx);
/* A popup of any size at (x, y), e.g. a bar at the screen's foot. Nothing is drawn for it: the
 * canvas outside the rectangle is never shown, inside it starts transparent. No full-screen
 * fallback: NULL when core.display can't show it (or the rectangle is off the screen). */
rl_ui *rl_ui_open_popup_at(const char *app, int x, int y, int w, int h);
/* Draw only: the fonts and a transparent canvas, no screen, no buttons, no lease, no stop signal
 * handlers. For pictures the app publishes itself, e.g. the overlay card's frames (rl_popup.h,
 * files.overlay): rl_ui_present shows nothing and returns -1, rl_ui_key returns RL_UI_EXIT at once.
 * Pixels are straight alpha: publish them with rl_popup_write_card(..., premultiplied = 0).
 * NULL if the fonts are unavailable. */
rl_ui *rl_ui_open_canvas(const char *app);
/* Give everything back; the stock GUI shows again. */
void rl_ui_close(rl_ui *ui);
/* Take a popup's card off the screen before rl_ui_close, so that what the app still has to write is
 * not waited for. Returns once core.display has removed it (at most 0.5 s). The buttons stay the app's
 * until rl_ui_close. Nothing for a full-screen app. */
void rl_ui_hide(rl_ui *ui);
/* Palette must outlive ui; NULL restores the toolkit's original colors. */
void rl_ui_set_palette(rl_ui *ui, const rl_palette *palette);
/* Style must outlive ui; NULL restores the toolkit's own shapes. */
void rl_ui_set_style(rl_ui *ui, const rl_style *style);
/* Sync ui's palette, and style if the file has one, from the shared palette file
 * (<run>/ui/palette). A file without a style, or no file, restores the toolkit's shapes only
 * where they came from a file: a style from rl_ui_set_style stays. Invalid files keep the
 * last good ones. Returns 1 if the active palette or style changed, 0 otherwise. */
int rl_ui_load_palette(rl_ui *ui);
/* Read the palette and style in effect, for apps that draw their own screens: a role's color
 * (the theme's, or the toolkit's own), the corner radius the style asks for (the style's
 * square percentage shrinks it, 100 gives 0), and the style itself (NULL: the toolkit's own look). */
uint32_t rl_ui_color(const rl_ui *ui, int role);
int rl_ui_corner(const rl_ui *ui, int radius);
const rl_style *rl_ui_style(const rl_ui *ui);

uint32_t *rl_ui_pixels(rl_ui *ui);                /* canvas, RL_UI_W x RL_UI_H */
int rl_ui_present(rl_ui *ui);                     /* 0 ok */
/* Next key, waiting up to timeout_ms (-1 = forever). RL_UI_NONE on timeout. */
int rl_ui_key(rl_ui *ui, int timeout_ms);
/* The RC Motion 3 works in every app: Back, joystick, wheel (turn: up and down, click: OK) and
 * the trigger (OK); its input is grabbed, so the hidden stock UI does not get it (under SELinux
 * enforcing the grab is refused and core.display filters it). 0 turns that
 * off, for an app that reads the controller itself. */
void rl_ui_motion(rl_ui *ui, int on);
/* For apps that draw with rl_ui_pane: report the pointer as RL_UI_POINT and RL_UI_CLICK (instead
 * of the trigger's OK). The dialogs and lists here take the pointer either way. */
void rl_ui_pointer(rl_ui *ui, int on);
/* The target of the last RL_UI_POINT or RL_UI_CLICK on the last screen drawn. */
rl_ui_target rl_ui_hit(const rl_ui *ui);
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
    RL_ITEM_LIVE,         /* one line of a status list: icon, label, reading */
    RL_ITEM_ROW,          /* a slim reading: icon, label, value, tag; not selectable */
    RL_ITEM_ALERT,        /* a slim selectable line: level chip, text, time, an open chevron */
    RL_ITEM_NOTE,         /* a slim non-selectable line of text */
    RL_ITEM_FILTER,       /* a pill in the pane's filter strip; label is the current choice */
    RL_ITEM_BAR,          /* the apply bar, pinned under the pane's content */
    RL_ITEM_LOG,          /* label is the text, value the time, level the severity */
    RL_ITEM_METER,        /* a read-only reading tile: icon, label, value, detail; a usage bar of pos within
                           * min..max when max > min, filled in `dot` (0: the accent); two in a row stand
                           * side by side; not selectable */
};
typedef struct {
    const char *label;
    const char *detail;   /* second line or NULL */
    const char *value;
    int kind;
    int pos, min, max;    /* slider and meter: the bar shows pos within min..max */
    int icon, level;      /* status glyph and signal strength; log severity on a log row */
    uint32_t dot;
    int danger;
    const char *tag;      /* a small chip beside the label ("live", "1 watching") or NULL */
    const char *keys;     /* hero and live only: the key hint ("OK  switch"), which makes it selectable; NULL: read-only */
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
    const char *status;   /* small text right of the title, or NULL */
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
    int scroll;           /* read-only content that scrolls: `sel` is how many rows are above the first shown (0
                           * while the rail has the keys) and no row is highlighted; the rail offers OK while rows are hidden below */
} rl_ui_screen;

/* Draw a screen: a status bar (wordmark, live lines), a rail of categories, the content of the
 * focused one and a bar of key hints. Clears the canvas and draws the card. */
void rl_ui_pane(rl_ui *ui, const rl_ui_screen *s);
/* The rows of the last rl_ui_pane hidden below what it showed (its "··· N more"); 0 when the rest fit. */
int rl_ui_pane_more(rl_ui *ui);
/* A list under the selected row of the last rl_ui_pane; returns the chosen index, -1 on Back, -2 on exit. */
int rl_ui_dropdown(rl_ui *ui, const char *title, const char *const *options, int n, int current);
/* A modal with all of `text`, wrapped, under `title`; Up and Down scroll, OK or Back closes it. `level` colours the
 * title like a log row (0 plain, 1 warning, 2 error). '\n' breaks a line, an empty one a paragraph. 1 when OK closed
 * it, 0 when Back or Left did, -1 on exit. */
int rl_ui_detail(rl_ui *ui, const char *title, const char *text, int level);
/* A modal over the last screen: 1 for `ok`, 0 for `alt` (or Back), -1 on exit. `text` is at most three lines,
 * wrapped; '\n' breaks a line too, but the height is fixed, so keep it to a paragraph. */
int rl_ui_dialog(rl_ui *ui, const char *title, const char *text, const char *ok, const char *alt, int danger);

#endif

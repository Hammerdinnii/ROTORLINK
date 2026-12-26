/* SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef RL_PALETTE_H
#define RL_PALETTE_H

#include <stdint.h>
#include "rl_contract.h"

enum rl_palette_role {
    RL_PAL_BG_BOTTOM,
    RL_PAL_LINE,
    RL_PAL_TEXT,
    RL_PAL_MUTED,
    RL_PAL_ACCENT,
    RL_PAL_ACCENT_INK,
    RL_PAL_MARK_END,
    RL_PAL_OFF,
    RL_PAL_CARD,
    RL_PAL_CARD_EDGE,
    RL_PAL_RAIL,
    RL_PAL_RAIL_ROW,
    RL_PAL_TILE,
    RL_PAL_SELECTION,
    RL_PAL_CHIP,
    RL_PAL_DEEP,
    RL_PAL_COUNT
};

#define RL_PALETTE_MAGIC   0x5447504cu  /* "TGPL" */
#define RL_PALETTE_VERSION 1u
#define RL_PALETTE_FILE    RL_FILE_UI_PALETTE /* under RL_PATH_RUN */

/* Straight-alpha 0xAARRGGBB; warning, error and status colors stay independent. */
typedef struct {
    uint32_t color[RL_PAL_COUNT];
} rl_palette;

typedef struct {
    uint32_t magic;
    uint32_t version;
    rl_palette palette;
} rl_palette_file;

/* Shapes of a theme, optional: a file of RL_PALETTE_VERSION_STYLED carries them after the
 * palette. All zero is the toolkit's own look. Colors are straight-alpha 0xAARRGGBB. */
#define RL_PALETTE_VERSION_STYLED 2u
#define RL_STYLE_BEVEL    1u   /* panels and rows get a raised two-tone edge, not an outline */
#define RL_STYLE_CHECKBOX 2u   /* a switch draws as a check box */
#define RL_STYLE_TRACKBAR 4u   /* a slider draws as a groove with a tall thumb and tick marks */

typedef struct {
    uint32_t flags;                              /* RL_STYLE_* */
    uint32_t square;                             /* corner radii shrink by this percent; 100: square */
    uint32_t bevel_light, bevel_dark;            /* the two tones of a bevel */
    uint32_t title_from, title_to, title_text;   /* band behind headings; title_from alpha 0: none */
    uint32_t field, field_edge, check, thumb;    /* check box, and a trackbar's thumb */
    uint32_t modal;                              /* dialogs and lists; alpha 0: the card's color */
} rl_style;

typedef struct {
    rl_palette_file head;                        /* version RL_PALETTE_VERSION_STYLED */
    rl_style style;
} rl_style_file;

#endif

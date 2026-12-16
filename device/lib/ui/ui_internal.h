/* rl_ui internals shared by ui.c and draw.c. SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef RL_UI_INTERNAL_H
#define RL_UI_INTERNAL_H

#include "rl_popup.h"
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/stat.h>

#include "rl_ui.h"

typedef struct {
    uint8_t *blob;
    size_t size;
    int line_h, count;
    const uint8_t *table, *data;
} ui_font;

#define UI_FRAMES 3

/* popup mode: the card the UI shows over itself (core.display), most of the screen */
#define POP_X 340
#define POP_Y 70
#define POP_W 1240
#define POP_H 940

struct rl_ui {
    char app[32];
    uint32_t *px;                    /* canvas */
    ui_font font[RL_FONT_COUNT];
    /* buttons */
    int key_fd[2];
    int64_t opened_ms, back_down_ms;
    int key_sounds, sound_fd, sound_warned;
    /* GUI-hide lease */
    int lease_fd;
    /* popup mode: shared frame file and its lock (core.display shows it) */
    int popup, popup_fd, popup_lock;
    int pop_x, pop_y, pop_w, pop_h;  /* the card's place: POP_* or rl_ui_open_popup_at's */
    rl_popup_hdr *popup_map;
    size_t popup_len;
    /* display */
    void *ion, *dev, *disp;
    int8_t plane;
    void *desc[UI_FRAMES];
    uint8_t *va[UI_FRAMES];
    int busy[UI_FRAMES];
    uint8_t *nv12;                   /* staging (cached) before the copy to the frame */
    pthread_mutex_t mu;
    uint32_t pushed;
    int dump_n;                      /* host builds */
    int row_box[4];                  /* the selected row of the last rl_ui_pane */
    int row_box_ok;
    /* what is on screen as text, for host tools (contract files.ui_state, docs/dev.md "Driving the UI") */
    char *st_view, *st_modal, *st_last, *st_out;
    size_t st_view_n, st_modal_n, st_last_n;
    unsigned st_seq, st_keys, st_dropped;
    int st_live;
    char st_token[64], st_written[64];  /* the host's request (files.ui_state_req) and the one last written for */
    struct stat st_req;
};

void ui_log(rl_ui *ui, char level, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
void ui_state_pane(rl_ui *ui, const rl_ui_screen *s);
void ui_state_message(rl_ui *ui, const char *title, const char *text);
void ui_state_dropdown(rl_ui *ui, const char *title, const char *const *options, int n, int current, int sel);
void ui_state_dialog(rl_ui *ui, const char *title, const char *text, const char *ok, const char *alt, int danger, int focus);
void ui_state_detail(rl_ui *ui, const char *title, const char *text, int first, int lines);
void ui_state_modal_end(rl_ui *ui);
void ui_state_flush(rl_ui *ui);
void ui_state_poll(rl_ui *ui);
int ui_fonts_load(rl_ui *ui, const char *dir);
void ui_fonts_free(rl_ui *ui);

#endif

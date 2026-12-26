// SPDX-License-Identifier: AGPL-3.0-or-later
/* rl_ui_pane's scroll mode on the host: the rows hidden below for each first row, for canvas.test.ts. */
#include <stdio.h>

#include "rl_ui.h"

#define N 20

int main(void) {
    rl_ui *ui = rl_ui_open_canvas("pane-test");
    if (!ui) { puts("open failed"); return 1; }
    static rl_ui_item items[N];
    static char labels[N][8];
    for (int i = 0; i < N; i++) {
        snprintf(labels[i], sizeof labels[i], "row %d", i);
        items[i] = (rl_ui_item){ .label = labels[i], .kind = RL_ITEM_METER, .value = "1", .detail = "d", .pos = i, .max = N };
    }
    const rl_ui_tab tab = { .label = "Info" };
    rl_ui_screen s = { .tabs = &tab, .ntabs = 1, .items = items, .n = N, .scroll = 1, .sel = 5 };
    rl_ui_pane(ui, &s);
    printf("rail=%d", rl_ui_pane_more(ui));
    s.focus = 1;
    for (int sel = 0; sel <= N; sel++) {
        s.sel = sel;
        rl_ui_pane(ui, &s);
        printf(" %d", rl_ui_pane_more(ui));
    }
    s.scroll = 0;
    s.n = 3;
    rl_ui_pane(ui, &s);
    printf(" fits=%d\n", rl_ui_pane_more(ui));
    rl_ui_close(ui);
    return 0;
}

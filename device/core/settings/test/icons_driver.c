/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "../../../lib/ui/draw.c"
#include "../../display/badge.h"

int main(void) {
    static const struct { const char *name; int icon; } icons[] = {
        {"Home", RL_ICON_HOME}, {"Apps", RL_ICON_APPS}, {"Settings", RL_ICON_SETTINGS}, {"Logs", RL_ICON_LOGS},
        {"System", RL_ICON_SYSTEM}, {"Signal", RL_ICON_SIGNAL}, {"Router", RL_ICON_ROUTER}, {"Wi-Fi", RL_ICON_WIFI},
        {"Cast", RL_ICON_CAST}, {"Display", RL_ICON_DISPLAY}, {"Picture", RL_ICON_PICTURE}, {"Person", RL_ICON_PERSON},
        {"Devices", RL_ICON_DEVICES}, {"Fault", RL_ICON_FAULT}, {"Reboot", RL_ICON_REBOOT}, {"Disable", RL_ICON_DISABLE},
        {"Uninstall", RL_ICON_UNINSTALL}, {"Info", RL_ICON_INFO}, {"Clock", RL_ICON_CLOCK}, {"Storage", RL_ICON_STORAGE},
        {"Tag", RL_ICON_TAG}, {"CPU", RL_ICON_CPU}, {"Memory", RL_ICON_MEMORY}, {"Thermometer", RL_ICON_THERMOMETER},
        {"Battery", RL_ICON_BATTERY}, {"Fan", RL_ICON_FAN},
    };
    enum { COL = 250, ROW = 110, W = 4 * COL, H = 7 * ROW };
    rl_ui canvas = {0}, *ui = &canvas;   /* the colour macros read `ui` */
    ui->px = calloc((size_t)RL_UI_W * H, sizeof *ui->px);
    ui->clip = (ui_box){ 0, 0, RL_UI_W, H };
    if (!ui->px || ui_fonts_load(ui, "device/lib/ui/font") < 0) return 1;
    rl_ui_rect(ui, 0, 0, W, H, 0, C_CARD);
    for (size_t i = 0; i < sizeof icons / sizeof icons[0]; i++) {
        int x = (int)(i % 4) * COL + 10, y = (int)(i / 4) * ROW + 6;
        rl_ui_text(ui, RL_FONT_SMALL, x, y, icons[i].name, C_MUTED);
        int sizes[] = {24, 30, 40};
        for (int j = 0; j < 3; j++)
            rl_icon(ui, icons[i].icon, x + j * 52, y + 60 - sizes[j] / 2, sizes[j], 4, C_ACCENT);
        badge_state s = { .n = 1, .p = {{ .glyph = icons[i].icon, .tone = RL_TONE_GREEN, .count = -1, .level = 4 }} };
        uint32_t pill[56 * 40];
        badge_render(pill, 56, 40, BADGE_SHOW_ALL, &s);
        for (int py = 0; py < 40; py++) for (int px = 0; px < 56; px++) {
            uint32_t p = pill[py * 56 + px];
            if (p >> 24) ui->px[(size_t)(y + 40 + py) * RL_UI_W + x + 160 + px] = p;
        }
    }
    printf("P6\n%d %d\n255\n", W, H);
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        uint32_t p = ui->px[(size_t)y * RL_UI_W + x];
        unsigned char rgb[] = {p >> 16, p >> 8, p};
        fwrite(rgb, 1, sizeof rgb, stdout);
    }
    ui_fonts_free(ui);
    free(ui->px);
    return ferror(stdout) != 0;
}

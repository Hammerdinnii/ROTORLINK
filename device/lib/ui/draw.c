/*
 * rl_ui drawing: fonts (pre-rendered .tgf atlases), anti-aliased rounded
 * rectangles, text and console panes. Pure CPU on the BGRA canvas.
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "logo.h"
#include "ui_internal.h"

/* ---- palette (the app's dark theme) ------------------------------------ */
#define C_BG_TOP     0xff0c1016u
#define C_BG_BOTTOM  0xff05070bu
#define C_LINE       0x30ffffffu
#define C_TEXT       0xffe8ecf1u
#define C_MUTED      0xffa3abb7u
#define C_ACCENT     0xff3ab6ffu
#define C_LINK       0xff3a8effu   /* the wordmark's LINK */
#define C_ACCENT_INK 0xff061523u
#define C_OFF        0xff3a424eu
#define C_DANGER     0xffff6b6bu
#define C_FAIL       0xffe5534bu   /* the pill of a note that reports a failure */

/* ---- fonts ------------------------------------------------------------- */

static const char *const FONT_FILES[RL_FONT_COUNT] = { "body.tgf", "strong.tgf", "small.tgf", "title.tgf", "mono.tgf",
                                                        "display.tgf", "brand.tgf", "label.tgf" };
/* The Saira faces came later: where a tree lacks them (a runtime installed before), draw with the
 * Atkinson face of the same role rather than refuse to open. */
static const char *const FONT_FALLBACK[RL_FONT_COUNT] = { [RL_FONT_DISPLAY] = "title.tgf", [RL_FONT_BRAND] = "strong.tgf",
                                                           [RL_FONT_LABEL] = "small.tgf" };

static int load_font(ui_font *f, const char *path) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return -1;
    fseek(fp, 0, SEEK_END);
    long n = ftell(fp);
    rewind(fp);
    if (n < 16 || n > (4 << 20)) { fclose(fp); return -1; }
    uint8_t *b = malloc((size_t)n);
    if (!b || fread(b, 1, (size_t)n, fp) != (size_t)n) { fclose(fp); free(b); return -1; }
    fclose(fp);
    int count = b[10] | b[11] << 8;
    if (memcmp(b, "TGF1", 4) || count > (n - 16) / 20) { free(b); return -1; }
    f->blob = b;
    f->size = (size_t)n;
    f->line_h = b[6] | b[7] << 8;
    f->count = count;
    f->table = b + 16;
    f->data = f->table + count * 20;
    return 0;
}

int ui_fonts_load(rl_ui *ui, const char *dir) {
    for (int i = 0; i < RL_FONT_COUNT; i++) {
        char p[512];
        snprintf(p, sizeof p, "%s/%s", dir, FONT_FILES[i]);
        if (load_font(&ui->font[i], p) == 0) continue;
        if (FONT_FALLBACK[i]) {
            ui_log(ui, 'W', "font %s missing or invalid, using %s", p, FONT_FALLBACK[i]);
            snprintf(p, sizeof p, "%s/%s", dir, FONT_FALLBACK[i]);
            if (load_font(&ui->font[i], p) == 0) continue;
        }
        ui_log(ui, 'E', "font %s missing or invalid", p);
        return -1;
    }
    return 0;
}

void ui_fonts_free(rl_ui *ui) {
    for (int i = 0; i < RL_FONT_COUNT; i++) { free(ui->font[i].blob); ui->font[i].blob = NULL; }
}

typedef struct { uint16_t w, h; int16_t xo, yo; uint16_t adv; uint32_t off; } glyph_t;

static int glyph(const ui_font *f, uint32_t cp, glyph_t *g) {
    for (int pass = 0; pass < 2; pass++) {
        for (int i = 0; i < f->count; i++) {
            const uint8_t *e = f->table + (size_t)i * 20;
            uint32_t c = e[0] | e[1] << 8 | e[2] << 16 | (uint32_t)e[3] << 24;
            if (c != cp) continue;
            g->w = (uint16_t)(e[4] | e[5] << 8);
            g->h = (uint16_t)(e[6] | e[7] << 8);
            g->xo = (int16_t)(e[8] | e[9] << 8);
            g->yo = (int16_t)(e[10] | e[11] << 8);
            g->adv = (uint16_t)(e[12] | e[13] << 8);
            g->off = e[16] | e[17] << 8 | e[18] << 16 | (uint32_t)e[19] << 24;
            size_t size = f->size - (size_t)(f->data - f->blob);
            if (g->off > size || (size_t)g->w * g->h > size - g->off) return -1;
            return 0;
        }
        cp = '?';
    }
    return -1;
}

/* next code point of a UTF-8 string (invalid bytes count as '?') */
static uint32_t utf8_next(const char **s) {
    const uint8_t *p = (const uint8_t *)*s;
    uint32_t c = *p++;
    int more = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : c >= 0xc0 ? 1 : 0;
    if (c >= 0x80 && !more) { *s = (const char *)p; return '?'; }
    if (more) c &= 0x3f >> more;
    while (more--) {
        if ((*p & 0xc0) != 0x80) { *s = (const char *)p; return '?'; }
        c = c << 6 | (*p++ & 0x3f);
    }
    *s = (const char *)p;
    return c;
}

/* ---- pixels ------------------------------------------------------------ */

/* source over destination, both with straight alpha (the popup's canvas starts transparent) */
static inline void blend(uint32_t *d, uint32_t argb, unsigned cov) {
    unsigned a = ((argb >> 24) * cov + 127) / 255;
    if (!a) return;
    if (a == 255) { *d = argb | 0xff000000u; return; }   /* opaque source replaces the pixel */
    uint32_t s = *d;
    unsigned da = s >> 24;
    if (da == 255) {                       /* opaque destination: the common case */
        unsigned ia = 255 - a;
        unsigned r = (((argb >> 16) & 255) * a + ((s >> 16) & 255) * ia + 127) / 255;
        unsigned g = (((argb >> 8) & 255) * a + ((s >> 8) & 255) * ia + 127) / 255;
        unsigned b = ((argb & 255) * a + (s & 255) * ia + 127) / 255;
        *d = 0xff000000u | r << 16 | g << 8 | b;
        return;
    }
    unsigned dw = da * (255 - a) / 255;    /* what is left of the destination */
    unsigned oa = a + dw;
    unsigned r = (((argb >> 16) & 255) * a + ((s >> 16) & 255) * dw + oa / 2) / oa;
    unsigned g = (((argb >> 8) & 255) * a + ((s >> 8) & 255) * dw + oa / 2) / oa;
    unsigned b = ((argb & 255) * a + (s & 255) * dw + oa / 2) / oa;
    *d = oa << 24 | r << 16 | g << 8 | b;
}

void rl_ui_gradient(rl_ui *ui, uint32_t top, uint32_t bottom) {
    for (int y = 0; y < RL_UI_H; y++) {
        unsigned t = (unsigned)y * 255 / (RL_UI_H - 1);
        uint32_t c = 0xff000000u;
        for (int sh = 0; sh < 24; sh += 8) {
            unsigned a = (top >> sh) & 255, b = (bottom >> sh) & 255;
            c |= ((a * (255 - t) + b * t) / 255) << sh;
        }
        uint32_t *row = ui->px + (size_t)y * RL_UI_W;
        for (int x = 0; x < RL_UI_W; x++) row[x] = c;
    }
}

/* coverage of pixel (px,py) by a rounded rect, 0..255 (only called near corners) */
static unsigned corner_cov(int px, int py, int x, int y, int w, int h, int r) {
    float cx = px + 0.5f, cy = py + 0.5f, ox, oy;
    if (cx < x + r) ox = x + r - cx; else if (cx > x + w - r) ox = cx - (x + w - r); else ox = 0;
    if (cy < y + r) oy = y + r - cy; else if (cy > y + h - r) oy = cy - (y + h - r); else oy = 0;
    if (ox <= 0 || oy <= 0) return 255;
    float c = (float)r + 0.5f - sqrtf(ox * ox + oy * oy);
    return c <= 0 ? 0 : c >= 1 ? 255 : (unsigned)(c * 255);
}

/* A run of pixels with one coverage of 255: an opaque colour is stored as it is; a translucent one is blended once per
 * run of equal pixels below it, which on a panel is nearly the whole run. */
static void span(uint32_t *d, int n, uint32_t argb) {
    if (n <= 0 || !(argb >> 24)) return;
    if (argb >> 24 == 255) { for (int i = 0; i < n; i++) d[i] = argb; return; }
    uint32_t under = d[0], over = d[0];
    blend(&over, argb, 255);
    for (int i = 0; i < n; i++) {
        if (d[i] != under) { under = over = d[i]; blend(&over, argb, 255); }
        d[i] = over;
    }
}

void rl_ui_rect(rl_ui *ui, int x, int y, int w, int h, int r, uint32_t argb) {
    if (r * 2 > w) r = w / 2;
    if (r * 2 > h) r = h / 2;
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + w > RL_UI_W ? RL_UI_W : x + w, y1 = y + h > RL_UI_H ? RL_UI_H : y + h;
    /* the columns between the corners */
    int m0 = x + r < x0 ? x0 : x + r, m1 = x + w - r > x1 ? x1 : x + w - r;
    for (int py = y0; py < y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        if (py >= y + r && py < y + h - r) { span(row + x0, x1 - x0, argb); continue; }
        for (int px = x0; px < x1 && px < m0; px++) { unsigned cov = corner_cov(px, py, x, y, w, h, r); if (cov) blend(&row[px], argb, cov); }
        span(row + m0, m1 - m0, argb);
        for (int px = m1 > m0 ? m1 : m0; px < x1; px++) { unsigned cov = corner_cov(px, py, x, y, w, h, r); if (cov) blend(&row[px], argb, cov); }
    }
}

void rl_ui_outline(rl_ui *ui, int x, int y, int w, int h, int r, int t, uint32_t argb) {
    /* ring = outer rounded rect minus inner one, done per pixel near the edge */
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + w > RL_UI_W ? RL_UI_W : x + w, y1 = y + h > RL_UI_H ? RL_UI_H : y + h;
    int ir = r > t ? r - t : 0;
    for (int py = y0; py < y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        int edge_row = py < y + t + r || py >= y + h - t - r;
        for (int px = x0; px < x1; px++) {
            int inner = px >= x + t && px < x + w - t && py >= y + t && py < y + h - t;
            if (inner && !edge_row && px >= x + t + r && px < x + w - t - r) { px = x + w - t - r - 1; continue; }
            unsigned o = corner_cov(px, py, x, y, w, h, r);
            unsigned i = inner ? corner_cov(px, py, x + t, y + t, w - 2 * t, h - 2 * t, ir) : 0;
            unsigned cov = o > i ? o - i : 0;
            if (cov) blend(&row[px], argb, cov);
        }
    }
}

int rl_ui_line_height(rl_ui *ui, int font) {
    return font >= 0 && font < RL_FONT_COUNT ? ui->font[font].line_h : 0;
}

int rl_ui_text_width(rl_ui *ui, int font, const char *s) {
    if (font < 0 || font >= RL_FONT_COUNT || !s) return 0;
    int w = 0;
    glyph_t g;
    while (*s) if (glyph(&ui->font[font], utf8_next(&s), &g) == 0) w += g.adv;
    return w;
}

int rl_ui_text(rl_ui *ui, int font, int x, int y, const char *s, uint32_t argb) {
    if (font < 0 || font >= RL_FONT_COUNT || !s) return 0;
    const ui_font *f = &ui->font[font];
    int pen = x;
    glyph_t g;
    while (*s) {
        if (glyph(f, utf8_next(&s), &g) < 0) continue;
        const uint8_t *a = f->data + g.off;
        for (int gy = 0; gy < g.h; gy++) {
            int py = y + g.yo + gy;
            if (py < 0 || py >= RL_UI_H) continue;
            uint32_t *row = ui->px + (size_t)py * RL_UI_W;
            for (int gx = 0; gx < g.w; gx++) {
                int px = pen + g.xo + gx;
                if (px < 0 || px >= RL_UI_W) continue;
                unsigned cov = a[gy * g.w + gx];
                if (cov) blend(&row[px], argb, cov);
            }
        }
        pen += g.adv;
    }
    return pen - x;
}

/* text cut to max_w with "…" */
static int text_fit(rl_ui *ui, int font, int x, int y, const char *s, int max_w, uint32_t argb) {
    if (!s || !*s || max_w <= 0) return 0;
    int ellipsis = rl_ui_text_width(ui, font, "…"), w = 0;
    const char *p = s, *fit = s;
    while (*p) {
        glyph_t g;
        if (glyph(&ui->font[font], utf8_next(&p), &g) == 0) w += g.adv;
        if (w > max_w) break;
        if (w <= max_w - ellipsis) fit = p;
    }
    if (w <= max_w) return rl_ui_text(ui, font, x, y, s, argb);
    if (ellipsis > max_w) return 0;
    char buf[256];
    size_t n = (size_t)(fit - s);
    if (n > sizeof buf - sizeof "…") {
        n = sizeof buf - sizeof "…";
        while (n && ((unsigned char)s[n] & 0xc0) == 0x80) n--;
    }
    memcpy(buf, s, n);
    memcpy(buf + n, "…", sizeof "…");
    return rl_ui_text(ui, font, x, y, buf, argb);
}

/* ---- screens ----------------------------------------------------------- */

/* logo.h is generated by tools/brand_assets.py from docs/assets, in straight alpha as blend()
 * takes it */
static void brand_logo(rl_ui *ui, int x, int y, const uint32_t *logo, int w, int h) {
    for (int ly = 0; ly < h; ly++) {
        if (y + ly < 0 || y + ly >= RL_UI_H) continue;
        for (int lx = 0; lx < w; lx++) {
            uint32_t c = logo[ly * w + lx];
            if (c >> 24 && x + lx >= 0 && x + lx < RL_UI_W) blend(&ui->px[(size_t)(y + ly) * RL_UI_W + x + lx], c, 255);
        }
    }
}

/* HUD corner marks: an L of `arm` px at each corner of the box, t px thick */
static void brackets(rl_ui *ui, int x, int y, int w, int h, int arm, int t, uint32_t c) {
    rl_ui_rect(ui, x, y, arm, t, 0, c);
    rl_ui_rect(ui, x, y, t, arm, 0, c);
    rl_ui_rect(ui, x + w - arm, y, arm, t, 0, c);
    rl_ui_rect(ui, x + w - t, y, t, arm, 0, c);
    rl_ui_rect(ui, x, y + h - t, arm, t, 0, c);
    rl_ui_rect(ui, x, y + h - arm, t, arm, 0, c);
    rl_ui_rect(ui, x + w - arm, y + h - t, arm, t, 0, c);
    rl_ui_rect(ui, x + w - t, y + h - arm, t, arm, 0, c);
}

/* popup card: opaque (only its cut corners let the UI show); the edge is the accent at 23 % over
 * the card, mixed in advance */
#define C_CARD       0xff0b0f15u
#define C_CARD_EDGE  0xff16354bu

/* ROTORLINK's card: a box with its top-left and bottom-right corners cut at 45 degrees, as the
 * icons' and the web app's cards are. The share of a pixel inside one cut, where t is how far (in
 * x + y) the cut line lies past the pixel's outer corner: */
static float cut_share(float t) {
    return t <= 0 ? 1 : t >= 2 ? 0 : t <= 1 ? 1 - t * t / 2 : (2 - t) * (2 - t) / 2;
}

static unsigned cut_cov(int px, int py, int x, int y, int w, int h, float c) {
    if (px < x || py < y || px >= x + w || py >= y + h) return 0;
    float a = cut_share(c - (float)(px - x) - (float)(py - y));
    float b = cut_share(c - (float)(x + w - 1 - px) - (float)(y + h - 1 - py));
    return (unsigned)(a * b * 255 + 0.5f);
}

/* the columns a cut of c takes from row r of a box (r counted from the cut's corner) */
static int cut_inset(float c, int r) {
    float v = c - (float)r;
    return v <= 0 ? 0 : (int)(v + 0.999f);
}

static void cut_fill(rl_ui *ui, int x, int y, int w, int h, float c, uint32_t argb) {
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + w > RL_UI_W ? RL_UI_W : x + w, y1 = y + h > RL_UI_H ? RL_UI_H : y + h;
    for (int py = y0; py < y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        int lo = x + cut_inset(c, py - y), hi = x + w - cut_inset(c, y + h - 1 - py);
        for (int px = lo - 3 < x0 ? x0 : lo - 3; px < lo && px < x1; px++) {
            unsigned cov = cut_cov(px, py, x, y, w, h, c);
            if (cov) blend(&row[px], argb, cov);
        }
        int a = lo < x0 ? x0 : lo, b = hi > x1 ? x1 : hi;
        span(row + a, b - a, argb);
        for (int px = hi < x0 ? x0 : hi; px < hi + 3 && px < x1; px++) {
            unsigned cov = cut_cov(px, py, x, y, w, h, c);
            if (cov) blend(&row[px], argb, cov);
        }
    }
}

/* its outline, t px thick: the outer shape less the inner one, whose cut lies t px in */
static void cut_outline(rl_ui *ui, int x, int y, int w, int h, float c, int t, uint32_t argb) {
    float ci = c - (float)t * 0.5858f;
    if (ci < 0) ci = 0;
    int ix = x + t, iy = y + t, iw = w - 2 * t, ih = h - 2 * t;
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + w > RL_UI_W ? RL_UI_W : x + w, y1 = y + h > RL_UI_H ? RL_UI_H : y + h;
    for (int py = y0; py < y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        int band = py < iy || py >= iy + ih;
        /* between lo and hi the inner shape covers the pixel whole: nothing of the outline there */
        int lo = band ? x1 : ix + cut_inset(ci, py - iy) + 1, hi = band ? x1 : ix + iw - cut_inset(ci, iy + ih - 1 - py) - 1;
        for (int px = x0; px < x1; px++) {
            if (px == lo && hi > lo) px = hi;
            unsigned o = cut_cov(px, py, x, y, w, h, c), i = band ? 0 : cut_cov(px, py, ix, iy, iw, ih, ci);
            if (o > i) blend(&row[px], argb, o - i);
        }
    }
}

/* the cuts lit: a t px stroke along each */
static void cut_accent(rl_ui *ui, int x, int y, int w, int h, float c, int t, uint32_t argb) {
    float k = c + (float)t * 1.4142f;
    int n = (int)k + 2;
    for (int r = 0; r < n; r++)
        for (int i = 0; i < n; i++) {
            float a = cut_share(c - (float)(i + r)) - cut_share(k - (float)(i + r));
            if (a <= 0) continue;
            unsigned cov = (unsigned)(a * 255 + 0.5f);
            int px[2] = { x + i, x + w - 1 - i }, py[2] = { y + r, y + h - 1 - r };
            for (int j = 0; j < 2; j++)
                if (px[j] >= 0 && px[j] < RL_UI_W && py[j] >= 0 && py[j] < RL_UI_H)
                    blend(&ui->px[(size_t)py[j] * RL_UI_W + px[j]], argb, cov);
        }
}

/* corner marks on the two corners a card keeps square */
static void square_marks(rl_ui *ui, int x, int y, int w, int h, int arm, int t, uint32_t c) {
    rl_ui_rect(ui, x + w - arm, y, arm, t, 0, c);
    rl_ui_rect(ui, x + w - t, y, t, arm, 0, c);
    rl_ui_rect(ui, x, y + h - t, arm, t, 0, c);
    rl_ui_rect(ui, x, y + h - arm, t, arm, 0, c);
}

#define CARD_CUT 30
#define TILE_CUT 10
#define FRAME_CUT 40

/* the console's own frame, under the status bar */
static void console_card(rl_ui *ui, int x, int y, int w, int h) {
    cut_fill(ui, x, y, w, h, FRAME_CUT, C_CARD);
    cut_outline(ui, x, y, w, h, FRAME_CUT, 2, C_CARD_EDGE);
    cut_accent(ui, x, y, w, h, FRAME_CUT, 3, C_ACCENT);
    square_marks(ui, x + 8, y + 8, w - 16, h - 16, 44, 3, C_ACCENT);
}



/* A switch with its state in words: on the goggles' small, dim picture the knob's side alone is
 * easy to misread, so "ON" (accent) or "OFF" (muted) stands left of it and the off track gets an
 * edge. Returns the width used, ending at x_end. */
#define SWITCH_W 92
#define SWITCH_H 48
static int toggle(rl_ui *ui, int x_end, int y, int on) {
    int x = x_end - SWITCH_W;
    if (on) {
        rl_ui_rect(ui, x, y, SWITCH_W, SWITCH_H, 8, C_ACCENT);
        rl_ui_rect(ui, x + 48, y + 4, 40, 40, 5, C_ACCENT_INK);
        for (int i = 0; i < 3; i++) rl_ui_rect(ui, x + 61 + i * 6, y + 16, 2, 16, 0, C_ACCENT);
    } else {
        rl_ui_rect(ui, x, y, SWITCH_W, SWITCH_H, 8, C_OFF);
        rl_ui_outline(ui, x, y, SWITCH_W, SWITCH_H, 8, 3, C_MUTED);
        rl_ui_rect(ui, x + 6, y + 6, 36, 36, 5, C_MUTED);
        for (int i = 0; i < 3; i++) rl_ui_rect(ui, x + 17 + i * 6, y + 16, 2, 16, 0, C_OFF);
    }
    /* the words right-aligned on the wider one, so every row's switch and word line up */
    int ww = rl_ui_text_width(ui, RL_FONT_STRONG, "OFF");
    const char *w = on ? "ON" : "OFF";
    int lh = rl_ui_line_height(ui, RL_FONT_STRONG);
    rl_ui_text(ui, RL_FONT_STRONG, x - 20 - rl_ui_text_width(ui, RL_FONT_STRONG, w), y + (SWITCH_H - lh) / 2 + 2, w,
               on ? C_ACCENT : C_MUTED);
    return SWITCH_W + 20 + ww;
}

static int selectable(const rl_ui_item *it) {
    return it->kind != RL_ITEM_HEADER && it->kind != RL_ITEM_HERO && it->kind != RL_ITEM_LIVE &&
           it->kind != RL_ITEM_ROW && it->kind != RL_ITEM_NOTE;
}

/* the next selectable row in dir, wrapping around at the ends */
int rl_ui_move(const rl_ui_item *items, int n, int sel, int dir) {
    if (n <= 0) return -1;
    if (sel < 0) sel = 0;
    if (sel >= n) sel = n - 1;
    if (dir) {
        int step = dir > 0 ? 1 : -1;
        for (int k = 1; k <= n; k++) {
            int i = (sel + k * step + n) % n;
            if (selectable(&items[i])) return i;
        }
        return -1;
    }
    for (int i = sel; i < n; i++) if (selectable(&items[i])) return i;
    for (int i = sel - 1; i >= 0; i--) if (selectable(&items[i])) return i;
    return -1;
}

static void dot(rl_ui *ui, int x, int y, uint32_t c) { rl_ui_rect(ui, x + 1, y + 1, 18, 18, 4, c); }

/* ---- the two-pane screen ----------------------------------------------- */

#define PAD 26
#define TOP_H 76        /* the status bar: logo, wordmark, live lines */
#define FOOT_H 70       /* the key bar */
#define RAIL_W 150      /* the categories: icon over a small-capital name, still a vertical list */
#define PANE_GAP 26
#define TAB_H 112
#define TAB_GAP 10
#define P_ROW 96
#define P_ROW_GAP 10
#define P_HERO 152
#define P_HERO_GAP 12
#define P_HEAD 40
#define P_HEAD_GAP 6
#define P_LIVE 48
#define P_LIVE_GAP 6
#define P_SLIM 36
#define P_SLIM_GAP 2
#define P_ALERT 38
#define P_ALERT_GAP 3
#define P_NOTE 30
#define P_STRIP 52
#define P_STRIP_GAP 14
#define P_BAR 84

#define C_RAIL        0xff090d13u
#define C_RAIL_ROW    0xff101620u
#define C_PANE_TILE   0xff121a26u
#define C_PANE_SEL    0xff1a2433u
#define C_PANE_CHIP   0xff1c2430u
#define C_ACCENT_DEEP 0xff12293au
#define C_SCRIM       0xc0000000u

typedef struct { int x, y, w, h; } pb;

static pb cbox(rl_ui *ui) {
    return ui->popup ? (pb){ ui->pop_x, ui->pop_y, ui->pop_w, ui->pop_h } : (pb){ 0, 0, RL_UI_W, RL_UI_H };
}

/* the console's first frame (no title) and its last ("Rebooting…"): the logo and wordmark over a
 * segmented rule, centred, with the title and the text under them */
void rl_ui_message(rl_ui *ui, const char *title, const char *text) {
    ui_state_message(ui, title, text);
    pb c = cbox(ui);
    if (ui->popup) {
        memset(ui->px, 0, (size_t)RL_UI_W * RL_UI_H * 4);
        console_card(ui, c.x, c.y, c.w, c.h);
    } else {
        rl_ui_gradient(ui, C_BG_TOP, C_BG_BOTTOM);
    }
    int has_title = title && *title, has_text = text && *text;
    int bh = rl_ui_line_height(ui, RL_FONT_BRAND), dh = rl_ui_line_height(ui, RL_FONT_DISPLAY);
    int rotor = rl_ui_text_width(ui, RL_FONT_BRAND, "ROTOR"), link = rl_ui_text_width(ui, RL_FONT_BRAND, "LINK");
    int mark_w = RL_LOGO_LARGE_W + 22 + rotor + link, mark_h = RL_LOGO_LARGE_H > bh ? RL_LOGO_LARGE_H : bh;
    int block = mark_h + 28 + 4 + (has_title ? 36 + dh : 0) + (has_text ? 6 + 48 : 0);
    int mx = c.x + (c.w - mark_w) / 2, y = c.y + (c.h - block) / 2;
    brand_logo(ui, mx, y + (mark_h - RL_LOGO_LARGE_H) / 2, rl_logo_large, RL_LOGO_LARGE_W, RL_LOGO_LARGE_H);
    int wx = mx + RL_LOGO_LARGE_W + 22, wy = y + (mark_h - bh) / 2 + 4;
    rl_ui_text(ui, RL_FONT_BRAND, wx, wy, "ROTOR", C_TEXT);
    rl_ui_text(ui, RL_FONT_BRAND, wx + rotor, wy, "LINK", C_LINK);
    /* the rule: nine segments, the middle three lit */
    y += mark_h + 28;
    int seg = (mark_w - 8 * 8) / 9;
    for (int i = 0; i < 9; i++) rl_ui_rect(ui, mx + i * (seg + 8), y, seg, 4, 0, i >= 3 && i < 6 ? C_ACCENT : C_LINE);
    y += 4;
    int room = c.w - 2 * PAD;
    if (has_title) {
        int tw = rl_ui_text_width(ui, RL_FONT_DISPLAY, title);
        if (tw > room) tw = room;
        text_fit(ui, RL_FONT_DISPLAY, c.x + (c.w - tw) / 2, y + 36, title, tw, C_TEXT);
        y += 36 + dh;
    }
    if (has_text) {
        int tw = rl_ui_text_width(ui, RL_FONT_BODY, text);
        if (tw > room) tw = room;
        text_fit(ui, RL_FONT_BODY, c.x + (c.w - tw) / 2, y + 6, text, tw, C_MUTED);
    }
}

static void rl_icon(rl_ui *ui, int kind, int x, int y, int size, int level, uint32_t color) {
    for (int dy = 0; dy < size; dy++) {
        if (y + dy < 0 || y + dy >= RL_UI_H) continue;
        uint32_t *row = ui->px + (size_t)(y + dy) * RL_UI_W;
        for (int dx = 0; dx < size; dx++) {
            if (x + dx < 0 || x + dx >= RL_UI_W) continue;
            blend(&row[x + dx], color, icon_coverage(kind, level, dx, dy, size));
        }
    }
}

static int chip_width(rl_ui *ui, const char *text, int limit) {
    int w = rl_ui_text_width(ui, RL_FONT_SMALL, text) + 22;
    return w < limit ? w : limit;
}

static void chip(rl_ui *ui, int x, int y, int w, const char *text, uint32_t fg, uint32_t bg) {
    rl_ui_rect(ui, x, y, w, 34, 5, bg);
    text_fit(ui, RL_FONT_SMALL, x + 11, y + 3, text, w - 22, fg);
}

/* small capitals for LABEL: ASCII letters upper-cased, anything else kept */
static void capitals(char *out, size_t n, const char *s) {
    size_t i = 0;
    for (; s && s[i] && i + 1 < n; i++) out[i] = s[i] >= 'a' && s[i] <= 'z' ? (char)(s[i] - ('a' - 'A')) : s[i];
    out[i] = 0;
}

static void draw_tab(rl_ui *ui, const rl_ui_tab *t, pb r, int active, int rail_focus, int dim) {
    uint32_t bg = 0, fg, edge;
    if (dim && active) { bg = 0xff12202au; fg = 0xff6f9ab3u; edge = 0xff2a5570u; }
    else if (dim) { fg = 0xff656d78u; edge = 0x18ffffffu; }
    else if (active && rail_focus) { bg = C_ACCENT; fg = C_ACCENT_INK; edge = C_ACCENT_INK; }
    else if (active) { bg = C_ACCENT_DEEP; fg = C_ACCENT; edge = C_ACCENT; }
    else { fg = C_MUTED; edge = 0x30ffffffu; }
    if (bg) cut_fill(ui, r.x, r.y, r.w, r.h, TILE_CUT, bg);
    if (active) rl_ui_rect(ui, r.x, r.y + TILE_CUT, 5, r.h - TILE_CUT, 0, edge);
    else rl_ui_rect(ui, r.x, r.y + 34, 2, r.h - 68, 0, edge);
    if (active && rail_focus && !dim) brackets(ui, r.x - 5, r.y - 5, r.w + 10, r.h + 10, 20, 2, C_ACCENT);
    rl_icon(ui, t->icon, r.x + (r.w - 44) / 2, r.y + 16, 44, 4, fg);
    /* small capitals while they fit (about six letters); a longer name, such as a mod's, in the
     * body face as written, which fits more before it is cut */
    char name[64];
    capitals(name, sizeof name, t->label);
    int font = RL_FONT_LABEL, room = r.w - 8, lw = rl_ui_text_width(ui, font, name);
    const char *shown = name;
    if (lw > room) { font = RL_FONT_SMALL; shown = t->label; lw = rl_ui_text_width(ui, font, shown); }
    if (lw > room) lw = room;
    text_fit(ui, font, r.x + (r.w - lw) / 2, r.y + r.h - rl_ui_line_height(ui, font) - 6, shown, lw, fg);
    /* a count ("2") as a badge in the tile's corner, a status dot in the other */
    if (t->value) {
        int vw = rl_ui_text_width(ui, RL_FONT_SMALL, t->value), bw = vw + 16;
        if (bw > r.w / 2) bw = r.w / 2;
        rl_ui_rect(ui, r.x + r.w - bw - 8, r.y + 8, bw, 32, 4, active && !dim ? (rail_focus ? C_ACCENT_INK : C_PANE_CHIP) : C_PANE_CHIP);
        text_fit(ui, RL_FONT_SMALL, r.x + r.w - bw, r.y + 6, t->value, bw - 16, active && !dim ? (rail_focus ? C_ACCENT : fg) : C_MUTED);
    }
    if (t->dot) dot(ui, r.x + 12, r.y + 12, t->dot);
}

/* the status bar: the logo and wordmark (as in docs/assets/ROTORLINK_Logo_dark.png: ROTOR white,
 * LINK blue), then up to two live lines (dot, name, reading) at the right */
static void draw_status_bar(rl_ui *ui, const rl_ui_screen *s, pb c) {
    int y0 = c.y + 14, x = c.x + PAD + 14, right = c.x + c.w - PAD - 14;
    brand_logo(ui, x, y0 + (TOP_H - RL_LOGO_SMALL_H) / 2, rl_logo_small, RL_LOGO_SMALL_W, RL_LOGO_SMALL_H);
    int bh = rl_ui_line_height(ui, RL_FONT_BRAND), wx = x + RL_LOGO_SMALL_W + 16, wy = y0 + (TOP_H - bh) / 2 + 3;
    int rotor = rl_ui_text(ui, RL_FONT_BRAND, wx, wy, "ROTOR", C_TEXT);
    int link = rl_ui_text(ui, RL_FONT_BRAND, wx + rotor, wy, "LINK", C_LINK);
    int line = y0 + TOP_H;
    rl_ui_rect(ui, c.x + PAD, line, c.w - 2 * PAD, 1, 0, C_LINE);
    rl_ui_rect(ui, x, line - 1, wx + rotor + link - x, 3, 0, C_ACCENT);

    int n = s->nlive > 2 ? 2 : s->nlive;
    if (n <= 0) return;
    int start = wx + rotor + link + 48, each = (right - start - (n - 1) * 33) / n;
    int sh = rl_ui_line_height(ui, RL_FONT_SMALL), ty = y0 + (TOP_H - sh) / 2 + 2, xr = right;
    for (int i = n - 1; i >= 0; i--) {
        const rl_ui_line *l = &s->live[i];
        int lw = rl_ui_text_width(ui, RL_FONT_SMALL, l->label), vw = rl_ui_text_width(ui, RL_FONT_SMALL, l->value);
        if (vw > each / 2) vw = each / 2;
        int lead = l->dot ? 30 : 0;
        if (lead + lw + 12 + vw > each) lw = each - lead - 12 - vw;
        int lx = xr - vw - 12 - lw - lead;
        if (l->dot) dot(ui, lx, ty + (sh - 20) / 2, l->dot);
        text_fit(ui, RL_FONT_SMALL, lx + lead, ty, l->label, lw, C_MUTED);
        text_fit(ui, RL_FONT_SMALL, xr - vw, ty, l->value, vw, C_TEXT);
        xr = lx - 16;
        if (i) { rl_ui_rect(ui, xr, y0 + 20, 1, TOP_H - 40, 0, C_LINE); xr -= 17; }
    }
}

/* the page's title line; y is the top of the title */
static void draw_head(rl_ui *ui, const rl_ui_screen *s, int y, int px, int pw) {
    int tend = px + pw;
    y -= 34;
    if (s->head.note && *s->head.note) {
        int nw = rl_ui_text_width(ui, RL_FONT_STRONG, s->head.note) + 44, nh = 60;
        int nx = tend - nw, ny = y + 34 + (74 - nh) / 2;
        cut_fill(ui, nx, ny, nw, nh, TILE_CUT, s->head.note_failed ? C_FAIL : C_ACCENT);
        rl_ui_text(ui, RL_FONT_STRONG, nx + 22, ny + (nh - 48) / 2 + 2, s->head.note, C_ACCENT_INK);
        tend = nx - 22;
    }
    if (s->head.status && *s->head.status) {
        int sw = rl_ui_text_width(ui, RL_FONT_SMALL, s->head.status);
        if (sw > pw / 2) sw = pw / 2;
        text_fit(ui, RL_FONT_SMALL, tend - sw, y + 54, s->head.status, sw, C_MUTED);
        tend -= sw + 22;
    }
    text_fit(ui, RL_FONT_DISPLAY, px, y + 34, s->head.title, tend - px, C_TEXT);
    rl_ui_rect(ui, px, y + 115, pw, 1, 0, C_LINE);
    rl_ui_rect(ui, px, y + 114, 96, 3, 0, C_ACCENT);
}

static void row_shell(rl_ui *ui, pb r, int focused, int danger) {
    cut_fill(ui, r.x, r.y, r.w, r.h, TILE_CUT, focused ? C_PANE_SEL : C_PANE_TILE);
    if (focused) {
        uint32_t e = danger ? C_DANGER : C_ACCENT;
        cut_outline(ui, r.x, r.y, r.w, r.h, TILE_CUT, 2, e);
        rl_ui_rect(ui, r.x, r.y + TILE_CUT, 6, r.h - TILE_CUT, 0, e);
    } else {
        if (danger) cut_outline(ui, r.x, r.y, r.w, r.h, TILE_CUT, 1, 0x55ff6b6b);
        rl_ui_rect(ui, r.x, r.y + 24, 2, r.h - 48, 0, danger ? 0x55ff6b6bu : 0x30ffffffu);
    }
}

static void draw_hero(rl_ui *ui, const rl_ui_item *it, pb r) {
    cut_fill(ui, r.x, r.y, r.w, r.h, 16, C_PANE_TILE);
    cut_outline(ui, r.x, r.y, r.w, r.h, 16, 1, 0x18ffffff);
    cut_accent(ui, r.x, r.y, r.w, r.h, 16, 3, C_ACCENT);
    int lx = r.x + 22, rx = r.x + r.w - 20;
    rl_icon(ui, it->icon, lx, r.y + 7, 28, it->level, it->dot);
    lx += 40;
    if (it->tag) {
        int w = chip_width(ui, it->tag, r.w / 3);
        chip(ui, rx - w, r.y + 6, w, it->tag, C_ACCENT, C_ACCENT_DEEP);
        rx -= w + 10;
    }
    text_fit(ui, RL_FONT_SMALL, lx, r.y + 3, it->label, rx - lx, C_MUTED);
    text_fit(ui, RL_FONT_DISPLAY, r.x + 22, r.y + 34, it->value ? it->value : "", r.w - 44, C_TEXT);
    if (it->detail) text_fit(ui, RL_FONT_SMALL, r.x + 22, r.y + r.h - 42, it->detail, r.w - 44, C_MUTED);
}

static void draw_reading(rl_ui *ui, const rl_ui_item *it, pb r) {
    int slim = it->kind == RL_ITEM_ROW, size = slim ? 24 : 30;
    if (!slim) row_shell(ui, r, 0, 0);
    int lx = r.x + 22, rx = r.x + r.w - 20;
    rl_icon(ui, it->icon, lx, r.y + (r.h - size) / 2, size, it->level, it->dot);
    lx += size + 12;
    if (it->tag) {
        int tw = chip_width(ui, it->tag, r.w / 3);
        chip(ui, rx - tw, r.y + (r.h - 34) / 2, tw, it->tag, C_ACCENT, C_ACCENT_DEEP);
        rx -= tw + 14;
    }
    int vw = rl_ui_text_width(ui, RL_FONT_SMALL, it->value);
    int max = slim ? (rx - lx) / 2 : rx - lx - 220;
    if (vw > max) vw = max;
    text_fit(ui, RL_FONT_SMALL, rx - vw, r.y + (r.h - 37) / 2 + 2, it->value, vw, C_MUTED);
    int font = slim ? RL_FONT_SMALL : RL_FONT_BODY;
    text_fit(ui, font, lx, r.y + (r.h - rl_ui_line_height(ui, font)) / 2 + 2, it->label, rx - vw - 16 - lx, C_TEXT);
}

static void draw_alert(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    uint32_t lc = C_DANGER;
    if (focused) {
        rl_ui_rect(ui, r.x, r.y, r.w, r.h, 4, C_PANE_SEL);
        rl_ui_rect(ui, r.x + 2, r.y + 3, 4, r.h - 6, 2, lc);
    }
    int bw = chip_width(ui, "ERR", r.w);
    chip(ui, r.x + 12, r.y + (r.h - 34) / 2, bw, "ERR", lc, C_PANE_CHIP);
    int cx = rl_ui_text_width(ui, RL_FONT_DISPLAY, "›"), tx = r.x + r.w - 12 - cx;
    rl_ui_text(ui, RL_FONT_DISPLAY, tx, r.y + (r.h - rl_ui_line_height(ui, RL_FONT_DISPLAY)) / 2, "›", focused ? C_ACCENT : C_MUTED);
    int tw = it->value ? rl_ui_text_width(ui, RL_FONT_SMALL, it->value) : 0;
    if (it->value) rl_ui_text(ui, RL_FONT_SMALL, tx - 14 - tw, r.y + (r.h - 37) / 2 + 1, it->value, 0xff818a98u);
    int lx = r.x + 12 + bw + 12;
    text_fit(ui, RL_FONT_SMALL, lx, r.y + (r.h - 37) / 2 + 1, it->label, tx - tw - 28 - lx, 0xffffb4b4u);
}

static void draw_log(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    int lvl = it->level;
    uint32_t lc = lvl == 2 ? C_DANGER : lvl == 1 ? RL_UI_DOT_AMBER : 0xff4f5866u;
    uint32_t tc = lvl == 2 ? 0xffffb4b4u : lvl == 1 ? 0xffffd98au : 0xffc9ced5u;
    if (lvl) rl_ui_rect(ui, r.x, r.y + 1, r.w, r.h - 2, 3, lvl == 2 ? 0x30e5484du : 0x22ffb020u);
    if (focused) rl_ui_outline(ui, r.x, r.y + 1, r.w, r.h - 2, 3, 2, C_ACCENT);
    int mh = rl_ui_line_height(ui, RL_FONT_MONO), ty = r.y + (r.h - mh) / 2 + 1;
    const char *tag = lvl == 2 ? "ERR" : lvl == 1 ? "WRN" : "INF";
    int bw = rl_ui_text_width(ui, RL_FONT_MONO, tag) + 16;
    rl_ui_rect(ui, r.x + 10, r.y + 6, bw, r.h - 12, 3, lc);
    rl_ui_text(ui, RL_FONT_MONO, r.x + 18, ty, tag, lvl ? C_ACCENT_INK : C_TEXT);
    int tx = r.x + 10 + bw + 14;
    if (it->value && *it->value) {
        rl_ui_text(ui, RL_FONT_MONO, tx, ty, it->value, 0xff818a98u);
        tx += rl_ui_text_width(ui, RL_FONT_MONO, it->value) + 16;
    }
    text_fit(ui, RL_FONT_MONO, tx, ty, it->label, r.x + r.w - 14 - tx, tc);
}

static void pane_row(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    if (it->kind == RL_ITEM_HEADER) {
        char name[160];
        capitals(name, sizeof name, it->label);
        int sh = rl_ui_line_height(ui, RL_FONT_LABEL), ty = r.y + (r.h - sh) / 2 + 1;
        rl_ui_rect(ui, r.x, ty + sh / 2 - 5, 10, 10, 2, C_ACCENT);
        int w = 20 + text_fit(ui, RL_FONT_LABEL, r.x + 20, ty, name, r.w - 20, C_ACCENT);
        rl_ui_rect(ui, r.x + w + 18, ty + sh / 2, r.w - w - 18, 1, 0, C_LINE);
        return;
    }
    if (it->kind == RL_ITEM_NOTE) {
        text_fit(ui, RL_FONT_SMALL, r.x, r.y + (r.h - 37) / 2 + 1, it->label, r.w, C_MUTED);
        return;
    }
    if (it->kind == RL_ITEM_LIVE || it->kind == RL_ITEM_ROW) { draw_reading(ui, it, r); return; }
    if (it->kind == RL_ITEM_ALERT) { draw_alert(ui, it, r, focused); return; }
    if (it->kind == RL_ITEM_LOG) { draw_log(ui, it, r, focused); return; }
    int lh = rl_ui_line_height(ui, RL_FONT_STRONG);
    int rx = r.x + r.w - 24;
    row_shell(ui, r, focused, it->danger);
    int lx = r.x + 26, vw = 0;
    if (it->icon) {
        rl_icon(ui, it->icon, lx, r.y + (r.h - 28) / 2, 28, it->level, it->danger ? C_DANGER : C_MUTED);
        lx += 40;
    }
    switch (it->kind) {
    case RL_ITEM_TOGGLE:
        vw = toggle(ui, rx, r.y + (r.h - SWITCH_H) / 2, it->value && *it->value == '1');
        break;
    case RL_ITEM_CHOICE: {
        int aw = rl_ui_text_width(ui, RL_FONT_STRONG, "‹");
        int cw = (it->value ? rl_ui_text_width(ui, RL_FONT_STRONG, it->value) : 0) + 44;
        if (cw > r.w / 2 - 2 * aw - 32) cw = r.w / 2 - 2 * aw - 32;
        int ch = lh + 12, cy = r.y + (r.h - ch) / 2, vy = r.y + (r.h - lh) / 2 + 2;
        vw = aw + 16 + cw + 16 + aw;
        rl_ui_text(ui, RL_FONT_STRONG, rx - vw, vy, "‹", focused ? C_ACCENT : C_MUTED);
        rl_ui_rect(ui, rx - aw - 16 - cw, cy, cw, ch, 6, C_PANE_CHIP);
        text_fit(ui, RL_FONT_STRONG, rx - aw - 16 - cw + 22, vy, it->value ? it->value : "", cw - 44, focused ? C_ACCENT : C_TEXT);
        rl_ui_text(ui, RL_FONT_STRONG, rx - aw, vy, "›", focused ? C_ACCENT : C_MUTED);
        break;
    }
    case RL_ITEM_PICKER: {
        int tw = it->value ? rl_ui_text_width(ui, RL_FONT_STRONG, it->value) : 0;
        int cw = tw + 70, ch = lh + 14, max = r.w / 2;
        if (cw > max) { tw -= cw - max; cw = max; }
        int cx = rx - cw, cy = r.y + (r.h - ch) / 2, vy = r.y + (r.h - lh) / 2 + 2;
        cut_fill(ui, cx, cy, cw, ch, 8, C_PANE_CHIP);
        cut_outline(ui, cx, cy, cw, ch, 8, 2, focused ? C_ACCENT : C_MUTED);
        text_fit(ui, RL_FONT_STRONG, cx + 22, vy, it->value ? it->value : "", tw, focused ? C_ACCENT : C_TEXT);
        int tx = cx + cw - 24 - 18, ty = cy + ch / 2 - 4;
        for (int k = 0; k < 9; k++) rl_ui_rect(ui, tx + k, ty + k, 18 - 2 * k, 1, 0, focused ? C_ACCENT : C_MUTED);
        vw = cw;
        break;
    }
    case RL_ITEM_SLIDER: {
        int bw = 280, sbh = 10, bx = rx - bw, by = r.y + (r.h - sbh) / 2;
        int64_t span = (int64_t)it->max - it->min;
        int p = it->pos < it->min ? it->min : it->pos > it->max ? it->max : it->pos;
        int fill = span > 0 ? (int)(((int64_t)p - it->min) * bw / span) : 0;
        for (int k = 0; k <= 10; k++)
            rl_ui_rect(ui, bx + k * (bw - 2) / 10, by + sbh + 6, 2, k % 5 ? 6 : 12, 0, 0x40ffffffu);
        rl_ui_rect(ui, bx, by, bw, sbh, 2, C_OFF);
        if (fill > 0) rl_ui_rect(ui, bx, by, fill, sbh, 2, C_ACCENT);
        rl_ui_rect(ui, bx + fill - 7, by + sbh / 2 - 20, 14, 40, 3, focused ? C_ACCENT : 0xffc9ced5u);
        rl_ui_rect(ui, bx + fill - 1, by + sbh / 2 - 10, 2, 20, 0, C_ACCENT_INK);
        const char *v = it->value ? it->value : "";
        int tw = rl_ui_text_width(ui, RL_FONT_BODY, v), max = (r.w - bw - 80) / 2;
        if (tw > max) tw = max;
        text_fit(ui, RL_FONT_BODY, bx - 32 - tw, r.y + (r.h - 48) / 2 + 2, v, tw, focused ? C_ACCENT : C_TEXT);
        vw = bw + 32 + tw + 16;
        break;
    }
    case RL_ITEM_SUBMENU: {
        int tl = rl_ui_line_height(ui, RL_FONT_DISPLAY), cw = rl_ui_text_width(ui, RL_FONT_DISPLAY, "›");
        rl_ui_text(ui, RL_FONT_DISPLAY, rx - cw, r.y + (r.h - tl) / 2, "›", focused ? C_ACCENT : C_MUTED);
        vw = cw;
        if (it->value && *it->value) {
            int tw = rl_ui_text_width(ui, RL_FONT_BODY, it->value), max = r.w / 2 - cw;
            if (tw > max) tw = max;
            text_fit(ui, RL_FONT_BODY, rx - cw - 20 - tw, r.y + (r.h - 48) / 2 + 2, it->value, tw, C_MUTED);
            vw += 20 + tw;
        }
        break;
    }
    case RL_ITEM_ACTION: {
        int cw = rl_ui_text_width(ui, RL_FONT_STRONG, "OK");
        rl_ui_text(ui, RL_FONT_STRONG, rx - cw, r.y + (r.h - lh) / 2 + 2, "OK", focused ? C_ACCENT : C_MUTED);
        vw = cw;
        break;
    }
    default: break;
    }
    int ty = it->detail ? r.y + 8 : r.y + (r.h - lh) / 2 + 2;
    if (it->dot) { dot(ui, lx, ty + (lh - 20) / 2, it->dot); lx += 32; }
    int maxw = rx - vw - 24 - lx;
    int tagw = it->tag ? rl_ui_text_width(ui, RL_FONT_SMALL, it->tag) + 34 : 0;
    int lw = text_fit(ui, focused ? RL_FONT_STRONG : RL_FONT_BODY, lx, ty, it->label, maxw - tagw,
                      it->danger ? C_DANGER : C_TEXT);
    if (it->tag) chip(ui, lx + lw + 14, ty + (lh - 34) / 2, tagw - 12, it->tag, C_MUTED, C_PANE_CHIP);
    if (it->detail) text_fit(ui, RL_FONT_SMALL, lx, ty + 46, it->detail, maxw, C_MUTED);
}

static void draw_bar(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    int n = it->value ? atoi(it->value) : 0, dirty = n > 0;
    uint32_t bg = !dirty ? C_PANE_TILE : focused ? C_ACCENT : C_ACCENT_DEEP;
    uint32_t fg = !dirty ? C_MUTED : focused ? C_ACCENT_INK : C_ACCENT;
    int lh = rl_ui_line_height(ui, RL_FONT_STRONG);
    cut_fill(ui, r.x, r.y, r.w, r.h, 14, bg);
    cut_outline(ui, r.x, r.y, r.w, r.h, 14, 2, dirty ? C_ACCENT : C_LINE);
    if (focused) brackets(ui, r.x - 6, r.y - 6, r.w + 12, r.h + 12, 28, 3, C_ACCENT);
    dot(ui, r.x + 26, r.y + (r.h - 20) / 2, dirty ? (focused ? C_ACCENT_INK : C_ACCENT) : C_MUTED);
    int lw = rl_ui_text(ui, RL_FONT_STRONG, r.x + 56, r.y + (r.h - lh) / 2 + 2, it->label, fg);
    int vw = rl_ui_text_width(ui, RL_FONT_STRONG, it->value);
    if (it->detail) text_fit(ui, RL_FONT_SMALL, r.x + 78 + lw, r.y + (r.h - 37) / 2,
                             it->detail, r.w - 120 - lw - vw, dirty && !focused ? 0xff9fb8c7u : fg);
    if (it->value && dirty) {
        rl_ui_text(ui, RL_FONT_STRONG, r.x + r.w - 26 - vw, r.y + (r.h - lh) / 2 + 2, it->value, fg);
    }
}

static int row_box(rl_ui *ui, int *x, int *y, int *w, int *h) {
    if (!ui->row_box_ok) return -1;
    if (x) *x = ui->row_box[0];
    if (y) *y = ui->row_box[1];
    if (w) *w = ui->row_box[2];
    if (h) *h = ui->row_box[3];
    return 0;
}

static int item_h(const rl_ui_item *it) {
    switch (it->kind) {
    case RL_ITEM_HEADER: return P_HEAD;
    case RL_ITEM_HERO: return P_HERO;
    case RL_ITEM_LIVE: return P_LIVE;
    case RL_ITEM_ROW: return P_SLIM;
    case RL_ITEM_ALERT: return P_ALERT;
    case RL_ITEM_NOTE: return P_NOTE;
    case RL_ITEM_LOG: return 46;
    case RL_ITEM_FILTER: return P_STRIP;
    default: return P_ROW;
    }
}

static int item_gap(const rl_ui_item *it) {
    switch (it->kind) {
    case RL_ITEM_FILTER: return P_STRIP_GAP;
    case RL_ITEM_LOG: return 6;
    case RL_ITEM_HEADER: return P_HEAD_GAP;
    case RL_ITEM_LIVE: return P_LIVE_GAP;
    case RL_ITEM_HERO: return P_HERO_GAP;
    case RL_ITEM_ROW: return P_SLIM_GAP;
    case RL_ITEM_ALERT: return P_ALERT_GAP;
    case RL_ITEM_NOTE: return P_SLIM_GAP;
    default: return P_ROW_GAP;
    }
}

static int strip_item(int kind) { return kind == RL_ITEM_FILTER; }

static int next_row(const rl_ui_item *items, int n, int i) {
    int kind = items[i++].kind;
    if (kind == RL_ITEM_HERO) while (i < n && items[i].kind == kind) i++;
    if (strip_item(kind)) while (i < n && strip_item(items[i].kind)) i++;
    return i;
}

static int first_visible(const rl_ui_item *items, int n, int target, int height) {
    int first = 0, used = 0;
    for (int i = 0; i < n && i <= target; i = next_row(items, n, i)) {
        used += item_h(&items[i]);
        while (used > height && first < i) {
            used -= item_h(&items[first]) + item_gap(&items[first]);
            first = next_row(items, n, first);
        }
        used += item_gap(&items[i]);
    }
    return first;
}

/* whether the rows from `first` all fit in `height` */
static int rows_fit(const rl_ui_item *items, int n, int first, int height) {
    int used = 0;
    for (int i = first; i < n; i = next_row(items, n, i)) {
        used += item_h(&items[i]);
        if (used > height) return 0;
        used += item_gap(&items[i]);
    }
    return 1;
}

static const char *pane_keys(const rl_ui_item *it) {
    switch (it->kind) {
    case RL_ITEM_SUBMENU: return "OK  open";
    case RL_ITEM_TOGGLE: return "OK  switch";
    case RL_ITEM_CHOICE: return "LEFT RIGHT  change";
    case RL_ITEM_PICKER: return "LEFT RIGHT  change   ·   OK  list";
    case RL_ITEM_SLIDER: return "LEFT RIGHT  adjust   ·   OK  step";
    case RL_ITEM_ACTION: return "OK  run";
    case RL_ITEM_BAR: return "OK  apply";
    case RL_ITEM_ALERT: return "OK  open";
    case RL_ITEM_LOG: return "OK  show the line   ·   UP DOWN  scroll";
    case RL_ITEM_FILTER: return "OK  list   ·   LEFT RIGHT  filters   ·   DOWN  lines";
    default: return NULL;
    }
}

/* Keycaps use drawn arrows because the font atlases do not contain arrow glyphs. */
static int hint_key(rl_ui *ui, int x, int y, const char *name, int dir) {
    int h = 30, w = dir ? 30 : rl_ui_text_width(ui, RL_FONT_SMALL, name) + 12;
    rl_ui_rect(ui, x, y, w, h, 3, C_PANE_CHIP);
    rl_ui_outline(ui, x, y, w, h, 3, 1, C_MUTED);
    if (dir) {
        int cx = x + w / 2, cy = y + h / 2;
        if (dir == RL_UI_UP || dir == RL_UI_DOWN) {
            rl_ui_rect(ui, cx - 1, cy - 7, 2, 14, 0, C_TEXT);
            for (int i = 0; i < 6; i++)
                rl_ui_rect(ui, cx - i - 1, cy + (dir == RL_UI_UP ? i - 7 : 6 - i), 2 * i + 2, 2, 0, C_TEXT);
        } else {
            rl_ui_rect(ui, cx - 7, cy - 1, 14, 2, 0, C_TEXT);
            for (int i = 0; i < 6; i++)
                rl_ui_rect(ui, cx + (dir == RL_UI_LEFT ? i - 7 : 6 - i), cy - i - 1, 2, 2 * i + 2, 0, C_TEXT);
        }
    } else {
        rl_ui_text(ui, RL_FONT_SMALL, x + 6, y + (h - rl_ui_line_height(ui, RL_FONT_SMALL)) / 2, name, C_TEXT);
    }
    return w;
}

static void hint_line(rl_ui *ui, int x, int y, int width, const char *line) {
    int end = x + width;
    const char *p = line;
    while (p && *p && x < end) {
        const char *sep = strstr(p, "   ·   ");
        int len = sep ? (int)(sep - p) : (int)strlen(p);
        char part[256];
        if (len >= (int)sizeof part) len = sizeof part - 1;
        memcpy(part, p, (size_t)len);
        part[len] = 0;
        char *label = part;
        int dirs[4], ndirs = 0;
        const char *key = NULL;
        static const struct { const char *name; int dir; } directions[] = {
            { "UP", RL_UI_UP }, { "DOWN", RL_UI_DOWN }, { "LEFT", RL_UI_LEFT }, { "RIGHT", RL_UI_RIGHT }
        };
        while (ndirs < 4) {
            size_t i;
            for (i = 0; i < sizeof directions / sizeof directions[0]; i++) {
                size_t n = strlen(directions[i].name);
                if (!strncmp(label, directions[i].name, n) && (label[n] == ' ' || !label[n])) {
                    dirs[ndirs++] = directions[i].dir;
                    label += n;
                    break;
                }
            }
            if (i == sizeof directions / sizeof directions[0] || label[0] != ' ' || label[1] == ' ') break;
            label++;
        }
        if (!ndirs && !strncmp(part, "OK", 2) && (part[2] == ' ' || !part[2])) { key = "OK"; label += 2; }
        else if (!ndirs && !strncmp(part, "BACK", 4) && (part[4] == ' ' || !part[4])) { key = "BACK"; label += 4; }
        while (*label == ' ') label++;
        if ((ndirs || key) && *label >= 'a' && *label <= 'z') *label -= 'a' - 'A';
        int kw = ndirs ? ndirs * 30 + (ndirs - 1) * 3 : key ? rl_ui_text_width(ui, RL_FONT_SMALL, key) + 12 : 0;
        if (x + kw > end) break;
        for (int i = 0; i < ndirs; i++) x += hint_key(ui, x, y + 3, NULL, dirs[i]) + (i + 1 < ndirs ? 3 : 0);
        if (key) x += hint_key(ui, x, y + 3, key, 0);
        if (kw && *label) x += 7;
        if (*label && x < end) {
            text_fit(ui, RL_FONT_SMALL, x, y, label, end - x, C_MUTED);
            x += rl_ui_text_width(ui, RL_FONT_SMALL, label);
        }
        x += 18;
        p = sep ? sep + strlen("   ·   ") : NULL;
    }
}

static int strip_pill_w(rl_ui *ui, const rl_ui_item *it) {
    return rl_ui_text_width(ui, RL_FONT_SMALL, it->label ? it->label : "") + 54;
}

static void draw_strip(rl_ui *ui, const rl_ui_item *items, int n, pb r, int sel, int focus) {
    int natural = 0, space = r.w - 8 * (n - 1);
    for (int i = 0; i < n; i++) natural += strip_pill_w(ui, &items[i]);
    int x = r.x;
    int h = 46, y = r.y + (r.h - h) / 2, sh = rl_ui_line_height(ui, RL_FONT_SMALL);
    for (int i = 0; i < n; i++) {
        int w = strip_pill_w(ui, &items[i]);
        if (space < natural) w = (int)((int64_t)w * space / natural);
        cut_fill(ui, x, y, w, h, 8, C_PANE_CHIP);
        if (i == sel && focus) cut_outline(ui, x + 2, y + 2, w - 4, h - 4, 7, 2, C_ACCENT);
        else cut_outline(ui, x, y, w, h, 8, 1, C_LINE);
        text_fit(ui, RL_FONT_SMALL, x + 16, y + (h - sh) / 2 + 2, items[i].label ? items[i].label : "", w - 52, C_TEXT);
        int tx = x + w - 24, ty = y + h / 2 - 4;
        for (int j = 0; j < 9; j++) rl_ui_rect(ui, tx + j, ty + j, 18 - 2 * j, 1, 0, C_TEXT);
        if (i == sel) {
            ui->row_box[0] = x; ui->row_box[1] = y; ui->row_box[2] = w; ui->row_box[3] = h;
            ui->row_box_ok = 1;
        }
        x += w + 8;
    }
}

#ifdef RL_HOST
/* host tests read what each screen says from $RL_UI_TEXT: a block of tab-separated lines per frame */
static void pane_text(const rl_ui_screen *s) {
    const char *path = getenv("RL_UI_TEXT");
    FILE *f = path ? fopen(path, "a") : NULL;
    if (!f) return;
#define TXT_OF(v) ((v) ? (v) : "")
    fprintf(f, "screen\t%s\t%s\t%d\n", TXT_OF(s->head.title), TXT_OF(s->head.note), s->focus);
    for (int i = 0; i < s->nlive; i++)
        fprintf(f, "live\t%s\t%s\t%08x\n", TXT_OF(s->live[i].label), TXT_OF(s->live[i].value), s->live[i].dot);
    for (int i = 0; i < s->n; i++) {
        const rl_ui_item *it = &s->items[i];
        fprintf(f, "item\t%d\t%s\t%s\t%s\t%s\t%08x\t%d\t%d%s\n", it->kind, TXT_OF(it->label), TXT_OF(it->value),
                TXT_OF(it->detail), TXT_OF(it->tag), it->dot, it->icon, it->level,
                s->focus && i == s->sel ? "\t*" : "");
    }
#undef TXT_OF
    fclose(f);
}
#endif

void rl_ui_pane(rl_ui *ui, const rl_ui_screen *s) {
    pb c = cbox(ui);
    ui_state_pane(ui, s);
#ifdef RL_HOST
    pane_text(s);
#endif
    memset(ui->px, 0, (size_t)RL_UI_W * RL_UI_H * 4);
    console_card(ui, c.x, c.y, c.w, c.h);
    int body = c.y + 14 + TOP_H + 18, keys = c.y + c.h - FOOT_H;
    pb rail = { c.x + PAD, body, RAIL_W, keys - 14 - body };
    int px = rail.x + rail.w + PANE_GAP;
    int pw = c.x + c.w - PAD - px;
    int title_y = body - 4;
    int top = title_y + 91;
    int bar_index = s->n && s->items[s->n - 1].kind == RL_ITEM_BAR ? s->n - 1 : -1;
    int bar_y = keys - 14 - P_BAR;
    int foot = bar_index >= 0 ? bar_y - 12 : keys - 14;
    int rows = bar_index >= 0 ? bar_index : s->n;
    int pin = s->pinned > 0 && s->pinned <= rows ? s->pinned : 0, pin_h = 0;
    for (int i = rows - pin; i < rows; i++) pin_h += item_h(&s->items[i]) + (i + 1 < rows ? item_gap(&s->items[i]) : 0);
    /* contract limits.settings_strings (6) keeps a console page's strings and header (272 px) under this
     * half of the pane even with an Apply bar (282 px in the popup card) */
    if (pin_h > (foot - top) / 2) pin = pin_h = 0;
    int pin_y = foot - pin_h;
    int bottom = pin ? pin_y - 12 : foot;

    draw_status_bar(ui, s, c);
    cut_fill(ui, rail.x, rail.y, rail.w, rail.h, 18, C_RAIL);
    cut_outline(ui, rail.x, rail.y, rail.w, rail.h, 18, 1, C_LINE);
    for (int i = 0; i < s->ntabs && i < 8; i++) {
        pb t = { rail.x + 10, rail.y + 12 + i * (TAB_H + TAB_GAP), rail.w - 20, TAB_H };
        if (t.y + t.h > rail.y + rail.h - 8) break;
        draw_tab(ui, &s->tabs[i], t, i == s->tab, s->focus == 0, s->dim_rail);
    }

    draw_head(ui, s, title_y, px, pw);
    ui->row_box_ok = 0;
    int n = rows - pin;
    int sel = s->focus ? s->sel : -1;
    int target = sel >= n ? n - 1 : sel;
    int first = first_visible(s->items, n, target, bottom - top);
    /* rows hidden below: a marker under the last row shown says how many, in room kept for it */
    int mark_h = rl_ui_line_height(ui, RL_FONT_SMALL) + 8;
    if (!rows_fit(s->items, n, first, bottom - top)) {
        bottom -= mark_h;
        first = first_visible(s->items, n, target, bottom - top);
    }
    int y = top, end = top, more = 0;
    for (int i = first; i < n;) {
        const rl_ui_item *it = &s->items[i];
        int k = next_row(s->items, n, i) - i;
        if (it->kind == RL_ITEM_HERO) {
            int h = item_h(it);
            if (y + h > bottom) { more = n - i; break; }
            int tw = (pw - P_HERO_GAP * (k - 1)) / k;
            for (int j = 0; j < k; j++) {
                pb r = { px + j * (tw + P_HERO_GAP), y, tw, h };
                draw_hero(ui, &s->items[i + j], r);
            }
            end = y + h;
            y += h + item_gap(it);
            i += k;
            continue;
        }
        if (strip_item(it->kind)) {
            if (y + P_STRIP > bottom) { more = n - i; break; }
            pb r = { px, y, pw, P_STRIP };
            draw_strip(ui, it, k, r, sel - i, s->focus);
            end = y + P_STRIP;
            y += P_STRIP + P_STRIP_GAP;
            i += k;
            continue;
        }
        int h = item_h(it);
        if (y + h > bottom) { more = n - i; break; }
        pb r = { px, y, pw, h };
        pane_row(ui, it, r, i == sel && s->focus == 1);
        if (i == sel) {
            ui->row_box[0] = r.x; ui->row_box[1] = r.y; ui->row_box[2] = r.w; ui->row_box[3] = r.h;
            ui->row_box_ok = 1;
        }
        end = y + h;
        y += h + item_gap(it);
        i++;
    }
    if (more) {
        char m[32];
        snprintf(m, sizeof m, "···  %d more", more);
        rl_ui_text(ui, RL_FONT_SMALL, px + (pw - rl_ui_text_width(ui, RL_FONT_SMALL, m)) / 2, end + 6, m, C_ACCENT);
    }
    if (first > 0) rl_ui_text(ui, RL_FONT_SMALL, px + pw / 2, top - 28, "···", C_MUTED);
    for (int i = n, py = pin_y; i < rows; i++) {
        const rl_ui_item *it = &s->items[i];
        pb r = { px, py, pw, item_h(it) };
        pane_row(ui, it, r, i == sel && s->focus == 1);
        py += r.h + item_gap(it);
    }
    if (bar_index >= 0) {
        pb r = { px, bar_y, pw, P_BAR };
        draw_bar(ui, &s->items[bar_index], r, sel == bar_index && s->focus == 1);
        if (sel == bar_index) {
            ui->row_box[0] = r.x; ui->row_box[1] = r.y; ui->row_box[2] = r.w; ui->row_box[3] = r.h;
            ui->row_box_ok = 1;
        }
    }
    char line[400];
    if (s->focus == 0) {
        int enter = rl_ui_move(s->items, s->n, 0, 0) >= 0;
        snprintf(line, sizeof line, "UP DOWN  categories   ·   %sBACK  close", enter ? "OK  open   ·   " : "");
    } else {
        const char *k = sel >= 0 && sel < s->n ? pane_keys(&s->items[sel]) : NULL;
        if (k && s->hint && *s->hint) snprintf(line, sizeof line, "%s   ·   %s", k, s->hint);
        else snprintf(line, sizeof line, "%s", k ? k : s->hint ? s->hint : "");
    }
    rl_ui_rect(ui, c.x + PAD, keys, c.w - 2 * PAD, 1, 0, C_LINE);
    /* clear of the card's corner marks (44 px arms from 8 px in) */
    hint_line(ui, c.x + 66, keys + (FOOT_H - 16 - rl_ui_line_height(ui, RL_FONT_SMALL)) / 2 + 1, c.w - 132, line);
}

/* ---- the overlays ------------------------------------------------------- */

static void restore(rl_ui *ui, const uint32_t *save, pb r) {
    for (int y = 0; y < r.h; y++)
        memcpy(ui->px + (size_t)(r.y + y) * RL_UI_W + r.x, save + (size_t)y * r.w, (size_t)r.w * 4);
}

static void scrim(rl_ui *ui) {
    pb c = cbox(ui);
    cut_fill(ui, c.x, c.y, c.w, c.h, FRAME_CUT, C_SCRIM);
}

static int wrap_lines(rl_ui *ui, int font, const char *text, int max_w, char out[3][160], int *n) {
    int lines = 0;
    const char *p = text;
    while (p && *p && lines < 3) {
        int take = (int)strlen(p);
        char buf[160];
        for (;;) {
            if (take > 159) take = 159;
            memcpy(buf, p, (size_t)take);
            buf[take] = 0;
            char *sp = strrchr(buf, ' ');
            if (rl_ui_text_width(ui, font, buf) <= max_w) break;
            if (!sp) { if (take > 1) take--; else break; continue; }
            take = (int)(sp - buf);
            if (take <= 0) break;
        }
        memcpy(out[lines], buf, (size_t)take + 1);
        out[lines][take] = 0;
        p += take;
        while (*p == ' ') p++;
        lines++;
    }
    *n = lines;
    return lines;
}

int rl_ui_dialog(rl_ui *ui, const char *title, const char *text, const char *ok, const char *alt, int danger) {
    pb c = cbox(ui);
    int w = 720, h = 410, x = c.x + (c.w - w) / 2, y = c.y + (c.h - h) / 2;
    pb box = { x, y, w, h };
    uint32_t *base = malloc((size_t)w * (size_t)h * 4);
    if (!base) return -1;
    scrim(ui);
    for (int r = 0; r < h; r++)
        memcpy(base + (size_t)r * w, ui->px + (size_t)(y + r) * RL_UI_W + x, (size_t)w * 4);
    int focus = danger ? 1 : 0;
    for (;;) {
        restore(ui, base, box);
        uint32_t tone = danger ? C_DANGER : C_ACCENT;
        cut_fill(ui, x, y, w, h, CARD_CUT, C_CARD);
        cut_outline(ui, x, y, w, h, CARD_CUT, 2, danger ? 0x99ff6b6bu : C_CARD_EDGE);
        cut_accent(ui, x, y, w, h, CARD_CUT, 3, tone);
        /* the title in the display face while it fits, as page titles are; else the body's bold */
        int big = rl_ui_text_width(ui, RL_FONT_DISPLAY, title) <= w - 80;
        rl_ui_text(ui, big ? RL_FONT_DISPLAY : RL_FONT_STRONG, x + 40, big ? y + 16 : y + 44, title, C_TEXT);
        rl_ui_rect(ui, x + 40, y + 108, w - 80, 1, 0, C_LINE);
        rl_ui_rect(ui, x + 40, y + 107, 96, 3, 0, tone);
        if (text) {
            char lines[3][160];
            int nl = 0;
            wrap_lines(ui, RL_FONT_BODY, text, w - 80, lines, &nl);
            for (int i = 0; i < nl; i++) rl_ui_text(ui, RL_FONT_BODY, x + 40, y + 126 + i * 48, lines[i], C_MUTED);
        }
        int bw = (w - 3 * 28) / 2, by = y + h - 40 - 84, bh = 84;
        int bxx[2] = { x + 28, x + 28 + bw + 28 };
        const char *labels[2] = { ok, alt ? alt : "Cancel" };
        for (int i = 0; i < 2; i++) {
            int sel = i == focus;
            uint32_t fill = i == 0 ? tone : 0;
            if (sel) cut_fill(ui, bxx[i], by, bw, bh, 16, fill ? fill : C_ACCENT_DEEP);
            cut_outline(ui, bxx[i], by, bw, bh, 16, sel ? 3 : 2, i == 0 ? tone : C_MUTED);
            int lw = rl_ui_text_width(ui, RL_FONT_STRONG, labels[i]);
            uint32_t ink = !sel ? (i == 0 ? (danger ? C_DANGER : C_ACCENT) : C_TEXT)
                               : fill ? (danger ? 0xffffffffu : C_ACCENT_INK) : C_ACCENT;
            rl_ui_text(ui, RL_FONT_STRONG, bxx[i] + (bw - lw) / 2, by + (bh - 48) / 2 + 2, labels[i], ink);
        }
        ui_state_dialog(ui, title, text, ok, alt, danger, focus);
        rl_ui_present(ui);
        int k = rl_ui_key(ui, -1);
        if (k == RL_UI_LEFT) focus = 0;
        if (k == RL_UI_RIGHT) focus = 1;
        if (k == RL_UI_OK || k == RL_UI_BACK || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            return k == RL_UI_EXIT ? -1 : k == RL_UI_OK && focus == 0;
        }
    }
}

#define DETAIL_LINES 640

/* the longest prefix of text (at most len bytes, ending on a character) that fits max_w; one
 * character at least, so a narrow box still advances */
static int fit_bytes(rl_ui *ui, int font, const char *text, int len, int max_w) {
    char buf[256];
    int lo = 0, hi = len < 255 ? len : 255;
    while (lo < hi) {
        int mid = (lo + hi + 1) / 2, cut = mid;
        while (cut > lo && ((unsigned char)text[cut] & 0xc0) == 0x80) cut--;
        memcpy(buf, text, (size_t)cut);
        buf[cut] = 0;
        if (cut > lo && rl_ui_text_width(ui, font, buf) <= max_w) lo = cut;
        else hi = mid - 1;
    }
    if (lo) return lo;
    int one = 1;
    while (one < len && ((unsigned char)text[one] & 0xc0) == 0x80) one++;
    return one;
}

/* All of text, wrapped at spaces where it can and anywhere where it cannot; start[i] and len[i] are
 * line i's bytes. Returns the line count, DETAIL_LINES at most. */
static int wrap_all(rl_ui *ui, int font, const char *text, int max_w, int *start, int *len) {
    int n = 0, at = 0, total = (int)strlen(text);
    while (at < total && n < DETAIL_LINES) {
        int take = fit_bytes(ui, font, text + at, total - at, max_w);
        if (at + take < total) {
            int sp = take;
            while (sp > 1 && text[at + sp] != ' ') sp--;
            if (text[at + sp] == ' ' && sp > 0) take = sp;
        }
        start[n] = at;
        len[n++] = take;
        at += take;
        while (at < total && text[at] == ' ') at++;
    }
    return n;
}

#ifdef RL_HOST
static void detail_text(const char *title, const char *text, const int *start, const int *len, int n) {
    const char *path = getenv("RL_UI_TEXT");
    FILE *f = path ? fopen(path, "a") : NULL;
    if (!f) return;
    fprintf(f, "detail\t%s\n", title);
    for (int i = 0; i < n; i++) fprintf(f, "wrap\t%.*s\n", len[i], text + start[i]);
    fclose(f);
}
#endif

int rl_ui_detail(rl_ui *ui, const char *title, const char *text, int level) {
    pb c = cbox(ui);
    int w = 1040, h = 640, x = c.x + (c.w - w) / 2, y = c.y + (c.h - h) / 2;
    int pad = 40, top = y + 110, hint_y = y + h - 40 - 37;
    int lh = rl_ui_line_height(ui, RL_FONT_MONO);
    int vis = (hint_y - 16 - top) / lh;
    int start[DETAIL_LINES], len[DETAIL_LINES];
    int n = wrap_all(ui, RL_FONT_MONO, text, w - 2 * pad, start, len);
#ifdef RL_HOST
    detail_text(title, text, start, len, n);
#endif
    pb box = { x, y, w, h };
    uint32_t *base = malloc((size_t)w * (size_t)h * 4);
    if (!base) return -1;
    scrim(ui);
    for (int r = 0; r < h; r++)
        memcpy(base + (size_t)r * w, ui->px + (size_t)(y + r) * RL_UI_W + x, (size_t)w * 4);
    uint32_t tc = level == 2 ? C_DANGER : level == 1 ? RL_UI_DOT_AMBER : C_TEXT;
    int first = 0;
    for (;;) {
        restore(ui, base, box);
        cut_fill(ui, x, y, w, h, CARD_CUT, C_CARD);
        cut_outline(ui, x, y, w, h, CARD_CUT, 2, level == 2 ? 0x99ff6b6bu : C_CARD_EDGE);
        cut_accent(ui, x, y, w, h, CARD_CUT, 3, level == 2 ? C_DANGER : C_ACCENT);
        text_fit(ui, RL_FONT_STRONG, x + pad, y + 30, title, w - 2 * pad, tc);
        rl_ui_rect(ui, x + pad, y + 92, w - 2 * pad, 1, 0, C_LINE);
        rl_ui_rect(ui, x + pad, y + 91, 96, 3, 0, level == 2 ? C_DANGER : level == 1 ? RL_UI_DOT_AMBER : C_ACCENT);
        for (int i = 0; i < vis && first + i < n; i++) {
            char buf[256];
            int k = len[first + i] < 255 ? len[first + i] : 255;
            memcpy(buf, text + start[first + i], (size_t)k);
            buf[k] = 0;
            rl_ui_text(ui, RL_FONT_MONO, x + pad, top + i * lh, buf, 0xffc9ced5u);
        }
        char hint[96];
        if (n > vis) snprintf(hint, sizeof hint, "UP DOWN  scroll   ·   OK  close   ·   %d-%d of %d", first + 1,
                              first + vis < n ? first + vis : n, n);
        else snprintf(hint, sizeof hint, "OK  close");
        hint_line(ui, x + pad, hint_y, w - 2 * pad, hint);
        ui_state_detail(ui, title, text, first, n);
        rl_ui_present(ui);
        int k = rl_ui_key(ui, -1);
        if (k == RL_UI_UP && first > 0) first--;
        if (k == RL_UI_DOWN && first + vis < n) first++;
        if (k == RL_UI_OK || k == RL_UI_BACK || k == RL_UI_LEFT || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            return k == RL_UI_EXIT ? -1 : 0;
        }
    }
}

int rl_ui_dropdown(rl_ui *ui, const char *title, const char *const *options, int n, int current) {
    pb c = cbox(ui);
    if (n <= 0) return -1;
    int vis = n > 8 ? 8 : n;
    int w = 520, rowh = 62, h = 16 + 37 + 10 + vis * rowh + 16 + 52;
    int x = c.x + c.w - PAD - w, y = c.y + 214;
    int rx = 0, ry = 0, rw = 0, rh = 0;
    if (row_box(ui, &rx, &ry, &rw, &rh) == 0) {
        x = rw < w ? rx : rx + rw - w;   /* a pill narrower than the list: under its left edge */
        if (x < c.x + PAD) x = c.x + PAD;
        if (x + w > c.x + c.w - PAD) x = c.x + c.w - PAD - w;
        y = ry + rh + 8;
        if (y + h > c.y + c.h - PAD) y = ry - h - 8;
        if (y < c.y + PAD) y = c.y + PAD;
    }
    pb box = { x, y, w, h };
    uint32_t *base = malloc((size_t)w * (size_t)h * 4);
    if (!base) return -1;
    scrim(ui);
    for (int r = 0; r < h; r++)
        memcpy(base + (size_t)r * w, ui->px + (size_t)(y + r) * RL_UI_W + x, (size_t)w * 4);
    int sel = current >= 0 && current < n ? current : 0, start = 0;
    for (;;) {
        if (sel < start) start = sel;
        if (sel >= start + vis) start = sel - vis + 1;
        restore(ui, base, box);
        cut_fill(ui, x, y, w, h, 22, C_CARD);
        cut_outline(ui, x, y, w, h, 22, 2, C_CARD_EDGE);
        cut_accent(ui, x, y, w, h, 22, 3, C_ACCENT);
        /* the setting's name in the tabs' small capitals, if they fit; else as written */
        char caps[64];
        capitals(caps, sizeof caps, title);
        int label = rl_ui_text_width(ui, RL_FONT_LABEL, caps) <= w - 64;
        text_fit(ui, label ? RL_FONT_LABEL : RL_FONT_SMALL, x + 32, y + (label ? 14 : 12), label ? caps : title, w - 64, C_ACCENT);
        for (int j = 0; j < vis && start + j < n; j++) {
            int i = start + j, oy = y + 16 + 37 + j * rowh;
            if (i == sel) {
                cut_fill(ui, x + 12, oy, w - 24, rowh - 6, 10, C_PANE_SEL);
                cut_outline(ui, x + 12, oy, w - 24, rowh - 6, 10, 2, C_ACCENT);
                rl_ui_rect(ui, x + 12, oy + 10, 6, rowh - 26, 0, C_ACCENT);
            }
            text_fit(ui, RL_FONT_STRONG, x + 32, oy + (rowh - 6 - 48) / 2 + 2, options[i], w - 100,
                     i == current ? C_ACCENT : C_TEXT);
            if (i == current) dot(ui, x + w - 40, oy + (rowh - 6 - 14) / 2, C_ACCENT);
        }
        hint_line(ui, x + 22, y + h - 42, w - 44, "UP DOWN  choose   ·   OK  pick   ·   BACK");
        ui_state_dropdown(ui, title, options, n, current, sel);
        rl_ui_present(ui);
        int k = rl_ui_key(ui, -1);
        if (k == RL_UI_UP) sel = (sel - 1 + n) % n;
        else if (k == RL_UI_DOWN) sel = (sel + 1) % n;
        else if (k == RL_UI_OK || k == RL_UI_RIGHT || k == RL_UI_BACK || k == RL_UI_LEFT || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            return k == RL_UI_EXIT ? -2 : k == RL_UI_OK || k == RL_UI_RIGHT ? sel : -1;
        }
    }
}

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
/* the 16 roles a theme can replace, in rl_palette.h's order */
static const rl_palette ORIGINAL = { .color = {
    0xff05070bu, 0x30ffffffu, 0xffe8ecf1u, 0xffa3abb7u,
    0xff3ab6ffu, 0xff061523u, 0xff3a8effu, 0xff3a424eu,
    0xff0b0f15u, 0xff16354bu, 0xff090d13u, 0xff101620u,
    0xff121a26u, 0xff1a2433u, 0xff1c2430u, 0xff12293au,
} };

#define COLOR(role) ((ui->palette ? ui->palette : &ORIGINAL)->color[RL_PAL_##role])
#define C_BG_TOP     (ui->palette ? C_CARD : 0xff0c1016u)
#define C_BG_BOTTOM  COLOR(BG_BOTTOM)
#define C_LINE       COLOR(LINE)
#define C_TEXT       COLOR(TEXT)
#define C_MUTED      COLOR(MUTED)
#define C_ACCENT     COLOR(ACCENT)
#define C_LINK       COLOR(MARK_END)   /* the wordmark's LINK */
#define C_ACCENT_INK COLOR(ACCENT_INK)
#define C_OFF        COLOR(OFF)
#define C_DANGER     0xffff6b6bu
#define C_FAIL       0xffe5534bu   /* the pill of a note that reports a failure */

static uint32_t mix_rgb(uint32_t a, uint32_t b, unsigned w) {
    unsigned iw = 255 - w;
    unsigned r = (((a >> 16) & 255) * iw + ((b >> 16) & 255) * w + 127) / 255;
    unsigned g = (((a >> 8) & 255) * iw + ((b >> 8) & 255) * w + 127) / 255;
    unsigned bl = ((a & 255) * iw + (b & 255) * w + 127) / 255;
    return (a & 0xff000000u) | r << 16 | g << 8 | bl;
}

void rl_ui_set_palette(rl_ui *ui, const rl_palette *palette) {
    ui->palette = palette;
    ui->pal_loaded = 0;
    ui->pal_stamp = 0;
}

static const rl_style PLAIN;
#define STYLE(field) ((ui->style ? ui->style : &PLAIN)->field)
#define STYLED(flag) (STYLE(flags) & RL_STYLE_##flag)

void rl_ui_set_style(rl_ui *ui, const rl_style *style) {
    ui->style = style;
    ui->style_loaded = 0;
    ui->pal_stamp = 0;
}

uint32_t rl_ui_color(const rl_ui *ui, int role) {
    if (role < 0 || role >= RL_PAL_COUNT) return 0;
    return (ui && ui->palette ? ui->palette : &ORIGINAL)->color[role];
}

int rl_ui_corner(const rl_ui *ui, int radius) {
    unsigned sq = ui && ui->style ? ui->style->square : 0;
    return sq >= 100 ? 0 : radius * (int)(100 - sq) / 100;
}

const rl_style *rl_ui_style(const rl_ui *ui) {
    return ui ? ui->style : NULL;
}

static int corner(rl_ui *ui, int r) {
    return rl_ui_corner(ui, r);
}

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

/* ---- what a frame changes ---------------------------------------------- */
/* Reading and writing the whole card costs ~20 ms on the goggles (memory speed), a key's change
 * is two rows and the hint. So a pane is first drawn without pixels, which notes for each part a
 * hash of its drawing calls and their place; only where a part differs from the previous pane is
 * the pane then drawn (clipped, everything in order, so overlaps come out the same), and only
 * there does popup_present compare. */

static ui_box box_cut(ui_box a, ui_box b) {
    return (ui_box){ a.x0 > b.x0 ? a.x0 : b.x0, a.y0 > b.y0 ? a.y0 : b.y0,
                     a.x1 < b.x1 ? a.x1 : b.x1, a.y1 < b.y1 ? a.y1 : b.y1 };
}
static int box_empty(ui_box a) { return a.x1 <= a.x0 || a.y1 <= a.y0; }
static ui_box box_join(ui_box a, ui_box b) {
    if (box_empty(a)) return b;
    if (box_empty(b)) return a;
    return (ui_box){ a.x0 < b.x0 ? a.x0 : b.x0, a.y0 < b.y0 ? a.y0 : b.y0,
                     a.x1 > b.x1 ? a.x1 : b.x1, a.y1 > b.y1 ? a.y1 : b.y1 };
}

/* Add to a short list of boxes that stay apart: rows with only their gap (10 px) between them, or
 * boxes that overlap, become one, else pixels would be done twice. */
static void box_add(ui_box *list, int *n, ui_box b) {
    const int near = 16;
    if (box_empty(b)) return;
    for (int i = 0; i < *n;) {
        const ui_box l = list[i];
        int apart = b.x0 >= l.x1 + near || l.x0 >= b.x1 + near || b.y0 >= l.y1 + near || l.y0 >= b.y1 + near;
        if (apart && *n < UI_DAMAGE) { i++; continue; }
        if (apart && i < *n - 1) { i++; continue; }   /* no room: the last one takes it */
        b = box_join(b, l);
        list[i] = list[--*n];
        i = 0;                                        /* the larger box may reach others */
    }
    list[(*n)++] = b;
}

void ui_damage(rl_ui *ui, ui_box b) {
    box_add(ui->damage, &ui->ndamage, box_cut(b, (ui_box){ 0, 0, RL_UI_W, RL_UI_H }));
}

static uint64_t mix(uint64_t h, uint64_t v) { h = (h ^ v) * 0x9e3779b97f4a7c15u; return h ^ h >> 29; }

/* Every drawing call asks here first: its place, and a hash of all else that decides its pixels.
 * 1: draw, inside ui->clip. */
static int touch(rl_ui *ui, int x, int y, int w, int h, uint64_t what) {
    ui_box b = { x, y, x + w, y + h };
    if (ui->rec) {
        ui_part *p = &ui->part[ui->nparts - 1];
        p->hash = mix(mix(mix(p->hash, what), (uint64_t)(uint32_t)x << 32 | (uint32_t)y), (uint64_t)(uint32_t)w << 32 | (uint32_t)h);
        p->box = box_join(p->box, b);
        return 0;
    }
    if (!ui->in_pane) { ui->pane_ok = 0; ui_damage(ui, b); }
    return !box_empty(box_cut(b, ui->clip));
}

/* the drawing calls from here on are a new part of the pane */
static void part(rl_ui *ui) {
    if (!ui->rec) return;
    if (ui->nparts < UI_PARTS) ui->part[ui->nparts++] = (ui_part){ 0 };
    else ui->part[UI_PARTS - 1].hash = mix(ui->part[UI_PARTS - 1].hash, 1);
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
    if (!touch(ui, 0, 0, RL_UI_W, RL_UI_H, mix(top, bottom))) return;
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
    r = corner(ui, r);
    if (r * 2 > w) r = w / 2;
    if (r * 2 > h) r = h / 2;
    if (!touch(ui, x, y, w, h, mix(mix(1, (uint32_t)r), argb))) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    int x0 = in.x0, y0 = in.y0, x1 = in.x1, y1 = in.y1;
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
    /* ring = outer rounded rect minus inner one; only its corners need coverage, the sides are runs */
    r = corner(ui, r);
    if (!touch(ui, x, y, w, h, mix(mix(2, (uint64_t)(uint32_t)r << 32 | (uint32_t)t), argb))) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    int x0 = in.x0, y0 = in.y0, x1 = in.x1, y1 = in.y1;
    int ir = r > t ? r - t : 0;
#define CLIP(v) ((v) < x0 ? x0 : (v) > x1 ? x1 : (v))
    /* only the corners need a coverage; between them a row is the full stroke or nothing */
    int side = t + r, l1 = CLIP(x + side), r0 = CLIP(x + w - side);
    if (r0 < l1) r0 = l1;
    for (int py = y0; py < y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        int inner_row = py >= y + t && py < y + h - t;
        if (py >= y + side && py < y + h - side) {
            int a = CLIP(x + t), b = CLIP(x + w - t);
            if (b < a) b = a;
            span(row + x0, a - x0, argb);
            span(row + b, x1 - b, argb);
            continue;
        }
        if (!inner_row) span(row + l1, r0 - l1, argb);
        for (int px = x0; px < x1; px++) {
            if (px == l1) px = r0;
            if (px >= x1) break;
            int inner = inner_row && px >= x + t && px < x + w - t;
            unsigned o = corner_cov(px, py, x, y, w, h, r);
            unsigned i = inner ? corner_cov(px, py, x + t, y + t, w - 2 * t, h - 2 * t, ir) : 0;
            unsigned cov = o > i ? o - i : 0;
            if (cov) blend(&row[px], argb, cov);
        }
    }
#undef CLIP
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
    ui_box ink = { 0 };
    uint64_t what = mix(mix(3, (uint32_t)font), argb);
    for (const char *p = s; *p; pen += g.adv) {
        uint32_t cp = utf8_next(&p);
        g.adv = 0;
        if (glyph(f, cp, &g) < 0) { g.adv = 0; continue; }
        what = mix(what, cp);
        ink = box_join(ink, (ui_box){ pen + g.xo, y + g.yo, pen + g.xo + g.w, y + g.yo + g.h });
    }
    if (!touch(ui, ink.x0, ink.y0, ink.x1 - ink.x0, ink.y1 - ink.y0, mix(what, (uint32_t)x))) return pen - x;
    const ui_box c = ui->clip;
    pen = x;
    while (*s) {
        if (glyph(f, utf8_next(&s), &g) < 0) continue;
        const uint8_t *a = f->data + g.off;
        for (int gy = 0; gy < g.h; gy++) {
            int py = y + g.yo + gy;
            if (py < c.y0 || py >= c.y1) continue;
            uint32_t *row = ui->px + (size_t)py * RL_UI_W;
            for (int gx = 0; gx < g.w; gx++) {
                int px = pen + g.xo + gx;
                if (px < c.x0 || px >= c.x1) continue;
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

/* A panel's edge: the outline, or in a bevelled style two light sides and two dark ones (raised;
 * swapped when sunken). */
static void bevel(rl_ui *ui, int x, int y, int w, int h, int sunken) {
    uint32_t a = sunken ? STYLE(bevel_dark) : STYLE(bevel_light);
    uint32_t b = sunken ? STYLE(bevel_light) : STYLE(bevel_dark);
    rl_ui_rect(ui, x, y, w - 2, 2, 0, a);
    rl_ui_rect(ui, x, y, 2, h - 2, 0, a);
    rl_ui_rect(ui, x, y + h - 2, w, 2, 0, b);
    rl_ui_rect(ui, x + w - 2, y, 2, h, 0, b);
}

static void edge(rl_ui *ui, int x, int y, int w, int h, int r, int t, uint32_t argb, int sunken) {
    if (STYLED(BEVEL)) bevel(ui, x, y, w, h, sunken);
    else rl_ui_outline(ui, x, y, w, h, r, t, argb);
}

/* The style's band behind a heading, if it has one. Returns the heading's color: the band's, else `plain`. */
static uint32_t title_band(rl_ui *ui, int x, int y, int w, int h, uint32_t plain) {
    uint32_t from = STYLE(title_from), to = STYLE(title_to);
    if (!(from >> 24) || w <= 0) return plain;
    for (int dx = 0; dx < w; dx++) {
        uint32_t c = 0;
        for (int sh = 0; sh < 32; sh += 8) {
            unsigned a = (from >> sh) & 255, b = (to >> sh) & 255;
            c |= ((a * (unsigned)(w - 1 - dx) + b * (unsigned)dx) / (unsigned)(w > 1 ? w - 1 : 1)) << sh;
        }
        rl_ui_rect(ui, x + dx, y, 1, h, 0, c);
    }
    return STYLE(title_text);
}

/* logo.h is generated by tools/brand_assets.py from docs/assets, in straight alpha as blend()
 * takes it */
static void brand_logo(rl_ui *ui, int x, int y, const uint32_t *logo, int w, int h) {
    if (!touch(ui, x, y, w, h, 4)) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    for (int py = in.y0; py < in.y1; py++) {
        for (int px = in.x0; px < in.x1; px++) {
            uint32_t c = logo[(py - y) * w + px - x];
            if (c >> 24) blend(&ui->px[(size_t)py * RL_UI_W + px], c, 255);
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
#define C_CARD       COLOR(CARD)
#define C_CARD_EDGE  COLOR(CARD_EDGE)
#define C_MODAL      (STYLE(modal) >> 24 ? STYLE(modal) : C_CARD)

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

static void cut_fill(rl_ui *ui, int x, int y, int w, int h, int cut, uint32_t argb) {
    cut = corner(ui, cut);
    if (!touch(ui, x, y, w, h, mix(mix(7, (uint32_t)cut), argb))) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    const float c = (float)cut;
    int x0 = in.x0, x1 = in.x1;
    for (int py = in.y0; py < in.y1; py++) {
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
static void cut_outline(rl_ui *ui, int x, int y, int w, int h, int cut, int t, uint32_t argb) {
    cut = corner(ui, cut);
    if (!touch(ui, x, y, w, h, mix(mix(8, (uint64_t)(uint32_t)cut << 32 | (uint32_t)t), argb))) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    float c = (float)cut, ci = c - (float)t * 0.5858f;
    if (ci < 0) ci = 0;
    int ix = x + t, iy = y + t, iw = w - 2 * t, ih = h - 2 * t;
    int x0 = in.x0, x1 = in.x1;
    for (int py = in.y0; py < in.y1; py++) {
        uint32_t *row = ui->px + (size_t)py * RL_UI_W;
        int band = py < iy || py >= iy + ih;
        /* between lo and hi the inner shape covers the pixel whole: nothing of the outline there */
        int lo = band ? x1 : ix + cut_inset(ci, py - iy) + 1, hi = band ? x1 : ix + iw - cut_inset(ci, iy + ih - 1 - py) - 1;
        for (int px = x0; px < x1; px++) {
            if (px >= lo && px < hi) px = hi;   /* a clip may start past lo */
            if (px >= x1) break;
            unsigned o = cut_cov(px, py, x, y, w, h, c), i = band ? 0 : cut_cov(px, py, ix, iy, iw, ih, ci);
            if (o > i) blend(&row[px], argb, o - i);
        }
    }
}

/* the outline, or a bevelled style's edge */
static void cut_edge(rl_ui *ui, int x, int y, int w, int h, int cut, int t, uint32_t argb, int sunken) {
    if (STYLED(BEVEL)) bevel(ui, x, y, w, h, sunken);
    else cut_outline(ui, x, y, w, h, cut, t, argb);
}

/* the cuts lit: a t px stroke along each; none where a style squares the corners */
static void cut_accent(rl_ui *ui, int x, int y, int w, int h, int cut, int t, uint32_t argb) {
    cut = corner(ui, cut);
    if (!cut || !touch(ui, x, y, w, h, mix(mix(9, (uint64_t)(uint32_t)cut << 32 | (uint32_t)t), argb))) return;
    const ui_box in = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
    float c = (float)cut, k = c + (float)t * 1.4142f;
    int n = (int)k + 2;
    for (int r = 0; r < n; r++)
        for (int i = 0; i < n; i++) {
            float a = cut_share(c - (float)(i + r)) - cut_share(k - (float)(i + r));
            if (a <= 0) continue;
            unsigned cov = (unsigned)(a * 255 + 0.5f);
            int px[2] = { x + i, x + w - 1 - i }, py[2] = { y + r, y + h - 1 - r };
            for (int j = 0; j < 2; j++)
                if (px[j] >= in.x0 && px[j] < in.x1 && py[j] >= in.y0 && py[j] < in.y1)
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

/* The console's own frame, under the status bar. Only its place is cleared, and of an opaque card
 * only the rows with its cuts: it covers the rest, and nothing outside a card is shown. */
static void console_card(rl_ui *ui, int x, int y, int w, int h) {
    int r = C_CARD >> 24 == 255 ? corner(ui, FRAME_CUT) : h;
    if (touch(ui, x, y, w, h, 5)) {
        const ui_box b = box_cut((ui_box){ x, y, x + w, y + h }, ui->clip);
        for (int py = b.y0; py < b.y1; py++) {
            if (py >= y + r && py < y + h - r) continue;
            memset(ui->px + (size_t)py * RL_UI_W + b.x0, 0, (size_t)(b.x1 - b.x0) * 4);
        }
    }
    cut_fill(ui, x, y, w, h, FRAME_CUT, C_CARD);
    cut_edge(ui, x, y, w, h, FRAME_CUT, 2, C_CARD_EDGE, 0);
    cut_accent(ui, x, y, w, h, FRAME_CUT, 3, C_ACCENT);
    square_marks(ui, x + 8, y + 8, w - 16, h - 16, 44, 3, C_ACCENT);
}



/* A switch with its state in words: on the goggles' small, dim picture the knob's side alone is
 * easy to misread, so "ON" (accent) or "OFF" (muted) stands left of it and the off track gets an
 * edge. Returns the width used, ending at x_end. */
#define SWITCH_W 92
#define SWITCH_H 48
#define CHECK_BOX 40
static int toggle(rl_ui *ui, int x_end, int y, int on) {
    int x = x_end - SWITCH_W;
    if (STYLED(CHECKBOX)) {
        x = x_end - CHECK_BOX;
        int by = y + (SWITCH_H - CHECK_BOX) / 2;
        rl_ui_rect(ui, x, by, CHECK_BOX, CHECK_BOX, 6, STYLE(field));
        edge(ui, x, by, CHECK_BOX, CHECK_BOX, 6, 2, STYLE(field_edge), 1);
        /* the mark in steps: a short stroke down, a long one up */
        for (int i = 0; on && i < 9; i++) rl_ui_rect(ui, x + 8 + i, by + 17 + i, 2, 8, 0, STYLE(check));
        for (int i = 0; on && i < 15; i++) rl_ui_rect(ui, x + 17 + i, by + 25 - i, 2, 8, 0, STYLE(check));
    } else if (on) {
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
    return x_end - x + 20 + ww;
}

static int selectable(const rl_ui_item *it) {
    if (it->kind == RL_ITEM_HERO || it->kind == RL_ITEM_LIVE) return it->keys != NULL;
    return it->kind != RL_ITEM_HEADER && it->kind != RL_ITEM_ROW && it->kind != RL_ITEM_NOTE && it->kind != RL_ITEM_METER;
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

/* ---- what the pointer can aim at ------------------------------------------- */

void ui_hit_add(rl_ui *ui, int x, int y, int w, int h, int zone, int index) {
    if (ui->nhits < UI_HITS) ui->hits[ui->nhits++] = (ui_hit){ x, y, w, h, { zone, index, RL_UI_WHOLE, 0 } };
}

/* a row, with its control on top */
static void hit_row(rl_ui *ui, int x, int y, int w, int h, int index) {
    ui_hit_add(ui, x, y, w, h, RL_UI_ITEM, index);
    if (!ui->ctl.w || ui->nhits >= UI_HITS) return;
    ui->ctl.t.zone = RL_UI_ITEM;
    ui->ctl.t.index = index;
    ui->hits[ui->nhits++] = ui->ctl;
}

/* the track's ends are inside the hit rectangle by this much, so both can be reached */
#define TRACK_PAD 16

void ui_row_box(rl_ui *ui, int index) {
    for (int i = 0; i < ui->nhits; i++) {
        const ui_hit *h = &ui->hits[i];
        if (h->t.zone != RL_UI_ITEM || h->t.index != index || h->t.part != RL_UI_WHOLE) continue;
        ui->row_box[0] = h->x; ui->row_box[1] = h->y; ui->row_box[2] = h->w; ui->row_box[3] = h->h;
        ui->row_box_ok = 1;
        return;
    }
}

rl_ui_target ui_hit_at(const rl_ui *ui, int x, int y) {
    for (int i = ui->nhits - 1; i >= 0; i--) {
        const ui_hit *h = &ui->hits[i];
        if (x < h->x || y < h->y || x >= h->x + h->w || y >= h->y + h->h) continue;
        rl_ui_target t = h->t;
        if (t.part == RL_UI_TRACK) {
            int at = (x - h->x - TRACK_PAD) * 1000 / (h->w - 2 * TRACK_PAD);
            t.at = at < 0 ? 0 : at > 1000 ? 1000 : at;
        }
        return t;
    }
    return (rl_ui_target){ RL_UI_NOWHERE, 0, 0, 0 };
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
#define P_METER 98
#define P_METER_GAP 8   /* five rows and three headers just fit the popup: the Info page */

#define C_RAIL        COLOR(RAIL)
#define C_RAIL_ROW    COLOR(RAIL_ROW)
#define C_PANE_TILE   COLOR(TILE)
#define C_PANE_SEL    COLOR(SELECTION)
#define C_PANE_CHIP   COLOR(CHIP)
#define C_ACCENT_DEEP COLOR(DEEP)
#define C_SCRIM       0xc0000000u

/* Derived secondary shades (stock constants kept exact when unthemed) and protected diagnostic surfaces. */
#define C_DIM_BG          (ui->palette ? mix_rgb(C_CARD, C_ACCENT, 26) : 0xff12202au)
#define C_DIM_ACCENT      (ui->palette ? mix_rgb(C_MUTED, C_ACCENT, 140) : 0xff6f9ab3u)
#define C_DIM_TEXT        (ui->palette ? mix_rgb(C_CARD, C_MUTED, 150) | 0xff000000u : 0xff656d78u)   /* ink stays opaque on a translucent card */
#define C_FAINT_TEXT      (ui->palette ? mix_rgb(C_CARD, C_MUTED, 200) | 0xff000000u : 0xff818a98u)
#define C_LOG_BG          (ui->palette ? mix_rgb(C_OFF, C_MUTED, 52) : 0xff4f5866u)
#define C_LOG_TEXT        (ui->palette ? mix_rgb(C_MUTED, C_TEXT, 140) : 0xffc9ced5u)
#define C_DIRTY_TEXT      (ui->palette ? mix_rgb(C_TEXT, C_ACCENT, 128) : 0xff9fb8c7u)
#define C_DIAGNOSTIC_BG   0xff0c1016u
#define C_DIAGNOSTIC_TEXT 0xffe8ecf1u

typedef struct { int x, y, w, h; } pb;

static pb cbox(rl_ui *ui) {
    return ui->popup ? (pb){ ui->pop_x, ui->pop_y, ui->pop_w, ui->pop_h } : (pb){ 0, 0, RL_UI_W, RL_UI_H };
}

/* the console's first frame (no title) and its last ("Rebooting…"): the logo and wordmark over a
 * segmented rule, centred, with the title and the text under them */
void rl_ui_message(rl_ui *ui, const char *title, const char *text) {
    ui_state_message(ui, title, text);
    ui->nhits = 0;
    pb c = cbox(ui);
    if (ui->popup) {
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
    if (!touch(ui, x, y, size, size, mix(mix(6, (uint64_t)(uint32_t)kind << 32 | (uint32_t)level), color))) return;
    const ui_box c = ui->clip;
    for (int dy = 0; dy < size; dy++) {
        if (y + dy < c.y0 || y + dy >= c.y1) continue;
        uint32_t *row = ui->px + (size_t)(y + dy) * RL_UI_W;
        for (int dx = 0; dx < size; dx++) {
            if (x + dx < c.x0 || x + dx >= c.x1) continue;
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
    uint32_t bg = 0, fg, side;
    if (dim && active) { bg = C_DIM_BG; fg = C_DIM_ACCENT; side = ui->palette ? fg : 0xff2a5570u; }
    else if (dim) { fg = C_DIM_TEXT; side = 0x18ffffffu; }
    else if (active && rail_focus) { bg = C_ACCENT; fg = C_ACCENT_INK; side = C_ACCENT_INK; }
    else if (active) { bg = C_ACCENT_DEEP; fg = C_ACCENT; side = C_ACCENT; }
    else { fg = C_MUTED; side = C_LINE; }
    if (bg) cut_fill(ui, r.x, r.y, r.w, r.h, TILE_CUT, bg);
    if (active) rl_ui_rect(ui, r.x, r.y + TILE_CUT, 5, r.h - TILE_CUT, 0, side);
    else rl_ui_rect(ui, r.x, r.y + 34, 2, r.h - 68, 0, side);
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
    int inset = STYLE(title_from) >> 24 ? 16 : 0;
    y -= 34;
    if (s->head.note && *s->head.note) {
        int nw = rl_ui_text_width(ui, RL_FONT_STRONG, s->head.note) + 44, nh = 60;
        int nx = tend - nw, ny = y + 34 + (74 - nh) / 2;
        cut_fill(ui, nx, ny, nw, nh, TILE_CUT, s->head.note_failed ? C_FAIL : C_ACCENT);
        rl_ui_text(ui, RL_FONT_STRONG, nx + 22, ny + (nh - 48) / 2 + 2, s->head.note,
                   s->head.note_failed ? ORIGINAL.color[RL_PAL_ACCENT_INK] : C_ACCENT_INK);
        tend = nx - 22;
    }
    if (s->head.status && *s->head.status) {
        /* half the width at most, or what a short title leaves free */
        int sw = rl_ui_text_width(ui, RL_FONT_SMALL, s->head.status), max = pw / 2;
        int spare = tend - px - (s->head.title ? rl_ui_text_width(ui, RL_FONT_DISPLAY, s->head.title) : 0) - 2 * inset - 22;
        if (spare > max) max = spare;
        if (sw > max) sw = max;
        text_fit(ui, RL_FONT_SMALL, tend - sw, y + 54, s->head.status, sw, C_MUTED);
        tend -= sw + 22;
    }
    uint32_t tc = title_band(ui, px, y + 30, tend - px, 80, C_TEXT);
    text_fit(ui, RL_FONT_DISPLAY, px + inset, y + 34, s->head.title, tend - px - 2 * inset, tc);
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
        else if (STYLED(BEVEL)) bevel(ui, r.x, r.y, r.w, r.h, 0);
        rl_ui_rect(ui, r.x, r.y + 24, 2, r.h - 48, 0, danger ? 0x55ff6b6bu : 0x30ffffffu);
    }
}

static void draw_hero(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    cut_fill(ui, r.x, r.y, r.w, r.h, 16, focused ? C_PANE_SEL : C_PANE_TILE);
    if (focused) {
        cut_outline(ui, r.x, r.y, r.w, r.h, 16, 2, C_ACCENT);
        rl_ui_rect(ui, r.x, r.y + 16, 6, r.h - 16, 0, C_ACCENT);
    } else {
        cut_edge(ui, r.x, r.y, r.w, r.h, 16, 1, 0x18ffffff, 0);
    }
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

static void draw_reading(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    int slim = it->kind == RL_ITEM_ROW, size = slim ? 24 : 30;
    if (!slim) row_shell(ui, r, focused, 0);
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

/* the label and the value on one line, the detail under them, the bar at the foot */
static void draw_meter(rl_ui *ui, const rl_ui_item *it, pb r) {
    cut_fill(ui, r.x, r.y, r.w, r.h, TILE_CUT, C_PANE_TILE);
    if (STYLED(BEVEL)) bevel(ui, r.x, r.y, r.w, r.h, 0);
    int lh = rl_ui_line_height(ui, RL_FONT_STRONG), sh = rl_ui_line_height(ui, RL_FONT_SMALL), bh = 8;
    int bar = it->max > it->min;
    int th = lh + (it->detail || bar ? sh - 4 : 0) + (bar ? bh : 0), ty = r.y + (r.h - th) / 2 - (bar ? 4 : 0);
    int lx = r.x + 18, rx = r.x + r.w - 20;
    if (it->icon) {
        cut_fill(ui, lx, r.y + (r.h - 48) / 2, 48, 48, 8, C_PANE_CHIP);
        rl_icon(ui, it->icon, lx + 10, r.y + (r.h - 28) / 2, 28, it->level, C_ACCENT);
        lx += 48 + 16;
    }
    const char *label = it->label ? it->label : "";
    int lw = rl_ui_text_width(ui, RL_FONT_SMALL, label), lmax = (rx - lx) / 2;
    if (lw > lmax) lw = lmax;
    text_fit(ui, RL_FONT_SMALL, lx, ty + (lh - sh) / 2 + 1, label, lw, C_MUTED);
    int vw = it->value ? rl_ui_text_width(ui, RL_FONT_STRONG, it->value) : 0, vmax = rx - lx - lw - 14;
    if (vw > vmax) vw = vmax;
    if (vw > 0) text_fit(ui, RL_FONT_STRONG, rx - vw, ty, it->value, vw, C_TEXT);
    if (it->detail) text_fit(ui, RL_FONT_SMALL, lx, ty + lh - 4, it->detail, rx - lx, C_MUTED);
    if (bar) {
        int w = rx - lx, by = ty + th - bh + 2;
        int p = it->pos < it->min ? it->min : it->pos > it->max ? it->max : it->pos;
        int fill = (int)(((int64_t)p - it->min) * w / ((int64_t)it->max - it->min));
        rl_ui_rect(ui, lx, by, w, bh, 2, C_OFF);
        if (fill > 0) rl_ui_rect(ui, lx, by, fill < bh ? bh : fill, bh, 2, it->dot ? it->dot : C_ACCENT);
    }
}

static void draw_alert(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    uint32_t lc = C_DANGER;
    rl_ui_rect(ui, r.x, r.y, r.w, r.h, 4, C_DIAGNOSTIC_BG);
    if (focused) {
        rl_ui_outline(ui, r.x, r.y, r.w, r.h, 4, 2, C_ACCENT);
        rl_ui_rect(ui, r.x + 2, r.y + 3, 4, r.h - 6, 2, lc);
    }
    int bw = chip_width(ui, "ERR", r.w);
    chip(ui, r.x + 12, r.y + (r.h - 34) / 2, bw, "ERR", lc, C_DIAGNOSTIC_BG);
    int cx = rl_ui_text_width(ui, RL_FONT_DISPLAY, "›"), tx = r.x + r.w - 12 - cx;
    rl_ui_text(ui, RL_FONT_DISPLAY, tx, r.y + (r.h - rl_ui_line_height(ui, RL_FONT_DISPLAY)) / 2, "›", focused ? C_ACCENT : C_DIAGNOSTIC_TEXT);
    int tw = it->value ? rl_ui_text_width(ui, RL_FONT_SMALL, it->value) : 0;
    if (it->value) rl_ui_text(ui, RL_FONT_SMALL, tx - 14 - tw, r.y + (r.h - 37) / 2 + 1, it->value, C_DIAGNOSTIC_TEXT);
    int lx = r.x + 12 + bw + 12;
    text_fit(ui, RL_FONT_SMALL, lx, r.y + (r.h - 37) / 2 + 1, it->label, tx - tw - 28 - lx, 0xffffb4b4u);
}

static void draw_log(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    int lvl = it->level;
    uint32_t lc = lvl == 2 ? C_DANGER : lvl == 1 ? RL_UI_DOT_AMBER : C_LOG_BG;
    uint32_t tc = lvl == 2 ? 0xffffb4b4u : lvl == 1 ? 0xffffd98au : C_LOG_TEXT;
    if (lvl) {   /* on its own dark ground: a theme's card may be light */
        rl_ui_rect(ui, r.x, r.y + 1, r.w, r.h - 2, 3, C_DIAGNOSTIC_BG);
        rl_ui_rect(ui, r.x, r.y + 1, r.w, r.h - 2, 3, lvl == 2 ? 0x30e5484du : 0x22ffb020u);
    }
    if (focused) rl_ui_outline(ui, r.x, r.y + 1, r.w, r.h - 2, 3, 2, C_ACCENT);
    int mh = rl_ui_line_height(ui, RL_FONT_MONO), ty = r.y + (r.h - mh) / 2 + 1;
    const char *tag = lvl == 2 ? "ERR" : lvl == 1 ? "WRN" : "INF";
    int bw = rl_ui_text_width(ui, RL_FONT_MONO, tag) + 16;
    rl_ui_rect(ui, r.x + 10, r.y + 6, bw, r.h - 12, 3, lc);
    rl_ui_text(ui, RL_FONT_MONO, r.x + 18, ty, tag, lvl ? ORIGINAL.color[RL_PAL_ACCENT_INK] : C_TEXT);
    int tx = r.x + 10 + bw + 14;
    if (it->value && *it->value) {
        rl_ui_text(ui, RL_FONT_MONO, tx, ty, it->value, lvl ? C_DIAGNOSTIC_TEXT : C_FAINT_TEXT);
        tx += rl_ui_text_width(ui, RL_FONT_MONO, it->value) + 16;
    }
    text_fit(ui, RL_FONT_MONO, tx, ty, it->label, r.x + r.w - 14 - tx, tc);
}

static void pane_row(rl_ui *ui, const rl_ui_item *it, pb r, int focused) {
    ui->ctl.w = 0;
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
    if (it->kind == RL_ITEM_LIVE || it->kind == RL_ITEM_ROW) { draw_reading(ui, it, r, focused); return; }
    if (it->kind == RL_ITEM_METER) { draw_meter(ui, it, r); return; }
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
        ui->ctl = (ui_hit){ rx - vw - 16, r.y, aw + 32, r.h, { .part = RL_UI_PREV } };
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
        ui->ctl = (ui_hit){ bx - TRACK_PAD, r.y, bw + 2 * TRACK_PAD, r.h, { .part = RL_UI_TRACK } };
        if (STYLED(TRACKBAR)) {
            int gy = r.y + r.h / 2 - 3, tx = bx + fill - 11, ty = r.y + (r.h - 40) / 2;
            rl_ui_rect(ui, bx, gy, bw, 6, 3, C_OFF);
            edge(ui, bx, gy, bw, 6, 3, 1, C_MUTED, 1);
            for (int t = 0; t <= 4; t++) rl_ui_rect(ui, bx + t * (bw - 2) / 4, ty + 46, 2, 8, 0, C_MUTED);
            rl_ui_rect(ui, tx, ty, 22, 40, 5, STYLE(thumb));
            edge(ui, tx, ty, 22, 40, 5, 2, focused ? C_ACCENT : STYLE(field_edge), 0);
        } else {
            for (int k = 0; k <= 10; k++)
                rl_ui_rect(ui, bx + k * (bw - 2) / 10, by + sbh + 6, 2, k % 5 ? 6 : 12, 0, 0x40ffffffu);
            rl_ui_rect(ui, bx, by, bw, sbh, 2, C_OFF);
            if (fill > 0) rl_ui_rect(ui, bx, by, fill, sbh, 2, C_ACCENT);
            rl_ui_rect(ui, bx + fill - 7, by + sbh / 2 - 20, 14, 40, 3, focused ? C_ACCENT : C_LOG_TEXT);
            rl_ui_rect(ui, bx + fill - 1, by + sbh / 2 - 10, 2, 20, 0, C_ACCENT_INK);
        }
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
    cut_edge(ui, r.x, r.y, r.w, r.h, 14, 2, dirty ? C_ACCENT : C_LINE, 0);
    if (focused) brackets(ui, r.x - 6, r.y - 6, r.w + 12, r.h + 12, 28, 3, C_ACCENT);
    dot(ui, r.x + 26, r.y + (r.h - 20) / 2, dirty ? (focused ? C_ACCENT_INK : C_ACCENT) : C_MUTED);
    int lw = rl_ui_text(ui, RL_FONT_STRONG, r.x + 56, r.y + (r.h - lh) / 2 + 2, it->label, fg);
    int vw = rl_ui_text_width(ui, RL_FONT_STRONG, it->value);
    if (it->detail) text_fit(ui, RL_FONT_SMALL, r.x + 78 + lw, r.y + (r.h - 37) / 2,
                             it->detail, r.w - 120 - lw - vw, dirty && !focused ? C_DIRTY_TEXT : fg);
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
    case RL_ITEM_METER: return P_METER;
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
    case RL_ITEM_METER: return P_METER_GAP;
    default: return P_ROW_GAP;
    }
}

static int strip_item(int kind) { return kind == RL_ITEM_FILTER; }

static int next_row(const rl_ui_item *items, int n, int i) {
    int kind = items[i++].kind;
    if (kind == RL_ITEM_HERO) while (i < n && items[i].kind == kind) i++;
    if (kind == RL_ITEM_METER && i < n && items[i].kind == kind) i++;   /* two side by side */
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

/* whether the list may stay scrolled to `first`: the target's row still shows. Under the pointer
 * it must not move, or the pointer would be on another row each time. */
static int stays(const rl_ui_item *items, int n, int first, int target, int height) {
    int i = 0, used = 0;
    while (i < n && i < first) i = next_row(items, n, i);
    if (i != first || target < first) return 0;
    for (; i < n; i = next_row(items, n, i)) {
        used += item_h(&items[i]);
        if (next_row(items, n, i) > target) return used <= height;
        used += item_gap(&items[i]);
    }
    return 0;
}

static const char *pane_keys(const rl_ui_item *it) {
    switch (it->kind) {
    case RL_ITEM_HERO:
    case RL_ITEM_LIVE: return it->keys;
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
    edge(ui, x, y, w, h, 3, 1, C_MUTED, 0);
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

static void draw_strip(rl_ui *ui, const rl_ui_item *items, int n, pb r, int sel, int focus, int at) {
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
        ui_hit_add(ui, x, y, w, h, RL_UI_ITEM, at + i);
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
        if (it->keys) fprintf(f, "keys\t%s\n", it->keys);
    }
#undef TXT_OF
    fclose(f);
}
#endif

int rl_ui_pane_more(rl_ui *ui) { return ui->pane_more; }

static void pane_draw(rl_ui *ui, const rl_ui_screen *s) {
    pb c = cbox(ui);
    part(ui);
    ui->nhits = 0;                   /* per pass: the pane is drawn more than once */
    console_card(ui, c.x, c.y, c.w, c.h);
    ui_hit_add(ui, c.x, c.y, c.w, c.h, RL_UI_CARD, 0);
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

    cut_fill(ui, rail.x, rail.y, rail.w, rail.h, 18, C_RAIL);
    cut_edge(ui, rail.x, rail.y, rail.w, rail.h, 18, 1, C_LINE, 1);
    part(ui);
    draw_status_bar(ui, s, c);
    for (int i = 0; i < s->ntabs && i < 8; i++) {
        pb t = { rail.x + 10, rail.y + 12 + i * (TAB_H + TAB_GAP), rail.w - 20, TAB_H };
        if (t.y + t.h > rail.y + rail.h - 8) break;
        part(ui);
        draw_tab(ui, &s->tabs[i], t, i == s->tab, s->focus == 0, s->dim_rail);
        ui_hit_add(ui, t.x, t.y, t.w, t.h, RL_UI_TAB, i);   /* also from a page over the rail */
        if (ui->pointing && ui->hover.zone == RL_UI_TAB && ui->hover.index == i)
            cut_outline(ui, t.x, t.y, t.w, t.h, TILE_CUT, 3, C_ACCENT);
    }

    part(ui);
    draw_head(ui, s, title_y, px, pw);
    ui->row_box_ok = 0;
    int n = rows - pin;
    int sel = s->focus && !s->scroll ? s->sel : -1;
    int target = sel >= n ? n - 1 : sel;
    int first = s->scroll ? 0 : first_visible(s->items, n, target, bottom - top);
    for (int k = s->scroll && s->focus ? s->sel : 0; k > 0; k--) {
        int next = first < n ? next_row(s->items, n, first) : n;
        if (next >= n) break;
        first = next;
    }
    /* rows hidden below: a marker under the last row shown says how many, in room kept for it */
    int mark_h = rl_ui_line_height(ui, RL_FONT_SMALL) + 8;
    if (!rows_fit(s->items, n, first, bottom - top)) {
        bottom -= mark_h;
        if (!s->scroll) first = first_visible(s->items, n, target, bottom - top);
    }
    if (ui->pointing && !rows_fit(s->items, n, 0, bottom - top) &&
        stays(s->items, n, ui->scroll_first, target, bottom - top)) first = ui->scroll_first;
    ui->scroll_first = first;
    int y = top, end = top, more = 0;
    for (int i = first; i < n;) {
        const rl_ui_item *it = &s->items[i];
        int k = next_row(s->items, n, i) - i;
        part(ui);
        if (it->kind == RL_ITEM_HERO) {
            int h = item_h(it);
            if (y + h > bottom) { more = n - i; break; }
            int tw = (pw - P_HERO_GAP * (k - 1)) / k;
            for (int j = 0; j < k; j++) {
                pb r = { px + j * (tw + P_HERO_GAP), y, tw, h };
                part(ui);
                draw_hero(ui, &s->items[i + j], r, i + j == sel);
                if (selectable(&s->items[i + j])) ui_hit_add(ui, r.x, r.y, r.w, r.h, RL_UI_ITEM, i + j);
            }
            end = y + h;
            y += h + item_gap(it);
            i += k;
            continue;
        }
        if (it->kind == RL_ITEM_METER) {
            if (y + P_METER > bottom) { more = n - i; break; }
            int tw = (pw - P_METER_GAP * (k - 1)) / k;
            for (int j = 0; j < k; j++) {
                part(ui);
                draw_meter(ui, &s->items[i + j], (pb){ px + j * (tw + P_METER_GAP), y, tw, P_METER });
            }
            end = y + P_METER;
            y = end + P_METER_GAP;
            i += k;
            continue;
        }
        if (strip_item(it->kind)) {
            if (y + P_STRIP > bottom) { more = n - i; break; }
            pb r = { px, y, pw, P_STRIP };
            draw_strip(ui, it, k, r, sel - i, s->focus, i);
            end = y + P_STRIP;
            y += P_STRIP + P_STRIP_GAP;
            i += k;
            continue;
        }
        int h = item_h(it);
        if (y + h > bottom) { more = n - i; break; }
        pb r = { px, y, pw, h };
        pane_row(ui, it, r, i == sel && s->focus == 1);
        if (selectable(it)) hit_row(ui, r.x, r.y, r.w, r.h, i);
        end = y + h;
        y += h + item_gap(it);
        i++;
    }
    ui->pane_more = more;
    part(ui);
    if (more) {
        char m[32];
        snprintf(m, sizeof m, "···  %d more", more);
        rl_ui_text(ui, RL_FONT_SMALL, px + (pw - rl_ui_text_width(ui, RL_FONT_SMALL, m)) / 2, end + 6, m, C_ACCENT);
    }
    if (first > 0) rl_ui_text(ui, RL_FONT_SMALL, px + pw / 2, top - 28, "···", C_MUTED);
    for (int i = n, py = pin_y; i < rows; i++) {
        const rl_ui_item *it = &s->items[i];
        pb r = { px, py, pw, item_h(it) };
        part(ui);
        pane_row(ui, it, r, i == sel && s->focus == 1);
        if (selectable(it)) hit_row(ui, r.x, r.y, r.w, r.h, i);
        py += r.h + item_gap(it);
    }
    if (bar_index >= 0) {
        pb r = { px, bar_y, pw, P_BAR };
        part(ui);
        draw_bar(ui, &s->items[bar_index], r, sel == bar_index && s->focus == 1);
        ui_hit_add(ui, r.x, r.y, r.w, r.h, RL_UI_ITEM, bar_index);
    }
    ui_row_box(ui, sel);
    char line[400];
    if (s->focus == 0) {
        int enter = s->scroll ? more > 0 : rl_ui_move(s->items, s->n, 0, 0) >= 0;
        snprintf(line, sizeof line, "UP DOWN  categories   ·   %sBACK  close", enter ? "OK  open   ·   " : "");
    } else if (s->scroll) {
        snprintf(line, sizeof line, "UP DOWN  scroll%s%s", s->hint && *s->hint ? "   ·   " : "", s->hint ? s->hint : "");
    } else {
        const char *k = sel >= 0 && sel < s->n ? pane_keys(&s->items[sel]) : NULL;
        if (k && s->hint && *s->hint) snprintf(line, sizeof line, "%s   ·   %s", k, s->hint);
        else snprintf(line, sizeof line, "%s", k ? k : s->hint ? s->hint : "");
    }
    part(ui);
    rl_ui_rect(ui, c.x + PAD, keys, c.w - 2 * PAD, 1, 0, C_LINE);
    /* clear of the card's corner marks (44 px arms from 8 px in) */
    hint_line(ui, c.x + 66, keys + (FOOT_H - 16 - rl_ui_line_height(ui, RL_FONT_SMALL)) / 2 + 1, c.w - 132, line);
}

void rl_ui_pane(rl_ui *ui, const rl_ui_screen *s) {
    pb c = cbox(ui);
    ui_state_pane(ui, s);
#ifdef RL_HOST
    pane_text(s);
#endif
    const ui_box all = { c.x, c.y, c.x + c.w, c.y + c.h };
    memcpy(ui->was, ui->part, sizeof ui->was);
    ui->nwas = ui->nparts;
    ui->nparts = 0;
    ui->in_pane = ui->rec = 1;
    pane_draw(ui, s);
    ui->rec = 0;
    ui_box dirty[UI_DAMAGE] = { all };
    int n = 1;
    if (ui->pane_ok && !ui->direct && ui->nparts < UI_PARTS && ui->nwas < UI_PARTS) {
        n = 0;
        /* in order, so what is equal is also drawn in the same order; another page has other rows,
         * and those without a counterpart changed */
        int np = ui->nparts, nw = ui->nwas;
        for (int i = 0; i < np || i < nw; i++) {
            const ui_part *a = i < np ? &ui->part[i] : NULL, *b = i < nw ? &ui->was[i] : NULL;
            if (a && b && a->hash == b->hash) continue;
            box_add(dirty, &n, box_cut(box_join(a ? a->box : (ui_box){ 0 }, b ? b->box : (ui_box){ 0 }), all));
        }
    }
    const ui_box clip = ui->clip;
    for (int i = 0; i < n; i++) {
        ui->clip = dirty[i];
        ui_damage(ui, dirty[i]);
        pane_draw(ui, s);
    }
    ui->clip = clip;
    ui->in_pane = 0;
    ui->pane_ok = 1;
}

/* ---- the overlays ------------------------------------------------------- */

static void restore(rl_ui *ui, const uint32_t *save, pb r) {
    if (!touch(ui, r.x, r.y, r.w, r.h, 0)) return;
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
        if (*p == '\n') { out[lines++][0] = 0; p++; continue; }
        const char *nl = strchr(p, '\n');
        int avail = nl ? (int)(nl - p) : (int)strlen(p);
        int take = avail > 159 ? 159 : avail;
        /* never cut inside a character: its bytes are one 0xxxxxxx then 10xxxxxx each */
        while (take > 1 && ((unsigned char)p[take] & 0xc0) == 0x80) take--;
        char buf[160];
        for (;;) {
            memcpy(buf, p, (size_t)take);
            buf[take] = 0;
            if (rl_ui_text_width(ui, font, buf) <= max_w) break;
            char *sp = strrchr(buf, ' ');
            if (!sp) {
                if (take <= 1) break;
                take--;
                while (take > 1 && ((unsigned char)p[take] & 0xc0) == 0x80) take--;
                continue;
            }
            take = (int)(sp - buf);
            if (take <= 0) break;
        }
        /* one character wider than the line keeps it whole, as fit_bytes does, rather than a byte of it. Only
         * a complete sequence: a stray continuation byte or a truncated one is one byte, not the rest of the line */
        if (take == 1) {
            unsigned char lead = (unsigned char)p[0];
            int want = lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : lead >= 0xc0 ? 2 : 1;
            int k = 1;
            while (k < want && k < avail && k < 159 && ((unsigned char)p[k] & 0xc0) == 0x80) k++;
            if (k == want) take = k;
        }
        memcpy(out[lines], p, (size_t)take);
        out[lines][take] = 0;
        lines++;
        p += take;
        while (*p == ' ') p++;
        if (*p == '\n') p++;
    }
    *n = lines;
    return lines;
}

/* A modal takes the pointer in every app; one already resting somewhere does not choose. Returns
 * what modal_end restores. */
static int modal_begin(rl_ui *ui) {
    int was = ui->pointer;
    ui->pointer = 1;
    ui_pointer_anchor(ui);
    ui_touch_cancel(ui);             /* a trigger pulled before the modal must not answer it */
    return was;
}

static void modal_end(rl_ui *ui, int was) {
    ui->pointer = was;
    ui->nhits = 0;
    ui_pointer_anchor(ui);           /* the hover was on the modal's targets */
}

/* The next key, the pointer turned into one: a choice sets *sel (clicked: OK), a click off the
 * card is Back. */
static int modal_key(rl_ui *ui, int *sel) {
    int k = rl_ui_key(ui, -1);
    if (k != RL_UI_POINT && k != RL_UI_CLICK) return k;
    rl_ui_target t = rl_ui_hit(ui);
    if (t.zone == RL_UI_ITEM) {
        *sel = t.index;
        return k == RL_UI_CLICK ? RL_UI_OK : RL_UI_NONE;
    }
    return k == RL_UI_CLICK && t.zone == RL_UI_NOWHERE ? RL_UI_BACK : RL_UI_NONE;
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
    int pointer = modal_begin(ui);
    for (;;) {
        restore(ui, base, box);
        uint32_t tone = danger ? C_DANGER : C_ACCENT;
        ui->nhits = 0;
        ui_hit_add(ui, x, y, w, h, RL_UI_CARD, 0);
        cut_fill(ui, x, y, w, h, CARD_CUT, C_MODAL);
        if (danger) cut_outline(ui, x, y, w, h, CARD_CUT, 2, 0x99ff6b6bu);
        else cut_edge(ui, x, y, w, h, CARD_CUT, 2, C_CARD_EDGE, 0);
        cut_accent(ui, x, y, w, h, CARD_CUT, 3, tone);
        /* the title in the display face while it fits, as page titles are; else the body's bold. A danger
         * question keeps the palette's text color: no band whose ink a theme sets */
        int big = rl_ui_text_width(ui, RL_FONT_DISPLAY, title) <= w - 80;
        rl_ui_text(ui, big ? RL_FONT_DISPLAY : RL_FONT_STRONG, x + 40, big ? y + 16 : y + 44, title,
                   danger ? C_TEXT : title_band(ui, x + 8, y + 20, w - 16, 80, C_TEXT));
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
            if (sel) cut_outline(ui, bxx[i], by, bw, bh, 16, 3, i == 0 ? tone : C_MUTED);
            else cut_edge(ui, bxx[i], by, bw, bh, 16, 2, i == 0 ? tone : C_MUTED, 0);
            int lw = rl_ui_text_width(ui, RL_FONT_STRONG, labels[i]);
            uint32_t ink = !sel ? (i == 0 ? (danger ? C_DANGER : C_ACCENT) : C_TEXT)
                               : fill ? (danger ? 0xffffffffu : C_ACCENT_INK) : C_ACCENT;
            rl_ui_text(ui, RL_FONT_STRONG, bxx[i] + (bw - lw) / 2, by + (bh - 48) / 2 + 2, labels[i], ink);
            ui_hit_add(ui, bxx[i], by, bw, bh, RL_UI_ITEM, i);
        }
        ui_state_dialog(ui, title, text, ok, alt, danger, focus);
        rl_ui_present(ui);
        int k = modal_key(ui, &focus);
        if (k == RL_UI_LEFT) focus = 0;
        if (k == RL_UI_RIGHT) focus = 1;
        if (k == RL_UI_OK || k == RL_UI_BACK || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            modal_end(ui, pointer);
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

/* All of text, wrapped at spaces where it can and anywhere where it cannot, and broken at its own
 * newlines (a paragraph keeps its empty lines); start[i] and len[i] are line i's bytes. Returns the
 * line count, DETAIL_LINES at most. */
static int wrap_all(rl_ui *ui, int font, const char *text, int max_w, int *start, int *len) {
    int n = 0, at = 0, total = (int)strlen(text);
    while (at < total && n < DETAIL_LINES) {
        if (text[at] == '\n') { start[n] = at; len[n++] = 0; at++; continue; }
        int room = total - at;
        const char *nl = memchr(text + at, '\n', (size_t)room);
        int para = nl ? (int)(nl - (text + at)) : room;
        int take = fit_bytes(ui, font, text + at, para, max_w);
        if (take < para) {
            int sp = take;
            while (sp > 1 && text[at + sp] != ' ') sp--;
            if (text[at + sp] == ' ' && sp > 0) take = sp;
        }
        start[n] = at;
        len[n++] = take;
        at += take;
        while (at < total && text[at] == ' ') at++;
        if (at < total && text[at] == '\n') at++;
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
    int pointer = modal_begin(ui), inside = 0;
    for (;;) {
        restore(ui, base, box);
        uint32_t tone = level == 2 ? C_DANGER : level == 1 ? RL_UI_DOT_AMBER : C_ACCENT;
        ui->nhits = 0;
        ui_hit_add(ui, x, y, w, h, RL_UI_ITEM, 0);   /* a click on the card is OK */
        cut_fill(ui, x, y, w, h, CARD_CUT, level ? C_DIAGNOSTIC_BG : C_MODAL);
        cut_outline(ui, x, y, w, h, CARD_CUT, 2, level == 2 ? 0x99ff6b6bu : level == 1 ? RL_UI_DOT_AMBER : C_CARD_EDGE);
        cut_accent(ui, x, y, w, h, CARD_CUT, 3, tone);
        text_fit(ui, RL_FONT_STRONG, x + pad, y + 30, title, w - 2 * pad,
                 level ? tc : title_band(ui, x + 8, y + 20, w - 16, 64, tc));
        rl_ui_rect(ui, x + pad, y + 92, w - 2 * pad, 1, 0, C_LINE);
        rl_ui_rect(ui, x + pad, y + 91, 96, 3, 0, level == 2 ? C_DANGER : level == 1 ? RL_UI_DOT_AMBER : C_ACCENT);
        for (int i = 0; i < vis && first + i < n; i++) {
            char buf[256];
            int k = len[first + i] < 255 ? len[first + i] : 255;
            memcpy(buf, text + start[first + i], (size_t)k);
            buf[k] = 0;
            rl_ui_text(ui, RL_FONT_MONO, x + pad, top + i * lh, buf,
                       level ? C_DIAGNOSTIC_TEXT : C_LOG_TEXT);
        }
        char hint[96];
        if (n > vis) snprintf(hint, sizeof hint, "UP DOWN  scroll   ·   OK  close   ·   %d-%d of %d", first + 1,
                              first + vis < n ? first + vis : n, n);
        else snprintf(hint, sizeof hint, "OK  close");
        hint_line(ui, x + pad, hint_y, w - 2 * pad, hint);
        ui_state_detail(ui, title, text, first, n);
        rl_ui_present(ui);
        int k = modal_key(ui, &inside);
        if (k == RL_UI_UP && first > 0) first--;
        if (k == RL_UI_DOWN && first + vis < n) first++;
        if (k == RL_UI_OK || k == RL_UI_BACK || k == RL_UI_LEFT || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            modal_end(ui, pointer);
            return k == RL_UI_EXIT ? -1 : k == RL_UI_OK ? 1 : 0;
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
    int pointer = modal_begin(ui);
    for (;;) {
        if (sel < start) start = sel;
        if (sel >= start + vis) start = sel - vis + 1;
        restore(ui, base, box);
        ui->nhits = 0;
        ui_hit_add(ui, x, y, w, h, RL_UI_CARD, 0);
        cut_fill(ui, x, y, w, h, 22, C_MODAL);
        cut_edge(ui, x, y, w, h, 22, 2, C_CARD_EDGE, 0);
        cut_accent(ui, x, y, w, h, 22, 3, C_ACCENT);
        /* the setting's name in the tabs' small capitals, if they fit; else as written */
        char caps[64];
        capitals(caps, sizeof caps, title);
        int label = rl_ui_text_width(ui, RL_FONT_LABEL, caps) <= w - 64;
        text_fit(ui, label ? RL_FONT_LABEL : RL_FONT_SMALL, x + 32, y + (label ? 14 : 12), label ? caps : title, w - 64, C_ACCENT);
        for (int j = 0; j < vis && start + j < n; j++) {
            int i = start + j, oy = y + 16 + 37 + j * rowh;
            ui_hit_add(ui, x + 12, oy, w - 24, rowh - 6, RL_UI_ITEM, i);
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
        int k = modal_key(ui, &sel);
        if (k == RL_UI_UP) sel = (sel - 1 + n) % n;
        else if (k == RL_UI_DOWN) sel = (sel + 1) % n;
        else if (k == RL_UI_OK || k == RL_UI_RIGHT || k == RL_UI_BACK || k == RL_UI_LEFT || k == RL_UI_EXIT) {
            free(base);
            ui_state_modal_end(ui);
            modal_end(ui, pointer);
            return k == RL_UI_EXIT ? -2 : k == RL_UI_OK || k == RL_UI_RIGHT ? sel : -1;
        }
    }
}

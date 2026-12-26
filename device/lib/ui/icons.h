/* SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef RL_ICONS_H
#define RL_ICONS_H

#include <string.h>

enum rl_ui_icon {
    RL_ICON_NONE, RL_ICON_HOME, RL_ICON_APPS, RL_ICON_SETTINGS, RL_ICON_SYSTEM, RL_ICON_WIFI,
    RL_ICON_CAST, RL_ICON_SIGNAL, RL_ICON_ROUTER, RL_ICON_DEVICES, RL_ICON_LOGS, RL_ICON_FAULT,
    RL_ICON_PERSON, RL_ICON_DISPLAY, RL_ICON_PICTURE, RL_ICON_REBOOT, RL_ICON_DISABLE,
    RL_ICON_UNINSTALL, RL_ICON_INFO, RL_ICON_CLOCK, RL_ICON_STORAGE, RL_ICON_TAG, RL_ICON_CPU,
    RL_ICON_MEMORY, RL_ICON_THERMOMETER, RL_ICON_BATTERY, RL_ICON_FAN,
};

static inline int rl_ui_icon_named(const char *name) {
    static const struct { const char *name; int icon; } glyphs[] = {
        { "signal", RL_ICON_SIGNAL }, { "router", RL_ICON_ROUTER }, { "wifi", RL_ICON_WIFI },
        { "cast", RL_ICON_CAST }, { "display", RL_ICON_DISPLAY }, { "picture", RL_ICON_PICTURE },
        { "person", RL_ICON_PERSON }, { "devices", RL_ICON_DEVICES }, { "fault", RL_ICON_FAULT },
        { "settings", RL_ICON_SETTINGS },
    };
    for (size_t i = 0; i < sizeof glyphs / sizeof glyphs[0]; i++)
        if (name && !strcmp(name, glyphs[i].name)) return glyphs[i].icon;
    return RL_ICON_NONE;
}

/* The drawings sit on a 24-unit grid with a 2-unit stroke, square ends, mitred joins and boxes
 * whose corners are cut at 45 degrees, as the web app's icons are. Every stroke runs
 * horizontally, vertically or at 45 degrees: that is the look, and it keeps square roots out,
 * since core.display draws these inside dji_glasses and links no libm. */
#define ICON_HALF 1.0f
#define ICON_SQRT2 1.41421356f

static inline float icon_d2(float x, float y) { return x * x + y * y; }
static inline float icon_abs(float v) { return v < 0 ? -v : v; }
static inline float icon_min(float a, float b) { return a < b ? a : b; }

static inline int icon_box(float x, float y, float x0, float y0, float x1, float y1) {
    return x >= x0 && x < x1 && y >= y0 && y < y1;
}

/* Length and unit direction of a horizontal, vertical or 45-degree step. */
static inline float icon_dir(float dx, float dy, float *ux, float *uy) {
    float ax = icon_abs(dx), ay = icon_abs(dy), len = ax > ay ? ax : ay;
    if (ax > 0 && ay > 0) len *= ICON_SQRT2;
    *ux = dx / len, *uy = dy / len;
    return len;
}

/* How far a stroke reaches past a corner to close its mitre: half the stroke times tan(turn/2). */
static inline float icon_mitre(float ux, float uy, float vx, float vy) {
    float c = ux * vx + uy * vy;
    return c > 0.9f ? 0 : c > 0.5f ? 0.41421356f * ICON_HALF : ICON_HALF;
}

/* An open polyline of (x, y) pairs: square ends, mitred corners. */
static inline int icon_path(float x, float y, const float *p, int n) {
    for (int i = 0; i + 1 < n; i++) {
        const float *a = p + 2 * i;
        float ux, uy, vx, vy, len = icon_dir(a[2] - a[0], a[3] - a[1], &ux, &uy);
        float before = ICON_HALF, after = ICON_HALF;
        if (i > 0) icon_dir(a[0] - a[-2], a[1] - a[-1], &vx, &vy), before = icon_mitre(vx, vy, ux, uy);
        if (i + 2 < n) icon_dir(a[4] - a[2], a[5] - a[3], &vx, &vy), after = icon_mitre(ux, uy, vx, vy);
        float along = (x - a[0]) * ux + (y - a[1]) * uy, across = (x - a[0]) * uy - (y - a[1]) * ux;
        if (along >= -before && along <= len + after && icon_abs(across) <= ICON_HALF) return 1;
    }
    return 0;
}

/* Distance inside a box whose corners are cut by tl, tr, br, bl (0: square), measured to its
 * outline with mitred corners: the outline's stroke is |d| <= ICON_HALF. */
static inline float icon_cut4(float x, float y, float x0, float y0, float x1, float y1,
                              float tl, float tr, float br, float bl) {
    float l = x - x0, r = x1 - x, t = y - y0, b = y1 - y;
    float d = icon_min(icon_min(l, r), icon_min(t, b));
    if (tl > 0) d = icon_min(d, (l + t - tl) / ICON_SQRT2);
    if (tr > 0) d = icon_min(d, (r + t - tr) / ICON_SQRT2);
    if (br > 0) d = icon_min(d, (r + b - br) / ICON_SQRT2);
    if (bl > 0) d = icon_min(d, (l + b - bl) / ICON_SQRT2);
    return d;
}

/* Distance from (cx, cy) in the octagon metric: concentric octagons stand in for arcs. */
static inline float icon_oct(float dx, float dy) {
    float ax = icon_abs(dx), ay = icon_abs(dy);
    float m = ax > ay ? ax : ay, diag = (ax + ay) / ICON_SQRT2;
    return m > diag ? m : diag;
}

/* Both canvases sample this drawing: one composites straight alpha, the other premultiplied. */
static inline unsigned icon_sample(int icon, int level, float x, float y) {
    int on = 0;
#define PATH(...) icon_path(x, y, (const float[]){ __VA_ARGS__ }, \
                            (int)(sizeof((const float[]){ __VA_ARGS__ }) / sizeof(float) / 2))
#define BOX(x0,y0,x1,y1) icon_box(x, y, x0, y0, x1, y1)
#define CUT4(x0,y0,x1,y1,tl,tr,br,bl) (icon_abs(icon_cut4(x, y, x0, y0, x1, y1, tl, tr, br, bl)) <= ICON_HALF)
#define CUT(x0,y0,x1,y1,c) CUT4(x0, y0, x1, y1, c, c, c, c)
#define SOLID(x0,y0,x1,y1,tl,tr,br,bl) (icon_cut4(x, y, x0, y0, x1, y1, tl, tr, br, bl) >= 0)
#define ARC(cx,cy,r) (icon_abs(icon_oct(x - (cx), y - (cy)) - (r)) <= ICON_HALF)
    switch (icon) {
    case RL_ICON_HOME:
        on = PATH(2.5f, 12.5f, 12, 3, 21.5f, 12.5f) || PATH(5.5f, 10, 5.5f, 20.5f, 18.5f, 20.5f, 18.5f, 10) ||
             SOLID(10, 14, 14, 21, 1.5f, 1.5f, 0, 0);
        break;
    case RL_ICON_APPS:
        on = SOLID(3, 3, 10.5f, 10.5f, 3, 0, 0, 0) || SOLID(13.5f, 3, 21, 10.5f, 3, 0, 0, 0) ||
             SOLID(3, 13.5f, 10.5f, 21, 3, 0, 0, 0) || SOLID(13.5f, 13.5f, 21, 21, 3, 0, 0, 0);
        break;
    case RL_ICON_SETTINGS:
        on = PATH(3, 7, 10, 7) || PATH(19, 7, 21, 7) || CUT(11, 4.5f, 18, 9.5f, 0) ||
             PATH(3, 17, 5, 17) || PATH(14, 17, 21, 17) || CUT(6, 14.5f, 13, 19.5f, 0);
        break;
    case RL_ICON_SYSTEM: {
        float mx = x < 12 ? x : 24 - x;
        on = PATH(12, 2.5f, 12, 11.5f) || (CUT(4.5f, 4.5f, 19.5f, 19.5f, 4.3f) && mx - y < 4.1f);
        break;
    }
    case RL_ICON_LOGS:
        on = CUT4(5, 3, 19, 21, 0, 0, 4.5f, 0) || PATH(14, 21, 14, 16, 19, 16) ||
             PATH(8.5f, 8, 15.5f, 8) || PATH(8.5f, 11.5f, 15.5f, 11.5f) || PATH(8.5f, 15, 11.5f, 15);
        break;
    case RL_ICON_WIFI:
        on = icon_abs(x - 12) + icon_abs(y - 19) <= 2.2f ||
             (y - 19 <= -icon_abs(x - 12) && (ARC(12, 19, 6.5f) || ARC(12, 19, 12)));
        break;
    case RL_ICON_CAST:
        on = (CUT(2.5f, 4, 21.5f, 19.5f, 2.5f) && (x > 13.5f || y < 8.5f)) || BOX(1.5f, 17.5f, 4.5f, 20.5f) ||
             (x >= 2.5f && y <= 19.5f && (ARC(2.5f, 19.5f, 5) || ARC(2.5f, 19.5f, 9.5f)));
        break;
    case RL_ICON_SIGNAL: {
        int i = x >= 3 ? (int)(x - 3) / 5 : 0;
        if (i > 3 || !BOX(3 + i * 5, 4, 6 + i * 5, 21) || y < 18 - 0.75f * (x - 3)) return 0;
        return i < level ? 255 : 90;
    }
    case RL_ICON_ROUTER:
        on = CUT(2.5f, 12.5f, 21.5f, 20.5f, 2) || PATH(5.5f, 12, 5.5f, 4) || PATH(18.5f, 12, 18.5f, 4) ||
             PATH(6.5f, 16.5f, 9.5f, 16.5f) || BOX(14.5f, 15.5f, 16.5f, 17.5f);
        break;
    case RL_ICON_DEVICES:
        on = ((CUT(2.5f, 4, 17.5f, 15.5f, 2) || PATH(9.5f, 16, 9.5f, 19.5f) || PATH(6.5f, 19.5f, 11.5f, 19.5f)) &&
              !BOX(12.5f, 8, 24, 24)) || CUT(14.5f, 10, 21.5f, 21, 1.5f) || PATH(17, 17.5f, 19, 17.5f);
        break;
    case RL_ICON_FAULT:
        on = CUT(3, 3, 21, 21, 5.3f) || PATH(12, 7.5f, 12, 12.5f) || BOX(11, 15, 13, 17);
        break;
    case RL_ICON_PERSON:
        on = CUT(8.5f, 3.5f, 15.5f, 10.5f, 2) || CUT4(4, 14.5f, 20, 21, 4, 4, 0, 0);
        break;
    case RL_ICON_DISPLAY:
        on = CUT(3, 4, 21, 16.5f, 2.5f) || PATH(8.5f, 20.5f, 15.5f, 20.5f) || PATH(12, 16.5f, 12, 20.5f);
        break;
    case RL_ICON_PICTURE:
        on = CUT(3, 4, 21, 20, 2.5f) || PATH(3.5f, 16.5f, 8.5f, 11.5f, 12.5f, 15.5f, 15, 13, 20, 18) ||
             BOX(14, 7, 18, 11);
        break;
    case RL_ICON_REBOOT:
        on = (CUT(3.5f, 3.5f, 20.5f, 20.5f, 5.3f) && !(x + y > 27.7f && y < 12)) || PATH(20, 3, 20, 8, 15, 8);
        break;
    case RL_ICON_DISABLE:
        on = CUT(3.5f, 3.5f, 20.5f, 20.5f, 5) || PATH(7, 17, 17, 7);
        break;
    case RL_ICON_UNINSTALL:
        on = PATH(4, 6.5f, 20, 6.5f) || PATH(9, 6.5f, 9, 3.5f, 15, 3.5f, 15, 6.5f) ||
             PATH(6.5f, 6.5f, 6.5f, 18, 9, 20.5f, 15, 20.5f, 17.5f, 18, 17.5f, 6.5f) ||
             PATH(10.5f, 10.5f, 10.5f, 16.5f) || PATH(13.5f, 10.5f, 13.5f, 16.5f);
        break;
    case RL_ICON_INFO:
        on = ARC(12, 12, 9) || BOX(11, 10.5f, 13, 17) || BOX(11, 7, 13, 9);
        break;
    case RL_ICON_CLOCK:
        on = ARC(12, 12, 9) || PATH(12, 7, 12, 12.5f, 15.5f, 12.5f);
        break;
    case RL_ICON_STORAGE:
        on = CUT(3, 4, 21, 11, 1.5f) || CUT(3, 13, 21, 20, 1.5f) || BOX(15.5f, 6.5f, 17.5f, 8.5f) || BOX(15.5f, 15.5f, 17.5f, 17.5f);
        break;
    case RL_ICON_TAG:
        on = PATH(4, 4, 12, 4, 20, 12, 12, 20, 4, 12, 4, 4) || BOX(7, 7, 9.5f, 9.5f);
        break;
    case RL_ICON_CPU: {
        float cx = icon_abs(x - 12), cy = icon_abs(y - 12);     /* pins: two on each side */
        on = CUT(6, 6, 18, 18, 1.5f) || SOLID(9.5f, 9.5f, 14.5f, 14.5f, 0, 0, 0, 0) ||
             (cx >= 2 && cx < 4 && cy >= 6 && cy < 10) || (cy >= 2 && cy < 4 && cx >= 6 && cx < 10);
        break;
    }
    case RL_ICON_MEMORY:
        on = CUT(3, 6, 21, 15, 1.5f) || BOX(6, 9, 8, 12) || BOX(11, 9, 13, 12) || BOX(16, 9, 18, 12) ||
             BOX(6, 16, 8, 19) || BOX(11, 16, 13, 19) || BOX(16, 16, 18, 19);
        break;
    case RL_ICON_THERMOMETER:
        on = PATH(8.5f, 13, 8.5f, 5, 10.5f, 3, 13.5f, 3, 15.5f, 5, 15.5f, 13, 17.5f, 15, 17.5f, 18.5f, 15, 21, 9, 21,
                  6.5f, 18.5f, 6.5f, 15, 8.5f, 13) ||
             BOX(11, 8, 13, 16) || SOLID(9.5f, 14.5f, 14.5f, 18.5f, 1.2f, 1.2f, 1.2f, 1.2f);
        break;
    case RL_ICON_BATTERY:   /* - and + rather than bars, which would read as its charge */
        on = CUT(2.5f, 6.5f, 19.5f, 17.5f, 1.5f) || BOX(20.5f, 10, 22.5f, 14) ||
             BOX(5.5f, 11, 9, 13) || BOX(11, 11, 17, 13) || BOX(13, 9, 15, 15);
        break;
    case RL_ICON_FAN:   /* four blades, each the one before it turned by 90 degrees */
        on = ARC(12, 12, 9.5f) || BOX(11, 11, 13, 13) ||
             SOLID(9, 5, 13, 10.5f, 2.5f, 0, 0, 0) || SOLID(13.5f, 9, 19, 13, 0, 2.5f, 0, 0) ||
             SOLID(11, 13.5f, 15, 19, 0, 0, 2.5f, 0) || SOLID(5, 11, 10.5f, 15, 0, 0, 0, 2.5f);
        break;
    default: break;
    }
#undef ARC
#undef SOLID
#undef CUT
#undef CUT4
#undef BOX
#undef PATH
    return on ? 255 : 0;
}

static inline unsigned icon_coverage(int icon, int level, int x, int y, int size) {
    float scale = 24.0f / (float)size, l = (x + 0.25f) * scale, t = (y + 0.25f) * scale;
    float r = l + 0.5f * scale, b = t + 0.5f * scale;
    return (icon_sample(icon, level, l, t) + icon_sample(icon, level, r, t) +
            icon_sample(icon, level, l, b) + icon_sample(icon, level, r, b) + 2) / 4;
}
#endif

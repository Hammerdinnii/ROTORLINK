// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * What `rl dev snap` does for one picture (host/core/src/screen.ts, validated on fw 01.00.1600), as a film: the display
 * controller's registers say how each plane lies on the panel, its planes' text which buffer is on it now; the buffers
 * are copied out of memory, blended as the controller blends them, and encoded.
 *
 * The UI draws into its buffers in turn, and into the one just taken off the panel at once: a buffer is whole from when
 * it is shown until the next one is, one refresh (17 ms) while something moves. Version 0.3.0 encoded straight from the
 * buffer, which took longer: on the goggles its films had pictures with half-drawn menus. So two threads:
 *   the grabber  looks for another buffer every few ms, copies it at once (grab.c), looks again, and throws the copy
 *                away if the UI went on meanwhile
 *   the coder    blends and encodes the copies behind it. A menu's animation is over in half a second: it is copied
 *                whole and encoded when there is time
 * Where a copy takes longer than a refresh, one is pieced together from two whole buffers after the second try.
 * The film has a steady rate: between two copies the picture before is repeated, which costs next to nothing.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <unistd.h>

#include "grab.h"
#include "h264enc.h"
#include "panel.h"
#include "rl_screenrec_contract.h"
#include "rlc.h"
#include "stream.h"

#define LOG(level, ...) rlc_log(level, "screenrec", __VA_ARGS__)
#define TEXT_MAX (256 * 1024)
#define PLANES 3
#define FIRST_PLANE 4                   /* video, gfx0, gfx1: 4 to 6; 7 is the write-back */
#define THREADS RL_SCREENREC_SLICES
#define FRAMES_MAX (RL_SCREENREC_FRAMES + 2)            /* and the one being encoded, and the one before it */
#define US(ms) ((uint64_t)(ms) * 1000)

typedef enum { NV12, BGRA, BGRX } fmt_t;
typedef struct {
    int id, order;
    fmt_t fmt;
    int alpha;                          /* 0 to 255 for all of it; -1: each pixel's */
    uint64_t y, uv;                     /* physical */
    int stride, uv_stride, w, h;
    int cx, cy, cw, ch, px, py;         /* the part shown, and where */
} plane_t;
_Static_assert(sizeof(plane_t) == 72, "layouts are compared as bytes");
typedef struct { int w, h, n, pad; plane_t p[PLANES]; } layout_t;       /* bottom first */
/* The planes' text at one moment */
typedef struct { int on[PLANES]; uint64_t phy[PLANES]; unsigned idx[PLANES]; uint64_t shape; } look_t;

typedef struct {
    layout_t l;
    uint32_t tick;                      /* its place in the film */
    uint8_t *mem;
    size_t cap;
    const uint8_t *y[PLANES], *uv[PLANES];              /* in mem: the first line shown, strides as in l */
    int used;
} frame_t;

static pthread_t g_grabber, g_coder;
static int g_running;
static volatile int g_stop, g_keep;
static const char *volatile g_fault;

/* The grabber's */
static struct {
    char *text, *planes;                /* regcfg; plane */
    layout_t l;                         /* the registers' */
    look_t seen;
    uint64_t was[PLANES][8];            /* the buffers each plane had */
    unsigned nwas[PLANES];
    int by_look[PLANES];                /* its place in the planes' text is the registers' one: no need to read those */
    char told[512];
    size_t need;                        /* bytes of a frame */
    int tuned;
    unsigned looks, torn, pieced, grabs, layouts;
    uint64_t look_us, grab_us, grab_most;
} P;

/* Between them */
static struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    frame_t f[FRAMES_MAX], *q[FRAMES_MAX];
    int n, max;                         /* frames there are, and may be */
    unsigned head, count, most;
    int end;
    uint64_t until;                     /* the end: what is not encoded by then is left out, but for the last */
    uint64_t t0;                        /* of tick 0 */
} Q = { .mu = PTHREAD_MUTEX_INITIALIZER, .cv = PTHREAD_COND_INITIALIZER };

/* The coder's, and its slices' while they run */
static struct {
    h264enc *e;
    int w, h;
    frame_t *now, *before;              /* before: the last one the encoder was given */
    uint8_t *line[THREADS];             /* two lines of B G R A */
    unsigned lit[THREADS];              /* pixels brighter than black, of the first picture */
    int first;
} E;

const char *panel_fault(void) { return g_fault; }

/* ---- /proc/display ---- */

static long slurp(const char *path, char *b, size_t n)
{
    char p[RLC_PATH_MAX];
    return rlc_read(rlc_path(p, sizeof p, path), b, n);
}

/* A register of regcfg, `"name" : 12 ,` or `"name" : [ 1,2] ,`: its i-th number, or none */
static int64_t reg(const char *text, const char *prefix, const char *name, int i, int64_t none)
{
    char key[64];
    const int n = snprintf(key, sizeof key, "\"%s%s\"", prefix, name);
    const char *p = strstr(text, key);
    if (!p) return none;
    p += n;
    p += strspn(p, " \t");
    if (*p++ != ':') return none;
    p += strspn(p, " \t");
    if (*p == '[') {
        const char *end = strchr(++p, ']');
        for (; i; i--) { p = strchr(p, ','); if (!p || !end || p > end) return none; p++; }
        p += strspn(p, " \t");
    } else if (i) return none;
    char *e;
    const long long v = strtoll(p, &e, 10);
    return e == p ? none : v;
}

/* One controller's part of a file: from its headline to the next one's; cuts the text there */
static char *part(char *text, const char *head, const char *next)
{
    char *p = strstr(text, head);
    if (!p) return NULL;
    char *e = strstr(p + strlen(head), next);
    if (e) *e = 0;
    return p;
}

/* Which buffers are on the panel. `shape` changes with anything else said of the planes */
static int look(look_t *k)
{
    const uint64_t t = stream_now();
    memset(k, 0, sizeof *k);
    if (slurp(RL_SCREENREC_PLANES, P.planes, TEXT_MAX) <= 0) return -1;
    char *v = part(P.planes, "VOP 0", "VOP 1");
    if (!v) { errno = EPROTO; return -1; }
    k->shape = 14695981039346656037ull;
    int at = -1;
    for (char *l = v, *end; *l; l = end) {
        end = l + strcspn(l, "\n");
        if (*end) *end++ = 0;
        l += strspn(l, " \t");
        int id;
        if (sscanf(l, "plane %d", &id) == 1) at = id >= FIRST_PLANE && id < FIRST_PLANE + PLANES ? id - FIRST_PLANE : -1;
        const int status = !strncmp(l, "status", 6), frame = !strncmp(l, "frame", 5);
        if (at < 0 || !(status || frame || !strncmp(l, "blending", 8))) continue;
        if (status) k->on[at] = strstr(l, "actually enabled") != NULL;
        char *idx = frame ? strstr(l, "idx:") : NULL, *phy = frame ? strstr(l, "phy:") : NULL;
        if (idx) k->idx[at] = (unsigned)strtoul(idx + 4, NULL, 10);
        if (phy) k->phy[at] = strtoull(phy + 4, NULL, 16);
        for (const char *c = l; *c; c++) {
            if (c == idx || c == phy) { c += 4; c += strspn(c, " "); c += strspn(c, "0123456789abcdefx"); if (!*c) break; }
            k->shape = (k->shape ^ (uint8_t)*c) * 1099511628211ull;
        }
        k->shape = (k->shape ^ (uint64_t)at) * 1099511628211ull;
    }
    P.looks++;
    P.look_us += stream_now() - t;
    return 0;
}

/* From the registers and the planes' text. `about`: the planes, for the log */
static int layout_read(layout_t *l, char *about, size_t na)
{
    static const struct { int i; const char *prefix; } AT[PLANES] = { { 0, "video_" }, { 0, "gfx_" }, { 1, "gfx_" } };
    memset(l, 0, sizeof *l);
    *about = 0;
    if (slurp(RL_SCREENREC_REGCFG, P.text, TEXT_MAX) <= 0 || slurp(RL_SCREENREC_PLANES, P.planes, TEXT_MAX) <= 0) return -1;
    char *r = part(P.text, "vop_id: 0", "vop_id:"), *v = part(P.planes, "VOP 0", "VOP 1");
    if (!r || !v) { errno = EPROTO; return -1; }
    l->w = (int)reg(r, "", "frame_fmt0_hactive", 0, 0) & ~1;
    l->h = (int)reg(r, "", "frame_fmt0_vactive", 0, 0) & ~1;
    if (l->w < 64 || l->h < 64 || l->w > 4096 || l->h > 4096) { errno = ERANGE; return -1; }
    for (int k = 0; k < PLANES; k++) {
        char head[16], fmt[24] = "?";
        snprintf(head, sizeof head, "plane %d ", FIRST_PLANE + k);
        char *b = strstr(v, head);
        if (!b) continue;
        char *next = strstr(b + 1, "plane "), keep = 0;
        if (next) { keep = *next; *next = 0; }
        const int on = strstr(b, "actually enabled") != NULL;
        const char *f = strstr(b, "fmt:"), *o = strstr(b, "order:");
        if (f) sscanf(f, "fmt: %23[A-Za-z0-9-]", fmt);
        plane_t p = { .id = FIRST_PLANE + k, .order = o ? atoi(o + 6) : 0 };
        if (next) *next = keep;
        if (!on) continue;
        const char *x = AT[k].prefix;
        const int i = AT[k].i;
        const int known = !strcmp(fmt, "yuv420sp-8") ? (p.fmt = NV12, 1) : !strcmp(fmt, "argb8888") ? (p.fmt = BGRA, 1)
                        : !strcmp(fmt, "xrgb8888") ? (p.fmt = BGRX, 1) : 0;
        p.w = (int)reg(r, x, "res_hsize", i, 0); p.h = (int)reg(r, x, "res_vsize", i, 0);
        p.y = 16 * (uint64_t)reg(r, x, "rd_y_y_addr_addr", i, 0);
        p.stride = (int)reg(r, x, "y_stride_stride", i, 0);
        if (p.fmt == NV12) { p.uv = 16 * (uint64_t)reg(r, x, "rd_u_u_addr_addr", i, 0); p.uv_stride = (int)reg(r, x, "uv_stride_stride", i, p.stride); }
        p.cw = p.w; p.ch = p.h;
        if (reg(r, x, "crop_en", i, 0)) {
            p.cx = (int)reg(r, x, "crop_hoffset", i, 0); p.cy = (int)reg(r, x, "crop_voffset", i, 0);
            p.cw = (int)reg(r, x, "crop_size_h", i, p.w); p.ch = (int)reg(r, x, "crop_size_v", i, p.h);
        }
        p.px = (int)reg(r, x, "offset_hoffset", i, 0); p.py = (int)reg(r, x, "offset_voffset", i, 0);
        p.alpha = reg(r, x, "alg_global_alpha_en", i, 0) ? (int)reg(r, x, "alg_alpha", i, 255) : p.fmt == BGRA ? -1 : 255;
        if (p.alpha > 255) p.alpha = 255;
        const int bpp = p.fmt == NV12 ? 1 : 4;
        const size_t used = strlen(about);
        if (!known || !p.y || (p.fmt == NV12 && (!p.uv || p.uv_stride < p.w || p.uv_stride > 65536)) || p.w < 1 || p.h < 1 || p.w > 8192 || p.h > 8192 ||
            p.stride < p.w * bpp || p.stride > 65536 || p.cx < 0 || p.cy < 0 || p.cw < 1 || p.ch < 1 || p.px < 0 || p.py < 0) {
            snprintf(about + used, na - used, "; plane %d left out: %s %dx%d", p.id, fmt, p.w, p.h);
            continue;
        }
        if (p.cw > p.w - p.cx) p.cw = p.w - p.cx;
        if (p.ch > p.h - p.cy) p.ch = p.h - p.cy;
        if (p.cw < 1 || p.ch < 1) continue;
        snprintf(about + used, na - used, "; plane %d %s %dx%d at %d,%d alpha %d", p.id, fmt, p.cw, p.ch, p.px, p.py, p.alpha);
        int at = l->n++;
        for (; at && l->p[at - 1].order > p.order; at--) l->p[at] = l->p[at - 1];
        l->p[at] = p;
    }
    return 0;
}

/* ---- the grabber ---- */

static void remember(const look_t *k)
{
    for (int i = 0; i < PLANES; i++) {
        int known = !k->phy[i];
        for (unsigned j = 0; j < 8 && j < P.nwas[i]; j++) known |= P.was[i][j] == k->phy[i];
        if (!known) P.was[i][P.nwas[i]++ % 8] = k->phy[i];
    }
}

static int known(const look_t *k, int i) { return k->phy[i] && P.by_look[i]; }

/* Whether the UI went on: the buffer on the panel then may be drawn into by now. The video plane has more buffers than
 * two and its writer is not that quick */
static int moved_on(void *was)
{
    const look_t *a = was;
    look_t b;
    int blind = 0;
    if (look(&b)) return 0;
    remember(&b);
    for (int i = 1; i < PLANES; i++) {
        if (a->on[i] && !known(a, i)) blind = 1;
        else if (a->on[i] && (a->phy[i] != b.phy[i] || a->idx[i] != b.idx[i])) return 1;
    }
    layout_t l;
    char about[400];
    if (!blind || layout_read(&l, about, sizeof about)) return 0;
    for (int i = 0; i < l.n; i++) for (int j = 0; j < P.l.n; j++)
        if (l.p[i].id != FIRST_PLANE && l.p[i].id == P.l.p[j].id && l.p[i].y != P.l.p[j].y) return 1;
    return 0;
}

static frame_t *frame_free(void)
{
    frame_t *f = NULL;
    pthread_mutex_lock(&Q.mu);
    for (int i = 0; i < Q.n && !f; i++) if (!Q.f[i].used) f = &Q.f[i];
    if (!f && Q.n < Q.max) f = &Q.f[Q.n++];
    if (f) f->used = 1;
    pthread_mutex_unlock(&Q.mu);
    return f;
}
static void frame_done(frame_t *f)
{
    if (!f) return;
    pthread_mutex_lock(&Q.mu);
    f->used = 0;
    pthread_mutex_unlock(&Q.mu);
}
/* The pages are there after it, not one by one while the clock runs */
static int frame_room(frame_t *f, size_t n)
{
    if (f->cap >= n) return 0;
    if (f->cap) munmap(f->mem, f->cap);
    f->cap = 0;
    void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1, 0);
    if (p == MAP_FAILED) return -1;
    f->mem = p;
    f->cap = n;
    return 0;
}

/* Whether two frames lie alike on the panel and in our memory, wherever the UI's buffers were */
static int same_place(const layout_t *a, layout_t b)
{
    for (int i = 0; i < b.n; i++) {
        if (((a->p[i].y ^ b.p[i].y) | (a->p[i].uv ^ b.p[i].uv)) % GRAB_LINE) return 0;
        b.p[i].y = a->p[i].y; b.p[i].uv = a->p[i].uv;
    }
    return !memcmp(a, &b, sizeof b);
}

/* What of the planes goes where in a frame: the lines shown, whole. The number of ranges; *need: bytes */
static int ranges(frame_t *f, grab_range *r, size_t *need)
{
    int n = 0;
    size_t at = 0;
    for (int i = 0; i < f->l.n; i++) {
        const plane_t *p = &f->l.p[i];
        for (int c = 0; c < (p->fmt == NV12 ? 2 : 1); c++) {
            const uint64_t from = c ? p->uv + (uint64_t)(p->cy / 2) * (uint64_t)p->uv_stride : p->y + (uint64_t)p->cy * (uint64_t)p->stride;
            const size_t lines = c ? (size_t)((p->cy + p->ch + 1) / 2 - p->cy / 2) : (size_t)p->ch, skip = (size_t)(from % GRAB_LINE);
            const size_t len = (skip + lines * (size_t)(c ? p->uv_stride : p->stride) + GRAB_LINE - 1) & ~(size_t)(GRAB_LINE - 1);
            if (f->mem) { *(c ? &f->uv[i] : &f->y[i]) = f->mem + at + skip; r[n].to = f->mem + at; }
            r[n].from = from - skip; r[n].n = len;
            n++;
            at += len;
        }
    }
    *need = at;
    return n;
}

/* The panel as `k` says it is, into f; `done` pieces of it are there. 0; 1: the UI went on meanwhile; -1 */
static int take(frame_t *f, look_t *k, unsigned *done)
{
    grab_range r[2 * PLANES];
    f->l = P.l;
    for (int i = 0; i < f->l.n; i++) {
        plane_t *p = &f->l.p[i];
        const int at = p->id - FIRST_PLANE;
        if (!known(k, at)) continue;
        p->uv += k->phy[at] - p->y;
        p->y = k->phy[at];
    }
    ranges(f, r, &P.need);
    if (frame_room(f, P.need)) { errno = ENOMEM; return -1; }
    const int n = ranges(f, r, &P.need);
    if (!n) return 0;
    if (!P.tuned) {                     /* it takes a few ms: what is taken after it may be spoiled, and is taken again */
        uint8_t *scratch = aligned_alloc(GRAB_LINE, 2 * GRAB_SAMPLE);
        int big = 0;
        for (int i = 1; i < n; i++) if (r[i].n > r[big].n) big = i;
        P.tuned = !scratch || grab_tune(&r[big], scratch, moved_on, k);
        free(scratch);
        if (P.tuned) LOG('I', "copying the screen: %s", grab_way());
    }
    const uint64_t t = stream_now();
    const int bad = grab(r, n, done, moved_on, k);
    const uint64_t took = stream_now() - t;
    if (!bad) { P.grabs++; P.grab_us += took; if (took > P.grab_most) P.grab_most = took; }
    return bad;
}

/* Room for another frame while nothing moves: 0 when there is enough */
static int frame_more(void)
{
    frame_t *f = NULL;
    pthread_mutex_lock(&Q.mu);
    if (P.need && Q.n < Q.max) { f = &Q.f[Q.n++]; f->used = 1; }
    pthread_mutex_unlock(&Q.mu);
    if (f && frame_room(f, P.need)) Q.max = Q.n;        /* no memory: that is how many there are */
    frame_done(f);
    return f != NULL;
}

static uint64_t tick_us(uint32_t tick) { return Q.t0 + (uint64_t)tick * 1000000u / RL_SCREENREC_PANEL_FPS; }

static int frames_max(void)             /* a part of the memory that is free */
{
    char b[4096];
    const char *m = slurp("/proc/meminfo", b, sizeof b) > 0 ? strstr(b, "MemAvailable:") : NULL;
    const long long kb = m ? strtoll(m + 13, NULL, 10) : 0, each = (long long)P.l.w * P.l.h * 4 / 1024;
    const long long n = kb / RL_SCREENREC_FRAMES_SHARE / (each ? each : 1);
    return n < 4 ? 4 : n > FRAMES_MAX ? FRAMES_MAX : (int)n;
}

static void nice_by(int n)
{
    const struct sched_param plain = { 0 };
    sched_setscheduler(0, SCHED_OTHER, &plain);
    setpriority(PRIO_PROCESS, 0, n);
}

static void *grabber(void *arg)
{
    (void)arg;
    char about[400];
    const uint64_t start = stream_now();
    uint64_t regs_at = 0, moved = start, last = 0, stopped = 0, tried = 0;
    uint32_t tick = 0;
    frame_t *half = NULL;               /* a copy the UI was too quick for, and how much of it is whole */
    layout_t half_l;
    unsigned done = 0;
    int regs = 1, pending = 1, shown = 0, bad = 0, blind = 0;      /* blind: only the registers know where the UI's buffer is */
    for (;;) {
        look_t k;
        uint64_t now = stream_now();
        if (g_stop && !stopped) { stopped = now; pending = 1; }     /* once more: the film ends when the recording does */
        if (stopped && now - stopped > US(100)) break;
        const char *fault = NULL;
        if (look(&k)) fault = "The goggles' display state could not be read";
        else {
            int flip = 0;
            blind = 0;
            for (int i = 0; i < PLANES; i++) {
                const int f = k.phy[i] != P.seen.phy[i] || k.idx[i] != P.seen.idx[i], dark = k.on[i] && !known(&k, i);
                flip |= f;
                blind |= i && dark;
                if (f && dark && regs < 3) regs = 3;    /* they follow within a refresh; then it is pending */
                if (f && !(i && dark)) pending = 1;
            }
            if (flip) { remember(&k); moved = now; }
            if (k.shape != P.seen.shape) { regs = 3; regs_at = 0; pending = 1; }
            P.seen = k;
            if ((regs && now >= regs_at) || now > regs_at + US(RL_SCREENREC_REREAD_MS)) {
                layout_t l;
                if (layout_read(&l, about, sizeof about)) fault = "The goggles' display state could not be read";
                else {
                    for (int i = 0; i < l.n; i++) {
                        const int at = l.p[i].id - FIRST_PLANE;
                        for (unsigned j = 0; j < 8 && j < P.nwas[at]; j++) P.by_look[at] |= P.was[at][j] == l.p[i].y;
                    }
                    if (memcmp(&l, &P.l, sizeof l)) pending = 1;
                    P.l = l;
                    if (regs) regs--;
                    regs_at = stream_now() + US(blind ? 6 : 17);
                    if (strncmp(about, P.told, sizeof P.told - 1) && P.layouts < 20) {  /* a changing one must not fill the log */
                        LOG('I', "screen %dx%d%s", l.w, l.h, *about ? about : "; nothing on it");
                        snprintf(P.told, sizeof P.told, "%s", about);
                        P.layouts++;
                    }
                    if (!Q.max) Q.max = frames_max();
                }
            }
        }
        now = stream_now();
        const int due = pending || now - last >= US(RL_SCREENREC_REREAD_MS);
        frame_t *f = NULL;
        if (!fault && due && P.l.w && (stopped || !shown || now + US(4) >= tick_us(tick + 1)) && (f = half ? half : frame_free())) {
            /* a moment without a whole one: the rest from the next buffer. A seam between two pictures, nothing half-drawn */
            if (!half) tried = now;
            if (!half || now - tried < US(RL_SCREENREC_TORN_MS) || !same_place(&half_l, P.l)) done = 0;
            const int pieced = done != 0, r = take(f, &k, &done);
            half = NULL;
            if (!r) {
                P.pieced += (unsigned)pieced;
                if (!shown) Q.t0 = now;
                const uint32_t at = (uint32_t)(((now - Q.t0) * RL_SCREENREC_PANEL_FPS + 500000u) / 1000000u);
                f->tick = tick = shown && at <= tick ? tick + 1 : at;
                shown = 1;
                last = now;
                pending = 0;
                pthread_mutex_lock(&Q.mu);
                Q.q[(Q.head + Q.count++) % FRAMES_MAX] = f;
                if (Q.count > Q.most) Q.most = Q.count;
                pthread_cond_signal(&Q.cv);
                pthread_mutex_unlock(&Q.mu);
                if (stopped) break;
                continue;
            }
            if (r > 0) {                                        /* there is a new one: at once */
                half = f; half_l = P.l; P.torn++; pending = 1;
                if (blind) { regs_at = 0; if (regs < 2) regs = 2; }
                continue;
            }
            frame_done(f);
            fault = errno == ENOMEM ? "The goggles are out of memory" : "The goggles' screen could not be read";
        }
        if (fault) {
            if (!bad++) LOG('W', "%s: %s", fault, strerror(errno));
            if (!shown && now - start > US(1000)) { g_fault = fault; break; }
        }
        if (!pending && !fault && shown && now - moved > US(100) && frame_more()) continue;
        const uint64_t wait = shown ? tick_us(tick + 1) - US(4) : 0;       /* the film's next picture is not due before */
        usleep(!pending || fault ? now - moved < US(1000) ? RL_SCREENREC_LOOK_MS * 1000 : RL_SCREENREC_LOOK_IDLE_MS * 1000
               : wait > now + 1000 && !stopped ? (useconds_t)(wait - now) : 1000);
    }
    frame_done(half);
    LOG(g_fault ? 'E' : 'I', "%s: %u copies, %u.%u ms each and %u at most, %s; %u spoiled ones, %u pieced together; %u looks, %u us each; buffers %u %u %u",
        g_fault ? g_fault : "screen", P.grabs, (unsigned)(P.grab_us / (P.grabs + 1) / 1000), (unsigned)(P.grab_us / (P.grabs + 1) / 100 % 10),
        (unsigned)(P.grab_most / 1000), grab_way(), P.torn, P.pieced, P.looks, (unsigned)(P.look_us / (P.looks + 1)), P.nwas[0], P.nwas[1], P.nwas[2]);
    return NULL;
}

/* ---- blending: BT.709, limited range ---- */

/* Line oy of a graphics plane as B G R A over the whole width: where it is, or in o */
static const uint8_t *gfx_line(const plane_t *p, const uint8_t *from, int oy, int w, uint8_t *o)
{
    const int y = oy - p->py, in = y >= 0 && y < p->ch && p->px < w;
    const uint8_t *s = from + (ptrdiff_t)y * p->stride + 4 * p->cx;
    if (in && p->alpha < 0 && !p->px && p->cw >= w) return s;
    memset(o, 0, 4 * (size_t)w);
    if (!in) return o;
    const int n = p->cw < w - p->px ? p->cw : w - p->px;
    uint8_t *d = o + 4 * p->px;
    memcpy(d, s, 4 * (size_t)n);
    if (p->alpha >= 0) for (int x = 0; x < n; x++) d[4 * x + 3] = (uint8_t)p->alpha;
    return o;
}

static void over_luma(const uint8_t *s, uint8_t *y, int w)
{
    for (int x = 0; x < w; x++) {
        const uint32_t a = s[4 * x + 3], c = 16u * s[4 * x] + 157u * s[4 * x + 1] + 47u * s[4 * x + 2];
        const uint32_t t = (c + 4096u) * a + 256u * y[x] * (255u - a) + 32640u;
        y[x] = (uint8_t)((t + (t >> 8)) >> 16);
    }
}

static void over_chroma(const uint8_t *s, const uint8_t *t, uint8_t *u, uint8_t *v, int w)
{
    for (int x = 0; x < w / 2; x++) {
        int a = 0, cu = 0, cv = 0;
        for (int k = 0; k < 4; k++) {
            const uint8_t *q = (k < 2 ? s : t) + 8 * x + 4 * (k & 1);
            a += q[3];
            cu += q[3] * (112 * q[0] - 86 * q[1] - 26 * q[2]);
            cv += q[3] * (112 * q[2] - 102 * q[1] - 10 * q[0]);
        }
        const int left = 1020 - a;
        u[x] = (uint8_t)((cu + 256 * (u[x] - 128) * left + 128 * 261120 + 130560) / 261120);
        v[x] = (uint8_t)((cv + 256 * (v[x] - 128) * left + 128 * 261120 + 130560) / 261120);
    }
}

static void video_lines(const plane_t *p, const uint8_t *from, const uint8_t *from_uv, int top, uint8_t *y, uint8_t *u, uint8_t *v, int w16)
{
    const int a = p->alpha < 0 ? 255 : p->alpha, n = p->cw < E.w - p->px ? p->cw : E.w - p->px;
    for (int i = 0; i < 16; i++) {
        const int l = top + i - p->py;
        if (l < 0 || l >= p->ch || top + i >= E.h || n < 1) continue;
        const uint8_t *s = from + (size_t)l * (size_t)p->stride + p->cx;
        uint8_t *o = y + i * w16 + p->px;
        if (a == 255) memcpy(o, s, (size_t)n);
        else for (int x = 0; x < n; x++) o[x] = (uint8_t)((s[x] * a + o[x] * (255 - a) + 127) / 255);
        if (i & 1) continue;
        s = from_uv + (size_t)((p->cy + l) / 2 - p->cy / 2) * (size_t)p->uv_stride + (p->cx & ~1);
        uint8_t *ou = u + i / 2 * w16 / 2 + p->px / 2, *ov = v + i / 2 * w16 / 2 + p->px / 2;
        for (int x = 0; x < n / 2; x++) {
            ou[x] = (uint8_t)((s[2 * x] * a + ou[x] * (255 - a) + 127) / 255);
            ov[x] = (uint8_t)((s[2 * x + 1] * a + ov[x] * (255 - a) + 127) / 255);
        }
    }
}

/* Whether the panel's 16 lines from `top` on are those of the frame before */
static int same_lines(int top)
{
    const frame_t *a = E.now, *b = E.before;
    if (!b) return 0;
    for (int i = 0; i < a->l.n; i++) {
        const plane_t *p = &a->l.p[i];
        int from = top - p->py, to = from + 16;
        if (from < 0) from = 0;
        if (to > p->ch) to = p->ch;
        for (int l = from; l < to; l++) {
            const size_t at = (size_t)l * (size_t)p->stride;
            if (memcmp(a->y[i] + at, b->y[i] + at, (size_t)(p->cx + p->cw) * (p->fmt == NV12 ? 1 : 4))) return 0;
            const size_t c = (size_t)((p->cy + l) / 2 - p->cy / 2) * (size_t)p->uv_stride;
            if (p->fmt == NV12 && memcmp(a->uv[i] + c, b->uv[i] + c, (size_t)((p->cx + p->cw + 1) & ~1))) return 0;
        }
    }
    return 1;
}

static int lines(void *unused, int slice, int row, uint8_t *y, uint8_t *u, uint8_t *v, int w16)
{
    (void)unused;
    uint8_t *a = E.line[slice], *b = a + 4 * w16;
    if (same_lines(16 * row)) return 1;
    memset(y, 16, 16 * (size_t)w16); memset(u, 128, 4 * (size_t)w16); memset(v, 128, 4 * (size_t)w16);
    for (int i = 0; i < E.now->l.n; i++) {
        const plane_t *p = &E.now->l.p[i];
        const uint8_t *from = E.now->y[i];
        if (p->fmt == NV12) { video_lines(p, from, E.now->uv[i], 16 * row, y, u, v, w16); continue; }
        for (int k = 0; k < 16 && 16 * row + k < E.h; k += 2) {
            const uint8_t *s = gfx_line(p, from, 16 * row + k, E.w, a), *t = gfx_line(p, from, 16 * row + k + 1, E.w, b);
            over_luma(s, y + k * w16, E.w); over_luma(t, y + (k + 1) * w16, E.w);
            over_chroma(s, t, u + k / 2 * w16 / 2, v + k / 2 * w16 / 2, E.w);
        }
    }
    for (int k = 0; k < 16 && E.w < w16; k++) memset(y + k * w16 + E.w, y[k * w16 + E.w - 1], (size_t)(w16 - E.w));
    for (int k = 0; k < 8 && E.w < w16; k++) {
        memset(u + k * w16 / 2 + E.w / 2, u[k * w16 / 2 + E.w / 2 - 1], (size_t)(w16 - E.w) / 2);
        memset(v + k * w16 / 2 + E.w / 2, v[k * w16 / 2 + E.w / 2 - 1], (size_t)(w16 - E.w) / 2);
    }
    if (E.first) for (int k = 0; k < 16 * w16; k++) E.lit[slice] += y[k] > 24;
    return 0;
}

/* ---- the coder ---- */

static void *slice_run(void *arg) { h264enc_slice(E.e, (int)(size_t)arg, lines, NULL); return NULL; }

static uint8_t *encode(int key, size_t *n)
{
    pthread_t t[THREADS];
    int up[THREADS] = { 0 };
    unsigned changed;
    h264enc_begin(E.e, key);
    for (int s = 1; s < THREADS; s++) up[s] = !pthread_create(&t[s], NULL, slice_run, (void *)(size_t)s);
    for (int s = 0; s < THREADS; s++) if (!up[s]) slice_run((void *)(size_t)s);
    for (int s = 0; s < THREADS; s++) if (up[s]) pthread_join(t[s], NULL);
    return h264enc_finish(E.e, n, &changed);
}

static int resize(int w, int h)
{
    h264enc_free(E.e);
    E.e = h264enc_new(w, h, RL_SCREENREC_QP, THREADS);
    E.w = w; E.h = h;
    for (int i = 0; i < THREADS; i++) {
        free(E.line[i]);
        if (!(E.line[i] = malloc(2 * 4 * (size_t)(w + 16)))) return -1;
    }
    return E.e ? 0 : -1;
}

static void *coder(void *arg)
{
    (void)arg;
    uint32_t next = 0, keyed = 0;       /* ticks */
    unsigned coded = 0, stills = 0, left_out = 0;
    uint64_t sum = 0, most = 0;
    int key = 1;
    nice_by(RL_SCREENREC_NICE);         /* and its slices: the goggles' own programs go first */
    for (;;) {
        pthread_mutex_lock(&Q.mu);
        while (!Q.count && !Q.end) pthread_cond_wait(&Q.cv, &Q.mu);
        frame_t *f = Q.count ? Q.q[Q.head] : NULL;
        if (f) { Q.head = (Q.head + 1) % FRAMES_MAX; Q.count--; }
        const unsigned waiting = Q.count;
        const int late = Q.end && stream_now() > Q.until;
        pthread_mutex_unlock(&Q.mu);
        if (!f) break;
        if (late && (waiting || !g_keep)) { frame_done(f); left_out++; continue; }

        if (f->l.w != E.w || f->l.h != E.h || !E.e) {
            frame_done(E.before);
            E.before = NULL;
            if (resize(f->l.w, f->l.h)) { LOG('E', "no memory for the encoder"); g_fault = "The goggles are out of memory"; frame_done(f); break; }
            key = 1;
        }
        if (E.before && !same_place(&f->l, E.before->l)) { frame_done(E.before); E.before = NULL; }
        size_t n;
        uint8_t *au;
        for (; !key && next < f->tick && (au = h264enc_still(E.e, &n)); next++) {
            if (!stream_push(au, n, tick_us(next), 0)) key = 1;
            stills++;
        }
        /* not in the middle of an animation, if that can wait */
        const uint32_t every = RL_SCREENREC_KEY_MS * RL_SCREENREC_PANEL_FPS / 1000;
        key |= f->tick - keyed >= (waiting ? 2 * every : every);
        E.now = f;
        E.first = !coded;
        const uint64_t t = stream_now();
        au = encode(key, &n);
        const uint64_t took = stream_now() - t;
        if (E.first && au) {
            unsigned lit = 0;
            for (int i = 0; i < THREADS; i++) lit += E.lit[i];
            LOG('I', "first picture from the screen: %zu bytes, %u %% of it lit, encoded in %u ms, room for %d", n,
                lit / (unsigned)(E.w * E.h / 100 + 1), (unsigned)(took / 1000), Q.max);
        }
        sum += took;
        if (took > most) most = took;
        coded++;
        if (key) keyed = f->tick;
        key = !au || !stream_push(au, n, tick_us(f->tick), key);
        next = f->tick + 1;
        frame_done(E.before);
        E.before = f;
    }
    LOG('I', "encoder: %u pictures, %u ms each and %u at most, %u repeated ones, %u left out; %u waited at most", coded,
        (unsigned)(sum / (coded ? coded : 1) / 1000), (unsigned)(most / 1000), stills, left_out, Q.most);
    return NULL;
}

/* ---- */

int panel_start(void)
{
    if (g_running) return 0;
    memset(&P, 0, sizeof P);
    memset(&E, 0, sizeof E);
    memset(Q.f, 0, sizeof Q.f);
    Q.n = Q.max = Q.end = 0;
    Q.head = Q.count = Q.most = 0;
    g_stop = 0;
    g_fault = NULL;
    /* the copying threads are started in here and take this thread's priority: ahead of the others, a few ms at a time */
    const int was = getpriority(PRIO_PROCESS, 0);
    nice_by(RL_SCREENREC_NICE_GRAB);
    P.text = malloc(2 * TEXT_MAX);
    int bad = !P.text, up = 0;
    if (bad) g_fault = "The goggles are out of memory";
    else if ((bad = grab_start())) {
        LOG('E', "cannot open %s: %s", RL_PATH_DEV_MEM, strerror(errno));
        g_fault = "The goggles' screen could not be opened";
    } else {
        P.planes = P.text + TEXT_MAX;
        up = !pthread_create(&g_coder, NULL, coder, NULL);
        if (!up || pthread_create(&g_grabber, NULL, grabber, NULL)) {
            g_fault = "The goggles are out of memory";
            bad = 1;
            if (up) {
                pthread_mutex_lock(&Q.mu);
                Q.end = 1;
                pthread_cond_signal(&Q.cv);
                pthread_mutex_unlock(&Q.mu);
                pthread_join(g_coder, NULL);
            }
            grab_stop();
        }
    }
    setpriority(PRIO_PROCESS, 0, was);
    if (bad) { free(P.text); return -1; }
    g_running = 1;
    return 0;
}

void panel_stop(int keep)
{
    if (!g_running) return;
    g_keep = keep;
    g_stop = 1;
    pthread_join(g_grabber, NULL);
    pthread_mutex_lock(&Q.mu);
    Q.end = 1;
    Q.until = stream_now() + (keep ? US(RL_SCREENREC_LATE_MS) : 0);
    pthread_cond_signal(&Q.cv);
    pthread_mutex_unlock(&Q.mu);
    pthread_join(g_coder, NULL);
    g_running = 0;
    grab_stop();
    h264enc_free(E.e);
    for (int i = 0; i < THREADS; i++) free(E.line[i]);
    for (int i = 0; i < Q.n; i++) if (Q.f[i].cap) munmap(Q.f[i].mem, Q.f[i].cap);
    free(P.text);
}

// SPDX-License-Identifier: AGPL-3.0-or-later
/* ISO/IEC 14496-12 (boxes), -15 (avcC) and 14496-10 7.3.2.1.1 (the SPS). */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "mp4.h"

#define TICKS 90000u                    /* a second in the track's time */
#define FRAG_BYTES (8u << 20)           /* a long group of pictures is written in parts, by size or time */
#define FRAG_TICKS (2 * TICKS)
#define KEY_FLAGS 0x02000000u           /* depends on no other */
#define DELTA_FLAGS 0x01010000u         /* depends on others, not a sync sample */

/* ---- a growing buffer ---- */

static uint8_t *room(mp4_buf *b, size_t n)
{
    if (b->failed) return NULL;
    if (b->cap - b->n < n) {
        size_t cap = b->cap ? b->cap : 4096;
        while (cap - b->n < n) cap *= 2;
        uint8_t *p = realloc(b->p, cap);
        if (!p) { b->failed = 1; return NULL; }
        b->p = p; b->cap = cap;
    }
    b->n += n;
    return b->p + b->n - n;
}
static void be(uint8_t *p, uint64_t v, int n) { for (int i = 0; i < n; i++) p[i] = (uint8_t)(v >> 8 * (n - 1 - i)); }
static void put(mp4_buf *b, uint64_t v, int n) { uint8_t *p = room(b, (size_t)n); if (p) be(p, v, n); }
static void bytes(mp4_buf *b, const void *s, size_t n) { uint8_t *p = room(b, n); if (p && n) memcpy(p, s, n); }
static void zero(mp4_buf *b, size_t n) { uint8_t *p = room(b, n); if (p) memset(p, 0, n); }
static void u32(mp4_buf *b, uint32_t v) { bytes(b, &v, 4); }
static uint32_t at(const mp4_buf *b, uint32_t i) { uint32_t v; memcpy(&v, b->p + 4 * (size_t)i, 4); return v; }
static uint32_t len(const mp4_buf *b) { return (uint32_t)(b->n / 4); }

static size_t box(mp4_buf *b, const char *type) { const size_t o = b->n; zero(b, 4); bytes(b, type, 4); return o; }
static size_t full(mp4_buf *b, const char *type, uint32_t version_flags) { const size_t o = box(b, type); put(b, version_flags, 4); return o; }
static void end(mp4_buf *b, size_t o) { if (!b->failed) be(b->p + o, b->n - o, 4); }

/* ---- H.264 ---- */

/* The next NAL unit from *at, without its start code and the zeros behind it; NULL at the end */
static const uint8_t *nal(const uint8_t *au, size_t n, size_t *pos, size_t *size)
{
    size_t i = *pos;
    while (i + 3 <= n && !(au[i] == 0 && au[i + 1] == 0 && au[i + 2] == 1)) i++;
    if (i + 3 > n) return NULL;
    const size_t s = i + 3;
    for (i = s; i + 3 <= n && !(au[i] == 0 && au[i + 1] == 0 && au[i + 2] <= 1); i++) {}
    size_t e = i + 3 <= n ? i : n;
    *pos = e;
    while (e > s && !au[e - 1]) e--;
    *size = e - s;
    return au + s;
}

typedef struct { const uint8_t *p; size_t bits, at; int over; } bits_t;
static uint32_t bit(bits_t *b)
{
    if (b->at >= b->bits) { b->over = 1; return 0; }
    const uint32_t v = b->p[b->at / 8] >> (7 - b->at % 8) & 1;
    b->at++;
    return v;
}
static uint32_t take(bits_t *b, int n) { uint32_t v = 0; while (n--) v = v << 1 | bit(b); return v; }
static uint32_t ue(bits_t *b)
{
    int z = 0;
    while (!bit(b)) if (b->over || ++z > 31) { b->over = 1; return 0; }
    return (uint32_t)((1ull << z) - 1 + take(b, z));
}
static int32_t se(bits_t *b) { const uint32_t v = ue(b); return v & 1 ? (int32_t)(v / 2 + 1) : -(int32_t)(v / 2); }

static int high(int profile)            /* its SPS says more: 7.3.2.1.1 */
{
    static const uint8_t P[] = { 100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135 };
    return memchr(P, profile, sizeof P) != NULL;
}

/* The picture's size, and what avcC repeats of a high profile's SPS */
static int sps_read(const uint8_t *s, size_t n, int *w, int *h, uint32_t *chroma, uint32_t *luma8, uint32_t *chroma8)
{
    uint8_t r[H264_SET_MAX];
    size_t k = 0;
    if (n < 4 || n > sizeof r) return -1;
    for (size_t i = 1; i < n; i++)      /* without the emulation prevention bytes */
        if (!(i >= 3 && s[i] == 3 && !s[i - 1] && !s[i - 2])) r[k++] = s[i];
    bits_t b = { r, k * 8, 24, 0 };
    ue(&b);
    *chroma = 1; *luma8 = *chroma8 = 0;
    uint32_t planes = 0;
    if (high(r[0])) {
        if ((*chroma = ue(&b)) == 3) planes = bit(&b);
        *luma8 = ue(&b); *chroma8 = ue(&b);
        bit(&b);
        if (bit(&b))
            for (int i = 0; i < (*chroma == 3 ? 12 : 8); i++) {
                if (!bit(&b)) continue;
                int last = 8, next = 8;
                for (int j = 0; j < (i < 6 ? 16 : 64) && !b.over; j++) {
                    if (next) next = (last + se(&b) + 256) & 255;
                    if (next) last = next;
                }
            }
    }
    ue(&b);
    const uint32_t poc = ue(&b);
    if (poc == 0) ue(&b);
    else if (poc == 1) {
        bit(&b); se(&b); se(&b);
        for (uint32_t i = ue(&b); i && !b.over; i--) se(&b);
    }
    ue(&b); bit(&b);
    const uint64_t mw = (uint64_t)ue(&b) + 1, mh = (uint64_t)ue(&b) + 1;
    const uint32_t frames = bit(&b);
    if (!frames) bit(&b);
    bit(&b);
    uint64_t cl = 0, cr = 0, ct = 0, cb = 0;
    if (bit(&b)) { cl = ue(&b); cr = ue(&b); ct = ue(&b); cb = ue(&b); }
    if (b.over || *chroma > 3 || *luma8 > 6 || *chroma8 > 6 || mw > 512 || mh > 512) return -1;
    const uint32_t c = planes ? 0 : *chroma;
    const uint64_t cx = c == 1 || c == 2 ? 2 : 1, cy = (c == 1 ? 2 : 1) * (2 - frames);
    const uint64_t pw = mw * 16, ph = mh * 16 * (2 - frames), xw = (cl + cr) * cx, xh = (ct + cb) * cy;
    if (xw >= pw || xh >= ph) return -1;
    *w = (int)(pw - xw); *h = (int)(ph - xh);
    return 0;
}

int h264_config_read(h264_config *c, const uint8_t *au, size_t n)
{
    size_t pos = 0, k;
    uint32_t x, y, z;
    memset(c, 0, sizeof *c);
    for (const uint8_t *p; (p = nal(au, n, &pos, &k));) {
        if (!k || k > H264_SET_MAX) continue;
        if ((p[0] & 31) == 7 && !c->nsps) memcpy(c->sps, p, c->nsps = k);
        if ((p[0] & 31) == 8 && !c->npps) memcpy(c->pps, p, c->npps = k);
    }
    return c->nsps && c->npps ? sps_read(c->sps, c->nsps, &c->w, &c->h, &x, &y, &z) : -1;
}

int h264_config_same(const h264_config *a, const h264_config *b)
{
    return a->nsps == b->nsps && a->npps == b->npps && !memcmp(a->sps, b->sps, a->nsps) && !memcmp(a->pps, b->pps, a->npps);
}

/* ---- boxes ---- */

static void matrix(mp4_buf *b)
{
    static const uint32_t M[9] = { 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000 };
    for (int i = 0; i < 9; i++) put(b, M[i], 4);
}

static void stsd(mp4_buf *b, const h264_config *c)
{
    int w, h;
    uint32_t chroma, luma8, chroma8;
    const size_t o = full(b, "stsd", 0);
    put(b, 1, 4);
    const size_t a = box(b, "avc1");
    zero(b, 6); put(b, 1, 2); zero(b, 16);
    put(b, (uint64_t)c->w, 2); put(b, (uint64_t)c->h, 2);
    put(b, 0x480000, 4); put(b, 0x480000, 4); zero(b, 4);
    put(b, 1, 2); zero(b, 32); put(b, 24, 2); put(b, 0xffff, 2);
    const size_t v = box(b, "avcC");
    put(b, 1, 1); bytes(b, c->sps + 1, 3); put(b, 0xff, 1);     /* lengths of 4 bytes */
    put(b, 0xe1, 1); put(b, c->nsps, 2); bytes(b, c->sps, c->nsps);
    put(b, 1, 1); put(b, c->npps, 2); bytes(b, c->pps, c->npps);
    if (high(c->sps[1]) && !sps_read(c->sps, c->nsps, &w, &h, &chroma, &luma8, &chroma8)) {
        put(b, 0xfc | chroma, 1); put(b, 0xf8 | luma8, 1); put(b, 0xf8 | chroma8, 1); put(b, 0, 1);
    }
    end(b, v); end(b, a); end(b, o);
}

/* The index of every picture; with none of them (`whole` 0) the head of a file in fragments */
static void stbl(mp4_buf *b, const mp4 *m, int whole)
{
    const uint32_t n = whole ? len(&m->size) : 0, chunks = whole ? len(&m->chunk) : 0;
    const size_t o = box(b, "stbl");
    stsd(b, &m->c);
    size_t x = full(b, "stts", 0), at_n = b->n;
    uint32_t runs = 0;
    put(b, 0, 4);
    for (uint32_t i = 0, k; i < n; i += k, runs++) {
        for (k = 1; i + k < n && at(&m->delta, i + k) == at(&m->delta, i); k++) {}
        put(b, k, 4); put(b, at(&m->delta, i), 4);
    }
    if (!b->failed) be(b->p + at_n, runs, 4);
    end(b, x);
    if (whole) {
        x = full(b, "stss", 0);
        put(b, len(&m->keys), 4);
        for (uint32_t i = 0; i < len(&m->keys); i++) put(b, at(&m->keys, i), 4);
        end(b, x);
    }
    x = full(b, "stsc", 0); at_n = b->n;
    runs = 0;
    put(b, 0, 4);
    for (uint32_t i = 0; i < chunks; i++) {
        if (i && at(&m->count, i) == at(&m->count, i - 1)) continue;
        put(b, i + 1, 4); put(b, at(&m->count, i), 4); put(b, 1, 4);
        runs++;
    }
    if (!b->failed) be(b->p + at_n, runs, 4);
    end(b, x);
    x = full(b, "stsz", 0);
    put(b, 0, 4); put(b, n, 4);
    for (uint32_t i = 0; i < n; i++) put(b, at(&m->size, i), 4);
    end(b, x);
    x = full(b, "stco", 0);
    put(b, chunks, 4);
    for (uint32_t i = 0; i < chunks; i++) put(b, at(&m->chunk, i), 4);
    end(b, x); end(b, o);
}

static void moov(mp4_buf *b, const mp4 *m, int whole)
{
    uint64_t ticks = 0;
    for (uint32_t i = 0; whole && i < len(&m->delta); i++) ticks += at(&m->delta, i);
    const uint32_t ms = (uint32_t)(ticks * 1000 / TICKS);
    const size_t o = box(b, "moov");
    /* no dates: the goggles' clock starts wrong after a power cycle */
    size_t x = full(b, "mvhd", 0);
    zero(b, 8); put(b, 1000, 4); put(b, ms, 4); put(b, 0x10000, 4); put(b, 0x100, 2); zero(b, 10);
    matrix(b); zero(b, 24); put(b, 2, 4);
    end(b, x);
    const size_t trak = box(b, "trak");
    x = full(b, "tkhd", 3);
    zero(b, 8); put(b, 1, 4); zero(b, 4); put(b, ms, 4); zero(b, 16);
    matrix(b); put(b, (uint64_t)m->c.w << 16, 4); put(b, (uint64_t)m->c.h << 16, 4);
    end(b, x);
    const size_t mdia = box(b, "mdia");
    x = full(b, "mdhd", 1u << 24);
    zero(b, 16); put(b, TICKS, 4); put(b, ticks, 8); put(b, 0x55c4, 2); zero(b, 2);
    end(b, x);
    x = full(b, "hdlr", 0);
    zero(b, 4); bytes(b, "vide", 4); zero(b, 12); bytes(b, "Goggles screen", 15);
    end(b, x);
    const size_t minf = box(b, "minf");
    x = full(b, "vmhd", 1); zero(b, 8); end(b, x);
    const size_t dinf = box(b, "dinf");
    x = full(b, "dref", 0); put(b, 1, 4);
    end(b, full(b, "url ", 1));
    end(b, x); end(b, dinf);
    stbl(b, m, whole);
    end(b, minf); end(b, mdia); end(b, trak);
    if (!whole) {
        const size_t mvex = box(b, "mvex");
        x = full(b, "trex", 0); put(b, 1, 4); put(b, 1, 4); zero(b, 12);
        end(b, x); end(b, mvex);
    }
    end(b, o);
}

/* ---- the file ---- */

static int store(mp4 *m, uint64_t off, const void *data, size_t n)
{
    for (const uint8_t *p = data; n;) {
        const ssize_t k = pwrite(m->fd, p, n, (off_t)off);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) { if (!k) errno = EIO; return -1; }
        p += k; off += (uint64_t)k; n -= (size_t)k;
    }
    return 0;
}

static const uint8_t FTYP[] = { 0, 0, 0, 32, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm', 0, 0, 2, 0,
                                'i', 's', 'o', 'm', 'i', 's', 'o', '5', 'a', 'v', 'c', '1', 'm', 'p', '4', '1' };
#define HOLE sizeof FTYP                /* a free box of 16 bytes: mp4_close makes it the head of an mdat */

int mp4_open(mp4 *m, int fd, const h264_config *c)
{
    memset(m, 0, sizeof *m);
    m->fd = fd; m->c = *c;
    mp4_buf b = { 0 };
    bytes(&b, FTYP, sizeof FTYP);
    const size_t hole = box(&b, "free");
    zero(&b, 8); end(&b, hole);
    moov(&b, m, 0);
    int r = -1;
    if (b.failed) errno = ENOMEM;
    else r = store(m, 0, b.p, b.n);
    m->end = b.n;
    m->failed = r != 0;
    free(b.p);
    return r;
}

/* After a failure: only what is in the file counts */
static void trim(mp4 *m)
{
    m->size.n = m->delta.n = 4 * (size_t)m->first;
    m->chunk.n = m->count.n = 4 * (size_t)m->written;
    while (m->keys.n && at(&m->keys, len(&m->keys) - 1) > m->first) m->keys.n -= 4;
    m->frag.n = 0;
}

/* The filled fragment: its index, then its pictures. One that does not fit is cut off and forgotten */
static int flush(mp4 *m)
{
    const uint32_t n = len(&m->size) - m->first;
    mp4_buf b = { 0 };
    if (!n) return 0;
    const size_t moof = box(&b, "moof");
    size_t x = full(&b, "mfhd", 0); put(&b, m->written + 1, 4); end(&b, x);
    const size_t traf = box(&b, "traf");
    x = full(&b, "tfhd", 0x20000); put(&b, 1, 4); end(&b, x);
    x = full(&b, "tfdt", 1u << 24); put(&b, m->base, 8); end(&b, x);
    x = full(&b, "trun", 0x701);
    put(&b, n, 4);
    const size_t off = b.n;
    put(&b, 0, 4);
    uint64_t ticks = 0;
    uint32_t key = len(&m->keys);
    while (key && at(&m->keys, key - 1) > m->first) key--;
    for (uint32_t i = m->first; i < m->first + n; i++) {
        const int is_key = key < len(&m->keys) && at(&m->keys, key) == i + 1;
        key += (uint32_t)is_key;
        put(&b, at(&m->delta, i), 4); put(&b, at(&m->size, i), 4); put(&b, is_key ? KEY_FLAGS : DELTA_FLAGS, 4);
        ticks += at(&m->delta, i);
    }
    end(&b, x); end(&b, traf); end(&b, moof);
    if (!b.failed) be(b.p + off, b.n + 8, 4);
    put(&b, m->frag.n + 8, 4); bytes(&b, "mdat", 4);
    const uint64_t data = m->end + b.n;
    u32(&m->chunk, (uint32_t)data); u32(&m->count, n);
    int r = -1;
    if (b.failed || m->chunk.failed || m->count.failed) errno = ENOMEM;
    else if (data + m->frag.n > UINT32_MAX) errno = EFBIG;
    else if (!(r = store(m, m->end, b.p, b.n))) r = store(m, data, m->frag.p, m->frag.n);
    free(b.p);
    if (r) {
        const int e = errno;
        m->failed = 1;
        if (ftruncate(m->fd, (off_t)m->end)) { /* what is behind the last whole fragment is skipped by readers */ }
        errno = e;
        return -1;
    }
    m->end = data + m->frag.n;
    m->base += ticks;
    m->first += n;
    m->written++;
    m->frag.n = 0;
    return 0;
}

static int has_picture(const uint8_t *au, size_t n)
{
    size_t pos = 0, k;
    for (const uint8_t *p; (p = nal(au, n, &pos, &k));)
        if (k && (p[0] & 31) >= 1 && (p[0] & 31) <= 5) return 1;
    return 0;
}

int mp4_picture(mp4 *m, const uint8_t *au, size_t n, int key, uint64_t us)
{
    if (m->failed) { errno = EIO; return -1; }
    if (!has_picture(au, n)) return 0;
    const uint32_t count = len(&m->size);
    if (!count) { m->t0 = us; key = 1; }
    uint64_t t = us > m->t0 ? ((us - m->t0) * 9 + 50) / 100 : 0;        /* 90 kHz, from the start: nothing adds up */
    if (count) {                        /* only now is it known how long the one before was shown */
        if (t <= m->last) t = m->last + 1;
        const uint64_t d = t - m->last;
        const uint32_t v = d > INT32_MAX ? INT32_MAX : (uint32_t)d;
        memcpy(m->delta.p + m->delta.n - 4, &v, 4);
        m->last += v;
        if ((key || m->frag.n > FRAG_BYTES || m->last - m->base >= FRAG_TICKS) && flush(m)) return -1;
    }
    const size_t from = m->frag.n;
    size_t pos = 0, k;
    for (const uint8_t *p; (p = nal(au, n, &pos, &k));) {
        const int type = k ? p[0] & 31 : 0;
        if (!type || type == 7 || type == 8 || type == 9 || type == 12) continue;       /* in avcC, or nothing to show */
        put(&m->frag, k, 4); bytes(&m->frag, p, k);
    }
    u32(&m->size, (uint32_t)(m->frag.n - from)); u32(&m->delta, TICKS / 30);        /* the film's last one keeps that */
    if (key) u32(&m->keys, count + 1);
    if (m->frag.failed || m->size.failed || m->delta.failed || m->keys.failed) { m->failed = 1; errno = ENOMEM; return -1; }
    return 0;
}

int mp4_close(mp4 *m)
{
    int r = 0, e = 0;
    if (!m->failed && (r = flush(m))) e = errno;
    if (m->failed) trim(m);
    if (!len(&m->chunk)) { r = -1; e = e ? e : ENODATA; }
    else {
        mp4_buf b = { 0 };
        uint8_t head[16];
        moov(&b, m, 1);
        be(head, 1, 4); memcpy(head + 4, "mdat", 4); be(head + 8, m->end - HOLE, 8);
        /* the index is on the card before the fragments' own ones go */
        if (b.failed) { r = -1; e = ENOMEM; }
        else if (store(m, m->end, b.p, b.n) || fsync(m->fd) || store(m, HOLE, head, sizeof head) || fsync(m->fd)) { r = -1; e = errno; }
        else m->end += b.n;
        free(b.p);
    }
    free(m->frag.p); free(m->size.p); free(m->delta.p); free(m->keys.p); free(m->chunk.p); free(m->count.p);
    m->frag = m->size = m->delta = m->keys = m->chunk = m->count = (mp4_buf){ 0 };
    if (r) errno = e;
    return r;
}

uint64_t mp4_bytes(const mp4 *m) { return m->end + m->frag.n; }
uint32_t mp4_ms(const mp4 *m) { return (uint32_t)(m->last / (TICKS / 1000)); }

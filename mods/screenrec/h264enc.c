// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * ITU-T H.264. A block (macroblock) is one of three:
 *   P_Skip        as in the picture before, at the same place
 *   P_L0_16x16    the picture before at the same place, and what is missing (motion vector 0, so its prediction, the
 *                 median of neighbours that are all 0, is 0 too)
 *   I_NxN (4x4)   from the lines above and to the left; for new content
 * The loop filter is off, so the shown picture is one buffer changed in place: a block only looks at itself in the
 * picture before, and at its neighbours in this one.
 */
#include <stdlib.h>
#include <string.h>

#include "h264enc.h"

#define SLICES_MAX 8
#define MB_BYTES_MAX 1200               /* more than a block can take from qp 10 on: 384 coefficients, 25 bits each */

/* ---- bits ---- */

typedef struct { uint8_t *p; size_t n, cap; uint64_t hold; int bits; } bs_t;

static void put(bs_t *b, int n, uint32_t v)     /* n <= 32 */
{
    b->hold = b->hold << n | (v & (uint32_t)((1ull << n) - 1));
    for (b->bits += n; b->bits >= 8; b->bits -= 8)
        if (b->n < b->cap) b->p[b->n++] = (uint8_t)(b->hold >> (b->bits - 8));
}
static void ue(bs_t *b, uint32_t v)
{
    int k = 0;
    while ((v + 1) >> (k + 1)) k++;
    put(b, k, 0);
    put(b, k + 1, v + 1);
}
static void se(bs_t *b, int v) { ue(b, v > 0 ? 2 * (uint32_t)v - 1 : 2 * (uint32_t)-v); }
static void trail(bs_t *b) { put(b, 1, 1); if (b->bits) put(b, 8 - b->bits, 0); }

/* ---- tables: 9-5, 9-7 to 9-10 (codes and lengths), 9-4 (coded_block_pattern) and 8.5 ---- */

static const uint8_t TOKEN_LEN[4][17][4] = {
    { {1}, {6,2}, {8,6,3}, {9,8,7,5}, {10,9,8,6}, {11,10,9,7}, {13,11,10,8}, {13,13,11,9}, {13,13,13,10}, {14,14,13,11},
      {14,14,14,13}, {15,15,14,14}, {15,15,15,14}, {16,15,15,15}, {16,16,16,15}, {16,16,16,16}, {16,16,16,16} },
    { {2}, {6,2}, {6,5,3}, {7,6,6,4}, {8,6,6,4}, {8,7,7,5}, {9,8,8,6}, {11,9,9,6}, {11,11,11,7}, {12,11,11,9},
      {12,12,12,11}, {12,12,12,11}, {13,13,13,12}, {13,13,13,13}, {13,14,13,13}, {14,14,14,13}, {14,14,14,14} },
    { {4}, {6,4}, {6,5,4}, {6,5,5,4}, {7,5,5,4}, {7,5,5,4}, {7,6,6,4}, {7,6,6,4}, {8,7,7,5}, {8,8,7,6},
      {9,8,8,7}, {9,9,8,8}, {9,9,9,8}, {10,9,9,9}, {10,10,10,10}, {10,10,10,10}, {10,10,10,10} },
    { {6}, {6,6}, {6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6},
      {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6}, {6,6,6,6} },
};
static const uint8_t TOKEN[4][17][4] = {
    { {1}, {5,1}, {7,4,1}, {7,6,5,3}, {7,6,5,3}, {7,6,5,4}, {15,6,5,4}, {11,14,5,4}, {8,10,13,4}, {15,14,9,4},
      {11,10,13,12}, {15,14,9,12}, {11,10,13,8}, {15,1,9,12}, {11,14,13,8}, {7,10,9,12}, {4,6,5,8} },
    { {3}, {11,2}, {7,7,3}, {7,10,9,5}, {7,6,5,4}, {4,6,5,6}, {7,6,5,8}, {15,6,5,4}, {11,14,13,4}, {15,10,9,4},
      {11,14,13,12}, {8,10,9,8}, {15,14,13,12}, {11,10,9,12}, {7,11,6,8}, {9,8,10,1}, {7,6,5,4} },
    { {15}, {15,14}, {11,15,13}, {8,12,14,12}, {15,10,11,11}, {11,8,9,10}, {9,14,13,9}, {8,10,9,8}, {15,14,13,13}, {11,14,10,12},
      {15,10,13,12}, {11,14,9,12}, {8,10,13,8}, {13,7,9,12}, {9,12,11,10}, {5,8,7,6}, {1,4,3,2} },
    { {3}, {0,1}, {4,5,6}, {8,9,10,11}, {12,13,14,15}, {16,17,18,19}, {20,21,22,23}, {24,25,26,27}, {28,29,30,31}, {32,33,34,35},
      {36,37,38,39}, {40,41,42,43}, {44,45,46,47}, {48,49,50,51}, {52,53,54,55}, {56,57,58,59}, {60,61,62,63} },
};
static const uint8_t TOKEN_DC_LEN[5][4] = { {2}, {6,1}, {6,6,3}, {6,7,7,6}, {6,8,8,7} };
static const uint8_t TOKEN_DC[5][4] = { {1}, {7,1}, {4,6,1}, {3,3,2,5}, {2,3,2,0} };

static const uint8_t ZEROS_LEN[15][16] = {
    {1,3,3,4,4,5,5,6,6,7,7,8,8,9,9,9}, {3,3,3,3,3,4,4,4,4,5,5,6,6,6,6}, {4,3,3,3,4,4,3,3,4,5,5,6,5,6}, {5,3,4,4,3,3,3,4,3,4,5,5,5},
    {4,4,4,3,3,3,3,3,4,5,4,5}, {6,5,3,3,3,3,3,3,4,3,6}, {6,5,3,3,3,2,3,4,3,6}, {6,4,5,3,2,2,3,3,6}, {6,6,4,2,2,3,2,5},
    {5,5,3,2,2,2,4}, {4,4,3,3,1,3}, {4,4,2,1,3}, {3,3,1,2}, {2,2,1}, {1,1},
};
static const uint8_t ZEROS[15][16] = {
    {1,3,2,3,2,3,2,3,2,3,2,3,2,3,2,1}, {7,6,5,4,3,5,4,3,2,3,2,3,2,1,0}, {5,7,6,5,4,3,4,3,2,3,2,1,1,0}, {3,7,5,4,6,5,4,3,3,2,2,1,0},
    {5,4,3,7,6,5,4,3,2,1,1,0}, {1,1,7,6,5,4,3,2,1,1,0}, {1,1,5,4,3,3,2,1,1,0}, {1,1,1,3,3,2,2,1,0}, {1,0,1,3,2,1,1,1},
    {1,0,1,3,2,1,1}, {0,1,1,2,1,3}, {0,1,1,1,1}, {0,1,1,1}, {0,1,1}, {0,1},
};
static const uint8_t ZEROS_DC_LEN[3][4] = { {1,2,3,3}, {1,2,2}, {1,1} };
static const uint8_t ZEROS_DC[3][4] = { {1,1,1,0}, {1,1,0}, {1,0} };
static const uint8_t RUN_LEN[7][15] = { {1,1}, {1,2,2}, {2,2,2,2}, {2,2,2,3,3}, {2,2,3,3,3,3}, {2,3,3,3,3,3,3}, {3,3,3,3,3,3,3,4,5,6,7,8,9,10,11} };
static const uint8_t RUN[7][15] = { {1,0}, {1,1,0}, {3,2,1,0}, {3,2,1,1,0}, {3,2,3,2,1,0}, {3,0,1,3,2,5,4}, {7,6,5,4,3,2,1,1,1,1,1,1,1,1,1} };

/* coded_block_pattern of each code number: I_NxN, then inter */
static const uint8_t CBP[2][48] = {
    { 47,31,15,0,23,27,29,30,7,11,13,14,39,43,45,46,16,3,5,10,12,19,21,26,28,35,37,42,44,1,2,4,8,17,18,20,24,6,9,22,25,32,33,34,36,40,38,41 },
    { 0,16,1,2,4,8,32,3,5,10,12,15,47,7,11,13,14,6,9,31,35,37,42,44,33,34,36,40,39,43,45,46,17,18,20,24,19,21,26,28,23,27,29,30,22,25,38,41 },
};

static const uint8_t ZIGZAG[16] = { 0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15 };
static const uint16_t MF[6][3] = { {13107,5243,8066}, {11916,4660,7490}, {10082,4194,6554}, {9362,3647,5825}, {8192,3355,5243}, {7282,2893,4559} };
static const uint8_t DQ[6][3] = { {10,16,13}, {11,18,14}, {13,20,16}, {14,23,18}, {16,25,20}, {18,29,23} };
static const uint8_t KIND[16] = { 0,2,0,2, 2,1,2,1, 0,2,0,2, 2,1,2,1 };         /* which of the three a place takes */
static const uint8_t CHROMA_QP[22] = { 29,30,31,32,32,33,34,34,35,35,36,36,37,37,37,38,38,38,39,39,39,39 };
/* The 4x4 blocks of a macroblock in coding order */
static const uint8_t BX[16] = { 0,1,0,1, 2,3,2,3, 0,1,0,1, 2,3,2,3 }, BY[16] = { 0,0,1,1, 0,0,1,1, 2,2,3,3, 2,2,3,3 };

typedef struct { int32_t mf[16], dq[16]; int qbits, intra, inter; } quant_t;

struct h264enc {
    int w, h, mw, mh, qp, slices, key;
    unsigned frame_num, idr;
    uint8_t *src[3], *rec[3];           /* the picture given, and the one shown */
    uint8_t *count[3];                  /* coefficients per 4x4 block: Y, U, V (CAVLC's context) */
    int8_t *mode;                       /* prediction per 4x4 block of Y; 2 (DC) where the block is not I_NxN */
    uint8_t *lines[SLICES_MAX];         /* 16 lines as given */
    bs_t bs[SLICES_MAX];
    unsigned changed[SLICES_MAX];
    quant_t q[2];                       /* Y; U and V */
    uint8_t cbp_code[2][48];
    uint8_t head[128];
    size_t nhead;
};

/* ---- a block of coefficients: 9.2 ---- */

static int residual(bs_t *b, const int16_t *c, int max, int nc)         /* c in scan order; nc < 0: chroma DC. The count */
{
    int16_t level[16];
    uint8_t run[16];
    int n = 0, zeros = 0, r = 0, ones = 0;
    for (int i = max - 1; i >= 0; i--) {
        if (c[i]) {
            if (n) run[n - 1] = (uint8_t)r;
            level[n++] = c[i];
            r = 0;
        } else if (n) { r++; zeros++; }
    }
    if (n) run[n - 1] = (uint8_t)r;
    while (ones < 3 && ones < n && (level[ones] == 1 || level[ones] == -1)) ones++;
    if (nc < 0) put(b, TOKEN_DC_LEN[n][ones], TOKEN_DC[n][ones]);
    else {
        const int t = nc < 2 ? 0 : nc < 4 ? 1 : nc < 8 ? 2 : 3;
        put(b, TOKEN_LEN[t][n][ones], TOKEN[t][n][ones]);
    }
    if (!n) return 0;
    for (int i = 0; i < ones; i++) put(b, 1, level[i] < 0);
    for (int i = ones, sl = n > 10 && ones < 3; i < n; i++) {
        const int v = level[i], a = v < 0 ? -v : v;
        int code = 2 * a - 2 + (v < 0);
        if (i == ones && ones < 3) code -= 2;
        if (!sl && code < 14) put(b, code + 1, 1);
        else if (!sl && code < 30) { put(b, 15, 1); put(b, 4, (uint32_t)code - 14); }
        else if (sl && code < 15 << sl) { put(b, (code >> sl) + 1, 1); put(b, sl, (uint32_t)code & ((1u << sl) - 1)); }
        else {
            code -= sl ? 15 << sl : 30;
            int p = 15;
            while (code >= 1 << (p - 3)) { code -= 1 << (p - 3); p++; }
            put(b, p + 1, 1);
            put(b, p - 3, (uint32_t)code);
        }
        if (!sl) sl = 1;
        if (a > 3 << (sl - 1) && sl < 6) sl++;
    }
    if (n < max) {
        if (nc < 0) put(b, ZEROS_DC_LEN[n - 1][zeros], ZEROS_DC[n - 1][zeros]);
        else put(b, ZEROS_LEN[n - 1][zeros], ZEROS[n - 1][zeros]);
    }
    for (int i = 0; i < n - 1 && zeros; i++) {
        const int t = zeros > 6 ? 6 : zeros - 1;
        put(b, RUN_LEN[t][run[i]], RUN[t][run[i]]);
        zeros -= run[i];
    }
    return n;
}

/* ---- transform: 8.5.12 and its forward side ---- */

static void forward(const uint8_t *s, int ss, const uint8_t *p, int ps, int32_t *o)
{
    int32_t t[16];
    for (int i = 0; i < 4; i++, s += ss, p += ps) {
        const int a = s[0] - p[0], b = s[1] - p[1], c = s[2] - p[2], d = s[3] - p[3];
        const int e = a + d, f = b + c, g = b - c, h = a - d;
        t[4 * i] = e + f; t[4 * i + 1] = 2 * h + g; t[4 * i + 2] = e - f; t[4 * i + 3] = h - 2 * g;
    }
    for (int i = 0; i < 4; i++) {
        const int e = t[i] + t[12 + i], f = t[4 + i] + t[8 + i], g = t[4 + i] - t[8 + i], h = t[i] - t[12 + i];
        o[i] = e + f; o[4 + i] = 2 * h + g; o[8 + i] = e - f; o[12 + i] = h - 2 * g;
    }
}

static uint8_t clip(int v) { return (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v); }

static void inverse(int32_t *d, const uint8_t *p, int ps, uint8_t *o, int os)
{
    for (int i = 0; i < 16; i += 4) {
        const int e = d[i] + d[i + 2], f = d[i] - d[i + 2], g = (d[i + 1] >> 1) - d[i + 3], h = d[i + 1] + (d[i + 3] >> 1);
        d[i] = e + h; d[i + 1] = f + g; d[i + 2] = f - g; d[i + 3] = e - h;
    }
    int32_t r[16];
    for (int i = 0; i < 4; i++) {
        const int e = d[i] + d[8 + i], f = d[i] - d[8 + i], g = (d[4 + i] >> 1) - d[12 + i], h = d[4 + i] + (d[12 + i] >> 1);
        r[i] = e + h; r[4 + i] = f + g; r[8 + i] = f - g; r[12 + i] = e - h;
    }
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) o[y * os + x] = clip(p[y * ps + x] + ((r[4 * y + x] + 32) >> 6));
}

/* Levels in scan order and the coefficients they stand for, from `from` on: whether any is there */
static int quantise(const quant_t *q, int round, int32_t *c, int16_t *level, int from)
{
    int any = 0;
    for (int k = from; k < 16; k++) {
        const int i = ZIGZAG[k];
        const int32_t a = c[i] < 0 ? -c[i] : c[i], l = (a * q->mf[i] + round) >> q->qbits, v = c[i] < 0 ? -l : l;
        level[k - from] = (int16_t)v;
        c[i] = v * q->dq[i];
        any |= v;
    }
    return any != 0;
}

static void quant_init(quant_t *q, int qp)
{
    q->qbits = 15 + qp / 6;
    q->intra = (1 << q->qbits) / 3;
    q->inter = (1 << q->qbits) / 6;
    for (int i = 0; i < 16; i++) { q->mf[i] = MF[qp % 6][KIND[i]]; q->dq[i] = DQ[qp % 6][KIND[i]] << (qp / 6); }
}

/* ---- one macroblock ---- */

static int sad(const uint8_t *a, int as, const uint8_t *b, int bs, int n)
{
    int s = 0;
    for (int y = 0; y < n; y++, a += as, b += bs) for (int x = 0; x < n; x++) s += abs(a[x] - b[x]);
    return s;
}

/* Prediction 0 (from above), 1 (from the left) or 2 (their mean) of a 4x4 block; up, left: whether they are there */
static void predict(const uint8_t *r, int stride, int mode, int up, int left, uint8_t *o)
{
    int dc = 0;
    if (mode == 2) {
        for (int i = 0; i < 4; i++) dc += (up ? r[i - stride] : 0) + (left ? r[i * stride - 1] : 0);
        dc = up && left ? (dc + 4) >> 3 : up || left ? (dc + 2) >> 2 : 128;
    }
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) o[4 * y + x] = (uint8_t)(mode == 0 ? r[x - stride] : mode == 1 ? r[y * stride - 1] : dc);
}

typedef struct { int16_t y[16][16], dc[2][4], ac[2][4][15]; int cbp; uint8_t mode[16]; } mb_t;

/* U and V: 4:2:0, a 2x2 transform over the four blocks' means */
static void chroma(h264enc *e, int mx, int my, int intra, int up, int left, mb_t *m)
{
    const int s = e->mw * 8;
    int has_dc = 0, has_ac = 0;
    int32_t c[2][4][16];
    uint8_t pred[2][64];
    for (int p = 0; p < 2; p++) {
        const uint8_t *src = e->src[p + 1] + (size_t)(my * 8 * s + mx * 8);
        const uint8_t *r = e->rec[p + 1] + (size_t)(my * 8 * s + mx * 8);
        for (int k = 0; k < 4; k++) {
            const int x = 4 * (k & 1), y = 4 * (k >> 1);
            uint8_t *o = pred[p] + 8 * y + x;
            if (intra) {                /* DC: 8.3.4.1 to 8.3.4.3, a corner block prefers its own side */
                int a = 0, b = 0, dc;
                for (int i = 0; i < 4; i++) { a += up ? r[x + i - s] : 0; b += left ? r[(y + i) * s - 1] : 0; }
                if (up && left && (k == 0 || k == 3)) dc = (a + b + 4) >> 3;
                else if (up && (k != 2 || !left)) dc = (a + 2) >> 2;
                else if (left) dc = (b + 2) >> 2;
                else dc = 128;
                for (int i = 0; i < 4; i++) memset(o + 8 * i, dc, 4);
            } else for (int i = 0; i < 4; i++) memcpy(o + 8 * i, r + (y + i) * s + x, 4);
            forward(src + y * s + x, s, o, 8, c[p][k]);
        }
        const int32_t a = c[p][0][0], b = c[p][1][0], d = c[p][2][0], f = c[p][3][0];
        const int32_t h[4] = { a + b + d + f, a - b + d - f, a + b - d - f, a - b - d + f };
        const quant_t *q = &e->q[1];
        for (int k = 0; k < 4; k++) {
            const int32_t v = h[k] < 0 ? -h[k] : h[k], l = (v * q->mf[0] + 2 * (intra ? q->intra : q->inter)) >> (q->qbits + 1);
            m->dc[p][k] = (int16_t)(h[k] < 0 ? -l : l);
            has_dc |= l != 0;
        }
        for (int k = 0; k < 4; k++) has_ac |= quantise(q, intra ? q->intra : q->inter, c[p][k], m->ac[p][k], 1);
    }
    for (int p = 0; p < 2; p++) {
        uint8_t *r = e->rec[p + 1] + (size_t)(my * 8 * s + mx * 8);
        const int32_t a = m->dc[p][0], b = m->dc[p][1], d = m->dc[p][2], f = m->dc[p][3];
        const int32_t h[4] = { a + b + d + f, a - b + d - f, a + b - d - f, a - b - d + f };
        for (int k = 0; k < 4; k++) {
            const int x = 4 * (k & 1), y = 4 * (k >> 1);
            c[p][k][0] = (h[k] * e->q[1].dq[0]) >> 1;
            inverse(c[p][k], pred[p] + 8 * y + x, 8, r + y * s + x, s);
        }
    }
    m->cbp |= has_ac ? 32 : has_dc ? 16 : 0;
}

/* The coefficients of a block, with the counts its neighbours will ask for */
static void write_residual(h264enc *e, bs_t *b, int mx, int my, int up, int left, const mb_t *m)
{
    const int s = 4 * e->mw, cs = 2 * e->mw;
    for (int k = 0; k < 16; k++) {
        const int x = BX[k], y = BY[k];
        uint8_t *n = e->count[0] + (size_t)((4 * my + y) * s + 4 * mx + x);
        if (!(m->cbp >> (k / 4) & 1)) { *n = 0; continue; }
        const int l = x || left, u = y || up, a = l ? n[-1] : 0, c = u ? n[-s] : 0;
        *n = (uint8_t)residual(b, m->y[k], 16, l && u ? (a + c + 1) >> 1 : a + c);
    }
    if (m->cbp & 48) for (int p = 0; p < 2; p++) residual(b, m->dc[p], 4, -1);
    for (int p = 0; p < 2; p++) for (int k = 0; k < 4; k++) {
        const int x = k & 1, y = k >> 1;
        uint8_t *n = e->count[p + 1] + (size_t)((2 * my + y) * cs + 2 * mx + x);
        if (!(m->cbp & 32)) { *n = 0; continue; }
        const int l = x || left, u = y || up, a = l ? n[-1] : 0, c = u ? n[-cs] : 0;
        *n = (uint8_t)residual(b, m->ac[p][k], 15, l && u ? (a + c + 1) >> 1 : a + c);
    }
}

static void clear_context(h264enc *e, int mx, int my)
{
    for (int y = 0; y < 4; y++) {
        memset(e->count[0] + (size_t)((4 * my + y) * 4 * e->mw + 4 * mx), 0, 4);
        memset(e->mode + (size_t)((4 * my + y) * 4 * e->mw + 4 * mx), 2, 4);
    }
    for (int p = 1; p < 3; p++) for (int y = 0; y < 2; y++) memset(e->count[p] + (size_t)((2 * my + y) * 2 * e->mw + 2 * mx), 0, 2);
}

/* How far the best of the three predictions is from a block, from the picture given: cheap, and near enough */
static int intra_cost(const uint8_t *s, int stride, int up, int left)
{
    int sum = 0;
    for (int k = 0; k < 16; k++) {
        const uint8_t *r = s + 4 * BY[k] * stride + 4 * BX[k];
        uint8_t p[16];
        int best = 1 << 30;
        for (int m = 0; m < 3; m++) {
            const int u = BY[k] || up, l = BX[k] || left;
            if ((m == 0 && !u) || (m == 1 && !l)) continue;
            predict(r, stride, m, u, l, p);
            const int d = sad(r, stride, p, 4, 4);
            if (d < best) best = d;
        }
        sum += best;
    }
    return sum;
}

static void inter_mb(h264enc *e, int mx, int my, mb_t *m)
{
    const int s = 16 * e->mw;
    const uint8_t *src = e->src[0] + (size_t)(16 * my * s + 16 * mx);
    uint8_t *r = e->rec[0] + (size_t)(16 * my * s + 16 * mx);
    for (int k = 0; k < 16; k++) {
        const int o = 4 * BY[k] * s + 4 * BX[k];
        int32_t c[16];
        forward(src + o, s, r + o, s, c);
        if (!quantise(&e->q[0], e->q[0].inter, c, m->y[k], 0)) continue;
        m->cbp |= 1 << (k / 4);
        inverse(c, r + o, s, r + o, s);
    }
    chroma(e, mx, my, 0, 0, 0, m);
}

static void intra_mb(h264enc *e, int mx, int my, int up, int left, mb_t *m)
{
    const int s = 16 * e->mw, ms = 4 * e->mw;
    const uint8_t *src = e->src[0] + (size_t)(16 * my * s + 16 * mx);
    uint8_t *r = e->rec[0] + (size_t)(16 * my * s + 16 * mx);
    for (int k = 0; k < 16; k++) {
        const int o = 4 * BY[k] * s + 4 * BX[k], u = BY[k] || up, l = BX[k] || left;
        int8_t *mode = e->mode + (size_t)((4 * my + BY[k]) * ms + 4 * mx + BX[k]);
        const int likely = u && l ? (mode[-1] < mode[-ms] ? mode[-1] : mode[-ms]) : 2;
        uint8_t p[3][16];
        int best = 1 << 30, pick = 2;
        for (int t = 0; t < 3; t++) {
            if ((t == 0 && !u) || (t == 1 && !l)) continue;
            predict(r + o, s, t, u, l, p[t]);
            const int d = sad(src + o, s, p[t], 4, 4) + (t == likely ? 0 : e->qp / 2);
            if (d < best) { best = d; pick = t; }
        }
        *mode = (int8_t)pick;
        m->mode[k] = (uint8_t)(pick == likely ? 8 : pick > likely ? pick - 1 : pick);
        int32_t c[16];
        forward(src + o, s, p[pick], 4, c);
        if (quantise(&e->q[0], e->q[0].intra, c, m->y[k], 0)) m->cbp |= 1 << (k / 4);
        inverse(c, p[pick], 4, r + o, s);
    }
    chroma(e, mx, my, 1, up, left, m);
}

/* ---- a slice ---- */

static void slice_header(h264enc *e, bs_t *b, int first)
{
    ue(b, (uint32_t)first);
    ue(b, e->key ? 7 : 5);              /* all slices of the picture are I, or P */
    ue(b, 0);
    put(b, 8, e->frame_num);
    if (e->key) { ue(b, e->idr); put(b, 2, 0); }
    else put(b, 3, 0);                  /* one reference, in its order; no marking of ours */
    se(b, 0);
    ue(b, 1);                           /* no loop filter */
}

int h264enc_rows(const h264enc *e) { return e->mh; }
void h264enc_slice_rows(const h264enc *e, int slice, int *from, int *to) { *from = e->mh * slice / e->slices; *to = e->mh * (slice + 1) / e->slices; }

void h264enc_slice(h264enc *e, int slice, h264enc_row row, void *ctx)
{
    bs_t *b = &e->bs[slice];
    const int w16 = 16 * e->mw;
    uint8_t *in[3] = { e->lines[slice], e->lines[slice] + 16 * w16, e->lines[slice] + 20 * w16 };
    int from, to;
    uint32_t skipped = 0;
    h264enc_slice_rows(e, slice, &from, &to);
    b->n = 0; b->bits = 0; b->hold = 0;
    e->changed[slice] = 0;
    slice_header(e, b, from * e->mw);
    for (int my = from; my < to; my++) {
        const int given = !row(ctx, slice, my, in[0], in[1], in[2], w16);
        if (!given && !e->key) {
            for (int mx = 0; mx < e->mw; mx++) clear_context(e, mx, my);
            skipped += (uint32_t)e->mw;
            continue;
        }
        for (int y = e->h - 16 * my; y < 16; y++) memcpy(in[0] + y * w16, in[0] + (y - 1) * w16, (size_t)w16);
        for (int y = e->h / 2 - 8 * my; y < 8; y++) for (int p = 1; p < 3; p++) memcpy(in[p] + y * w16 / 2, in[p] + (y - 1) * w16 / 2, (size_t)w16 / 2);
        for (int mx = 0; mx < e->mw; mx++) {
            int same = 1;
            for (int p = 0; given && p < 3; p++) {
                const int n = p ? 8 : 16, s = p ? w16 / 2 : w16;
                uint8_t *d = e->src[p] + (size_t)(my * n * s + mx * n);
                for (int y = 0; y < n; y++) {
                    if (!memcmp(d + y * s, in[p] + y * s + mx * n, (size_t)n)) continue;
                    same = 0;
                    memcpy(d + y * s, in[p] + y * s + mx * n, (size_t)n);
                }
            }
            if (same && !e->key) { clear_context(e, mx, my); skipped++; continue; }
            mb_t m;
            m.cbp = 0;
            const int up = my > from, left = mx > 0;
            const uint8_t *src = e->src[0] + (size_t)(16 * my * w16 + 16 * mx), *rec = e->rec[0] + (size_t)(16 * my * w16 + 16 * mx);
            const int intra = e->key || sad(src, w16, rec, w16, 16) > intra_cost(src, w16, up, left) + 16 * e->qp / 4;
            clear_context(e, mx, my);
            if (intra) intra_mb(e, mx, my, up, left, &m);
            else {
                inter_mb(e, mx, my, &m);
                if (!m.cbp) { skipped++; continue; }    /* the change is below what the quality keeps */
            }
            e->changed[slice]++;
            if (!e->key) { ue(b, skipped); skipped = 0; }
            if (intra) {
                ue(b, e->key ? 0 : 5);
                for (int k = 0; k < 16; k++) { if (m.mode[k] == 8) put(b, 1, 1); else put(b, 4, m.mode[k]); }
                ue(b, 0);               /* U and V from their mean */
            } else { ue(b, 0); se(b, 0); se(b, 0); }
            ue(b, e->cbp_code[!intra][m.cbp]);
            if (m.cbp) se(b, 0);
            write_residual(e, b, mx, my, up, left, &m);
        }
    }
    if (skipped) ue(b, skipped);
    trail(b);
}

/* ---- the picture ---- */

static size_t nal(uint8_t *o, int head, const uint8_t *p, size_t n)     /* 7.4.1: never three bytes like a start code */
{
    uint8_t *s = o;
    int zeros = 0;
    memcpy(o, "\0\0\0\1", 4);
    o[4] = (uint8_t)head;
    for (o += 5; n; n--, p++) {
        if (zeros == 2 && *p <= 3) { *o++ = 3; zeros = 0; }
        zeros = *p ? 0 : zeros + 1;
        *o++ = *p;
    }
    return (size_t)(o - s);
}

static void parameter_sets(h264enc *e)
{
    uint8_t t[64];
    bs_t b = { t, 0, sizeof t, 0, 0 };
    put(&b, 8, 66); put(&b, 8, 0xc0); put(&b, 8, 42);   /* Constrained Baseline, level 4.2 */
    ue(&b, 0); ue(&b, 4);               /* frame_num has 8 bits */
    ue(&b, 2);                          /* pictures are shown in the order they come */
    ue(&b, 1); put(&b, 1, 0);
    ue(&b, (uint32_t)e->mw - 1); ue(&b, (uint32_t)e->mh - 1);
    put(&b, 2, 3);
    const uint32_t cx = (uint32_t)(16 * e->mw - e->w) / 2, cy = (uint32_t)(16 * e->mh - e->h) / 2;
    put(&b, 1, cx || cy);
    if (cx || cy) { ue(&b, 0); ue(&b, cx); ue(&b, 0); ue(&b, cy); }
    put(&b, 1, 1);                      /* VUI: BT.709, limited range; no reordering */
    put(&b, 2, 0);
    put(&b, 1, 1); put(&b, 3, 5); put(&b, 1, 0); put(&b, 1, 1); put(&b, 8, 1); put(&b, 8, 1); put(&b, 8, 1);
    put(&b, 5, 0);
    put(&b, 1, 1); put(&b, 1, 1); ue(&b, 0); ue(&b, 0); ue(&b, 12); ue(&b, 12); ue(&b, 0); ue(&b, 1);
    trail(&b);
    e->nhead = nal(e->head, 0x67, t, b.n);
    b = (bs_t){ t, 0, sizeof t, 0, 0 };
    ue(&b, 0); ue(&b, 0); put(&b, 2, 0); ue(&b, 0); ue(&b, 0); ue(&b, 0); put(&b, 3, 0);
    se(&b, e->qp - 26); se(&b, 0); se(&b, 0);
    put(&b, 3, 4);                      /* slices say whether the loop filter runs */
    trail(&b);
    e->nhead += nal(e->head + e->nhead, 0x68, t, b.n);
}

h264enc *h264enc_new(int w, int h, int qp, int slices)
{
    if (w < 16 || h < 16 || w > 4096 || h > 4096 || w & 1 || h & 1 || qp < 10 || qp > 51) return NULL;
    h264enc *e = calloc(1, sizeof *e);
    if (!e) return NULL;
    e->w = w; e->h = h; e->qp = qp;
    e->mw = (w + 15) / 16; e->mh = (h + 15) / 16;
    e->slices = slices < 1 ? 1 : slices > SLICES_MAX ? SLICES_MAX : slices > e->mh ? e->mh : slices;
    const size_t mbs = (size_t)e->mw * (size_t)e->mh;
    int ok = 1;
    for (int p = 0; p < 3; p++) {
        ok &= (e->src[p] = calloc(mbs, p ? 64 : 256)) != NULL;
        ok &= (e->rec[p] = calloc(mbs, p ? 64 : 256)) != NULL;
        ok &= (e->count[p] = calloc(mbs, p ? 4 : 16)) != NULL;
    }
    ok &= (e->mode = calloc(mbs, 16)) != NULL;
    for (int s = 0; s < e->slices; s++) {
        int from, to;
        h264enc_slice_rows(e, s, &from, &to);
        e->bs[s].cap = (size_t)((to - from) * e->mw) * MB_BYTES_MAX + 64;
        ok &= (e->bs[s].p = malloc(e->bs[s].cap)) != NULL;
        ok &= (e->lines[s] = malloc((size_t)e->mw * 16 * 24)) != NULL;
    }
    if (!ok) { h264enc_free(e); return NULL; }
    quant_init(&e->q[0], qp);
    quant_init(&e->q[1], qp < 30 ? qp : CHROMA_QP[qp - 30]);
    for (int t = 0; t < 2; t++) for (int i = 0; i < 48; i++) e->cbp_code[t][CBP[t][i]] = (uint8_t)i;
    parameter_sets(e);
    return e;
}

void h264enc_free(h264enc *e)
{
    if (!e) return;
    for (int p = 0; p < 3; p++) { free(e->src[p]); free(e->rec[p]); free(e->count[p]); }
    for (int s = 0; s < SLICES_MAX; s++) { free(e->bs[s].p); free(e->lines[s]); }
    free(e->mode);
    free(e);
}

void h264enc_begin(h264enc *e, int key)
{
    e->key = key;
    if (key) { e->frame_num = 0; e->idr ^= 1; }
    else e->frame_num = (e->frame_num + 1) & 255;
}

uint8_t *h264enc_finish(h264enc *e, size_t *n, unsigned *changed)
{
    size_t cap = e->nhead;
    *changed = 0;
    for (int s = 0; s < e->slices; s++) { cap += e->bs[s].n * 3 / 2 + 8; *changed += e->changed[s]; }
    uint8_t *au = malloc(cap);
    *n = 0;
    if (!au) return NULL;
    if (e->key) { memcpy(au, e->head, e->nhead); *n = e->nhead; }
    for (int s = 0; s < e->slices; s++) *n += nal(au + *n, e->key ? 0x65 : 0x61, e->bs[s].p, e->bs[s].n);
    return au;
}

uint8_t *h264enc_still(h264enc *e, size_t *n)
{
    unsigned changed;
    h264enc_begin(e, 0);
    for (int s = 0; s < e->slices; s++) {
        bs_t *b = &e->bs[s];
        int from, to;
        h264enc_slice_rows(e, s, &from, &to);
        b->n = 0; b->bits = 0; b->hold = 0;
        e->changed[s] = 0;
        slice_header(e, b, from * e->mw);
        ue(b, (uint32_t)((to - from) * e->mw));
        trail(b);
    }
    uint8_t *au = h264enc_finish(e, n, &changed);
    if (!au) e->frame_num = (e->frame_num - 1) & 255;
    return au;
}

const uint8_t *h264enc_shown(const h264enc *e, int plane) { return e->rec[plane]; }

// SPDX-License-Identifier: AGPL-3.0-or-later
/* h264enc_test <in.yuv> <w> <h> <qp> <slices> <key every> <out.h264> <shown.yuv> <told>: codes I420 pictures and writes
 * what a decoder must show, for ffmpeg to compare. Prints per picture: the blocks changed and the bytes. told 1: the
 * encoder is told what is as before, rows of blocks and whole pictures, and gives the same. */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "../h264enc.h"

static int w, h, told;
static uint8_t *pic, *was;              /* was: the picture before, or NULL */
static h264enc *e;

static int same(int r)
{
    const int last = 16 * r + 16 > h, n = last ? h - 16 * r : 16, uv = w * h, c = uv / 4;
    return !memcmp(pic + 16 * r * w, was + 16 * r * w, (size_t)(n * w)) &&
           !memcmp(pic + uv + 4 * r * w, was + uv + 4 * r * w, (size_t)(n * w / 4)) &&
           !memcmp(pic + uv + c + 4 * r * w, was + uv + c + 4 * r * w, (size_t)(n * w / 4));
}

static int row(void *ctx, int slice, int r, uint8_t *y, uint8_t *u, uint8_t *v, int w16)
{
    (void)ctx; (void)slice;
    if (told && was && same(r)) return 1;
    const uint8_t *uu = pic + w * h, *vv = uu + w * h / 4;
    memset(y, 7, (size_t)w16 * 16); memset(u, 7, (size_t)w16 * 4); memset(v, 7, (size_t)w16 * 4);
    for (int i = 0; i < 16 && 16 * r + i < h; i++) {
        memcpy(y + i * w16, pic + (16 * r + i) * w, (size_t)w);
        for (int x = w; x < w16; x++) y[i * w16 + x] = y[i * w16 + w - 1];
    }
    for (int i = 0; i < 8 && 8 * r + i < h / 2; i++) {
        memcpy(u + i * w16 / 2, uu + (8 * r + i) * w / 2, (size_t)w / 2);
        memcpy(v + i * w16 / 2, vv + (8 * r + i) * w / 2, (size_t)w / 2);
    }
    return 0;
}
static void *slice(void *a) { h264enc_slice(e, (int)(size_t)a, row, NULL); return NULL; }

int main(int c, char **a)
{
    if (c != 10) return 2;
    w = atoi(a[2]); h = atoi(a[3]); told = atoi(a[9]);
    const int slices = atoi(a[5]), every = atoi(a[6]), w16 = (w + 15) & ~15;
    const size_t size = (size_t)(w * h * 3 / 2);
    FILE *in = fopen(a[1], "rb"), *out = fopen(a[7], "wb"), *shown = fopen(a[8], "wb");
    uint8_t *two = malloc(2 * size);
    pic = two;
    e = h264enc_new(w, h, atoi(a[4]), slices);
    if (!in || !out || !shown || !pic || !e) return 1;
    double worst = 0, sum = 0;
    int n = 0;
    for (; fread(pic, 1, size, in) == size; n++) {
        struct timespec t0, t1;
        pthread_t t[8];
        size_t bytes;
        unsigned changed = 0;
        uint8_t *au;
        clock_gettime(CLOCK_MONOTONIC, &t0);
        if (told && was && n % every && !memcmp(pic, was, size)) au = h264enc_still(e, &bytes);
        else {
            h264enc_begin(e, n % every == 0);
            for (int s = 0; s < slices; s++) pthread_create(&t[s], NULL, slice, (void *)(size_t)s);
            for (int s = 0; s < slices; s++) pthread_join(t[s], NULL);
            au = h264enc_finish(e, &bytes, &changed);
        }
        clock_gettime(CLOCK_MONOTONIC, &t1);
        const double ms = (double)(t1.tv_sec - t0.tv_sec) * 1e3 + (double)(t1.tv_nsec - t0.tv_nsec) / 1e6;
        sum += ms;
        if (ms > worst) worst = ms;
        if (!au || fwrite(au, 1, bytes, out) != bytes) return 1;
        free(au);
        for (int p = 0; p < 3; p++) for (int y = 0; y < (p ? h / 2 : h); y++)
            fwrite(h264enc_shown(e, p) + y * (p ? w16 / 2 : w16), 1, (size_t)(p ? w / 2 : w), shown);
        printf("%u %zu\n", changed, bytes);
        was = pic;
        pic = pic == two ? two + size : two;
    }
    fprintf(stderr, "%d pictures, %.2f ms each, %.2f ms at most\n", n, sum / (n ? n : 1), worst);
    h264enc_free(e);
    free(two);
    return fclose(out) || fclose(shown);
}

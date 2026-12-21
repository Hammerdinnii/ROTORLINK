// SPDX-License-Identifier: AGPL-3.0-or-later
/* A small H.264 encoder for a screen: mostly still, changing in places. A 16x16 block that did not change costs next
 * to nothing in time and bits; one that did is coded against the picture before or by itself, whichever is closer.
 * No motion search, one fixed quality. Constrained Baseline: every player takes it. */
#ifndef SCREENREC_H264ENC_H
#define SCREENREC_H264ENC_H

#include <stddef.h>
#include <stdint.h>

typedef struct h264enc h264enc;

/* w, h: even, at most 4096. qp: 10 (large files) to 51 (poor). slices: parts of a picture that can be coded at once.
 * NULL: no memory, or not such values */
h264enc *h264enc_new(int w, int h, int qp, int slices);
void h264enc_free(h264enc *e);

/* One picture: begin, then h264enc_slice for every slice (from any threads, each slice once), then finish. */
void h264enc_begin(h264enc *e, int key);
int h264enc_rows(const h264enc *e);             /* rows of blocks */
/* The slice's first row of blocks, and behind its last */
void h264enc_slice_rows(const h264enc *e, int slice, int *from, int *to);
/* row() gives 16 lines of the picture from line 16 * row on: Y (stride w16), U and V (stride w16 / 2), w16 being w
 * rounded up to 16. Lines below the picture may hold anything. Or it returns 1 and gives nothing: they are the lines it
 * gave last time (not before the first key picture). */
typedef int (*h264enc_row)(void *ctx, int slice, int row, uint8_t *y, uint8_t *u, uint8_t *v, int w16);
void h264enc_slice(h264enc *e, int slice, h264enc_row row, void *ctx);
/* The access unit, Annex-B, SPS and PPS first in a key picture: malloc'd, the caller's; NULL without memory (the next
 * one must be a key then). *changed: blocks that were not skipped */
uint8_t *h264enc_finish(h264enc *e, size_t *n, unsigned *changed);

/* A picture like the one before, without looking at any: some 50 bytes. malloc'd; NULL without memory (nothing happened) */
uint8_t *h264enc_still(h264enc *e, size_t *n);

/* What a decoder shows now, for the test: planes of w16 x h16 */
const uint8_t *h264enc_shown(const h264enc *e, int plane);

#endif

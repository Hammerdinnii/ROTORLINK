// SPDX-License-Identifier: AGPL-3.0-or-later
/* Physical memory copied out as fast as it goes: a buffer of the display is only whole for about one refresh. */
#ifndef SCREENREC_GRAB_H
#define SCREENREC_GRAB_H

#include <stddef.h>
#include <stdint.h>

#define GRAB_LINE 64                    /* from, to and n are multiples of it */
typedef struct { uint64_t from; uint8_t *to; size_t n; } grab_range;

/* 0, or -1 with errno: no /dev/mem, no memory */
int grab_start(void);
void grab_stop(void);
/* All of it, by several threads. `spoiled` is asked every few ms, from this one, and may end it early.
 * 0: whole; 1: spoiled; -1 with errno: cannot be read.
 * *done, in: pieces that are there already, from the first range's start on; out: those copied before it was spoiled */
int grab(const grab_range *r, int n, unsigned *done, int (*spoiled)(void *), void *ctx);
/* Finds the quicker way for memory like this; until then the plain one is used. `scratch`: twice GRAB_SAMPLE.
 * 0: spoiled before it was known, to be tried again */
#define GRAB_SAMPLE 1048576u
int grab_tune(const grab_range *r, uint8_t *scratch, int (*spoiled)(void *), void *ctx);
const char *grab_way(void);             /* for the log */

#endif

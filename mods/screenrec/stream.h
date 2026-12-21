// SPDX-License-Identifier: AGPL-3.0-or-later
/* The queue of pictures on their way to the file (H.264, Annex-B), and its first source: the goggles' screen as DJI's
 * media service encodes it for the phone app. */
#ifndef SCREENREC_STREAM_H
#define SCREENREC_STREAM_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint8_t *data;                      /* malloc'd; the taker frees it */
    size_t n;
    uint64_t us;                        /* stream_now() when it came */
    int key;                            /* SPS and PPS in front: decoding can start here */
    int dji;                            /* from DJI's service, not stream_push */
} stream_au;

uint64_t stream_now(void);              /* us, monotonic */
void stream_init(void);                 /* before anything else here */
/* A subscription to DJI's channel: 0, or -1 with the reason in why. The queue stays as it is, here and in close */
int stream_open(char *why, size_t n);
/* 1: an access unit in *out, a source's first one a key; 0: none within ms; -1: DJI's service died */
int stream_next(stream_au *out, int ms);
/* A picture of our own, malloc'd: taken over in any case. 0 when it was dropped (the next one must be a key) */
int stream_push(uint8_t *data, size_t n, uint64_t us, int key);
/* 0: DJI's pictures are counted and not taken; 1: taken again, from the next key on */
void stream_take(int on);
/* us since DJI's last picture, taken or not; without any: a very long time */
uint64_t stream_silent(void);
/* Access units lost since the last call: the queue was full, or one could not be read */
unsigned stream_lost(void);
void stream_close(void);

#endif

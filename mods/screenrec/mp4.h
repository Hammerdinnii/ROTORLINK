// SPDX-License-Identifier: AGPL-3.0-or-later
/* One H.264 track into an MP4 file that is readable at any moment. While it records, the file is a fragmented MP4: a
 * short index per group of pictures, so a power cut costs the last seconds only. mp4_close adds the whole index and
 * turns everything before it into plain media data, 16 bytes overwritten in place: an ordinary MP4 for editors that
 * do not take fragments. */
#ifndef SCREENREC_MP4_H
#define SCREENREC_MP4_H

#include <stddef.h>
#include <stdint.h>

#define H264_SET_MAX 256                /* bytes of an SPS or PPS we keep */

typedef struct { uint8_t sps[H264_SET_MAX], pps[H264_SET_MAX]; size_t nsps, npps; int w, h; } h264_config;

/* The SPS and PPS of an Annex-B access unit and the picture's size: 0, -1 when it has none we can read */
int h264_config_read(h264_config *c, const uint8_t *au, size_t n);
int h264_config_same(const h264_config *a, const h264_config *b);

typedef struct { uint8_t *p; size_t n, cap; int failed; } mp4_buf;

typedef struct {
    int fd, failed;
    h264_config c;
    uint64_t end;                       /* the file's good bytes */
    uint64_t t0, last;                  /* us of the first picture; ticks of the newest */
    uint64_t base;                      /* ticks of the fragment being filled */
    mp4_buf frag;                       /* its media data */
    mp4_buf size, delta, keys, chunk, count;    /* u32 each: per picture, per key picture, per fragment twice */
    uint32_t first;                     /* its first picture */
    uint32_t written;                   /* fragments in the file */
} mp4;

/* fd: an empty file. All: 0, or -1 with errno */
int mp4_open(mp4 *m, int fd, const h264_config *c);
/* An Annex-B access unit; the first one is a key picture. us: a clock that only goes forward */
int mp4_picture(mp4 *m, const uint8_t *au, size_t n, int key, uint64_t us);
/* The rest and the index. fd stays open. -1 with ENODATA when no picture is in it */
int mp4_close(mp4 *m);
/* Bytes and time so far, the group being filled included */
uint64_t mp4_bytes(const mp4 *m);
uint32_t mp4_ms(const mp4 *m);

#endif

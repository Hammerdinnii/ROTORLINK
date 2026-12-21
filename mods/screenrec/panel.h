// SPDX-License-Identifier: AGPL-3.0-or-later
/* The goggles' screen read from the display controller's own buffers, for when DJI's service encodes nothing.
 * Reads only. Threads of its own put H.264 pictures into stream.h's queue, at a steady rate, the first one a key. */
#ifndef SCREENREC_PANEL_H
#define SCREENREC_PANEL_H

/* 0, or -1: see panel_fault */
int panel_start(void);
/* Logs what it did. keep: after one more picture, and with what is still being encoded */
void panel_stop(int keep);
/* Why the screen cannot be read; NULL while it can */
const char *panel_fault(void);

#endif

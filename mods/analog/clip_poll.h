/* clip_poll — DJI's question for the last background clip, answered once while analog (clip_poll.c). */
#ifndef ANALOG_CLIP_POLL_H
#define ANALOG_CLIP_POLL_H

#include "rl.h"

void clip_poll_start(const rl_host *host);      /* after the build check; before it every question passes */

#endif

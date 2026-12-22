/*
 * The temperature of the goggles' own battery, for core.display's `battery_temp` pill.
 *
 * The pack's MCU report is the only source (rld.c, battery): dji_sys logs it about every two
 * seconds, "DUSS7F  : 1,10,real_soc:97,bat_on_charge:1,...,temperature:250,...", in tenths of a
 * degree Celsius.
 *
 * Header-only so a host test can drive it. SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef BATTEMP_H
#define BATTEMP_H

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "rl_contract.h"

/* Outside this a report is taken for garbage, not for a temperature. */
#define BATTEMP_MIN_C10 (-400)
#define BATTEMP_MAX_C10 1000

typedef struct {
    int known, c10;          /* the last report, tenths of a degree Celsius */
    int unit, shown;         /* what battemp_degrees gave last: 'C' or 'F' (0: nothing yet), whole degrees */
    int missed;              /* looks in a row without a new report */
    long long at;            /* where the last report was in the log */
} battemp;

/* The last whole report in buf (n bytes, buf[n] writable): 1 = found, *at its offset. */
static inline int battemp_parse(char *buf, size_t n, int *c10, size_t *at) {
    for (size_t i = 0; i < n; i++) if (!buf[i]) buf[i] = ' ';
    while (n && buf[n - 1] != '\n') n--;                /* a line still being written: 312 could read as 31 */
    buf[n] = 0;
    int found = 0;
    for (char *q = strstr(buf, "real_soc:"); q; q = strstr(q + 1, "real_soc:")) {
        const char *t = strstr(q, ",temperature:");
        int v;
        if (!t || t >= q + strcspn(q, "\n") || sscanf(t, ",temperature:%d", &v) != 1) continue;
        if (v < BATTEMP_MIN_C10 || v > BATTEMP_MAX_C10) continue;
        *c10 = v;
        *at = (size_t)(q - buf);
        found = 1;
    }
    return found;
}

static inline int battemp_read(const char *path, int *c10, long long *at) {
    static char buf[RL_STATUS_BADGE_TEMP_TAIL + 1];     /* one reader: core.display's worker */
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return 0;
    struct stat st;
    size_t got = 0, off = 0;
    long long from = 0;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
        from = st.st_size > RL_STATUS_BADGE_TEMP_TAIL ? (long long)st.st_size - RL_STATUS_BADGE_TEMP_TAIL : 0;
        while (got < RL_STATUS_BADGE_TEMP_TAIL) {
            ssize_t r = pread(fd, buf + got, RL_STATUS_BADGE_TEMP_TAIL - got, (off_t)(from + (long long)got));
            if (r <= 0) break;
            got += (size_t)r;
        }
    }
    close(fd);
    if (!battemp_parse(buf, got, c10, &off)) return 0;
    *at = from + (long long)off;
    return 1;
}

/* One look at the log; without a new report for temp_missed looks there is no value. */
static inline void battemp_look(battemp *b, const char *path) {
    int c10;
    long long at;
    if (battemp_read(path, &c10, &at) && !(b->known && at == b->at)) {
        b->c10 = c10;
        b->known = 1;
        b->missed = 0;
        b->at = at;
    } else if (b->known && ++b->missed >= RL_STATUS_BADGE_TEMP_MISSED) {
        b->known = b->unit = 0;
    }
}

/* The known value in whole degrees of unit, 'C' or 'F'. It follows only a change of 0.8, so a
 * value between two degrees does not flicker; another unit is rounded afresh. */
static inline int battemp_degrees(battemp *b, int unit) {
    int t = unit == 'F' ? b->c10 * 9 / 5 + 320 : b->c10;
    if (b->unit != unit || abs(t - b->shown * 10) >= 8) b->shown = (t + (t < 0 ? -5 : 5)) / 10;
    b->unit = unit;
    return b->shown;
}

#endif

/*
 * The temperatures core.display shows as pills: the goggles' own battery and their main chip.
 *
 * dji_sys' log is the only source found: there is no /sys/class/thermal and no
 * /sys/class/power_supply (rld.c, battery). Both in tenths of a degree Celsius:
 *   battery, about every 2 s: "DUSS7F  : 1,10,real_soc:97,bat_on_charge:1,...,temperature:250,..."
 *   chip, about every 6 s:    "DUSS5A  :            e3t_temperature_group, 0<-> 486,  35, 0, 0, 0"
 * e3t is the platform's own name (ro.product e3t_zv902); s2 (the radio), rf and panel have the
 * same line, and panel's is always 0: not measured. The chip's scale is inferred, not documented.
 *
 * Header-only so a host test can drive it. SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef TEMPS_H
#define TEMPS_H

#include <ctype.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "rl_contract.h"

enum { TEMP_BATTERY, TEMP_CHIP, TEMPS };

/* A report is the line with `line` in it, its value the number after `value` further on. Outside
 * min..max it is taken for garbage; zero_none: a sensor that is not read reports 0. */
static const struct { const char *name, *line, *value; int min, max, zero_none; } temps_source[TEMPS] = {
    [TEMP_BATTERY] = { "battery", "real_soc:", ",temperature:", -400, 1000, 0 },
    [TEMP_CHIP] = { "chip", " e3t_temperature_group,", "<->", -400, 1500, 1 },
};

typedef struct {
    int known, c10;          /* the last report, tenths of a degree Celsius */
    int unit, shown;         /* what temps_degrees gave last: 'C' or 'F' (0: nothing yet), whole degrees */
    int missed;              /* looks in a row without a new report */
    long long at;            /* where the last report was in the log */
} temps_value;

/* The end of the log, up to its last whole line: a line still being written could read 312 as 31. */
typedef struct {
    char buf[RL_STATUS_BADGE_TEMP_TAIL + 1];
    long long from;          /* buf's offset in the log */
} temps_tail;

static inline void temps_read(temps_tail *t, const char *path) {
    size_t got = 0;
    t->from = 0;
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    struct stat st;
    if (fd >= 0 && fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
        if (st.st_size > RL_STATUS_BADGE_TEMP_TAIL) t->from = (long long)st.st_size - RL_STATUS_BADGE_TEMP_TAIL;
        while (got < RL_STATUS_BADGE_TEMP_TAIL) {
            ssize_t r = pread(fd, t->buf + got, RL_STATUS_BADGE_TEMP_TAIL - got, (off_t)(t->from + (long long)got));
            if (r <= 0) break;
            got += (size_t)r;
        }
    }
    if (fd >= 0) close(fd);
    for (size_t i = 0; i < got; i++) if (!t->buf[i]) t->buf[i] = ' ';
    while (got && t->buf[got - 1] != '\n') got--;
    t->buf[got] = 0;
}

/* The last whole report of one source: 1 = found, *at its place in the log. */
static inline int temps_find(const temps_tail *t, int source, int *c10, long long *at) {
    const char *line = temps_source[source].line, *value = temps_source[source].value;
    int found = 0;
    for (const char *q = strstr(t->buf, line); q; q = strstr(q + 1, line)) {
        const char *end = q + strcspn(q, "\n"), *p = strstr(q, value);
        if (!p || p >= end) continue;
        p += strlen(value);
        p += strspn(p, " ");
        if (!isdigit((unsigned char)p[*p == '-'])) continue;
        long v = strtol(p, NULL, 10);
        if (v < temps_source[source].min || v > temps_source[source].max || (!v && temps_source[source].zero_none)) continue;
        *c10 = (int)v;
        *at = t->from + (q - t->buf);
        found = 1;
    }
    return found;
}

/* One look at the log; without a new report for temp_missed looks there is no value. */
static inline void temps_look(temps_value v[TEMPS], const char *path) {
    static temps_tail tail;                             /* one reader: core.display's worker */
    temps_read(&tail, path);
    for (int i = 0; i < TEMPS; i++) {
        int c10;
        long long at;
        if (temps_find(&tail, i, &c10, &at) && !(v[i].known && at == v[i].at)) {
            v[i].c10 = c10;
            v[i].known = 1;
            v[i].missed = 0;
            v[i].at = at;
        } else if (v[i].known && ++v[i].missed >= RL_STATUS_BADGE_TEMP_MISSED) {
            v[i].known = v[i].unit = 0;
        }
    }
}

/* The known value in whole degrees of unit, 'C' or 'F'. It follows only a change of 0.8, so a
 * value between two degrees does not flicker; another unit is rounded afresh. */
static inline int temps_degrees(temps_value *v, int unit) {
    int t = unit == 'F' ? v->c10 * 9 / 5 + 320 : v->c10;
    if (v->unit != unit || abs(t - v->shown * 10) >= 8) v->shown = (t + (t < 0 ? -5 : 5)) / 10;
    v->unit = unit;
    return v->shown;
}

#endif

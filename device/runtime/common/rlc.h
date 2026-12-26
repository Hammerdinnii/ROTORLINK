/*
 * rlc — shared helpers for rld and the loader: paths, files, the ring log,
 * SHA-256. Plain libc (bionic on the device, glibc for the
 * host tests). SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RLC_H
#define RLC_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/types.h>

#include "rl_contract.h"

#define RLC_PATH_MAX 512

/* Map an absolute device path to the real one. On the device this is the
 * identity; host test builds (-DRL_HOST) prefix $RL_ROOT so the whole tree
 * lives in a temp directory. Returns out. */
char *rlc_path(char *out, size_t n, const char *abs);
/* rlc_path of "<dir>/<name>" */
char *rlc_join(char *out, size_t n, const char *dir, const char *name);
/* The installed version's directory: RL_CURRENT_DIR when set (by rld on the flat layout),
 * else the contract's RL_PATH_CURRENT (/vendor/rotorlink/current). Cached after first call. */
const char *rlc_current_dir(void);
/* From now on rlc_path maps the data tree (paths.data_root) to the one versions up to 0.3.0 kept
 * (paths.legacy_data_root), if that is the tree in use: it has a state folder, and data_root has
 * none (a commit moves it over) or 0.3.0 or older is installed (a downgrade or a rollback leaves
 * both trees). For the host's server reading an older install (`rotorlink_link --socket`); checked
 * again at each call. 1 when mapped. */
int rlc_legacy_data(void);

/* The temp folder (paths.tmp): what the ADB shell runs from outside /vendor (a host's server, rld's
 * copy of itself). Never mapped to the legacy tree. Every user gets its path here. The first of our processes that asks after a boot empties
 * it (under a lock; its own program is kept if it lives inside), so a host starts its server (which
 * asks at once) before it writes anything else there. 0, or -1 with errno. */
int rlc_tmp_dir(char *out, size_t n);
/* name is a host's folder in the temp folder (host-*) changed within limits.tmp_host_fresh_s: another
 * host may be uploading its server there now, so no cleanup removes it. */
int rlc_tmp_fresh_host(const char *dir, const char *name);

int rlc_exists(const char *path);          /* real path */
int rlc_is_dir(const char *path);
long rlc_read(const char *path, char *buf, size_t n);   /* NUL-terminated; -1 on error */
int rlc_write_atomic(const char *path, const void *data, size_t len, mode_t mode);
int rlc_write_str(const char *path, const char *s);     /* atomic, 0644 */
long rlc_read_long(const char *path, long dflt);
int rlc_write_long(const char *path, long v);
int rlc_mkdirs(const char *path, mode_t mode);
int rlc_rm_rf(const char *path);
int rlc_fsync_dir(const char *dir);
int rlc_copy_file(const char *src, const char *dst, mode_t mode);

/* The session's line in run/session (rld writes it; `version` is the supervisor's build) and the
 * loader's report in run/health; `rld status` and core.link read them back (state.c). Fields are
 * only ever added at the end: an older rld reads a newer line. */
#define RLC_SESSION_FMT "mode=%s rld=%d ui=%d started=%lld healthy=%d dir=%s version=%s"
#define RLC_HEALTH_FMT "pid=%d loaded=%d expected=%d frames=%ld t=%d"

/* 1 if a session (rld start/boot) currently holds the session lock. */
int rlc_session_running(void);

/* Ask the running session for a reboot, or (off) for the power button's power-off: it stops its
 * part first, then does it (session.c). One request for `rld power`, core.link and the settings
 * app. 0 when asked; -1 with ESRCH when no session runs (only it may set sys.powerctl). */
int rlc_power_request(int off);

/* The last complete report in DJI's log (paths.blackbox_log) that contains `key`, from `key` to the end of
 * its line; looks at most 1 MiB back. 1 when found. The session and the ADB shell may read the log. */
int rlc_dji_report(const char *key, char *out, size_t n);

/* The goggles' own battery, from the pack MCU's last complete report that dji_sys logs about every two
 * seconds (paths.blackbox_log): charge in %, charging, temperature in tenths of a degree C. 0: no report;
 * 1: a report without a temperature (*temp_c10 0); 2: with one. */
int rlc_battery(int *soc, int *charging, int *temp_c10);

int64_t rlc_now_ms(void);        /* wall clock */
int64_t rlc_mono_ms(void);       /* monotonic, includes suspend */
void rlc_sleep_ms(int ms);
void rlc_iso_time(char *out, size_t n, int64_t ms);

/* Ring log: one line per call, rotated to .1 at RL_LIMIT_LOG_BYTES. Safe to
 * call from several processes (O_APPEND, single write per line). */
void rlc_log(char level, const char *comp, const char *fmt, ...)
    __attribute__((format(printf, 3, 4)));
void rlc_vlog(char level, const char *comp, const char *fmt, va_list ap);
/* Also echo log lines to stderr (rld commands run from a shell). */
void rlc_log_echo(int on);

/* SHA-256 */
typedef struct { uint32_t s[8]; uint64_t n; uint8_t b[64]; size_t bl; } rlc_sha256;
void rlc_sha256_init(rlc_sha256 *c);
void rlc_sha256_update(rlc_sha256 *c, const void *data, size_t len);
void rlc_sha256_final(rlc_sha256 *c, uint8_t out[32]);
int rlc_sha256_file(const char *path, char hex[65], long long *size);

/* Validation */
int rlc_valid_relpath(const char *p);        /* [A-Za-z0-9._/-], no .., no leading / */
int rlc_valid_token(const char *s, size_t max);  /* [A-Za-z0-9._+-] */

/* ---- mod settings -------------------------------------------------------------------------
 * One implementation for every reader and writer: the loader's cfg_get, the settings app,
 * core.link and `rld config`. The schema is the installed version's settings file (from each
 * mod.json's config: "<type>\t<mod>\t<key>\t<default>\t<label>[\t<options>]", a field's
 * "live\t<mod>\t<key>" right after it); the values live in config/<mod>.conf as key=value lines,
 * only those set. A value is checked against its field: an unknown enum option, or a bool or
 * number that is not one, becomes the default; numbers are clamped to their range. */
#define RLC_CFG_KEY 40
#define RLC_CFG_VALUE 96
typedef struct {
    char type[8];                        /* bool, int, enum, string */
    char key[RLC_CFG_KEY];
    char def[RLC_CFG_VALUE];
    char label[64];
    char opts[1024];                     /* enum: "a|b|c" (16 options of 60 characters); int: "min|max|step[|unit]" */
    int live;
} rlc_cfg_field;

/* The fields of one mod (of every mod with NULL), in schema order; how many (at most max), -1
 * without a schema. */
int rlc_cfg_fields(const char *mod, rlc_cfg_field *out, int max);
/* One field; 1 found, 0 not. */
int rlc_cfg_field_get(const char *mod, const char *key, rlc_cfg_field *f);
/* The checked form of value v; returns 1 if it was replaced by the default. */
int rlc_cfg_normalize(const rlc_cfg_field *f, const char *v, char *out, size_t n);
/* The effective value: the stored one (checked) or the default; a key that is not in the schema
 * but stored comes back as stored. Its length, or -1 if neither. */
int rlc_cfg_get(const char *mod, const char *key, char *out, size_t n);
/* Read up to 32 keys from one config-file revision. Each out[i] holds n bytes. 0, or -1. */
int rlc_cfg_get_many(const char *mod, int count, const char *const *keys, char *const *out, size_t n);
/* Store some keys of one mod: checked, other lines kept, atomic, under a lock. A key that is not
 * in the schema is refused (bad names it, errno ENOENT). *reload: a changed key is not live.
 * 0, or -1 with errno. */
int rlc_cfg_set(const char *mod, int count, const char *const *keys, const char *const *values,
                int *reload, char *bad, size_t badn);
/* The ids of the mods with settings, '\n'-separated; how many. */
int rlc_cfg_mods(char *out, size_t n);

#endif

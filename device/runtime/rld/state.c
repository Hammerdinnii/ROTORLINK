/*
 * Reading ROTORLINK's state: the installed version, the session, boot start, the battery, and
 * the status made of them. Shared by rld (`rld status`, as text for people) and core.link
 * (Request.status), so both report the same. Nothing here changes state except rld_session_stop
 * (a request file the session acts on).
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include "rld.h"
#include "boot.h"
#include "rotorlink-control.pb.h"

int rld_fail(const char *fmt, ...) {
    char msg[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    rlc_log('E', "rld", "%s", msg);
    printf("%s\n", msg);
    return 1;
}

int rld_current_dir(char *out, int n) {
    char cur[RLC_PATH_MAX], target[RLC_PATH_MAX];
    out[0] = 0;
#ifdef RL_FLAT
    /* one set of files, in place: the directory itself, or none without an index (an install was cut off) */
    (void)target;
    PJ(cur, RL_PATH_CURRENT, RL_FILE_INDEX);
    if (rlc_exists(cur)) snprintf(out, (size_t)n, "%s", RL_PATH_CURRENT);
    return 0;
#endif
    P(cur, RL_PATH_CURRENT);
    ssize_t r = readlink(cur, target, sizeof target);
    if (r < 0) return errno == ENOENT ? 0 : -1;
    /* swap_current writes a bare version dir name; anything else is not ours to interpret */
    if ((size_t)r == sizeof target || r >= n) { errno = ENAMETOOLONG; return -1; }
    target[r] = 0;
    if (target[0] != 'v' || !rlc_valid_token(target, (size_t)n - 1)) { errno = EINVAL; return -1; }
    memcpy(out, target, (size_t)r + 1);
    return 0;
}

int rld_version_path(char *out, size_t n) {
    char cur[128];
    if (rld_current_dir(cur, sizeof cur) < 0 || !cur[0]) return -1;
    if (cur[0] == '/') rlc_path(out, n, cur);
    else rlc_join(out, n, RL_PATH_VENDOR_ROOT, cur);
    return 0;
}

int rld_lock_vendor(int flags) {
    char vm[RLC_PATH_MAX];
#ifdef RL_FLAT
    rlc_path(vm, sizeof vm, RL_PATH_DATA_ROOT);   /* ours; under enforcing nothing is known of /vendor's lock */
#else
    rlc_path(vm, sizeof vm, RL_PATH_VENDOR_MOUNT);
#endif
    int fd = open(vm, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return -1;
    while (flock(fd, flags) < 0)
        if (errno != EINTR) { close(fd); return -1; }
    return fd;
}

int rld_load_current(idx_t *x, char *err, int errlen) {
    char p[RLC_PATH_MAX];
    PJ(p, RL_PATH_CURRENT, RL_FILE_INDEX);
    return idx_load(x, p, err, errlen);
}

void rld_build_id(char *out, int n) {
    static const char *props[] = RL_INIT_BUILD_PROPERTIES;
    int off = 0;
    out[0] = 0;
    for (int i = 0; i < RL_INIT_BUILD_PROPERTIES_COUNT && off < n; i++) {
        char v[128];
        plat_prop_get(props[i], v, sizeof v);
        off += snprintf(out + off, (size_t)(n - off), "%s%s", i ? "|" : "", v);
    }
}

int rld_session_stop(int timeout_ms) {
    if (!rlc_session_running()) return 0;
    char p[RLC_PATH_MAX];
    PJ(p, RL_PATH_RUN, RL_FILE_STOP_REQ);
    rlc_write_str(p, "stop\n");
    for (int t = 0; t < timeout_ms; t += 100) {
        if (!rlc_session_running()) return 0;
        rlc_sleep_ms(100);
    }
    return -1;
}

/* ---- status --------------------------------------------------------------- */

typedef rotorlink_control_v1_RldStatus rld_status;
#define SET(dst, src) snprintf((dst), sizeof(dst), "%s", (src))

static void read_trim(const char *dir, const char *name, char *out, size_t n) {
    char p[RLC_PATH_MAX];
    PJ(p, dir, name);
    if (rlc_read(p, out, n) < 0) { out[0] = 0; return; }
    size_t l = strlen(out);
    while (l && (out[l - 1] == '\n' || out[l - 1] == ' ')) out[--l] = 0;
}

const char *rld_session_mode(int mode) {
    return mode == rotorlink_control_v1_SessionMode_SESSION_MODE_BOOT    ? "boot"
         : mode == rotorlink_control_v1_SessionMode_SESSION_MODE_START ? "start" : "";
}

/* run/session (RLC_SESSION_FMT; up to 0.3.0 without dir and version); 0 when there is none or it
 * does not parse */
static int read_session(rotorlink_control_v1_SessionInfo *si) {
    char line[256], mode[16];
    int rld, ui, healthy;
    long long started;
    read_trim(RL_PATH_RUN, RL_FILE_SESSION, line, sizeof line);
    if (sscanf(line, "mode=%15s rld=%d ui=%d started=%lld healthy=%d dir=%79s version=%47s", mode, &rld, &ui, &started,
               &healthy, si->dir, si->rld_version) < 5)
        return 0;
    si->mode = !strcmp(mode, "boot")    ? rotorlink_control_v1_SessionMode_SESSION_MODE_BOOT
             : !strcmp(mode, "start") ? rotorlink_control_v1_SessionMode_SESSION_MODE_START
                                      : rotorlink_control_v1_SessionMode_SESSION_MODE_UNSPECIFIED;
    si->rld_pid = rld;
    si->ui_pid = ui;
    si->started_ms = started;
    si->healthy = healthy == 1;
    return si->mode != rotorlink_control_v1_SessionMode_SESSION_MODE_UNSPECIFIED;
}

/* run/health (RLC_HEALTH_FMT); 0 when there is none or it does not parse */
static int read_health(rotorlink_control_v1_LoaderHealth *h) {
    char line[256];
    int pid, loaded, expected, t;
    long frames;
    read_trim(RL_PATH_RUN, RL_FILE_HEALTH, line, sizeof line);
    if (sscanf(line, RLC_HEALTH_FMT, &pid, &loaded, &expected, &frames, &t) != 5) return 0;
    h->pid = pid;
    h->loaded = loaded;
    h->expected = expected;
    h->frames = frames;
    h->seconds = t;
    return 1;
}

void rld_status_fill(rld_status *st) {
    char p[RLC_PATH_MAX], cur[128];
    memset(st, 0, sizeof *st);
    SET(st->rld, RL_BUILD_VERSION);

    static __thread idx_t x;        /* large: not on the stack; per thread, core.link serves both interfaces at once */
    char err[200];
    /* any version's index: the host's server reads older installs too (an SDK check is the start's) */
    PJ(p, RL_PATH_CURRENT, RL_FILE_INDEX);
    st->installed = idx_read(&x, p, err, sizeof err) == 0;
    rld_current_dir(cur, sizeof cur);
    if (st->installed) {
        if (rld_tree_check(&x, st->tree, sizeof st->tree) == 0) st->tree[0] = 0;
        SET(st->version, x.version);
        SET(st->dir, cur);
        for (int i = 0; i < x.nmods && st->mods_count < sizeof st->mods / sizeof st->mods[0]; i++) {
            rotorlink_control_v1_InstalledMod *m = &st->mods[st->mods_count++];
            SET(m->id, x.mods[i].id);
            SET(m->version, x.mods[i].version);
            m->kind = strcmp(x.mods[i].kind, "core") ? rotorlink_control_v1_ModKind_MOD_KIND_MOD
                                                     : rotorlink_control_v1_ModKind_MOD_KIND_CORE;
        }
        idx_free(&x);
    } else if (cur[0]) {
        SET(st->index_error, err);
    }
    st->ram = rld_is_ram();

    /* other version dirs (a previous one waits for finalize/rollback) */
    P(p, RL_PATH_VENDOR_ROOT);
    DIR *d = opendir(p);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) && st->other_versions_count < sizeof st->other_versions / sizeof st->other_versions[0])
            if (e->d_name[0] == 'v' && strcmp(e->d_name, cur)) SET(st->other_versions[st->other_versions_count++], e->d_name);
        closedir(d);
    }

    P(p, RL_PATH_BOOT_RC);
    st->boot_start_installed = rlc_exists(p);
    if ((st->has_boot_trigger = boot_trigger_readable())) st->boot_trigger = boot_trigger_present();
    PJ(p, RL_PATH_STATE, RL_FILE_ARMED);
    st->armed = rlc_exists(p);
    PJ(p, RL_PATH_STATE, RL_FILE_DISABLED);
    st->disabled = rlc_exists(p);
    PJ(p, RL_PATH_STATE, RL_FILE_ATTEMPTS);
    st->attempts = (uint32_t)rlc_read_long(p, 0);
    st->attempts_max = RL_LIMIT_BOOT_ATTEMPTS_MAX;
    st->has_usb = true;
    st->usb.enabled = usb_mode_enabled();
    st->usb.active = usb_mode_active();
    st->usb.restart = usb_old_rc_loaded();
    st->has_build = true;
    rld_build_id(st->build.current, sizeof st->build.current);
    read_trim(RL_PATH_STATE, RL_FILE_BUILD, st->build.installed, sizeof st->build.installed);
    read_trim(RL_PATH_STATE, RL_FILE_LAST_BOOT, st->last_boot, sizeof st->last_boot);
    read_trim(RL_PATH_STATE, RL_FILE_LAST_CRASH, st->last_crash, sizeof st->last_crash);
    int soc = 0, charging = 0, t = 0;
    if ((st->has_battery = rlc_battery(&soc, &charging, &t))) {
        st->battery.soc = (uint32_t)soc;
        st->battery.charging = charging;
        st->battery.temp_c10 = t;
    }
    st->has_session = true;
    st->session.running = rlc_session_running();
    if (st->session.running) {
        st->session.has_info = read_session(&st->session.info);
        st->session.has_health = read_health(&st->session.health);
    }
    plat_service_state(RL_INIT_UI_SERVICE, st->stock_ui, sizeof st->stock_ui);
    int ro = plat_is_ro(RL_PATH_VENDOR_MOUNT);
    st->has_vendor_ro = ro == 0 || ro == 1;
    st->vendor_ro = ro == 1;
}


int rld_is_ram(void) {
    char root[RLC_PATH_MAX];
    P(root, RL_PATH_VENDOR_ROOT);
    return plat_is_tmpfs(root);
}

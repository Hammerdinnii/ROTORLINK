/*
 * Sessions: decide, stop the stock UI, run dji_glasses with the mods,
 * supervise it, and fall back to the stock UI on any failure.
 *
 * Boot sessions (rld boot) additionally require: armed, no kill switch,
 * firmware build unchanged since install, bypass key not held, and fewer than
 * RL_LIMIT_BOOT_ATTEMPTS_MAX starts that never became healthy. Every check
 * runs before any mod code; every "no" leaves the stock UI alone and SELinux
 * enforcing. Then the switch to permissive (selinux.c), or no session at all; the flat layout
 * (RL_FLAT) runs enforcing.
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "rld.h"
#include "rl_request.h"
#include "boot.h"

/* Host test builds may shorten the timers; device builds use the contract. */
#ifdef RL_HOST
static long tmo(const char *env, long dflt) {
    const char *v = getenv(env);
    return v ? atol(v) : dflt;
}
#define HEALTH_CHECK_MS tmo("RL_TEST_HEALTH_MS", RL_LIMIT_HEALTH_CHECK_S * 1000L)
#define UI_SETTLE_MS tmo("RL_TEST_SETTLE_MS", RL_LIMIT_UI_SETTLE_S * 1000L)
#define BYPASS_POLL_MS tmo("RL_TEST_BYPASS_MS", RL_LIMIT_BYPASS_POLL_MS)
#define RESPAWN_MS tmo("RL_TEST_RESPAWN_MS", 2000)
#define STOCK_UI_WAIT_MS tmo("RL_TEST_STOCK_WAIT_MS", RL_LIMIT_STOCK_UI_WAIT_S * 1000L)
#else
#define HEALTH_CHECK_MS (RL_LIMIT_HEALTH_CHECK_S * 1000L)
#define UI_SETTLE_MS (RL_LIMIT_UI_SETTLE_S * 1000L)
#define BYPASS_POLL_MS RL_LIMIT_BYPASS_POLL_MS
#define RESPAWN_MS 2000
#define STOCK_UI_WAIT_MS (RL_LIMIT_STOCK_UI_WAIT_S * 1000L)
#endif

static volatile sig_atomic_t g_term;
static void on_term(int sig) { (void)sig; g_term = 1; }

static void runf(char *out, size_t n, const char *name) { rlc_join(out, n, RL_PATH_RUN, name); }
static void statef(char *out, size_t n, const char *name) { rlc_join(out, n, RL_PATH_STATE, name); }

static void set_last_boot(const char *what) {
    char p[RLC_PATH_MAX], ts[32], line[300];
    statef(p, sizeof p, RL_FILE_LAST_BOOT);
    rlc_iso_time(ts, sizeof ts, rlc_now_ms());
    snprintf(line, sizeof line, "%s %s\n", ts, what);
    rlc_write_str(p, line);
}

/* A failed boot start: after the attempt ladder is used up the trigger goes,
 * so the unit boots the stock UI until someone arms boot start again. */
static void boot_failed(const char *what) {
    char p[RLC_PATH_MAX];
    statef(p, sizeof p, RL_FILE_ATTEMPTS);
    long attempts = rlc_read_long(p, RL_LIMIT_BOOT_ATTEMPTS_MAX);
    if (attempts >= RL_LIMIT_BOOT_ATTEMPTS_MAX) {
        boot_trigger_remove();
        set_last_boot("failed: boot start paused until `rl arm`");
    } else {
        char line[120];
        snprintf(line, sizeof line, "%s, retrying on the next boot", what);
        set_last_boot(line);
    }
}

/* A good boot start: the attempt it counted is given back. */
static void boot_ok(const char *what) {
    char p[RLC_PATH_MAX];
    statef(p, sizeof p, RL_FILE_ATTEMPTS);
    rlc_write_long(p, 0);
    set_last_boot(what);
}

static int g_lock_held;  /* another session holds session.lock: the screen is its, not ours to restore */

static int acquire_lock(void) {
    char p[RLC_PATH_MAX];
    runf(p, sizeof p, "session.lock");
    int fd = open(p, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) < 0) {
        g_lock_held = errno == EWOULDBLOCK;
        close(fd);
        return -1;
    }
    return fd;   /* held for the life of the session */
}

#define MAX_AFTER 8
typedef struct { char id[MAX_AFTER][64]; int n; } after_t;

/* The console's apps for after a reload (contract files.launch_after: one id per line). */
static void take_after(after_t *a, const char *mode) {
    char prefix[RLC_PATH_MAX], paths[RL_REQUEST_MAX][RL_REQUEST_PATH], text[MAX_AFTER * 66];
    runf(prefix, sizeof prefix, RL_FILE_LAUNCH_AFTER);
    int n = rl_request_list(prefix, paths, RL_REQUEST_MAX);
    for (int i = 0; i < n; i++) {
        if (rl_request_take(paths[i], text, sizeof text) < 0) continue;
        char *save = NULL;
        for (char *id = strtok_r(text, "\n", &save); id; id = strtok_r(NULL, "\n", &save)) {
            if (!rlc_valid_token(id, sizeof a->id[0] - 1)) rlc_log('W', "rld", "%s: ignoring an invalid app to start", mode);
            else if (a->n == MAX_AFTER) rlc_log('W', "rld", "%s: too many apps to start after the reload", mode);
            else snprintf(a->id[a->n++], sizeof a->id[0], "%s", id);
        }
    }
}

/* to core.menu's requests, as a tap would start them */
static void hand_after(after_t *a, const char *mode) {
    char prefix[RLC_PATH_MAX], path[RL_REQUEST_PATH], line[sizeof a->id[0] + 1];
    runf(prefix, sizeof prefix, RL_FILE_LAUNCH);
    for (int i = 0; i < a->n; i++) {
        int len = snprintf(line, sizeof line, "%s\n", a->id[i]);
        if (rl_request_put(prefix, "rld", line, (size_t)len, path, sizeof path) == 0)
            rlc_log('I', "rld", "%s: starting %s after the reload", mode, a->id[i]);
        else rlc_log('E', "rld", "%s: cannot hand %s to the menu: %s", mode, a->id[i], strerror(errno));
    }
    a->n = 0;
}

static void clear_run(void) {
    static const char *files[] = { RL_FILE_HEALTH, RL_FILE_BREADCRUMB, RL_FILE_CRASH, RL_FILE_SESSION,
                                   RL_FILE_RESTART_REQ, RL_FILE_RELOAD_REQ, RL_FILE_POWER_REQ, RL_FILE_GUI_HIDE,
                                   RL_FILE_GUI_HIDDEN, RL_FILE_UI_BUSY, RL_FILE_SCREENCAP_REQ, RL_FILE_SCREENCAP,
                                   RL_FILE_UI_PALETTE };
    char p[RLC_PATH_MAX];
    for (size_t i = 0; i < sizeof files / sizeof files[0]; i++) {
        runf(p, sizeof p, files[i]);
        unlink(p);
    }
    runf(p, sizeof p, RL_FILE_LAUNCH_AFTER);
    rl_request_drop(p);    /* handed on to a session that ended before its reload */
}

static void clear_child_files(void) {
    static const char *files[] = { RL_FILE_HEALTH, RL_FILE_BREADCRUMB, RL_FILE_CRASH, RL_FILE_UI_PALETTE };
    for (size_t i = 0; i < sizeof files / sizeof files[0]; i++) {
        char p[RLC_PATH_MAX];
        runf(p, sizeof p, files[i]);
        unlink(p);
    }
}

/* "mods/<id>/..." → id, "core/<n>.so" → core.<n>, loader → loader */
static void mod_of_path(const char *path, char *out, size_t n) {
#ifdef RL_FLAT
    /* by its name in /vendor (host/core/src/flat.ts, flatLibName) */
    const char *f = strstr(path, RL_FLAT_PREFIX);
    size_t l = f ? strcspn(f + strlen(RL_FLAT_PREFIX), ". ") : 0;
    if (!l) { snprintf(out, n, "unknown"); return; }
    f += strlen(RL_FLAT_PREFIX);
    if (!strncmp(f, "core_", 5)) snprintf(out, n, "core.%.*s", (int)l - 5, f + 5);
    else snprintf(out, n, "%.*s", (int)l, f);
#else
    const char *s = strstr(path, "/mods/");
    if (s) {
        s += 6;
        const char *e = strchr(s, '/');
        snprintf(out, n, "%.*s", e ? (int)(e - s) : (int)strlen(s), s);
        return;
    }
    s = strstr(path, "/core/");
    if (s) {
        s += 6;
        const char *e = strstr(s, ".so");
        snprintf(out, n, "core.%.*s", e ? (int)(e - s) : (int)strlen(s), s);
        return;
    }
    if (strstr(path, RL_FILE_LOADER)) { snprintf(out, n, "loader"); return; }
    snprintf(out, n, "unknown");
#endif
}

/* Most likely culprit of a death: the module whose init was running, else the
 * library the crash address was in. */
static void find_suspect(char *suspect, size_t n, char *detail, size_t dn) {
    char p[RLC_PATH_MAX], buf[512];
    snprintf(suspect, n, "unknown");
    detail[0] = 0;
    runf(p, sizeof p, RL_FILE_BREADCRUMB);
    if (rlc_read(p, buf, sizeof buf) > 0 && !strncmp(buf, "init ", 5)) {
        buf[strcspn(buf, "\n")] = 0;
        mod_of_path(buf + 5, suspect, n);
        snprintf(detail, dn, "died during init of %s", buf + 5);
        return;
    }
    runf(p, sizeof p, RL_FILE_CRASH);
    if (rlc_read(p, buf, sizeof buf) > 0) {
        buf[strcspn(buf, "\n")] = 0;
        char *lib = strstr(buf, "lib=");
        if (lib) {
            char path[400];
            snprintf(path, sizeof path, "%s", lib + 4);
            path[strcspn(path, " ")] = 0;
            mod_of_path(path, suspect, n);
        }
        snprintf(detail, dn, "%s", buf);
    }
}

static void describe(int status, char *out, size_t n) {
    if (WIFSIGNALED(status)) snprintf(out, n, "killed by signal %d", WTERMSIG(status));
    else if (WIFEXITED(status)) snprintf(out, n, "exited with %d", WEXITSTATUS(status));
    else snprintf(out, n, "status 0x%x", status);
}

static void record_crash(const char *why) {
    char suspect[64], detail[400], p[RLC_PATH_MAX], ts[32], line[700];
    find_suspect(suspect, sizeof suspect, detail, sizeof detail);
    rlc_iso_time(ts, sizeof ts, rlc_now_ms());
    snprintf(line, sizeof line, "%s %s; suspect=%s%s%s\n", ts, why, suspect, detail[0] ? "; " : "", detail);
    statef(p, sizeof p, RL_FILE_LAST_CRASH);
    rlc_write_str(p, line);
    rlc_log('E', "rld", "dji_glasses %s; suspect=%s%s%s", why, suspect, detail[0] ? "; " : "", detail);
}

/* Age of a process in ms (/proc/<pid>/stat starttime against /proc/uptime);
 * -1 if unknown. */
static long proc_age_ms(pid_t pid) {
    char p[64], st[1024], up[64];
    snprintf(p, sizeof p, "/proc/%d/stat", (int)pid);
    if (rlc_read(p, st, sizeof st) <= 0 || rlc_read("/proc/uptime", up, sizeof up) <= 0) return -1;
    char *f = strrchr(st, ')');              /* comm may contain spaces */
    if (!f) return -1;
    /* after ")": field 3 (state) ... field 22 (starttime) = token 19 */
    char *save = NULL, *tok = strtok_r(f + 1, " ", &save);
    for (int i = 0; tok && i < 19; i++) tok = strtok_r(NULL, " ", &save);
    long hz = sysconf(_SC_CLK_TCK);
    if (!tok || hz <= 0) return -1;
    double start_s = (double)strtoull(tok, NULL, 10) / (double)hz;
    double age = atof(up) - start_s;
    return age < 0 ? 0 : (long)(age * 1000);
}

/* Never stop a dji_glasses in the first seconds of its start. The unit once
 * panicked (hung TEE calls) ~2 min after a stock UI was SIGKILLed 1.5 s into
 * its start (docs/safety.md, Known gaps); a UI that has settled has been stopped many times
 * without trouble. At boot the stock UI is older than this already. */
static void let_ui_settle(long age, const char *who) {
    if (age < 0 || age >= UI_SETTLE_MS) return;
    rlc_log('I', "rld", "%s started %ld ms ago; waiting %ld ms before stopping it", who, age,
            (long)UI_SETTLE_MS - age);
    rlc_sleep_ms((int)(UI_SETTLE_MS - age));
}

long rld_ui_settle_ms(void) { return UI_SETTLE_MS; }

/* A host asked this session to stop (rld stop), or init is ending it. */
static int stop_requested(void) {
    char p[RLC_PATH_MAX];
    runf(p, sizeof p, RL_FILE_STOP_REQ);
    return g_term || rlc_exists(p);
}

static void kill_child(pid_t child) {
    if (child <= 0) return;
    kill(child, SIGTERM);
    for (int t = 0; t < 3000; t += 100) {
        if (waitpid(child, NULL, WNOHANG) == child) return;
        rlc_sleep_ms(100);
    }
    kill(child, SIGKILL);
    waitpid(child, NULL, 0);
}

/* Apps the menu started (PC Display's bridge, the settings app) run detached
 * from the UI, in a session of their own, so stopping the UI leaves them
 * running. Stop them first, while the UI they return to still exists: a
 * bridge that outlived its session kept the display planes and the buttons, and the next UI (modded or stock) stayed dark. Everything
 * running from the install area counts, except rld and the core processes (stopped on
 * its own). Bounded: SIGTERM, up to 3 s, then SIGKILL. */
#define MAX_APPS 32
/* Exited, waiting for its parent (init) to reap it. */
static int is_zombie(pid_t pid) {
    char p[64], st[256];
    snprintf(p, sizeof p, "/proc/%d/stat", (int)pid);
    if (rlc_read(p, st, sizeof st) <= 0) return 1;
    const char *c = strrchr(st, ')');
    return c && c[1] == ' ' && (c[2] == 'Z' || c[2] == 'X');
}
/* The name of a program of the install, NULL for any other. */
static const char *own_program(const char *exe) {
    char root[RLC_PATH_MAX];
#ifdef RL_FLAT
    P(root, RL_FLAT_PREFIX);
    return strncmp(exe, root, strlen(root)) ? NULL : exe + strlen(root);
#else
    P(root, RL_PATH_VENDOR_ROOT);
    return strncmp(exe, root, strlen(root)) || exe[strlen(root)] != '/' ? NULL : strrchr(exe, '/') + 1;
#endif
}
static void stop_apps(void) {
    pid_t pids[MAX_APPS];
    int n = 0;
    DIR *d = opendir("/proc");
    if (!d) return;
    struct dirent *e;
    while ((e = readdir(d)) && n < MAX_APPS) {
        if (e->d_name[0] < '1' || e->d_name[0] > '9') continue;
        pid_t pid = (pid_t)atoi(e->d_name);
        if (pid == getpid()) continue;
        char p[64], exe[RLC_PATH_MAX];
        snprintf(p, sizeof p, "/proc/%d/exe", (int)pid);
        ssize_t k = readlink(p, exe, sizeof exe - 1);
        if (k <= 0) continue;
        exe[k] = 0;
        const char *base = own_program(exe);
        if (!base) continue;
        /* rl-usbd belongs to init and outlives sessions: restarting it unbinds USB (usb.c) */
        if (!strncmp(base, "rld", 3) || cores_is_core(base) || !strcmp(base, strrchr("/" RL_FILE_USBD, '/') + 1)) continue;
        rlc_log('I', "rld", "stopping %s (pid %d), started from the menu", base, (int)pid);
        kill(pid, SIGTERM);
        pids[n++] = pid;
    }
    closedir(d);
    for (int t = 0; n > 0; t += 100) {
        int alive = 0;
        for (int i = 0; i < n; i++) {
            if (pids[i] <= 0) continue;
            if (kill(pids[i], 0) == 0 && !is_zombie(pids[i])) alive++;
            else pids[i] = 0;
        }
        if (!alive) break;
        if (t >= 3000) {
            for (int i = 0; i < n; i++)
                if (pids[i] > 0) {
                    rlc_log('W', "rld", "pid %d ignored SIGTERM; killing it", (int)pids[i]);
                    kill(pids[i], SIGKILL);
                }
            break;
        }
        rlc_sleep_ms(100);
    }
}

static void restore_stock(const char *why) {
    rlc_log('W', "rld", "starting the stock UI (%s)", why);
    plat_service(RL_INIT_UI_SERVICE, 1);
}

#ifndef RL_HOST
/* Kill any dji_glasses still running after init stopped its service. */
static void kill_leftover_ui(void) {
    DIR *d = opendir("/proc");
    if (!d) return;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (e->d_name[0] < '1' || e->d_name[0] > '9') continue;
        char p[64], cmd[256];
        snprintf(p, sizeof p, "/proc/%s/cmdline", e->d_name);
        if (rlc_read(p, cmd, sizeof cmd) <= 0) continue;
        if (!strcmp(cmd, RL_PATH_UI_BINARY) || !strcmp(cmd, "dji_glasses")) {
            pid_t pid = (pid_t)atoi(e->d_name);
            rlc_log('W', "rld", "leftover dji_glasses pid %d, terminating", (int)pid);
            kill(pid, SIGTERM);
        }
    }
    closedir(d);
}
#endif

/* Age of the running stock UI in ms, -1 if none or unknown. */
static long stock_ui_age_ms(void) {
#ifdef RL_HOST
    char p[RLC_PATH_MAX];
    const char *v = getenv("RL_TEST_STOCK_AGE_MS");
    return rlc_read_long(rlc_path(p, sizeof p, "/stock_age"), v ? atol(v) : -1);
#else
    long age = -1;
    DIR *d = opendir("/proc");
    if (!d) return -1;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (e->d_name[0] < '1' || e->d_name[0] > '9') continue;
        char p[64], cmd[256];
        snprintf(p, sizeof p, "/proc/%s/cmdline", e->d_name);
        if (rlc_read(p, cmd, sizeof cmd) <= 0) continue;
        if (!strcmp(cmd, RL_PATH_UI_BINARY)) {
            long a = proc_age_ms((pid_t)atoi(e->d_name));
            if (a >= 0 && (age < 0 || a < age)) age = a;
        }
    }
    closedir(d);
    return age;
#endif
}

/* Stop the stock UI for the modded one. -1 when there is none to take over from. 1 (stock UI
 * untouched) when a stop is requested while it settles: a host that starts and then stops right
 * away (the app's Stop while the mods are starting) must not get the stock UI stopped, a modded UI
 * started and, after that one has settled too, the stock UI back (half a minute of a dark or
 * changing screen). */
static int stop_stock(void) {
    char st[32];
    long age = stock_ui_age_ms();
#ifdef RL_LIMIT_STOCK_UI_WAIT_S
    for (long t = 0; age < 0; t += 200) {
        if (stop_requested()) return 1;
        if (t >= STOCK_UI_WAIT_MS) return -1;
        rlc_sleep_ms(200);
        age = stock_ui_age_ms();
    }
#endif
    if (age >= 0 && age < UI_SETTLE_MS) {
        rlc_log('I', "rld", "the stock UI started %ld ms ago; waiting %ld ms before stopping it", age,
                (long)UI_SETTLE_MS - age);
        for (long t = age; t < UI_SETTLE_MS; t += 100) {
            if (stop_requested()) return 1;
            rlc_sleep_ms(100);
        }
    }
    if (stop_requested()) return 1;
    plat_service(RL_INIT_UI_SERVICE, 0);
    for (int t = 0; t < RL_LIMIT_STOP_TIMEOUT_MS; t += 100) {
        plat_service_state(RL_INIT_UI_SERVICE, st, sizeof st);
        if (strcmp(st, "running") && strcmp(st, "stopping")) break;
        rlc_sleep_ms(100);
    }
#ifndef RL_HOST
    kill_leftover_ui();
    rlc_sleep_ms(500);
#endif
    return 0;
}

static pid_t spawn_ui(const char *preload, int expected) {
    char ui[RLC_PATH_MAX], exp[16];
    rlc_path(ui, sizeof ui, RL_PATH_UI_BINARY);
    snprintf(exp, sizeof exp, "%d", expected);
    pid_t pid = fork();
    if (pid != 0) return pid;
    /* child: only async-signal-safe-ish calls until exec */
    signal(SIGTERM, SIG_DFL);
    setenv("LD_PRELOAD", preload, 1);
    setenv("RL_EXPECT", exp, 1);
#ifdef RL_FLAT
    setenv("RL_CURRENT_DIR", RL_PATH_CURRENT, 1);   /* for mods built against an SDK that has it elsewhere */
#endif
    execl(ui, "dji_glasses", "-g", "-f", (char *)NULL);
    _exit(127);
}

static void write_session(const char *mode, pid_t rld, pid_t ui, int64_t started, int healthy, const char *real) {
    char p[RLC_PATH_MAX], line[256];
    runf(p, sizeof p, RL_FILE_SESSION);
    snprintf(line, sizeof line, RLC_SESSION_FMT "\n", mode, (int)rld, (int)ui, (long long)started, healthy,
             strrchr(real, '/') + 1, RL_BUILD_VERSION);
    rlc_write_str(p, line);
}

int rld_session_healthy(const char *dir) {
    char p[RLC_PATH_MAX], line[256], field[128];
    int supervisor, ui;
    runf(p, sizeof p, RL_FILE_SESSION);
    snprintf(field, sizeof field, " healthy=1 dir=%s", dir);
    const char *f = rlc_read(p, line, sizeof line) > 0 ? strstr(line, field) : NULL;
    char after = f ? f[strlen(field)] : 0;   /* the dir ends there: later fields may follow */
    return rlc_session_running() && f && (after == ' ' || after == '\n') &&
           sscanf(line, "mode=%*s rld=%d ui=%d", &supervisor, &ui) == 2 && supervisor > 1 && ui > 1 &&
           !is_zombie(supervisor) && !is_zombie(ui);
}

static long field(const char *s, const char *key) {
    char k[32];
    snprintf(k, sizeof k, "%s=", key);
    const char *f = strstr(s, k);
    return f ? strtol(f + strlen(k), NULL, 10) : -1;
}

/* Loader report: "pid=<n> loaded=<n> expected=<n> frames=<n> t=<s>" */
static int is_healthy(pid_t child, int expected, char *report, size_t n) {
    char p[RLC_PATH_MAX];
    runf(p, sizeof p, RL_FILE_HEALTH);
    if (rlc_read(p, report, n) <= 0) { snprintf(report, n, "no report from the loader"); return 0; }
    report[strcspn(report, "\n")] = 0;
    return field(report, "pid") == child && field(report, "loaded") == expected &&
           field(report, "expected") == expected;
}

/* The UI runs: every module is initialised (core.menu takes launch requests) and it draws. */
static int ui_running(pid_t child, int expected) {
    char report[300];
    return is_healthy(child, expected, report, sizeof report) && field(report, "frames") > 0;
}

static int daemonize(void) {
    int fds[2];
    if (pipe(fds) < 0) return -1;
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid > 0) {
        char c;
        close(fds[1]);
        ssize_t r = read(fds[0], &c, 1);   /* wait until the child left our session */
        (void)r;
        printf("started (pid %d)\n", (int)pid);
        fflush(stdout);
        _exit(0);
    }
    close(fds[0]);
    setsid();
    ssize_t w = write(fds[1], "x", 1);
    (void)w;
    close(fds[1]);
    int nul = open("/dev/null", O_RDWR);
    if (nul >= 0) { dup2(nul, 0); dup2(nul, 1); dup2(nul, 2); if (nul > 2) close(nul); }
    return 0;
}

/* The new version's rld is another program than this one: a switch hands the session over to it
 * (it starts the new version itself) instead of running the new version under this rld. */
static int rld_changes(const char *version_dir) {
    char next[PATH_MAX], a[65], b[65];
    snprintf(next, sizeof next, "%s/%s", version_dir, RL_FILE_RLD);
    return rlc_sha256_file("/proc/self/exe", a, NULL) == 0 && rlc_sha256_file(next, b, NULL) == 0 && strcmp(a, b);
}

/* LD_PRELOAD and the module count from the resolved current version dir (so an install
 * during the session doesn't change what a respawn loads), and the core processes of that version. */
static char *load_version(const idx_t *x, int *expected, rld_cores *cores, char *real, int *pin) {
    char cur[RLC_PATH_MAX];
    rlc_path(cur, sizeof cur, RL_PATH_CURRENT);
    if (!realpath(cur, real)) return NULL;
#ifndef RL_FLAT
    char dir[96];
    idx_dirname(x, dir, sizeof dir);
    if (strcmp(dir, strrchr(real, '/') + 1)) return NULL;
#endif
    size_t cap = (size_t)x->npreload * (RLC_PATH_MAX + 1) + 1;
    char *preload = calloc(1, cap);
    if (!preload) return NULL;
    char index[PATH_MAX];
    if (snprintf(index, sizeof index, "%s/%s", real, RL_FILE_INDEX) >= (int)sizeof index ||
        (*pin = open(index, O_RDONLY | O_CLOEXEC | O_NOFOLLOW)) < 0) { free(preload); return NULL; }
    for (int i = 0; i < x->npreload; i++) {
        size_t l = strlen(preload);
#ifdef RL_FLAT
        char lib[RLC_PATH_MAX];
        snprintf(preload + l, cap - l, "%s%s", i ? ":" : "", P(lib, x->preload[i]));
#else
        snprintf(preload + l, cap - l, "%s%s/%s", i ? ":" : "", real, x->preload[i]);
#endif
    }
    *expected = x->npreload - 1;
    cores_setup(cores, real, x);
    return preload;
}

static int g_ui_taken;   /* the stock UI was stopped for a modded one */

static int session(int boot, int detach, int handover) {
    const char *mode = boot ? "boot" : "start";
    char p[RLC_PATH_MAX], err[300];

    if (detach && daemonize() < 0) return rld_fail("cannot detach: %s", strerror(errno));
    int admission = rld_lock_vendor(LOCK_SH | (boot ? LOCK_NB : 0));
    if (boot && admission < 0) { rlc_log('W', "rld", "boot: install lock unavailable, leaving stock UI"); return 0; }
    if (admission < 0) return rld_fail("cannot lock /vendor for session admission: %s", strerror(errno));
    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    signal(SIGPIPE, SIG_IGN);

    /* Every early exit decides what the *next* boot finds: the trigger files
     * were consumed by this boot's upgrade_test, so "leave it" is not an
     * option. Boot start retries when the boot was not ours or failed early;
     * it stops when boot start is off or the ladder is used up. */
    if (boot) {
        /* the domain proves init's handoff; the uptime is what the bypass-key
         * instruction (hold BACK until ...) has to cover */
        char ctx[128] = "", up[32] = "?";
        plat_self_context(ctx, sizeof ctx);
        int fd = open("/proc/uptime", O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            ssize_t r = read(fd, up, sizeof up - 1);
            close(fd);
            up[r > 0 ? r : 0] = 0;
            up[strcspn(up, " \n")] = 0;
            if (!up[0]) snprintf(up, sizeof up, "?");
        }
        rlc_log('I', "rld", "boot: started in %s, %s s after power-on", ctx[0] ? ctx : "unknown domain", up);
    }
    statef(p, sizeof p, RL_FILE_DISABLED);
    int kill_switch = rlc_exists(p);
    if (kill_switch) {
        rlc_log('I', "rld", "%s: kill switch on, stock UI", mode);
        if (boot && boot_trigger_remove() < 0)
            rlc_log('W', "rld", "could not remove the boot trigger");
        if (!detach && !boot) return rld_fail("kill switch is on (rld safe off)");
        return 0;
    }
    statef(p, sizeof p, RL_FILE_ARMED);
    int armed = rlc_exists(p);
    if (boot && !armed) {
        boot_trigger_remove();
        return 0;
    }
    /* The trigger this boot ran on is gone (the stock reader deleted it before running it):
     * plant the next one at once, before anything that takes time, so a boot that ends early
     * (switched on again from a charger boot) cannot lose it. The exits below that end boot
     * start (firmware change, the attempt ladder) remove it again. */
    if (boot) boot_trigger_ensure();
    if (boot) {
        char why[200];
        if (boot_mode_skip(why, sizeof why)) {
            char line[220];
            rlc_log('I', "rld", "boot: %s, stock UI", why);
            snprintf(line, sizeof line, "skipped: %s", why);
            set_last_boot(line);
            boot_trigger_ensure();     /* this boot is not ours, the next may be */
            return 0;
        }
    }

    idx_t x;
    if (rld_load_current(&x, err, sizeof err) < 0) {
        rlc_log('E', "rld", "%s: index: %s", mode, err);
        return boot ? 0 : rld_fail("index: %s", err);
    }
    if (boot && !x.rc[0]) {
        idx_free(&x);
        rlc_log('I', "rld", "boot: current version has no boot rc, leaving stock UI");
        if (!rld_is_ram() && rld_arm(0, err, sizeof err) < 0) rlc_log('W', "rld", "boot: %s", err);
        return 0;
    }
    /* the same tree every time: create what is missing, fix modes and labels */
    int tr = rld_tree_ensure(&x, err, sizeof err);
    if (tr < 0) {
        rlc_log('E', "rld", "%s: %s, stock UI", mode, err);
        idx_free(&x);
        return boot ? 0 : rld_fail("%s", err);
    }
    if (tr > 0) rlc_log('W', "rld", "%s: %s", mode, err);
    int lock = acquire_lock();
    if (lock < 0) {
        idx_free(&x);
        if (boot) boot_trigger_ensure();    /* a manual session holds it, retry next boot */
        if (detach) {                       /* dji_services' channel runs every command twice */
            rlc_log('I', "rld", "start: a session is already running");
            return 0;
        }
        return boot ? 0 : rld_fail("a session is already running");
    }
    runf(p, sizeof p, RL_FILE_SESSION);
    if (unlink(p) < 0 && errno != ENOENT) return rld_fail("cannot clear the previous session report");
    /* A stop request from before the lock was ours is stale (not in a handover: that one came
     * during the switch); from here on one is for this session, also while it still decides or
     * waits for the stock UI (clear_run keeps it). */
    runf(p, sizeof p, RL_FILE_STOP_REQ);
    if (!handover) unlink(p);
    runf(p, sizeof p, RL_FILE_POWER_REQ);
    unlink(p);

    long boot_attempts = -1;   /* boot: the count before this attempt */
    if (boot) {

        char b_now[300], b_inst[300];
        rld_build_id(b_now, sizeof b_now);
        statef(p, sizeof p, RL_FILE_BUILD);
        if (rlc_read(p, b_inst, sizeof b_inst) <= 0) b_inst[0] = 0;
        b_inst[strcspn(b_inst, "\n")] = 0;
        if (strcmp(b_now, b_inst)) {
            rlc_log('W', "rld", "boot: firmware build changed since install (%s -> %s), stock UI", b_inst, b_now);
            set_last_boot("skipped: firmware build changed since install");
            boot_trigger_remove();
            idx_free(&x);
            close(lock);
            return 0;
        }

        if (plat_key_bypass(RL_BYPASS_KEY_CODE, BYPASS_POLL_MS)) {
            rlc_log('I', "rld", "boot: bypass key used, stock UI");
            set_last_boot("bypassed: BACK at power-on");
            boot_trigger_ensure();    /* one boot only: the next one starts us */
            idx_free(&x);
            close(lock);
            return 0;
        }

        statef(p, sizeof p, RL_FILE_ATTEMPTS);
        long attempts = rlc_read_long(p, RL_LIMIT_BOOT_ATTEMPTS_MAX);   /* unreadable = paused */
        if (attempts < 0 || attempts >= RL_LIMIT_BOOT_ATTEMPTS_MAX) {
            rlc_log('W', "rld", "boot: %ld starts without a healthy UI, boot start paused", attempts);
            set_last_boot("paused: earlier starts never became healthy");
            boot_trigger_remove();
            idx_free(&x);
            close(lock);
            return 0;
        }
        boot_attempts = attempts;
        if (rlc_write_long(p, attempts + 1) < 0) {
            rlc_log('E', "rld", "boot: cannot count the attempt, stock UI");
            idx_free(&x);
            close(lock);
            return 0;
        }
    }

    /* Plant before touching the UI: a crash during the start then still retries
     * on the next boot, and a manual start repairs a wiped /cache. A failed
     * plant costs the next boot (stock UI), never this one. */
    if (armed && !boot_trigger_present() && boot_trigger_plant() < 0)
        rlc_log('W', "rld", "%s: boot trigger not planted; the next boot is the stock UI", mode);

    char real[PATH_MAX];
    int expected = 0;
    rld_cores cores;
    int pin;
    char *preload = load_version(&x, &expected, &cores, real, &pin);
    close(admission);
    idx_free(&x);
    if (!preload) {
        rlc_log('E', "rld", "%s: cannot resolve %s", mode, RL_PATH_CURRENT);
        return boot ? 0 : rld_fail("cannot resolve current version");
    }
#ifndef RL_FLAT
    /* every boot gate has passed: permissive from here, or no session */
    if (boot && selinux_permissive("rld", "boot") < 0) {
        /* counts as a failed start: a switch that cannot succeed fails on every boot, and the
         * ladder pauses boot start after that like after any other failed start */
        rlc_log('W', "rld", "boot: SELinux switch failed, stock UI");
        set_last_boot("skipped: SELinux switch failed");
        free(preload);
        close(lock);
        return 0;
    }
#endif

    if (!detach && !boot) {
        /* foreground start from a shell: report before blocking */
        printf("started\n");
        fflush(stdout);
    }

    clear_run();
    rlc_log('I', "rld", "%s: starting dji_glasses with %d module(s)", mode, expected);
    int kept = stop_stock();
    if (kept) {
        /* stopped before anything was taken over: the stock UI simply stays */
        runf(p, sizeof p, RL_FILE_STOP_REQ);
        unlink(p);
        if (kept > 0) rlc_log('I', "rld", "%s: stop requested before the stock UI was stopped; it stays", mode);
        else rlc_log('W', "rld", "%s: no stock UI to take over from", mode);
        if (boot && boot_attempts >= 0) {
            statef(p, sizeof p, RL_FILE_ATTEMPTS);
            if (rlc_write_long(p, boot_attempts) < 0)    /* nothing ran: not an attempt */
                rlc_log('E', "rld", "boot: cannot give the attempt back; this boot counts as one");
            set_last_boot(kept > 0 ? "stopped before the start" : "skipped: the stock UI did not start");
        }
        if (boot && !g_term) usb_mode_start();   /* the USB mode does not depend on the mods */
        free(preload);
        close(lock);
        return 0;
    }

    pid_t self = getpid();
    int64_t window_start = rlc_mono_ms(), started;
    int crashes = 0, healthy = 0, rc = 0;
    after_t after = {0};          /* apps for the UI a reload brings up, once it runs */
    /* boot: the attempt stays open until the first healthy UI or a host's stop or update. A
     * failure after that falls back to stock but does not count: a panic, a hang or a power cut
     * then no longer pauses boot start, but each boot runs long enough to turn ROTORLINK off. */
    int attempt = boot;
    g_ui_taken = 1;
    pid_t child = spawn_ui(preload, expected);
    started = rlc_mono_ms();
    write_session(mode, self, child, rlc_now_ms(), 0, real);
    cores_poll(&cores);    /* hub and link after the UI: they never delay the UI's start */
    if (boot) usb_mode_start();   /* after every boot gate (BACK bypass included); detached */

    for (;;) {
        rlc_sleep_ms(200);
        cores_poll(&cores);
        runf(p, sizeof p, RL_FILE_POWER_REQ);
        char action[16] = "";
        long action_len = rlc_read(p, action, sizeof action);
        int power = action_len > 0 &&
                    (!strcmp(action, "reboot\n") || !strcmp(action, "off\n"));
        int power_off = power && !strcmp(action, "off\n");
        if (action_len >= 0) {
            if (action_len > 0 && !power)
                rlc_log('W', "rld", "ignoring invalid power request");
            unlink(p);
        }
        runf(p, sizeof p, RL_FILE_STOP_REQ);
        if (g_term || power || rlc_exists(p)) {
            unlink(p);
            if (!g_term && !power) rlc_log('I', "rld", "%s: stop requested", mode);
            cores_term_link(&cores);  /* no app starts from a host from here on */
            stop_apps();       /* before the hub (they are its clients) and the UI */
            cores_term(&cores);    /* the hub stops its hardware while the UI is handed back */
            if (!g_term && !power) let_ui_settle(proc_age_ms(child), "the modded UI");
            /* A host's request before the health check is not a failed start (someone is in
             * control); init's SIGTERM then still counts as one. */
            if (attempt && !g_term) boot_ok("ok (stopped from a host)");
            /* Init kills a host-started session without SIGTERM (measured), so our part stops
             * above; the UI stays and takes the shutdown like the stock one. */
            if (power && (power_off ? rld_power_off() : rld_power_reboot()) == 0) break;
            kill_child(child);
            restore_stock("session stopped");
            break;
        }
        /* switch (a host installed a new version while this session ran): the new version's
         * UI, hub and apps, without the stock UI in between, so no stock UI has to settle
         * first. When rld itself changed, this process becomes the new version's rld (exec, same
         * pid, init's service or the detached start alike) and that one starts the session. */
        runf(p, sizeof p, RL_FILE_SWITCH_REQ);
        int selecting = -1;
        if (rlc_exists(p)) {
            selecting = rld_lock_vendor(LOCK_SH | LOCK_NB);
            if (selecting < 0 && errno != EWOULDBLOCK) { unlink(p); rlc_log('E', "rld", "cannot lock /vendor for switch"); }
        }
        if (selecting >= 0) {
            unlink(p);
            idx_t nx;
            char nreal[PATH_MAX];
            int nexp = 0, npin;
            rld_cores ncores;
            char *npre = NULL;
            if (rld_load_current(&nx, err, sizeof err) == 0) {
                char terr[300] = "";
                if (rld_tree_ensure(&nx, terr, sizeof terr) != 0) rlc_log('W', "rld", "%s: %s", mode, terr);
                npre = load_version(&nx, &nexp, &ncores, nreal, &npin);
                idx_free(&nx);
            }
            close(selecting);
            if (!npre) {
                rlc_log('E', "rld", "%s: switch: cannot load the installed version (%s); this one keeps running", mode, err);
                continue;
            }
            rlc_log('I', "rld", "%s: switching to %s (%d module(s))", mode, strrchr(nreal, '/') + 1, nexp);
            let_ui_settle(proc_age_ms(child), "the modded UI");
            cores_term_link(&cores);
            stop_apps();
            cores_term(&cores);
            kill_child(child);
            cores_finish(&cores);
            /* What the old version's writers left for its next UI names its entries: dropped
             * once they all stopped, a console's last publish included. */
            if (after.n) rlc_log('W', "rld", "%s: switch: %d app(s) for after the reload not started", mode, after.n);
            after.n = 0;
            runf(p, sizeof p, RL_FILE_LAUNCH_AFTER);
            rl_request_drop(p);
            runf(p, sizeof p, RL_FILE_RELOAD_REQ);
            unlink(p);
            /* the boot itself went fine; what follows is a host's update */
            if (attempt) boot_ok("ok (updated from a host)");
            attempt = 0;
            if (rld_changes(nreal)) {
                char next[PATH_MAX];
                snprintf(next, sizeof next, "%s/%s", nreal, RL_FILE_RLD);
                rlc_log('I', "rld", "%s: rld changed: handing the session over to %s's", mode, strrchr(nreal, '/') + 1);
                /* the session lock and the version pins are close-on-exec: the new rld takes them anew */
                execl(next, "rld", "start", "--handover", (char *)NULL);
                rlc_log('E', "rld", "%s: cannot run the new rld (%s); leaving this session stopped", mode, strerror(errno));
                free(npre);
                close(npin);
                restore_stock("cannot run the new rld");
                rc = 1;
                break;
            }
            mode = "start";
            free(preload);
            close(pin);
            pin = npin;
            preload = npre;
            strcpy(real, nreal);
            expected = nexp;
            cores = ncores;
            clear_child_files();
            crashes = 0;
            window_start = rlc_mono_ms();
            child = spawn_ui(preload, expected);
            started = rlc_mono_ms();
            healthy = 0;
            write_session(mode, self, child, rlc_now_ms(), 0, real);
            cores_poll(&cores);
            continue;
        }
        /* reload (the settings app changed a mod's config): a fresh UI, not a crash */
        runf(p, sizeof p, RL_FILE_RELOAD_REQ);
        if (rlc_exists(p)) {
            unlink(p);
            rlc_log('I', "rld", "%s: reloading the UI (settings changed)", mode);
            let_ui_settle(proc_age_ms(child), "the modded UI");
            stop_apps();
            kill_child(child);
            take_after(&after, mode);   /* the console hands its apps on before it asks for the reload */
            clear_child_files();
            child = spawn_ui(preload, expected);
            started = rlc_mono_ms();
            healthy = 0;
            write_session(mode, self, child, rlc_now_ms(), 0, real);
            continue;
        }
        if (after.n && ui_running(child, expected)) hand_after(&after, mode);
        int status;
        pid_t r = waitpid(child, &status, WNOHANG);
        if (r == child) {
            char why[64];
            describe(status, why, sizeof why);
            stop_apps();   /* the next UI (modded or stock) needs the display back */
            runf(p, sizeof p, RL_FILE_RESTART_REQ);
            if (rlc_exists(p)) {
                unlink(p);
                rlc_log('I', "rld", "dji_glasses %s on request, restarting", why);
            } else {
                record_crash(why);
                if (rlc_mono_ms() - window_start > RL_LIMIT_CRASH_WINDOW_S * 1000LL) {
                    window_start = rlc_mono_ms();
                    crashes = 0;
                }
                if (++crashes >= RL_LIMIT_CRASH_MAX) {
                    cores_term(&cores);
                    restore_stock("crash loop");
                    if (attempt) boot_failed("failed: crash loop");
                    rc = 1;
                    break;
                }
                rlc_sleep_ms((int)RESPAWN_MS);
            }
            clear_child_files();
            child = spawn_ui(preload, expected);
            started = rlc_mono_ms();
            healthy = 0;
            write_session(mode, self, child, rlc_now_ms(), 0, real);
            continue;
        }
        if (!healthy && rlc_mono_ms() - started >= HEALTH_CHECK_MS) {
            char report[300];
            if (is_healthy(child, expected, report, sizeof report)) {
                healthy = 1;
                /* a crash recorded before is history now (the log keeps it): hosts show
                 * last_crash for as long as it exists */
                statef(p, sizeof p, RL_FILE_LAST_CRASH);
                unlink(p);
                write_session(mode, self, child, rlc_now_ms(), 1, real);
                rlc_log('I', "rld", "%s: healthy (%s)", mode, report);
                if (attempt) boot_ok("ok");
                attempt = 0;
            } else {
                char why[400];
                snprintf(why, sizeof why, "not healthy after %ld s (%s)", HEALTH_CHECK_MS / 1000, report);
                record_crash(why);
                cores_term_link(&cores);
                stop_apps();
                cores_term(&cores);
                kill_child(child);
                restore_stock("not healthy");
                if (attempt) boot_failed("failed: not healthy");
                rc = 1;
                break;
            }
        }
    }
    cores_finish(&cores);  /* after the stock UI is back; bounded */
    close(pin);
    free(preload);
    runf(p, sizeof p, RL_FILE_SESSION);
    unlink(p);
    close(lock);
    return rc;
}

/* handover: the previous rld stopped its UI and exec'd this one (the stock UI is not running).
 * Whatever keeps this session from starting (the kill switch, a stop asked for during the switch,
 * a failure) must bring the stock UI back, as the old rld's stop would have; not when a start that
 * came between took the session lock (its session owns the screen). */
int cmd_session(int boot, int detach, int handover) {
    int rc = session(boot, detach, handover);
    if (handover && !g_ui_taken && !g_lock_held) restore_stock("the handed-over session did not start");
    return rc;
}

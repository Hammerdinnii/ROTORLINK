// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * screenrec: the goggles' screen into an MP4 file on the SD card, with or without an aircraft.
 *
 * DJI's own recorder came on without an aircraft (RecordManager reached "recording", fw 01.00.1600) but the owner
 * found no file, so this writes the file itself (mp4.c). Its pictures come from the stream the goggles encode for the
 * phone app (stream.c); while DJI's service encodes nothing, as on the owner's goggles without an aircraft, from the
 * display controller's buffers (panel.c). Nothing of it runs in DJI's programs.
 *
 * The console's switch runs it for both presses. The first one holds `lock` and records; the next finds the lock
 * held and sends its holder SIGTERM, as rld does at a session's end. `state` exists while it records: the switch.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include "mp4.h"
#include "panel.h"
#include "rl_screenrec_contract.h"
#include "rl_status.h"
#include "rlc.h"
#include "stream.h"

#define MB (1024 * 1024)
#define LOG(level, ...) rlc_log(level, "screenrec", __VA_ARGS__)

static volatile sig_atomic_t g_stop;
static char g_state[RLC_PATH_MAX], g_status[RLC_PATH_MAX], g_card[RLC_PATH_MAX], g_dir[RLC_PATH_MAX];

static struct {
    int fd;                             /* -1: no file open */
    char name[64], path[RLC_PATH_MAX + 80];
    mp4 m;
    h264_config c;
} F = { .fd = -1 };
static int g_files;                     /* saved by this recording */
static uint64_t g_ms, g_bytes;
static char g_last[64];                 /* the last one saved */

static void on_signal(int s) { (void)s; g_stop = 1; }

/* The page's card and the Home row. `after`: what is left when this program has gone; it names the session's rld,
 * so it goes with the session */
static void say(int after, const char *tone, const char *value, const char *fmt, ...)
{
    char text[RL_HOME_STATUS_MAX], p[RLC_PATH_MAX], line[256], detail[RL_STATUS_TEXT];
    const char *rld = NULL;
    int n = -1;
    if (after) {
        rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_SESSION);
        if (rlc_read(p, line, sizeof line) > 0) rld = strstr(line, "rld=");
        n = snprintf(text, sizeof text, "%s%.*s%s", rld ? "pid=" : "", rld ? (int)strspn(rld + 4, "0123456789") : 0,
                     rld ? rld + 4 : "", rld ? "\n" : "");
    } else n = rl_status_self(text, sizeof text);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(detail, sizeof detail, fmt, ap);
    va_end(ap);
    snprintf(text + n, sizeof text - (size_t)n, "tone=%s\nvalue=%s\ndetail=%s\n", tone, value, detail);
    if (rl_status_store(g_status, text)) LOG('W', "cannot write %s: %s", g_status, strerror(errno));
}

/* ---- the SD card ---- */

static int card_mounted(void)           /* a card is a file system of its own */
{
    char above[RLC_PATH_MAX];
    struct stat card, parent;
    snprintf(above, sizeof above, "%.*s", (int)(strrchr(g_card, '/') - g_card), g_card);
    return !stat(g_card, &card) && !stat(above, &parent) && card.st_dev != parent.st_dev;
}

static long long card_free_mb(void)
{
    struct statvfs v;
    return statvfs(g_card, &v) ? -1 : (long long)((unsigned long long)v.f_bavail * v.f_frsize / MB);
}

/* What a PC sees of the card over USB: the block device in DJI's mass storage. For the log */
static void log_card(void)
{
    char p[RLC_PATH_MAX], lun[128] = "";
    rlc_path(p, sizeof p, RL_SCREENREC_USB_LUN);
    if (rlc_read(p, lun, sizeof lun) < 0) snprintf(lun, sizeof lun, "unreadable");
    lun[strcspn(lun, "\r\n")] = 0;
    LOG('I', "SD card: %s, %lld MB free; shown over USB: %s", card_mounted() ? "in" : "not there", card_free_mb(), *lun ? lun : "nothing");
}

/* One more than the highest number in the folder: a deleted recording's number may come back, a file never goes */
static int next_number(void)
{
    const size_t lp = strlen(RL_SCREENREC_PREFIX);
    int best = 0;
    DIR *d = opendir(g_dir);
    for (struct dirent *e; d && (e = readdir(d));) {
        if (strncasecmp(e->d_name, RL_SCREENREC_PREFIX, lp) || !isdigit((unsigned char)e->d_name[lp])) continue;
        const long v = strtol(e->d_name + lp, NULL, 10);
        if (v > best && v < 1000000) best = (int)v;
    }
    if (d) closedir(d);
    return best + 1;
}

/* ---- the file ---- */

static int file_open(const h264_config *c)
{
    if (mkdir(g_dir, 0775) && errno != EEXIST) return -1;
    for (int n = next_number(), tries = 0; F.fd < 0; n++) {
        snprintf(F.name, sizeof F.name, "%s%04d%s", RL_SCREENREC_PREFIX, n, RL_SCREENREC_SUFFIX);
        snprintf(F.path, sizeof F.path, "%s/%s", g_dir, F.name);
        F.fd = open(F.path, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0664);
        if (F.fd < 0 && (errno != EEXIST || ++tries > 100)) { F.path[0] = 0; return -1; }
    }
    F.c = *c;
    if (mp4_open(&F.m, F.fd, c)) {
        const int e = errno;
        mp4_close(&F.m);
        close(F.fd);
        F.fd = -1;
        unlink(F.path);
        F.path[0] = 0;
        errno = e;
        return -1;
    }
    rlc_fsync_dir(g_dir);
    LOG('I', "writing %s/%s, %dx%d", RL_SCREENREC_DIR, F.name, c->w, c->h);
    say(0, "red", "Recording", "To %s/%s on the SD card. The same switch stops it", RL_SCREENREC_DIR, F.name);
    return 0;
}

/* 0: saved (or nothing to save); -1: what was written may be all there is of it */
static int file_close(void)
{
    if (F.fd < 0) return 0;
    const uint32_t ms = mp4_ms(&F.m);
    int r = mp4_close(&F.m), e = errno;
    const uint64_t n = mp4_bytes(&F.m);
    if (close(F.fd) && !r) { r = -1; e = errno; }
    F.fd = -1;
    if (r && e == ENODATA) {
        unlink(F.path);
        F.path[0] = 0;
        return 0;
    }
    rlc_fsync_dir(g_dir);
    struct stat st;
    if (!r && (stat(F.path, &st) || (uint64_t)st.st_size != n)) { r = -1; e = EIO; }
    if (r) {
        LOG('E', "%s: its end was not written: %s", F.name, strerror(e));
        errno = e;
        return -1;
    }
    LOG('I', "saved %s/%s: %u.%u s, %llu bytes", RL_SCREENREC_DIR, F.name, ms / 1000, ms / 100 % 10, (unsigned long long)n);
    g_files++; g_ms += ms; g_bytes += n;
    snprintf(g_last, sizeof g_last, "%s", F.name);
    return 0;
}

static const char *write_reason(int e)
{
    return e == ENOSPC || e == EDQUOT ? "The SD card is full" : e == EROFS ? "The SD card is write-protected"
         : e == ENOMEM ? "The goggles are out of memory" : "The SD card did not take the file";
}

/* ---- recording ---- */

/* One picture into the file it belongs to: 0, -1 with errno */
static int picture(const stream_au *au)
{
    h264_config c;
    if (au->key && !h264_config_read(&c, au->data, au->n)) {
        /* another source or picture size (an aircraft linked), or no room for the index before FAT32's end: the next file */
        if (F.fd >= 0 && (!h264_config_same(&c, &F.c) || mp4_bytes(&F.m) > (uint64_t)RL_SCREENREC_FILE_MAX_MB * MB) && file_close()) return -1;
        if (F.fd < 0 && file_open(&c)) return -1;
    }
    return F.fd < 0 ? 0 : mp4_picture(&F.m, au->data, au->n, au->key, au->us);
}

/* Until a stop, or a reason to end it; that in why, "" for a stop.
 * `taking`: DJI's pictures are wanted. `panel`: our own reading runs. Both, from when DJI's service speaks up again to
 * its first key picture: nothing between them is missing in the files. */
static void record(char *why, size_t n)
{
    char r[200];
    stream_init();
    stream_take(1);
    const uint64_t began = stream_now();
    uint64_t last = began, synced = began, asked = began;
    unsigned dji = 0, own = 0, lost = 0;
    int open = !stream_open(r, sizeof r), taking = 1, panel = 0, tried = 0, quiet = 0;
    *why = 0;
    if (!open) LOG('W', "no video from DJI's service: %s", r);
    while (!g_stop) {
        stream_au au;
        const int k = stream_next(&au, 100);
        const uint64_t now = stream_now();
        if (k == 1) {
            if (au.dji && taking && panel) {
                panel_stop(0);
                panel = tried = 0;
            }
            if (!au.dji && !panel) { free(au.data); continue; }     /* came after DJI's first one */
            if (!(au.dji ? dji++ : own++)) LOG('I', "first picture %s: %zu bytes, %s", au.dji ? "from DJI's service" : "of our own", au.n, au.key ? "a key" : "not a key");
            const int bad = picture(&au), e = errno;
            if (F.fd >= 0) last = now;          /* not au.us, the encoder may be behind. One that no file can take is as good as none */
            free(au.data);
            if (bad) {
                LOG('E', "%s: %s", F.name, strerror(e));
                snprintf(why, n, "%s", write_reason(e));
                break;
            }
        } else if (now - last > (uint64_t)(F.fd < 0 && !g_files ? RL_SCREENREC_FIRST_MS : RL_SCREENREC_LOST_MS) * 1000) {
            LOG('E', "no picture for %u s", (unsigned)((now - last) / 1000000));
            snprintf(why, n, "%s", panel_fault() ? panel_fault() : F.fd < 0 && !g_files ? "The goggles gave no picture" : "The goggles' video stopped");
            break;
        }
        if (k < 0) {
            LOG('W', "DJI's video service went away");
            stream_close();
            open = 0;
        }
        const int silent = !open || (stream_silent() > (uint64_t)RL_SCREENREC_STALL_MS * 1000 && now - began > (uint64_t)RL_SCREENREC_PANEL_AFTER_MS * 1000);
        if (silent && !tried) {
            LOG('I', "no picture from DJI's service: reading the screen itself");
            tried = 1;
            stream_take(taking = 0);            /* first: none of its pictures behind our first one */
            if (!(panel = !panel_start())) stream_take(taking = 1);
        } else if (silent && panel && taking) stream_take(taking = 0);
        else if (!silent && !taking) { stream_take(taking = 1); asked = now; }
        if (!silent && quiet) LOG('I', "DJI's service gives pictures again");
        quiet = silent;
        /* it rebuilds its pipeline when an aircraft links; and one that speaks but gives no key picture may at a new subscription */
        if ((silent || panel) && now - asked > (uint64_t)RL_SCREENREC_RETRY_MS * 1000) {
            asked = now;
            if (open) stream_close();
            open = !stream_open(r, sizeof r);
        }
        lost += stream_lost();
        if (now - synced > (uint64_t)RL_SCREENREC_SYNC_MS * 1000) {
            synced = now;
            if (F.fd >= 0) fdatasync(F.fd);     /* a card that fails shows at the next write */
            if (!card_mounted()) snprintf(why, n, "The SD card was taken out");
            else if (card_free_mb() < RL_SCREENREC_FREE_MIN_MB) snprintf(why, n, "The SD card is full");
            if (*why) break;
        }
    }
    unlink(g_state);                    /* the switch goes off at once; the file's end may take a moment */
    const uint64_t stop = stream_now();
    if (panel) panel_stop(!*why);
    const uint64_t drain = stream_now();
    stream_au au;
    while (!*why && stream_now() - drain < (uint64_t)RL_SCREENREC_DRAIN_MS * 1000 && stream_next(&au, 0) == 1) {
        const int end = au.dji ? panel || au.us > stop || picture(&au) : panel && picture(&au);
        free(au.data);
        if (end) break;
    }
    if (open) stream_close();
    LOG('I', "%s: %u pictures from DJI's service, %u of our own, %u lost", *why ? why : "stopped", dji, own, lost + stream_lost());
}

static int run(void)
{
    char why[RL_STATUS_TEXT];
    log_card();
    if (!card_mounted()) snprintf(why, sizeof why, "No SD card in the goggles");
    else if (card_free_mb() < RL_SCREENREC_FREE_MIN_MB) snprintf(why, sizeof why, "The SD card is full: %lld MB left", card_free_mb());
    else {
        char self[64];
        rl_status_self(self, sizeof self);
        say(0, "amber", "Starting", "Waiting for the goggles' picture");
        if (rl_status_store(g_state, self)) LOG('W', "cannot write %s: %s", g_state, strerror(errno));
        record(why, sizeof why);
        const int bad = file_close(), e = errno;
        if (bad && !*why) snprintf(why, sizeof why, "%s", write_reason(e));
    }
    char what[160];
    const unsigned s = (unsigned)(g_ms / 1000);
    snprintf(what, sizeof what, "%d:%02d, %llu MB, in %s", s / 60, s % 60, (unsigned long long)((g_bytes + MB / 2) / MB), RL_SCREENREC_DIR);
    if (*why && !g_files) say(1, "red", F.path[0] ? "Not saved whole" : "Nothing recorded", "%s", why);
    else if (*why) say(1, "amber", "Stopped early", "%s. Saved %s: %s", why, g_last, what);
    else if (!g_files) say(1, "grey", "Nothing recorded", "It was stopped before the first picture");
    else if (g_files > 1) say(1, "green", "Saved", "%d files up to %s: %s on the SD card", g_files, g_last, what);
    else say(1, "green", "Saved", "%s: %s on the SD card", g_last, what);
    return *why ? 1 : 0;
}

/* ---- one at a time ---- */

/* The program that holds the lock: 0 when it is free now */
static pid_t holder(int fd, struct flock l)
{
    return fcntl(fd, F_GETLK, &l) || l.l_type == F_UNLCK ? 0 : l.l_pid;
}

static int recording(pid_t pid)
{
    char b[128];
    rl_status s;
    if (rl_status_read(g_state, b, sizeof b)) return 0;
    rl_status_parse(b, &s);
    return s.pid == pid && rl_status_writer_alive(&s);
}

int main(void)
{
    const char *dir = getenv("RL_RUN_DIR");
    if (!dir || !*dir) {
        fprintf(stderr, "screenrec: RL_RUN_DIR is not set; the console starts this program\n");
        return 2;
    }
    char lock[RLC_PATH_MAX];
    umask(022);
    signal(SIGPIPE, SIG_IGN);
    snprintf(lock, sizeof lock, "%s/%s", dir, RL_SCREENREC_LOCK);
    snprintf(g_state, sizeof g_state, "%s/%s", dir, RL_SCREENREC_STATE);
    snprintf(g_status, sizeof g_status, "%s/%s", dir, RL_HOME_STATUS);
    rlc_path(g_card, sizeof g_card, RL_SCREENREC_SDCARD);
    snprintf(g_dir, sizeof g_dir, "%.480s/%s", g_card, RL_SCREENREC_DIR);

    const int fd = open(lock, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) { LOG('E', "cannot open %s: %s", lock, strerror(errno)); return 1; }
    struct flock l = { .l_type = F_WRLCK, .l_whence = SEEK_SET };
    for (const int64_t until = rlc_mono_ms() + RL_SCREENREC_WAIT_MS; fcntl(fd, F_SETLK, &l);) {
        if (errno != EAGAIN && errno != EACCES) { LOG('E', "cannot lock %s: %s", lock, strerror(errno)); return 1; }
        const pid_t pid = holder(fd, l);
        if (pid > 1 && recording(pid)) {
            LOG('I', "switched off");
            return kill(pid, SIGTERM) && errno != ESRCH;
        }
        if (rlc_mono_ms() > until) { LOG('W', "the last recording is still being saved"); return 1; }
        rlc_sleep_ms(50);
    }
    struct sigaction a = { .sa_handler = on_signal };
    sigaction(SIGTERM, &a, NULL);
    sigaction(SIGINT, &a, NULL);
    unlink(g_state);                    /* left by a power cut */
    LOG('I', "switched on");
    fflush(NULL);
    _exit(run());                       /* DJI's binder threads outlive the service's connection */
}

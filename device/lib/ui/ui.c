/*
 * rl_ui platform part: the screen (NV12 frames on the video plane through
 * DJI's display HAL, the same path the PC Display bridge uses for decoded
 * video), the GUI-hide lease, the buttons, and screenshots. In popup mode the
 * frames go to core.display instead (a shared file the UI itself shows). Host builds
 * (-DRL_HOST) write frames to files and read keys from $RL_UI_KEYS.
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#ifndef RL_HOST
#include <sys/inotify.h>
#endif
#include <sys/stat.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#ifndef RL_HOST
#include <linux/input.h>
#endif

#include "rlc.h"
#include "ui_internal.h"

static volatile sig_atomic_t g_stop;
static void on_stop(int sig) { (void)sig; g_stop = 1; }

void ui_log(rl_ui *ui, char level, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    rlc_vlog(level, ui ? ui->app : "ui", fmt, ap);
    va_end(ap);
}

uint32_t *rl_ui_pixels(rl_ui *ui) { ui->direct = 1; return ui->px; }

int rl_ui_load_palette(rl_ui *ui) {
    char p[RLC_PATH_MAX];
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_UI_PALETTE);
    struct stat st;
    if (stat(p, &st) < 0) {
        ui->pal_warned = 0;
        if (!ui->pal_loaded && !ui->style_loaded) return 0;
        if (ui->pal_loaded) ui->palette = NULL;
        if (ui->style_loaded) ui->style = NULL;
        ui->pal_loaded = ui->style_loaded = 0;
        ui->pal_stamp = 0;
        return 1;
    }
    if (!S_ISREG(st.st_mode)) {
        if (!ui->pal_warned) {
            ui_log(ui, 'E', "palette path %s is not a regular file", p);
            ui->pal_warned = 1;
        }
        return 0;
    }
    long long stamp = (long long)st.st_ino * 1000003LL + (long long)st.st_size * 7919LL +
                      (long long)st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec;
    if (!stamp) stamp = 1;
    if (stamp == ui->pal_stamp) return 0;
    rl_style_file f = { .style = { 0 } };
    int fd = open(p, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return 0;
    struct stat fst;
    if (fstat(fd, &fst) < 0 || !S_ISREG(fst.st_mode)) {
        close(fd);
        if (!ui->pal_warned) {
            ui_log(ui, 'E', "palette path %s is not a regular file", p);
            ui->pal_warned = 1;
        }
        return 0;
    }
    ssize_t n = read(fd, &f, sizeof f);
    char extra;
    ssize_t more_r = n == (ssize_t)sizeof f ? read(fd, &extra, 1) : 0;
    close(fd);
    if (n < 0 || more_r < 0) return 0;
    ui->pal_stamp = stamp;
    int plain = n == (ssize_t)sizeof f.head && f.head.version == RL_PALETTE_VERSION;
    int styled = n == (ssize_t)sizeof f && f.head.version == RL_PALETTE_VERSION_STYLED;
    if (!(plain || styled) || more_r > 0 || f.head.magic != RL_PALETTE_MAGIC) {
        if (!ui->pal_warned) {
            ui_log(ui, 'E', "invalid palette file %s", p);
            ui->pal_warned = 1;
        }
        return 0;
    }
    ui->pal_warned = 0;
    /* A file without a style takes back only a style that came from a file: one that the
     * program set stays. */
    int same_style = styled ? ui->style_loaded && memcmp(&ui->style_buf, &f.style, sizeof f.style) == 0
                            : !ui->style_loaded;
    if (ui->pal_loaded && memcmp(&ui->pal_buf, &f.head.palette, sizeof f.head.palette) == 0 && same_style)
        return 0;
    ui->pal_buf = f.head.palette;
    ui->pal_loaded = 1;
    ui->palette = &ui->pal_buf;
    if (styled) {
        ui->style_buf = f.style;
        ui->style = &ui->style_buf;
    } else if (ui->style_loaded) ui->style = NULL;
    ui->style_loaded = styled;
    return 1;
}

/* ---- NV12 (BT.709, limited range), 2048-byte stride ---------------------- */

#define STRIDE 2048                     /* the video plane wants 256-aligned NV12 strides */
#define LUMA (STRIDE * RL_UI_H)
#define FRAME_BYTES (LUMA + LUMA / 2)

__attribute__((unused)) static void to_nv12(const uint32_t *px, uint8_t *out) {
    uint8_t *uv = out + LUMA;
    for (int y = 0; y < RL_UI_H; y += 2) {
        const uint32_t *r0 = px + (size_t)y * RL_UI_W, *r1 = r0 + RL_UI_W;
        uint8_t *y0 = out + (size_t)y * STRIDE, *y1 = y0 + STRIDE, *c = uv + (size_t)(y / 2) * STRIDE;
        for (int x = 0; x < RL_UI_W; x += 2) {
            int rs = 0, gs = 0, bs = 0;
            const uint32_t q[4] = { r0[x], r0[x + 1], r1[x], r1[x + 1] };
            uint8_t *dst[4] = { &y0[x], &y0[x + 1], &y1[x], &y1[x + 1] };
            for (int k = 0; k < 4; k++) {
                int r = (q[k] >> 16) & 255, g = (q[k] >> 8) & 255, b = q[k] & 255;
                *dst[k] = (uint8_t)(16 + ((47 * r + 157 * g + 16 * b + 128) >> 8));
                rs += r; gs += g; bs += b;
            }
            rs >>= 2; gs >>= 2; bs >>= 2;
            c[x] = (uint8_t)(128 + ((-26 * rs - 87 * gs + 112 * bs + 128) >> 8));
            c[x + 1] = (uint8_t)(128 + ((112 * rs - 102 * gs - 10 * bs + 128) >> 8));
        }
    }
}

/* ---- screenshots (rl dev snap) while the app is in front --------------------- */

static void answer_screencap(rl_ui *ui) {
    if (ui->popup) return;        /* the UI is in front and core.display answers */
    char req[RLC_PATH_MAX], out[RLC_PATH_MAX], buf[16] = "";
    rlc_join(req, sizeof req, RL_PATH_RUN, RL_FILE_SCREENCAP_REQ);
    if (access(req, F_OK) != 0) return;
    long n = rlc_read(req, buf, sizeof buf);
    unlink(req);
    int s = n > 0 ? atoi(buf) : 1;
    if (s != 2 && s != 4) s = 1;
    int w = RL_UI_W / s, h = RL_UI_H / s;
    uint32_t *o = malloc((size_t)w * h * 4);
    if (!o) return;
    for (int y = 0; y < h; y++)
        for (int x = 0; x < w; x++) {
            unsigned sum[4] = { 0, 0, 0, 0 };
            for (int dy = 0; dy < s; dy++)
                for (int dx = 0; dx < s; dx++) {
                    uint32_t p = ui->px[(size_t)(y * s + dy) * RL_UI_W + x * s + dx];
                    for (int c = 0; c < 4; c++) sum[c] += (p >> (8 * c)) & 255;
                }
            uint32_t v = 0;
            for (int c = 0; c < 4; c++) v |= (sum[c] / (unsigned)(s * s)) << (8 * c);
            o[(size_t)y * w + x] = v;
        }
    rlc_join(out, sizeof out, RL_PATH_RUN, RL_FILE_SCREENCAP);
    rlc_write_atomic(out, o, (size_t)w * h * 4, 0644);
    free(o);
}

/* ---- UI state for host tools (rl ui): line-based, rewritten only when it changes ---- */

#define ST_CAP 65536
#define ST_OUT_CAP (2 * ST_CAP + 512)     /* header (token, app, numbers) + view + modal */
#define ST_FIELD 240

/* whole records only: one that does not fit is dropped, never cut (the host parses lines) */
static void st_add(char *buf, size_t *n, size_t cap, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static void st_add(char *buf, size_t *n, size_t cap, const char *fmt, ...) {
    if (!buf || *n >= cap - 1) return;
    va_list ap;
    va_start(ap, fmt);
    int k = vsnprintf(buf + *n, cap - *n, fmt, ap);
    va_end(ap);
    if (k < 0 || *n + (size_t)k >= cap) buf[*n] = 0;
    else *n += (size_t)k;
}

/* one field: tabs and line breaks become spaces, cut on a character boundary */
static const char *st_field(char out[ST_FIELD + 1], const char *s) {
    size_t i = 0;
    for (; s && s[i] && i < ST_FIELD; i++) out[i] = s[i] == '\t' || s[i] == '\n' || s[i] == '\r' ? ' ' : s[i];
    if (s && s[i]) while (i && ((unsigned char)s[i] & 0xc0) == 0x80) i--;
    out[i] = 0;
    return out;
}

static int st_ready(rl_ui *ui) {
    if (ui->st_out) return 1;
    ui->st_view = malloc(ST_CAP);
    ui->st_modal = malloc(ST_CAP);
    ui->st_last = malloc(ST_OUT_CAP);
    ui->st_out = malloc(ST_OUT_CAP);
    if (!ui->st_view || !ui->st_modal || !ui->st_last || !ui->st_out) {
        free(ui->st_view); free(ui->st_modal); free(ui->st_last); free(ui->st_out);
        ui->st_view = ui->st_modal = ui->st_last = ui->st_out = NULL;
        return 0;
    }
    ui->st_view_n = ui->st_modal_n = ui->st_last_n = 0;
    return 1;
}

static const char *const ITEM_KIND[] = { "submenu", "toggle", "choice", "slider", "action", "header", "picker",
                                         "hero", "live", "row", "alert", "note", "filter", "bar", "log", "meter" };

void ui_state_pane(rl_ui *ui, const rl_ui_screen *s) {
    if (!st_ready(ui)) return;
    char a[ST_FIELD + 1], b[ST_FIELD + 1], c[ST_FIELD + 1], d[ST_FIELD + 1];
    char *o = ui->st_view;
    size_t *n = &ui->st_view_n;
    *n = 0;
    ui->st_modal_n = 0;
    st_add(o, n, ST_CAP, "view\tpane\nfocus\t%s\npage\t%d\ntab\t%d\n", s->focus ? "content" : "rail", s->dim_rail ? 1 : 0, s->tab);
    for (int i = 0; i < s->ntabs; i++)
        st_add(o, n, ST_CAP, "rail\t%d\t%s\t%s\n", i, st_field(a, s->tabs[i].label), st_field(b, s->tabs[i].value));
    st_add(o, n, ST_CAP, "title\t%s\nnote\t%s\t%d\nstatus\t%s\nhint\t%s\nsel\t%d\n", st_field(a, s->head.title),
           st_field(b, s->head.note), s->head.note_failed, st_field(c, s->head.status), st_field(d, s->hint),
           s->scroll ? -1 : s->sel);   /* a scrolling pane's sel counts the rows above, no selection */
    for (int i = 0; i < s->n; i++) {
        const rl_ui_item *it = &s->items[i];
        int k = it->kind >= 0 && it->kind < (int)(sizeof ITEM_KIND / sizeof ITEM_KIND[0]) ? it->kind : 0;
        char flags[4] = "", *f = flags;
        if (rl_ui_move(it, 1, 0, 0) == 0) *f++ = 's';
        if (it->danger) *f++ = 'd';
        *f = 0;
        st_add(o, n, ST_CAP, "item\t%d\t%s\t%s\t%s\t%s\t%s\t%s\n", i, ITEM_KIND[k], flags, st_field(a, it->label),
               st_field(b, it->value), st_field(c, it->detail), st_field(d, it->tag));
    }
}

void ui_state_message(rl_ui *ui, const char *title, const char *text) {
    if (!st_ready(ui)) return;
    char a[ST_FIELD + 1], b[ST_FIELD + 1];
    ui->st_view_n = ui->st_modal_n = 0;
    st_add(ui->st_view, &ui->st_view_n, ST_CAP, "view\tmessage\ntitle\t%s\ntext\t%s\n", st_field(a, title), st_field(b, text));
}

void ui_state_dropdown(rl_ui *ui, const char *title, const char *const *options, int n, int current, int sel) {
    if (!st_ready(ui)) return;
    char a[ST_FIELD + 1];
    ui->st_modal_n = 0;
    st_add(ui->st_modal, &ui->st_modal_n, ST_CAP, "modal\tdropdown\nmtitle\t%s\nmsel\t%d\nmcurrent\t%d\n", st_field(a, title), sel, current);
    for (int i = 0; i < n; i++) st_add(ui->st_modal, &ui->st_modal_n, ST_CAP, "option\t%d\t%s\n", i, st_field(a, options[i]));
}

void ui_state_dialog(rl_ui *ui, const char *title, const char *text, const char *ok, const char *alt, int danger, int focus) {
    if (!st_ready(ui)) return;
    char a[ST_FIELD + 1], b[ST_FIELD + 1];
    ui->st_modal_n = 0;
    st_add(ui->st_modal, &ui->st_modal_n, ST_CAP, "modal\tdialog\nmtitle\t%s\nmtext\t%s\nmsel\t%d\nmdanger\t%d\n",
           st_field(a, title), st_field(b, text), focus, danger);
    st_add(ui->st_modal, &ui->st_modal_n, ST_CAP, "option\t0\t%s\noption\t1\t%s\n", st_field(a, ok), st_field(b, alt ? alt : "Cancel"));
}

void ui_state_detail(rl_ui *ui, const char *title, const char *text, int first, int lines) {
    if (!st_ready(ui)) return;
    char a[ST_FIELD + 1], b[ST_FIELD + 1];
    ui->st_modal_n = 0;
    st_add(ui->st_modal, &ui->st_modal_n, ST_CAP, "modal\tdetail\nmtitle\t%s\nmtext\t%s\nmsel\t%d\nmlines\t%d\n",
           st_field(a, title), st_field(b, text), first, lines);
}

void ui_state_modal_end(rl_ui *ui) { ui->st_modal_n = 0; }

/* The host's token while its request is fresh, else "": without a host nothing is written. */
static const char *st_request(rl_ui *ui) {
    char p[RLC_PATH_MAX];
    struct stat st;
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_UI_STATE_REQ);
    if (stat(p, &st) != 0 || labs((long)(time(NULL) - st.st_mtime)) > RL_LIMIT_UI_STATE_REQ_S) {
        ui->st_token[0] = ui->st_written[0] = 0;
        ui->st_last_n = 0;                       /* the next request gets the state even if nothing changed */
        memset(&ui->st_req, 0, sizeof ui->st_req);
        return ui->st_token;
    }
    if (st.st_ino != ui->st_req.st_ino || st.st_size != ui->st_req.st_size ||
        st.st_mtim.tv_sec != ui->st_req.st_mtim.tv_sec || st.st_mtim.tv_nsec != ui->st_req.st_mtim.tv_nsec) {
        char b[sizeof ui->st_token];
        if (rlc_read(p, b, sizeof b) < 0) b[0] = 0;
        size_t k = strcspn(b, "\t\r\n");
        b[k] = 0;
        memcpy(ui->st_token, b, k + 1);
        ui->st_req = st;
    }
    return ui->st_token;
}

static void st_write(rl_ui *ui, int shown) {
    if (!ui->st_live) return;
    const char *token = st_request(ui);
    if (!*token || !st_ready(ui)) return;
    size_t n = 0;
    st_add(ui->st_out, &n, ST_OUT_CAP, "req\t%s\npid\t%d\napp\t%s\nopen\t%d\nkeys\t%u\ndropped\t%u\n", token, (int)getpid(), ui->app,
           shown, ui->st_keys, ui->st_dropped);
    if (shown) {
        memcpy(ui->st_out + n, ui->st_view, ui->st_view_n);
        n += ui->st_view_n;
        memcpy(ui->st_out + n, ui->st_modal, ui->st_modal_n);
        n += ui->st_modal_n;
    }
    if (n == ui->st_last_n && !memcmp(ui->st_out, ui->st_last, n)) return;
    char head[64], p[RLC_PATH_MAX], tmp[RLC_PATH_MAX + 16];
    int hn = snprintf(head, sizeof head, "rlui\t1\nseq\t%u\n", ++ui->st_seq);
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_UI_STATE);
    snprintf(tmp, sizeof tmp, "%s.%d", p, (int)getpid());
    /* no fsync: what is on screen now, worthless after a power cut */
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    int ok = write(fd, head, (size_t)hn) == hn && write(fd, ui->st_out, n) == (ssize_t)n;
    fchmod(fd, 0644);
    close(fd);
    if (!ok || rename(tmp, p) < 0) {             /* retried at the next call, the key wait's polls included */
        unlink(tmp);
        ui->st_written[0] = 0;
        return;
    }
    memcpy(ui->st_last, ui->st_out, n);
    ui->st_last_n = n;
    snprintf(ui->st_written, sizeof ui->st_written, "%s", token);
}

void ui_state_flush(rl_ui *ui) { st_write(ui, 1); }

/* while waiting for a key: a new request gets the state at once, not at the next key */
void ui_state_poll(rl_ui *ui) {
    if (!ui->st_live) return;
    const char *token = st_request(ui);
    if (*token && strcmp(token, ui->st_written)) st_write(ui, 1);
}

/* An app's lock file, which core.display checks every round and removes when nobody holds it. That
 * can fall between our open and our lock: the lock counts only while the path still names the locked
 * file. Its check also takes the lock for a moment, so one refusal does not mean another app. */
static int lock_file(const char *path) {
    for (int tries = 0; tries < 20; tries++) {
        if (tries) usleep(2000);
        int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
        if (fd < 0) return -1;
        struct stat locked, named;
        if (flock(fd, LOCK_EX | LOCK_NB) == 0 && fstat(fd, &locked) == 0 && stat(path, &named) == 0 &&
            locked.st_dev == named.st_dev && locked.st_ino == named.st_ino) return fd;
        close(fd);
    }
    return -1;
}

/* ---- core.display's socket ------------------------------------------------ */

/* One datagram to core.display's worker: a button sound, or 'f' (popup frame). 1 sent, else 0 with errno. */
static int display_send(rl_ui *ui, unsigned char what) {
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    char path[RLC_PATH_MAX];
    rlc_join(path, sizeof path, RL_PATH_RUN, RL_FILE_UI_SOUND_SOCKET);
    if (strlen(path) >= sizeof a.sun_path) { errno = ENAMETOOLONG; return 0; }
    strcpy(a.sun_path, path);
    if (ui->sound_fd < 0) {
        ui->sound_fd = socket(AF_UNIX, SOCK_DGRAM, 0);
        if (ui->sound_fd >= 0 &&
            (fcntl(ui->sound_fd, F_SETFD, FD_CLOEXEC) < 0 ||
#ifdef RL_HOST   /* scripted keys come faster than the reader empties the queue (10 on Linux) */
             setsockopt(ui->sound_fd, SOL_SOCKET, SO_SNDTIMEO, &(struct timeval){ .tv_sec = 1 }, sizeof(struct timeval)) < 0)) {
#else
             fcntl(ui->sound_fd, F_SETFL, O_NONBLOCK) < 0)) {
#endif
            int e = errno;
            close(ui->sound_fd);
            ui->sound_fd = -1;
            errno = e;
        }
    }
    return ui->sound_fd >= 0 && sendto(ui->sound_fd, &what, 1, 0, (struct sockaddr *)&a, sizeof a) == 1;
}

/* ---- popup mode: frames for core.display ---------------------------------- */

#ifndef __linux__   /* the mods' host tests on macOS */
#define fallocate(fd, mode, off, len) ftruncate(fd, (off) + (len))
#endif

/* The frame file: in RAM behind a link at the path core.display reads, since on /data a write can
 * wait for the flash (330 ms seen). Room is reserved, as a full tmpfs is a SIGBUS at the first write
 * otherwise; without room it is on /data. The lock tells core.display that the file is in use: it
 * empties the one a crashed app left. -1: neither. */
static int popup_file(const char *p, off_t len) {
    char ram[RLC_PATH_MAX];
    rlc_join(ram, sizeof ram, RL_PATH_RAM_TMP, RL_FILE_POPUP_FRAME);
    unlink(p);
    unlink(ram);
    int fd = open(ram, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (fd >= 0) {
        if (flock(fd, LOCK_SH) == 0 && fallocate(fd, 0, 0, len) == 0 && symlink(ram, p) == 0) return fd;
        close(fd);
        unlink(ram);
    }
    fd = open(p, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (fd >= 0 && ftruncate(fd, len) < 0) { close(fd); fd = -1; }
    return fd;
}

static int popup_open(rl_ui *ui) {
    char p[RLC_PATH_MAX], l[RLC_PATH_MAX];
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_POPUP);
    rlc_join(l, sizeof l, RL_PATH_RUN, RL_FILE_POPUP_LOCK);
    ui->popup_lock = lock_file(l);
    if (ui->popup_lock < 0) {
        ui_log(ui, 'W', "popup: another app has one open");
        return -2;
    }
    ui->popup_len = sizeof(rl_popup_hdr) + (size_t)ui->pop_w * ui->pop_h * 4;
    /* A crashed holder can leave both its mapping and its acknowledgement behind. */
    char ack[RLC_PATH_MAX];
    rlc_join(ack, sizeof ack, RL_PATH_RUN, RL_FILE_POPUP ".shown");
    unlink(ack);
    ui->popup_fd = popup_file(p, (off_t)ui->popup_len);
    if (ui->popup_fd < 0) return -1;
    void *m = mmap(NULL, ui->popup_len, PROT_READ | PROT_WRITE, MAP_SHARED, ui->popup_fd, 0);
    if (m == MAP_FAILED) return -1;
    ui->popup_map = m;
    *ui->popup_map = (rl_popup_hdr){ .magic = RL_POPUP_MAGIC, .x = ui->pop_x, .y = ui->pop_y, .w = ui->pop_w, .h = ui->pop_h };
    ui->popup = 1;
    (void)display_send(ui, 'f');   /* core.display prepares the slide while the app draws */
    return 0;
}

static void popup_close(rl_ui *ui) {
    if (ui->popup_map) munmap(ui->popup_map, ui->popup_len);
    ui->popup_map = NULL;
    if (ui->popup_fd >= 0) {
        char p[RLC_PATH_MAX];
        rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_POPUP);
        unlink(p);
        rlc_join(p, sizeof p, RL_PATH_RAM_TMP, RL_FILE_POPUP_FRAME);
        unlink(p);
        close(ui->popup_fd);
    }
    if (ui->popup_lock >= 0) {
        close(ui->popup_lock);
        (void)display_send(ui, 'f');   /* the card goes now */
    }
    ui->popup_fd = ui->popup_lock = -1;
    ui->popup = 0;
}

/* the card's changed pixels, premultiplied (the UI's bitmaps are), published with the changed
 * area so core.display copies and redraws only that (rl_popup.h) */
static int popup_present(rl_ui *ui) {
    rl_popup_hdr *h = ui->popup_map;
    rl_popup_rect a[UI_DAMAGE] = { { 0, 0, h->w, h->h } };
    int n = 1;
    if (h->seq && !ui->direct)
        for (n = 0; n < ui->ndamage; n++)
            a[n] = (rl_popup_rect){ ui->damage[n].x0 - h->x, ui->damage[n].y0 - h->y, ui->damage[n].x1 - h->x, ui->damage[n].y1 - h->y };
    ui->ndamage = 0;
    if (!rl_popup_write_areas(h, ui->px + (size_t)h->y * RL_UI_W + h->x, RL_UI_W, 0, a, n)) return 0;
    (void)display_send(ui, 'f');   /* not taken: core.display looks every 20 ms anyway */
    if (!ui->pushed++) ui_log(ui, 'I', "first popup frame");
    return 0;
}

/* core.display's answer: it showed the first frame */
__attribute__((unused)) static int popup_shown(void) {
    char p[RLC_PATH_MAX];
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_POPUP ".shown");
    return access(p, F_OK) == 0;
}

enum { UI_KEY_BACK_HELD = RL_UI_CLICK + 1 };

/* ---- the pointer ---------------------------------------------------------- */

/* the screen's targets changed under the pointer: resting, it chooses nothing, and whatever it
 * reaches next counts as new */
void ui_pointer_anchor(rl_ui *ui) {
    ui->anchored = 1;
    ui->anchor_x = ui->ptr_x;
    ui->anchor_y = ui->ptr_y;
    ui->hover = (rl_ui_target){ 0 };
}

/* x, y: where the pointer is, or for a click where the trigger was pressed */
static int pointer_event(rl_ui *ui, int x, int y, int click) {
    ui->ptr_x = x;
    ui->ptr_y = y;
    if (!ui->pointer) return click ? RL_UI_OK : RL_UI_NONE;
    /* aimed off the screen: not a click on what is behind the card */
    if (click && (x < 0 || y < 0 || x >= RL_UI_W || y >= RL_UI_H)) return RL_UI_NONE;
    if (!click && ui->anchored &&
        llabs((long long)x - ui->anchor_x) < UI_HOVER_SLACK && llabs((long long)y - ui->anchor_y) < UI_HOVER_SLACK)
        return RL_UI_NONE;
    ui->anchored = 0;
    rl_ui_target t = ui_hit_at(ui, x, y);
    int same = t.zone == ui->hover.zone && t.index == ui->hover.index;
    int left_tab = ui->hover.zone == RL_UI_TAB;      /* its highlight goes */
    /* a click may open another screen: its target at the same zone and index is a new one */
    ui->hover = click ? (rl_ui_target){ 0 } : t;
    if (!click && (same || (t.zone != RL_UI_TAB && t.zone != RL_UI_ITEM && !left_tab))) return RL_UI_NONE;
    ui->hit = t;
    ui->pointing = 1;
    /* a list the click opens goes under the clicked row, which may not be the drawn selection */
    if (click && t.zone == RL_UI_ITEM) ui_row_box(ui, t.index);
    return click ? RL_UI_CLICK : RL_UI_POINT;
}

/* a button moved the selection: the resting hand must not take it back */
static void pointer_rest(rl_ui *ui) {
    ui->pointing = 0;
    ui_pointer_anchor(ui);
    ui_touch_cancel(ui);
}

void rl_ui_pointer(rl_ui *ui, int on) { ui->pointer = on; }
rl_ui_target rl_ui_hit(const rl_ui *ui) { return ui->hit; }

#ifndef RL_HOST
/* ---- device: DJI display HAL ------------------------------------------- */

typedef struct { const char *name; void *attach, *detach, *rsv; } hal_dev_t;
typedef int (*pop_cb_t)(void *inst, int8_t plane, void *fb, void *user);

static struct {
    int (*initialize)(hal_dev_t *tbl);
    int (*device_open)(const char *name, void *cfg, void **h);
    int (*device_start)(void *h, void *cfg);
    int (*mem_alloc)(void *ion, void **mem, uint32_t size, uint32_t align, uint32_t a5, uint32_t a6);
    int (*mem_map)(void *mem, void **va);
    int (*display_open)(void *dev, void **disp, uint8_t vop);
    int (*aquire_plane)(void *disp, uint8_t mode, int8_t *plane);
    int (*release_plane)(void *disp, int8_t plane);
    int (*register_frame_cycle_callback)(void *disp, int8_t plane, pop_cb_t cb, void *user);
    int (*push_frame)(void *disp, int8_t plane, void *fb);
    int (*blending_set)(void *disp, int8_t plane, void *cfg);
} H;
static hal_dev_t g_devs[3];

/* frame descriptor (duss_frame_buffer) fields, as the decoder fills them */
#define FRM_DESC_SZ 0x330
#define FRM_MEM 0x20
#define U32(p, o) (*(uint32_t *)((uint8_t *)(p) + (o)))
#define PTR(p, o) (*(void **)((uint8_t *)(p) + (o)))

typedef struct __attribute__((packed)) {
    uint8_t enable, glb_alpha_en, pre_blend, _pad0;
    uint32_t glb_alpha_val;
    uint8_t alg, order, _pad1[2];
    uint32_t pos;
    int32_t hoffset, voffset;
} disp_blend_t;

static int hal_load(void) {
    static int done;
    if (done) return done > 0 ? 0 : -1;
    done = -1;
    void *h = dlopen("libduml_hal.so", RTLD_NOW | RTLD_GLOBAL);
    if (!h) return -1;
#define L(f, n) do { *(void **)&H.f = dlsym(h, n); if (!H.f) return -1; } while (0)
    L(initialize, "duss_hal_initialize");
    L(device_open, "duss_hal_device_open");
    L(device_start, "duss_hal_device_start");
    L(mem_alloc, "duss_hal_mem_alloc");
    L(mem_map, "duss_hal_mem_map");
    L(display_open, "duss_hal_display_open");
    L(aquire_plane, "duss_hal_display_aquire_plane");
    L(release_plane, "duss_hal_display_release_plane");
    L(register_frame_cycle_callback, "duss_hal_display_register_frame_cycle_callback");
    L(push_frame, "duss_hal_display_push_frame");
    L(blending_set, "duss_hal_display_plane_blending_set");
#undef L
    void *ai = dlsym(h, "duss_hal_attach_ion_mem"), *di = dlsym(h, "duss_hal_detach_ion_mem");
    void *ad = dlsym(h, "duss_hal_attach_disp"), *dd = dlsym(h, "duss_hal_detach_disp");
    if (!ai || !di || !ad || !dd) return -1;
    g_devs[0] = (hal_dev_t){ "/dev/ion0", ai, di, NULL };
    g_devs[1] = (hal_dev_t){ "/dev/dji_display", ad, dd, NULL };
    g_devs[2] = (hal_dev_t){ NULL, NULL, NULL, NULL };
    if (H.initialize(g_devs) != 0) return -1;
    done = 1;
    return 0;
}

static int on_pop(void *inst, int8_t plane, void *fb, void *user) {
    (void)inst; (void)plane;
    rl_ui *ui = user;
    pthread_mutex_lock(&ui->mu);
    for (int i = 0; i < UI_FRAMES; i++) if (ui->desc[i] == fb) ui->busy[i] = 0;
    pthread_mutex_unlock(&ui->mu);
    return 0;
}

static int screen_open(rl_ui *ui) {
    if (hal_load() < 0) { ui_log(ui, 'E', "display HAL not available"); return -1; }
    uint32_t zero = 0;
    if (H.device_open("/dev/ion0", &zero, &ui->ion) != 0 || H.device_start(ui->ion, &zero) != 0) {
        ui_log(ui, 'E', "ion0 unavailable");
        return -1;
    }
    for (int i = 0; i < UI_FRAMES; i++) {
        void *d = calloc(1, FRM_DESC_SZ);
        if (!d || H.mem_alloc(ui->ion, (void **)((uint8_t *)d + FRM_MEM), FRAME_BYTES, 0x80, 0, 0) != 0) {
            ui_log(ui, 'E', "frame %d: no memory", i);
            return -1;
        }
        void *va = NULL;
        H.mem_map(PTR(d, FRM_MEM), &va);
        if (!va) { ui_log(ui, 'E', "frame %d: map failed", i); return -1; }
        U32(d, 0x28) = 2;                       /* NV12 */
        U32(d, 0x38) = RL_UI_W;
        U32(d, 0x3c) = RL_UI_H;
        U32(d, 0x40) = STRIDE;
        U32(d, 0x4c) = RL_UI_H;                 /* luma height */
        U32(d, 0x50) = LUMA;                    /* luma bytes */
        U32(d, 0x5c) = STRIDE;                  /* chroma stride */
        U32(d, 0x60) = LUMA;                    /* chroma offset */
        U32(d, 0x68) = RL_UI_H / 2;             /* chroma height */
        U32(d, 0x6c) = LUMA / 2;                /* chroma bytes */
        U32(d, 0xb0) = 2;                       /* planes */
        ui->desc[i] = d;
        ui->va[i] = va;
    }
    if (H.device_open("/dev/dji_display", &zero, &ui->dev) != 0 || H.display_open(ui->dev, &ui->disp, 0) != 0) {
        ui_log(ui, 'E', "display unavailable");
        return -1;
    }
    ui->plane = 4;                               /* VIDEO0 */
    if (H.aquire_plane(ui->disp, 6, &ui->plane) != 0) {
        ui_log(ui, 'E', "video plane busy (another app or live view?)");
        ui->disp = NULL;   /* no display_close: see screen_close */
        return -1;
    }
    /* without blending the plane stays "enabled, no input frame" and drops every frame */
    disp_blend_t b = { .enable = 1, .glb_alpha_en = 1, .glb_alpha_val = 255 };
    if (H.blending_set(ui->disp, ui->plane, &b) != 0) ui_log(ui, 'W', "blending_set failed");
    if (H.register_frame_cycle_callback(ui->disp, ui->plane, on_pop, ui) != 0) ui_log(ui, 'W', "no frame-cycle callback");
    return 0;
}

static void screen_close(rl_ui *ui) {
    if (ui->disp) {
        H.release_plane(ui->disp, ui->plane);
        /* no duss_hal_display_close: it dereferences NULL inside the HAL when the
         * HAL was initialised by this process (fw 01.00.1600); the process ends
         * right after and the kernel closes the display with its descriptors. */
        ui->disp = NULL;
        /* Frame memory and descriptors are not freed: duss_hal_mem_free after the
         * display was closed crashes inside the HAL (seen on fw 01.00.1600), and the
         * driver may still reference them. The process exits right after; the
         * kernel releases the buffers with its file descriptors. */
    }
}

int rl_ui_present(rl_ui *ui) {
    if (ui->canvas) return -1;
    ui_state_flush(ui);
    if (ui->popup) return popup_present(ui);
    if (!ui->disp) return -1;
    to_nv12(ui->px, ui->nv12);
    int slot = -1;
    for (int t = 0; t < 50 && slot < 0; t++) {   /* the display returns a frame once the next one shows */
        pthread_mutex_lock(&ui->mu);
        for (int i = 0; i < UI_FRAMES; i++) if (!ui->busy[i]) { slot = i; break; }
        if (slot >= 0) ui->busy[slot] = 1;
        pthread_mutex_unlock(&ui->mu);
        if (slot < 0) usleep(10000);
    }
    if (slot < 0) { ui_log(ui, 'W', "no free frame"); return -1; }
    memcpy(ui->va[slot], ui->nv12, FRAME_BYTES);
    if (H.push_frame(ui->disp, ui->plane, ui->desc[slot]) != 0) {
        pthread_mutex_lock(&ui->mu);
        ui->busy[slot] = 0;
        pthread_mutex_unlock(&ui->mu);
        ui_log(ui, 'W', "push_frame failed");
        return -1;
    }
    if (!ui->pushed++) ui_log(ui, 'I', "first frame on the video plane");
    return 0;
}

/* ---- device: GUI-hide lease (core.display) ----------------------------- */

static int lease_take(rl_ui *ui) {
    char p[RLC_PATH_MAX], ack[RLC_PATH_MAX];
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_GUI_HIDE);
    rlc_join(ack, sizeof ack, RL_PATH_RUN, RL_FILE_GUI_HIDDEN);
    int fd = lock_file(p);
    if (fd < 0) {
        ui_log(ui, 'E', "GUI-hide lease unavailable (another app in front?)");
        return -1;
    }
    char b[16];
    int n = snprintf(b, sizeof b, "%d\n", (int)getpid());
    if (ftruncate(fd, 0) == 0) (void)!pwrite(fd, b, (size_t)n, 0);
    for (int i = 0; i < 100; i++) {              /* core.display checks every 20 ms */
        if (access(ack, F_OK) == 0) { ui->lease_fd = fd; return 0; }
        usleep(20000);
    }
    ui_log(ui, 'E', "the GUI did not hide (is a session with core.display running?)");
    unlink(p);
    close(fd);
    return -1;
}

static void lease_give(rl_ui *ui) {
    if (ui->lease_fd < 0) return;
    char p[RLC_PATH_MAX], ack[RLC_PATH_MAX];
    rlc_join(p, sizeof p, RL_PATH_RUN, RL_FILE_GUI_HIDE);
    rlc_join(ack, sizeof ack, RL_PATH_RUN, RL_FILE_GUI_HIDDEN);
    unlink(p);
    close(ui->lease_fd);
    ui->lease_fd = -1;
    for (int i = 0; i < 25 && access(ack, F_OK) == 0; i++) usleep(20000);
}

/* ---- device: RC Motion 3 ------------------------------------------------- */

/* DJI's uinput devices, found by name; dji_glasses creates them anew when it restarts. The other
 * two exist without a controller, so nothing is taken until the wheel's is there. */
static void motion_scan(rl_ui *ui) {
    static const char *const names[UI_MOTION_DEVS] = { RL_MOTION_TOUCH_DEV, RL_MOTION_BACK_DEV, RL_MOTION_WHEEL_DEV };
    int found[UI_MOTION_DEVS] = { -1, -1, -1 };
    for (int n = 0; n < 32; n++) {
        char p[64], name[80] = "";
        snprintf(p, sizeof p, "%s/event%d", RL_PATH_INPUT_DIR, n);
        int fd = open(p, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
        if (fd < 0) continue;
        int i = UI_MOTION_DEVS;
        if (ioctl(fd, EVIOCGNAME(sizeof name - 1), name) >= 0)
            for (i = 0; i < UI_MOTION_DEVS; i++)
                if (ui->motion_fd[i] < 0 && found[i] < 0 && !strcmp(name, names[i])) break;
        if (i == UI_MOTION_DEVS) close(fd);
        else found[i] = fd;
    }
    int present = ui->motion_fd[UI_MOTION_WHEEL] >= 0 || found[UI_MOTION_WHEEL] >= 0;
    for (int i = 0; i < UI_MOTION_DEVS; i++) {
        if (found[i] < 0) continue;
        if (!present) { close(found[i]); continue; }
        /* the hidden UI must not act on it; refused under enforcing */
        if (ioctl(found[i], EVIOCGRAB, 1) < 0 && !ui->grab_warned++) ui_log(ui, 'W', "no grab on %s: %s", names[i], strerror(errno));
        ui->motion_fd[i] = found[i];
        if (i == UI_MOTION_TOUCH) tgm_reset(&ui->touch);
    }
}

static void motion_drop(rl_ui *ui, int i) {
    if (ui->motion_fd[i] < 0) return;
    close(ui->motion_fd[i]);
    ui->motion_fd[i] = -1;
    if (i == UI_MOTION_BACK) ui->back_down_ms[1] = 0;   /* its release will not arrive */
}

static void motion_open(rl_ui *ui) {
    if (ui->motion_watch < 0) {
        ui->motion_watch = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
        /* IN_ATTRIB: a new node may only become readable after its creation */
        if (ui->motion_watch < 0 || inotify_add_watch(ui->motion_watch, RL_PATH_INPUT_DIR, IN_CREATE | IN_ATTRIB) < 0)
            ui_log(ui, 'W', "a controller connecting later is not seen: %s", strerror(errno));
    }
    motion_scan(ui);
}

static void motion_close(rl_ui *ui) {
    for (int i = 0; i < UI_MOTION_DEVS; i++) motion_drop(ui, i);
    if (ui->motion_watch >= 0) close(ui->motion_watch);
    ui->motion_watch = -1;
}

void ui_touch_cancel(rl_ui *ui) {
    struct input_event ev;
    if (ui->motion_fd[UI_MOTION_TOUCH] >= 0)
        while (read(ui->motion_fd[UI_MOTION_TOUCH], &ev, sizeof ev) == (ssize_t)sizeof ev) tgm_feed(&ui->touch, &ev);
    tgm_cancel(&ui->touch);
}

void rl_ui_motion(rl_ui *ui, int on) {
    if (ui->canvas) return;
    ui->motion = on;
    if (on) motion_open(ui);
    else motion_close(ui);
}

/* ---- device: buttons ----------------------------------------------------- */

static const struct { const char *dev; int code; int key; } KEYMAP[] = {
    { RL_KEY_UP_DEV, RL_KEY_UP_CODE, RL_UI_UP },       { RL_KEY_DOWN_DEV, RL_KEY_DOWN_CODE, RL_UI_DOWN },
    { RL_KEY_LEFT_DEV, RL_KEY_LEFT_CODE, RL_UI_LEFT }, { RL_KEY_RIGHT_DEV, RL_KEY_RIGHT_CODE, RL_UI_RIGHT },
    { RL_KEY_OK_DEV, RL_KEY_OK_CODE, RL_UI_OK },       { RL_KEY_BACK_DEV, RL_KEY_BACK_CODE, RL_UI_BACK },
};

static int keys_open(rl_ui *ui) {
    const char *devs[2] = { RL_KEY_BACK_DEV, RL_KEY_UP_DEV };
    for (int i = 0; i < 2; i++) {
        char p[64];
        snprintf(p, sizeof p, "%s/%s", RL_PATH_INPUT_DIR, devs[i]);
        ui->key_fd[i] = open(p, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
        if (ui->key_fd[i] < 0) { ui_log(ui, 'E', "cannot open %s: %s", p, strerror(errno)); return -1; }
        /* exclusive where the policy allows it (permissive, as sessions are); under
         * enforcing the grab is refused and core.display keeps the keys from the hidden UI */
        if (ioctl(ui->key_fd[i], EVIOCGRAB, 1) < 0) ui_log(ui, 'I', "no grab on %s (%s): core.display filters the UI's keys", p, strerror(errno));
    }
    if (ui->motion) motion_open(ui);
    return 0;
}

static void *key_close(void *fd) { close(*(int *)fd); return NULL; }

/* A grabbed device's keys go to everyone again as soon as its close starts, but the close takes the kernel
 * ~0.2 s: both at once, or a press just after the popup went is lost while the other one closes. */
static void keys_close(rl_ui *ui) {
    pthread_t t;
    int aside = ui->key_fd[0] >= 0 && pthread_create(&t, NULL, key_close, &ui->key_fd[0]) == 0;
    for (int i = aside; i < 2; i++) if (ui->key_fd[i] >= 0) close(ui->key_fd[i]);
    if (aside) pthread_join(t, NULL);
    ui->key_fd[0] = ui->key_fd[1] = -1;
    motion_close(ui);
}

/* src: 0 the goggles' button, 1 the controller's; each holds on its own */
static int back_key(rl_ui *ui, int src, int value) {
    if (value == 1) ui->back_down_ms[src] = rlc_mono_ms();
    else if (value == 0 && ui->back_down_ms[src]) { ui->back_down_ms[src] = 0; return RL_UI_BACK; }
    return RL_UI_NONE;
}

static int motion_key(rl_ui *ui, int dev, const struct input_event *ev) {
    if (ev->type != EV_KEY) return RL_UI_NONE;
    if (dev == UI_MOTION_BACK) return ev->code == RL_MOTION_BACK_CODE ? back_key(ui, 1, ev->value) : RL_UI_NONE;
    if (ev->value == 1) {
        if (ev->code == RL_MOTION_CLICK_CODE) return RL_UI_OK;
        if (ev->code == RL_MOTION_CW_CODE) return RL_UI_DOWN;
        if (ev->code == RL_MOTION_CCW_CODE) return RL_UI_UP;
    }
    if (ev->value == 0) return RL_UI_NONE;
    if (ev->code == RL_MOTION_UP_CODE) return RL_UI_UP;
    if (ev->code == RL_MOTION_DOWN_CODE) return RL_UI_DOWN;
    if (ev->code == RL_MOTION_LEFT_CODE) return RL_UI_LEFT;
    if (ev->code == RL_MOTION_RIGHT_CODE) return RL_UI_RIGHT;
    return RL_UI_NONE;
}

/* the press that opened us */
static int just_opened(rl_ui *ui) {
    if (rlc_mono_ms() - ui->opened_ms >= 400) return 0;
    ui->st_dropped++;
    ui_state_flush(ui);
    return 1;
}

static int motion_read(rl_ui *ui, int dev) {
    struct input_event ev;
    int moved = 0;
    while (read(ui->motion_fd[dev], &ev, sizeof ev) == (ssize_t)sizeof ev) {
        if (dev == UI_MOTION_TOUCH) {
            int r = tgm_feed(&ui->touch, &ev);
            moved |= r & TGM_MOVE;
            if (!(r & TGM_CLICK) || just_opened(ui)) continue;
            int k = pointer_event(ui, ui->touch.press_x, ui->touch.press_y, 1);
            if (k != RL_UI_NONE) return k;
        } else {
            if (ev.type != EV_KEY || just_opened(ui)) continue;
            int k = motion_key(ui, dev, &ev);
            if (k != RL_UI_NONE) return k;
        }
    }
    /* once per batch: the pointer reports 200 times a second, a redraw takes longer */
    return moved ? pointer_event(ui, ui->touch.x, ui->touch.y, 0) : RL_UI_NONE;
}

static int key_next(rl_ui *ui, int timeout_ms) {
    int64_t end = timeout_ms < 0 ? -1 : rlc_mono_ms() + timeout_ms;
    const char *devs[2] = { RL_KEY_BACK_DEV, RL_KEY_UP_DEV };
    while (!g_stop) {
        int64_t now = rlc_mono_ms();
        if (now - ui->served_ms >= 50) {         /* not at the pointer's rate */
            answer_screencap(ui);
            ui_state_poll(ui);
            ui->served_ms = now;
        }
        for (int i = 0; i < 2; i++)
            if (ui->back_down_ms[i] && now - ui->back_down_ms[i] >= 1500) {
                ui->back_down_ms[0] = ui->back_down_ms[1] = 0;
                return UI_KEY_BACK_HELD;
            }
        if (end >= 0 && now >= end) return RL_UI_NONE;
        struct pollfd pf[3 + UI_MOTION_DEVS] = { { ui->key_fd[0], POLLIN, 0 }, { ui->key_fd[1], POLLIN, 0 },
                                                 { ui->motion_watch, POLLIN, 0 } };
        for (int i = 0; i < UI_MOTION_DEVS; i++) pf[3 + i] = (struct pollfd){ ui->motion_fd[i], POLLIN, 0 };
        int wait = end >= 0 && end - now < 100 ? (int)(end - now) : 100;
        int r = poll(pf, 3 + UI_MOTION_DEVS, wait);
        if (r < 0 && errno != EINTR) return RL_UI_EXIT;
        if (r <= 0) continue;
        for (int i = 0; i < 2; i++) {
            if (pf[i].revents & (POLLERR | POLLHUP | POLLNVAL)) return RL_UI_EXIT;
            if (!(pf[i].revents & POLLIN)) continue;
            struct input_event ev;
            while (read(ui->key_fd[i], &ev, sizeof ev) == (ssize_t)sizeof ev) {
                if (ev.type != EV_KEY || just_opened(ui)) continue;
                for (size_t k = 0; k < sizeof KEYMAP / sizeof KEYMAP[0]; k++) {
                    if (strcmp(KEYMAP[k].dev, devs[i]) || KEYMAP[k].code != ev.code) continue;
                    if (KEYMAP[k].key == RL_UI_BACK) {
                        if (back_key(ui, 0, ev.value)) return RL_UI_BACK;
                    } else if (ev.value == 1 || (ev.value == 2 && KEYMAP[k].key != RL_UI_OK)) {
                        return KEYMAP[k].key;
                    }
                }
            }
        }
        int rescan = 0;
        for (int i = 0; i < UI_MOTION_DEVS; i++) {
            if (pf[3 + i].revents & (POLLERR | POLLHUP | POLLNVAL)) {   /* dji_glasses restarted */
                motion_drop(ui, i);
                if (i == UI_MOTION_WHEEL) {      /* no controller: let the others go */
                    motion_drop(ui, UI_MOTION_TOUCH);
                    motion_drop(ui, UI_MOTION_BACK);
                }
                rescan = 1;
            } else if (pf[3 + i].revents & POLLIN) {
                int k = motion_read(ui, i);
                if (k != RL_UI_NONE) return k;
            }
        }
        if (pf[2].revents & POLLIN) {
            char buf[512];
            while (read(ui->motion_watch, buf, sizeof buf) > 0) {}
            rescan = 1;
        }
        if (rescan) motion_scan(ui);
    }
    return RL_UI_EXIT;
}

#else
/* ---- host builds: frames to files, keys from $RL_UI_KEYS ------------------ */

static int screen_open(rl_ui *ui) { (void)ui; return 0; }
static void screen_close(rl_ui *ui) { (void)ui; }
static int lease_take(rl_ui *ui) { ui->lease_fd = -1; return 0; }
static void lease_give(rl_ui *ui) { (void)ui; }
static int keys_open(rl_ui *ui) { (void)ui; return 0; }
static void keys_close(rl_ui *ui) { (void)ui; }
void rl_ui_motion(rl_ui *ui, int on) { (void)ui; (void)on; }
void ui_touch_cancel(rl_ui *ui) { (void)ui; }

/* a key's name, or the pointer: POINT@x:y and CLICK@x:y */
static int token_key(rl_ui *ui, const char *tok) {
    static const char *names[] = { "", "UP", "DOWN", "LEFT", "RIGHT", "OK", "BACK", "EXIT" };
    int x, y;
    if (sscanf(tok, "POINT@%d:%d", &x, &y) == 2) return pointer_event(ui, x, y, 0);
    if (sscanf(tok, "CLICK@%d:%d", &x, &y) == 2) return pointer_event(ui, x, y, 1);
    for (int i = 1; i < 8; i++) if (!strcmp(tok, names[i])) return i == RL_UI_EXIT ? UI_KEY_BACK_HELD : i;
    return RL_UI_NONE;
}

int rl_ui_present(rl_ui *ui) {
    if (ui->canvas) return -1;
    ui_state_flush(ui);
    if (ui->popup) popup_present(ui);
    const char *pat = getenv("RL_UI_DUMP");      /* e.g. /tmp/x/frame-%03d.ppm */
    ui->pushed++;
    if (!pat) return 0;
    char p[512];
    snprintf(p, sizeof p, pat, ui->dump_n++);
    FILE *f = fopen(p, "wb");
    if (!f) return -1;
    fprintf(f, "P6\n%d %d\n255\n", RL_UI_W, RL_UI_H);
    for (size_t i = 0; i < (size_t)RL_UI_W * RL_UI_H; i++) {
        uint8_t rgb[3] = { (uint8_t)(ui->px[i] >> 16), (uint8_t)(ui->px[i] >> 8), (uint8_t)ui->px[i] };
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
    return 0;
}

/* TIMEOUT in $RL_UI_KEYS is a wait that ran out: RL_UI_NONE when the app waits with a timeout,
 * skipped when it waits forever (such a wait never runs out). */
static int key_next(rl_ui *ui, int timeout_ms) {
    static char *keys, *pos;
    answer_screencap(ui);
    if (!keys) { const char *k = getenv("RL_UI_KEYS"); keys = strdup(k ? k : ""); pos = keys; }
    if (!strcmp(keys, "-")) {   /* one key per line on stdin, as they come (host tests of rl ui) */
        static char line[32];
        static size_t len;
        int64_t end = timeout_ms < 0 ? -1 : rlc_mono_ms() + timeout_ms;
        while (!g_stop) {
            ui_state_poll(ui);
            int wait = end < 0 ? 100 : (int)(end - rlc_mono_ms());
            if (end >= 0 && wait <= 0) return RL_UI_NONE;
            struct pollfd pf = { 0, POLLIN, 0 };
            if (poll(&pf, 1, wait > 100 ? 100 : wait) <= 0) continue;
            char ch;
            if (read(0, &ch, 1) != 1) return RL_UI_EXIT;
            if (ch != '\n') { if (len < sizeof line - 1) line[len++] = ch; continue; }
            line[len] = 0;
            len = 0;
            int k = token_key(ui, line);
            if (k != RL_UI_NONE) return k;
        }
        return RL_UI_EXIT;
    }
    while (!g_stop && pos && *pos) {
        char *tok = pos;
        pos = strchr(pos, ',');
        if (pos) *pos++ = 0;
        if (!strcmp(tok, "TIMEOUT") && timeout_ms >= 0) return RL_UI_NONE;
        int k = token_key(ui, tok);
        if (k != RL_UI_NONE) return k;
    }
    return RL_UI_EXIT;
}
#endif

/* keys counts the keys handed to the app; written when it next waits, it says the last one was handled */
int rl_ui_key(rl_ui *ui, int timeout_ms) {
    if (ui->canvas) return RL_UI_EXIT;           /* no buttons: waiting would block until killed */
    ui_state_flush(ui);
    int k = key_next(ui, timeout_ms);
    if (k == UI_KEY_BACK_HELD) {
        rl_ui_key_sound(ui, RL_UI_BACK);
        k = RL_UI_EXIT;
    } else rl_ui_key_sound(ui, k == RL_UI_CLICK && ui->hit.zone != RL_UI_CARD ? RL_UI_OK : k);
    if (k != RL_UI_NONE && k != RL_UI_POINT) {
        ui->st_keys++;
        if (k != RL_UI_CLICK) pointer_rest(ui);
    }
    return k;
}

void rl_ui_key_sound(rl_ui *ui, int k) {
    if (ui->key_sounds && k >= RL_UI_UP && k <= RL_UI_BACK) {
        int ok = display_send(ui, 's');
        if (!ok && !ui->sound_warned) {
            const char *why = strerror(errno);
#ifdef RL_HOST
            fprintf(stderr, "%s: button sounds unavailable: %s\n", ui->app, why);
#else
            ui_log(ui, 'W', "button sounds unavailable: %s", why);
#endif
            ui->sound_warned = 1;
        } else if (ok) ui->sound_warned = 0;
    }
}

void rl_ui_key_sounds(rl_ui *ui) { ui->key_sounds = 1; }

/* ---- open / close -------------------------------------------------------- */

static void first_frame(rl_ui *ui, rl_ui_draw draw, void *ctx) {
    if (draw) { draw(ui, ctx); return; }
    rl_ui_message(ui, "", NULL);
    rl_ui_present(ui);
}

static rl_ui *open_common(const char *app, int popup, int x, int y, int w, int h, rl_ui_draw draw, void *ctx) {
    rl_ui *ui = calloc(1, sizeof *ui);
    if (!ui) return NULL;
    ui->pop_x = x; ui->pop_y = y; ui->pop_w = w; ui->pop_h = h;
    snprintf(ui->app, sizeof ui->app, "%s", app ? app : "ui");
    ui->lease_fd = ui->key_fd[0] = ui->key_fd[1] = ui->popup_fd = ui->popup_lock = ui->sound_fd = -1;
#ifndef RL_HOST
    for (int i = 0; i < UI_MOTION_DEVS; i++) ui->motion_fd[i] = -1;
    ui->motion_watch = -1;
    ui->motion = 1;
    tgm_reset(&ui->touch);
#endif
    pthread_mutex_init(&ui->mu, NULL);
    ui->opened_ms = rlc_mono_ms();
    signal(SIGTERM, on_stop);
    signal(SIGINT, on_stop);
    signal(SIGHUP, SIG_IGN);

    char fonts[RLC_PATH_MAX];
    const char *fe = getenv("RL_UI_FONTS");      /* host previews: the repo's font dir */
    if (fe && *fe) snprintf(fonts, sizeof fonts, "%s", fe);
    else rlc_join(fonts, sizeof fonts, rlc_current_dir(), RL_FILE_UI_FONTS);
    ui->px = calloc((size_t)RL_UI_W * RL_UI_H, 4);
    ui->clip = (ui_box){ 0, 0, RL_UI_W, RL_UI_H };
    if (!ui->px || ui_fonts_load(ui, fonts) < 0) goto fail;
    rl_ui_load_palette(ui);   /* the theme in force, for programs that never poll the file */
    if (popup) {
        /* the UI shows the card over itself; wait for core.display to say so */
        int rc = popup_open(ui);
        if (rc == -2) goto fail;
        if (rc == 0) {
            if (popup == 2) rl_ui_present(ui);   /* a bar: nothing yet */
            else first_frame(ui, draw, ctx);
#ifdef RL_HOST
            int ok = 1;
#else
            int ok = 0;
            /* its answer is a file, and creating one has taken over 1 s with the storage busy (after an install) */
            for (int i = 0; i < 1500 && !(ok = popup_shown()); i++) usleep(2000);
#endif
            if (ok && keys_open(ui) == 0) {
                ui_log(ui, 'I', "popup in front");
                ui->st_live = 1;
                ui_state_flush(ui);
                return ui;
            }
            keys_close(ui);
            ui_log(ui, 'W', "core.display did not show the popup%s", popup == 2 ? "" : ": full screen instead");
        }
        popup_close(ui);
        if (popup == 2) goto fail;
        ui->pushed = 0;
    }
#ifndef RL_HOST
    ui->nv12 = malloc(FRAME_BYTES);
    if (!ui->nv12) goto fail;
#endif
    if (screen_open(ui) < 0) goto fail;
    /* our first frame goes under the GUI before the GUI hides: no flash of the video plane */
    first_frame(ui, draw, ctx);
    /* a drawn first frame is the content: without it there is nothing to show. The empty one may fail, the app
     * draws its own next (Analog's channel list must open: it ends the search that was started for it) */
    if ((draw && !ui->pushed) || lease_take(ui) < 0 || keys_open(ui) < 0) goto fail;
    ui_log(ui, 'I', "in front");
    ui->st_live = 1;
    ui_state_flush(ui);
    return ui;
fail:
    rl_ui_close(ui);
    return NULL;
}

rl_ui *rl_ui_open_canvas(const char *app) {
    rl_ui *ui = calloc(1, sizeof *ui);
    if (!ui) return NULL;
    snprintf(ui->app, sizeof ui->app, "%s", app ? app : "ui");
    ui->canvas = 1;
    ui->lease_fd = ui->key_fd[0] = ui->key_fd[1] = ui->popup_fd = ui->popup_lock = ui->sound_fd = -1;
#ifndef RL_HOST
    for (int i = 0; i < UI_MOTION_DEVS; i++) ui->motion_fd[i] = -1;
    ui->motion_watch = -1;
#endif
    pthread_mutex_init(&ui->mu, NULL);
    ui->opened_ms = rlc_mono_ms();
    char fonts[RLC_PATH_MAX];
    const char *fe = getenv("RL_UI_FONTS");
    if (fe && *fe) snprintf(fonts, sizeof fonts, "%s", fe);
    else rlc_join(fonts, sizeof fonts, rlc_current_dir(), RL_FILE_UI_FONTS);
    ui->px = calloc((size_t)RL_UI_W * RL_UI_H, 4);
    ui->clip = (ui_box){ 0, 0, RL_UI_W, RL_UI_H };
    if (ui->px && ui_fonts_load(ui, fonts) == 0) return ui;
    rl_ui_close(ui);
    return NULL;
}

rl_ui *rl_ui_open(const char *app) { return open_common(app, 0, POP_X, POP_Y, POP_W, POP_H, NULL, NULL); }
rl_ui *rl_ui_open_popup(const char *app) { return rl_ui_open_popup_drawn(app, NULL, NULL); }
rl_ui *rl_ui_open_popup_drawn(const char *app, rl_ui_draw draw, void *ctx) {
    return open_common(app, 1, POP_X, POP_Y, POP_W, POP_H, draw, ctx);
}

rl_ui *rl_ui_open_popup_at(const char *app, int x, int y, int w, int h) {
    if (w <= 0 || h <= 0 || x < 0 || y < 0 || x > RL_UI_W - w || y > RL_UI_H - h) return NULL;
    return open_common(app, 2, x, y, w, h, NULL, NULL);
}

void rl_ui_hide(rl_ui *ui) {
    if (!ui || !ui->popup) return;
    popup_close(ui);
    /* core.display drops its answer as it removes the card; bounded, should it be gone */
    for (int i = 0; i < 250 && popup_shown(); i++) usleep(2000);
}

void rl_ui_close(rl_ui *ui) {
    if (!ui) return;
    popup_close(ui);             /* before the buttons, which take long: the card is gone meanwhile */
    st_write(ui, 0);
    keys_close(ui);
    if (ui->sound_fd >= 0) close(ui->sound_fd);
    lease_give(ui);              /* the GUI comes back on top first */
    screen_close(ui);
    ui_log(ui, 'I', "closed");
    ui_fonts_free(ui);
    free(ui->px);
    free(ui->nv12);
    free(ui->st_view); free(ui->st_modal); free(ui->st_last); free(ui->st_out);
    free(ui);
}

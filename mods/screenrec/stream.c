// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * A receiver of DJI's media data channel "liveview", as Screen Cast's bridge is one (mods/screencast/bridge/liveview.c
 * and mdc.h, which found the calls and layouts; measured there on fw 01.00.1600, also with no aircraft linked), with a
 * queue deep enough for a slow SD card. The registration values are contract/device.json's "liveview".
 *
 * Buffers come on a binder thread of DJI's library and are its own again when the callback returns: it copies them.
 * The library's threads outlive stream_close, so the program ends with _exit.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "rlc.h"
#include "rl_screenrec_contract.h"
#include "stream.h"

typedef struct {                        /* mdc_channel_attr_t */
    int32_t type, pad;
    const char *name, *device;
    int32_t channel_id, pri, periodic, buffer_type;
    uint64_t buffer_size, buffer_size2, max_buffer_count;
    uint8_t async_receive, flags[7];
} channel_t;
_Static_assert(sizeof(channel_t) == 0x48, "mdc_channel_attr_t");

typedef struct {                        /* mdc_receiver_attr_t */
    const char *name;
    void *channel;
    void (*on_buffer)(void *attr, void *buf, int flag, void *ctx);
    void *unused[2];
    void (*on_channel_changed)(void *attr, void *chan, void *ctx);
    void *ctx;
} receiver_t;
_Static_assert(sizeof(receiver_t) == 0x38, "mdc_receiver_attr_t");

/* duss_stream_buffer: the mapping's handle, the payload's length, where the SPS and PPS of a key picture are */
enum { SB_MEM = 0x20, SB_LEN = 0x40, SB_EXTRA_OFF = 0x54, SB_EXTRA_LEN = 0x58 };

static struct {
    int (*connect)(int, void (*)(int, void *), void *, void **);
    int (*disconnect)(void *);
    int (*get_channel)(void *, channel_t *, void **);
    int (*create_receiver)(void *, receiver_t *, void **);
    int (*receiver_release)(void *);
    int (*get_sb)(void *, void **);
    int (*map)(uint64_t, void **);
    int (*unmap)(uint64_t);
} M;

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv;
static stream_au g_q[RL_SCREENREC_QUEUE_MAX];
static unsigned g_head, g_count, g_lost;
static size_t g_bytes;
static int g_open, g_dead, g_take;
static int g_need_key;                  /* 1: after a loss; 2: the source's first, what comes before is no loss */
static uint64_t g_last;                 /* DJI's newest picture */
static void *g_service, *g_receiver;

uint64_t stream_now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000u + (uint64_t)t.tv_nsec / 1000u;
}

static uint32_t rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }

void stream_init(void)
{
    pthread_condattr_t a;
    pthread_condattr_init(&a);
    pthread_condattr_setclock(&a, CLOCK_MONOTONIC);     /* the wall clock jumps when the app sets it */
    pthread_cond_init(&g_cv, &a);
    pthread_condattr_destroy(&a);
}

/* A picture that is missing makes those up to the next key picture useless */
static void lose(void)
{
    pthread_mutex_lock(&g_mu);
    if (g_open) { g_lost++; if (!g_need_key) g_need_key = 1; }
    pthread_mutex_unlock(&g_mu);
}

static int full(size_t n) { return g_count == RL_SCREENREC_QUEUE_MAX || g_bytes + n > RL_SCREENREC_QUEUE_BYTES; }
static void append(stream_au au)
{
    g_q[(g_head + g_count++) % RL_SCREENREC_QUEUE_MAX] = au;
    g_bytes += au.n;
    pthread_cond_signal(&g_cv);
}

static void on_buffer(void *attr, void *buf, int flag, void *ctx)
{
    (void)attr; (void)flag; (void)ctx;
    const uint64_t us = stream_now();
    uint8_t *sb = NULL, *va = NULL;
    uint64_t mem;
    if (M.get_sb(buf, (void **)&sb) || !sb) return;
    memcpy(&mem, sb + SB_MEM, sizeof mem);
    const uint32_t n = rd32(sb + SB_LEN), off = rd32(sb + SB_EXTRA_OFF);
    uint32_t extra = rd32(sb + SB_EXTRA_LEN);
    if (!n) return;
    pthread_mutex_lock(&g_mu);
    const int take = g_open && g_take;
    if (g_open) g_last = us;
    pthread_mutex_unlock(&g_mu);
    if (!take) return;
    if (n > RL_LIMIT_LIVEVIEW_AU_MAX) { lose(); return; }
    if (extra > RL_LIMIT_LIVEVIEW_EXTRA_MAX || (extra && (off < n || off - n > RL_LIMIT_LIVEVIEW_EXTRA_MAX))) extra = 0;
    if (M.map(mem, (void **)&va) || !va) { lose(); return; }
    uint8_t *au = malloc((size_t)extra + n);
    if (au) { memcpy(au, va + off, extra); memcpy(au + extra, va, n); }
    M.unmap(mem);
    if (!au) { lose(); return; }

    const int key = extra > 4 && (au[4] & 31) == 7;
    pthread_mutex_lock(&g_mu);
    if (full((size_t)extra + n)) { if (!g_need_key) g_need_key = 1; }
    else if (key) g_need_key = 0;
    if (g_open && g_take && !g_need_key) append((stream_au){ au, (size_t)extra + n, us, key, 1 });
    else {
        g_lost += (unsigned)(g_open && g_take && g_need_key != 2);
        free(au);
    }
    pthread_mutex_unlock(&g_mu);
}

int stream_push(uint8_t *data, size_t n, uint64_t us, int key)
{
    pthread_mutex_lock(&g_mu);
    const int ok = !full(n);
    if (ok) append((stream_au){ data, n, us, key, 0 });
    else g_lost++;
    pthread_mutex_unlock(&g_mu);
    if (!ok) free(data);
    return ok;
}

void stream_take(int on)
{
    pthread_mutex_lock(&g_mu);
    g_take = on;
    g_need_key = 2;
    pthread_mutex_unlock(&g_mu);
}

uint64_t stream_silent(void)
{
    pthread_mutex_lock(&g_mu);
    const uint64_t last = g_last, now = stream_now();
    pthread_mutex_unlock(&g_mu);
    return now > last ? now - last : 0;
}

static void on_channel_changed(void *attr, void *chan, void *ctx)
{
    (void)attr; (void)chan; (void)ctx;
    rlc_log('I', "screenrec", "DJI's video channel changed");
}

static void on_status(int status, void *user)
{
    (void)user;
    if (status != 1) return;            /* 1: the service died */
    pthread_mutex_lock(&g_mu);
    g_dead = 1;
    pthread_cond_signal(&g_cv);
    pthread_mutex_unlock(&g_mu);
}

static int load(char *why, size_t n)
{
    static const char *const LIBS[] = RL_LIVEVIEW_LIBS;
    static const struct { const char *name; void *at; } SYMS[] = {
        { "mdc_connect", &M.connect }, { "mdc_service_disconnect", &M.disconnect },
        { "mdc_service_get_channel", &M.get_channel }, { "mdc_service_create_receiver", &M.create_receiver },
        { "mdc_receiver_release", &M.receiver_release }, { "mdc_buffer_get_dusssb", &M.get_sb },
        { "duss_hal_mem_map", &M.map }, { "duss_hal_mem_unmap", &M.unmap },
    };
    if (M.unmap) return 0;
    for (size_t i = 0; i < sizeof LIBS / sizeof LIBS[0]; i++) {
        char path[RLC_PATH_MAX];
        rlc_join(path, sizeof path, RL_PATH_DJI_LIB_DIR, LIBS[i]);
        if (!dlopen(path, RTLD_NOW | RTLD_GLOBAL)) { snprintf(why, n, "%s", dlerror()); return -1; }
    }
    for (size_t i = 0; i < sizeof SYMS / sizeof SYMS[0]; i++) {
        void *p = dlsym(RTLD_DEFAULT, SYMS[i].name);
        if (!p) { snprintf(why, n, "%s is not in this firmware's libraries", SYMS[i].name); return -1; }
        memcpy(SYMS[i].at, &p, sizeof p);
    }
    return 0;
}

int stream_open(char *why, size_t n)
{
    if (load(why, n)) return -1;
    pthread_mutex_lock(&g_mu);
    g_dead = 0;
    g_open = 1;
    g_need_key = 2;
    pthread_mutex_unlock(&g_mu);
    channel_t c = {
        .name = RL_LIVEVIEW_CHANNEL, .device = RL_LIVEVIEW_DEVICE, .channel_id = RL_LIVEVIEW_CHANNEL_ID,
        .pri = RL_LIVEVIEW_PRI, .periodic = RL_LIVEVIEW_PERIODIC, .buffer_type = RL_LIVEVIEW_BUFFER_TYPE,
        .buffer_size = RL_LIVEVIEW_BUFFER_SIZE, .buffer_size2 = RL_LIVEVIEW_BUFFER_SIZE2,
        .max_buffer_count = RL_LIVEVIEW_MAX_BUFFER_COUNT, .async_receive = RL_LIVEVIEW_ASYNC_RECEIVE,
    };
    receiver_t r = { .name = RL_SCREENREC_RECEIVER_NAME, .on_buffer = on_buffer, .on_channel_changed = on_channel_changed };
    if (M.connect(0, on_status, NULL, &g_service)) snprintf(why, n, "DJI's media data service does not answer");
    else if (M.get_channel(g_service, &c, &r.channel) || !r.channel) snprintf(why, n, "no channel %s", RL_LIVEVIEW_CHANNEL);
    else if (M.create_receiver(g_service, &r, &g_receiver)) snprintf(why, n, "channel %s refuses a receiver", RL_LIVEVIEW_CHANNEL);
    else return 0;
    stream_close();
    return -1;
}

int stream_next(stream_au *out, int ms)
{
    const uint64_t until = stream_now() + (uint64_t)ms * 1000u;
    const struct timespec ts = { (time_t)(until / 1000000u), (long)(until % 1000000u) * 1000 };
    pthread_mutex_lock(&g_mu);
    while (!g_count && !g_dead && pthread_cond_timedwait(&g_cv, &g_mu, &ts) != ETIMEDOUT) {}
    int r = g_dead ? -1 : 0;                            /* what came before is taken first */
    if (g_count) {
        *out = g_q[g_head];
        g_head = (g_head + 1) % RL_SCREENREC_QUEUE_MAX;
        g_count--;
        g_bytes -= out->n;
        r = 1;
    }
    pthread_mutex_unlock(&g_mu);
    return r;
}

unsigned stream_lost(void)
{
    pthread_mutex_lock(&g_mu);
    const unsigned n = g_lost;
    g_lost = 0;
    pthread_mutex_unlock(&g_mu);
    return n;
}

void stream_close(void)
{
    pthread_mutex_lock(&g_mu);
    g_open = g_dead = 0;
    pthread_mutex_unlock(&g_mu);
    if (g_receiver) M.receiver_release(g_receiver);
    if (g_service) M.disconnect(g_service);
    g_receiver = g_service = NULL;
}

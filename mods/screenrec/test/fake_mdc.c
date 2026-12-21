// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * DJI's media data service for screenrec.test.ts: the calls stream.c makes, by the offsets found on the goggles
 * (mods/screencast/bridge/mdc.h, liveview.c) and not by stream.c's own structs. It plays FAKE_STREAM in a loop:
 * records of u32 extra length, u32 payload length, the extra (SPS and PPS), the payload.
 *
 * FAKE_US: between pictures. FAKE_STOP=n: silent after n pictures, until subscribed again. FAKE_DIE=n: the service
 * dies after n, once. FAKE_DEAF: subscribed again it gives nothing. FAKE_REFUSE: no connection. FAKE_FROM, FAKE_TO:
 * it only plays between these times, in ms from the first subscription, as while an aircraft is linked.
 */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static void (*g_status)(int, void *);
static void (*g_buffer)(void *, void *, int, void *);
static void *g_ctx;
static pthread_t g_thread;
static volatile int g_run;
static int g_subscribed;                /* times */

static long env(const char *k, long none) { const char *v = getenv(k); return v ? atol(v) : none; }
static uint32_t rd(FILE *f) { uint32_t v = 0; return fread(&v, 4, 1, f) == 1 ? v : 0; }

static long ms(void)                    /* since the first call */
{
    static struct timespec first;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    if (!first.tv_sec) first = t;
    return (t.tv_sec - first.tv_sec) * 1000 + (t.tv_nsec - first.tv_nsec) / 1000000;
}

static void *play(void *arg)
{
    (void)arg;
    ms();
    while (g_run && ms() < env("FAKE_FROM", 0)) usleep(1000);
    FILE *f = fopen(getenv("FAKE_STREAM"), "rb");
    const long us = env("FAKE_US", 20000), stop = env("FAKE_STOP", -1), die = env("FAKE_DIE", -1);
    uint8_t *mem = malloc(8 << 20), sb[0x60];
    for (long n = 0; f && g_run; n++) {
        if (ms() > env("FAKE_TO", 1L << 40)) break;
        if (g_subscribed == 1 ? n == stop : getenv("FAKE_DEAF") != NULL) break;
        if (g_subscribed == 1 && n == die) { g_status(1, NULL); break; }
        uint32_t extra = rd(f), len = rd(f);
        if (!len) {
            rewind(f);
            extra = rd(f); len = rd(f);
            if (!len) break;
        }
        const uint32_t off = (len + 63) & ~63u;     /* behind the payload, not next to it */
        if (fread(mem + off, 1, extra, f) != extra || fread(mem, 1, len, f) != len) abort();
        const uint64_t handle = (uint64_t)(uintptr_t)mem;
        memset(sb, 0, sizeof sb);
        memcpy(sb + 0x20, &handle, 8); memcpy(sb + 0x40, &len, 4);
        memcpy(sb + 0x54, &off, 4); memcpy(sb + 0x58, &extra, 4);
        g_buffer(NULL, sb, 0, g_ctx);
        memset(mem, 0xee, off + extra);             /* the library's again once the callback is back */
        usleep((useconds_t)us);
    }
    if (f) fclose(f);
    free(mem);
    return NULL;
}

int mdc_connect(int type, void (*status)(int, void *), void *user, void **service)
{
    (void)user;
    if (type || getenv("FAKE_REFUSE")) return -1;
    g_status = status;
    *service = &g_status;
    return 0;
}

int mdc_service_get_channel(void *service, const uint8_t *a, void **channel)
{
    const char *name, *device;
    int32_t v[4];
    uint64_t size[3];
    memcpy(&name, a + 8, 8); memcpy(&device, a + 0x10, 8); memcpy(v, a + 0x18, 16); memcpy(size, a + 0x28, 24);
    if (service != &g_status || strcmp(name, "zv900_app_liveview_chn") || strcmp(device, "local_mdc")) return -1;
    if (v[0] != 1 || v[1] != 2 || v[2] != 10 || v[3] != 1 || size[0] != 816 || size[1] != 16384 || size[2] != 4 || a[0x40] != 1) return -2;
    *channel = &g_buffer;
    return 0;
}

int mdc_service_create_receiver(void *service, const uint8_t *a, void **receiver)
{
    const char *name;
    void *channel;
    memcpy(&name, a, 8); memcpy(&channel, a + 8, 8); memcpy(&g_buffer, a + 0x10, 8); memcpy(&g_ctx, a + 0x30, 8);
    if (service != &g_status || channel != &g_buffer || !*name) return -1;
    g_run = 1;
    g_subscribed++;
    *receiver = &g_thread;
    return pthread_create(&g_thread, NULL, play, NULL);
}

int mdc_receiver_release(void *receiver)
{
    if (receiver != &g_thread) return -1;
    g_run = 0;
    return pthread_join(g_thread, NULL);
}

int mdc_service_disconnect(void *service) { return service == &g_status ? 0 : -1; }
int mdc_buffer_get_dusssb(void *buf, void **sb) { *sb = buf; return 0; }
int duss_hal_mem_map(uint64_t handle, void **va) { *va = (void *)(uintptr_t)handle; return 0; }
int duss_hal_mem_unmap(uint64_t handle) { return handle ? 0 : -1; }

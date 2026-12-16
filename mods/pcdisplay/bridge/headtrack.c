// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * headtrack.c — head orientation for the PC, from ROTORLINK's hub (core.hub).
 *
 * The goggles' MCU streams its head attitude at 100 Hz once asked; the hub's IMU provider owns
 * that switch and shares the stream (device/sdk/rl_hub.h). The bridge is one of its clients: it
 * subscribes while the PC asks for head tracking (EP_OP_HEADTRACK) and unsubscribes when it no
 * longer does or disconnects. Closing the socket also unsubscribes, so a bridge that dies can't
 * leave the stream running; the hub stops it when its last subscriber is gone.
 *
 * The bridge itself never talks to DJI's bus. Without a hub (no session) there is no head
 * tracking; the bridge keeps trying once a second while the PC wants it, so a hub that
 * starts or restarts later is picked up. Recovery (`pcdisplay_bridge -Z`) runs the hub's own
 * stopper, `rotorlink_hub -Z`.
 */
#include <pthread.h>
#include <string.h>
#include <unistd.h>

#include "bridge.h"
#include "rl_hub.h"

static pthread_t g_thr;
static int g_thr_ok;
static volatile int g_run, g_wanted;
static pose_cb_t g_cb;

static void *hub_thread(void *arg) {
    (void)arg;
    int fd = -1, warned = 0;
    uint64_t next_try = 0;
    while (g_run) {
        if (!g_wanted) {
            if (fd >= 0) {
                rl_hub_unsubscribe(fd, RL_HUB_TOPIC_IMU);
                rl_hub_close(fd);
                fd = -1;
                vlog("headtrack: unsubscribed from the hub's IMU");
            }
            usleep(50000);
            continue;
        }
        if (fd < 0) {
            if (now_us() < next_try) { usleep(50000); continue; }
            next_try = now_us() + 1000000;
            rl_hub_welcome w;
            int st, ver = 0;
            fd = rl_hub_open_v("pcdisplay", &w, &st, &ver);
            if (fd >= 0 && (st = rl_hub_subscribe(fd, RL_HUB_TOPIC_IMU)) != RL_HUB_OK) {
                rl_hub_close(fd);
                fd = -1;
            }
            if (fd < 0) {
                if (!warned++) {
                    if (st == RL_HUB_E_VERSION)
                        vlog("headtrack: the hub speaks protocol %d, this bridge %d: no head tracking", ver, RL_HUB_VERSION);
                    else
                        vlog("headtrack: %s (%s): no head tracking until a hub answers", rl_hub_strerror(st), strerror(errno));
                }
                continue;
            }
            warned = 0;
            vlog("headtrack: subscribed to the hub's IMU (hub pid %u)", w.hub_pid);
        }
        rl_hub_msg m;
        int r = rl_hub_recv(fd, &m, 100);
        if (r == 0) continue;
        if (r < 0) {
            vlog("headtrack: hub connection lost; retrying");
            rl_hub_close(fd);
            fd = -1;
            continue;
        }
        if (m.hdr.type == RL_HUB_SAMPLE && m.hdr.topic == RL_HUB_TOPIC_IMU) {
            float yaw, pitch, roll;
            rl_hub_imu_ypr(&m.u.imu, &yaw, &pitch, &roll);
            if (g_cb) g_cb(yaw, pitch, roll);
        } else if (m.hdr.type == RL_HUB_EVENT) {
            vlog("headtrack: hub: %s", rl_hub_strerror(m.hdr.status));
        }
    }
    if (fd >= 0) {
        rl_hub_unsubscribe(fd, RL_HUB_TOPIC_IMU);
        rl_hub_close(fd);
    }
    return NULL;
}

int headtrack_start(pose_cb_t cb) {
    g_cb = cb;
    g_run = 1;
    g_thr_ok = pthread_create(&g_thr, NULL, hub_thread, NULL) == 0;
    return g_thr_ok ? 0 : -1;
}

void headtrack_enable(int on) { g_wanted = on; }

void headtrack_stop(void) {
    if (!g_thr_ok) return;
    g_run = 0;
    pthread_join(g_thr, NULL);      /* ≤ ~150 ms; an unsubscribe waits ≤ 2 s for its reply */
    g_thr_ok = 0;
}

/* `pcdisplay_bridge -Z`: the hub's stopper sends the MCU stop, unless a running hub owns the
 * stream (it stops it itself; a stop from outside would break its other clients). */
int headtrack_stop_cli(void) {
    char hub[256];
    const char *root = "";
#ifdef RL_HOST
    root = getenv("RL_ROOT") ? getenv("RL_ROOT") : "";
#endif
    snprintf(hub, sizeof hub, "%s%s/%s", root, RL_PATH_CURRENT, RL_FILE_HUB);
    unsetenv("LD_PRELOAD");   /* the hub must not load the mods meant for dji_glasses */
    execl(hub, "rotorlink_hub", "-Z", (char *)NULL);
    fprintf(stderr, "[rotorlink] MCU attitude: no ROTORLINK hub at %s (%s); this bridge never starts the stream\n",
            hub, strerror(errno));
    return 1;
}

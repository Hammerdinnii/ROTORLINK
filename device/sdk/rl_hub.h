/*
 * rl_hub.h — client interface of the ROTORLINK hub (core.hub), and a small client helper.
 *
 * The hub is one core process that rld starts with every session. It owns hardware that has
 * room for one user and shares it with mods, its clients. Providers are compiled into the hub;
 * today there is one:
 *
 *   RL_HUB_TOPIC_IMU   head attitude from the goggles' MCU, 100 Hz, shared: the first
 *                      subscriber starts the MCU stream, the last one (or its death) stops it.
 *
 * Transport: a Unix SOCK_SEQPACKET socket at $RL_RUN_ROOT/<RL_FILE_HUB_SOCKET> (on the goggles
 * /data/rotorlink/run/hub/hub.sock). One packet is one message: a rl_hub_hdr, then the
 * payload of its type. Payload sizes are fixed per type and version, both sides refuse anything
 * else. Native byte order (both ends run on the goggles).
 *
 *   client → hub   RL_HUB_HELLO    rl_hub_hello    first message: client name and version
 *                  RL_HUB_SUB      (none)          header.topic: start receiving that topic
 *                  RL_HUB_UNSUB    (none)          header.topic: stop receiving it
 *   hub → client   RL_HUB_WELCOME  rl_hub_welcome  answer to HELLO (status RL_HUB_OK)
 *                  RL_HUB_REPLY    (none)          answer to everything else; status says how it went
 *                  RL_HUB_SAMPLE   per topic       IMU: rl_hub_imu
 *                  RL_HUB_EVENT    (none)          status: what happened to a topic you subscribed
 *
 * Requests carry a seq chosen by the client (never 0); the reply echoes it. A refusal the hub
 * sends before it read a request (RL_HUB_E_FULL) has seq 0. In samples, seq counts the topic's
 * samples: a gap is the number of samples this client missed.
 *
 * Versions: rl_hub_hdr never changes. Everything after it belongs to RL_HUB_VERSION. A HELLO
 * with another version gets a RL_HUB_REPLY with status RL_HUB_E_VERSION and the hub's version
 * in its header, then the hub closes the connection.
 *
 * Rules the hub enforces: it never blocks on a client (a client that doesn't read in time loses
 * samples, nobody else does); closing the socket unsubscribes everything, also when the client
 * crashes; at most RL_LIMIT_HUB_CLIENTS_MAX clients.
 *
 * Usage (one connection per thread; see docs/mods.md):
 *
 *   rl_hub_welcome w;
 *   int st, fd = rl_hub_open("my_mod", &w, &st);           // connect + HELLO
 *   if (fd < 0) { ... rl_hub_strerror(st) ... }
 *   rl_hub_subscribe(fd, RL_HUB_TOPIC_IMU);
 *   rl_hub_msg m;
 *   while (rl_hub_recv(fd, &m, 100) >= 0)                  // 1 message, 0 timeout, -1 gone
 *       if (m.hdr.type == RL_HUB_SAMPLE && m.hdr.topic == RL_HUB_TOPIC_IMU) use(&m.u.imu);
 *   rl_hub_close(fd);                                      // also unsubscribes
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RL_HUB_H
#define RL_HUB_H

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "rl_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

#define RL_HUB_VERSION 1
#define RL_HUB_MAGIC 0x42484754u            /* "TGHB" */

enum rl_hub_type {
    RL_HUB_HELLO = 1,
    RL_HUB_SUB = 2,
    RL_HUB_UNSUB = 3,
    RL_HUB_WELCOME = 0x80,
    RL_HUB_REPLY = 0x81,
    RL_HUB_SAMPLE = 0x82,
    RL_HUB_EVENT = 0x83,
};

enum rl_hub_topic {
    RL_HUB_TOPIC_IMU = 1,
    RL_HUB_TOPIC_MAX = 8,                   /* topics are < this (bits in rl_hub_welcome.topics) */
};

/* Status (header.status of replies and events; also returned by the helper functions). */
#define RL_HUB_OK 0
#define RL_HUB_E_VERSION (-1)      /* the hub speaks another version (in the reply's header) */
#define RL_HUB_E_PROTO (-2)        /* malformed or unexpected message */
#define RL_HUB_E_TOPIC (-3)        /* no such topic in this hub */
#define RL_HUB_E_FULL (-4)         /* too many clients */
#define RL_HUB_E_UNAVAILABLE (-5)  /* event: the hardware can't be started now (in use by DJI's own
                                      software, or the bus is not ready); the hub retries while
                                      you stay subscribed */
#define RL_HUB_E_FAILED (-6)       /* event: the provider failed; the hardware was stopped and the
                                      hub starts it again while you stay subscribed */
#define RL_HUB_E_NOHUB (-7)        /* helper: no hub listening (no session, or not reachable) */
#define RL_HUB_E_TIMEOUT (-8)      /* helper: no reply in time */
#define RL_HUB_E_IO (-9)           /* helper: socket error or connection closed (errno is kept) */

typedef struct rl_hub_hdr {
    uint32_t magic;                         /* RL_HUB_MAGIC */
    uint16_t version;                       /* RL_HUB_VERSION of the sender */
    uint8_t type;                           /* enum rl_hub_type */
    uint8_t topic;                          /* enum rl_hub_topic, 0 = none */
    int32_t status;                         /* replies and events: RL_HUB_OK or RL_HUB_E_* */
    uint32_t seq;                           /* requests: echoed by the reply; samples: counter */
} rl_hub_hdr;

typedef struct rl_hub_hello {
    char name[32];                          /* for the hub's log: the mod id; NUL-padded */
} rl_hub_hello;

typedef struct rl_hub_welcome {
    uint32_t hub_pid;
    uint32_t topics;                        /* bit (1 << topic) for every provider in this hub */
} rl_hub_welcome;

/* RL_HUB_TOPIC_IMU: one MCU attitude packet (Glass 0x15/0x32), checked to be a unit quaternion. */
typedef struct rl_hub_imu {
    float w, x, y, z;                       /* unit quaternion; x = roll, y = pitch, z = yaw axis */
    uint32_t mcu_t_us;                      /* the MCU's timestamp (wraps) */
    uint32_t rate_hz;                       /* the rate the MCU reports (100) */
    uint64_t t_us;                          /* when the hub received it, CLOCK_MONOTONIC µs */
} rl_hub_imu;

#define RL_HUB_PAYLOAD_MAX 48

typedef struct rl_hub_msg {
    rl_hub_hdr hdr;
    union {
        rl_hub_hello hello;
        rl_hub_welcome welcome;
        rl_hub_imu imu;
        uint8_t raw[RL_HUB_PAYLOAD_MAX];
    } u;
} rl_hub_msg;

#ifndef __cplusplus
_Static_assert(sizeof(rl_hub_hdr) == 16, "rl_hub_hdr is 16 bytes in every version");
_Static_assert(offsetof(rl_hub_hdr, version) == 4 && offsetof(rl_hub_hdr, type) == 6 &&
               offsetof(rl_hub_hdr, status) == 8 && offsetof(rl_hub_hdr, seq) == 12, "rl_hub_hdr layout");
_Static_assert(sizeof(rl_hub_hello) == 32, "rl_hub_hello size");
_Static_assert(sizeof(rl_hub_welcome) == 8, "rl_hub_welcome size");
_Static_assert(sizeof(rl_hub_imu) == 32 && offsetof(rl_hub_imu, t_us) == 24, "rl_hub_imu layout");
_Static_assert(offsetof(rl_hub_msg, u) == 16 && sizeof(rl_hub_msg) == 64, "rl_hub_msg layout");
#endif

/* Payload size of a message type in this version (topic: for samples), -1 if unknown. */
static inline int rl_hub_payload_size(int type, int topic) {
    switch (type) {
    case RL_HUB_HELLO: return (int)sizeof(rl_hub_hello);
    case RL_HUB_WELCOME: return (int)sizeof(rl_hub_welcome);
    case RL_HUB_SUB: case RL_HUB_UNSUB: case RL_HUB_REPLY: case RL_HUB_EVENT: return 0;
    case RL_HUB_SAMPLE: return topic == RL_HUB_TOPIC_IMU ? (int)sizeof(rl_hub_imu) : -1;
    default: return -1;
    }
}

/* 1 if a received packet of n bytes is a well-formed message of this version. A refusal of our
 * version (a RL_HUB_REPLY with RL_HUB_E_VERSION) is well-formed whatever version it names. */
static inline int rl_hub_valid(const rl_hub_msg *m, long n) {
    if (n < (long)sizeof(rl_hub_hdr) || n > (long)sizeof(rl_hub_msg) || m->hdr.magic != RL_HUB_MAGIC) return 0;
    if (m->hdr.type == RL_HUB_REPLY && m->hdr.status == RL_HUB_E_VERSION) return n == (long)sizeof(rl_hub_hdr);
    int want = rl_hub_payload_size(m->hdr.type, m->hdr.topic);
    return m->hdr.version == RL_HUB_VERSION && want >= 0 && n == (long)sizeof(rl_hub_hdr) + want;
}

static inline const char *rl_hub_strerror(int status) {
    switch (status) {
    case RL_HUB_OK: return "ok";
    case RL_HUB_E_VERSION: return "hub protocol version mismatch";
    case RL_HUB_E_PROTO: return "protocol error";
    case RL_HUB_E_TOPIC: return "no such topic";
    case RL_HUB_E_FULL: return "too many hub clients";
    case RL_HUB_E_UNAVAILABLE: return "not available now (hub retries)";
    case RL_HUB_E_FAILED: return "provider failed (hub restarts it)";
    case RL_HUB_E_NOHUB: return "no hub running";
    case RL_HUB_E_TIMEOUT: return "no reply from the hub";
    case RL_HUB_E_IO: return "hub connection lost";
    default: return "unknown hub status";
    }
}

/* The hub's socket: $RL_RUN_ROOT (set for apps by core.menu) or the contract's run dir. */
static inline int rl_hub_socket_path(char *out, size_t n) {
    const char *root = getenv("RL_RUN_ROOT");
    int r = snprintf(out, n, "%s/%s", root && *root ? root : RL_PATH_RUN, RL_FILE_HUB_SOCKET);
    return r > 0 && (size_t)r < n ? 0 : -1;
}

/* One message: 1 = got one in *m, 0 = timeout, -1 = connection closed, error, or a malformed
 * message (errno EPROTO). timeout_ms < 0 waits forever. */
static inline int rl_hub_recv(int fd, rl_hub_msg *m, int timeout_ms) {
    struct pollfd p = { fd, POLLIN, 0 };
    int r;
    do r = poll(&p, 1, timeout_ms); while (r < 0 && errno == EINTR);
    if (r < 0) return -1;
    if (r == 0) return 0;
    ssize_t n;
    do n = recv(fd, m, sizeof *m, MSG_TRUNC | MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    /* the hub closed with our request unread: the kernel reports that first, but its last
     * message (a refusal) may still be queued behind it */
    if (n < 0 && errno == ECONNRESET && (n = recv(fd, m, sizeof *m, MSG_TRUNC | MSG_DONTWAIT)) <= 0) {
        errno = ECONNRESET;
        return -1;
    }
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return 0;
    if (n <= 0) { if (n == 0) errno = ECONNRESET; return -1; }
    if (!rl_hub_valid(m, (long)n)) { errno = EPROTO; return -1; }
    return 1;
}

static inline uint32_t rl_hub__seq(void) {
    static uint32_t s;
    if (++s == 0) s = 1;            /* 0 is the hub's "before any request" */
    return s;
}

/* Send a request and wait for its reply (samples and events that arrive first are dropped).
 * Returns the reply's status, or RL_HUB_E_TIMEOUT / RL_HUB_E_IO. */
static inline int rl_hub_call(int fd, rl_hub_msg *req, size_t len, rl_hub_msg *reply, int timeout_ms) {
    req->hdr.magic = RL_HUB_MAGIC;
    req->hdr.version = RL_HUB_VERSION;
    req->hdr.seq = rl_hub__seq();
    ssize_t w;
    do w = send(fd, req, len, MSG_NOSIGNAL); while (w < 0 && errno == EINTR);
    if (w != (ssize_t)len) {
        /* the hub may have refused us before reading anything (RL_HUB_E_FULL) and closed */
        if (rl_hub_recv(fd, reply, 100) > 0 && reply->hdr.type == RL_HUB_REPLY && reply->hdr.status < 0)
            return reply->hdr.status;
        return RL_HUB_E_IO;
    }
    struct timespec t0, t;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        clock_gettime(CLOCK_MONOTONIC, &t);
        long left = timeout_ms - ((t.tv_sec - t0.tv_sec) * 1000L + (t.tv_nsec - t0.tv_nsec) / 1000000L);
        if (left <= 0) return RL_HUB_E_TIMEOUT;
        int r = rl_hub_recv(fd, reply, (int)left);
        if (r < 0) return RL_HUB_E_IO;
        if (r == 0) continue;
        if ((reply->hdr.type == RL_HUB_REPLY || reply->hdr.type == RL_HUB_WELCOME) &&
            reply->hdr.seq == req->hdr.seq)
            return reply->hdr.status;
        /* seq 0: a refusal the hub sends before it read any request (full, not a hub message) */
        if (reply->hdr.type == RL_HUB_REPLY && reply->hdr.seq == 0 && reply->hdr.status < 0)
            return reply->hdr.status;
    }
}

/* Connect and say HELLO. Returns the socket (blocking, close-on-exec) or -1 with *status set:
 * RL_HUB_E_NOHUB (errno from connect), RL_HUB_E_VERSION (info->hub_pid = 0; the hub's version
 * is in *hub_version when given), RL_HUB_E_FULL, ... info may be NULL. */
static inline int rl_hub_open_v(const char *name, rl_hub_welcome *info, int *status, int *hub_version) {
    int st_dummy;
    if (!status) status = &st_dummy;
    struct sockaddr_un a;
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    if (rl_hub_socket_path(a.sun_path, sizeof a.sun_path) < 0) { errno = ENAMETOOLONG; *status = RL_HUB_E_NOHUB; return -1; }
    /* non-blocking connect: a hub that is stopped can't keep us waiting on a full backlog */
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) { *status = RL_HUB_E_IO; return -1; }
    if (connect(fd, (struct sockaddr *)&a, sizeof a) < 0) {
        int e = errno;
        close(fd);
        errno = e;
        *status = RL_HUB_E_NOHUB;
        return -1;
    }
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK);
    rl_hub_msg req, rep;
    memset(&req, 0, sizeof req);
    req.hdr.type = RL_HUB_HELLO;
    snprintf(req.u.hello.name, sizeof req.u.hello.name, "%s", name ? name : "");
    int st = rl_hub_call(fd, &req, sizeof(rl_hub_hdr) + sizeof(rl_hub_hello), &rep, 2000);
    if (st == RL_HUB_OK && rep.hdr.type != RL_HUB_WELCOME) st = RL_HUB_E_PROTO;
    if (st != RL_HUB_OK) {
        if (st == RL_HUB_E_VERSION && hub_version) *hub_version = rep.hdr.version;
        close(fd);
        *status = st;
        return -1;
    }
    if (info) *info = rep.u.welcome;
    *status = RL_HUB_OK;
    return fd;
}

static inline int rl_hub_open(const char *name, rl_hub_welcome *info, int *status) {
    return rl_hub_open_v(name, info, status, NULL);
}

static inline int rl_hub_request(int fd, int type, int topic) {
    rl_hub_msg req, rep;
    memset(&req, 0, sizeof req);
    req.hdr.type = (uint8_t)type;
    req.hdr.topic = (uint8_t)topic;
    return rl_hub_call(fd, &req, sizeof(rl_hub_hdr), &rep, 2000);
}

/* RL_HUB_OK, or RL_HUB_E_*. Subscribing twice is fine, so is unsubscribing what you don't have. */
static inline int rl_hub_subscribe(int fd, int topic) { return rl_hub_request(fd, RL_HUB_SUB, topic); }
static inline int rl_hub_unsubscribe(int fd, int topic) { return rl_hub_request(fd, RL_HUB_UNSUB, topic); }

/* Closing unsubscribes everything. */
static inline void rl_hub_close(int fd) {
    if (fd >= 0) close(fd);
}

/* IMU sample → degrees (ZYX). Verified on the goggles: +yaw = right, +pitch = up,
 * +roll = right ear down. Yaw has no fixed reference (it drifts): use it relative to a
 * moment you chose ("recenter"); pitch and roll are gravity-referenced. Needs -lm. */
static inline void rl_hub_imu_ypr(const rl_hub_imu *s, float *yaw, float *pitch, float *roll) {
    float w = s->w, x = s->x, y = s->y, z = s->z;
    float sp = 2.f * (w * y - z * x);
    if (sp > 1.f) sp = 1.f;
    if (sp < -1.f) sp = -1.f;
    const float deg = 180.f / 3.14159265358979f;
    *yaw = atan2f(2.f * (w * z + x * y), 1.f - 2.f * (y * y + z * z)) * deg;
    *pitch = asinf(sp) * deg;
    *roll = atan2f(2.f * (w * x + y * z), 1.f - 2.f * (x * x + y * y)) * deg;
}

#ifdef __cplusplus
}
#endif
#endif /* RL_HUB_H */

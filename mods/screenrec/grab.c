// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * Three ways to the same bytes. The GPU and the video decoder write past the CPU's caches, so what a cache holds of a
 * buffer is an old picture:
 *   PLAIN   mapped uncached (O_SYNC): always right, and slow, as nothing is fetched ahead
 *   CACHED  mapped cached, each line thrown out of the caches just before it is read. DC CIVAC is allowed to programs
 *           on arm64 Linux; it also writes a line back that is dirty, which nobody makes these
 *   READ    read(): where /dev/mem cannot be mapped
 * Which of the first two is quicker is the chip's business: grab_tune tries both on the real buffer.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#ifdef __aarch64__
#include <arm_neon.h>
#endif

#include "grab.h"
#include "rl_screenrec_contract.h"
#include "rlc.h"
#include "stream.h"

#define HELPERS (RL_SCREENREC_SLICES - 1)
#define PIECE 65536u                    /* what a thread takes at a time */
#define PART 4096u                      /* thrown out of the caches at a time */
#define MAPS 24
#define RANGES 8

enum { PLAIN, CACHED, READ, WAYS };
static const char *const WAY[WAYS] = { "uncached", "cached", "read" };

static struct {
    int fd[WAYS], way, up;
    struct { int way; uint64_t base; size_t len; uint8_t *p; } map[MAPS];
    unsigned evict;
    pthread_t t[HELPERS];
    int nt;
    char tuned[96];
    /* one job for all threads */
    pthread_mutex_t mu;
    pthread_cond_t go, done;
    unsigned round;
    int busy, quit;
    struct { const uint8_t *from; uint64_t at; uint8_t *to; size_t n; } r[RANGES];
    int nr;
    unsigned next, end;                 /* atomic, reset under mu while nobody works */
    unsigned at[HELPERS + 1];           /* the piece each thread is at; ~0: none */
    unsigned safe;                      /* all before it were copied when the buffer was last seen to be whole */
} G = { .mu = PTHREAD_MUTEX_INITIALIZER, .go = PTHREAD_COND_INITIALIZER, .done = PTHREAD_COND_INITIALIZER };

/* ---- one piece ---- */

static void copy(uint8_t *to, const uint8_t *from, size_t n)
{
#ifdef __aarch64__
    for (size_t i = 0; i < n; i += 64) vst1q_u8_x4(to + i, vld1q_u8_x4(from + i));
#else
    memcpy(to, from, n);
#endif
}

static void forget(const uint8_t *p, size_t n)
{
#ifdef __aarch64__
    for (size_t i = 0; i < n; i += GRAB_LINE) __asm__ volatile("dc civac, %0" : : "r"(p + i) : "memory");
    __asm__ volatile("dsb ish" : : : "memory");
#else
    (void)p; (void)n;
#endif
}

static int piece(int way, uint8_t *to, const uint8_t *from, uint64_t at, size_t n)
{
    if (way == PLAIN) copy(to, from, n);
    else if (way == CACHED) for (size_t i = 0; i < n; i += PART) {
        const size_t k = n - i < PART ? n - i : PART;
        forget(from + i, k);
        copy(to + i, from + i, k);
    } else for (size_t got = 0; got < n;) {
        const ssize_t k = pread(G.fd[PLAIN], to + got, n - got, (off_t)(at + got));
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) { if (!k) errno = EIO; return -1; }
        got += (size_t)k;
    }
    return 0;
}

static int look_again(int (*spoiled)(void *), void *ctx)
{
    unsigned all = __atomic_load_n(&G.next, __ATOMIC_SEQ_CST);
    for (int t = 0; t <= HELPERS; t++) {
        const unsigned at = __atomic_load_n(&G.at[t], __ATOMIC_SEQ_CST);
        if (at < all) all = at;
    }
    if (spoiled(ctx)) return 1;
    G.safe = all;
    return 0;
}

/* Pieces until there are none. Thread 0 asks `spoiled` now and then */
static int work(int me, int (*spoiled)(void *), void *ctx)
{
    uint64_t asked = stream_now();
    int r = 0;
    for (unsigned i;;) {
        /* first what cannot be too high, then the piece: nobody takes one of ours for copied */
        __atomic_store_n(&G.at[me], __atomic_load_n(&G.next, __ATOMIC_SEQ_CST), __ATOMIC_SEQ_CST);
        if ((i = __atomic_fetch_add(&G.next, 1, __ATOMIC_SEQ_CST)) >= __atomic_load_n(&G.end, __ATOMIC_RELAXED)) break;
        size_t at = (size_t)i * PIECE;
        int k = 0;
        for (; at >= ((G.r[k].n + PIECE - 1) & ~(size_t)(PIECE - 1)); k++) at -= (G.r[k].n + PIECE - 1) & ~(size_t)(PIECE - 1);
        const size_t n = G.r[k].n - at < PIECE ? G.r[k].n - at : PIECE;
        if (piece(G.way, G.r[k].to + at, G.r[k].from ? G.r[k].from + at : NULL, G.r[k].at + at, n)) r = -1;
        if (!r && spoiled && stream_now() - asked > RL_SCREENREC_LOOK_MS * 1000u) {
            r = look_again(spoiled, ctx);
            asked = stream_now();
        }
        if (r) __atomic_store_n(&G.end, 0, __ATOMIC_RELAXED);
    }
    if (!r) __atomic_store_n(&G.at[me], ~0u, __ATOMIC_SEQ_CST);
    return r;
}

static void *helper(void *arg)
{
    const int me = (int)(size_t)arg;
    unsigned seen = 0;
    pthread_mutex_lock(&G.mu);
    for (;;) {
        while (G.round == seen && !G.quit) pthread_cond_wait(&G.go, &G.mu);
        if (G.quit) break;
        seen = G.round;
        pthread_mutex_unlock(&G.mu);
        work(me, NULL, NULL);
        pthread_mutex_lock(&G.mu);
        if (!--G.busy) pthread_cond_signal(&G.done);
    }
    pthread_mutex_unlock(&G.mu);
    return NULL;
}

/* ---- the memory ---- */

static const uint8_t *mapped(int way, uint64_t at, size_t n)
{
    const uint64_t page = (uint64_t)sysconf(_SC_PAGESIZE), base = at & ~(page - 1);
    const size_t len = (size_t)((at - base + n + page - 1) & ~(page - 1));
    for (int i = 0; i < MAPS; i++) if (G.map[i].p && G.map[i].way == way && G.map[i].base == base && G.map[i].len == len) return G.map[i].p + (at - base);
    void *p = mmap(NULL, len, PROT_READ, MAP_SHARED, G.fd[way], (off_t)base);
    if (p == MAP_FAILED) return NULL;
    const unsigned i = G.evict++ % MAPS;        /* one call needs at most RANGES of them: never one of its own */
    if (G.map[i].p) munmap(G.map[i].p, G.map[i].len);
    G.map[i].way = way; G.map[i].base = base; G.map[i].len = len; G.map[i].p = p;
    return (uint8_t *)p + (at - base);
}

int grab(const grab_range *r, int n, unsigned *done, int (*spoiled)(void *), void *ctx)
{
    unsigned pieces = 0;
    if (n > RANGES) { errno = EINVAL; return -1; }
    for (int i = 0; i < n; i++) {
        const uint8_t *p = NULL;
        if (G.way != READ && !(p = mapped(G.way, r[i].from, r[i].n))) {
            rlc_log('W', "screenrec", "cannot map the screen's memory (%s): reading it", strerror(errno));
            G.way = READ;
        }
        G.r[i].from = p; G.r[i].at = r[i].from; G.r[i].to = r[i].to; G.r[i].n = r[i].n;
        pieces += (unsigned)((r[i].n + PIECE - 1) / PIECE);
    }
    if (G.way == READ) for (int i = 0; i < n; i++) G.r[i].from = NULL;
    pthread_mutex_lock(&G.mu);
    G.nr = n;
    G.next = G.safe = *done; G.end = pieces;
    for (int t = 0; t <= HELPERS; t++) G.at[t] = t <= G.nt ? *done : ~0u;
    G.busy = G.nt;
    G.round++;
    pthread_cond_broadcast(&G.go);
    pthread_mutex_unlock(&G.mu);
    int k = work(0, spoiled, ctx), e = errno;
    pthread_mutex_lock(&G.mu);
    while (G.busy) pthread_cond_wait(&G.done, &G.mu);
    if (!k && !G.end) { k = -1; e = EIO; }      /* a helper could not read */
    pthread_mutex_unlock(&G.mu);
    if (!k && spoiled(ctx)) k = 1;
    *done = k ? G.safe : pieces;
    errno = e;
    return k;
}

/* ---- the quicker way ---- */

static sigjmp_buf g_ill;
static void on_ill(int s) { (void)s; siglongjmp(g_ill, 1); }
static int may_forget(void)             /* a kernel could forbid the instruction */
{
    static uint8_t line[2 * GRAB_LINE];
    struct sigaction a = { .sa_handler = on_ill }, old;
    volatile int ok = 0;
    sigaction(SIGILL, &a, &old);
    if (!sigsetjmp(g_ill, 1)) { forget(line, sizeof line); ok = 1; }
    sigaction(SIGILL, &old, NULL);
    return ok;
}

/* On a part of the buffer, so that it fits between two pictures of an animation; the best of two each */
int grab_tune(const grab_range *r, uint8_t *scratch, int (*spoiled)(void *), void *ctx)
{
    if (G.way == READ || G.fd[CACHED] < 0 || !may_forget()) return 1;
    const size_t n = r->n < GRAB_SAMPLE ? r->n : GRAB_SAMPLE;
    const uint64_t from = r->from + ((r->n - n) / 2 & ~(uint64_t)(GRAB_LINE - 1));
    const int was = G.way;
    unsigned us[2] = { ~0u, ~0u };
    int bad = 0;
    for (int i = 0; i < 4 && !bad; i++) {
        const grab_range part = { .from = from, .to = scratch + (size_t)(i & 1) * GRAB_SAMPLE, .n = n };
        unsigned done = 0;
        G.way = i & 1 ? CACHED : PLAIN;
        const uint64_t t = stream_now();
        bad = grab(&part, 1, &done, spoiled, ctx);
        const unsigned took = (unsigned)(stream_now() - t) + 1;
        if (took < us[i & 1]) us[i & 1] = took;
        if (G.way == READ) { G.way = i & 1 ? PLAIN : READ; return 1; }
    }
    G.way = was;
    if (bad) return 0;
    const int same = !memcmp(scratch, scratch + GRAB_SAMPLE, n);
    G.way = same && us[CACHED] < us[PLAIN] / 5 * 4 ? CACHED : PLAIN;
    snprintf(G.tuned, sizeof G.tuned, "%s (uncached %u MB/s, cached %u MB/s%s)", WAY[G.way], (unsigned)(n / us[PLAIN]),
             (unsigned)(n / us[CACHED]), same ? "" : ", not the same");
    return 1;
}

const char *grab_way(void) { return G.way != READ && G.tuned[0] ? G.tuned : WAY[G.way]; }

/* ---- */

int grab_start(void)
{
    char p[RLC_PATH_MAX];
    rlc_path(p, sizeof p, RL_PATH_DEV_MEM);
    G.way = PLAIN;
    G.tuned[0] = 0;
    G.quit = 0; G.busy = 0; G.round = 0; G.nt = 0;
    if ((G.fd[PLAIN] = open(p, O_RDONLY | O_SYNC | O_CLOEXEC)) < 0) return -1;
    G.fd[CACHED] = open(p, O_RDONLY | O_CLOEXEC);
    while (G.nt < HELPERS && !pthread_create(&G.t[G.nt], NULL, helper, (void *)(size_t)(G.nt + 1))) G.nt++;
    return 0;
}

void grab_stop(void)
{
    pthread_mutex_lock(&G.mu);
    G.quit = 1;
    pthread_cond_broadcast(&G.go);
    pthread_mutex_unlock(&G.mu);
    for (int i = 0; i < G.nt; i++) pthread_join(G.t[i], NULL);
    for (int i = 0; i < MAPS; i++) if (G.map[i].p) { munmap(G.map[i].p, G.map[i].len); G.map[i].p = NULL; }
    close(G.fd[PLAIN]);
    if (G.fd[CACHED] >= 0) close(G.fd[CACHED]);
}

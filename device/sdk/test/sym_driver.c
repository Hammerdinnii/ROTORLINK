/*
 * Host test driver for device/sdk/rl_sym.h on glibc.
 * argv: <path/to/liblocal_a.so> <path/to/liblocal_b.so>
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

#include "rl_sym.h"

typedef int (*int_fn)(void);

/* Exported by the test binary (built with -rdynamic) to simulate an LD_PRELOAD interposer. */
__attribute__((visibility("default"))) int rl_test_interposed(void) { return 100; }

#define CHECK(cond, msg) do { \
    if (!(cond)) { fprintf(stderr, "FAIL (%s:%d): %s\n", __FILE__, __LINE__, msg); return 1; } \
} while (0)

typedef struct {
    void *expect_a;
    void *expect_b;
    int ok;
} thr_arg;

static void *thr_worker(void *arg) {
    thr_arg *t = (thr_arg *)arg;
    t->ok = 1;
    for (int i = 0; i < 64; i++) {
        if (rl_sym("rl_test_only_a") != t->expect_a) t->ok = 0;
        if (rl_sym("rl_test_only_b") != t->expect_b) t->ok = 0;
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s <lib_a.so> <lib_b.so> [preceding libraries...]\n", argv[0]); return 2; }

    /* Global fast path: standard dlsym(RTLD_DEFAULT) resolves without fallback. */
    rl_sym_test_reset();
    void *p_strlen = rl_sym("strlen");
    CHECK(p_strlen != NULL && p_strlen == dlsym(RTLD_DEFAULT, "strlen"), "global strlen");
    CHECK(rl_sym_test_noload_hits() == 0 && rl_sym_test_dynsym_hits() == 0, "global fast path no fallback");

    /* Lookup before dlopen must return NULL and not cache the miss. */
    CHECK(rl_sym("rl_test_only_a") == NULL, "miss before dlopen");

    for (int i = 3; i < argc; i++)
        CHECK(dlopen(argv[i], RTLD_NOW | RTLD_LOCAL), "load preceding library");
    void *ha = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    CHECK(ha != NULL, "dlopen lib_a RTLD_LOCAL");
    void *real_a = dlsym(ha, "rl_test_only_a");
    void *real_data_a = dlsym(ha, "rl_test_data_a");
    void *real_shared_a = dlsym(ha, "rl_test_shared");
    void *real_interp_a = dlsym(ha, "rl_test_interposed");
    CHECK(real_a && real_data_a && real_shared_a && real_interp_a, "direct dlsym on lib_a");
    CHECK(dlsym(RTLD_DEFAULT, "rl_test_only_a") == NULL, "RTLD_DEFAULT must fail for RTLD_LOCAL lib_a");
    CHECK(dlsym(RTLD_NEXT, "rl_test_interposed") == NULL, "RTLD_NEXT must fail for RTLD_LOCAL lib_a");

    /* 1. NOLOAD path + cache + no promotion to RTLD_GLOBAL. */
    rl_sym_test_reset();
    void *got = rl_sym("rl_test_only_a");
    CHECK(got == real_a && ((int_fn)got)() == 111, "rl_sym via NOLOAD");
    CHECK(rl_sym_test_noload_hits() == 1 && rl_sym_test_dynsym_hits() == 0, "resolved via NOLOAD");
    CHECK(dlsym(RTLD_DEFAULT, "rl_test_only_a") == NULL, "NOLOAD must not promote RTLD_LOCAL to RTLD_GLOBAL");
    CHECK(rl_sym("rl_test_only_a") == real_a && rl_sym_test_cache_hits() == 1 && rl_sym_test_noload_hits() == 1,
          "second lookup hits cache");
    int *dp = (int *)rl_sym("rl_test_data_a");
    CHECK(dp == real_data_a && *dp == 42, "data symbol via NOLOAD");

    /* 2. Raw ELF dynsym fallback (DT_GNU_HASH), forced by test hook. */
    rl_sym_test_reset();
    rl_sym_test_set_no_noload(1);
    got = rl_sym("rl_test_only_a");
    CHECK(got == real_a && ((int_fn)got)() == 111, "rl_sym via raw dynsym (DT_GNU_HASH)");
    CHECK(rl_sym_test_noload_hits() == 0 && rl_sym_test_dynsym_hits() == 1, "resolved via dynsym");
    dp = (int *)rl_sym("rl_test_data_a");
    CHECK(dp == real_data_a && *dp == 42, "data symbol via raw dynsym");
    CHECK(rl_sym("rl_test_no_such_symbol") == NULL, "missing symbol returns NULL");

    /* 3. Raw ELF dynsym fallback (DT_HASH / SysV) on both lib_a (gnu hash disabled) and lib_b (SysV-only). */
    rl_sym_test_reset();
    rl_sym_test_set_no_noload(1);
    rl_sym_test_set_no_gnu_hash(1);
    got = rl_sym("rl_test_only_a");
    CHECK(got == real_a && rl_sym_test_dynsym_hits() == 1, "rl_sym via DT_HASH on lib_a");

    void *hb = dlopen(argv[2], RTLD_NOW | RTLD_LOCAL);
    CHECK(hb != NULL, "dlopen lib_b RTLD_LOCAL");
    void *real_b = dlsym(hb, "rl_test_only_b");
    void *real_shared_b = dlsym(hb, "rl_test_shared");
    CHECK(real_b && real_shared_b, "direct dlsym on lib_b");
    CHECK(dlsym(RTLD_DEFAULT, "rl_test_only_b") == NULL, "RTLD_DEFAULT must fail for RTLD_LOCAL lib_b");

    rl_sym_test_reset();
    rl_sym_test_set_no_noload(1);
    got = rl_sym("rl_test_only_b");
    CHECK(got == real_b && ((int_fn)got)() == 222 && rl_sym_test_dynsym_hits() == 1,
          "rl_sym via DT_HASH on SysV-only lib_b");

    rl_sym_test_reset();
    CHECK(dlsym(hb, "rl_test_only_a") == real_a, "B resolves through its dependency A");
    CHECK(!rl_sym_next("rl_test_only_a", real_shared_a), "next must exclude A through B");

    /* 4. rl_sym_next: exe interposer -> lib_a (NOLOAD and raw dynsym), and lib_a -> lib_b. */
    CHECK(rl_test_interposed() == 100, "exe interposer returns 100");
    rl_sym_test_reset();
    got = rl_sym_next("rl_test_interposed", (const void *)rl_test_interposed);
    CHECK(got == real_interp_a && ((int_fn)got)() == 200 && rl_sym_test_noload_hits() == 1,
          "rl_sym_next exe->lib_a via NOLOAD");
    CHECK(rl_sym("rl_test_shared") == real_shared_a, "rl_sym returns first definition (lib_a)");
    got = rl_sym_next("rl_test_shared", real_shared_a);
    CHECK(got == real_shared_b && ((int_fn)got)() == 20, "rl_sym_next lib_a->lib_b via NOLOAD");

    rl_sym_test_reset();
    rl_sym_test_set_no_noload(1);
    got = rl_sym_next("rl_test_interposed", (const void *)rl_test_interposed);
    CHECK(got == real_interp_a && ((int_fn)got)() == 200 && rl_sym_test_dynsym_hits() == 1,
          "rl_sym_next exe->lib_a via raw dynsym");
    got = rl_sym_next("rl_test_shared", real_shared_a);
    CHECK(got == real_shared_b && ((int_fn)got)() == 20 && rl_sym_test_dynsym_hits() == 2,
          "rl_sym_next lib_a->lib_b via raw dynsym");

    /* 5. Concurrent lookups from multiple threads. */
    rl_sym_test_reset();
    rl_sym_test_set_no_noload(1);
    pthread_t th[4];
    thr_arg args[4];
    for (int i = 0; i < 4; i++) {
        args[i].expect_a = real_a;
        args[i].expect_b = real_b;
        args[i].ok = 0;
        CHECK(pthread_create(&th[i], NULL, thr_worker, &args[i]) == 0, "pthread_create");
    }
    for (int i = 0; i < 4; i++) {
        pthread_join(th[i], NULL);
        CHECK(args[i].ok, "concurrent thread lookups");
    }

    /* Global A wins a caller-relative lookup, but the anchor is inside A. */
    rl_sym_test_reset();
    void *global_a = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
    CHECK(global_a && dlsym(RTLD_NEXT, "rl_test_shared") == real_shared_a, "global A");
    CHECK(rl_sym_next("rl_test_shared", real_a) == real_shared_b, "external anchor skips global A");
    dlclose(global_a);
    dlclose(hb);
    dlclose(ha);
    printf("rl_sym ok\n");
    return 0;
}

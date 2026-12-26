/*
 * rl.h — the ROTORLINK mod SDK. The only header a mod includes.
 *
 * A mod that runs inside dji_glasses is a shared library built against bionic
 * (Android NDK, API 28). It must:
 *   - declare itself with RL_MOD("<id>");
 *   - export `int rl_mod_init(const rl_host *host)` with default visibility (mods
 *     build with -fvisibility=hidden), called once by the loader,
 *     in preload order, before dji_glasses' main();
 *   - not use constructors for setup (their order relative to the loader is not
 *     defined); do everything in rl_mod_init;
 *   - keep hooks fast: they run on the UI's threads.
 *
 * Everything else (logging, config, paths, the menu, the display) goes through
 * the rl_host table, so mods never hard-code device paths.
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RL_H
#define RL_H

#include "rl_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Declare the mod: id and SDK version, read by the loader with dlsym. */
#define RL_MOD(id_) \
    __attribute__((visibility("default"))) const char rl_mod_id[] = id_; \
    __attribute__((visibility("default"))) const int rl_mod_sdk_major = RL_SDK_MAJOR; \
    __attribute__((visibility("default"))) const int rl_mod_sdk_minor = RL_SDK_MINOR; \
    __attribute__((visibility("default"))) const int rl_mod_sdk_patch = RL_SDK_PATCH

/* Log levels */
#define RL_DEBUG 'D'
#define RL_INFO  'I'
#define RL_WARN  'W'
#define RL_ERROR 'E'

/* Path kinds for rl_host.path() */
enum rl_path_kind {
    RL_PATH_KIND_RUN = 1,    /* run/<mod>/    cleared on every start, RAM-like scratch */
    RL_PATH_KIND_DATA = 2,   /* data/<mod>/   user data, survives updates */
    RL_PATH_KIND_CONFIG = 3, /* config/<mod>.conf  key=value settings (read with cfg_get) */
    RL_PATH_KIND_FILES = 4,  /* the mod's installed files (read-only, /vendor) */
};

typedef struct rl_host {
    const char *sdk;         /* RL_SDK_VERSION of the loader */
    const char *mod_id;      /* this mod's id */

    /* Append one line to the shared ring log. Rate-limited; never blocks long. */
    void (*log)(char level, const char *component, const char *fmt, ...)
        __attribute__((format(printf, 3, 4)));

    /* Read config key of `mod` (NULL = this mod): the stored value, checked against the mod's
     * config in mod.json (an unknown choice or a bad number gives the default, numbers stay in
     * their range), or the default when it is not set. Returns length, or -1 if the key is
     * neither set nor in the schema. Reads the file each time: call it when the value is used. */
    int (*cfg_get)(const char *mod, const char *key, char *out, int outlen);

    /* Absolute path for `kind` of `mod` (NULL = this mod). Returns length or -1. */
    int (*path)(int kind, const char *mod, char *out, int outlen);

    /* Service registry: core modules register versioned APIs, mods look them up.
     * get() returns NULL when the service is missing or its version is older. */
    int (*service_register)(const char *name, int version, const void *api);
    const void *(*service_get)(const char *name, int version);

    /* Read several effective values from one config-file revision. Each output
     * points to an outlen-byte buffer. Returns 0, or -1 if a key is unavailable. */
    int (*cfg_get_many)(const char *mod, int count, const char *const *keys,
                        char *const *out, int outlen);
} rl_host;

/* Every mod exports this. Return 0 on success, negative on failure (logged;
 * the mod counts as not loaded and the start is reported unhealthy). */
int rl_mod_init(const rl_host *host);

/* Optional: called when this mod's settings (RL_CHANGED_CONFIG) or the files in its data folder
 * (RL_CHANGED_DATA: added, replaced or removed) changed, by the app, the CLI or the goggles'
 * settings screen. Runs on the loader's watcher thread, never the UI thread; a few hundred ms
 * after the change. */
#define RL_CHANGED_CONFIG 1
#define RL_CHANGED_DATA 2
void rl_mod_changed(int what);

#define RL_LOG(h, lvl, ...) ((h)->log((lvl), (h)->mod_id, __VA_ARGS__))

/* ---- core.menu ------------------------------------------------------- */

#define RL_SERVICE_MENU "menu"
#define RL_MENU_VERSION 1

typedef struct rl_menu_item {
    const char *id;          /* unique key */
    const char *label;       /* first line */
    const char *subtitle;    /* second line or NULL */
    const char *icon_path;   /* NC01 RGBA icon file or NULL */
    void (*on_select)(void *ctx);
    void *ctx;
    int priority;            /* lower = higher up */
} rl_menu_item;

typedef struct rl_menu_api {
    /* Add or replace an entry (by id). Copied; strings may be temporary. */
    int (*add)(const rl_menu_item *item);
    int (*remove)(const char *id);
} rl_menu_api;

/* ---- core.display ---------------------------------------------------- */

#define RL_SERVICE_DISPLAY "display"
#define RL_DISPLAY_VERSION 3

typedef struct rl_display_api {
    unsigned long (*frames)(void);   /* frames the GUI pushed since start */
    int (*gui_plane)(void);          /* GUI plane id, -1 until the first frame */
    int (*gui_hidden)(void);         /* 1 while an app hides the GUI (its lease at alpha 0) */
    /* Version 2. Run fn(arg) once on the UI's own thread (Embedded Wizard is not thread-safe:
     * DJI's widget objects may only be touched there), soon: between two batches of the UI's
     * signals. From any thread; fn must not block. 0 = queued, -1 = queue full. */
    int (*ui_post)(void (*fn)(void *arg), void *arg);
    /* Version 3. UI thread only: 1 while the overlay card is on the screen (not under a menu, the quick bar or a popup). */
    int (*overlay_shown)(void);
} rl_display_api;

#ifdef __cplusplus
}
#endif
#endif /* RL_H */

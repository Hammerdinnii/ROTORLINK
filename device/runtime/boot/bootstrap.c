/* Boot start of the flat layout (Goggles N3): /vendor/rl_bootstrap.so, preloaded from
 * /vendor/rl_boot.rc into the stock dji_services_exec binary /system/bin/dji_glasses. init's
 * existing transition puts that in u:r:dji_services:s0, which none of our own files could enter
 * (they are vendor_file); the constructor then replaces the process with `rld boot`. Only the
 * service in our rc carries the RL_RL_BOOT marker: any other dji_glasses runs normally.
 * SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "rl_contract.h"

__attribute__((constructor)) static void rl_boot_bootstrap(void) {
    const char *boot = getenv("RL_RL_BOOT");
    if (!boot || !*boot) return;
    /* rld's children must not inherit either */
    unsetenv("LD_PRELOAD");
    unsetenv("RL_RL_BOOT");
    execl(RL_FLAT_RLD, "rld", "boot", (char *)NULL);
    dprintf(2, "rl_bootstrap: exec %s: %s\n", RL_FLAT_RLD, strerror(errno));
    _exit(127);
}

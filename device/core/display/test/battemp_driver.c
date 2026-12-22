/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* battemp.h: each line is a log to look at; prints what the pill would show. */
#include "battemp.h"

int main(void) {
    char line[4096];
    battemp b = {0};
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        battemp_look(&b, line);
        if (b.known) printf("%d\n", b.celsius);
        else printf("none\n");
    }
    return 0;
}

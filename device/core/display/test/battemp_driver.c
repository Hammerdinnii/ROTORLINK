/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* battemp.h: each line is a log to look at, or C or F for the unit from here on; prints what the
 * pill would show. */
#include "battemp.h"

int main(void) {
    char line[4096];
    battemp b = {0};
    int unit = 'C';
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        if (!strcmp(line, "C") || !strcmp(line, "F")) unit = line[0];
        else battemp_look(&b, line);
        if (b.known) printf("%d\n", battemp_degrees(&b, unit));
        else printf("none\n");
    }
    return 0;
}

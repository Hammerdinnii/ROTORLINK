/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* temps.h: each line is a log to look at, or C or F for the unit from here on; prints what the
 * battery's and the chip's pill would show. */
#include "temps.h"

int main(void) {
    char line[4096];
    temps_value v[TEMPS] = {0};
    int unit = 'C';
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        if (!strcmp(line, "C") || !strcmp(line, "F")) unit = line[0];
        else temps_look(v, line);
        for (int i = 0; i < TEMPS; i++) {
            if (v[i].known) printf("%d", temps_degrees(&v[i], unit));
            else printf("none");
            putchar(i + 1 < TEMPS ? ' ' : '\n');
        }
    }
    return 0;
}

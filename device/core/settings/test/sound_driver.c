/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>

#include "../../display/uisound.h"
#include "rlc.h"

static int play(unsigned int id, const char *wav, bool sync, unsigned int count) {
    (void)id; (void)sync; (void)count;
    putchar(!strcmp(wav, "15-MoveFocus.wav") ? 'm' : !strcmp(wav, "4-Back.wav") ? 'b' : 's');
    return 1;
}

int main(int argc, char **argv) {
    assert(argc == 2 || argc == 3);
    char path[RLC_PATH_MAX];
    rlc_join(path, sizeof path, RL_PATH_RUN, RL_FILE_UI_SOUND_SOCKET);
    int fd = ui_sound_open(path);
    assert(fd >= 0);
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) {
        if (argc == 3) execl(argv[1], argv[1], argv[2], (char *)NULL);
        else execl(argv[1], argv[1], (char *)NULL);
        _exit(127);
    }
    int status;
    for (;;) {
        assert(ui_sound_poll(fd, play) == 0);
        pid_t done = waitpid(pid, &status, WNOHANG);
        assert(done >= 0);
        if (done == pid) break;
        usleep(5000);
    }
    assert(ui_sound_poll(fd, play) == 0);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    close(fd);
    return 0;
}

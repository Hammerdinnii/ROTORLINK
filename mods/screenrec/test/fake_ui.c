// SPDX-License-Identifier: AGPL-3.0-or-later
/*
 * The goggles' UI in an animation, for screenrec.test.ts: fake_ui <root> <w> <h> <fps> <pictures> <reg offset>
 *
 * Two buffers in <root>/dev/mem at 4 and 12 MB, drawn in turn: picture n is one colour all over, but the buffer is
 * cleared first and then filled from top to bottom, for most of the time there is until the next one, as the goggles'
 * UI was seen to do. The planes' text names the new buffer at once and the registers a little later. A copy that is not
 * whole has two colours or black in it. Prints when each picture was shown (ms). `reg offset`: what the text's address
 * is off by, so that only the registers have the right one.
 */
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

static const char *root;
static int w, h;

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (double)t.tv_sec * 1e3 + (double)t.tv_nsec / 1e6; }
static void until(double t) { for (double d; (d = t - now()) > 0;) usleep(d > 1 ? (useconds_t)(d * 900) : 100); }

static void put(const char *name, const char *text)
{
    char a[512], b[520];
    snprintf(a, sizeof a, "%s/proc/display/%s", root, name);
    snprintf(b, sizeof b, "%s.new", a);
    FILE *f = fopen(b, "w");
    if (!f || fputs(text, f) < 0 || fclose(f) || rename(b, a)) exit(1);
}

int main(int c, char **a)
{
    static char t[4096];
    static const uint64_t AT[2] = { 4 << 20, 12 << 20 };
    if (c != 7) return 2;
    root = a[1]; w = atoi(a[2]); h = atoi(a[3]);
    const double each = 1e3 / atof(a[4]);
    const int n = atoi(a[5]), off = atoi(a[6]);
    snprintf(t, sizeof t, "%s/dev/mem", root);
    const int fd = open(t, O_RDWR | O_CREAT, 0644);
    if (fd < 0 || ftruncate(fd, 24 << 20)) return 1;
    uint8_t *mem = mmap(NULL, 24 << 20, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mem == MAP_FAILED) return 1;
    double next = now();
    for (int i = 0; i < n; i++) {
        uint32_t *p = (uint32_t *)(mem + AT[i & 1]);
        const size_t all = (size_t)w * (size_t)h;
        const uint32_t v = 0xff000000u | (uint32_t)(40 + 23 * (i % 9)) << 16 | (uint32_t)(60 + 37 * (i % 5)) << 8 | (uint32_t)(50 + 29 * (i % 7));
        memset(p, 0, 4 * all);
        for (int k = 0; k < 16; k++) {
            for (size_t x = all * (size_t)k / 16; x < all * (size_t)(k + 1) / 16; x++) p[x] = v;
            until(next - each + each * 0.8 * (k + 1) / 16);
        }
        until(next);
        next = (next > now() - each ? next : now()) + each;
        snprintf(t, sizeof t, "VOP 0 - vop_lcdc0:\n\tplane 4 - video:\n\t\tstatus   : user disabled, actually disabled, src: offline\n\t\tframe    : no input frame\n"
                 "\tplane 5 - gfx0:\n\t\tstatus   : user enabled, actually enabled, src: offline\n\t\tframe    : res: %dx%d, fmt: argb8888, idx: 0, phy: 0x%llx\n"
                 "\t\tblending : pos: 0-0, order: 1, alpha: pixel, alg: 0\nVOP 1 - vop_lcdc1:\n", w, h, (unsigned long long)AT[i & 1] + (unsigned)off);
        put("plane", t);
        printf("%.1f\n", now());
        fflush(stdout);
        usleep(1000);
        snprintf(t, sizeof t, "====vop_id: 0====\n{\n\t\"frame_fmt0_hactive\" : %d ,\n\t\"frame_fmt0_vactive\" : %d ,\n\t\"gfx_res_hsize\" : [ %d,0] ,\n\t\"gfx_res_vsize\" : [ %d,0] ,\n"
                 "\t\"gfx_rd_y_y_addr_addr\" : [ %llu,0] ,\n\t\"gfx_y_stride_stride\" : [ %d,0] ,\n\t\"gfx_alg_alpha\" : [ 255,255] ,\n}\n====vop_id: 1====\n",
                 w, h, w, h, (unsigned long long)AT[i & 1] / 16, 4 * w);
        put("regcfg", t);
    }
    return 0;
}

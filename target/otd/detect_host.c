/* detect_host: host harness of detect.c (tools/tests/test_otd_detect.py, tools/otd_detect_compare.py).
 *   detect_host <period_ns> <ch1.raw> [<ch2.raw>] [repeat]     raw files: 4064 int8 samples
 * Prints one JSON object with the ranked cards and the time one analysis took (host time, for comparison only). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "detect.h"
int detect_dbg_chan(int ch, int *lo2, int *hi2, int *noise16, int *bimodal, int *init, const int **t);

static int read_raw(const char *path, signed char *buf)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    size_t n = fread(buf, 1, DET_N, f);
    fclose(f);
    return n == DET_N ? 0 : -1;
}

static void js(const char *s)
{
    putchar('"');
    for (; *s; s++) {
        if (*s == '"' || *s == '\\') { putchar('\\'); putchar(*s); }
        else if ((unsigned char)*s < 32) printf("\\u%04x", (unsigned char)*s);
        else putchar(*s);
    }
    putchar('"');
}

int main(int argc, char **argv)
{
    static signed char a[DET_N], b[DET_N];
    static struct det_result r;
    if (argc < 3) { fprintf(stderr, "usage: detect_host period_ns ch1.raw [ch2.raw] [repeat]\n"); return 2; }
    unsigned period = (unsigned)atoi(argv[1]);
    if (read_raw(argv[2], a)) { fprintf(stderr, "cannot read %s\n", argv[2]); return 2; }
    int have2 = argc > 3 && strcmp(argv[3], "-") != 0;
    if (have2 && read_raw(argv[3], b)) { fprintf(stderr, "cannot read %s\n", argv[3]); return 2; }
    int rep = argc > 4 ? atoi(argv[4]) : 1;
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (int i = 0; i < rep; i++) detect_analyze(a, have2 ? b : 0, period, &r);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double us = ((t1.tv_sec - t0.tv_sec) * 1e9 + (t1.tv_nsec - t0.tv_nsec)) / 1e3 / rep;
    printf("{\"period_ns\": %u, \"us\": %.0f, \"best\": %d, \"best_score\": %d, \"ch1_mid\": %d, \"cards\": [", period, us, r.best, r.best_score, r.ch1_mid);
    for (int i = 0; i < r.n; i++) {
        const struct det_card *c = &r.c[i];
        printf("%s{\"kind\": %d, \"bus\": %d, \"valid\": %d, \"conf\": %d, \"rank\": %d, \"score\": %d, \"partial\": %d, \"src\": %d, "
               "\"rate\": %u, \"bit_ns\": %u, \"rate2\": %u, \"id\": %d, \"tb_hint\": %d, \"slope\": %d, \"level\": %d, \"title\": ",
               i ? ", " : "", c->kind, c->bus, c->valid, c->conf, c->rank, c->score, c->partial, c->src, c->rate, c->bit_ns, c->rate2, c->id,
               c->tb_hint, c->slope, c->level);
        js(c->title); printf(", \"l1\": "); js(c->l1); printf(", \"l2\": "); js(c->l2); printf("}");
    }
    printf("], \"chan\": [");
    for (int ch = 0; ch < 3; ch++) {
        int lo2, hi2, nz, bim, init;
        const int *t;
        int n = detect_dbg_chan(ch, &lo2, &hi2, &nz, &bim, &init, &t);
        printf("%s{\"lo2\": %d, \"hi2\": %d, \"noise16\": %d, \"bimodal\": %d, \"init\": %d, \"edges\": [", ch ? ", " : "", lo2, hi2, nz, bim, init);
        for (int i = 0; i < n; i++) printf("%s%d", i ? "," : "", t[i]);
        printf("]}");
    }
    printf("]}\n");
    return 0;
}

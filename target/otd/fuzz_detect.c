/* fuzz_detect: host driver of detect.c for the sanitizer build (tools/otd_fuzz.py, make host-asan).
 *   fuzz_detect <records.bin>
 * records.bin: records of 8133 bytes = period_ns u32 LE | have_ch2 u8 | ch1 4064 int8 | ch2 4064 int8.
 * Every record goes through detect_analyze(); the output is the number of records and a checksum of the results.
 *   fuzz_detect <records.bin> -t   also prints the time of the slowest record and the median (host time: the slow inputs, not absolute values;
 *                                  build without the sanitizers for that: gcc -O2 -I. -o fuzz_detect fuzz_detect.c detect.c) */
#include <stdio.h>
#include <string.h>
#include <time.h>
#include "detect.h"

#define REC (4 + 1 + 2 * DET_N)

int main(int argc, char **argv)
{
    static unsigned char buf[REC];
    static struct det_result r;
    if (argc < 2) { fprintf(stderr, "usage: fuzz_detect records.bin\n"); return 2; }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { fprintf(stderr, "cannot read %s\n", argv[1]); return 2; }
    unsigned long n = 0, sum = 0, nt = 0;
    int timing = argc > 2 && !strcmp(argv[2], "-t");
    static double tm[200000];
    double tmax = 0;
    unsigned long imax = 0;
    while (fread(buf, 1, REC, f) == REC) {
        struct timespec t0, t1;
        clock_gettime(CLOCK_MONOTONIC, &t0);
        unsigned period = buf[0] | (buf[1] << 8) | (buf[2] << 16) | ((unsigned)buf[3] << 24);
        detect_analyze((const signed char *)(buf + 5), buf[4] ? (const signed char *)(buf + 5 + DET_N) : 0, period, &r);
        clock_gettime(CLOCK_MONOTONIC, &t1);
        double us = (t1.tv_sec - t0.tv_sec) * 1e6 + (t1.tv_nsec - t0.tv_nsec) / 1e3;
        if (timing && nt < 200000) tm[nt++] = us;
        if (us > tmax) { tmax = us; imax = n; }
        sum = sum * 31 + (unsigned long)(r.n + 7 * r.best + r.best_score + r.ch1_mid);
        for (int i = 0; i < r.n; i++) {
            const struct det_card *c = &r.c[i];
            if (strlen(c->title) >= sizeof c->title || strlen(c->l1) >= sizeof c->l1 || strlen(c->l2) >= sizeof c->l2) { fprintf(stderr, "unterminated text\n"); return 1; }
            sum = sum * 31 + (unsigned long)(c->kind + c->conf + c->rank);
        }
        n++;
    }
    fclose(f);
    printf("%lu %lu\n", n, sum);
    if (timing && nt) {
        for (unsigned long i = 1; i < nt; i++) { double x = tm[i]; unsigned long j = i; while (j && tm[j - 1] > x) { tm[j] = tm[j - 1]; j--; } tm[j] = x; }
        printf("median %.0f us, p99 %.0f us, slowest %.0f us (record %lu)\n", tm[nt / 2], tm[nt * 99 / 100], tmax, imax);
    }
    return 0;
}

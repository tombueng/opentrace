/* busview_host: host harness of busdec.c (tools/tests/test_otd_busview.py).
 *   busview_host <period_ns> <ch1.raw> [<ch2.raw>|-] [kind]
 * Recognises the record (detect.c), decodes the best bus card (or the card of the given det_kind) and prints the events, bits and the
 * deviation of the reconstructed curve as JSON. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "busview.h"

static int read_raw(const char *path, signed char *buf)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    size_t n = fread(buf, 1, DET_N, f);
    fclose(f);
    return n == DET_N ? 0 : -1;
}

int main(int argc, char **argv)
{
    static signed char a[DET_N], b[DET_N];
    static struct det_result r;
    static struct bv_model m;
    if (argc < 3) { fprintf(stderr, "usage: busview_host period_ns ch1.raw [ch2.raw|-] [kind]\n"); return 2; }
    unsigned period = (unsigned)atoi(argv[1]);
    if (read_raw(argv[2], a)) return 2;
    int have2 = argc > 3 && strcmp(argv[3], "-") != 0;
    if (have2 && read_raw(argv[3], b)) return 2;
    int want = argc > 4 ? atoi(argv[4]) : 0;
    detect_analyze(a, have2 ? b : 0, period, &r);
    const struct det_card *c = 0;
    for (int i = 0; i < r.n; i++) if (r.c[i].bus && (!want || r.c[i].kind == want)) { c = &r.c[i]; break; }
    if (!c) { printf("{\"card\": null}\n"); return 0; }
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int n = 0;
    int loops = getenv("BV_LOOPS") ? atoi(getenv("BV_LOOPS")) : 20;
    struct bv_opts opt = {0, (unsigned char)(getenv("BV_WS") ? atoi(getenv("BV_WS")) : 0), (unsigned short)(getenv("BV_WSLEN") ? atoi(getenv("BV_WSLEN")) : 0)};
    for (int i = 0; i < loops; i++) n = bvd_decode(&m, a, have2 ? b : 0, period, c, &opt);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double us = ((t1.tv_sec - t0.tv_sec) * 1e9 + (t1.tv_nsec - t0.tv_nsec)) / 1e3 / (loops ? loops : 1);
    int mism[2], tot[2];
    bvd_recon_error(&m, a, have2 ? b : a, mism, tot);
    if (getenv("BV_RECON")) {  /* rebuilt curve of both lanes as raw files */
        static signed char o[2][DET_N];
        bvd_recon(&m, o[0], o[1]);
        FILE *f = fopen(getenv("BV_RECON"), "wb");
        if (f) { fwrite(o, 1, sizeof o, f); fclose(f); }
    }
    printf("{\"card\": {\"kind\": %d, \"conf\": %d, \"title\": \"%s\"}, \"n\": %d, \"bus\": %d, \"ok\": %d, \"nerr\": %d, \"trunc\": %d, \"lanes\": %d, \"us\": %.0f, "
           "\"nbits\": %d, \"par\": %d, \"stop\": %d, \"idle_hi\": %d, \"nmsg\": %d, \"nbit\": %d, \"recon\": [[%d, %d], [%d, %d]], \"dmx_frame\": %d, \"dmx_tail\": %d, \"dmx_float\": %d, \"ev\": [",
           c->kind, c->conf, c->title, n, m.bus, m.ok, m.nerr, m.trunc, m.lanes, us, m.nbits, m.par, m.stop, m.idle_hi, m.n_msg, m.n_bit,
           mism[0], tot[0], mism[1], tot[1], m.dmx_frame_n, m.dmx_tail_n, m.dmx_float_n);
    for (int i = 0; i < m.n_ev; i++) {
        const struct bv_ev *x = &m.ev[i];
        printf("%s[%d, %d, %d, %u, %d, %d, %d, %d, %d]", i ? ", " : "", x->kind, x->s, x->e, x->v, x->flags, x->msg, x->idx, x->lane, x->nb);
    }
    printf("], \"dmx\": [");
    if (m.bus == DK_DMX) for (int i = 0; i <= 512; i++) if (m.dmx_have[i]) printf("%s[%d, %d]", i ? ", " : "", i, m.dmx[i]);
    printf("], \"ws_frame\": %d, \"ws_tail\": %d, \"ws_float\": %d, \"ws\": [", m.ws_frame_n, m.ws_tail_n, m.ws_float_n);
    if (m.bus == DK_WS2812) { int f1 = 1; for (int i = 0; i < WS_MAX; i++) if (m.ws_have[i]) { printf("%s[%d, %u]", f1 ? "" : ", ", i, m.ws[i]); f1 = 0; } }
    printf("]}\n");
    return 0;
}

/* busstream_host: host harness of busstream.c (tools/tests/test_otd_busview.py).
 *   busstream_host <period_ns> <kind> <dmx_len> <ch1.raw>[+<ch2.raw>]@<end_ms> [...]
 * Every record is a file of CH1 (4064 int8), optionally + a file of CH2; <end_ms> is the wall time of its last sample. Each record is recognised (kind 0: by the first record that
 * holds a bus, else the given det_kind), decoded and fed to the stream. Prints the stream items, the gaps, the DMX universe, the WS2812 frame and the CAN node table as JSON.
 * Environment: BS_TOL_NS (join tolerance), BS_WS (WS2812 byte order 0 .. 11); dmx_len is also the LED count of a WS2812 frame. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
    if (argc < 5) { fprintf(stderr, "usage: busstream_host period_ns kind dmx_len file@end_ms ...\n"); return 2; }
    unsigned period = (unsigned)atoi(argv[1]);
    int want = atoi(argv[2]), dlen = atoi(argv[3]);
    struct det_card card; int have = 0;
    int serial = 0;
    struct bv_opts opt = {0, (unsigned char)(getenv("BS_WS") ? atoi(getenv("BS_WS")) : 0), (unsigned short)dlen};
    bn_reset();
    for (int i = 4; i < argc; i++) {
        char *at = strchr(argv[i], '@');
        if (!at) return 2;
        *at = 0;
        double end_ms = atof(at + 1);
        char *plus = strchr(argv[i], '+');
        int two = plus != 0;
        if (plus) *plus = 0;
        if (read_raw(argv[i], a)) return 2;
        if (two && read_raw(plus + 1, b)) return 2;
        if (!have) {
            detect_analyze(a, two ? b : 0, period, &r);
            for (int k = 0; k < r.n; k++) if (r.c[k].bus && (!want || r.c[k].kind == want)) { card = r.c[k]; have = 1; break; }
            if (!have && want) { memset(&card, 0, sizeof card); card.kind = want; card.bus = 1; have = 1; }
            if (!have) { printf("{\"card\": null}\n"); return 0; }
        }
        bvd_decode(&m, a, two ? b : 0, period, &card, &opt);
        unsigned recs0 = bst.recs;
        bst_feed(&m, (unsigned long long)(end_ms * 1e6), bst_hash(a, two ? b : 0), (unsigned)++serial, dlen, getenv("BS_TOL_NS") ? (unsigned)atoi(getenv("BS_TOL_NS")) : 500000u);
        if (bst.recs <= recs0) bn_reset();
        bn_update();
    }
    printf("{\"recs\": %u, \"dups\": %u, \"gaps\": %u, \"joins\": %u, \"dropped\": %u, \"n\": %d, \"open\": %d, \"dmx_len\": %d, \"dmx_known\": %d, \"dmx_placed\": %d, \"items\": [",
           bst.recs, bst.dups, bst.gaps, bst.joins, bst.dropped, bst.n, bst.open_n, bst.dmx_len, bst.dmx_known, bst.dmx_placed);
    for (int i = 0; i < bst.n; i++) {
        const struct bs_item *t = &bst.it[i];
        printf("%s[%d, %llu, %u, %u, %u, %d, %u, %d, %d]", i ? ", " : "", t->kind, t->t, t->dur, t->v, t->gmsg, t->gap, t->gap_us, t->rec, t->open);
    }
    printf("], \"dmx\": [");
    int first = 1;
    for (int i = 0; i <= 512; i++) if (bst.dmx_have[i]) { printf("%s[%d, %d, %u]", first ? "" : ", ", i, bst.dmx[i], bst.dmx_rec[i]); first = 0; }
    printf("], \"ws_len\": %d, \"ws_known\": %d, \"ws_placed\": %d, \"ws\": [", bst.ws_len, bst.ws_known, bst.ws_placed);
    first = 1;
    for (int i = 0; i < WS_MAX; i++) if (bst.ws_have[i]) { printf("%s[%d, %u]", first ? "" : ", ", i, bst.ws[i]); first = 0; }
    printf("], \"frames\": %u, \"bad\": %u, \"lost_ids\": %u, \"epoch\": %u, \"nodes\": [", bnt.frames, bnt.bad, bnt.lost_ids, bnt.epoch);
    for (int i = 0; i < bnt.count; i++) {
        const struct bn_node *x = &bnt.n[i];
        printf("%s{\"id\": %u, \"ext\": %d, \"fd\": %d, \"rtr\": %d, \"cnt\": %u, \"errs\": %u, \"npair\": %u, \"pmin\": %llu, \"pmax\": %llu, \"ever\": %llu, \"chg\": %llu, \"cross\": %d, \"irr\": %d, \"lenchg\": %d, \"data\": [",
               i ? ", " : "", x->id, x->ext, x->fd, x->rtr, x->cnt, x->errs, x->npair, x->pmin, x->pmax, x->ever, x->chg, x->cross, bn_irregular(x), x->lenchg);
        for (int k = 0; k < x->n; k++) printf("%s%d", k ? ", " : "", x->data[k]);
        printf("]}");
    }
    printf("]}\n");
    return 0;
}

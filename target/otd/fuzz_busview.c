/* fuzz_busview: random and mutated records through detect.c + busdec.c (build: make fuzz_busview_asan; AddressSanitizer + UBSan stop on any error).
 *   fuzz_busview_asan <seed> <iterations> [record.raw ...]   with record files: the records are mutated (bit flips, shifts, noise), else random data */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "busview.h"

static unsigned rs;
static unsigned rnd(void) { rs = rs * 1664525u + 1013904223u; return rs >> 8; }
static int tw_char = 7, tw_mark = 15;
static int tw(int kind, unsigned v) { (void)v; return kind == 0 || kind == 3 ? tw_char : kind == 2 ? 9 : tw_mark; }

int main(int argc, char **argv)
{
    static signed char a[DET_N], b[DET_N], base[8][DET_N];
    static struct det_result r;
    static struct bv_model m;
    int nb = 0;
    rs = argc > 1 ? (unsigned)atoi(argv[1]) : 1;
    int iters = argc > 2 ? atoi(argv[2]) : 200, decoded = 0;
    for (int i = 3; i < argc && nb < 8; i++) { FILE *f = fopen(argv[i], "rb"); if (f && fread(base[nb], 1, DET_N, f) == DET_N) nb++; if (f) fclose(f); }
    static const unsigned pers[] = {10, 20, 40, 100, 200, 400, 1000, 2000, 4000, 10000, 20000};
    for (int it = 0; it < iters; it++) {
        unsigned per = pers[rnd() % 11];
        for (int i = 0; i < DET_N; i++) {
            if (nb) { a[i] = base[rnd() % nb][i]; b[i] = base[rnd() % nb][(i + (int)(rnd() % 3)) % DET_N]; }
            else { a[i] = (signed char)(rnd() & 255); b[i] = (signed char)(rnd() & 255); }
        }
        if (nb) {
            int n = (int)(rnd() % 40);
            for (int k = 0; k < n; k++) a[rnd() % DET_N] ^= (signed char)(1 << (rnd() % 8));
            if (rnd() & 1) { int s = (int)(rnd() % DET_N), l = (int)(rnd() % 400); for (int k = 0; k < l && s + k < DET_N; k++) b[s + k] = (signed char)(rnd() & 255); }
            if (rnd() % 3 == 0) { int sh = (int)(rnd() % DET_N); static signed char t[DET_N]; for (int i = 0; i < DET_N; i++) t[i] = a[(i + sh) % DET_N]; memcpy(a, t, DET_N); }
        }
        detect_analyze(a, b, per, &r);
        /* the decoders on every kind, whatever the card says (all sources, odd rates): the card is made up from the record's own top card */
        for (int k = 0; k < r.n; k++) { bvd_decode(&m, a, b, per, &r.c[k], 0); decoded += m.n_ev > 0; }
        struct det_card c;
        memset(&c, 0, sizeof c);
        static const int kinds[] = {DK_UART, DK_CAN, DK_DMX, DK_I2C, DK_SPI, DK_WS2812, DK_ONEWIRE, DK_LIN, DK_MODBUS, DK_CANFD};
        for (int kk = 0; kk < 10; kk++) {
            c.kind = kinds[kk]; c.bus = 1; c.src = (int)(rnd() % 3); c.rate = rnd() % 4 ? 1000000000u / (per * (2 + rnd() % 200)) : 0; c.bit_ns = rnd() % 3 ? per * (2 + rnd() % 60) : 0; c.id = (int)(rnd() % 4);
            if (kinds[kk] == DK_UART || kinds[kk] == DK_MODBUS) strcpy(c.title, "UART 9600 Bd 8E1");
            if (kinds[kk] == DK_CANFD) c.rate2 = c.rate ? c.rate * (1 + rnd() % 8) : 0;
            struct bv_opts wo = {(unsigned char)(rnd() & 1), (unsigned char)(rnd() % 14), (unsigned short)(rnd() % 3 ? 0 : rnd() % 1100)};     /* WS2812 byte order (also values out of range) and configured length */
            bvd_decode(&m, a, b, per, &c, rnd() % 4 ? &wo : 0);
            decoded += m.n_ev > 0;
            if (m.bus == DK_WS2812) {
                int kn = 0;
                for (int q = 0; q < WS_MAX; q++) kn += m.ws_have[q] != 0;
                if (kn != m.ws_known) { fprintf(stderr, "bad ws count\n"); return 1; }
            }
            {
                static unsigned long long wall = 5000000000ull;
                static short map[BV_MAXEV]; static unsigned long long mt[BV_MAXMSG]; static struct bv_model dm;
                wall += (rnd() % 4 == 0) ? 0 : (unsigned long long)(rnd() % 30000000u);
                bst_feed(&m, wall, rnd() % 5 ? bst_hash(a, b) : 0, rnd() & 0xFFFF, (int)(rnd() % 3 ? 0 : 1 + rnd() % 600), rnd() % 2000000u);
                if (bst.n < 0 || bst.n > BS_MAX || bst.open_n < 0 || bst.open_n > bst.n) { fprintf(stderr, "bad stream state\n"); return 1; }
                int first = bst_fill_view(&dm, rnd() % 3 ? -1 : (int)(rnd() % (bst.n + 2)) - 1, map, mt);
                if (first < 0 || (bst.n && first >= bst.n && dm.n_ev) || dm.n_ev > BV_MAXEV || dm.n_msg > BV_MAXMSG) { fprintf(stderr, "bad display model\n"); return 1; }
                for (int e = 0; e < dm.n_ev; e++) if (map[e] < 0 || map[e] >= bst.n || dm.ev[e].msg >= dm.n_msg) { fprintf(stderr, "bad display event\n"); return 1; }
                {
                    static unsigned char vis[BV_MAXEV];
                    static struct bn_tok tk[BN_TOK_MAX];
                    if (rnd() % 9 == 0) bn_reset();
                    bn_update();
                    unsigned sumc = 0;
                    if (bnt.count < 0 || bnt.count > BN_MAX) { fprintf(stderr, "bad node count\n"); return 1; }
                    for (int q = 0; q < bnt.count; q++) {
                        const struct bn_node *x = &bnt.n[q];
                        sumc += x->cnt;
                        if (x->n > BN_DATA || !x->cnt || (q && (bnt.n[q - 1].id > x->id || (bnt.n[q - 1].id == x->id && bnt.n[q - 1].ext >= x->ext)))) { fprintf(stderr, "bad node table\n"); return 1; }
                        if (x->npair && x->pmin > x->pmax) { fprintf(stderr, "bad node period\n"); return 1; }
                    }
                    if (sumc > bnt.frames) { fprintf(stderr, "bad frame count\n"); return 1; }
                    int kn = 0;
                    for (int q = 0; q < WS_MAX; q++) kn += bst.ws_have[q] != 0;
                    if (kn != bst.ws_known) { fprintf(stderr, "bad stream ws count\n"); return 1; }
                    for (int q = 0; q < dm.n_ev; q++) vis[q] = (unsigned char)(rnd() % 5 != 0);
                    tw_char = 1 + (int)(rnd() % 20); tw_mark = 1 + (int)(rnd() % 40);
                    int lines = 0, maxw = 1 + (int)(rnd() % 600), nt = bn_text_layout(&dm, vis, maxw, tw, tk, BN_TOK_MAX, &lines);
                    if (nt < 0 || nt > BN_TOK_MAX || lines < 1) { fprintf(stderr, "bad text layout\n"); return 1; }
                    for (int q = 0; q < nt; q++) if (tk[q].ev < 0 || tk[q].ev >= dm.n_ev || tk[q].line < 0 || tk[q].line >= lines || tk[q].x < 0 || (tk[q].x > 0 && tk[q].x + tk[q].w > maxw)) { fprintf(stderr, "bad text token\n"); return 1; }
                    int gc = 1 + (int)(rnd() % 40), gr = 1 + (int)(rnd() % 40), go = (int)(rnd() % 8), cx, cy;
                    static unsigned char seen[1600];
                    memset(seen, 0, sizeof seen);
                    for (int q = 0; q < gc * gr; q++) {
                        if (!bn_ws_cell(q, gc, gr, go, &cx, &cy) || cx < 0 || cx >= gc || cy < 0 || cy >= gr || seen[cy * gc + cx]++) { fprintf(stderr, "bad matrix cell\n"); return 1; }
                    }
                    if (bn_ws_cell(gc * gr, gc, gr, go, &cx, &cy) || bn_ws_cell(-1, gc, gr, go, &cx, &cy)) { fprintf(stderr, "cell outside\n"); return 1; }
                    int rr, gg, bb;
                    bn_ws_color(rnd() ^ (rnd() << 8), &rr, &gg, &bb);
                    if (rr > 255 || gg > 255 || bb > 255 || rr < 0 || gg < 0 || bb < 0 || bn_ramp((int)(rnd() % 400) - 100) > 0xFFFFFFu) { fprintf(stderr, "bad colour\n"); return 1; }
                    bn_dmx_grid((int)(rnd() % 8) - 2, &cx, &cy);
                    if (cx * cy < 256 || cx * cy > 512) { fprintf(stderr, "bad dmx grid\n"); return 1; }
                }
                {
                    static unsigned char hit[BV_MAXEV], fbuf[GD_FILE_MAX], f2[GD_FILE_MAX];
                    bq.kind = (unsigned char)(rnd() % BQ_N); bq.v = rnd() % 3 ? rnd() % 256 : rnd(); bq.tn = (unsigned char)(rnd() % 9);
                    for (int q = 0; q < BQ_TEXT_MAX; q++) bq.text[q] = (char)(rnd() % 2 ? 32 + rnd() % 95 : rnd() & 255);
                    if (bst.n && rnd() % 2) for (int q = 0; q < BQ_TEXT_MAX; q++) bq.text[q] = (char)bst.it[rnd() % bst.n].v;      /* text that is in the stream */
                    bq_model(&m, hit); bq_count_model(&m);
                    unsigned long long lt = 0;
                    bq_stream((int)(rnd() % (bst.n + 3)) - 2, (int)(rnd() % (bst.n + 3)) - 2, &lt);
                    if (rnd() % 4 == 0) gd_capture();
                    gd_on = rnd() % 5 != 0; gd_tol = (unsigned char)(rnd() % 4);
                    if (rnd() % 7 == 0) gd_reset_counts((int)(rnd() & 1));
                    gd_compare();
                    int fn = gd_pack(fbuf, (int)sizeof fbuf);
                    if (fn) {
                        memcpy(f2, fbuf, (size_t)fn);
                        int nm = (int)(rnd() % 4);
                        for (int q = 0; q < nm; q++) f2[rnd() % (unsigned)fn] ^= (unsigned char)(1 << (rnd() % 8));
                        int cut = rnd() % 3 ? fn : (int)(rnd() % (unsigned)(fn + 1));
                        if (gd_unpack(f2, cut) == 0) { gd_compare(); gd_pack(f2, (int)sizeof f2); }
                    }
                    if (rnd() % 11 == 0) gd_clear();
                    if (gold.n < 0 || gold.n > GD_MAX || gold.nmsg < 0 || gold.nmsg > GD_MAX) { fprintf(stderr, "bad reference\n"); return 1; }
                    for (int g = 0; g < gold.nmsg; g++) if (gold.mfirst[g] >= gold.mfirst[g + 1]) { fprintf(stderr, "bad reference messages\n"); return 1; }
                }
            }
            static signed char o0[DET_N], o1[DET_N];
            bvd_recon(&m, o0, o1);
            int mm[2], tt[2];
            bvd_recon_error(&m, a, b, mm, tt);
            for (int e = 0; e < m.n_ev; e++) if (m.ev[e].b0 + m.ev[e].nb > m.n_bit || m.ev[e].s >= m.ev[e].e || m.ev[e].msg >= (unsigned)(m.n_msg ? m.n_msg : 1)) { fprintf(stderr, "bad event %d kind %d\n", e, kinds[kk]); return 1; }
        }
    }
    printf("fuzz_busview: %d iterations, %d decodes with events\n", iters, decoded);
    return 0;
}

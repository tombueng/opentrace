/* busnode_host: host harness of the layout helpers of busnode.c (tools/tests/test_otd_busview.py).
 *   busnode_host text <max_width> <char_width> <marker_width> <token>...   token: two hex digits = one UART byte, gap = a gap marker, perr<hex> / ferr<hex> = byte with parity / framing error
 *   busnode_host ws <cols> <rows> <opt>                                    position of every LED of the matrix
 *   busnode_host ramp                                                     colour of the DMX values 0 .. 255
 *   busnode_host dmx <grid>                                               columns and rows of a DMX grid
 * Prints JSON. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "busview.h"

static int cw_char, cw_mark;
static int cw(int kind, unsigned v) { (void)v; return kind == 0 || kind == 3 ? cw_char : cw_mark; }

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    if (!strcmp(argv[1], "text") && argc >= 5) {
        static struct bv_model m;
        static unsigned char vis[BV_MAXEV];
        static struct bn_tok tk[BN_TOK_MAX];
        int maxw = atoi(argv[2]);
        cw_char = atoi(argv[3]); cw_mark = atoi(argv[4]);
        m.n_ev = 0;
        for (int i = 5; i < argc && m.n_ev < BV_MAXEV; i++) {
            struct bv_ev *e = &m.ev[m.n_ev];
            memset(e, 0, sizeof *e);
            e->s = m.n_ev * 4; e->e = e->s + 3;
            if (!strcmp(argv[i], "gap")) e->kind = EK_GAP;
            else {
                e->kind = EK_BYTE;
                const char *h = argv[i];
                if (!strncmp(h, "perr", 4)) { e->flags = FL_PAR; h += 4; }
                else if (!strncmp(h, "ferr", 4)) { e->flags = FL_FRM; h += 4; }
                e->v = (unsigned)strtoul(h, 0, 16);
            }
            vis[m.n_ev++] = 1;
        }
        int lines = 0, n = bn_text_layout(&m, vis, maxw, cw, tk, BN_TOK_MAX, &lines);
        printf("{\"lines\": %d, \"tok\": [", lines);
        for (int i = 0; i < n; i++) printf("%s[%d, %d, %d, %d, %d]", i ? ", " : "", tk[i].ev, tk[i].kind, tk[i].x, tk[i].w, tk[i].line);
        printf("]}\n");
        return 0;
    }
    if (!strcmp(argv[1], "ws") && argc >= 5) {
        int cols = atoi(argv[2]), rows = atoi(argv[3]), opt = atoi(argv[4]);
        printf("{\"cells\": [");
        for (int i = 0; i < cols * rows + 2; i++) {
            int x = -1, y = -1, ok = bn_ws_cell(i, cols, rows, opt, &x, &y);
            printf("%s[%d, %d, %d]", i ? ", " : "", ok, x, y);
        }
        printf("]}\n");
        return 0;
    }
    if (!strcmp(argv[1], "ramp")) {
        printf("{\"ramp\": [");
        for (int v = 0; v < 256; v++) printf("%s%u", v ? ", " : "", bn_ramp(v));
        printf("]}\n");
        return 0;
    }
    if (!strcmp(argv[1], "dmx") && argc >= 3) {
        int c, r;
        bn_dmx_grid(atoi(argv[2]), &c, &r);
        printf("{\"cols\": %d, \"rows\": %d}\n", c, r);
        return 0;
    }
    return 2;
}

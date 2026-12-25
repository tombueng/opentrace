/* busnode.c: decoded views of the bus view (docs/bus_view.md section 15): CAN node table, DMX grid / WS2812 matrix layouts, UART text.
 * No UI, no libc, static memory, host testable (fuzz_busview.c). Drawing is in busview_ui.inc.
 *
 * The node table counts complete frames per identifier. A gap marker of the stream (unseen time) ends a "stretch"; the period of an identifier
 * is the shortest interval between two of its frames inside one stretch. Counters are lower bounds: frames in unseen time are not counted. */
#include "busview.h"

struct bn_tab bnt;

void bn_reset(void)
{
    unsigned char *p = (unsigned char *)&bnt;
    for (unsigned i = 0; i < sizeof bnt; i++) p[i] = 0;
}

static unsigned long long node_key(unsigned id, int ext) { return (unsigned long long)id * 2 + (ext ? 1 : 0); }

static struct bn_node *node_get(unsigned id, int ext, int create)
{
    int lo = 0, hi = bnt.count;
    unsigned long long k = node_key(id, ext);
    while (lo < hi) {
        int c = (lo + hi) >> 1;
        unsigned long long kc = node_key(bnt.n[c].id, bnt.n[c].ext);
        if (kc == k) return &bnt.n[c];
        if (kc < k) lo = c + 1; else hi = c;
    }
    if (!create) return 0;
    if (bnt.count >= BN_MAX) { bnt.lost_ids++; return 0; }
    for (int i = bnt.count; i > lo; i--) bnt.n[i] = bnt.n[i - 1];
    bnt.count++;
    struct bn_node *x = &bnt.n[lo];
    unsigned char *p = (unsigned char *)x;
    for (unsigned i = 0; i < sizeof *x; i++) p[i] = 0;
    x->id = id; x->ext = (unsigned char)(ext ? 1 : 0);
    return x;
}

int bn_irregular(const struct bn_node *x) { return x->npair >= 3 && (x->pmax - x->pmin) * 4 > x->pmin; }

/* the items [i, j) of the stream are one message */
static void one_frame(int i, int j)
{
    int idi = -1, ctl = -1, eof = 0, bad = 0, cut = 0, crcbad = 0, n = 0;
    unsigned char d[BN_DATA];
    if (bst.it[i].gap) bnt.epoch++;
    for (int k = i; k < j; k++) {
        const struct bs_item *t = &bst.it[k];
        if (t->flags & FL_PART) cut = 1;
        switch (t->kind) {
        case EK_CAN_ID: if (idi < 0) idi = k; break;
        case EK_CAN_CTRL: if (ctl < 0) ctl = k; break;
        case EK_CAN_DATA: if (n < BN_DATA) d[n++] = (unsigned char)t->v; break;
        case EK_CAN_CRC: if (t->flags & FL_ERR) crcbad = 1; break;
        case EK_CAN_EOF: eof = 1; break;
        case EK_CAN_ERR: bad = 1; break;
        default: break;
        }
    }
    if (idi < 0 || ctl < 0 || !eof || cut || bad) { bnt.bad++; return; }
    const struct bs_item *id = &bst.it[idi];
    int ext = (id->flags & FL_EXT) != 0;
    if (crcbad) {
        struct bn_node *e = node_get(id->v, ext, 0);
        if (e) e->errs++; else bnt.bad++;
        return;
    }
    struct bn_node *x = node_get(id->v, ext, 1);
    if (!x) return;
    unsigned long long t = id->t;
    x->rtr = (id->flags & FL_RTR) != 0;
    x->fd = (bst.it[ctl].v & CTRL_FD) != 0;
    if (x->rtr) n = 0;
    if (x->cnt) {
        unsigned long long ch = 0;
        int mn = n < x->n ? n : x->n;
        for (int k = 0; k < mn; k++) if (d[k] != x->data[k]) ch |= 1ull << k;
        if (n != x->n) { x->lenchg = 1; for (int k = mn; k < n && k < 64; k++) ch |= 1ull << k; }
        x->ever |= ch; x->chg = ch;
        if (x->epoch == bnt.epoch) {
            if (t > x->last_t) {
                unsigned long long dt = t - x->last_t;
                if (!x->npair || dt < x->pmin) x->pmin = dt;
                if (dt > x->pmax) x->pmax = dt;
                x->npair++;
            }
        } else x->cross = 1;
    } else x->first_t = t;
    for (int k = 0; k < n; k++) x->data[k] = d[k];
    x->n = (unsigned char)n;
    x->epoch = bnt.epoch; x->last_t = t; x->cnt++;
    bnt.frames++;
}

void bn_update(void)
{
    if (!bst.n || !BV_IS_CAN(bst.bus)) return;
    if (bst.it[bst.n - 1].gmsg + 1 < bnt.next_g) bn_reset();
    unsigned closed = bst.open_n > 0 && bst.open_n <= bst.n ? bst.it[bst.n - bst.open_n].gmsg : bst.it[bst.n - 1].gmsg + 1;
    int i = bst.n;
    while (i > 0 && bst.it[i - 1].gmsg >= bnt.next_g) i--;
    while (i < bst.n && bst.it[i].gmsg < closed) {
        unsigned g = bst.it[i].gmsg;
        int j = i;
        while (j < bst.n && bst.it[j].gmsg == g) j++;
        one_frame(i, j);
        bnt.next_g = g + 1;
        i = j;
    }
}

/* WS2812 matrix, DMX grid */
const unsigned char bn_ws_grid_w[BN_WS_GRIDS] = {0, 4, 8, 8, 16, 16, 32, 8, 32, 16};
const unsigned char bn_ws_grid_h[BN_WS_GRIDS] = {0, 4, 4, 8, 8, 16, 8, 32, 16, 32};

int bn_ws_cell(int i, int cols, int rows, int opt, int *cx, int *cy)
{
    if (cols <= 0 || rows <= 0 || i < 0 || i >= cols * rows) return 0;
    int r = i / cols, c = i % cols;
    if ((opt & 1) && (r & 1)) c = cols - 1 - c;                      /* zigzag: every second line runs backwards */
    if ((opt >> 1) & 1) c = cols - 1 - c;                            /* start corner on the right */
    if ((opt >> 2) & 1) r = rows - 1 - r;                            /* start corner at the bottom */
    *cx = c; *cy = r;
    return 1;
}

int bn_ws_color(unsigned v, int *r, int *g, int *b)
{
    int w = (int)(v >> 24) & 255;
    *r = (int)(v >> 16 & 255) + w; *g = (int)(v >> 8 & 255) + w; *b = (int)(v & 255) + w;
    if (*r > 255) *r = 255;
    if (*g > 255) *g = 255;
    if (*b > 255) *b = 255;
    return w != 0;
}

void bn_dmx_grid(int grid, int *cols, int *rows)
{
    static const unsigned char gc[4] = {32, 16, 16, 8}, gr[4] = {16, 16, 32, 64};
    if (grid < 0 || grid > 3) grid = 0;
    *cols = gc[grid]; *rows = gr[grid];
}

unsigned bn_ramp(int v)
{
    static const unsigned char st[6][4] = {{0, 26, 36, 70}, {32, 0, 80, 210}, {96, 0, 190, 200}, {144, 60, 210, 60}, {200, 245, 220, 0}, {255, 255, 255, 255}};
    if (v < 0) v = 0;
    if (v > 255) v = 255;
    for (int k = 1; k < 6; k++) {
        if (v > st[k][0]) continue;
        int a = st[k - 1][0], b = st[k][0], f = (v - a) * 256 / (b - a);
        unsigned c = 0;
        for (int q = 1; q < 4; q++) c = c << 8 | (unsigned)(st[k - 1][q] + (st[k][q] - st[k - 1][q]) * f / 256);
        return c;
    }
    return 0xFFFFFF;
}

/* UART text */
const char *bn_ctl_name(unsigned v)
{
    static const char *const nm[32] = {"NUL", "SOH", "STX", "ETX", "EOT", "ENQ", "ACK", "BEL", "BS", "TAB", "LF", "VT", "FF", "CR", "SO", "SI",
                                       "DLE", "DC1", "DC2", "DC3", "DC4", "NAK", "SYN", "ETB", "CAN", "EM", "SUB", "ESC", "FS", "GS", "RS", "US"};
    if (v < 32) return nm[v];
    if (v == 127) return "DEL";
    return 0;
}

int bn_text_layout(const struct bv_model *dm, const unsigned char *vis, int maxw, int (*cw)(int kind, unsigned v), struct bn_tok *out, int max, int *lines)
{
    int n = 0, line = 0, x = 0;
    *lines = 1;
    if (max > BN_TOK_MAX) max = BN_TOK_MAX;
    for (int i = 0; i < dm->n_ev && n < max; i++) {
        const struct bv_ev *e = &dm->ev[i];
        if (!vis[i]) continue;
        int kind, brk = 0;
        unsigned v = e->v & 255;
        if (e->kind == EK_GAP) { kind = 2; v = 0; }
        else if (e->kind != EK_BYTE) continue;
        else if (e->flags & (FL_PAR | FL_FRM)) kind = 3;
        else if (v >= 32 && v < 127) kind = 0;
        else kind = 1;
        int w = cw(kind, v);
        if (x > 0 && x + w > maxw) { line++; x = 0; }
        out[n].ev = (short)i; out[n].kind = (unsigned char)kind; out[n].x = (short)x; out[n].w = (short)w; out[n].line = (short)line; n++;
        x += w;
        if (kind == 1 && v == 10) brk = 1;
        else if (kind == 1 && v == 13) {                              /* CR + LF: the LF breaks; a lone CR breaks too */
            int nx = -1;
            for (int k = i + 1; k < dm->n_ev && nx < 0; k++) if (vis[k]) nx = k;
            brk = !(nx >= 0 && dm->ev[nx].kind == EK_BYTE && (dm->ev[nx].v & 255) == 10 && !(dm->ev[nx].flags & (FL_PAR | FL_FRM)));
        }
        if (brk) { line++; x = 0; }
    }
    *lines = x > 0 || n == 0 ? line + 1 : line;
    if (*lines < 1) *lines = 1;
    return n;
}

/* Included by ui.c: drawing of the bus view (docs/bus_view.md) with the primitives of ui.c. Every size comes from the struct bv_geo handed to
 * draw_busview() and the font metrics. Layout: header (title, state), main area (one renderer per bus), curve strip, footer (event under the cursor, V0 hints). */

#include "busview.h"

static const int bvr_asc[NFONTS] = {8, 10, 10, 15, 12, 19, 24};      /* ascent of the fonts F_XS .. F_XXL in pixels (baseline - top) */

struct bvr_lay { int x, y, w, h, hy, hh, my, mh, sy, sh, fy, fh; };

/* small helpers */
static int bvr_dry;                                                  /* 1: measure only (a renderer tries a font before it draws) */
static int bvr_mk;                                                   /* marks of the event whose chip / cell is drawn next (busview_mark: search hit, deviation from the golden bus) */
static unsigned bvr_mk_col(int mk) { return mk & ((DV_DIFF | DV_EXTRA | DV_MISS) << 1) ? COL_STOP : mk & (DV_TIME << 1) ? COL_MATH : COL_WAIT; }
static void bvr_frame(int x, int y, int w, int h, int mk)
{
    unsigned c = bvr_mk_col(mk);
    fill(x - 2, y - 2, w + 4, 2, c, 255); fill(x - 2, y + h, w + 4, 2, c, 255);
    fill(x - 2, y - 2, 2, h + 4, c, 255); fill(x + w, y - 2, 2, h + 4, c, 255);
}
static int bvr_chip(int x, int y, int h, const char *s, int font, unsigned bgc, unsigned fgc, int sel, int maxx)
{
    int w = text_w(font, s) + 10;
    if (x + w > maxx) return -1;
    if (bvr_dry) return w;
    panel(x, y, w, h, bgc, 235);
    if (bvr_mk) bvr_frame(x, y, w, h, bvr_mk);
    text(font, x + 5, y + (h + bvr_asc[font]) / 2 - 1, s, fgc, 'l');
    if (sel) {
        fill(x - 1, y - 1, w + 2, 2, COL_TEXT, 255); fill(x - 1, y + h - 1, w + 2, 2, COL_TEXT, 255);
        fill(x - 1, y - 1, 2, h + 2, COL_TEXT, 255); fill(x + w - 1, y - 1, 2, h + 2, COL_TEXT, 255);
    }
    return w;
}

static unsigned bvr_kind_col(const struct bv_ev *x)
{
    switch (x->kind) {
    case EK_START: case EK_RSTART: case EK_STOP: case EK_DMX_BREAK: case EK_CAN_EOF: case EK_LIN_BREAK: case EK_LIN_SYNC: return COL_TEXT3;
    case EK_ADDR: case EK_CAN_ID: case EK_OW_ROM: case EK_LIN_PID: case EK_MB_ADDR: return COL_INFO;
    case EK_CAN_CTRL: case EK_MB_FUNC: return COL_WAIT;
    case EK_CAN_CRC: case EK_LIN_CHK: case EK_MB_CRC: return COL_MATH;
    case EK_CAN_ACK: return x->flags & FL_NACK ? COL_STOP : COL_RUN;
    case EK_CAN_ERR: return COL_STOP;
    case EK_OW_RESET: return COL_WAIT;
    case EK_WS_PIX: return (unsigned)RGB((x->v >> 16) & 255, (x->v >> 8) & 255, x->v & 255);
    default: return COL_TEXT2;
    }
}

static unsigned bvr_ev_col(const struct bv_ev *x) { return x->flags & (FL_ERR | FL_PAR | FL_FRM) ? COL_STOP : bvr_kind_col(x); }

static void bvr_val(char *out, unsigned v, int nbits)
{
    char *p = bv_fmt(out, v, bvc.radix, nbits);
    *p = 0;
}

static int bvr_ev_err(const struct bv_ev *x) { return (x->flags & (FL_ERR | FL_PAR | FL_FRM | FL_NACK)) != 0; }

/* colour of the value text of an event: the configured highlight */
static unsigned bvr_hi_col(const struct bv_ev *x, int is_addr)
{
    if (bvc.hilite == 3 && bvr_ev_err(x)) return COL_STOP;
    if (bvc.hilite == 1 && is_addr) return COL_INFO;
    if (bvc.hilite == 2 && !is_addr) return COL_RUN;
    return COL_TEXT;
}

/* time -> x in the curve strip */
static int bvr_tx(int s, int w0, int w1, int x0, int w) { return x0 + (int)((long long)(s - w0) * w / (w1 - w0)); }

static char *bvr_time(char *p, int sample)
{
    const struct bv_model *m = busview_model();
    return put_time_ns(p, (unsigned long long)sample * (unsigned)m->period_ns);
}

static int bvr_cur = -1;
static char *bvr_mtime(char *p, int msg) { return put_time_ns(p, busview_dmsg_ns(msg)); }

/* curve strip */
static void bvr_strip(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_model();
    int w0, w1;
    busview_window(&w0, &w1);
    int x0 = l->x + 4, w = l->w - 8, y0 = l->sy, h = l->sh;
    panel(l->x, y0, l->w, h, COL_PANEL, 240);
    int ruler = 14, lanes = m->lanes ? m->lanes : 1, evh = 10;
    int lh = (h - ruler - evh - 18) / lanes;
    if (lh < 12) lh = 12;
    /* events as coloured bars under the lanes (zoomed out) and a highlight of the cursor event over everything */
    int ey = y0 + 3 + lanes * lh;
    for (int lane = 0; lane < lanes; lane++) {
        int ly = y0 + 3 + lane * lh, ch = m->lane_ch[lane];
        unsigned col = ch == 1 ? COL_CH2 : COL_CH1;
        const signed char *s = busview_lane_samples(lane), *rc = busview_lane_recon(lane);
        int lo = m->lane_lo[lane], hi = m->lane_hi[lane], span = hi - lo > 4 ? hi - lo : 4;
        int top = ly + 3, bot = ly + lh - 4;
        if (!s) continue;
        fill(x0, top, w, 1, COL_TEXT3, 60); fill(x0, bot, w, 1, COL_TEXT3, 60);
        int prev_y = -1;
        for (int c = 0; c < w; c++) {
            int a = w0 + (int)((long long)c * (w1 - w0) / w), b = w0 + (int)((long long)(c + 1) * (w1 - w0) / w);
            if (b <= a) b = a + 1;
            if (a >= DET_N) break;
            if (b > DET_N) b = DET_N;
            if (bvc.curve != 1) {
                int mn = 127, mx = -128;
                for (int i = a; i < b; i++) { if (s[i] < mn) mn = s[i]; if (s[i] > mx) mx = s[i]; }
                int ya = bot - (mx - lo) * (bot - top) / span, yb = bot - (mn - lo) * (bot - top) / span;
                if (ya < top - 3) ya = top - 3;
                if (yb > bot + 3) yb = bot + 3;
                if (yb < ya) yb = ya;
                fill(x0 + c, ya, 1, yb - ya + 1, col, bvc.curve == 0 ? 220 : 90);
            }
            if (bvc.curve != 0) {
                int v = rc[(a + b) / 2];
                int y = v >= (lo + hi) / 2 ? top : bot;
                fill(x0 + c, y, 1, 2, COL_TEXT, 255);
                if (prev_y >= 0 && prev_y != y) fill(x0 + c, prev_y < y ? prev_y : y, 1, (prev_y < y ? y - prev_y : prev_y - y) + 2, COL_TEXT, 255);
                prev_y = y;
            }
        }
        text(F_XS, l->x + 6, ly + 10, lane == 0 && m->lanes > 1 ? (m->bus == DK_I2C ? "SCL" : "CLK") : m->lanes > 1 ? (m->bus == DK_I2C ? "SDA" : bvc.spi_miso ? "MISO" : "MOSI") : ch == 1 ? "CH2" : ch == 2 ? "CH1-CH2" : "CH1", col, 'l');
    }
    /* events */
    int cur = bvu.cur;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        if (x->e < w0 || x->s > w1 || !busview_ev_visible(i)) continue;
        int xa = bvr_tx(x->s, w0, w1, x0, w), xb = bvr_tx(x->e, w0, w1, x0, w);
        if (xa < x0) xa = x0;
        if (xb > x0 + w) xb = x0 + w;
        if (xb <= xa) xb = xa + 1;
        { int mk = busview_mark(i); fill(xa, ey, xb - xa - (xb - xa > 3 ? 1 : 0), evh, mk ? bvr_mk_col(mk) : bvr_ev_col(x), mk || i == cur ? 255 : 150); }
        if (i == cur) {
            fill(xa, y0 + 2, xb - xa, lanes * lh, COL_INFO, 38);
            fill(xa, y0 + 2, 1, lanes * lh + evh + 2, COL_INFO, 255); fill(xb - 1, y0 + 2, 1, lanes * lh + evh + 2, COL_INFO, 255);
            /* bit cells: ticks, values and the sampling instants when there is room */
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                int bx = bvr_tx(b->s, w0, w1, x0, w), bx2 = bvr_tx(b->e, w0, w1, x0, w), cw = bx2 - bx;
                if (bx2 < x0 || bx > x0 + w) continue;
                fill(bx, y0 + 2, 1, lanes * lh, COL_TEXT3, 160);
                if (cw >= 9) {
                    char t[4]; t[0] = (char)('0' + b->v); t[1] = 0;
                    unsigned tc = b->kind == BB_STUFF ? COL_STOP : b->kind == BB_ACK ? (b->v ? COL_STOP : COL_RUN) : COL_TEXT;
                    text(F_XS, (bx + bx2) / 2, y0 + 12 + (x->lane < lanes ? x->lane : 0) * lh, t, tc, 'c');
                    int cx = bvr_tx(b->c0, w0, w1, x0, w);
                    fill(cx - 1, y0 + 3 + lanes * lh - 6, 3, 3, COL_WAIT, 255);
                    if (cw >= 16) {
                        static const char kl[16] = {'S', 'D', 'P', 'T', 'A', 'x', 'S', 'I', 'C', 'R', '-', 'E', 'a', 'W', 'p', 'R'};
                        char u[3]; u[0] = kl[b->kind & 15]; u[1] = 0;
                        text(F_XS, (bx + bx2) / 2, ey + evh + 9, u, b->kind == BB_STUFF ? COL_STOP : COL_TEXT3, 'c');
                    }
                }
            }
        }
    }
    /* ruler */
    int ry = y0 + h - 4;
    fill(x0, ry - 10, w, 1, COL_TEXT3, 120);
    long long span_ns = (long long)(w1 - w0) * m->period_ns;
    long long step = 1;
    while (span_ns / step > 7) step *= span_ns / step > 14 ? 10 : 2 + (span_ns / step > 10 ? 3 : 0);
    if (step < 1) step = 1;
    long long t0ns = (long long)w0 * m->period_ns;
    for (long long t = (t0ns / step + 1) * step; t < t0ns + span_ns; t += step) {
        int tx = x0 + (int)((t - t0ns) * w / span_ns);
        fill(tx, ry - 10, 1, 4, COL_TEXT3, 200);
        char u[24]; char *p = put_time_ns(u, (unsigned long long)t); *p = 0;
        text(F_XS, tx, ry, u, COL_TEXT3, 'c');
    }
}

/* message rows (I2C, SPI, 1-Wire) */
static int bvr_rows_font(const struct bvr_lay *l, int fnt, int *overflow);
static void bvr_rows(const struct bvr_lay *l)
{
    int fnt = F_XL, ov = 0;
    bvr_dry = 1;                                                     /* the biggest font in which every message fits the width and the height */
    while (fnt > F_M) { ov = 0; bvr_rows_font(l, fnt, &ov); if (!ov) break; fnt = fnt == F_XL ? F_L : F_M; }
    bvr_dry = 0;
    bvr_rows_font(l, fnt, &ov);
}

static int bvr_rows_font(const struct bvr_lay *l, int fnt, int *overflow)
{
    const struct bv_model *m = busview_dmodel();
    int rowh, nrows;
    rowh = 8 + bvr_asc[fnt] + 6; nrows = l->mh / rowh;
    if (m->n_msg > nrows) *overflow = 1;
    int x0 = l->x + 6, maxx = l->x + l->w - 6;
    int selmsg = bvr_cur >= 0 && bvr_cur < m->n_ev ? m->ev[bvr_cur].msg : -1;
    static short vis[BV_MAXMSG];
    int nv = 0;
    for (int g = 0; g < m->n_msg; g++) {
        int any = 0;
        for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) if (busview_dev_visible(i)) { any = 1; break; }
        if (any) vis[nv++] = (short)g;
    }
    int first = nv > nrows ? nv - nrows : 0, selrow = -1;
    for (int r = 0; r < nv; r++) if (vis[r] == selmsg) selrow = r;
    if (selrow >= 0 && nv > nrows) { first = selrow - nrows / 2; if (first < 0) first = 0; if (first > nv - nrows) first = nv - nrows; }
    int prefix = text_w(F_XS, "000.00 ms") + 8;
    for (int r = 0; r < nrows && first + r < nv; r++) {
        int g = vis[first + r], y = l->my + r * rowh + 2, x = x0 + prefix;
        char t[40], *p;
        if (!bvr_dry) {
            if (g == selmsg) fill(l->x + 2, y - 2, l->w - 4, rowh, COL_INFO, 30);
            p = bvr_mtime(t, g); *p = 0;
            text(F_XS, x0, y + (rowh + bvr_asc[F_XS]) / 2 - 3, t, COL_TEXT3, 'l');
        }
        int chh = rowh - 6;
        for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) {
            const struct bv_ev *e = &m->ev[i];
            if (!busview_dev_visible(i)) continue;
            int sel = i == bvr_cur, w;
            char s[32];
            bvr_mk = bvr_dry ? 0 : busview_dmark(i);
            switch (e->kind) {
            case EK_GAP: { p = put_str(s, "~ not seen "); if (e->v >= 1000) { p = put_uint(p, e->v / 1000); p = put_str(p, " ms"); } else if (e->v) { p = put_uint(p, e->v); p = put_str(p, " us"); } *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, COL_PANEL, COL_STOP, 0, maxx); break; }
            case EK_START: w = bvr_chip(x, y, chh, "S", fnt, COL_TEXT3, COL_BG, sel, maxx); break;
            case EK_RSTART: w = bvr_chip(x, y, chh, "Sr", fnt, COL_TEXT3, COL_BG, sel, maxx); break;
            case EK_STOP: w = bvr_chip(x, y, chh, "P", fnt, COL_TEXT3, COL_BG, sel, maxx); break;
            case EK_ADDR: {
                p = put_str(s, "0x"); p = bv_fmt(p, e->v, 0, 8); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, bvc.hilite == 1 ? COL_INFO : COL_PANEL, bvc.hilite == 1 ? COL_BG : COL_INFO, sel, maxx);
                if (w < 0) break;
                x += w + 2;
                w = bvr_chip(x, y, chh, e->flags & FL_READ ? "R" : "W", fnt, COL_PANEL, COL_TEXT2, 0, maxx);
                if (w < 0) break;
                x += w + 2;
                w = bvr_chip(x, y, chh, e->flags & FL_NACK ? "N" : "A", fnt, e->flags & FL_NACK ? COL_STOP : COL_RUN, COL_BG, 0, maxx);
                break;
            }
            case EK_DATA: {
                bvr_val(s, e->v, 8);
                w = bvr_chip(x, y, chh, s, fnt, COL_PANEL, bvr_hi_col(e, 0), sel, maxx);
                if (w < 0) break;
                x += w + 2;
                w = bvr_chip(x, y, chh, e->flags & FL_NACK ? "N" : "A", fnt, e->flags & FL_NACK ? COL_STOP : COL_RUN, COL_BG, 0, maxx);
                break;
            }
            case EK_LIN_BREAK: w = bvr_chip(x, y, chh, "BREAK", fnt, COL_TEXT3, COL_BG, sel, maxx); break;
            case EK_LIN_SYNC: w = bvr_chip(x, y, chh, "SYNC", fnt, COL_TEXT3, COL_BG, sel, maxx); break;
            case EK_LIN_PID: {
                p = put_str(s, "ID 0x"); p = bv_fmt(p, e->v & 63, 0, 8); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, e->flags & FL_ERR ? COL_STOP : bvc.hilite == 1 ? COL_INFO : COL_PANEL, e->flags & FL_ERR ? COL_BG : bvc.hilite == 1 ? COL_BG : COL_INFO, sel, maxx);
                break;
            }
            case EK_LIN_CHK: case EK_MB_CRC: {
                int bad = e->flags & FL_ERR;
                p = put_str(s, e->kind == EK_LIN_CHK ? (bad ? "CHK bad" : e->flags & FL_READ ? "CHK enh" : "CHK ok") : (bad ? "CRC bad" : "CRC ok")); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, bad ? COL_STOP : COL_PANEL, bad ? COL_BG : COL_RUN, sel, maxx);
                break;
            }
            case EK_MB_ADDR: {
                p = put_str(s, "addr "); p = put_uint(p, e->v); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, bvc.hilite == 1 ? COL_INFO : COL_PANEL, bvc.hilite == 1 ? COL_BG : COL_INFO, sel, maxx);
                break;
            }
            case EK_MB_FUNC: {
                p = put_str(s, "fn "); p = put_uint(p, e->v & 0x7F); if (e->v & 0x80) p = put_str(p, " EXC"); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, COL_WAIT, COL_BG, sel, maxx);
                const char *n = bv_mb_name(e->v);
                if (w >= 0 && n && !(e->v & 0x80)) { x += w + 2; w = bvr_chip(x, y, chh, n, fnt, COL_PANEL, COL_WAIT, 0, maxx); }
                break;
            }
            case EK_OW_RESET: {
                w = bvr_chip(x, y, chh, "RESET", fnt, COL_WAIT, COL_BG, sel, maxx);
                if (w < 0) break;
                x += w + 2;
                if (e->v) { p = put_str(s, "presence "); p = put_uint(p, e->v); p = put_str(p, " us"); *p = 0; w = bvr_chip(x, y, chh, s, fnt, COL_RUN, COL_BG, 0, maxx); }
                else w = bvr_chip(x, y, chh, "no presence", fnt, COL_STOP, COL_BG, 0, maxx);
                break;
            }
            case EK_OW_ROM: {
                p = put_str(s, "ROM "); p = bv_fmt(p, e->v, 0, 8); *p = 0;
                w = bvr_chip(x, y, chh, s, fnt, COL_INFO, COL_BG, sel, maxx);
                const char *n = bv_ow_name(e->v);
                if (w >= 0 && n) { x += w + 2; w = bvr_chip(x, y, chh, n, fnt, COL_PANEL, COL_INFO, 0, maxx); }
                break;
            }
            default:
                bvr_val(s, e->v, 8);
                w = bvr_chip(x, y, chh, s, fnt, COL_PANEL, bvr_hi_col(e, 0), sel, maxx);
                break;
            }
            if (w < 0) { *overflow = 1; if (!bvr_dry) text(fnt, maxx - 2, y + chh - 4, "...", COL_TEXT2, 'r'); break; }
            x += w + 3;
        }
        bvr_mk = 0;
    }
    if (nv == 0 && !bvr_dry) text(fnt, l->x + l->w / 2, l->my + l->mh / 2, "no message passes the filter", COL_TEXT3, 'c');
    return 0;
}

/* UART: byte cells (radix, group), ASCII underneath, error flags, text line */
static void bvr_uart(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    char probe[12];
    bvr_val(probe, bvc.radix == 3 ? 255 : bvc.radix == 1 ? 255 : bvc.radix == 2 ? 'W' : 255, 8);
    int gsz = 1 << bvc.group, gap = 8, fnt = F_XL, cw, rowh, n, rows, nvis = 0;
    for (int i = 0; i < m->n_ev; i++) if (busview_dev_visible(i)) nvis++;
    int textrow = bvr_asc[F_L] + 14;
    for (;; fnt = fnt == F_XL ? F_L : F_M) {                         /* the biggest font in which every byte fits */
        cw = text_w(fnt, probe) + 10; rowh = bvr_asc[fnt] + bvr_asc[F_XS] + 20;
        int avail = l->w - 12;
        n = 1;
        while (n < 256 && (n + 1) * cw + n / gsz * gap <= avail) n++;
        if (n > gsz) n -= n % gsz;
        rows = (l->mh - textrow) / rowh;
        if (rows < 1) rows = 1;
        if (fnt == F_M || rows * n >= nvis) break;
    }
    static short vis[BV_MAXEV];
    int nv = 0, sel = -1;
    for (int i = 0; i < m->n_ev; i++) if (busview_dev_visible(i)) { if (i == bvr_cur) sel = nv; vis[nv++] = (short)i; }
    int total_rows = (nv + n - 1) / n, first = total_rows > rows ? total_rows - rows : 0;
    if (sel >= 0 && total_rows > rows) { first = sel / n - rows / 2; if (first < 0) first = 0; if (first > total_rows - rows) first = total_rows - rows; }
    for (int k = first * n; k < nv && k < (first + rows) * n; k++) {
        const struct bv_ev *e = &m->ev[vis[k]];
        int r = k / n - first, c = k % n;
        int x = l->x + 6 + c * cw + (c / gsz) * gap, y = l->my + 4 + r * rowh;
        int err = (e->flags & (FL_PAR | FL_FRM)) != 0;
        panel(x, y, cw - 2, rowh - 4, err ? COL_STOP : COL_PANEL, err ? 90 : 235);
        { int mk = busview_dmark(vis[k]); if (mk) bvr_frame(x, y, cw - 2, rowh - 4, mk); }
        if (vis[k] == bvr_cur) {
            fill(x - 1, y - 1, cw, 2, COL_INFO, 255); fill(x - 1, y + rowh - 5, cw, 2, COL_INFO, 255);
            fill(x - 1, y - 1, 2, rowh - 2, COL_INFO, 255); fill(x + cw - 3, y - 1, 2, rowh - 2, COL_INFO, 255);
        }
        char t[12]; bvr_val(t, e->v, 8);
        if (e->kind == EK_GAP) { t[0] = '~'; t[1] = '~'; t[2] = 0; }
        text(fnt, x + (cw - 2) / 2, y + 4 + bvr_asc[fnt], t, e->kind == EK_GAP ? COL_STOP : bvr_hi_col(e, 0), 'c');
        char u[4], *p = u;
        if (e->flags & FL_PAR) *p++ = 'P';
        if (e->flags & FL_FRM) *p++ = 'F';
        if (e->kind == EK_GAP) { *p++ = 'g'; *p++ = 'a'; *p++ = 'p'; }
        else if (p == u) *p++ = e->v >= 32 && e->v < 127 ? (char)e->v : '.';
        *p = 0;
        text(F_XS, x + (cw - 2) / 2, y + rowh - 9, u, err ? COL_STOP : COL_TEXT3, 'c');
    }
    /* the stream as text */
    char line[96], *p = line;
    for (int k = nv > 90 ? nv - 90 : 0; k < nv; k++) { unsigned v = m->ev[vis[k]].v; *p++ = m->ev[vis[k]].kind == EK_GAP ? '|' : v >= 32 && v < 127 ? (char)v : '.'; }
    *p = 0;
    fill(l->x + 4, l->my + l->mh - textrow, l->w - 8, 1, COL_TEXT3, 100);
    int e2 = text(F_L, l->x + 8, l->my + l->mh - 6, "TEXT ", COL_TEXT3, 'l');
    {   /* the newest characters that fit between the label and the right edge of the view */
        char *q = line;
        while (*q && e2 + text_w(F_L, q) > l->x + l->w - 8) q++;
        text(F_L, e2, l->my + l->mh - 6, q, COL_TEXT, 'l');
    }
}

/* CAN: frame table */
static void bvr_can(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    int rowh = bvr_asc[F_M] + 12, x0 = l->x + 6, maxx = l->x + l->w - 6;
    int cx[7];
    cx[0] = x0; cx[1] = x0 + text_w(F_XS, "000.00 ms") + 8; cx[2] = cx[1] + text_w(F_M, "0x1FFFFFFF") + 14; cx[3] = cx[2] + text_w(F_M, "FD EXT") + 14; cx[4] = cx[3] + text_w(F_XS, "DLC") + 14;
    cx[5] = maxx - text_w(F_M, "CRC ok") - 10 - text_w(F_M, "ACK") - 18; cx[6] = maxx - text_w(F_M, "ACK") - 12;
    int hy = l->my + 2;
    text(F_XS, cx[0], hy + 8, "TIME", COL_TEXT3, 'l'); text(F_XS, cx[1], hy + 8, "ID", COL_TEXT3, 'l'); text(F_XS, cx[2], hy + 8, "TYPE", COL_TEXT3, 'l');
    text(F_XS, cx[3], hy + 8, "DLC", COL_TEXT3, 'l'); text(F_XS, cx[4], hy + 8, "DATA", COL_TEXT3, 'l'); text(F_XS, cx[5], hy + 8, "CRC", COL_TEXT3, 'l'); text(F_XS, cx[6], hy + 8, "ACK", COL_TEXT3, 'l');
    fill(l->x + 4, hy + 12, l->w - 8, 1, COL_TEXT3, 100);
    int nrows = (l->mh - 16) / rowh;
    int selmsg = bvr_cur >= 0 && bvr_cur < m->n_ev ? m->ev[bvr_cur].msg : -1;
    static short vis[BV_MAXMSG];
    int nv = 0;
    for (int g = 0; g < m->n_msg; g++) {
        for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) if (busview_dev_visible(i)) { vis[nv++] = (short)g; break; }
    }
    int first = nv > nrows ? nv - nrows : 0;
    for (int r = 0; r < nv; r++) if (vis[r] == selmsg && nv > nrows) { first = r - nrows / 2; if (first < 0) first = 0; if (first > nv - nrows) first = nv - nrows; }
    for (int r = 0; r < nrows && first + r < nv; r++) {
        int g = vis[first + r], y = l->my + 18 + r * rowh;
        if (g == selmsg) fill(l->x + 2, y, l->w - 4, rowh - 1, COL_INFO, 28);
        char t[40], *p = t;
        p = bvr_mtime(t, g); *p = 0;
        text(F_XS, cx[0], y + rowh - 6, t, COL_TEXT3, 'l');
        int idev = -1, cev = -1, crcev = -1, ackev = -1, errev = -1;
        for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) {
            switch (m->ev[i].kind) { case EK_CAN_ID: idev = i; break; case EK_CAN_CTRL: cev = i; break; case EK_CAN_CRC: crcev = i; break; case EK_CAN_ACK: ackev = i; break; case EK_CAN_ERR: errev = i; break; default: break; }
        }
        int by = y + 1, bh = rowh - 3;
        if (m->msg[g].n == 1 && m->ev[m->msg[g].first].kind == EK_GAP) {
            const struct bv_ev *ge = &m->ev[m->msg[g].first];
            p = put_str(t, "~ not seen "); if (ge->v >= 1000) { p = put_uint(p, ge->v / 1000); p = put_str(p, " ms"); } else if (ge->v) { p = put_uint(p, ge->v); p = put_str(p, " us"); } *p = 0;
            bvr_chip(cx[1], by, bh, t, F_M, COL_PANEL, COL_STOP, 0, maxx);
            continue;
        }
        if (idev < 0) {
            int e = errev;
            bvr_chip(cx[1], by, bh, e >= 0 && m->ev[e].v == 1 ? "frame cut by the end of the record" : "stuff / format error", F_M, COL_STOP, COL_BG, e == bvr_cur, maxx);
            continue;
        }
        const struct bv_ev *id = &m->ev[idev];
        p = put_str(t, "0x"); p = bv_fmt(p, id->v, 0, id->flags & FL_EXT ? 32 : 12); *p = 0;
        { int mkm = 0; for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) mkm |= busview_dmark(i); if (mkm) fill(l->x + 2, y, 4, rowh - 1, bvr_mk_col(mkm), 255); }
        bvr_mk = busview_dmark(idev);
        bvr_chip(cx[1], by, bh, t, F_M, bvc.hilite == 1 ? COL_WAIT : COL_PANEL, bvc.hilite == 1 ? COL_BG : COL_WAIT, idev == bvr_cur, cx[2] - 2);
        bvr_mk = 0;
        { int fd = cev >= 0 && (m->ev[cev].v & CTRL_FD); const char *ty = fd ? (id->flags & FL_EXT ? "FD EXT" : "FD STD") : id->flags & FL_RTR ? "RTR" : id->flags & FL_EXT ? "EXT" : "STD"; text(F_M, cx[2], y + rowh - 6, ty, fd ? COL_WAIT : COL_TEXT2, 'l'); }
        if (cev >= 0) { p = put_uint(t, m->ev[cev].v & 0xFF); *p = 0; text(F_M, cx[3], y + rowh - 6, t, cev == bvr_cur ? COL_INFO : COL_TEXT2, 'l'); }
        int x = cx[4];
        int gsz = 1 << bvc.group, k = 0;
        for (int i = m->msg[g].first; i < m->msg[g].first + m->msg[g].n && i < m->n_ev; i++) {
            if (m->ev[i].kind != EK_CAN_DATA) continue;
            char s[12]; bvr_val(s, m->ev[i].v, 8);
            bvr_mk = busview_dmark(i);
            int w = bvr_chip(x, by, bh, s, F_M, COL_PANEL, bvr_hi_col(&m->ev[i], 0), i == bvr_cur, cx[5] - 4);
            bvr_mk = 0;
            if (w < 0) { text(F_M, cx[5] - 6, y + rowh - 6, "..", COL_TEXT2, 'r'); break; }
            x += w + 2 + (++k % gsz == 0 ? 6 : 0);
        }
        if (crcev >= 0) {
            int bad = m->ev[crcev].flags & FL_ERR;
            bvr_mk = busview_dmark(crcev);
            bvr_chip(cx[5], by, bh, bad ? "CRC bad" : "CRC ok", F_M, bad ? COL_STOP : COL_PANEL, bad ? COL_BG : COL_RUN, crcev == bvr_cur, cx[6] - 2);
            bvr_mk = 0;
        }
        if (ackev >= 0) {
            int bad = m->ev[ackev].flags & FL_NACK;
            bvr_mk = busview_dmark(ackev);
            bvr_chip(cx[6], by, bh, bad ? "NAK" : "ACK", F_M, bad ? COL_STOP : COL_PANEL, bad ? COL_BG : COL_RUN, ackev == bvr_cur, maxx);
            bvr_mk = 0;
        }
    }
    if (nv == 0) text(F_M, l->x + l->w / 2, l->my + l->mh / 2, "no frame passes the filter", COL_TEXT3, 'c');
}

/* DMX: one bar per slot, live over many records */
static void bvr_dmx(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    int n = 0;
    for (int i = 0; i <= 512; i++) if (m->dmx_have[i]) n = i + 1;
    if (n < 16) n = 16;
    int x0 = l->x + 6, w = l->w - 12, top = l->my + 22, bot = l->my + l->mh - 16, bh = bot - top;
    int selslot = -1;
    if (!bvu.hist) selslot = bvu.scur;
    else if (bvr_cur >= 0 && bvr_cur < m->n_ev && m->ev[bvr_cur].kind == EK_DMX_SLOT && m->ev[bvr_cur].idx != DMX_FLOAT) selslot = m->ev[bvr_cur].idx;
    char t[128], *p = put_str(t, "slots "); p = put_uint(p, (unsigned)m->dmx_have_n); p = put_str(p, " seen   break "); p = put_uint(p, (unsigned)m->dmx_break_us);
    p = put_str(p, " us   MAB "); p = put_uint(p, (unsigned)m->dmx_mab_us); p = put_str(p, " us");
    if (!bvu.hist) { p = put_str(p, "   frame "); if (bst.dmx_len) p = put_uint(p, (unsigned)bst.dmx_len), p = put_str(p, " slots"); else p = put_str(p, "length not seen"); p = put_str(p, ", "); p = put_uint(p, (unsigned)bst.dmx_placed); p = put_str(p, " runs placed"); }
    *p = 0;
    text(F_XS, x0, l->my + 12, t, COL_TEXT2, 'l');
    fill(x0, bot, w, 1, COL_TEXT3, 160);
    for (int i = 0; i < n; i++) {
        int xa = x0 + i * w / n, xb = x0 + (i + 1) * w / n;
        if (xb <= xa) xb = xa + 1;
        if (!m->dmx_have[i]) { fill(xa, bot - 1, xb - xa, 2, COL_TEXT3, 120); continue; }
        int v = m->dmx[i], hgt = v * bh / 255;
        if (hgt < 1) hgt = 1;
        unsigned col = i == 0 ? COL_TEXT3 : v > 200 ? COL_WAIT : v > 100 ? COL_RUN : COL_INFO;
        fill(xa, bot - hgt, xb - xa - (xb - xa > 3 ? 1 : 0), hgt, col, i == selslot ? 255 : 200);
    }
    if (selslot >= 0) {
        int xa = x0 + selslot * w / n;
        fill(xa - 1, top, 1, bh, COL_TEXT, 200);
        p = put_str(t, "slot "); p = put_uint(p, (unsigned)selslot); p = put_str(p, " = "); p = put_uint(p, m->dmx[selslot]); *p = 0;
        text(F_M, xa < x0 + w / 2 ? xa + 5 : xa - 5, top + 12, t, COL_TEXT, xa < x0 + w / 2 ? 'l' : 'r');
    }
    fill(x0, bot + 2, 1, 4, COL_TEXT3, 255);
    text(F_XS, x0, bot + 13, "0", COL_TEXT3, 'l');
    p = put_uint(t, (unsigned)n); *p = 0;
    text(F_XS, x0 + w, bot + 13, t, COL_TEXT3, 'r');
}

/* WS2812: colour chips */
static void bvr_ws(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    int np0 = 0, lastg = -1;
    {   /* the frame with the most pixels (newest on a tie): the stream cuts a frame into heads and tails over the records */
        int run = 0, prev = -1;
        for (int i = 0; i < m->n_ev; i++) {
            if (m->ev[i].kind != EK_WS_PIX) continue;
            run = m->ev[i].msg == prev ? run + 1 : 1;
            prev = m->ev[i].msg;
            if (run >= np0) { np0 = run; lastg = prev; }
        }
        np0 = 0;
    }
    for (int i = 0; i < m->n_ev; i++) if (m->ev[i].kind == EK_WS_PIX && m->ev[i].msg == lastg) np0++;
    int sq = 64, pad = 6, per, rows;
    for (;; sq -= 4) {                                                   /* the biggest chips in which every pixel fits */
        per = (l->w - 12) / (sq + pad); rows = (l->mh - 40) / (sq + pad);
        if (sq <= 16 || per * rows >= np0) break;
    }
    if (per < 1) per = 1;
    int np = 0;
    for (int i = 0; i < m->n_ev; i++) if (m->ev[i].kind == EK_WS_PIX && m->ev[i].msg == lastg && busview_dev_visible(i)) np++;
    char t[64], *p = put_uint(t, (unsigned)np); p = put_str(p, np == 1 ? " pixel   " : " pixels   "); p = put_str(p, bvc.ws_rgb ? "RGB order" : "GRB order"); *p = 0;
    text(F_XS, l->x + 8, l->my + 12, t, COL_TEXT2, 'l');
    int k = 0, selpix = -1;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *e = &m->ev[i];
        if (e->kind != EK_WS_PIX || e->msg != lastg || !busview_dev_visible(i)) continue;
        int r = k / per, c = k % per;
        if (r < rows) {
            int x = l->x + 8 + c * (sq + pad), y = l->my + 22 + r * (sq + pad);
            fill(x, y, sq, sq, bvr_kind_col(e), 255);
            if (i == bvr_cur) { fill(x - 2, y - 2, sq + 4, 2, COL_TEXT, 255); fill(x - 2, y + sq, sq + 4, 2, COL_TEXT, 255); fill(x - 2, y - 2, 2, sq + 4, COL_TEXT, 255); fill(x + sq, y - 2, 2, sq + 4, COL_TEXT, 255); }
        }
        if (i == bvr_cur) selpix = i;
        k++;
    }
    if (selpix >= 0) {
        const struct bv_ev *e = &m->ev[selpix];
        p = put_str(t, "pixel "); p = put_uint(p, (unsigned)e->idx + 1); p = put_str(p, "   R "); p = put_uint(p, (e->v >> 16) & 255);
        p = put_str(p, "  G "); p = put_uint(p, (e->v >> 8) & 255); p = put_str(p, "  B "); p = put_uint(p, e->v & 255);
        p = put_str(p, "   #"); p = bv_fmt(p, e->v, 0, 24); *p = 0;
        text(F_L, l->x + 8, l->my + l->mh - 8, t, COL_TEXT, 'l');
    }
}

/* Timeline: the curve dimmed in the background, the decoded data over it, time true, continuous zoom down to the bits */
static void bvr_ev_label(char *out, const struct bv_ev *x)
{
    char *p = out;
    switch (x->kind) {
    case EK_BYTE: case EK_SPI: case EK_DATA: case EK_CAN_DATA: case EK_OW_BYTE: case EK_LIN_DATA: case EK_MB_DATA: bvr_val(out, x->v, 8); return;
    case EK_LIN_BREAK: p = put_str(p, "BREAK"); break;
    case EK_LIN_SYNC: p = put_str(p, "SYNC"); break;
    case EK_LIN_PID: p = put_str(p, "ID "); p = bv_fmt(p, x->v & 63, 0, 8); if (x->flags & FL_ERR) p = put_str(p, " P!"); break;
    case EK_LIN_CHK: p = put_str(p, x->flags & FL_ERR ? "CHK bad" : "CHK"); break;
    case EK_MB_ADDR: p = put_str(p, "A "); p = put_uint(p, x->v); break;
    case EK_MB_FUNC: p = put_str(p, "F "); p = put_uint(p, x->v & 0x7F); if (x->v & 0x80) p = put_str(p, " EXC"); break;
    case EK_MB_CRC: p = put_str(p, x->flags & FL_ERR ? "CRC bad" : "CRC"); break;
    case EK_START: p = put_str(p, "S"); break;
    case EK_RSTART: p = put_str(p, "Sr"); break;
    case EK_STOP: p = put_str(p, "P"); break;
    case EK_ADDR: p = put_str(p, "0x"); p = bv_fmt(p, x->v, 0, 8); p = put_str(p, x->flags & FL_READ ? " R" : " W"); if (x->flags & FL_NACK) p = put_str(p, " N"); break;
    case EK_CAN_ID: p = put_str(p, "0x"); p = bv_fmt(p, x->v, 0, x->flags & FL_EXT ? 32 : 12); break;
    case EK_CAN_CTRL: if (x->v & CTRL_FD) { p = put_str(p, x->v & CTRL_BRS ? "FD BRS " : "FD "); p = put_uint(p, x->v & 0xFF); p = put_str(p, " B"); } else { p = put_str(p, "DLC "); p = put_uint(p, x->v); } break;
    case EK_CAN_CRC: p = put_str(p, x->flags & FL_ERR ? "CRC bad" : "CRC"); break;
    case EK_CAN_ACK: p = put_str(p, x->flags & FL_NACK ? "NAK" : "ACK"); break;
    case EK_CAN_EOF: p = put_str(p, "EOF"); break;
    case EK_CAN_ERR: p = put_str(p, "ERR"); break;
    case EK_OW_RESET: p = put_str(p, x->v ? "RESET" : "RESET no presence"); break;
    case EK_OW_ROM: { p = put_str(p, "ROM 0x"); p = bv_fmt(p, x->v, 0, 8); const char *n = bv_ow_name(x->v); if (n) { *p++ = ' '; p = put_str(p, n); } break; }
    case EK_DMX_BREAK: p = put_str(p, "BREAK"); break;
    case EK_DMX_SLOT: p = put_uint(p, x->v); break;
    case EK_WS_PIX: p = put_str(p, "#"); p = bv_fmt(p, x->v, 0, 24); break;
    default: break;
    }
    *p = 0;
}

static int bvr_lane_y(int v, int lo, int span, int top, int bot) { int y = bot - (v - lo) * (bot - top) / span; return y < top - 2 ? top - 2 : y > bot + 2 ? bot + 2 : y; }

/* a dotted line (leader of a bubble) */
static void bvr_dots(int x0, int y0, int x1, int y1, unsigned col)
{
    int dx = x1 > x0 ? x1 - x0 : x0 - x1, dy = y1 > y0 ? y1 - y0 : y0 - y1, n = dx > dy ? dx : dy;
    for (int i = 0; i <= n; i += 2) fill(n ? x0 + (x1 - x0) * i / n : x0, n ? y0 + (y1 - y0) * i / n : y0, 1, 1, col, 255);
}
#define BVR_TAKEN 560
#define BVR_NBUB 8

/* an item of a record that left the ring of raw records: its min / max envelope (128 columns per record, busview.c env_store), the item as a marker */
static void bvr_env(int ex, int ey, int ew, int eh)
{
    const struct bv_env *e = busview_env_get();
    if (!e) return;
    panel(ex, ey, ew, eh, COL_PANEL, 240);
    int lanes = e->lanes, x0 = ex + 4, w = ew - 8, rul = 14, lh = (eh - rul - 6) / lanes;
    if (lh < 12 || w < 40) return;
    for (int lane = 0; lane < lanes; lane++) {
        int ly = ey + 3 + lane * lh, top = ly + 3, bot = ly + lh - 4, lo = 127, hi = -128;
        for (int c = 0; c < ENV_COLS; c++) { if (e->mn[lane][c] < lo) lo = e->mn[lane][c]; if (e->mx[lane][c] > hi) hi = e->mx[lane][c]; }
        int span = hi - lo > 4 ? hi - lo : 4;
        unsigned col = lane ? COL_CH2 : COL_CH1;
        fill(x0, top, w, 1, COL_TEXT3, 60); fill(x0, bot, w, 1, COL_TEXT3, 60);
        for (int px = 0; px < w; px++) {
            int c = px * ENV_COLS / w, mn = e->mn[lane][c], mx = e->mx[lane][c];
            int ya = bot - (mx - lo) * (bot - top) / span, yb = bot - (mn - lo) * (bot - top) / span;
            fill(x0 + px, ya, 1, yb - ya + 2, col, 150);
        }
        text(F_XS, ex + 6, ly + 10, lanes > 1 ? (lane == 0 ? "A" : "B") : "CH1", col, 'l');
    }
    int mx_ = x0 + (int)((long long)bvu.env_s * w / DET_N);
    if (mx_ >= x0 && mx_ < x0 + w) { fill(mx_, ey + 2, 1, eh - rul - 2, COL_INFO, 255); fill(mx_ - 2, ey + 2, 5, 3, COL_INFO, 255); }
    text(F_XS, ex + ew - 6, ey + eh - 4, "earlier record: coarse min / max curve, the item is marked", COL_TEXT3, 'r');
}

static void bvr_timeline(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_model();
    int w0, w1;
    busview_window(&w0, &w1);
    int x0 = l->x + 4, w = l->w - 8, ay = l->my, ah = l->fy - 2 - l->my;
    int ovh = 7, rul = 16, lanes = m->lanes ? m->lanes : 1;
    int top = ay + ovh + 6, bot = ay + ah - rul - 2, lh = (bot - top) / lanes;
    if (w < 40 || lh < 24) return;
    /* overview: the whole record, the decoded part and the window */
    fill(x0, ay + 1, w, 4, COL_TEXT3, 60);
    {
        int ea = DET_N, eb = 0;
        for (int i = 0; i < m->n_ev; i++) { if (m->ev[i].s < ea) ea = m->ev[i].s; if (m->ev[i].e > eb) eb = m->ev[i].e; }
        if (eb > ea) fill(x0 + ea * w / DET_N, ay + 1, (eb - ea) * w / DET_N + 1, 4, COL_INFO, 110);
        fill(x0 + w0 * w / DET_N, ay, (w1 - w0) * w / DET_N + 2, 6, COL_TEXT, 200);
    }
    /* lanes: the curve, dimmed (real), rebuilt from the events (bright line) or both */
    int bits_ok = 0;
    for (int lane = 0; lane < lanes; lane++) {
        int ch = m->lane_ch[lane], ly0 = top + lane * lh, ty = ly0 + 4, by = ly0 + lh - 5;
        unsigned col = ch == 1 ? COL_CH2 : COL_CH1;
        const signed char *sm = busview_lane_samples(lane), *rc = busview_lane_recon(lane);
        int lo = m->lane_lo[lane], hi = m->lane_hi[lane], span = hi - lo > 4 ? hi - lo : 4, prev_y = -1;
        fill(x0, ty, w, 1, COL_TEXT3, 45); fill(x0, by, w, 1, COL_TEXT3, 45);
        if (!sm) continue;
        for (int c = 0; c < w; c++) {
            int a = w0 + (int)((long long)c * (w1 - w0) / w), b = w0 + (int)((long long)(c + 1) * (w1 - w0) / w);
            if (b <= a) b = a + 1;
            if (a >= DET_N) break;
            if (b > DET_N) b = DET_N;
            if (bvc.curve != 1) {
                int mn = 127, mx = -128;
                for (int i = a; i < b; i++) { if (sm[i] < mn) mn = sm[i]; if (sm[i] > mx) mx = sm[i]; }
                int ya = bvr_lane_y(mx, lo, span, ty, by), yb = bvr_lane_y(mn, lo, span, ty, by);
                fill(x0 + c, ya, 1, yb - ya + 2, col, bvc.curve == 0 ? 120 : 70);
            }
            if (bvc.curve != 0) {
                int y = rc[(a + b) / 2] >= (lo + hi) / 2 ? ty : by;
                if (prev_y >= 0 && prev_y != y) fill(x0 + c, prev_y < y ? prev_y : y, 1, (prev_y < y ? y - prev_y : prev_y - y) + 2, COL_TEXT, 200);
                fill(x0 + c, y, 1, 2, COL_TEXT, 200);
                prev_y = y;
            }
        }
        text(F_XS, l->x + 6, ly0 + 13, lanes > 1 ? (lane == 0 ? (m->bus == DK_I2C ? "SCL" : "CLK") : (m->bus == DK_I2C ? "SDA" : bvc.spi_miso ? "MISO" : "MOSI")) : ch == 1 ? "CH2" : ch == 2 ? "CH1-CH2" : "CH1", col, 'l');
    }
    /* the data over the curve */
    int bh = lh * 30 / 100;
    if (bh > 30) bh = 30;
    if (bh < 16) bh = 16;
    int fnt = bh >= 26 ? F_M : bh >= 18 ? F_S : F_XS;
    int cur = bvu.cur, ppx = w * 1024 / (w1 - w0);                      /* pixels per sample x 1024 */
    static struct ov_rect tk[BVR_TAKEN]; int ntk = 0;                   /* what the bubbles must not cover: event bars, curve extents */
    struct ov_xl bub[BVR_NBUB]; int nbub = 0;
    for (int lane = 0; lane < lanes; lane++) {
        const signed char *sm = busview_lane_samples(lane);
        if (!sm || bvc.curve == 1) continue;
        int lo = m->lane_lo[lane], hi = m->lane_hi[lane], span = hi - lo > 4 ? hi - lo : 4, ty = top + lane * lh + 4, byy = top + lane * lh + lh - 5;
        for (int c = 0; c < w && ntk < BVR_TAKEN - 80; c += 8) {
            int a = w0 + (int)((long long)c * (w1 - w0) / w), b = w0 + (int)((long long)(c + 8) * (w1 - w0) / w), mn = 127, mx = -128;
            if (b <= a) b = a + 1;
            if (a >= DET_N) break;
            if (b > DET_N) b = DET_N;
            for (int i = a; i < b; i++) { if (sm[i] < mn) mn = sm[i]; if (sm[i] > mx) mx = sm[i]; }
            int ya = bvr_lane_y(mx, lo, span, ty, byy), yb = bvr_lane_y(mn, lo, span, ty, byy);
            tk[ntk].x = x0 + c; tk[ntk].y = ya - 1; tk[ntk].w = 8; tk[ntk].h = yb - ya + 4; ntk++;
        }
    }
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        if (x->e < w0 || x->s > w1 || !busview_ev_visible(i)) continue;
        int lane = x->lane < lanes ? x->lane : 0;
        int xa = bvr_tx(x->s, w0, w1, x0, w), xb = bvr_tx(x->e, w0, w1, x0, w);
        int cx0 = xa < x0 ? x0 : xa, cx1 = xb > x0 + w ? x0 + w : xb;
        if (cx1 <= cx0) cx1 = cx0 + 1;
        int by = top + lane * lh + (lh - bh) / 2, cell = x->nb ? (int)((long long)(x->e - x->s) * ppx / 1024 / x->nb) : 0;
        int is_cur = i == cur, rows = x->nb && (is_cur ? cell >= 5 : cell >= 12);
        if (rows) { by -= 7; bits_ok = 1; }
        int mk = busview_mark(i);
        unsigned kc = mk ? bvr_mk_col(mk) : bvr_ev_col(x);
        panel(cx0, by, cx1 - cx0 - (cx1 - cx0 > 3 ? 1 : 0), bh, COL_PANEL, is_cur ? 250 : 215);
        if (mk) { fill(cx0, by - 5, cx1 - cx0, 4, kc, 255); fill(cx0, by, 1, bh, kc, 255); fill(cx1 - 1, by, 1, bh, kc, 255); }
        fill(cx0, by, cx1 - cx0, 2, kc, is_cur ? 255 : 210);
        fill(cx0, by + bh - 2, cx1 - cx0, 2, kc, is_cur ? 255 : 210);
        char t[40];
        bvr_ev_label(t, x);
        if (t[0] && text_w(fnt, t) + 6 <= cx1 - cx0) text(fnt, (cx0 + cx1) / 2, by + (bh + bvr_asc[fnt]) / 2 - 1, t, x->kind == EK_WS_PIX ? kc : bvr_hi_col(x, x->kind == EK_ADDR || x->kind == EK_CAN_ID || x->kind == EK_LIN_PID || x->kind == EK_MB_ADDR), 'c');
        else if (t[0] && nbub < BVR_NBUB && (bvr_ev_err(x) || x->kind == EK_START || x->kind == EK_RSTART || x->kind == EK_STOP || x->kind == EK_CAN_ERR)) {
            struct ov_xl *b = &bub[nbub++];
            b->ax = (short)((cx0 + cx1) / 2); b->ay = (short)by; b->col = bvr_ev_err(x) ? 4 : 3; b->placed = 0;
            char *q = b->text; if (bvr_ev_err(x) && t[0] != 'E') *q++ = '!';
            for (int k = 0; t[k] && q < b->text + 15; k++) *q++ = t[k];
            *q = 0;
        }
        if (ntk < BVR_TAKEN) { tk[ntk].x = cx0; tk[ntk].y = by; tk[ntk].w = cx1 - cx0; tk[ntk].h = bh + (rows ? 24 : 0); ntk++; }
        if (is_cur) {
            fill(cx0, top, cx1 - cx0, lanes * lh, COL_INFO, 30);
            fill(cx0, top, 1, lanes * lh, COL_INFO, 255); fill(cx1 - 1, top, 1, lanes * lh, COL_INFO, 255);
        }
        if (rows) {
            int ry = by + bh + 2, rh = 17;
            const signed char *sm = busview_lane_samples(lane);
            int lo = m->lane_lo[lane], hi = m->lane_hi[lane], span = hi - lo > 4 ? hi - lo : 4, ty = top + lane * lh + 4, byy = top + lane * lh + lh - 5;
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                int bx = bvr_tx(b->s, w0, w1, x0, w), bx2 = bvr_tx(b->e, w0, w1, x0, w), cw = bx2 - bx;
                if (bx2 < x0 || bx > x0 + w) continue;
                unsigned bc = b->kind == BB_STUFF ? COL_STOP : b->kind == BB_ACK ? (b->v ? COL_STOP : COL_RUN) : COL_TEXT;
                panel(bx < x0 ? x0 : bx, ry, (bx2 > x0 + w ? x0 + w : bx2) - (bx < x0 ? x0 : bx) - 1, rh, COL_PANEL, 230);
                if (cw >= 9) { char u[2] = {(char)('0' + b->v), 0}; text(F_S, (bx + bx2) / 2, ry + 13, u, bc, 'c'); }
                fill(bx, top + lane * lh, 1, lh, COL_TEXT3, 70);
                if (b->c0 >= w0 && b->c0 < w1 && sm) {
                    int sx = bvr_tx(b->c0, w0, w1, x0, w), sy = bvr_lane_y(sm[b->c0], lo, span, ty, byy);
                    fill(sx - 1, sy - 1, 3, 3, COL_WAIT, 255);
                }
                if (cw >= 16) {
                    static const char kl[16] = {'S', 'D', 'P', 'T', 'A', 'x', 'S', 'I', 'C', 'R', '-', 'E', 'a', 'W', 'p', 'R'};
                    char u[2] = {kl[b->kind & 15], 0};
                    text(F_XS, (bx + bx2) / 2, ry + rh + 10, u, b->kind == BB_STUFF ? COL_STOP : COL_TEXT3, 'c');
                }
            }
        }
    }
    (void)bits_ok;
    bvu.bub = 0;
    if (nbub) {
        int px = x0, py = ay + 10, pw = w, ph = bot - py;
        bvu.bub = ph > 16 ? overlay_place_xlabels(bub, nbub, px, py, pw, ph, tk, ntk, text_w, F_XS, 10) : 0;
        if (bvu.bub > 0)
            for (int i = 0; i < nbub; i++) {
                const struct ov_xl *b = &bub[i];
                if (!b->placed) continue;
                unsigned bc = b->col == 4 ? COL_STOP : COL_INFO;
                int ex = b->ax < b->x + 2 ? b->x + 2 : b->ax > b->x + b->w - 2 ? b->x + b->w - 2 : b->ax, ey2 = b->y + b->h / 2 < b->ay ? b->y + b->h : b->y;
                bvr_dots(ex, ey2, b->ax, b->ay, bc);
                panel(b->x, b->y, b->w, b->h, COL_PANEL, 245);
                fill(b->x, b->y, 2, b->h, bc, 255);
                text(F_XS, b->x + 6, b->y + b->h - 5, b->text, bc, 'l');
            }
    }
    /* ruler */
    int ry = ay + ah - 3;
    fill(x0, ry - 10, w, 1, COL_TEXT3, 120);
    long long span_ns = (long long)(w1 - w0) * m->period_ns, step = 1;
    while (span_ns / step > 7) step *= span_ns / step > 14 ? 10 : 2 + (span_ns / step > 10 ? 3 : 0);
    long long t0ns = (long long)w0 * m->period_ns;
    for (long long t = (t0ns / step + 1) * step; t < t0ns + span_ns; t += step) {
        int tx = x0 + (int)((t - t0ns) * w / span_ns);
        fill(tx, ry - 10, 1, 4, COL_TEXT3, 200);
        char u[24]; char *p = put_time_ns(u, (unsigned long long)t); *p = 0;
        text(F_XS, tx, ry, u, COL_TEXT3, 'c');
    }
}

/* layout 2: the view of the bus (busnode.c): CAN node table, DMX grid, WS2812 matrix, UART text */
static int bvr_lay(const struct bv_model *m)
{
    int lay = busview_layout();
    if (lay == 2 && BV_IS_CAN(m->bus) && bvu.hist) lay = 1;
    return lay;
}

static unsigned bvr_contrast(unsigned rgb)
{
    unsigned lum = ((rgb >> 16 & 255) * 77 + (rgb >> 8 & 255) * 150 + (rgb & 255) * 29) >> 8;
    return lum > 120 ? RGB(0, 0, 0) : RGB(255, 255, 255);
}

static unsigned bvr_rgb(unsigned c) { return (unsigned)RGB(c >> 16 & 255, c >> 8 & 255, c & 255); }

static void bvr_box(int x, int y, int w, int h, unsigned col)
{
    fill(x - 2, y - 2, w + 4, 2, col, 255); fill(x - 2, y + h, w + 4, 2, col, 255);
    fill(x - 2, y - 2, 2, h + 4, col, 255); fill(x + w, y - 2, 2, h + 4, col, 255);
}

static void bvr_cut(char *s, int font, int maxw)
{
    int n = 0;
    while (s[n]) n++;
    if (text_w(font, s) <= maxw) return;
    while (n > 3 && text_w(font, s) + text_w(font, "..") > maxw) s[--n] = 0;
    s[n] = '.'; s[n + 1] = '.'; s[n + 2] = 0;
}
static void bvr_cut_text(int x, int y, int font, char *s, unsigned col, int maxw) { bvr_cut(s, font, maxw); text(font, x, y, s, col, 'l'); }

/* CAN / CAN FD: one row per identifier */
static void bvr_nodes(const struct bvr_lay *l)
{
    int rowh = bvr_asc[F_M] + 12, x0 = l->x + 6, maxx = l->x + l->w - 6;
    int cx[5];
    cx[0] = x0; cx[1] = cx[0] + text_w(F_M, "0x1FFFFFFF") + 18; cx[2] = cx[1] + text_w(F_M, "FD EXT") + 12;
    cx[3] = cx[2] + text_w(F_M, "99999+ !99") + 10; cx[4] = cx[3] + text_w(F_M, "999.9 ms~") + 12;
    char t[160], *p = put_uint(t, (unsigned)bnt.count);
    p = put_str(p, bnt.count == 1 ? " identifier, " : " identifiers, "); p = put_uint(p, bnt.frames); p = put_str(p, " frames seen (at least: the time between records is not seen, ");
    p = put_uint(p, bnt.epoch); p = put_str(p, " gaps)");
    if (bnt.bad) { p = put_str(p, ", "); p = put_uint(p, bnt.bad); p = put_str(p, " cut or damaged"); }
    if (bnt.lost_ids) { p = put_str(p, ", "); p = put_uint(p, bnt.lost_ids); p = put_str(p, " frames of further identifiers not listed"); }
    *p = 0;
    bvr_cut_text(x0, l->my + 12, F_XS, t, COL_TEXT2, l->w - 16);
    int hy = l->my + 26;
    text(F_XS, cx[0], hy, "ID", COL_TEXT3, 'l'); text(F_XS, cx[1], hy, "TYPE", COL_TEXT3, 'l'); text(F_XS, cx[2], hy, "FRAMES", COL_TEXT3, 'l');
    text(F_XS, cx[3], hy, "PERIOD", COL_TEXT3, 'l'); text(F_XS, cx[4], hy, "DATA", COL_TEXT3, 'l');
    fill(l->x + 4, hy + 4, l->w - 8, 1, COL_TEXT3, 100);
    int ry0 = hy + 7, nrows = (l->my + l->mh - 30 - ry0) / rowh;
    static short vis[BN_MAX];
    int nv = 0, sel = -1;
    for (int i = 0; i < bnt.count; i++) if (busview_node_visible(i)) { if (bvu.ncur >= 0 && (int)bnt.n[i].id == bvu.ncur) sel = nv; vis[nv++] = (short)i; }
    if (nrows < 1) nrows = 1;
    int first = 0;
    if (sel >= 0 && nv > nrows) { first = sel - nrows / 2; if (first < 0) first = 0; if (first > nv - nrows) first = nv - nrows; }
    busview_grid_geo(x0, ry0, 0, rowh, 1, nrows);
    for (int r = 0; r < nrows && first + r < nv; r++) {
        const struct bn_node *n = &bnt.n[vis[first + r]];
        int y = ry0 + r * rowh, by = y + 1, bh = rowh - 3, isel = bvu.ncur >= 0 && (int)n->id == bvu.ncur;
        if (isel) fill(l->x + 2, y, l->w - 4, rowh - 1, COL_INFO, 28);
        char s[40]; char *q = put_str(s, "0x"); q = bv_fmt(q, n->id, 0, n->ext ? 32 : 12); *q = 0;
        bvr_chip(cx[0], by, bh, s, F_M, bvc.hilite == 1 ? COL_WAIT : COL_PANEL, bvc.hilite == 1 ? COL_BG : COL_WAIT, isel, cx[1] - 2);
        text(F_M, cx[1], y + rowh - 6, n->rtr ? "RTR" : n->fd ? (n->ext ? "FD EXT" : "FD STD") : n->ext ? "EXT" : "STD", n->fd ? COL_WAIT : COL_TEXT2, 'l');
        q = put_uint(s, n->cnt); if (n->cross) *q++ = '+'; *q = 0;
        int e2 = text(F_M, cx[2], y + rowh - 6, s, COL_TEXT, 'l');
        if (n->errs) { q = put_str(s, " !"); q = put_uint(q, n->errs); *q = 0; text(F_M, e2, y + rowh - 6, s, COL_STOP, 'l'); }
        if (n->npair) { q = put_time_ns(s, n->pmin); if (bn_irregular(n)) *q++ = '~'; *q = 0; text(F_M, cx[3], y + rowh - 6, s, bn_irregular(n) ? COL_WAIT : COL_TEXT2, 'l'); }
        else text(F_M, cx[3], y + rowh - 6, "-", COL_TEXT3, 'l');
        int x = cx[4], gsz = 1 << bvc.group;
        for (int k = 0; k < n->n; k++) {
            bvr_val(s, n->data[k], 8);
            int w = text_w(F_M, s) + 10, vary = k < 64 && (n->ever >> k & 1), chg = k < 64 && (n->chg >> k & 1);
            if (x + w > maxx) { text(F_M, maxx, y + rowh - 6, "..", COL_TEXT2, 'r'); break; }
            if (n->cnt < 2) { panel(x, by, w, bh, COL_PANEL, 235); text(F_M, x + 5, by + (bh + bvr_asc[F_M]) / 2 - 1, s, COL_TEXT2, 'l'); }
            else if (chg) { panel(x, by, w, bh, COL_WAIT, 255); text(F_M, x + 5, by + (bh + bvr_asc[F_M]) / 2 - 1, s, COL_BG, 'l'); }
            else if (vary) { panel(x, by, w, bh, COL_PANEL, 235); text(F_M, x + 5, by + (bh + bvr_asc[F_M]) / 2 - 1, s, COL_INFO, 'l'); fill(x, by + bh - 2, w, 2, COL_INFO, 255); }
            else text(F_M, x + 5, by + (bh + bvr_asc[F_M]) / 2 - 1, s, COL_TEXT3, 'l');
            x += w + 2 + ((k + 1) % gsz == 0 ? 6 : 0);
        }
    }
    if (!nv) text(F_M, l->x + l->w / 2, l->my + l->mh / 2, bnt.count ? "no identifier passes the filter" : "no complete frame seen yet", COL_TEXT3, 'c');
    p = put_str(t, "data: dim = stable, boxed = varies, amber = changed since the frame before");
    if (nv > nrows) { p = put_str(p, "   "); p = put_uint(p, (unsigned)(nv - nrows)); p = put_str(p, " more rows: turn V0"); }
    *p = 0;
    bvr_cut_text(x0, l->my + l->mh - 16, F_XS, t, COL_TEXT3, l->w - 16);
    p = put_str(t, "period = shortest gap between two frames inside one record, - = not measurable   + = at least   ~ = irregular");
    *p = 0;
    bvr_cut_text(x0, l->my + l->mh - 4, F_XS, t, COL_TEXT3, l->w - 16);
}

/* DMX: the universe as a grid of cells */
static unsigned dmx_cfg_len(void) { static const unsigned n[6] = {0, 512, 256, 128, 64, 32}; return n[bvc.dmx_len % 6]; }
static void bvr_dmx_grid(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    int cols, rows;
    bn_dmx_grid(bvc.dmx_grid, &cols, &rows);
    int cells = cols * rows, selslot = -1;
    if (!bvu.hist) selslot = bvu.scur;
    else if (bvr_cur >= 0 && bvr_cur < m->n_ev && m->ev[bvr_cur].kind == EK_DMX_SLOT && m->ev[bvr_cur].idx != DMX_FLOAT) selslot = m->ev[bvr_cur].idx;
    int page = selslot >= 1 ? (selslot - 1) / cells : 0, base = page * cells;
    char t[200], *p = put_str(t, "slots "); p = put_uint(p, (unsigned)base + 1); p = put_str(p, " .. "); p = put_uint(p, (unsigned)(base + cells > 512 ? 512 : base + cells));
    p = put_str(p, "   seen "); p = put_uint(p, (unsigned)m->dmx_have_n); p = put_str(p, "   start code "); if (m->dmx_have[0]) { p = put_str(p, "0x"); p = bv_fmt(p, m->dmx[0], 0, 8); } else p = put_str(p, "-");
    p = put_str(p, "   break "); p = put_uint(p, (unsigned)m->dmx_break_us); p = put_str(p, " us   MAB "); p = put_uint(p, (unsigned)m->dmx_mab_us); p = put_str(p, " us");
    if (!bvu.hist) { p = put_str(p, "   frame "); if (bst.dmx_len) p = put_uint(p, (unsigned)bst.dmx_len), p = put_str(p, " slots"); else if (bvc.dmx_len) p = put_uint(p, dmx_cfg_len()), p = put_str(p, " slots (set)"); else p = put_str(p, "length not seen"); }
    if (cells < 512) { p = put_str(p, "   page "); p = put_uint(p, (unsigned)page + 1); p = put_str(p, " of "); p = put_uint(p, (unsigned)(512 / cells)); }
    *p = 0;
    bvr_cut_text(l->x + 8, l->my + 12, F_XS, t, COL_TEXT2, l->w - 16);
    int lm = text_w(F_XS, "512") + 8, gx = l->x + 6 + lm, gy = l->my + 20;
    int gw = l->x + l->w - 6 - gx, gh = l->my + l->mh - 18 - gy;
    int cw = gw / cols, ch = gh / rows;
    if (cw < 2) cw = 2;
    if (ch < 2) ch = 2;
    busview_grid_geo(gx, gy, cw, ch, cols, rows);
    int fnt = ch >= bvr_asc[F_S] + 4 && cw >= text_w(F_S, "255") + 4 ? F_S : F_XS;
    int numbers = bvc.dmx_num && ch >= bvr_asc[fnt] + 3;
    int radix = bvc.radix == 1 ? 1 : 0;                              /* decimal, else hex; a cell too narrow for three digits takes two hex digits */
    if (radix == 1 && cw < text_w(fnt, "255") + 2) radix = 0;
    if (radix == 0 && cw < text_w(fnt, "FF") + 2) numbers = 0;
    for (int r = 0; r < rows; r++) {
        int y = gy + r * ch;
        if (ch >= bvr_asc[F_XS] + 2 || r % 4 == 0) { p = put_uint(t, (unsigned)(base + r * cols + 1)); *p = 0; text(F_XS, gx - 5, y + (ch + bvr_asc[F_XS]) / 2 - 1, t, COL_TEXT3, 'r'); }
        for (int c = 0; c < cols; c++) {
            int slot = base + r * cols + c + 1, x = gx + c * cw;
            if (slot > 512) continue;
            if (!m->dmx_have[slot]) { fill(x, y, cw - 1, ch - 1, COL_TEXT3, 22); continue; }
            unsigned rgb = bn_ramp(m->dmx[slot]);
            fill(x, y, cw - 1, ch - 1, bvr_rgb(rgb), 255);
            if (numbers) { char s[8]; if (radix == 1) { char *q = put_uint(s, m->dmx[slot]); *q = 0; } else { char *q = bv_fmt(s, m->dmx[slot], 0, 8); *q = 0; } text(fnt, x + (cw - 1) / 2, y + (ch - 1 + bvr_asc[fnt]) / 2 - 1, s, bvr_contrast(rgb), 'c'); }
        }
    }
    if (selslot >= base + 1 && selslot <= base + cells) { int i = selslot - base - 1; bvr_box(gx + i % cols * cw, gy + i / cols * ch, cw - 1, ch - 1, COL_TEXT); }
    int ly = l->my + l->mh - 5;
    text(F_XS, l->x + l->w - 8, ly, "255", COL_TEXT3, 'r');
    int rx = l->x + l->w - 8 - text_w(F_XS, "255") - 4 - 96;
    for (int i = 0; i < 96; i++) fill(rx + i, ly - 8, 1, 8, bvr_rgb(bn_ramp(i * 255 / 95)), 255);
    text(F_XS, rx - 4, ly, "0", COL_TEXT3, 'r');
    fill(rx - 4 - text_w(F_XS, "0") - 90, ly - 8, 10, 8, COL_TEXT3, 22);
    text(F_XS, rx - 4 - text_w(F_XS, "0") - 76, ly, "not seen", COL_TEXT3, 'l');
}

/* WS2812 / SK6812: the LEDs with their real colours */
static void bvr_ws_matrix(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    int mcols = bn_ws_grid_w[bvc.ws_grid % BN_WS_GRIDS], mrows = bn_ws_grid_h[bvc.ws_grid % BN_WS_GRIDS];
    int top = -1;
    for (int i = 0; i < WS_MAX; i++) if (m->ws_have[i]) top = i;
    int nl = top + 1, flen = mcols ? mcols * mrows : m->ws_frame_n;
    if (flen > nl) nl = flen;
    int cols = mcols, rows = mrows;
    char t[200], *p;
    int selled = -1;
    if (!bvu.hist) selled = bvu.scur;
    else if (bvr_cur >= 0 && bvr_cur < m->n_ev && m->ev[bvr_cur].kind == EK_WS_PIX && m->ev[bvr_cur].idx != WS_FLOAT) selled = m->ev[bvr_cur].idx;
    int ax = l->x + 8, ay = l->my + 22, aw = l->w - 16, ah = l->my + l->mh - 8 - ay;
    int cw, ch;
    if (mcols) {
        cw = aw / cols; ch = ah / rows;
        if (cw > ch) cw = ch; else ch = cw;
        if (cw < 2) cw = ch = 2;
    } else {
        int s = 48;
        for (;; s -= 2) { cols = aw / s; if (cols < 1) cols = 1; rows = (nl + cols - 1) / (cols > 0 ? cols : 1); if (rows < 1) rows = 1; if (rows * s <= ah || s <= 4) break; }
        cw = ch = s;
        if (nl <= cols) cols = nl > 0 ? nl : 1;
    }
    int gw = cols * cw, gx = ax + (aw - gw) / 2, gy = ay;
    busview_grid_geo(gx, gy, cw, ch, cols, rows);
    p = put_uint(t, (unsigned)m->ws_known); p = put_str(p, " LEDs seen");
    if (flen > 0 && !mcols) { p = put_str(p, " of "); p = put_uint(p, (unsigned)flen); }
    else if (mcols) { p = put_str(p, " of "); p = put_uint(p, (unsigned)(mcols * mrows)); }
    p = put_str(p, flen > 0 ? "   frame length " : "   frame length not seen"); if (flen > 0) { p = put_uint(p, (unsigned)flen); p = put_str(p, mcols ? " (set by the matrix size)" : " (from a complete frame)"); }
    { int o = bvc.ws_rgb % WS_ORDERS; p = put_str(p, "   "); p = put_str(p, o % 6 == 0 ? "GRB" : o % 6 == 1 ? "RGB" : o % 6 == 2 ? "BRG" : o % 6 == 3 ? "GBR" : o % 6 == 4 ? "RBG" : "BGR"); p = put_str(p, o >= 6 ? "W, 4 bytes per LED" : ", 3 bytes per LED"); }
    if (mcols) { p = put_str(p, bvc.ws_opt & 1 ? "   zigzag from " : "   rows from "); p = put_str(p, ((bvc.ws_opt >> 1) & 3) == 0 ? "top left" : ((bvc.ws_opt >> 1) & 3) == 1 ? "top right" : ((bvc.ws_opt >> 1) & 3) == 2 ? "bottom left" : "bottom right"); }
    else p = put_str(p, "   strip");
    *p = 0;
    bvr_cut_text(l->x + 8, l->my + 12, F_XS, t, COL_TEXT2, l->w - 16);
    int outside = 0;
    for (int i = 0; i < (mcols ? mcols * mrows : nl) && i < WS_MAX; i++) {
        int c = i % cols, r = i / cols;
        if (mcols && !bn_ws_cell(i, cols, rows, bvc.ws_opt, &c, &r)) continue;
        int x = gx + c * cw, y = gy + r * ch, w = cw > 6 ? cw - 2 : cw - 1, h = ch > 6 ? ch - 2 : ch - 1;
        if (!m->ws_have[i]) { fill(x, y, w, h, COL_TEXT3, 22); continue; }
        int rr, gg, bb;
        bn_ws_color(m->ws[i], &rr, &gg, &bb);
        if (!rr && !gg && !bb) { fill(x, y, w, h, COL_PANEL, 255); fill(x, y, w, 1, COL_TEXT3, 160); fill(x, y + h - 1, w, 1, COL_TEXT3, 160); fill(x, y, 1, h, COL_TEXT3, 160); fill(x + w - 1, y, 1, h, COL_TEXT3, 160); }
        else fill(x, y, w, h, RGB(rr, gg, bb), 255);
    }
    for (int i = mcols ? mcols * mrows : WS_MAX; i < WS_MAX; i++) if (m->ws_have[i]) outside++;
    if (selled >= 0) {
        int c = selled % cols, r = selled / cols;
        if (!mcols || bn_ws_cell(selled, cols, rows, bvc.ws_opt, &c, &r)) bvr_box(gx + c * cw, gy + r * ch, cw > 6 ? cw - 2 : cw - 1, ch > 6 ? ch - 2 : ch - 1, COL_TEXT);
    }
    if (outside) { p = put_uint(t, (unsigned)outside); p = put_str(p, " more LEDs seen beyond the matrix: choose a larger GRID"); *p = 0; text(F_XS, l->x + l->w - 8, l->my + l->mh - 4, t, COL_STOP, 'r'); }
}

/* UART: the stream as text */
static int bvr_tfont = F_L;
static int bvr_tok_w(int kind, unsigned v)
{
    char s[8];
    if (kind == 0 || kind == 3) { s[0] = v >= 32 && v < 127 ? (char)v : '?'; s[1] = 0; return text_w(bvr_tfont, s) + (kind == 3 ? 4 : 0); }
    if (kind == 2) return text_w(bvr_tfont, "~") + 8;
    const char *n = bn_ctl_name(v);
    if (n) return text_w(F_XS, n) + 8;
    char *q = bv_fmt(s, v, 0, 8); *q = 0;
    return text_w(F_XS, s) + 8;
}

static void bvr_text(const struct bvr_lay *l)
{
    const struct bv_model *m = busview_dmodel();
    static unsigned char vis[BV_MAXEV];
    static struct bn_tok tk[BN_TOK_MAX];
    int nvis = 0, fnt = F_XL, lines = 1, n = 0, lh = 0, rows = 1;
    for (int i = 0; i < m->n_ev; i++) { vis[i] = (unsigned char)busview_dev_visible(i); nvis += vis[i]; }
    int aw = l->w - 20, ah = l->mh - 22;
    for (;; fnt = fnt == F_XL ? F_L : F_M) {
        bvr_tfont = fnt; lh = bvr_asc[fnt] + 10;
        n = bn_text_layout(m, vis, aw, bvr_tok_w, tk, BN_TOK_MAX, &lines);
        rows = ah / lh; if (rows < 1) rows = 1;
        if (fnt == F_M || lines <= rows) break;
    }
    int sel = -1, first = lines > rows ? lines - rows : 0;
    for (int k = 0; k < n; k++) if (tk[k].ev == bvr_cur) sel = k;
    if (sel >= 0 && lines > rows) { first = tk[sel].line - rows / 2; if (first < 0) first = 0; if (first > lines - rows) first = lines - rows; }
    int nchar = 0, nctl = 0, ngap = 0;
    for (int k = 0; k < n; k++) { if (tk[k].kind == 0) nchar++; else if (tk[k].kind == 2) ngap++; else nctl++; }
    char t[160], *p = put_uint(t, (unsigned)nchar); p = put_str(p, " characters, "); p = put_uint(p, (unsigned)nctl); p = put_str(p, " control / error marks, "); p = put_uint(p, (unsigned)ngap);
    p = put_str(p, " gaps (~ = time between records that was not seen)");
    *p = 0;
    bvr_cut_text(l->x + 10, l->my + 12, F_XS, t, COL_TEXT2, l->w - 20);
    busview_grid_geo(l->x + 10, l->my + 18, 0, lh, 1, rows);
    int x0 = l->x + 10, y0 = l->my + 18;
    for (int k = 0; k < n; k++) {
        const struct bn_tok *q = &tk[k];
        if (q->line < first || q->line >= first + rows) continue;
        int x = x0 + q->x, y = y0 + (q->line - first) * lh, w = q->w, h = lh - 2;
        const struct bv_ev *e = &m->ev[q->ev];
        char s[8];
        int mk = busview_dmark(q->ev);
        if (q->kind == 0) { s[0] = (char)e->v; s[1] = 0; text(fnt, x, y + bvr_asc[fnt] + 4, s, mk ? COL_WAIT : COL_TEXT, 'l'); }
        else if (q->kind == 3) { panel(x, y, w, h, COL_STOP, 110); s[0] = e->v >= 32 && e->v < 127 ? (char)e->v : '?'; s[1] = 0; text(fnt, x + 2, y + bvr_asc[fnt] + 4, s, COL_TEXT, 'l'); }
        else if (q->kind == 2) { panel(x, y, w - 2, h, COL_PANEL, 235); text(fnt, x + w / 2 - 1, y + bvr_asc[fnt] + 4, "~", COL_STOP, 'c'); }
        else {
            const char *nm = bn_ctl_name(e->v & 255);
            if (!nm) { char *z = bv_fmt(s, e->v & 255, 0, 8); *z = 0; nm = s; }
            panel(x, y + 2, w - 2, h - 4, COL_PANEL, 235);
            text(F_XS, x + w / 2 - 1, y + (h + bvr_asc[F_XS]) / 2 + 1, nm, COL_WAIT, 'c');
        }
        if (mk) bvr_frame(x, y, w - 2, h, mk);
        if (q->ev == bvr_cur) { fill(x - 1, y, w, 2, COL_INFO, 255); fill(x - 1, y + h - 1, w, 2, COL_INFO, 255); }
    }
    if (!nvis) text(F_M, l->x + l->w / 2, l->my + l->mh / 2, "no character passes the filter", COL_TEXT3, 'c');
}

/* the whole view */
static const char *bvr_name(int bus)
{
    switch (bus) {
    case DK_UART: return "UART"; case DK_I2C: return "I2C"; case DK_SPI: return "SPI"; case DK_CAN: return "CAN";
    case DK_LIN: return "LIN"; case DK_MODBUS: return "Modbus RTU"; case DK_CANFD: return "CAN FD";
    case DK_ONEWIRE: return "1-Wire"; case DK_DMX: return "DMX512"; case DK_WS2812: return "WS2812"; default: return "BUS";
    }
}

static void draw_busview(const struct bv_geo *g)
{
    const struct bv_model *m = busview_model();
    struct bvr_lay l;
    int lay = bvr_lay(m), timeline = lay == 0;
    l.x = g->x; l.y = g->y; l.w = g->w; l.h = g->h;
    l.hy = g->y; l.hh = 8 + bvr_asc[F_SB] + bvr_asc[F_XS] + 8;
    l.fh = bvr_asc[F_XS] + 8; l.fy = g->y + g->h - l.fh;
    l.sh = g->h * 32 / 100; if (l.sh < 100) l.sh = 100;
    l.sy = l.fy - l.sh - 2;
    l.my = l.hy + l.hh + 2; l.mh = l.sy - l.my - 2;
    panel(g->x, g->y, g->w, g->h, COL_BG, 250);
    /* header: the title on the left (cut at 45 % where the band for hints of other modules starts), the state on the right */
    fill(g->x, l.hy, 3, l.hh, bvu.frozen ? COL_WAIT : COL_RUN, 255);
    {
        const char *ttl = bv_card.title[0] ? bv_card.title : bvr_name(m->bus);
        char tt[48]; int n = 0;
        while (ttl[n] && n < 46) { tt[n] = ttl[n]; n++; }
        tt[n] = 0;
        while (n > 4 && text_w(F_SB, tt) > g->w * 45 / 100 - 16) tt[--n] = 0;
        text(F_SB, g->x + 12, l.hy + 8 + bvr_asc[F_SB], tt, COL_TEXT, 'l');
    }
    text(F_SB, g->x + g->w - 8, l.hy + 8 + bvr_asc[F_SB], bvu.frozen ? "HELD" : bvu.stale ? "WAITING" : "LIVE", bvu.frozen ? COL_WAIT : bvu.stale ? COL_TEXT3 : COL_RUN, 'r');
    char t[352], *p = put_uint(t, (unsigned)m->n_ev); p = put_str(p, " events");  /* worst case about 180 bytes + 90 of busview_status */
    if (m->n_msg > 1 || BV_IS_CAN(m->bus) || m->bus == DK_I2C || m->bus == DK_SPI) { p = put_str(p, ", "); p = put_uint(p, (unsigned)m->n_msg); p = put_str(p, BV_IS_CAN(m->bus) || m->bus == DK_LIN || m->bus == DK_MODBUS ? " frames" : m->bus == DK_SPI ? " bursts" : " messages"); }
    p = put_str(p, ", errors "); p = put_uint(p, (unsigned)m->nerr);
    if (m->trunc) p = put_str(p, " (list full)");
    if (!timeline) { p = put_str(p, "   stream "); p = put_uint(p, (unsigned)bst.n); p = put_str(p, " ev, "); p = put_uint(p, bst.gaps); p = put_str(p, " gaps"); }
    if (bvu.hist) p = put_str(p, "   stored record");
    p = put_str(p, "   decode "); p = put_uint(p, bvu.cost_us); p = put_str(p, " us");
    if (bvu.stale) { p = put_str(p, "   last data "); p = put_uint(p, bvu.age_ms / 100u / 10u); p = put_str(p, " s ago"); }
    if (m->bus == DK_SPI) p = put_str(p, "   frames from clock gaps, 1 data line");
    p = busview_status(p);
    *p = 0;
    text(F_XS, g->x + 12, l.hy + l.hh - 6, t, COL_TEXT2, 'l');
    fill(g->x + 4, l.hy + l.hh, g->w - 8, 1, COL_TEXT3, 100);
    if (timeline) {
        l.my = l.hy + l.hh + 2;
        if (bvu.env && busview_env_get() && !bvu.hist) bvr_env(l.x, l.my, l.w, l.fy - 2 - l.my);
        else bvr_timeline(&l);
    } else {
        bvr_cur = busview_dcur();
        if (lay == 2) {
            l.mh = l.fy - 2 - l.my;
            switch (m->bus) {
            case DK_UART: bvr_text(&l); break;
            case DK_DMX: bvr_dmx_grid(&l); break;
            case DK_WS2812: bvr_ws_matrix(&l); break;
            default: bvr_nodes(&l); break;
            }
        } else {
            switch (m->bus) {
            case DK_UART: bvr_uart(&l); break;
            case DK_CAN: case DK_CANFD: bvr_can(&l); break;
            case DK_DMX: bvr_dmx(&l); break;
            case DK_WS2812: bvr_ws(&l); break;
            default: bvr_rows(&l); break;
            }
            if (bvu.env && busview_env_get() && !bvu.hist) bvr_env(l.x, l.sy, l.w, l.sh);
            else bvr_strip(&l);
        }
    }
    /* footer: the event under the cursor and the V0 hints */
    char f[260];
    p = f;
    if (!timeline && !bvu.hist) {
        int dc = busview_dcur();
        if (lay == 2 && BV_IS_CAN(m->bus)) {
            const struct bn_node *n = 0;
            for (int i = 0; i < bnt.count; i++) if (bvu.ncur >= 0 && (int)bnt.n[i].id == bvu.ncur) n = &bnt.n[i];
            if (!n) p = put_str(p, "turn V0: select an identifier");
            else {
                p = put_str(p, "ID 0x"); p = bv_fmt(p, n->id, 0, n->ext ? 32 : 12); p = put_str(p, "  "); p = put_uint(p, n->cnt); p = put_str(p, n->cross ? "+ frames" : " frames");
                if (n->npair) { p = put_str(p, "  period "); p = put_time_ns(p, n->pmin); if (n->pmax > n->pmin) { p = put_str(p, " .. "); p = put_time_ns(p, n->pmax); } p = put_str(p, " ("); p = put_uint(p, n->npair); p = put_str(p, " intervals)"); }
                else p = put_str(p, "  period not measurable");
                int nv = 0, nc = 0;
                for (int k = 0; k < n->n && k < 64; k++) { nv += (int)(n->ever >> k & 1); nc += (int)(n->chg >> k & 1); }
                p = put_str(p, "  "); p = put_uint(p, (unsigned)(n->n - nv)); p = put_str(p, " bytes stable, "); p = put_uint(p, (unsigned)nv); p = put_str(p, " varying");
                if (n->errs) { p = put_str(p, ", "); p = put_uint(p, n->errs); p = put_str(p, " bad CRC"); }
            }
        }
        else if (lay == 2 && m->bus == DK_WS2812 && bvu.scur >= 0) {
            const struct bv_model *dm = busview_dmodel();
            unsigned v = dm->ws[bvu.scur % WS_MAX];
            p = put_str(p, "LED "); p = put_uint(p, (unsigned)bvu.scur + 1); p = put_str(p, "   R "); p = put_uint(p, v >> 16 & 255); p = put_str(p, "  G "); p = put_uint(p, v >> 8 & 255); p = put_str(p, "  B "); p = put_uint(p, v & 255);
            if (v >> 24) { p = put_str(p, "  W "); p = put_uint(p, v >> 24); }
            p = put_str(p, "   #"); p = bv_fmt(p, v & 0xFFFFFF, 0, 24);
        }
        else if (m->bus == DK_DMX && bvu.scur >= 0) { const struct bv_model *dm = busview_dmodel(); p = put_str(p, bvu.scur ? "DMX slot " : "DMX start code "); if (bvu.scur) p = put_uint(p, (unsigned)bvu.scur); p = put_str(p, " = "); p = put_uint(p, dm->dmx[bvu.scur]); if (bvu.scur) { p = put_str(p, " ("); p = put_uint(p, (dm->dmx[bvu.scur] * 100u + 127) / 255); p = put_str(p, " %)  0x"); p = bv_fmt(p, dm->dmx[bvu.scur], 0, 8); } }
        else if (dc >= 0) { const struct bv_model *dm = busview_dmodel(); p = busview_dev_text(p, dc); p = put_str(p, "   @ "); p = bvr_mtime(p, dm->ev[dc].msg); }
        else p = put_str(p, "turn V0: step through the stream");
    } else if (bvu.cur >= 0) { p = busview_ev_text(p, bvu.cur); p = put_str(p, "   @ "); p = bvr_time(p, m->ev[bvu.cur].s); }
    else if (bvu.scur >= 0 && !bvu.hist) p = put_str(p, busview_env_get() ? "item of an earlier record: only its coarse min / max curve is kept" : "item of an earlier record: its curve is not kept (too old)");
    else p = put_str(p, "turn V0: step through the events");
    {
        int mk = timeline || bvu.hist ? busview_mark(bvu.cur) : busview_dmark(busview_dcur());
        if (mk && p - f < 200) { p = put_str(p, "   ["); p = put_str(p, busview_mark_text(mk)); *p++ = ']'; }
    }
    *p = 0;
    text(F_XS, g->x + 8, l.fy + l.fh - 4, f, bvu.cur >= 0 || bvu.scur >= 0 ? COL_TEXT : COL_TEXT2, 'l');
    if (g->w >= 520) {
        char z[40], *q = put_str(z, "zoom "); if (bvu.zoom) q = put_uint(q, (unsigned)bvu.zoom); else q = put_str(q, "fit");
        q = put_str(q, "   click: menu   hold: leave"); *q = 0;
        text(F_XS, g->x + g->w - 8, l.fy + l.fh - 4, z, COL_TEXT3, 'r');
    }
}

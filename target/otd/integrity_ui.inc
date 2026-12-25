/* Included by ui.c: the explanation popup (layer R_EXPL), the integrity card (R_ICARD) and the measurement lens of the tour (R_LENS).
 * All three are layers of the paint order (docs/ui/paint_order.md): drawn between layer_begin() and layer_end(), behind the menu.
 * Text sizes: popup body F_L (19 px) or F_XL (24 px), card text F_XS (10 px). */
#include "integrity.h"

#define EX_X (GX + 10)
#define EX_W 620
#define EX_Y (GY + 4)
#define EX_BOT (GY + GH - 30 - 4)
#define EX_H_FULL (EX_BOT - EX_Y)
#define EX_H_SHORT 150
#define IC_X (GX + 8)
#define IC_Y (GY + 8)
#define IC_W 344
#define IC_H 262
#define LN_X (GX + 40)
#define LN_Y (GY + 34)
#define LN_W 560
#define LN_H 180

static unsigned grade_col(int g) { return g == IG_GOOD ? COL_RUN : g == IG_OK ? COL_WAIT : g == IG_BAD ? COL_STOP : COL_TEXT3; }

#define EX_MAXL 40
static struct { char s[96]; unsigned char blk, indent; } ex_line[EX_MAXL];
static int ex_nl, ex_font, ex_lh, ex_total_h, ex_short;
static struct intg_text ex_txt;
static unsigned ex_sig_gen, ex_sig_pop; static int ex_sig_mode = 99;
static int ex_ok;

/* word wrap of s into ex_line (block b), width w px, indent px for the lines after the first */
static void ex_wrap(int font, const char *s, int blk, int w, int hang)
{
    char word[48];
    char cur[96];
    int cn = 0, first = 1;
    cur[0] = 0;
    for (;;) {
        int wn = 0;
        while (*s == ' ') s++;
        if (!*s) break;
        while (*s && *s != ' ' && wn < 46) word[wn++] = *s++;
        word[wn] = 0;
        char tryb[96];
        char *q = put_str(tryb, cur);
        if (cn) *q++ = ' ';
        q = put_str(q, word); *q = 0;
        if (cn && text_w(font, tryb) > w - (first ? 0 : hang) && ex_nl < (int)EX_MAXL) {
            put_str(ex_line[ex_nl].s, cur)[0] = 0; ex_line[ex_nl].blk = (unsigned char)blk; ex_line[ex_nl].indent = (unsigned char)(first ? 0 : hang); ex_nl++;
            first = 0; put_str(cur, word)[0] = 0; cn = 1;
        } else { put_str(cur, tryb)[0] = 0; cn = 1; }
    }
    if (cn && ex_nl < EX_MAXL) { put_str(ex_line[ex_nl].s, cur)[0] = 0; ex_line[ex_nl].blk = (unsigned char)blk; ex_line[ex_nl].indent = (unsigned char)(first ? 0 : hang); ex_nl++; }
}

/* the text of the popup in one font: blocks 0 what, 1 values, 2 rating, 3.. the measures; returns the height */
static int ex_layout(int font, int lh, int mode)
{
    ex_nl = 0;
    const int w = EX_W - 36;
    ex_wrap(font, ex_txt.what, 0, w, 0);
    if (mode == 2) ex_wrap(font, ex_txt.values, 1, w, 0);
    ex_wrap(font, ex_txt.rating, 2, w, 0);
    if (mode == 2) for (int i = 0; i < ex_txt.ntodo; i++) {
        char b[130], *q = b; *q++ = (char)('1' + i); *q++ = '.'; *q++ = ' '; q = put_str(q, ex_txt.todo[i]); *q = 0;
        ex_wrap(font, b, 3 + i, w - 4, 22);
    }
    int blocks = mode == 2 ? 4 : 2;
    return 40 + blocks * 20 + ex_nl * lh + 18;
}

static void ex_prepare(void)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF), idx = -1;
    for (int i = 0; i < n; i++) if (f[i].ch == intg_popup_ch() && f[i].type == intg_popup_type()) idx = i;
    ex_ok = idx >= 0;
    if (!ex_ok) return;
    int mode = intg_popup_in_tour() && tour_text == 1 ? 1 : 2;
    unsigned pg = intg_popup_gen(), ig = intg_gen();
    if (pg == ex_sig_pop && ig == ex_sig_gen && mode == ex_sig_mode) return;
    ex_sig_pop = pg; ex_sig_gen = ig; ex_sig_mode = mode;
    intg_explain(intg_get(f[idx].ch), &f[idx], &ex_txt);
    ex_short = mode == 1;
    int avail = ex_short ? EX_H_SHORT : EX_H_FULL;
    ex_font = F_XL; ex_lh = 27;
    ex_total_h = ex_layout(ex_font, ex_lh, mode);
    if (ex_total_h > avail) { ex_font = F_L; ex_lh = 21; ex_total_h = ex_layout(ex_font, ex_lh, mode); }
}

static int ex_height(void) { return ex_short ? EX_H_SHORT : EX_H_FULL; }
static int ex_y(void) { return ex_short ? EX_BOT - EX_H_SHORT : EX_Y; }

static void draw_explain(void)
{
    if (!ex_ok) return;
    const int x = EX_X, y = ex_y(), w = EX_W, h = ex_height();
    const int g = ex_txt.grade;
    const unsigned gc = grade_col(g);
    panel(x, y, w, h, COL_PANEL, 250);
    fill(x, y + 8, 5, h - 16, gc, 255);
    text(F_XL, x + 18, y + 28, ex_txt.title, COL_TEXT, 'l');
    {   /* the grade as a pill, and the place in the list */
        const char *gn = intg_grade_name(g);
        int pw = text_w(F_L, gn) + 24;
        panel(x + w - pw - 12, y + 8, pw, 28, gc, 255);
        text(F_L, x + w - 12 - pw / 2, y + 28, gn, COL_BG, 'c');
        int n; int i = intg_popup_index(&n);
        char b[16], *p = put_uint(b, (unsigned)i + 1); *p++ = '/'; p = put_uint(p, (unsigned)n); *p = 0;
        text(F_S, x + w - pw - 22, y + 27, b, COL_TEXT3, 'r');
    }
    int yy = y + 40, blk = -1;
    static const char *const head[4] = {"WHAT YOU SEE", "THE VALUES", "RATING", "WHAT TO DO"};
    for (int i = 0; i < ex_nl; i++) {
        int b = ex_line[i].blk;
        int hb = b >= 3 ? 3 : b;
        if (hb != blk) {
            blk = hb;
            unsigned hc = hb == 0 ? COL_INFO : hb == 1 ? COL_TEXT2 : hb == 2 ? gc : COL_TRIG;
            yy += 3;
            text(F_SB, x + 18, yy + 11, head[hb], hc, 'l');
            fill(x + 18 + text_w(F_SB, head[hb]) + 8, yy + 6, w - 36 - text_w(F_SB, head[hb]) - 8, 1, hc, 90);
            yy += 17;
        }
        unsigned tc = hb == 2 ? COL_TEXT : hb == 1 ? COL_TEXT : COL_TEXT;
        text(ex_font, x + 18 + ex_line[i].indent, yy + ex_lh - 7, ex_line[i].s, tc, 'l');
        yy += ex_lh;
    }
    char b[96];
    char *p;
    if (intg_popup_in_tour()) { p = put_str(b, "TOUR "); p = put_uint(p, (unsigned)tour_step_index() + 1); *p++ = '/'; p = put_uint(p, (unsigned)tour_steps()); p = put_str(p, "   V0 turn: next   any other key: end"); }
    else p = put_str(b, "V0 turn: next finding   click or any key: close");
    *p = 0;
    text(F_XS, x + w - 14, y + h - 5, b, COL_TEXT3, 'r');
}

static void draw_icard(void)
{
    panel(IC_X, IC_Y, IC_W, IC_H, COL_PANEL, 244);
    fill(IC_X, IC_Y + 6, 3, IC_H - 12, COL_INFO, 255);
    text(F_SB, IC_X + 12, IC_Y + 20, "SIGNAL INTEGRITY", COL_TEXT, 'l');
    for (int c = 0; c < 2; c++) {
        int x0 = IC_X + 10 + c * 166;
        const struct intg_chan *h = intg_get(c);
        text(F_SB, x0, IC_Y + 42, c ? "CH2" : "CH1", col_of[c], 'l');
        if (!intg_on) { text(F_XS, x0 + 40, IC_Y + 42, "off", COL_TEXT3, 'l'); continue; }
        if (!h->valid) { text(F_XS, x0 + 40, IC_Y + 42, "no signal", COL_TEXT3, 'l'); continue; }
        int g = intg_chan_grade(h);
        const char *gn = intg_grade_name(g);
        fill(x0 + 42, IC_Y + 33, text_w(F_XS, gn) + 12, 13, grade_col(g), 255);
        text(F_XS, x0 + 48, IC_Y + 43, gn, COL_BG, 'l');
        char lab[24], val[40]; int gr;
        for (int r = 0; r < 14 && intg_card_rows(h, r, lab, val, &gr); r++) {
            int yy = IC_Y + 62 + r * 14;
            fill(x0, yy - 8, 7, 9, grade_col(gr), 255);
            text(F_XS, x0 + 12, yy, lab, COL_TEXT2, 'l');
            text(F_XS, x0 + 152, yy, val, COL_TEXT, 'r');
        }
    }
    text(F_XS, IC_X + IC_W - 8, IC_Y + IC_H - 6, "F1: explain   colours: good / ok / poor", COL_TEXT3, 'r');
}

/* measurement lens of the tour; stage 0: the last edges on top of each other; 1: their average (thick); 2: 10 / 90 % lines, markers, arrow; 3: the numbers */
static void lens_poly(const struct intg_lens *L, int i, int x0, int y0, int w, int h, int ymin, int ymax, unsigned col, unsigned al)
{
    int px = 0, py = 0;
    for (int k = 0; k < ES_W; k++) {
        int t16 = (k - ES_PRE) * 16 - L->frac[i];  /* time relative to the crossing, 1/16 sample */
        int xx = x0 + (t16 + 24 * 16) * w / (ES_W * 16);
        int yy = y0 + h - (L->snip[i][k] * 100 - ymin) * h / (ymax - ymin);
        if (k) line(px, py, xx, yy, col, al);
        px = xx; py = yy;
    }
}

static void dash_h(int x0, int x1, int y, unsigned col)
{
    for (int x = x0; x < x1; x += 8) fill(x, y, 4, 1, col, 230);
}

static void draw_lens(int kind, int ch, int dir, int stage, unsigned ms, unsigned stage_dur)
{
    const struct intg_lens *L = intg_lens(ch, dir);
    panel(LN_X, LN_Y, LN_W, LN_H, COL_PANEL, 248);
    fill(LN_X, LN_Y + 6, 4, LN_H - 12, col_of[ch], 255);
    char b[96], *p;
    if (!L) { text(F_L, LN_X + 20, LN_Y + 40, "collecting edges ...", COL_TEXT2, 'l'); return; }
    static const char *const kn[4] = {"EDGE", "OVERSHOOT", "RINGING", "JITTER"};
    p = put_str(b, kn[kind]); p = put_str(p, ch ? "  CH2  " : "  CH1  "); p = put_str(p, dir ? "falling" : "rising"); *p = 0;
    text(F_SB, LN_X + 16, LN_Y + 20, b, COL_TEXT, 'l');
    const int x0 = LN_X + 56, y0 = LN_Y + 34, w = LN_W - 76, h = LN_H - 60;
    int ymin = 1 << 30, ymax = -(1 << 30);
    for (int i = 0; i < 4 * ES_W; i++) { if (L->avg[i] < ymin) ymin = L->avg[i]; if (L->avg[i] > ymax) ymax = L->avg[i]; }
    for (int i = 0; i < L->nsnip; i++) for (int k = 0; k < ES_W; k++) { int v = L->snip[i][k] * 100; if (v < ymin) ymin = v; if (v > ymax) ymax = v; }
    if (L->lo100 < ymin) ymin = L->lo100;
    if (L->hi100 > ymax) ymax = L->hi100;
    ymin -= 300; ymax += 300;
    if (ymax - ymin < 1000) ymax = ymin + 1000;
    fill(x0, y0 + h, w, 1, COL_TEXT3, 200);
    fill(x0, y0, 1, h, COL_TEXT3, 200);
    for (int s = -20; s <= 60; s += 20) {
        int xx = x0 + (s + ES_PRE) * w / ES_W;
        fill(xx, y0 + h, 1, 4, COL_TEXT3, 200);
    }
    text(F_XS, x0 + w, y0 + h + 14, "0 = the 50 % crossing of each edge", COL_TEXT3, 'r');
    const unsigned chc = col_of[ch];
    int nshow = L->nsnip;
    if (stage == 0 && stage_dur) nshow = 1 + (int)((unsigned long long)ms * (unsigned)(L->nsnip > 1 ? L->nsnip - 1 : 1) / stage_dur);
    if (nshow > L->nsnip) nshow = L->nsnip;
    if (kind != 3) for (int i = 0; i < nshow; i++) lens_poly(L, i, x0, y0, w, h, ymin, ymax, chc, stage == 0 ? 120 : 45);
    if (stage == 0) {
        p = put_str(b, "averaging "); p = put_uint(p, (unsigned)(nshow < L->n ? nshow : L->n)); p = put_str(p, " edges"); *p = 0;
        text(F_L, LN_X + LN_W - 16, LN_Y + 22, b, COL_TEXT, 'r');
        return;
    }
    p = put_str(b, "average of "); p = put_uint(p, (unsigned)L->n); p = put_str(p, " edges"); *p = 0;
    text(F_L, LN_X + LN_W - 16, LN_Y + 22, b, COL_TEXT, 'r');
    if (kind == 3) {                                                    /* jitter: where the crossing falls, as bars */
        int mx = 1;
        for (int i = 0; i < 16; i++) if (L->jit[i] > mx) mx = L->jit[i];
        for (int i = 0; i < 16; i++) { int bh = L->jit[i] * (h - 10) / mx; fill(x0 + 20 + i * (w - 40) / 16, y0 + h - bh, (w - 40) / 16 - 3, bh, chc, 200); }
        if (stage >= 3) {
            char t[64]; intg_lens_text(3, ch, dir, t);
            text(F_XL, x0 + w / 2, y0 + 30, t, COL_TEXT, 'c');
        }
        text(F_XS, x0 + 20, y0 + h + 14, "edge position (histogram)", COL_TEXT3, 'l');
        return;
    }
    int px = 0, py = 0;
    for (int i = 0; i < 4 * ES_W; i++) {
        int xx = x0 + i * w / (4 * ES_W), yy = y0 + h - (L->avg[i] - ymin) * h / (ymax - ymin);
        if (i) { line(px, py, xx, yy, COL_TEXT, 255); line(px, py + 1, xx, yy + 1, COL_TEXT, 255); }
        px = xx; py = yy;
    }
    if (stage < 2 || !L->have) return;
    const struct intg_pm *m = &L->pm;
    const int B0 = 4 * IP_PRE;
    int sgn = dir ? -1 : 1;
    int F = m->F, L0 = m->L0, sw = (F - L0) * sgn;
    int dur = stage_dur ? (int)stage_dur : 1;
    int prog = stage == 2 ? (int)((unsigned long long)ms * 5 / (unsigned)dur) : 5;
    #define YOF(c100) (y0 + h - ((c100) - ymin) * h / (ymax - ymin))
    #define XOF(tq16) (x0 + ((tq16) + 24 * 16) * w / (ES_W * 16))
    dash_h(x0, x0 + w, YOF(L0), COL_TEXT3);
    dash_h(x0, x0 + w, YOF(F), COL_TEXT3);
    if (kind == 0) {
        int y10 = L0 + (F - L0) / 10, y90 = L0 + (F - L0) * 9 / 10;
        int t10 = (m->b50 - B0) * 4 + m->x10_16, t90 = (m->b50 - B0) * 4 + m->x90_16;
        if (prog >= 1) { dash_h(x0, x0 + w, YOF(y10), COL_WAIT); text(F_XS, x0 - 4, YOF(y10) + 4, "10 %", COL_WAIT, 'r'); }
        if (prog >= 2) { dash_h(x0, x0 + w, YOF(y90), COL_WAIT); text(F_XS, x0 - 4, YOF(y90) + 4, "90 %", COL_WAIT, 'r'); }
        if (prog >= 3) {
            int xa = XOF(t10), xb = XOF(t90);
            fill(xa - 3, YOF(y10) - 3, 7, 7, COL_TRIG, 255); fill(xb - 3, YOF(y90) - 3, 7, 7, COL_TRIG, 255);
            int ya = YOF(y10) + (sgn > 0 ? 22 : -22);
            fill(xa, YOF(y10), 1, ya - YOF(y10), COL_TRIG, 200); fill(xb, YOF(y90), 1, ya - YOF(y90), COL_TRIG, 200);
            line(xa, ya, xb, ya, COL_TRIG, 255);
            line(xa, ya, xa + 5, ya - 3, COL_TRIG, 255); line(xa, ya, xa + 5, ya + 3, COL_TRIG, 255);
            line(xb, ya, xb - 5, ya - 3, COL_TRIG, 255); line(xb, ya, xb - 5, ya + 3, COL_TRIG, 255);
        }
        if (stage >= 3) { char t[64]; intg_lens_text(0, ch, dir, t); text(F_XL, x0 + w - 8, y0 + h - 12, t, COL_TRIG, 'r'); }
    } else if (kind == 1) {
        int pk = F + sgn * m->over;
        int tp = (m->bpk - B0) * 4;
        if (prog >= 1) fill(XOF(tp) - 3, YOF(pk) - 3, 7, 7, COL_TRIG, 255);
        if (prog >= 2) { int ya = YOF(pk), yb = YOF(F); fill(XOF(tp), ya < yb ? ya : yb, 1, (ya < yb ? yb - ya : ya - yb), COL_TRIG, 255); dash_h(XOF(tp) - 60, XOF(tp) + 100, ya, COL_TRIG); }
        if (stage >= 3) { char t[64]; intg_lens_text(1, ch, dir, t); text(F_XL, x0 + w - 8, y0 + h - 12, t, COL_TRIG, 'r'); }
        (void)sw;
    } else {
        int ta = (m->ring0_t16 ? m->ring0_t16 : 0), tb = m->ring1_t16;
        if (prog >= 1 && m->ring_a > 0) { fill(XOF(ta) - 3, YOF(F + sgn * m->over) - 3, 7, 7, COL_TRIG, 255); fill(XOF(tb) - 3, YOF(F - sgn * m->ring_a) - 3, 7, 7, COL_TRIG, 255); }
        if (prog >= 2 && m->ring_a > 0) { int ya = YOF(F) + (sgn > 0 ? 40 : -40); line(XOF(ta), ya, XOF(ta + 2 * (tb - ta)), ya, COL_TRIG, 255); fill(XOF(ta), ya - 4, 1, 9, COL_TRIG, 255); fill(XOF(ta + 2 * (tb - ta)), ya - 4, 1, 9, COL_TRIG, 255); }
        if (prog >= 3) { int te = (m->settle16); fill(XOF(te), y0, 1, h, COL_RUN, 160); }
        if (stage >= 3) { char t[64]; intg_lens_text(2, ch, dir, t); text(F_XL, x0 + w - 8, y0 + h - 12, t, COL_TRIG, 'r'); }
    }
    #undef YOF
    #undef XOF
}

/* test access (link 0x6e op 40 sub 7): layout of the popup */
int ui_explain_info(int *total, int *avail, int *font, int *lines)
{
    *total = ex_total_h; *avail = ex_height(); *font = ex_font == F_XL ? 24 : 19; *lines = ex_nl;
    return ex_ok;
}

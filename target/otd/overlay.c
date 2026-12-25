/* Overlay: insight features -> drawing primitives with a placement without overlap (docs/insight_overlay.md).
 * Occupancy grid of 8 x 8 pixel blocks holds the traces (with a 3 px margin), the reserved windows (popups, ticker, toast, menu columns) and everything
 * placed before; items are placed in priority order, longest text variant first, at the free place nearest to the wish (free-run table). A placement
 * sticks while it is free; the plan is re-evaluated at least every 1.5 s and at once on a knob turn, a window opening or a big change of the item set.
 * The traces of CH1 and CH2 are moved / scaled in display space only (overlay_ymap, used by ui.c): nothing is written to the analog stage.
 * Lines go to a bit layer (3 colour planes) that the sweep of ui.c draws under the traces; bubbles, badges and the caption are rectangles drawn
 * in the overlay region system (add_ovl). All sizes come from struct ov_env. */
#include "otd.h"
#include "insight.h"
#pragma GCC optimize ("O2", "no-tree-loop-distribute-patterns")  /* hot code: speed over size */

void *memset(void *d, int c, unsigned long n);

#define OV_MAXH 512
#define OV_WW 32                         /* words per row: grid width up to 1024 pixels */
#define NCMAX 128
#define NRMAX 64
#define MAXITEM 56
#define LOCK_MS 1500u
#define BIG_MS 300u
#define CHECK_MS 250u
static unsigned last_chk_ms;

int annotate_mode = ANN_AUTO;
static struct ov_env E;
static struct ov_state S;
static unsigned lines[3][OV_MAXH][OV_WW];
static unsigned char lines_ra[OV_MAXH];
static int lines_any, lines_rows, lines_y0 = OV_MAXH;
static unsigned lgen_v = 1, xgen_v = 1, vgen_v = 1;
static int full_start = CENTER - 1600, full_span = 3200, vstart, vspan;
static struct { int on, anchor, sc, dy; } xf[2];
static unsigned plan_sig, plan_res_hash, plan_view_gen, last_plan_ms, knob_ms;
static int knob_seen;  /* a knob event happened (knob_ms valid): differences only */
#define KNOB_HOLD_MS 3000u
#define KNOB_HELD(now) (knob_seen && (unsigned)((now) - knob_ms) < KNOB_HOLD_MS)
static int ev_flag, last_mode = -1, last_hold, last_auto;
static unsigned plan_ins_gen;
static char caption[OV_TXT];
static struct { int on; char text[OV_TXT]; int col; unsigned expire; } badge[9];

static int i_abs(int v) { return v < 0 ? -v : v; }
static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static char *pstr(char *p, const char *s) { while (*s) *p++ = *s++; return p; }
static char *pnum(char *p, unsigned long long v)
{
    char t[24]; int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = t[--n];
    return p;
}
static char *fmt3(char *p, long long v, long long unit)
{
    if (v < 0) { *p++ = '-'; v = -v; }
    unsigned long long r = ((unsigned long long)v * 100 + (unsigned long long)unit / 2) / (unsigned long long)unit;
    if (r >= 10000) p = pnum(p, (r + 50) / 100);
    else if (r >= 1000) { p = pnum(p, r / 100); *p++ = '.'; *p++ = (char)('0' + (r % 100) / 10); }
    else { p = pnum(p, r / 100); *p++ = '.'; *p++ = (char)('0' + (r % 100) / 10); *p++ = (char)('0' + r % 10); }
    return p;
}
static char *fmt_time_ps(char *p, long long ps)
{
    long long a = ps < 0 ? -ps : ps;
    long long u = a < 1000 ? 1 : a < 1000000 ? 1000 : a < 1000000000LL ? 1000000 : a < 1000000000000LL ? 1000000000LL : 1000000000000LL;
    const char *un = u == 1 ? " ps" : u == 1000 ? " ns" : u == 1000000 ? " us" : u == 1000000000LL ? " ms" : " s";
    return pstr(fmt3(p, ps, u), un);
}
static char *fmt_freq_mhz(char *p, long long mhz)
{
    long long u = mhz < 1000 ? 1 : mhz < 1000000 ? 1000 : mhz < 1000000000LL ? 1000000 : mhz < 1000000000000LL ? 1000000000LL : 1000000000000LL;
    const char *un = u == 1 ? " mHz" : u == 1000 ? " Hz" : u == 1000000 ? " kHz" : u == 1000000000LL ? " MHz" : " GHz";
    return pstr(fmt3(p, mhz, u), un);
}
static char *fmt_uv(char *p, long long uv)
{
    long long a = uv < 0 ? -uv : uv;
    long long u = a < 1000 ? 1 : a < 1000000 ? 1000 : 1000000;
    const char *un = u == 1 ? " uV" : u == 1000 ? " mV" : " V";
    return pstr(fmt3(p, uv, u), un);
}
static char *fmt_pm(char *p, long long pm)
{
    if (pm < 0) { *p++ = '-'; pm = -pm; }
    p = pnum(p, (unsigned long long)pm / 10);
    if (pm < 1000) { *p++ = '.'; *p++ = (char)('0' + pm % 10); }
    return pstr(p, " %");
}
static char *fmt_rel(char *p, unsigned unc, long long v)
{
    long long a = v < 0 ? -v : v;
    if (!a) return p;
    unsigned long long r = (unsigned long long)unc * 10000ULL / (unsigned long long)a;  /* 1/100 percent */
    p = pstr(p, " \xC2\xB1");
    if (r >= 1000) { p = pnum(p, r / 100); }
    else { p = pnum(p, r / 100); *p++ = '.'; *p++ = (char)('0' + (r % 100) / 10); }
    return pstr(p, " %");
}

int overlay_fmt_value(char *out, int kind, long long v, unsigned unc, int with_unc)
{
    char *p = out;
    switch (kind) {
    case IK_FREQ: p = fmt_freq_mhz(p, v); if (with_unc) p = fmt_rel(p, unc, v); break;
    case IK_PKPK: case IK_HIGH: case IK_LOW: case IK_DC: case IK_NOISE:
        p = fmt_uv(p, v);
        if (with_unc && unc) { p = pstr(p, " \xC2\xB1"); p = fmt_uv(p, (long long)unc); }
        break;
    case IK_OVERSHOOT: case IK_DUTY: case IK_CLIP: p = fmt_pm(p, v); if (with_unc && unc) { p = pstr(p, " \xC2\xB1"); p = fmt_pm(p, (long long)unc); } break;
    case IK_BLOCK_START: case IK_BLOCK_END: break;
    default: p = fmt_time_ps(p, v); if (with_unc) p = fmt_rel(p, unc, v); break;
    }
    *p = 0;
    return (int)(p - out);
}

int overlay_fmt_feature(char *out, const struct ins_feat *f)
{
    char *p = out;
    static const char *const lead[IK_NKIND] = {"Period ", "Frequency ", "Peak to peak ", "High level ", "Low level ", "Rise time ", "Fall time ", "Overshoot ",
                                               "Duty ", "High pulse ", "Low pulse ", "Burst ", "Glitch ", "Block starts", "Block ends", "DC level ", "Noise ", "Clipping "};
    p = pstr(p, lead[f->kind]);
    char t[OV_TXT];
    overlay_fmt_value(t, f->kind, f->value, f->unc, 1);
    p = pstr(p, t);
    if (f->kind == IK_NOISE) p = pstr(p, " rms");
    if (f->kind == IK_RISE || f->kind == IK_FALL) p = pstr(p, f->flags & INF_UNRES ? " (too fast to resolve)" : " (10-90 %)");
    if (f->kind == IK_BURST) { p = pstr(p, ", "); p = pnum(p, f->aux); p = pstr(p, " edges"); }
    *p = 0;
    return (int)(p - out);
}

const struct ov_state *overlay_get(void) { return &S; }
unsigned overlay_gen(void) { return lgen_v; }
unsigned overlay_xform_gen(void) { return xgen_v; }
unsigned overlay_view_gen(void) { return vgen_v; }
int overlay_lines_active(void) { return lines_any; }
int overlay_line_rows(int *y0, int *y1) { if (!lines_any || lines_rows <= lines_y0) return 0; *y0 = lines_y0; *y1 = lines_rows - 1; return 1; }
int overlay_row_used(int y) { return lines_any && y >= 0 && y < OV_MAXH && lines_ra[y]; }
const unsigned *overlay_row(int plane, int y) { return lines_any && plane >= 0 && plane < 3 && y >= 0 && y < OV_MAXH ? lines[plane][y] : 0; }
void overlay_event(void) { ev_flag = 1; }
void overlay_knob(int ch) { (void)ch; knob_ms = os_now_ms(); knob_seen = 1; ev_flag = 1; }
void overlay_set_full(int start, int span) { if (start != full_start || span != full_span) { full_start = start; full_span = span; vgen_v++; } }
void overlay_view(int *start, int *span) { *start = vspan > 0 ? vstart : full_start; *span = vspan > 0 ? vspan : full_span; }
void overlay_set_view(int start, int span)
{
    if (span <= 0 || (span >= full_span && start <= full_start)) { start = 0; span = 0; }
    if (start != vstart || span != vspan) { vstart = start; vspan = span; vgen_v++; }
}
void overlay_caption(const char *text)
{
    int i = 0;
    if (text) for (; text[i] && i < OV_TXT - 1; i++) caption[i] = text[i];
    caption[i] = 0;
}
void overlay_badge(int id, const char *text, int col, unsigned ttl_ms)
{
    if (id < 1 || id > 8) return;
    int i = 0;
    for (; text[i] && i < OV_TXT - 1; i++) badge[id].text[i] = text[i];
    badge[id].text[i] = 0;
    badge[id].col = col; badge[id].on = 1;
    badge[id].expire = ttl_ms ? os_now_ms() + ttl_ms : 0;
    if (ttl_ms && !badge[id].expire) badge[id].expire = 1;
}
void overlay_badge_off(int id) { if (id >= 1 && id <= 8) badge[id].on = 0; }
int overlay_badge_on(int id) { return id >= 1 && id <= 8 && badge[id].on; }

static int disp_dy[2];  /* a record that stands still follows the position knob: its shift in rows (display space only) */
int overlay_ymap(int c, int y)
{
    if (c < 0 || c > 1) return y;
    if (!xf[c].on) return y + disp_dy[c];
    return xf[c].anchor + (((y - xf[c].anchor) * xf[c].sc + 128) >> 8) + xf[c].dy + disp_dy[c];
}
int overlay_disp_dy(int c) { return c >= 0 && c < 2 ? disp_dy[c] : 0; }
void overlay_disp_shift(int c, int dy)  /* dy rows down (negative = up); 0 for both = the live view */
{
    if (c < 0 || c > 1 || disp_dy[c] == dy) return;
    disp_dy[c] = dy;
    xgen_v++;
    ev_flag = 1;
}
void overlay_disp_clear(void) { overlay_disp_shift(0, 0); overlay_disp_shift(1, 0); }

void overlay_init(void)
{
    const char *e = os_getenv("OTD_INSIGHT");  /* test hook: 0 = annotations, tour badge and tips off by default, 1 = on */
#ifdef HOST
    if (!e || e[0] != '1') { annotate_mode = ANN_OFF; tour_badge_on = 0; tips_on = 0; suggest_on = 0; }  /* the host build is the test bench: stable pictures unless asked */
#else
    if (e && e[0] == '0') { annotate_mode = ANN_OFF; tour_badge_on = 0; tips_on = 0; suggest_on = 0; }
#endif
    for (int i = 0; i < 9; i++) badge[i].on = 0;
    xf[0].on = xf[1].on = 0;
    S.nprim = 0; lines_any = 0; caption[0] = 0;
}

static int row_of(int c, int count) { return E.zero_y - ((count * E.ppc * E.zq10[c] + 512) >> 10); }
static int drow(int c, int count) { return overlay_ymap(c, row_of(c, count)); }
static int xcol(int x16)
{
    int s, n;
    overlay_view(&s, &n);
    return (int)(((long long)(x16 - s * INS_FX) * E.gw) / ((long long)n * INS_FX));
}

static unsigned char occ[NRMAX][NCMAX], rn[NRMAX][NCMAX];
static int nc, nr, bk;

static void mark_blocks(int c0, int r0, int c1, int r1)
{
    c0 = clampi(c0, 0, nc - 1); c1 = clampi(c1, 0, nc - 1); r0 = clampi(r0, 0, nr - 1); r1 = clampi(r1, 0, nr - 1);
    for (int r = r0; r <= r1; r++) for (int c = c0; c <= c1; c++) occ[r][c] = 1;
}
static void mark_px(int x, int y, int w, int h)
{
    if (w <= 0 || h <= 0) return;
    mark_blocks(x < 0 ? 0 : x / bk, y < 0 ? 0 : y / bk, (x + w - 1) / bk, (y + h - 1) / bk);
}
static void runs_row(int r)
{
    int run = 0;
    for (int c = nc - 1; c >= 0; c--) { run = occ[r][c] ? 0 : run + 1; rn[r][c] = (unsigned char)(run > 255 ? 255 : run); }
}
static void runs_all(void) { for (int r = 0; r < nr; r++) runs_row(r); }
static void commit(int c, int r, int wb, int hb)
{
    mark_blocks(c, r, c + wb - 1, r + hb - 1);
    for (int rr = r; rr < r + hb && rr < nr; rr++) runs_row(rr);
}
static int fits(int c, int r, int wb, int hb)
{
    if (c < 0 || r < 0 || c + wb > nc || r + hb > nr) return 0;
    for (int rr = r; rr < r + hb; rr++) if (rn[rr][c] < wb) return 0;
    return 1;
}
/* nearest free rectangle to (pc, pr): cost = wx * columns + (wu up | wd down) * rows */
static int find_free(int wb, int hb, int pc, int pr, int wx, int wu, int wd, int maxd, int maxdc, int *oc, int *orow)
{
    int best = 1 << 30, bc = -1, br = -1;
    for (int d = 0; d <= maxd; d++) {
        if ((wu < wd ? wu : wd) * d >= best) break;
        for (int sg = -1; sg <= 1; sg += 2) {
            if (d == 0 && sg == 1) continue;
            int r = pr + sg * d;
            if (r < 0 || r + hb > nr) continue;
            int vc = (sg < 0 ? wu : wd) * d;
            if (vc >= best) continue;
            for (int dc = 0; dc <= maxdc; dc++) {
                if (vc + wx * dc >= best) break;
                int hit = 0;
                for (int s2 = -1; s2 <= 1; s2 += 2) {
                    if (dc == 0 && s2 == 1) continue;
                    int c = pc + s2 * dc;
                    if (fits(c, r, wb, hb)) { best = vc + wx * dc; bc = c; br = r; hit = 1; break; }
                }
                if (hit) break;
            }
        }
    }
    if (bc < 0) return 0;
    *oc = bc; *orow = br;
    return 1;
}
static int find_row(int c, int wb, int hb, int pr, int wu, int wd, int maxd, int *orow)
{
    int best = 1 << 30, br = -1;
    for (int d = 0; d <= maxd; d++) {
        for (int sg = -1; sg <= 1; sg += 2) {
            if (d == 0 && sg == 1) continue;
            int r = pr + sg * d, cost = (sg < 0 ? wu : wd) * d;
            if (cost < best && fits(c, r, wb, hb)) { best = cost; br = r; }
        }
    }
    if (br < 0) return 0;
    *orow = br;
    return 1;
}

static void prim_clear(void) { S.nprim = 0; }
static struct ov_prim *prim_add(int type, int col, int font, int key, int prio)
{
    if (S.nprim >= OV_MAXPRIM) return 0;
    struct ov_prim *p = &S.p[S.nprim++];
    p->type = (unsigned char)type; p->col = (unsigned char)col; p->font = (unsigned char)font; p->key = (unsigned char)key; p->prio = (unsigned char)prio;
    p->dashed = 0; p->x = p->y = p->w = p->h = 0; p->text[0] = 0;
    return p;
}
static void set_text(struct ov_prim *p, const char *t) { int i = 0; for (; t[i] && i < OV_TXT - 1; i++) p->text[i] = t[i]; p->text[i] = 0; }
static void line_prim(int col, int x0, int y0, int x1, int y1, int flags, int key)       /* flags: 1 dashed, 2 end ticks, 4 arrow heads, 8 dotted */
{
    struct ov_prim *p = prim_add(flags & 6 ? OVP_ARROW : OVP_LINE, col, 0, key, 0);
    if (!p) return;
    p->x = (short)x0; p->y = (short)y0; p->w = (short)(x1 - x0); p->h = (short)(y1 - y0); p->dashed = (unsigned char)flags;
}

static void plot(int plane, int x, int y)
{
    if (x < 0 || y < 0 || x >= E.gw || y >= E.gh || y >= OV_MAXH || x >= OV_WW * 32) return;
    lines[plane][y][x >> 5] |= 1u << (x & 31);
    lines_ra[y] = 1;
    if (y >= lines_rows) lines_rows = y + 1;
    if (y < lines_y0) lines_y0 = y;
}
static void raster_line(int plane, int x0, int y0, int x1, int y1, int flags)
{
    if (y0 == y1 || x0 == x1) {
        int on = flags & 1 ? 4 : flags & 8 ? 1 : 1000000, per = flags & 1 ? 7 : flags & 8 ? 4 : 1000000, k = 0;
        int ax = x0 <= x1 ? 1 : -1, ay = y0 <= y1 ? 1 : -1;
        int n = (y0 == y1 ? i_abs(x1 - x0) : i_abs(y1 - y0)) + 1;
        int lo = lines_y0, hi = lines_rows;
        for (int s = 0; s < n; s++) {
            int x = y0 == y1 ? x0 + s * ax : x0, y = y0 == y1 ? y0 : y0 + s * ay;
            if (k < on && x >= 0 && y >= 0 && x < E.gw && y < E.gh && y < OV_MAXH && x < OV_WW * 32) {
                lines[plane][y][x >> 5] |= 1u << (x & 31);
                lines_ra[y] = 1;
                if (y >= hi) hi = y + 1;
                if (y < lo) lo = y;
            }
            if (++k >= per) k = 0;
        }
        lines_rows = hi; lines_y0 = lo;
        return;
    }
    int dx = i_abs(x1 - x0), sx = x0 < x1 ? 1 : -1, dy = -i_abs(y1 - y0), sy = y0 < y1 ? 1 : -1, err = dx + dy, k = 0;
    int on = flags & 1 ? 4 : flags & 8 ? 1 : 1000000, off = flags & 1 ? 3 : flags & 8 ? 3 : 0, per = on + off;
    for (;;) {
        if (k < on) plot(plane, x0, y0);  /* k runs 0 .. per - 1 (no division: the ARM926 has none) */
        if (++k >= per) k = 0;
        if (x0 == x1 && y0 == y1) break;
        int e2 = 2 * err;
        if (e2 >= dy) { err += dy; x0 += sx; }
        if (e2 <= dx) { err += dx; y0 += sy; }
    }
}
static void raster_prim(const struct ov_prim *p)
{
    int plane = p->col == 0 ? 0 : p->col == 1 ? 1 : 2;
    int x0 = p->x, y0 = p->y, x1 = p->x + p->w, y1 = p->y + p->h, f = p->dashed;
    raster_line(plane, x0, y0, x1, y1, f & 1 ? 1 : f & 8 ? 8 : 0);
    if (!(f & 6)) return;
    int horiz = i_abs(p->w) >= i_abs(p->h);
    if (f & 2) {
        if (horiz) { raster_line(plane, x0, y0 - 4, x0, y0 + 4, 0); raster_line(plane, x1, y1 - 4, x1, y1 + 4, 0); }
        else { raster_line(plane, x0 - 4, y0, x0 + 4, y0, 0); raster_line(plane, x1 - 4, y1, x1 + 4, y1, 0); }
    }
    if (f & 4) {
        int sgn = horiz ? (x1 >= x0 ? 1 : -1) : (y1 >= y0 ? 1 : -1);
        for (int k = 1; k <= 4; k++) {
            if (horiz) { raster_line(plane, x0 + sgn * k, y0 - k, x0 + sgn * k, y0 + k, 0); raster_line(plane, x1 - sgn * k, y1 - k, x1 - sgn * k, y1 + k, 0); }
            else { raster_line(plane, x0 - k, y0 + sgn * k, x0 + k, y0 + sgn * k, 0); raster_line(plane, x1 - k, y1 - sgn * k, x1 + k, y1 - sgn * k, 0); }
        }
    }
}
static void lines_clear(void)
{
    int nw = (E.gw + 31) / 32;
    if (nw > OV_WW) nw = OV_WW;
    for (int y = lines_y0 < 0 ? 0 : lines_y0; y < lines_rows && y < OV_MAXH; y++) {
        if (!lines_ra[y]) continue;  /* only the rows that were drawn into (the arrays are slow to touch) */
        lines_ra[y] = 0;
        for (int pl = 0; pl < 3; pl++) for (int w = 0; w < nw; w++) lines[pl][y][w] = 0;
    }
    lines_rows = 0; lines_y0 = OV_MAXH;
}

enum { IT_LABEL, IT_HDIM, IT_VDIM, IT_BADGE };
struct item {
    unsigned char key, prio, kind, ch, col, align, leader;
    int ax, ay, x0, x1, y0, y1;
    int nline; struct { int x0, y0, x1, y1, flags, col; } ln[2];
    int ntext; char text[3][OV_TXT];
};
static struct item items[MAXITEM];
static int nitems;
static struct { signed char c, r, v; unsigned char used; } mem[96];
static int plan_dropped, placed_keys[96];
static unsigned char tried[96];

static struct item *item_new(int key, int prio, int kind, int ch, int col)
{
    if (nitems >= MAXITEM) return 0;
    struct item *it = &items[nitems++];
    it->key = (unsigned char)key; it->prio = (unsigned char)prio; it->kind = (unsigned char)kind; it->ch = (unsigned char)ch; it->col = (unsigned char)col;
    it->align = 0; it->leader = 1; it->ax = it->ay = it->x0 = it->x1 = it->y0 = it->y1 = 0; it->nline = 0; it->ntext = 0;
    return it;
}
static char *item_text(struct item *it) { if (it->ntext >= 3) return it->text[2]; char *t = it->text[it->ntext++]; t[0] = 0; return t; }
static void item_line(struct item *it, int x0, int y0, int x1, int y1, int flags, int col)
{
    if (it->nline >= 2) return;
    it->ln[it->nline].x0 = x0; it->ln[it->nline].y0 = y0; it->ln[it->nline].x1 = x1; it->ln[it->nline].y1 = y1; it->ln[it->nline].flags = flags; it->ln[it->nline].col = col;
    it->nline++;
}
enum { AL_N, AL_S, AL_E, AL_W, AL_NE, AL_NW, AL_SE, AL_SW };

static int tw_of(int font, const char *s)
{
    if (E.text_w) return E.text_w(font, s);
    int n = 0;
    while (s[n]) n++;
    return 6 * n;
}

static void build_badges(void)
{
    for (int id = 1; id <= 8; id++) {
        if (!badge[id].on) continue;
        if (badge[id].expire && (int)(E.now_ms - badge[id].expire) >= 0) { badge[id].on = 0; continue; }
        struct item *it = item_new(80 + id, 20 - id, IT_BADGE, 0, badge[id].col);
        if (!it) return;
        it->ax = E.gw; it->ay = E.gh / 2 + (id - 1) * 3 * bk;
        pstr(item_text(it), badge[id].text)[0] = 0;
    }
}

static int shown(const struct ins_feat *f)
{
    unsigned stab = annotate_mode == ANN_FULL ? 250u : 700u;
    int conf = annotate_mode == ANN_FULL ? 25 : 50;
    if (f->kind == IK_CLIP || f->kind == IK_BLOCK_START || f->kind == IK_BLOCK_END || f->kind == IK_GLITCH) { stab = 250u; if (annotate_mode == ANN_AUTO) conf = 40; }
    if (f->conf < conf || f->stable_ms < stab) return 0;
    if (annotate_mode == ANN_AUTO) {
        if (sub_has(f->kind, f->ch)) return 1;  /* kept from the tour: the user chose to see it always */
        if (f->flags & INF_UNSTABLE) return 0;
        if (f->kind == IK_RISE || f->kind == IK_FALL || f->kind == IK_OVERSHOOT || f->kind == IK_NOISE) return 0;
        if (f->kind == IK_FREQ || f->kind == IK_DUTY) return 0;                      /* merged into the period / pulse labels */
    } else if (f->kind == IK_FREQ || f->kind == IK_DUTY) return 0;
    return 1;
}

static void build_items(void)
{
    const struct ins_set *is = insight_get();
    int full = annotate_mode == ANN_FULL;
    for (int i = 0; i < is->n; i++) {
        const struct ins_feat *f = &is->f[i];
        int c = f->ch;
        if (c > 1 || !E.ch_on[c] || !is->ch[c].valid || !shown(f)) continue;
        const struct ins_chan *ci = &is->ch[c];
        int rT = drow(c, ci->lvl_hi), rB = drow(c, ci->lvl_lo), rM = drow(c, ci->mid);
        int col = c;
        int xa = xcol(f->x0), xb = xcol(f->x1);
        int vis = xa >= 0 && xb < E.gw && xb >= xa;
        int wu = full && f->unc * 200 >= (unsigned)(f->value < 0 ? -f->value : f->value);
        char t[OV_TXT], t2[OV_TXT];
        struct item *it;
        int key = f->kind * 2 + c;
        switch (f->kind) {
        case IK_PERIOD: {
            if (!vis || xb - xa < 6) break;
            const struct ins_feat *ff = insight_find(IK_FREQ, c);
            it = item_new(key, 90, IT_HDIM, c, col); if (!it) break;
            it->x0 = xa; it->x1 = xb; it->ay = rT; it->ax = rM;
            overlay_fmt_value(t, IK_PERIOD, f->value, f->unc, wu);
            if (ff) overlay_fmt_value(t2, IK_FREQ, ff->value, ff->unc, wu);
            char *p = pstr(item_text(it), "T "); p = pstr(p, t); if (ff) { p = pstr(p, "  f "); p = pstr(p, t2); } *p = 0;
            p = pstr(item_text(it), t); if (ff) { p = pstr(p, " / "); p = pstr(p, t2); } *p = 0;
            pstr(item_text(it), t)[0] = 0;
            break; }
        case IK_PKPK: {
            it = item_new(key, 80, IT_VDIM, c, col); if (!it) break;
            it->x0 = clampi(xcol(f->x0) + E.gw / 8, 0, E.gw - 1); it->y0 = rT; it->y1 = rB;
            overlay_fmt_value(t, IK_PKPK, f->value, f->unc, wu);
            pstr(pstr(item_text(it), t), " pk-pk")[0] = 0;
            pstr(item_text(it), t)[0] = 0;
            break; }
        case IK_HIGH: case IK_LOW: {
            int hi = f->kind == IK_HIGH, row = hi ? rT : rB;
            it = item_new(key, hi ? 70 : 69, IT_LABEL, c, col); if (!it) break;
            it->ax = E.gw - 8; it->ay = row; it->align = hi ? AL_NW : AL_SW; it->leader = 0;
            item_line(it, 0, row, E.gw - 1, row, 1, col);
            overlay_fmt_value(t, f->kind, f->value, f->unc, wu);
            char *p = pstr(item_text(it), ci->digital ? (hi ? "H " : "L ") : (hi ? "max " : "min ")); p = pstr(p, t); *p = 0;
            pstr(item_text(it), t)[0] = 0;
            break; }
        case IK_PULSE_HI: case IK_PULSE_LO: {
            if (!vis || xb - xa < 6) break;
            int hi = f->kind == IK_PULSE_HI;
            it = item_new(key, hi ? 60 : 55, IT_HDIM, c, col); if (!it) break;
            it->x0 = xa; it->x1 = xb; it->ay = hi ? rT + 2 * bk : rB - 2 * bk; it->ax = rM;
            overlay_fmt_value(t, f->kind, f->value, f->unc, wu);
            const struct ins_feat *fd = hi ? insight_find(IK_DUTY, c) : 0;
            char *p = pstr(item_text(it), hi ? "tH " : "tL "); p = pstr(p, t);
            if (fd) { p = pstr(p, " ("); overlay_fmt_value(t2, IK_DUTY, fd->value, 0, 0); p = pstr(p, t2); p = pstr(p, ")"); }
            *p = 0;
            pstr(pstr(item_text(it), hi ? "tH " : "tL "), t)[0] = 0;
            break; }
        case IK_RISE: case IK_FALL: {
            int rise = f->kind == IK_RISE;
            it = item_new(key, 50, IT_LABEL, c, col); if (!it) break;
            it->ax = (xa + xb) / 2; it->ay = rM; it->align = rise ? AL_E : AL_W;
            if (it->ax < 0 || it->ax >= E.gw) { nitems--; break; }
            overlay_fmt_value(t, f->kind, f->value, f->unc, wu);
            char *p = pstr(item_text(it), rise ? "tr " : "tf "); if (f->flags & INF_UNRES) p = pstr(p, "< "); p = pstr(p, t); *p = 0;
            break; }
        case IK_OVERSHOOT: {
            it = item_new(key, 45, IT_LABEL, c, col); if (!it) break;
            it->ax = xa; it->ay = drow(c, f->y); it->align = AL_NE;
            if (it->ax < 0 || it->ax >= E.gw) { nitems--; break; }
            overlay_fmt_value(t, IK_OVERSHOOT, f->value, f->unc, wu);
            pstr(pstr(item_text(it), "overshoot "), t)[0] = 0;
            pstr(item_text(it), t)[0] = 0;
            break; }
        case IK_BURST: {
            if (!vis || xb - xa < 8) break;
            it = item_new(key, 75, IT_HDIM, c, col); if (!it) break;
            it->x0 = xa; it->x1 = xb; it->ay = rT - 2 * bk; it->ax = rM;
            overlay_fmt_value(t, IK_BURST, f->value, f->unc, 0);
            char *p = pstr(item_text(it), "Burst "); p = pnum(p, f->aux); p = pstr(p, " edges, "); p = pstr(p, t); *p = 0;
            p = pstr(item_text(it), "Burst "); p = pstr(p, t); *p = 0;
            pstr(item_text(it), "Burst")[0] = 0;
            break; }
        case IK_BLOCK_START: case IK_BLOCK_END: {
            if (xa < 0 || xa >= E.gw) break;
            int st = f->kind == IK_BLOCK_START;
            it = item_new(key, 65, IT_LABEL, c, col); if (!it) break;
            int y0 = (rT < rB ? rT : rB) - 14, y1 = (rT > rB ? rT : rB) + 14;
            it->ax = xa; it->ay = y0; it->align = st ? AL_NE : AL_NW; it->leader = 0;
            item_line(it, xa, y0, xa, y1, 1, 2);
            pstr(item_text(it), st ? "START" : "END")[0] = 0;
            break; }
        case IK_GLITCH: {
            if (xa < 0 || xa >= E.gw) break;
            int ry = drow(c, f->y);
            it = item_new(key, 85, IT_LABEL, c, 4); if (!it) break;
            it->ax = (xa + (xb >= E.gw ? xa : xb)) / 2; it->ay = ry; it->align = f->y >= ci->mid ? AL_NE : AL_SE;
            item_line(it, xa, ry + (f->y >= ci->mid ? -7 : 7), xb < E.gw ? xb : xa, ry + (f->y >= ci->mid ? -7 : 7), 2, 4);
            overlay_fmt_value(t, IK_GLITCH, f->value, f->unc, 0);
            pstr(pstr(item_text(it), "Glitch "), t)[0] = 0;
            pstr(item_text(it), "Glitch")[0] = 0;
            break; }
        case IK_DC: {
            if (!ci->flat && !full) break;
            it = item_new(key, ci->flat ? 72 : 40, IT_LABEL, c, col); if (!it) break;
            int row = ci->flat ? drow(c, ci->mean) : rM;
            it->ax = ci->flat ? E.gw - 8 : 12; it->ay = row; it->align = ci->flat ? AL_NW : AL_E; it->leader = 0;
            if (ci->flat) item_line(it, 0, row, E.gw - 1, row, 1, col);
            overlay_fmt_value(t, IK_DC, f->value, f->unc, wu);
            pstr(pstr(item_text(it), "DC "), t)[0] = 0;
            pstr(item_text(it), t)[0] = 0;
            break; }
        case IK_NOISE: {
            it = item_new(key, 30, IT_LABEL, c, col); if (!it) break;
            it->ax = 12; it->ay = ci->flat ? drow(c, ci->mean) : rB; it->align = ci->flat ? AL_SE : AL_SE; it->leader = 0;
            overlay_fmt_value(t, IK_NOISE, f->value, f->unc, 0);
            pstr(pstr(pstr(item_text(it), "Noise "), t), " rms")[0] = 0;
            pstr(item_text(it), "Noise")[0] = 0;
            break; }
        case IK_CLIP: {
            it = item_new(key, 88, IT_LABEL, c, 4); if (!it) break;
            it->ax = E.gw / 2; it->ay = 8 + (c ? 22 : 0); it->align = AL_S; it->leader = 0;
            pstr(item_text(it), c ? "CH2 CLIPPED: raise V/DIV" : "CH1 CLIPPED: raise V/DIV")[0] = 0;
            pstr(item_text(it), c ? "CH2 CLIPPED" : "CH1 CLIPPED")[0] = 0;
            break; }
        default: break;
        }
    }
}

static void plan_xform(void)
{
    const struct ins_set *is = insight_get();
    int on[2] = {0, 0}, nsc[2] = {256, 256}, ndy[2] = {0, 0}, nan[2] = {0, 0};
    int allow = auto_level >= 1 && !E.cursors && !KNOB_HELD(E.now_ms) && E.ch_on[0] && E.ch_on[1];  /* AUTO LAYOUT only: without AUTO annotations never move a trace */
    if (allow && is->ch[0].valid && is->ch[1].valid && !is->ch[0].flat && !is->ch[1].flat) {
        int t[2], b[2];
        for (int c = 0; c < 2; c++) { t[c] = row_of(c, is->ch[c].hi); b[c] = row_of(c, is->ch[c].lo); }
        int m = bk;
        int overlap = t[0] <= b[1] + m && t[1] <= b[0] + m;
        if (overlap) {
            int band = E.gh / 2;
            for (int c = 0; c < 2; c++) {
                int pp = b[c] - t[c], cen = (b[c] + t[c]) / 2;
                int tgt = c == 0 ? E.gh / 4 : E.gh * 3 / 4;
                int sc = 256;
                if (pp > band * 70 / 100 && pp > 0) sc = clampi(band * 70 / 100 * 256 / pp, 64, 256);
                else if (annotate_mode == ANN_FULL && pp >= 12 && pp < band * 30 / 100) sc = clampi(band * 60 / 100 * 256 / pp, 256, 3 * 256);
                on[c] = 1; nsc[c] = sc; nan[c] = cen; ndy[c] = tgt - cen;
            }
        }
    }
    /* a trace that fills the whole grid leaves no room for a label: shrink it to 80 % around its middle (display only) */
    if (auto_level >= 1 && !E.cursors && !(on[0] || on[1]) && !KNOB_HELD(E.now_ms))
        for (int c = 0; c < 2; c++) {
            if (!E.ch_on[c] || !is->ch[c].valid || is->ch[c].flat) continue;
            int t = row_of(c, is->ch[c].hi), b = row_of(c, is->ch[c].lo), pp = b - t;
            if (pp > E.gh * 92 / 100) { on[c] = 1; nsc[c] = clampi(E.gh * 80 / 100 * 256 / pp, 64, 256); nan[c] = (t + b) / 2; ndy[c] = 0; }
        }
    /* stability: one record with no valid / flat statistics (a noise burst, a glitch) must not drop the separation, and a small drift must not move the
     * traces. A separation stays for 4 s after its reason has gone; values change only beyond a dead band. */
    static unsigned off_since[2];
    for (int c = 0; c < 2; c++) {
        if (on[c]) off_since[c] = 0;
        else if (xf[c].on && allow) {
            if (!off_since[c]) off_since[c] = E.now_ms ? E.now_ms : 1;
            if (E.now_ms - off_since[c] < 4000u) { on[c] = 1; nsc[c] = xf[c].sc; ndy[c] = xf[c].dy; nan[c] = xf[c].anchor; }
        } else off_since[c] = 0;
        if (on[c] && xf[c].on && xf[c].sc > 0) {
            int dsc = nsc[c] - xf[c].sc, dan = nan[c] - xf[c].anchor, ddy = ndy[c] - xf[c].dy;
            if ((dsc < 0 ? -dsc : dsc) * 100 < 12 * xf[c].sc && (dan < 0 ? -dan : dan) <= 8 && (ddy < 0 ? -ddy : ddy) <= 8) { nsc[c] = xf[c].sc; nan[c] = xf[c].anchor; ndy[c] = xf[c].dy; }
        }
    }
    int changed = 0;
    for (int c = 0; c < 2; c++) {
        if (on[c] != xf[c].on || (on[c] && (nsc[c] != xf[c].sc || nan[c] != xf[c].anchor || ndy[c] != xf[c].dy))) changed = 1;
        xf[c].on = on[c]; xf[c].sc = nsc[c]; xf[c].dy = ndy[c]; xf[c].anchor = nan[c];
    }
    if (changed) xgen_v++;
    S.sep_active = on[0] || on[1];
}

static void rect_of_align(int al, int ax, int ay, int w, int h, int *x, int *y)
{
    switch (al) {
    case AL_N: *x = ax - w / 2; *y = ay - h - 4; break;
    case AL_S: *x = ax - w / 2; *y = ay + 4; break;
    case AL_E: *x = ax + 4; *y = ay - h / 2; break;
    case AL_W: *x = ax - w - 4; *y = ay - h / 2; break;
    case AL_NE: *x = ax + 2; *y = ay - h - 4; break;
    case AL_NW: *x = ax - w - 2; *y = ay - h - 4; break;
    case AL_SE: *x = ax + 2; *y = ay + 4; break;
    default: *x = ax - w - 2; *y = ay + 4; break;
    }
}

static void emit_lines(const struct item *it)
{
    for (int i = 0; i < it->nline; i++) line_prim(it->ln[i].col, it->ln[i].x0, it->ln[i].y0, it->ln[i].x1, it->ln[i].y1, it->ln[i].flags, it->key);
}

static void leader_to(const struct ov_prim *b, int ax, int ay, int col, int key)
{
    int px = clampi(ax, b->x, b->x + b->w), py = clampi(ay, b->y, b->y + b->h);
    if (i_abs(ax - px) <= 4 && i_abs(ay - py) <= 4) return;
    line_prim(col, px, py, ax, ay, 8, key);
}

static int place_item(const struct item *it)
{
    int font = E.font_s, th = E.h_s + 4;
    struct ov_prim *bp;
    int maxd = 14, maxdc = 26;
    if (it->kind == IT_LABEL || it->kind == IT_BADGE) {
        static const unsigned char flip[8] = {AL_S, AL_N, AL_E, AL_W, AL_SE, AL_SW, AL_NE, AL_NW};
        int near = it->kind == IT_LABEL && !it->leader;  /* stays close to its line: the other side, else none */
        if (near) maxd = 2;
        for (int pass = 0; pass < (near ? 2 : 1); pass++)
        for (int v = 0; v < it->ntext; v++) {
            int tw = tw_of(font, it->text[v]);
            int wpx = tw + 10 + (it->kind == IT_BADGE ? 6 : 0), hpx = th + (it->kind == IT_BADGE ? 4 : 0);
            int wb = (wpx + bk - 1) / bk, hb = (hpx + bk - 1) / bk;
            int wx, wy;
            if (it->kind == IT_BADGE) { wx = E.gw - wpx - 4; wy = it->ay - hpx / 2; maxd = nr / 2; maxdc = 40; }
            else rect_of_align(pass ? flip[it->align] : it->align, it->ax, it->ay, wpx, hpx, &wx, &wy);
            int pc = clampi(wx / bk, 0, nc - wb), pr = clampi(wy / bk, 0, nr - hb), c, r;
            int ok = 0;
            if (mem[it->key].used && fits(mem[it->key].c, mem[it->key].r, wb, hb) && i_abs(mem[it->key].r - pr) <= maxd && i_abs(mem[it->key].c - pc) <= maxdc) { c = mem[it->key].c; r = mem[it->key].r; ok = 1; }
            else ok = find_free(wb, hb, pc, pr, 2, 3, 3, maxd, maxdc, &c, &r);
            if (!ok) continue;
            commit(c, r, wb, hb);
            mem[it->key].c = (signed char)c; mem[it->key].r = (signed char)r; mem[it->key].v = (signed char)v; mem[it->key].used = 1;
            bp = prim_add(it->kind == IT_BADGE ? OVP_BADGE : OVP_BUBBLE, it->col, font, it->key, it->prio);
            if (!bp) return 0;
            bp->w = (short)wpx; bp->h = (short)hpx;
            bp->x = (short)(c * bk + (wb * bk - wpx) / 2); bp->y = (short)(r * bk + (hb * bk - hpx) / 2);
            set_text(bp, it->text[v]);
            if (it->kind == IT_LABEL && it->leader) leader_to(bp, it->ax, it->ay, it->col, it->key);
            emit_lines(it);
            return 1;
        }
        return 0;
    }
    if (it->kind == IT_HDIM) {
        int c0 = it->x0 / bk, c1 = it->x1 / bk, spanb = c1 - c0 + 1;
        for (int v = 0; v < it->ntext; v++) {
            int tw = tw_of(font, it->text[v]), wpx = tw + 10, tb = (wpx + bk - 1) / bk;
            int c = c0, wb = spanb;
            if (tb > spanb) { wb = tb; c = clampi((c0 + c1) / 2 - tb / 2, 0, nc - tb); }
            int hb = 3, pr = clampi((it->ay) / bk - (it->ay < it->ax ? 0 : 0), 0, nr - hb), r;
            int up = it->ay < it->ax;  /* unit above the middle: text on top, arrow at the bottom */
            if (it->ay < it->ax) pr = clampi(it->ay / bk - hb + 1, 0, nr - hb); else pr = clampi(it->ay / bk, 0, nr - hb);
            int ok;
            if (mem[it->key].used && fits(c, mem[it->key].r, wb, hb) && i_abs(mem[it->key].r - pr) <= maxd) { r = mem[it->key].r; ok = 1; }
            else ok = find_row(c, wb, hb, pr, 3, 3, maxd, &r);
            if (!ok) continue;
            commit(c, r, wb, hb);
            mem[it->key].c = (signed char)c; mem[it->key].r = (signed char)r; mem[it->key].v = (signed char)v; mem[it->key].used = 1;
            up = r * bk < it->ax;
            int ty = up ? r * bk : r * bk + bk, ay = up ? r * bk + 2 * bk + 4 : r * bk + 4;
            bp = prim_add(OVP_BUBBLE, it->col, font, it->key, it->prio);
            if (!bp) return 0;
            bp->w = (short)wpx; bp->h = (short)th;
            bp->x = (short)(c * bk + (wb * bk - wpx) / 2); bp->y = (short)ty;
            set_text(bp, it->text[v]);
            line_prim(it->col, it->x0, ay, it->x1, ay, 4 | 2, it->key);
            return 1;
        }
        return 0;
    }
    /* IT_VDIM: a vertical arrow between the two levels in a free column, the text beside it */
    {
        int ytop = it->y0 < it->y1 ? it->y0 : it->y1, ybot = it->y0 < it->y1 ? it->y1 : it->y0;
        int rt = ytop / bk, rb = ybot / bk;
        for (int v = 0; v < it->ntext && rb - rt >= 3; v++) {
            int tw = tw_of(font, it->text[v]), wpx = tw + 10, wb = (wpx + bk - 1) / bk, hb = (th + bk - 1) / bk;
            int pc = clampi(it->x0 / bk, 0, nc - 1), rm = clampi((rt + rb) / 2, 0, nr - hb);
            int best = 1 << 30, bc = -1, side = 0;
            for (int dc = 0; dc < nc && dc * 2 < best; dc++) {
                for (int s2 = -1; s2 <= 1; s2 += 2) {
                    if (dc == 0 && s2 == 1) continue;
                    int c = pc + s2 * dc;
                    if (c < 0 || c >= nc) continue;
                    int okc = 1;
                    for (int rr = rt + 1; rr <= rb - 1 && okc; rr++) if (rr >= nr || rn[rr][c] < 1) okc = 0;
                    if (!okc) continue;
                    if (fits(c + 1, rm, wb, hb)) { if (dc * 2 < best) { best = dc * 2; bc = c; side = 1; } }
                    else if (fits(c - wb, rm, wb, hb)) { if (dc * 2 < best) { best = dc * 2; bc = c; side = -1; } }
                }
            }
            if (bc < 0) continue;
            for (int rr = rt + 1; rr <= rb - 1; rr++) occ[rr][bc] = 1;
            for (int rr = rt + 1; rr <= rb - 1; rr++) runs_row(rr);
            int lc = side > 0 ? bc + 1 : bc - wb;
            commit(lc, rm, wb, hb);
            mem[it->key].c = (signed char)bc; mem[it->key].r = (signed char)rm; mem[it->key].v = (signed char)v; mem[it->key].used = 1;
            bp = prim_add(OVP_BUBBLE, it->col, font, it->key, it->prio);
            if (!bp) return 0;
            bp->w = (short)wpx; bp->h = (short)th;
            bp->x = (short)(side > 0 ? lc * bk + 1 : lc * bk + wb * bk - wpx - 1); bp->y = (short)(rm * bk + (hb * bk - th) / 2);
            set_text(bp, it->text[v]);
            line_prim(it->col, bc * bk + bk / 2, ytop, bc * bk + bk / 2, ybot, 4 | 2, it->key);
            return 1;
        }
        /* no free column between the levels (a sine fills every column): a plain label at the level instead of the arrow */
        struct item lb = *it;
        lb.kind = IT_LABEL; lb.ax = clampi(it->x0, 0, E.gw - 1); lb.ay = (ytop + ybot) / 2; lb.align = AL_E; lb.leader = 0;
        return place_item(&lb);
    }
}

/* labels of other modules (the bus view) in the same placement: same search as above for labels with a leader that do not come from the insight
 * features. Area, rectangles that must stay free and anchors are in screen pixels. The plan is untouched (the grid is rebuilt at the start of every plan).
 * Returns the number placed; l[i].placed tells which. */
int overlay_place_xlabels(struct ov_xl *l, int n, int x0, int y0, int w, int h, const struct ov_rect *taken, int nt, int (*tw)(int, const char *), int font, int th)
{
    int snc = nc, snr = nr, sbk = bk, placed = 0;
    bk = 8; nc = clampi((w + bk - 1) / bk, 1, NCMAX); nr = clampi((h + bk - 1) / bk, 1, NRMAX);
    for (int r = 0; r < nr; r++) for (int c = 0; c < nc; c++) occ[r][c] = 0;
    for (int i = 0; i < nt; i++) mark_px(taken[i].x - x0 - 1, taken[i].y - y0 - 1, taken[i].w + 2, taken[i].h + 2);
    runs_all();
    for (int i = 0; i < n; i++) {
        static const unsigned char order[3] = {AL_N, AL_S, AL_NE};
        struct ov_xl *x = &l[i];
        x->placed = 0;
        int wpx = tw(font, x->text) + 10, hpx = th + 4, wb = (wpx + bk - 1) / bk, hb = (hpx + bk - 1) / bk;
        for (int k = 0; k < 3 && !x->placed; k++) {
            int wx, wy, c, r;
            rect_of_align(order[k], x->ax - x0, x->ay - y0, wpx, hpx, &wx, &wy);
            if (find_free(wb, hb, clampi(wx / bk, 0, nc - wb), clampi(wy / bk, 0, nr - hb), 2, 3, 3, 14, 26, &c, &r)) {
                commit(c, r, wb, hb);
                x->w = (short)wpx; x->h = (short)hpx;
                x->x = (short)(x0 + c * bk + (wb * bk - wpx) / 2); x->y = (short)(y0 + r * bk + (hb * bk - hpx) / 2);
                x->placed = 1; placed++;
            }
        }
    }
    nc = snc; nr = snr; bk = sbk;
    return placed;
}

static unsigned hash_prims(void)
{
    unsigned h = 2166136261u;
    for (int i = 0; i < S.nprim; i++) {
        const struct ov_prim *p = &S.p[i];
        h = (h ^ p->type) * 16777619u; h = (h ^ (unsigned)p->x) * 16777619u; h = (h ^ (unsigned)p->y) * 16777619u;
        h = (h ^ (unsigned)(p->w & 0xFFFF)) * 16777619u; h = (h ^ (unsigned)(p->h & 0xFFFF)) * 16777619u; h = (h ^ p->col) * 16777619u; h = (h ^ p->dashed) * 16777619u;
        for (const char *s = p->text; *s; s++) h = (h ^ (unsigned char)*s) * 16777619u;
    }
    return h;
}

static void build_occupancy(void)
{
    for (int r = 0; r < nr; r++) for (int c = 0; c < nc; c++) occ[r][c] = 0;
    int vs, vn;
    overlay_view(&vs, &vn);
    static short ca[NCMAX], cb[NCMAX];
    for (int bc = 0; bc < nc; bc++) {
        int a = vs + (int)((unsigned)(bc * bk * vn) / (unsigned)E.gw), b = vs + (int)((unsigned)((bc + 1) * bk * vn + E.gw - 1) / (unsigned)E.gw) + 1;
        ca[bc] = (short)clampi(a, 0, E.nsamp - 1); cb[bc] = (short)clampi(b, 0, E.nsamp - 1);
    }
    for (int ch = 0; ch < 2; ch++) {
        const signed char *s = E.smp[ch];
        if (!s || !E.ch_on[ch]) continue;
        for (int bc = 0; bc < nc; bc++) {
            int a = ca[bc], b = cb[bc];
            int lo = 127, hi = -128;
            for (int i = a; i <= b; i++) { int v = s[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
            int y0 = drow(ch, hi), y1 = drow(ch, lo);
            if (y0 > y1) { int t = y0; y0 = y1; y1 = t; }
            mark_blocks(bc, (y0 - 3) / bk < 0 ? 0 : (y0 - 3) / bk, bc, (y1 + 3) / bk);
        }
    }
    for (int i = 0; i < E.nres; i++) mark_px(E.res[i].x - 1, E.res[i].y - 1, E.res[i].w + 2, E.res[i].h + 2);
    runs_all();
}

static void check_overlaps(void)
{
    long ov = 0;
    for (int i = 0; i < S.nprim; i++) {
        const struct ov_prim *a = &S.p[i];
        if (a->type != OVP_BUBBLE && a->type != OVP_BADGE && a->type != OVP_CAPTION) continue;
        for (int j = i + 1; j < S.nprim; j++) {
            const struct ov_prim *b = &S.p[j];
            if (b->type != OVP_BUBBLE && b->type != OVP_BADGE && b->type != OVP_CAPTION) continue;
            int w = (a->x + a->w < b->x + b->w ? a->x + a->w : b->x + b->w) - (a->x > b->x ? a->x : b->x);
            int h = (a->y + a->h < b->y + b->h ? a->y + a->h : b->y + b->h) - (a->y > b->y ? a->y : b->y);
            if (w > 0 && h > 0) ov += w * h;
        }
        for (int k = 0; k < E.nres; k++) {
            const struct ov_rect *b = &E.res[k];
            int w = (a->x + a->w < b->x + b->w ? a->x + a->w : b->x + b->w) - (a->x > b->x ? a->x : b->x);
            int h = (a->y + a->h < b->y + b->h ? a->y + a->h : b->y + b->h) - (a->y > b->y ? a->y : b->y);
            if (w > 0 && h > 0) ov += w * h;
        }
    }
    S.overlap_px = (int)(ov > 0x7FFFFFFF ? 0x7FFFFFFF : ov);
}

static void sort_items(void)
{
    for (int i = 1; i < nitems; i++) {
        struct item t = items[i];
        int j = i - 1;
        while (j >= 0 && (items[j].prio < t.prio)) { items[j + 1] = items[j]; j--; }
        items[j + 1] = t;
    }
}

static void do_plan(void)
{
    unsigned long long t0 = os_now_us();
    bk = E.blk > 0 ? E.blk : 8;
    nc = clampi(E.gw / bk, 1, NCMAX); nr = clampi(E.gh / bk, 1, NRMAX);
    plan_xform();
    unsigned long long tq = os_now_us();
    build_occupancy();
    perf_add(PF_PL_OCC, tq); tq = os_now_us();
    nitems = 0;
    if (annotate_mode != ANN_OFF) build_items();
    build_badges();
    sort_items();
    perf_add(PF_PL_ITEMS, tq); tq = os_now_us();
    prim_clear();
    plan_dropped = 0;
    for (int i = 0; i < 96; i++) { placed_keys[i] = 0; tried[i] = 0; }
    if (caption[0]) {
        struct ov_prim *p = prim_add(OVP_CAPTION, 3, E.font_l, 90, 101);
        if (p) {
            int tw = tw_of(E.font_l, caption);
            p->w = (short)(tw + 20); p->h = (short)(E.h_l + 8); p->x = (short)(E.gw / 2 - p->w / 2); p->y = 6;
            set_text(p, caption);
            mark_px(p->x, p->y, p->w, p->h);
            for (int r = 0; r < nr; r++) runs_row(r);
        }
    }
    for (int i = 0; i < nitems; i++) {
        tried[items[i].key] = 1;
        if (place_item(&items[i])) placed_keys[items[i].key] = 1;
        else { plan_dropped++; mem[items[i].key].used = 0; if (items[i].kind == IT_LABEL) emit_lines(&items[i]); }
    }
    for (int k = 0; k < 96; k++) if (!placed_keys[k]) mem[k].used = 0;
    perf_add(PF_PL_PLACE, tq); tq = os_now_us();
    S.dropped = plan_dropped;
    unsigned h = hash_prims();
    static unsigned last_hash;
    unsigned lh = 2166136261u;  /* the raster is only redone when the line prims changed */
    for (int i = 0; i < S.nprim; i++) {
        const struct ov_prim *p = &S.p[i];
        if (p->type != OVP_LINE && p->type != OVP_ARROW) continue;
        lh = (lh ^ p->type) * 16777619u; lh = (lh ^ (unsigned)p->x) * 16777619u; lh = (lh ^ (unsigned)p->y) * 16777619u;
        lh = (lh ^ (unsigned)(p->w & 0xFFFF)) * 16777619u; lh = (lh ^ (unsigned)(p->h & 0xFFFF)) * 16777619u; lh = (lh ^ p->col) * 16777619u; lh = (lh ^ p->dashed) * 16777619u;
    }
    static unsigned last_lh = 1;
    if (lh != last_lh) {
        lines_clear();
        for (int i = 0; i < S.nprim; i++) if (S.p[i].type == OVP_LINE || S.p[i].type == OVP_ARROW) raster_prim(&S.p[i]);
        last_lh = lh;
    }
    int any = 0;
    for (int i = 0; i < S.nprim; i++) if (S.p[i].type == OVP_LINE || S.p[i].type == OVP_ARROW) any = 1;
    if (any != lines_any || h != last_hash) lgen_v++;
    lines_any = any;
    last_hash = h;
    S.gen = lgen_v;
    perf_add(PF_PL_LINES, tq);
    check_overlaps();
    S.plans++;
    S.plan_ms = E.now_ms;
    last_plan_ms = E.now_ms;
    unsigned long long dt = os_now_us() - t0;
    S.cost_us = dt > 1000000 ? 1000000 : (unsigned)dt;
    if (S.cost_us > S.cost_max_us) S.cost_max_us = S.cost_us;
}

/* does the set of wanted items still match the screen? 0 yes (texts refreshed in place), 1 an item came or went, 2 a text no longer fits */
static int items_changed(void)
{
    int want[96];
    for (int i = 0; i < 96; i++) want[i] = 0;
    nitems = 0;
    if (annotate_mode != ANN_OFF) build_items();
    build_badges();
    int diff = 0;
    for (int i = 0; i < nitems; i++) {
        want[items[i].key] = 1;
        if (!tried[items[i].key]) { diff = diff ? diff : 1; continue; }
        if (!placed_keys[items[i].key]) continue;
        for (int k = 0; k < S.nprim; k++) {
            if (S.p[k].key != items[i].key || (S.p[k].type != OVP_BUBBLE && S.p[k].type != OVP_BADGE)) continue;
            int fitv = -1;
            for (int v = 0; v < items[i].ntext; v++) if (v >= mem[items[i].key].v && tw_of(S.p[k].font, items[i].text[v]) + 10 <= S.p[k].w) { fitv = v; break; }
            if (fitv >= 0) set_text(&S.p[k], items[i].text[fitv]);
            else diff = 2;
        }
    }
    for (int k = 0; k < 96; k++) if (tried[k] && !want[k]) diff = diff ? diff : 1;
    return diff;
}

void overlay_update(const struct ov_env *env)
{
    E = *env;
    unsigned now = E.now_ms;
    unsigned res_hash = 2166136261u;
    for (int i = 0; i < E.nres; i++) {
        res_hash = (res_hash ^ (unsigned)E.res[i].x) * 16777619u; res_hash = (res_hash ^ (unsigned)E.res[i].y) * 16777619u;
        res_hash = (res_hash ^ (unsigned)E.res[i].w) * 16777619u; res_hash = (res_hash ^ (unsigned)E.res[i].h) * 16777619u;
    }
    bk = E.blk > 0 ? E.blk : 8;
    nc = clampi(E.gw / bk, 1, NCMAX); nr = clampi(E.gh / bk, 1, NRMAX);
    int hold = KNOB_HELD(now);
    unsigned ig = insight_gen();
    int force = ev_flag || ig != plan_ins_gen || E.sig != plan_sig || res_hash != plan_res_hash || vgen_v != plan_view_gen || annotate_mode != last_mode || hold != last_hold || auto_level != last_auto || !S.plans;
    if (!force && now - last_chk_ms < CHECK_MS) return;
    if (!force) {
        last_chk_ms = now;
        unsigned long long tq = os_now_us();
        int d = items_changed();
        perf_add(PF_ITEMCHK, tq);
        if (d == 2 && now - last_plan_ms >= LOCK_MS) force = 1;
        else if (d == 1 && now - last_plan_ms >= BIG_MS) force = 1;
        else if (now - last_plan_ms >= LOCK_MS * 4 && S.nprim) force = 1;
    }
    if (!force) return;
    ev_flag = 0; plan_ins_gen = ig; plan_sig = E.sig; plan_res_hash = res_hash; plan_view_gen = vgen_v; last_mode = annotate_mode; last_hold = hold; last_auto = auto_level;
    do_plan();
}

/* state dump for tests and telemetry (link command 0x6e, docs/insight_overlay.md) */
static unsigned char *w16(unsigned char *o, unsigned v) { *o++ = (unsigned char)v; *o++ = (unsigned char)(v >> 8); return o; }
static unsigned char *w32(unsigned char *o, unsigned v) { o = w16(o, v & 0xFFFF); return w16(o, v >> 16); }

void insight_dump(unsigned char *out, int *n, int max)
{
    unsigned char *o = out;
    const struct ins_set *is = insight_get();
    if (max < 64 + is->n * 36 + S.nprim * (14 + OV_TXT)) { *n = 0; return; }
    int bb = 0;
    for (int i = 1; i <= 8; i++) if (badge[i].on) bb |= 1 << (i - 1);
    int vs, vn;
    overlay_view(&vs, &vn);
    *o++ = 1; *o++ = (unsigned char)is->n; *o++ = (unsigned char)S.nprim; *o++ = (unsigned char)annotate_mode;
    *o++ = (unsigned char)tour_active(); *o++ = (unsigned char)tour_step_index(); *o++ = (unsigned char)tour_steps(); *o++ = (unsigned char)S.sep_active;
    *o++ = (unsigned char)lines_any; *o++ = (unsigned char)bb; *o++ = (unsigned char)S.dropped; *o++ = (unsigned char)tips_on;
    o = w32(o, insight_cost_us()); o = w32(o, insight_cost_max_us()); o = w32(o, insight_cost_avg_us());
    o = w32(o, S.cost_us); o = w32(o, S.cost_max_us); o = w32(o, S.plans); o = w32(o, S.gen); o = w32(o, (unsigned)S.overlap_px);
    o = w32(o, tips_seen_bits()); o = w16(o, (unsigned)vs); o = w16(o, (unsigned)vn);
    for (int c = 0; c < 2; c++) { *o++ = (unsigned char)xf[c].on; o = w16(o, (unsigned)xf[c].sc); o = w16(o, (unsigned)xf[c].dy & 0xFFFF); }
    *o++ = (unsigned char)tour_badge_on; *o++ = 0;
    for (int i = 0; i < is->n; i++) {
        const struct ins_feat *f = &is->f[i];
        *o++ = f->kind; *o++ = f->ch; *o++ = f->conf; *o++ = f->flags;
        o = w16(o, (unsigned)f->y & 0xFFFF); o = w16(o, (unsigned)f->y2 & 0xFFFF);
        o = w32(o, (unsigned)f->x0); o = w32(o, (unsigned)f->x1);
        o = w32(o, (unsigned)(f->value & 0xFFFFFFFFLL)); o = w32(o, (unsigned)((unsigned long long)f->value >> 32));
        o = w32(o, f->unc); o = w32(o, f->stable_ms); o = w32(o, f->aux);
    }
    for (int i = 0; i < S.nprim; i++) {
        const struct ov_prim *p = &S.p[i];
        *o++ = p->type; *o++ = p->col; *o++ = p->font; *o++ = p->key; *o++ = p->prio; *o++ = p->dashed;
        o = w16(o, (unsigned)p->x & 0xFFFF); o = w16(o, (unsigned)p->y & 0xFFFF); o = w16(o, (unsigned)p->w & 0xFFFF); o = w16(o, (unsigned)p->h & 0xFFFF);
        for (int k = 0; k < OV_TXT; k++) *o++ = (unsigned char)p->text[k];
    }
    *n = (int)(o - out);
}

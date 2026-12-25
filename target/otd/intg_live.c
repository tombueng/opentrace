/* Signal integrity, live layer: runs integrity.c on the shown record of CH1 and CH2, keeps the edge profiles over many records and lets the result
 * through the calm gate (docs/ui/stable_display.md: a value is shown only after it stood still for 3 s and 8 records). Also builds the findings, the toast,
 * the settings and the link command (0x6e op 40). */
#include "otd.h"
#include "insight.h"
#include "integrity.h"

typedef long long ll;
int intg_on = 1, intg_toast = 1, intg_class = SC_AUTO, tour_text = 2, tour_speed = 1;

static struct intg_chan cur[2], shown[2], cand[2];
static struct intg_prof prof[2][2];
static unsigned gen;
static unsigned cand_t[2], cand_n[2];
static unsigned char have_cand[2];
static unsigned cost_us, cost_max_us, hum_ms;
static struct intg_q hum_keep[2];
static struct { unsigned recs, with; struct intg_gl last; int nlast; } glr[2];
static struct { int n, head, nsn; int frac[ES_N]; signed char sn[ES_N][ES_W]; int off[64], noff; } ring[2][2];
static struct intg_lens lens_buf;

static ll llabs_(ll v) { return v < 0 ? -v : v; }

unsigned intg_gen(void) { return gen; }
unsigned intg_cost_us(void) { return cost_us; }
unsigned intg_cost_max_us(void) { return cost_max_us; }
const struct intg_chan *intg_get(int c) { return &shown[c & 1]; }
void intg_glitch_stats(int c, unsigned *recs, unsigned *with) { *recs = glr[c & 1].recs; *with = glr[c & 1].with; }

static void zero(void *p, unsigned n) { unsigned char *z = p; for (unsigned i = 0; i < n; i++) z[i] = 0; }

void intg_reset(void)
{
    for (int c = 0; c < 2; c++) {
        intg_prof_reset(&prof[c][0]); intg_prof_reset(&prof[c][1]);
        have_cand[c] = 0; cand_n[c] = 0;
        zero(&glr[c], sizeof glr[c]); zero(&shown[c], sizeof shown[c]); zero(&hum_keep[c], sizeof hum_keep[c]);
        zero(&ring[c], sizeof ring[c]);
    }
    hum_ms = 0;
    gen++;
}

int intg_chan_grade(const struct intg_chan *c)
{
    int w = IG_NA;
    for (int k = 0; k < IQ_NQ; k++) if (c->q[k].have && c->q[k].grade > w) w = c->q[k].grade;
    return w;
}

static int q_same(const struct intg_q *a, const struct intg_q *b, int k)
{
    if (a->have != b->have) return 0;
    if (!a->have || k == IQ_GLITCH) return 1;
    if (a->grade != b->grade) return 0;
    ll tol = (ll)(a->unc > b->unc ? a->unc : b->unc) * 2, pct = llabs_(a->v) / 12;
    if (pct > tol) tol = pct;
    return llabs_(a->v - b->v) <= tol;
}
static int chan_same(const struct intg_chan *a, const struct intg_chan *b)
{
    if (a->valid != b->valid || a->cls != b->cls || a->digital != b->digital || a->flat != b->flat) return 0;
    for (int k = 0; k < IQ_NQ; k++) if (!q_same(&a->q[k], &b->q[k], k)) return 0;
    return 1;
}

static void ring_push(int c, int p, const signed char *s, int near16)
{
    int e = near16 / 16;
    if (e - ES_PRE < 0 || e - ES_PRE + ES_W > NSAMP) return;
    int h = ring[c][p].head;
    for (int i = 0; i < ES_W; i++) ring[c][p].sn[h][i] = s[e - ES_PRE + i];
    ring[c][p].frac[h] = near16 - e * 16;
    ring[c][p].head = (h + 1) % ES_N;
    if (ring[c][p].nsn < ES_N) ring[c][p].nsn++;
    int o = (ring[c][p].n++) % 64;
    ring[c][p].off[o] = near16 - CENTER * 16;
    if (ring[c][p].noff < 64) ring[c][p].noff++;
}

void intg_on_record(int still)
{
    if (!intg_on) return;
    unsigned long long t0 = os_now_us();
    const unsigned now = calm_now(), st = calm_stable_ms(), ms = os_now_ms();
    int did_hum = 0;
    for (int c = 0; c < 2; c++) {
        const signed char *s = proc_samples(c);
        if (!s || !vert_on(c)) { cur[c].valid = 0; shown[c].valid = 0; continue; }
        struct intg_in in;
        zero(&in, sizeof in);
        in.s = s; in.a0 = CENTER - 1600; in.a1 = CENTER + 1600; in.center = CENTER;
        in.period_ns = sample_period_ns(hist_disp_tb()); in.uvc = vert_uv(c); in.pos = vert_pos(c); in.cls_override = intg_class;
        const signed char *so = proc_samples(c ^ 1);
        if (so && vert_on(c ^ 1)) { in.other = so; in.uvc_other = vert_uv(c ^ 1); }
        if (still) { intg_prof_reset(&prof[c][0]); intg_prof_reset(&prof[c][1]); }
        in.prof[0] = &prof[c][0]; in.prof[1] = &prof[c][1];
        in.want_hum = (hum_ms == 0 || ms - hum_ms >= 2000u) && in.period_ns >= 12500u && in.period_ns <= 4000000u;  /* the dearest part: once per 2 s */
        if (in.want_hum) did_hum = 1;
        intg_analyze(&in, &cur[c]);
        if (cur[c].q[IQ_HUM].have) hum_keep[c] = cur[c].q[IQ_HUM];
        else if (!in.want_hum) cur[c].q[IQ_HUM] = hum_keep[c];
        for (int p = 0; p < 2; p++) if (cur[c].near_e16[p]) ring_push(c, p, s, cur[c].near_e16[p]);
        if (!still) {
            glr[c].recs++;
            if (cur[c].digital && cur[c].ngl > 0) { glr[c].with++; glr[c].last = cur[c].gl[0]; glr[c].nlast = cur[c].ngl; }
            if (glr[c].recs >= 400) { glr[c].recs /= 2; glr[c].with /= 2; }
        } else { glr[c].recs = 1; glr[c].with = cur[c].ngl > 0; if (cur[c].ngl > 0) { glr[c].last = cur[c].gl[0]; glr[c].nlast = cur[c].ngl; } }
        if (cur[c].digital) {
            struct intg_q *g = &cur[c].q[IQ_GLITCH];
            if (glr[c].with > 0 || g->have) {
                g->have = 1;
                g->v = glr[c].with ? glr[c].nlast + cur[c].q[IQ_GLITCH].aux2 : g->v;
                g->v2 = glr[c].with ? glr[c].last.width_ps : g->v2;
                g->aux = glr[c].with ? glr[c].nlast : g->aux;
                g->grade = (unsigned char)(glr[c].with == 0 ? (g->v == 0 ? IG_GOOD : g->v == 1 ? IG_OK : IG_BAD) : glr[c].with < 2 && g->v < 2 ? IG_OK : IG_BAD);
            }
        }
        if (still || !shown[c].valid || !cur[c].valid) {
            shown[c] = cur[c]; have_cand[c] = 0; cand_n[c] = 0; gen++;
        } else if (chan_same(&shown[c], &cur[c])) {
            have_cand[c] = 0; cand_n[c] = 0;
            shown[c].q[IQ_GLITCH] = cur[c].q[IQ_GLITCH];
            shown[c].ngl = cur[c].ngl;
        } else {
            if (have_cand[c] && chan_same(&cand[c], &cur[c])) { if (cand_n[c] < 65535) cand_n[c]++; }
            else { cand[c] = cur[c]; have_cand[c] = 1; cand_t[c] = now; cand_n[c] = 1; }
            if (now - cand_t[c] >= st && cand_n[c] >= 8) { shown[c] = cur[c]; have_cand[c] = 0; cand_n[c] = 0; gen++; }
        }
    }
    if (did_hum || hum_ms == 0) hum_ms = ms ? ms : 1;
    unsigned long long dt = os_now_us() - t0;
    cost_us = dt > 1000000 ? 1000000 : (unsigned)dt;
    if (cost_us > cost_max_us) cost_max_us = cost_us;
}

static int grade_of(const struct intg_q *q) { return q->have ? q->grade : IG_NA; }

int intg_findings(struct intg_find *out, int max)
{
    int n = 0;
    struct intg_find all[2 * FD_N];
    int na = 0;
    for (int c = 0; c < 2; c++) {
        const struct intg_chan *h = &shown[c];
        if (!h->valid) continue;
        const struct intg_q *q = h->q;
        struct { int type, g, k; } v[FD_N] = {
            {FD_RING, grade_of(&q[IQ_RING]), IQ_RING},
            {FD_OVER, grade_of(&q[IQ_OVER]) >= grade_of(&q[IQ_UNDER]) ? grade_of(&q[IQ_OVER]) : grade_of(&q[IQ_UNDER]), q[IQ_OVER].v >= q[IQ_UNDER].v ? IQ_OVER : IQ_UNDER},
            {FD_SLOW, grade_of(&q[IQ_RISE]) > grade_of(&q[IQ_FALL]) ? (grade_of(&q[IQ_RISE]) > grade_of(&q[IQ_SLEW]) ? grade_of(&q[IQ_RISE]) : grade_of(&q[IQ_SLEW])) : (grade_of(&q[IQ_FALL]) > grade_of(&q[IQ_SLEW]) ? grade_of(&q[IQ_FALL]) : grade_of(&q[IQ_SLEW])), IQ_RISE},
            {FD_NOISE, grade_of(&q[IQ_NOISE]), IQ_NOISE}, {FD_JITTER, grade_of(&q[IQ_JITTER]), IQ_JITTER}, {FD_CLIP, grade_of(&q[IQ_CLIP]), IQ_CLIP},
            {FD_DROOP, grade_of(&q[IQ_DROOP]), IQ_DROOP}, {FD_GLITCH, grade_of(&q[IQ_GLITCH]), IQ_GLITCH}, {FD_XTALK, grade_of(&q[IQ_XTALK]), IQ_XTALK},
            {FD_HUM, grade_of(&q[IQ_HUM]), IQ_HUM}, {FD_DUTY, grade_of(&q[IQ_DUTY]), IQ_DUTY}};
        for (int i = 0; i < FD_N; i++) {
            if (v[i].g == IG_NA) continue;
            if (v[i].type == FD_CLIP && q[IQ_CLIP].v == 0 && v[i].g == IG_GOOD) continue;
            all[na].type = (unsigned char)v[i].type; all[na].ch = (unsigned char)c; all[na].grade = (unsigned char)v[i].g; all[na].q = (unsigned char)v[i].k; na++;
        }
    }
    for (int g = IG_BAD; g >= IG_GOOD; g--)
        for (int i = 0; i < na && n < max && n < INTG_MAXF; i++) if (all[i].grade == g) out[n++] = all[i];
    return n;
}

const char *intg_grade_name(int g) { return g == IG_GOOD ? "GOOD" : g == IG_OK ? "OK" : g == IG_BAD ? "POOR" : "-"; }

static int pop_on, pop_ch, pop_type, pop_tour;
static unsigned pop_gen;
unsigned intg_popup_gen(void) { return pop_gen; }
int intg_popup_active(void) { return pop_on; }
int intg_popup_ch(void) { return pop_ch; }
int intg_popup_type(void) { return pop_type; }
int intg_popup_in_tour(void) { return pop_on && pop_tour; }
void intg_popup_set_tour(int on) { pop_tour = on; }
void intg_popup_close(void) { if (pop_on) { pop_on = 0; pop_tour = 0; pop_gen++; } }

int intg_popup_open(int index)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    if (n <= 0) return 0;
    if (index < 0 || index >= n) index = 0;
    pop_on = 1; pop_tour = 0; pop_ch = f[index].ch; pop_type = f[index].type; pop_gen++;
    ui_set_card("", "", "", 0, 0);  /* the toast would lie half under the popup */
    return 1;
}
int intg_popup_open_kind(int ch, int type)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    for (int i = 0; i < n; i++) if (f[i].ch == ch && f[i].type == type) { pop_on = 1; pop_ch = ch; pop_type = type; pop_gen++; ui_set_card("", "", "", 0, 0); return 1; }
    return 0;
}
int intg_popup_index(int *nn)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    *nn = n;
    for (int i = 0; i < n; i++) if (f[i].ch == pop_ch && f[i].type == pop_type) return i;
    return 0;
}
int intg_popup_step(int dir)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    if (!pop_on || n <= 0) return 0;
    int i = intg_popup_index(&n);
    i = (i + (dir > 0 ? 1 : n - 1)) % n;
    pop_ch = f[i].ch; pop_type = f[i].type; pop_gen++;
    return 1;
}

int intg_toast_poll(unsigned now, char *title, char *l1, char *l2, int *accent)
{
    static unsigned last_ms, seen_key[2][FD_N]; static int init;
    if (!intg_toast || !intg_on) return 0;
    if (!init) { init = 1; last_ms = now - 30000u; }
    if (now - last_ms < 20000u) return 0;
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    for (int i = 0; i < n; i++) {
        if (f[i].grade < (intg_toast >= 2 ? IG_OK : IG_BAD)) continue;
        if (f[i].grade == IG_OK && f[i].type == FD_CLIP) continue;
        unsigned *k = &seen_key[f[i].ch][f[i].type];
        if (*k && now - *k < 120000u) continue;  /* the same finding is announced once in two minutes */
        *k = now ? now : 1; last_ms = now;
        char *p = put_str(title, "SIGNAL QUALITY"); *p = 0;
        p = put_str(l1, f[i].ch ? "CH2 " : "CH1 "); p = put_str(p, f[i].grade == IG_BAD ? "poor: " : "ok: ");
        p += intg_summary(&shown[f[i].ch], &f[i], p); *p = 0;
        p = put_str(l2, "F1: what it means, what to do"); *p = 0;
        *accent = f[i].grade == IG_BAD ? 3 : 2;
        return 1;
    }
    return 0;
}

const struct intg_lens *intg_lens(int c, int p)
{
    c &= 1; p &= 1;
    struct intg_lens *L = &lens_buf;
    if (!shown[c].valid || !ring[c][p].nsn || prof[c][p].n < 1) return 0;
    zero(L, sizeof *L);
    L->ch = c; L->dir = p; L->n = prof[c][p].n; L->nsnip = ring[c][p].nsn;
    for (int i = 0; i < ring[c][p].nsn; i++) {
        int src = (ring[c][p].head - 1 - i + 2 * ES_N) % ES_N;
        for (int k = 0; k < ES_W; k++) L->snip[i][k] = ring[c][p].sn[src][k];
        L->frac[i] = ring[c][p].frac[src];
    }
    const struct intg_prof *pr = &prof[c][p];
    int B0 = 4 * IP_PRE, last = 0;
    for (int i = 0; i < 4 * ES_W; i++) {
        int b = B0 - 4 * ES_PRE + i;
        if (b >= 0 && b < IP_B && pr->cnt[b] > 0) { L->avg[i] = (int)(pr->sum[b] / pr->cnt[b]); last = L->avg[i]; } else L->avg[i] = last;
    }
    int lo = shown[c].lo, hi = shown[c].hi;
    const struct intg_q *hq = &shown[c].q[IQ_HIGH], *lq = &shown[c].q[IQ_LOW];
    if (hq->have && lq->have) { hi = hq->y; lo = lq->y; }
    L->lo100 = lo * 100; L->hi100 = hi * 100;
    L->sigma100 = shown[c].q[IQ_NOISE].have ? shown[c].q[IQ_NOISE].aux : 30;
    L->have = intg_prof_measure(pr, p == 0 ? 1 : -1, p == 0 ? lo * 100 : hi * 100, hi - lo > 0 ? hi - lo : 1, L->sigma100, &L->pm);
    L->jit_n = ring[c][p].noff;
    if (L->jit_n >= 4) {
        int mn = 1 << 30, mx = -(1 << 30);
        for (int i = 0; i < L->jit_n; i++) { if (ring[c][p].off[i] < mn) mn = ring[c][p].off[i]; if (ring[c][p].off[i] > mx) mx = ring[c][p].off[i]; }
        int span = mx - mn + 1, step = (span + 15) / 16;
        if (step < 1) step = 1;
        L->jit_lo16 = mn; L->jit_step16 = step;
        for (int i = 0; i < L->jit_n; i++) { int b = (ring[c][p].off[i] - mn) / step; if (b > 15) b = 15; L->jit[b]++; }
    }
    return L;
}

int intg_load_kv(const char *k, unsigned v)
{
    if (str_eq(k, "intg")) { intg_on = v != 0; return 1; }
    if (str_eq(k, "intgtoast")) { if (v < 3) intg_toast = (int)v; return 1; }
    if (str_eq(k, "intgcls")) { if (v < SC_N) intg_class = (int)v; return 1; }
    if (str_eq(k, "tourtext")) { if (v < 3) tour_text = (int)v; return 1; }
    if (str_eq(k, "tourspd")) { if (v < 3) tour_speed = (int)v; return 1; }
    return 0;
}
char *intg_settings(char *p)
{
    static const char *const k[5] = {"intg", "intgtoast", "intgcls", "tourtext", "tourspd"};
    int v[5] = {intg_on, intg_toast, intg_class, tour_text, tour_speed};
    for (int i = 0; i < 5; i++) { p = put_str(p, k[i]); *p++ = '='; p = put_uint(p, (unsigned)v[i]); *p++ = '\n'; }
    return p;
}

/* link command 0x6e op 40:
 * [40, 0]  dump: [0][nch=2] per channel: u8 valid, cls, grade, digital, flat, u16 prof_n rise, prof_n fall, u32 glitch records, glitch records with an event,
 *          u8 ngl, then per glitch i64 delay_ps, i64 width_ps, i32 amp counts, then per quantity (IQ_NQ): u8 have, grade, flags, i64 v, i64 v2, u32 unc, i32 aux, i32 aux2
 * [40, 1, what, value]  1 integrity on / off, 2 toast mode, 3 class, 4 tour text, 5 tour speed
 * [40, 2, index]  open the popup for finding index (255 = the worst), [40, 3] close it
 * [40, 4, index]  text of finding index: [0] ch type grade then title 0 what 0 values 0 rating 0 todo1 0 todo2 0 todo3 0
 * [40, 5]  reset the profiles and the calm result */
static unsigned char *w32(unsigned char *o, unsigned v) { for (int i = 0; i < 4; i++) *o++ = (unsigned char)(v >> (8 * i)); return o; }
static unsigned char *w64(unsigned char *o, ll v) { for (int i = 0; i < 8; i++) *o++ = (unsigned char)((unsigned long long)v >> (8 * i)); return o; }

int intg_link(const unsigned char *p, int n, unsigned char *out)
{
    int sub = n > 1 ? p[1] : 0;
    unsigned char *o = out;
    *o++ = 0;
    if (sub == 0) {
        *o++ = 2;
        for (int c = 0; c < 2; c++) {
            const struct intg_chan *h = &shown[c];
            *o++ = (unsigned char)h->valid; *o++ = (unsigned char)h->cls; *o++ = (unsigned char)intg_chan_grade(h); *o++ = (unsigned char)h->digital; *o++ = (unsigned char)h->flat;
            *o++ = (unsigned char)h->prof_n[0]; *o++ = (unsigned char)(h->prof_n[0] >> 8); *o++ = (unsigned char)h->prof_n[1]; *o++ = (unsigned char)(h->prof_n[1] >> 8);
            o = w32(o, glr[c].recs); o = w32(o, glr[c].with);
            int ng = h->ngl > IG_MAXGL ? IG_MAXGL : h->ngl;
            *o++ = (unsigned char)ng;
            for (int i = 0; i < ng; i++) { o = w64(o, h->gl[i].delay_ps); o = w64(o, h->gl[i].width_ps); o = w32(o, (unsigned)h->gl[i].amp_c); }
            for (int k = 0; k < IQ_NQ; k++) {
                const struct intg_q *q = &h->q[k];
                *o++ = q->have; *o++ = q->grade; *o++ = q->flags; o = w64(o, q->v); o = w64(o, q->v2); o = w32(o, q->unc); o = w32(o, (unsigned)q->aux); o = w32(o, (unsigned)q->aux2);
            }
        }
        return (int)(o - out);
    }
    int arg = n > 2 ? p[2] : 0;
    switch (sub) {
    case 1: { int w = arg, v = n > 3 ? p[3] : 0;
        if (w == 1) intg_on = v != 0; else if (w == 2 && v < 3) intg_toast = v; else if (w == 3 && v < SC_N) { intg_class = v; intg_reset(); } else if (w == 4 && v < 3) tour_text = v; else if (w == 5 && v < 3) tour_speed = v; else out[0] = 1;
        settings_save(); break; }
    case 2: if (!intg_popup_open(arg == 255 ? 0 : arg)) out[0] = 2; break;
    case 3: intg_popup_close(); break;
    case 4: {
        struct intg_find f[INTG_MAXF];
        int nf = intg_findings(f, INTG_MAXF);
        if (arg >= nf) { out[0] = 1; break; }
        static struct intg_text t;
        intg_explain(&shown[f[arg].ch], &f[arg], &t);
        *o++ = f[arg].ch; *o++ = f[arg].type; *o++ = f[arg].grade;
        const char *parts[7] = {t.title, t.what, t.values, t.rating, t.ntodo > 0 ? t.todo[0] : "", t.ntodo > 1 ? t.todo[1] : "", t.ntodo > 2 ? t.todo[2] : ""};
        for (int i = 0; i < 7; i++) { o = (unsigned char *)put_str((char *)o, parts[i]); *o++ = 0; }
        break; }
    case 5: intg_reset(); break;
    case 7: { extern int ui_explain_info(int *, int *, int *, int *); int a, b, c2, d; int ok = ui_explain_info(&a, &b, &c2, &d) && intg_popup_active(); *o++ = (unsigned char)ok; for (int i = 0; i < 4; i++) { int v = i == 0 ? a : i == 1 ? b : i == 2 ? c2 : d; *o++ = (unsigned char)v; *o++ = (unsigned char)(v >> 8); }
        { int lk, lc, ld, ls; unsigned lm, ldur; int lon = tour_lens_info(&lk, &lc, &ld, &ls, &lm, &ldur); *o++ = (unsigned char)lon; *o++ = (unsigned char)(lon ? ls : 255); *o++ = (unsigned char)(lon ? lk : 255); *o++ = (unsigned char)tour_step_index(); *o++ = (unsigned char)tour_steps(); *o++ = (unsigned char)tour_active(); *o++ = (unsigned char)(intg_popup_in_tour()); }
        break; }
    case 6: if (!intg_popup_open_kind(arg & 1, n > 3 ? p[3] : 0)) out[0] = 2; break;
    default: out[0] = 1; break;
    }
    return (int)(o - out);
}

static const char *const cls_n[SC_N] = {"Auto", "3.3 V logic", "5 V logic", "Analog"};
static const char *const tt_n[3] = {"Off", "Short", "Full"};
static const char *const ts_n[3] = {"Slow", "Normal", "Fast"};
int intg_menu_item(int pg, int i, const char **label, char *value, int *state)
{
    char *p = value;
    if (pg == PG_DISP) {
        if (i == 16) { *label = "TOUR TEXT"; put_str(p, tt_n[tour_text]); *state = tour_text ? 1 : 2; return 1; }
        if (i == 17) { *label = "TOUR SPEED"; put_str(p, ts_n[tour_speed]); *state = tour_speed != 1 ? 1 : 0; return 1; }
        return 0;
    }
    switch (i) {
    case 0: *label = "INTEGRITY"; put_str(p, intg_on ? "On" : "Off"); *state = intg_on ? 1 : 2; return 1;
    case 1: case 2: {
        *label = i == 1 ? "CH1" : "CH2";
        const struct intg_chan *c = &shown[i - 1];
        int g = c->valid ? intg_chan_grade(c) : IG_NA;
        put_str(p, !intg_on ? "off" : !c->valid ? "no signal" : g == IG_NA ? "no result" : intg_grade_name(g));
        *state = g == IG_GOOD ? 1 : g == IG_BAD ? 2 : 0; return 1; }
    case 3: { struct intg_find f[INTG_MAXF]; int n = intg_findings(f, INTG_MAXF); *label = "EXPLAIN"; p = put_uint(p, (unsigned)n); put_str(p, n == 1 ? " finding" : " findings"); return 1; }
    case 4: *label = "TOAST"; put_str(p, intg_toast == 0 ? "Off" : intg_toast == 1 ? "Only poor" : "All"); *state = intg_toast ? 1 : 2; return 1;
    case 5: *label = "SIGNAL TYPE"; put_str(p, cls_n[intg_class]); *state = intg_class ? 1 : 0; return 1;
    case 6: *label = "TOUR TEXT"; put_str(p, tt_n[tour_text]); *state = tour_text ? 1 : 2; return 1;
    case 7: *label = "TOUR SPEED"; put_str(p, ts_n[tour_speed]); *state = tour_speed != 1 ? 1 : 0; return 1;
    case 8: *label = "RESET"; put_str(p, "press"); return 1;
    default: return 0;
    }
}
int intg_menu_press(int pg, int i)
{
    if (pg == PG_DISP) { if (i == 16) tour_text = (tour_text + 1) % 3; else if (i == 17) tour_speed = (tour_speed + 1) % 3; settings_save(); return 0; }
    switch (i) {
    case 0: intg_on = !intg_on; if (!intg_on) intg_popup_close(); else intg_reset(); break;
    case 3: if (intg_popup_open(0)) return 1; notice("integrity: nothing to explain yet"); break;
    case 4: intg_toast = (intg_toast + 1) % 3; break;
    case 5: intg_class = (intg_class + 1) % SC_N; intg_reset(); break;
    case 6: tour_text = (tour_text + 1) % 3; break;
    case 7: tour_speed = (tour_speed + 1) % 3; break;
    case 8: intg_reset(); notice("integrity: measuring again"); break;
    default: return 0;
    }
    settings_save();
    return 0;
}
const char *intg_entry_help(int pg, int e)
{
    if (pg == PG_DISP) return e == 16 ? "What the tour shows at each step:|Off, Short (what and rating) or Full (all four blocks)." : e == 17 ? "How long the tour stays on each step:|Slow, Normal (about twice the first version) or Fast." : "";
    switch (e) {
    case 0: return "Measures rise time, overshoot, ringing, noise, jitter ...|of CH1 and CH2 on calm records.";
    case 1: case 2: return "The worst grade of this channel: good, ok or poor.";
    case 3: return "Opens the big explanation of the worst finding.|V0 turn browses, click closes.";
    case 4: return "A card when a channel is poor (or ok):|Off, Only poor, All. At most one per 20 s.";
    case 5: return "Auto picks 3.3 V logic, 5 V logic or analog from the levels.|Sets the limits of the grades.";
    case 6: return "What the tour shows at each step: Off, Short, Full.";
    case 7: return "How long the tour stays on each step.";
    case 8: return "Forgets the averaged edges and measures again.";
    default: return "";
    }
}

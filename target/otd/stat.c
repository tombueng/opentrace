/* Stable measurements: temporal statistics of every measured value, integer arithmetic only.
 *
 * ui_tick() measures the current record about ten times per second; shown directly the values flicker. Every quantity gets a
 * sliding window (default 40 values = about 4 s, menu: off / 2 / 4 / 8 s) and the cards show
 *   - the median when the values agree within the display resolution ("stable": no plus-minus),
 *   - the trimmed mean and the spread ("+-") when they do not, with only as many digits as the spread allows,
 *   - the majority vote of the window for the shape.
 * A signal change (three consecutive values that all differ from the window by more than its spread plus a floor) empties the window.
 * Cost per update: one insertion sort of at most 80 values per quantity. */
#include "otd.h"
#pragma GCC optimize ("O2", "no-tree-loop-distribute-patterns")                                  /* hot code */

static void sort_ll(long long *a, int n)
{
    for (int i = 1; i < n; i++) {
        long long x = a[i];
        int j = i - 1;
        while (j >= 0 && a[j] > x) { a[j + 1] = a[j]; j--; }
        a[j + 1] = x;
    }
}

/* median, trimmed mean (middle 60 %) and spread ((p90 - p10) / 2.56 = one standard deviation for a Gaussian) */
void stat_summary(const long long *v, int n, struct stat_sum *r)
{
    long long t[STAT_MAX];
    if (n <= 0) { r->med = r->mean = r->spread = 0; return; }
    for (int i = 0; i < n; i++) t[i] = v[i];
    sort_ll(t, n);
    r->med = (n & 1) ? t[n / 2] : (t[n / 2 - 1] + t[n / 2]) / 2;
    int a = n / 5, b = n - n / 5;
    long long sum = 0;
    for (int i = a; i < b; i++) sum += t[i];
    r->mean = sum / (b - a);
    r->spread = (t[n - 1 - n / 10] - t[n / 10]) * 100 / 256;
}

void stat_clear(struct stat *s) { s->n = 0; s->miss = 0; s->pushes = 0; }

static long long llabs_(long long v) { return v < 0 ? -v : v; }

/* Add one value (valid = 0: the measurement failed, e.g. no period found). Returns 1 if a signal change was detected. */
int stat_push(struct stat *s, int win, int valid, long long v, long long floor_abs, int floor_permille)
{
    s->miss = (s->miss << 1) | (valid ? 0u : 1u);
    if (s->pushes < 32) s->pushes++;
    if (!valid) {
        if ((s->miss & 0x3FF) == 0x3FF) s->n = 0;                  /* ten failures in a row: the signal is gone */
        return 0;
    }
    if (win > STAT_MAX) win = STAT_MAX;
    if (win < 1) win = 1;
    if (s->n >= win) {
        int drop = s->n - win + 1;
        for (int i = drop; i < s->n; i++) s->v[i - drop] = s->v[i];
        s->n -= drop;
    }
    s->v[s->n++] = v;
    if (s->n >= 8 && win >= 8) {
        int no = s->n - 3;
        struct stat_sum o;
        stat_summary(s->v, no, &o);
        long long tol = 3 * o.spread + floor_abs + llabs_(o.med) / 1000 * floor_permille;
        if (llabs_(s->v[no] - o.med) > tol && llabs_(s->v[no + 1] - o.med) > tol && llabs_(s->v[no + 2] - o.med) > tol) {
            for (int i = 0; i < 3; i++) s->v[i] = s->v[no + i];
            s->n = 3;
            return 1;
        }
    }
    return 0;
}

/* spread / median in ppm without 64 bit overflow (times in ps reach 8e14; x 10^6 wraps above 1.8e13) */
static unsigned long long rel_ppm(unsigned long long spread, unsigned long long med)
{
    if (!med) return 0;
    if (spread > 18000000000000ULL) return spread / (med / 1000000ULL + 1) ;
    return spread * 1000000ULL / med;
}


/* The calm gate (docs/ui/stable_display.md): the screen shows a value only after it stood still for STABLE_MS with agreeing records,
 * keeps it while the signal stays inside a dead band (2 %, at least one digit step) and replaces it only after the new value was
 * stable as long. A value that never settles stays a placeholder ("measuring"). The link and AUTO logic read the plain statistics
 * (meas_get / xmeas_get); the screen reads meas_calm / xmeas_calm. Time: calm_now() (host: OTD_CALM_SCALE speeds it up). */
#define CALM_N 40                              /* records in the robust-median window */
static unsigned stable_ms = 3000, calm_scale = 1;
static int calm_init, stat_static;
static void calm_cfg(void)
{
    if (calm_init) return;
    calm_init = 1;
    const char *e = os_getenv("OTD_STABLE_MS");
    if (e && parse_uint(e) >= 1) stable_ms = parse_uint(e);
#ifdef HOST
    e = os_getenv("OTD_CALM_SCALE");
    if (e && parse_uint(e) >= 1 && parse_uint(e) <= 100) calm_scale = parse_uint(e);
#endif
}
unsigned calm_now(void) { calm_cfg(); return os_now_ms() * calm_scale; }
unsigned calm_stable_ms(void) { calm_cfg(); return stable_ms; }
void meas_set_static(int on) { stat_static = on; }

struct cq { long long sv, cv; unsigned ct, nz; unsigned short cn; unsigned char have, sok, cvalid, cok; };

static long long ll_abs(long long v) { return v < 0 ? -v : v; }

/* robust median of the last CALM_N values: values further than 3 median absolute deviations (floor: two units) from the median are
 * dropped, the result is the median of the rest. *sig = spread of the window (1.4826 x MAD). For positive quantities (frequency, times)
 * a spread above a quarter of the value is restless: *agree = 0 */
static long long robust_med(const long long *v, int n, long long floor, int positive, int *agree, long long *sig)
{
    long long t[CALM_N], d[CALM_N], k[CALM_N];
    if (n > CALM_N) { v += n - CALM_N; n = CALM_N; }
    if (n <= 0) { *agree = 0; *sig = 0; return 0; }
    for (int i = 0; i < n; i++) t[i] = v[i];
    sort_ll(t, n);
    long long med = (n & 1) ? t[n / 2] : (t[n / 2 - 1] + t[n / 2]) / 2;
    for (int i = 0; i < n; i++) d[i] = ll_abs(v[i] - med);
    sort_ll(d, n);
    long long mad = (n & 1) ? d[n / 2] : (d[n / 2 - 1] + d[n / 2]) / 2;
    long long lim = mad * 3 * 1483 / 1000;
    if (lim < 2 * floor) lim = 2 * floor;
    int m = 0;
    for (int i = 0; i < n; i++) if (ll_abs(t[i] - med) <= lim) k[m++] = t[i];
    long long r = (m & 1) ? k[m / 2] : (k[m / 2 - 1] + k[m / 2]) / 2;
    *sig = mad * 1483 / 1000;
    *agree = !positive || *sig * 4 <= ll_abs(r) || *sig <= floor ? 1 : 0;
    return r;
}

/* One value per record. ok: usable value (else its absence, "no period", is the fact); v: robust median; dead: dead band; agree: records agree;
 * nrec: records in the window. Returns 1 when the value is accepted now (the caller copies the statistics into the shown copy). */
static int cq_gate(struct cq *q, int ok, long long v, long long dead, int agree, int nrec, unsigned now)
{
    if (stat_static) { q->have = 1; q->sok = (unsigned char)ok; q->sv = v; q->cvalid = 0; q->nz = 0; return 1; }     /* a static record is measured once: no acceptance phase */
    if (!agree || nrec < 8) {
        q->cvalid = 0;
        if (q->have && nrec >= 8) {                                  /* shown value whose signal stays wild: back to the placeholder after three phases */
            if (!q->nz) q->nz = now | 1u;
            else if (now - q->nz >= 3 * stable_ms) { q->have = 0; q->nz = 0; }
        }
        return 0;
    }
    q->nz = 0;
    if (q->have && ok == q->sok && ll_abs(v - q->sv) <= dead) { q->cvalid = 0; return 0; }          /* inside the dead band */
    if (q->cvalid && ok == q->cok && ll_abs(v - q->cv) <= dead) { if (q->cn < 65535) q->cn++; }
    else { q->cvalid = 1; q->cok = (unsigned char)ok; q->cv = v; q->ct = now; q->cn = 1; }
    if (now - q->ct >= stable_ms && q->cn >= 8) { q->have = 1; q->sok = (unsigned char)ok; q->sv = v; q->cvalid = 0; return 1; }
    return 0;
}
static long long dead_of(long long v, long long unit, long long sig) { long long d = ll_abs(v) / 50; if (d < unit) d = unit; return d < sig / 2 ? sig / 2 : d; }    /* 2 %, one unit, half the spread */

/* per channel */
struct chst {
    struct stat f, pp, rms;
    unsigned char shp[STAT_MAX];
    int ns;
    unsigned jumps;
    struct mres r;
    struct cq qf, qpp, qrms, qshp;
};
static struct chst cs[3];                 /* CH1, CH2, M */
static struct mres cal_r[3];              /* what the screen shows */
static int win = 40;

static struct stat xs[3][NMEAS];
static struct xres xr[3][NMEAS], cal_x[3][NMEAS];
static struct cq xq[3][NMEAS];
static unsigned xseen[3];

void xmeas_reset(void)
{
    for (int c = 0; c < 3; c++)
        for (int m = 0; m < NMEAS; m++) {
            stat_clear(&xs[c][m]);
            for (unsigned i = 0; i < sizeof xr[c][m]; i++) { ((unsigned char *)&xr[c][m])[i] = 0; ((unsigned char *)&cal_x[c][m])[i] = 0; }
            for (unsigned i = 0; i < sizeof xq[c][m]; i++) ((unsigned char *)&xq[c][m])[i] = 0;
        }
}

void meas_reset(void)
{
    xmeas_reset();
    for (int c = 0; c < 3; c++) {
        unsigned j = cs[c].jumps;
        for (unsigned i = 0; i < sizeof cs[c]; i++) ((unsigned char *)&cs[c])[i] = 0;
        for (unsigned i = 0; i < sizeof cal_r[c]; i++) ((unsigned char *)&cal_r[c])[i] = 0;
        cs[c].jumps = j;
    }
}

void meas_set_window(int w) { win = w < 1 ? 1 : w > STAT_MAX ? STAT_MAX : w; }

static unsigned ndigits(unsigned long long v)
{
    unsigned n = 1;
    while (v >= 10) { v /= 10; n++; }
    return n;
}

static unsigned pow10u(unsigned e) { unsigned v = 1; while (e--) v *= 10; return v; }

/* digits that the relative spread allows: 1e6 / ppm has as many digits as the value has significant ones */
int meas_sig_digits(unsigned ppm)
{
    if (!ppm) return 5;
    int d = (int)ndigits(1000000u / ppm);
    return d < 2 ? 2 : d > 5 ? 5 : d;
}

static unsigned clamp_u(long long v) { return v < 0 ? 0 : v > 4000000000LL ? 4000000000u : (unsigned)v; }


static void calm_mres(int c, long long uvc)
{
    struct chst *s = &cs[c];
    const struct mres *r = &s->r;
    struct mres *k = &cal_r[c];
    unsigned now = calm_now();
    int nrec = r->n, ag;
    long long v;
    {                                                                /* frequency: usable value, or "no period"; a wild one is no fact */
        int ok = r->f_ok;
        ag = 1; v = 0;
        long long sg = 0;
        if (ok) v = robust_med(s->f.v, s->f.n, 0, 1, &ag, &sg);
        else if (r->f_ppm > 250000) ag = 0;
        if (cq_gate(&s->qf, ok, v, ok ? dead_of(v, 1, sg) : 0, ag, nrec, now)) { k->f_ok = r->f_ok; k->f_unst = r->f_unst; k->f_mhz = ok && !r->f_unst ? (unsigned long long)v : r->f_mhz; k->f_ppm = r->f_ppm; }
        if (!s->qf.have) { k->f_ok = k->f_unst = 0; k->f_mhz = 0; k->f_ppm = 0; }
    }
    long long sg;
    v = robust_med(s->pp.v, s->pp.n, uvc, 0, &ag, &sg);
    if (cq_gate(&s->qpp, 1, v, dead_of(v, uvc, sg), ag, nrec, now)) { k->pp_unst = r->pp_unst; k->pp_uv = r->pp_unst ? r->pp_uv : clamp_u(v); k->pp_sd_uv = r->pp_sd_uv; }
    if (!s->qpp.have) { k->pp_unst = 0; k->pp_uv = k->pp_sd_uv = 0; }
    v = robust_med(s->rms.v, s->rms.n, uvc, 0, &ag, &sg);
    if (cq_gate(&s->qrms, 1, v, dead_of(v, uvc, sg), ag, nrec, now)) k->rms_uv = clamp_u(v);
    if (!s->qrms.have) k->rms_uv = 0;
    if (cq_gate(&s->qshp, 1, r->shape, 0, r->shape_pct >= 60 ? 100 : 0, nrec, now)) { k->shape = r->shape; k->shape_pct = r->shape_pct; }
    if (!s->qshp.have) { k->shape = 0; k->shape_pct = 0; }
    k->have = (unsigned)(s->qf.have | s->qpp.have << 1 | s->qrms.have << 2 | s->qshp.have << 3);
    k->n = k->have ? r->n : 0;
    k->jumps = r->jumps;
}

static void calm_xres(int c, int m, const struct xres *r, const struct stat *s, long long floor_abs, int stats)
{
    struct cq *q = &xq[c][m];
    struct xres *k = &cal_x[c][m];
    int time = m == M_PERIOD || m == M_PWPOS || m == M_PWNEG || m == M_RISE || m == M_FALL, pm = m == M_DUTY || m == M_OVER;
    long long unit = time ? floor_abs : pm ? 10 : floor_abs / 2;     /* one sample period / one 0.1 % / one ADC count */
    int ok = stats && r->ok, ag = 1, positive = time;       /* a period / width counts as fact only if its spread is under a quarter of itself; amplitude spread is noise, shown as plus-minus */
    long long v = 0, sg = 0;
    if (ok) v = robust_med(s->v, s->n, unit, positive, &ag, &sg);
    else if (stats && r->ppm > 250000) ag = 0;
    if (cq_gate(q, ok, v, ok ? dead_of(v, unit, sg) : 0, ag, cs[c].r.n, calm_now())) { *k = *r; if (ok && !r->unst) k->v = v; k->have = 1; }
    if (!q->have) { k->n = 0; k->ok = k->unst = k->unres = 0; k->v = 0; k->sd = 0; k->ppm = 0; k->have = 0; }
}

void meas_update(int c, const struct meas *m)
{
    struct chst *s = &cs[c];
    int j = 0;
    j |= stat_push(&s->f, win, m->f_mhz != 0, (long long)m->f_mhz, 0, 50);                       /* floor 5 % */
    long long uvc = vert_uv(c);                                   /* uV per count (vert.c) */
    j |= stat_push(&s->pp, win, 1, (long long)m->pp_counts * uvc, 2 * uvc, 50);
    j |= stat_push(&s->rms, win, 1, (long long)m->rms_x100 * uvc / 100, 2 * uvc, 50);
    if (s->ns >= win) {
        int drop = s->ns - win + 1;
        for (int i = drop; i < s->ns; i++) s->shp[i - drop] = s->shp[i];
        s->ns -= drop;
    }
    s->shp[s->ns++] = (unsigned char)m->shape;
    if (j) {                                                      /* signal changed: each window keeps only the newest three values */
        s->jumps++;
        for (int i = 0; i < 3; i++) s->shp[i] = s->shp[s->ns - 3 + i];
        s->ns = 3;
        struct stat *all[3] = {&s->f, &s->pp, &s->rms};
        for (int k = 0; k < 3; k++) {
            struct stat *t = all[k];
            if (t->n > 3) { for (int i = 0; i < 3; i++) t->v[i] = t->v[t->n - 3 + i]; t->n = 3; }
        }
    }

    struct mres *r = &s->r;
    struct stat_sum a;
    r->n = s->pp.n;
    r->jumps = s->jumps;
    /* frequency */
    int ok = 0, nvalid = 0;
    for (unsigned i = 0, e = s->f.pushes; i < e; i++) if (!((s->f.miss >> i) & 1)) nvalid++;
    r->f_ok = r->f_unst = 0; r->f_mhz = 0; r->f_ppm = 0;
    if (s->f.n >= 1 && nvalid * 10 >= (int)s->f.pushes * 4) {
        stat_summary(s->f.v, s->f.n, &a);
        unsigned long long ppm = a.med > 0 && a.spread > 0 ? rel_ppm((unsigned long long)a.spread, (unsigned long long)a.med) : 0;
        if (s->f.n < 8) ppm = 0;                                  /* too few values to tell */
        r->f_ppm = ppm > 1000000 ? 1000000 : (unsigned)ppm;
        if (r->f_ppm <= 250000) {                                 /* wilder than 25 %: no usable frequency */
            ok = 1;
            r->f_unst = r->f_ppm > 1000;                          /* more than 0.1 %: noticeable */
            r->f_mhz = (unsigned long long)(r->f_unst ? a.mean : a.med);
        }
    }
    r->f_ok = ok && r->f_mhz != 0;
    /* peak-to-peak and rms in microvolts (clamped to 4e9 = 4 kV) */
    stat_summary(s->pp.v, s->pp.n, &a);
    r->pp_sd_uv = s->pp.n < 8 ? 0 : clamp_u(a.spread);
    r->pp_unst = s->pp.n >= 8 && a.spread > uvc / 2;              /* more than half an ADC count */
    r->pp_uv = clamp_u(r->pp_unst ? a.mean : a.med);
    stat_summary(s->rms.v, s->rms.n, &a);
    r->rms_uv = clamp_u(a.med);
    /* shape: majority vote */
    int cnt[3] = {0, 0, 0};
    for (int i = 0; i < s->ns; i++) if (s->shp[i] < 3) cnt[s->shp[i]]++;
    int best = 0;
    for (int k = 1; k < 3; k++) if (cnt[k] > cnt[best]) best = k;
    r->shape = best;
    r->shape_pct = s->ns ? cnt[best] * 100 / s->ns : 0;
    r->have = 15;
    calm_mres(c, uvc);
}

const struct mres *meas_get(int c) { return &cs[c < 0 || c > 2 ? 0 : c].r; }
const struct mres *meas_calm(int c) { return &cal_r[c < 0 || c > 2 ? 0 : c]; }

/* The extra measurements: same window, jump rule and "+-" rule as the cards above.
 *   time (PERIOD, PULSE +/-, RISE, FALL): floor of a jump = one sample period + 5 %; "+-" when the spread is above 0.1 % (like the frequency);
 *     PERIOD and pulse widths are unusable when the spread is above 25 %; an edge (RISE, FALL) shorter than three sample periods is
 *     "unresolved" (the number is only an upper bound)
 *   uV: floor 2 counts + 5 %, "+-" when the spread is above half a count (like pk-pk)
 *   permille (DUTY, OVERSHOOT): floor 2 % points + 5 %, "+-" when the spread is above 0.5 % points */
void xmeas_update(int c, const struct xraw *raw, unsigned period_ns)
{
    long long ts_ps = (long long)period_ns * 1000, uvc = vert_uv(c);
    int jumped = cs[c].jumps != xseen[c];
    xseen[c] = cs[c].jumps;
    for (int m = M_PERIOD; m < NMEAS; m++) {
        struct stat *s = &xs[c][m];
        int time = m == M_PERIOD || m == M_PWPOS || m == M_PWNEG || m == M_RISE || m == M_FALL;
        int pm = m == M_DUTY || m == M_OVER;
        long long floor_abs = time ? ts_ps : pm ? 20 : 2 * uvc;
        stat_push(s, win, (raw->valid >> m) & 1, raw->v[m], floor_abs, 50);
        if (jumped && s->n > 3) { for (int i = 0; i < 3; i++) s->v[i] = s->v[s->n - 3 + i]; s->n = 3; }
        struct xres *r = &xr[c][m];
        struct stat_sum a;
        int nvalid = 0;
        r->n = s->n; r->ok = r->unst = r->unres = 0; r->v = 0; r->sd = 0; r->ppm = 0; r->have = 1;
        for (unsigned i = 0, e = s->pushes; i < e; i++) if (!((s->miss >> i) & 1)) nvalid++;
        if (s->n < 1 || nvalid * 10 < (int)s->pushes * 4) { calm_xres(c, m, r, s, floor_abs, 0); continue; }
        stat_summary(s->v, s->n, &a);
        r->sd = s->n < 8 ? 0 : (unsigned)(a.spread > 4000000000LL ? 4000000000LL : a.spread);
        if (time) {
            unsigned long long ppm = a.med > 0 && a.spread > 0 && s->n >= 8 ? rel_ppm((unsigned long long)a.spread, (unsigned long long)a.med) : 0;
            r->ppm = ppm > 1000000 ? 1000000 : (unsigned)ppm;
            r->unst = r->ppm > 1000;
            r->ok = !((m == M_PERIOD || m == M_PWPOS || m == M_PWNEG) && r->ppm > 250000);
        } else {
            r->unst = s->n >= 8 && a.spread > (pm ? 5 : uvc / 2);
            r->ok = 1;
        }
        r->v = r->unst ? a.mean : a.med;
        if (m == M_RISE || m == M_FALL) r->unres = r->v < 3 * ts_ps;
        calm_xres(c, m, r, s, floor_abs, 1);
    }
}

const struct xres *xmeas_get(int c, int m) { return &xr[c < 0 || c > 2 ? 0 : c][m >= M_PERIOD && m < NMEAS ? m : M_PERIOD]; }
const struct xres *xmeas_calm(int c, int m) { return &cal_x[c < 0 || c > 2 ? 0 : c][m >= M_PERIOD && m < NMEAS ? m : M_PERIOD]; }

/* number formatting */

/* frequency with `sig` significant digits (5 = stable, fewer when the values spread) */
const char *meas_fmt_freq(char *val, unsigned long long mhz, int sig)
{
    const char *unit = "Hz";
    unsigned long long scaled;                                    /* value in unit x 1000 */
    if (!mhz) { val[0] = '-'; val[1] = 0; return "Hz"; }
    if (mhz >= 1000000000ULL) { scaled = mhz / 1000000; unit = "MHz"; }
    else if (mhz >= 1000000ULL) { scaled = mhz / 1000; unit = "kHz"; }
    else scaled = mhz;
    int dec = sig - (int)ndigits(scaled / 1000);
    if (dec < 0) dec = 0;
    if (dec > 3) dec = 3;
    unsigned step = pow10u((unsigned)(3 - dec));
    unsigned long long r = (scaled + step / 2) / step;
    char *p = put_fixed(val, r, dec);
    *p = 0;
    return unit;
}

/* microvolts rounded to step (a power of ten, in uV), written as V (>= 1 V), mV (>= 1 mV) or uV; the number of decimals follows the step */
const char *meas_fmt_uv(char *val, unsigned long long uv, unsigned step)
{
    if (step < 1) step = 1;
    uv = (uv + step / 2) / step * step;
    int k = 0;
    for (unsigned t = step; t >= 10; t /= 10) k++;
    char *p;
    if (uv >= 1000000ULL) {
        int dec = 6 - k < 0 ? 0 : 6 - k > 3 ? 3 : 6 - k;
        unsigned long long d = 1;
        for (int i = 0; i < 6 - dec; i++) d *= 10;
        p = put_fixed(val, uv / d, dec);
        *p = 0;
        return "V";
    }
    if (uv >= 1000) {
        int dec = 3 - k < 0 ? 0 : 3 - k > 3 ? 3 : 3 - k;
        unsigned long long d = 1;
        for (int i = 0; i < 3 - dec; i++) d *= 10;
        p = put_fixed(val, uv / d, dec);
        *p = 0;
        return "mV";
    }
    p = put_uint(val, (unsigned)uv);
    *p = 0;
    return "µV";
}

/* rounding step of a voltage: three significant digits, never finer than a tenth of an ADC count (cnt_uv, 0 = no limit):
 * 480000 uV at 40000 uV per count -> 1000 (480 mV), 1.2 V -> 10000 (1.20 V), 1.6 mV at 800 uV per count -> 10 (1.60 mV) */
unsigned meas_step_uv(unsigned long long uv, unsigned cnt_uv)
{
    unsigned nd = ndigits(uv), s3 = pow10u(nd > 3 ? nd - 3 : 0), sc = 1;
    if (cnt_uv >= 10) { unsigned c = ndigits(cnt_uv); sc = pow10u(c - 2); }
    unsigned st = s3 > sc ? s3 : sc;
    return st > 1000000000u ? 1000000000u : st;
}

const char *meas_fmt_signed_uv(char *val, long long uv, unsigned step)
{
    char *p = val;
    if (uv < 0) { *p++ = '-'; uv = -uv; }
    return meas_fmt_uv(p, (unsigned long long)uv, step);
}

/* "+1.00 V", "-20.0 mV", "+0.00 V": sign, three significant digits (not finer than a tenth of a count), unit; zero uses the unit of the scale */
char *meas_put_signed_uv(char *p, long long uv, unsigned cnt_uv)
{
    char t[24];
    *p++ = uv < 0 ? '-' : '+';
    if (!uv) return put_str(p, cnt_uv >= 20000 ? "0.00 V" : "0.0 mV");
    unsigned long long a = (unsigned long long)(uv < 0 ? -uv : uv);
    const char *u = meas_fmt_uv(t, a, meas_step_uv(a, cnt_uv));
    p = put_str(p, t); *p++ = ' ';
    return put_str(p, u);
}

int meas_is_volt(int m) { return m == M_PKPK || m == M_MEAN || m == M_RMS || m == M_MIN || m == M_MAX; }
long long uv_to_mv(long long uv) { return uv < 0 ? -((-uv + 500) / 1000) : (uv + 500) / 1000; }

/* rounding step for the plus-minus value: two significant digits when the leading digit is 1 or 2, else one */
unsigned meas_pm_step(unsigned sd_uv)
{
    if (sd_uv < 1) sd_uv = 1;
    unsigned nd = ndigits(sd_uv), lead = sd_uv / pow10u(nd - 1);
    unsigned e = lead <= 2 ? nd - 2 : nd - 1;
    if (nd < 2) e = 0;
    return pow10u(e > 6 ? 6 : e);
}

char *meas_fmt_pm_freq(char *p, unsigned ppm)
{
    if (ppm >= 100000) return put_uint(p, (ppm + 5000) / 10000);                 /* >= 10 %: integer */
    if (ppm >= 1000) return put_fixed(p, (ppm + 500) / 1000, 1);                  /* 0.1 % .. 10 %: one decimal */
    return put_fixed(p, (ppm + 50) / 100, 2);                                     /* below 0.1 %: hundredths */
}

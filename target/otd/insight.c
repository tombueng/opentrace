/* Insight engine: what is in this signal, as a list of features (docs/insight_overlay.md).
 *
 * Runs once per measured record (ui_tick, at most ten times per second) on the shown record (proc_samples). Values that exist as stable
 * measurements (frequency, period, pk-pk, rise / fall, overshoot, duty, pulse widths, mean) come from stat.c / measure.c with their spread;
 * the rest is computed in one pass over the visible 3200 samples: percentile levels and plateaus (256-bin histogram), noise (median of the
 * sample-to-sample difference), edge list with sub-sample crossings (hysteresis around the middle), period / pulse / burst / glitch structure,
 * and the place of every feature (x in 1/16 sample, y in counts) for overlay.c. Integer only, static memory, no libc.
 * Cost is reported via insight_cost_us (link command 0x6e). */
#include "otd.h"
#include "insight.h"
#pragma GCC optimize ("O2", "no-tree-loop-distribute-patterns")                                  /* hot code */

void *memset(void *d, int c, unsigned long n);

#define A0 (CENTER - 1600)                       /* visible window of the full view */
#define A1 (CENTER + 1600)
#define MAXE 200

static struct ins_set cur;                       /* analysis of the latest record (raw) */
static struct ins_set sh;                        /* what the screen may show: the calm set (docs/ui/stable_display.md) */
static unsigned sh_gen;                          /* changes whenever the calm set changed: overlay.c re-plans */
unsigned insight_gen(void) { return sh_gen; }
static unsigned cost_us, cost_max_us, cost_avg_us;
static unsigned seq;

struct edge { int pos; int dir; };               /* pos in 1/16 sample, dir +1 rising, -1 falling */
static struct edge ed[MAXE];
static int ned;

struct slot { long long ref; unsigned t_change; unsigned char used, miss; };
static struct slot slots[IK_NKIND][2];

static const char *const names[IK_NKIND] = {"period", "frequency", "pk-pk", "high level", "low level", "rise time", "fall time", "overshoot", "duty",
                                            "high pulse", "low pulse", "burst", "glitch", "block start", "block end", "dc level", "noise", "clipping"};
const char *insight_name(int kind) { return kind >= 0 && kind < IK_NKIND ? names[kind] : ""; }

static long long ll_abs(long long v) { return v < 0 ? -v : v; }
static int i_abs(int v) { return v < 0 ? -v : v; }

static void calm_clear(void);
void insight_reset(void)
{
    for (int k = 0; k < IK_NKIND; k++) for (int c = 0; c < 2; c++) slots[k][c].used = 0;
    cur.n = 0;
    calm_clear();
}

const struct ins_set *insight_get(void) { return &sh; }
unsigned insight_cost_us(void) { return cost_us; }
unsigned insight_cost_max_us(void) { return cost_max_us; }
unsigned insight_cost_avg_us(void) { return cost_avg_us; }

const struct ins_feat *insight_find(int kind, int ch)
{
    for (int i = 0; i < sh.n; i++) if (sh.f[i].kind == kind && sh.f[i].ch == ch) return &sh.f[i];
    return 0;
}

static int conf_from(int n, int unst, int unres)
{
    int c = n >= 24 ? 95 : n >= 16 ? 90 : n >= 8 ? 75 : n >= 3 ? 55 : 35;
    if (unst) c -= 30;
    if (unres) c -= 25;
    return c < 5 ? 5 : c;
}

static struct ins_feat *add(int kind, int ch, int conf, int flags, long long v, unsigned unc, int x0, int x1, int y, int y2)
{
    if (cur.n >= INS_MAX) return 0;
    struct ins_feat *f = &cur.f[cur.n++];
    f->kind = (unsigned char)kind; f->ch = (unsigned char)ch; f->conf = (unsigned char)(conf > 100 ? 100 : conf < 0 ? 0 : conf); f->flags = (unsigned char)flags;
    f->value = v; f->unc = unc; f->x0 = x0; f->x1 = x1; f->y = (short)y; f->y2 = (short)y2; f->stable_ms = 0; f->aux = 0;
    return f;
}

static void sort_int(int *a, int n)
{
    for (int i = 1; i < n; i++) { int x = a[i], j = i - 1; while (j >= 0 && a[j] > x) { a[j + 1] = a[j]; j--; } a[j + 1] = x; }
}

static int median_int(int *a, int n)
{
    if (n <= 0) return 0;
    sort_int(a, n);
    return a[n / 2];
}

static unsigned long long ps_per_sample(unsigned period_ns) { return (unsigned long long)period_ns * 1000ULL; }   /* one sample in ps */
static long long x16_to_ps(int x16, unsigned period_ns) { return (long long)x16 * (long long)period_ns * 1000LL / INS_FX; }

/* crossing of the level `lvl` between sample j-1 and j (s[j-1] < lvl <= s[j] rising, or the mirror), position in 1/16 sample */
static int cross16(const signed char *s, int j, int lvl)
{
    int a = s[j - 1], b = s[j];
    if (a == b) return j * INS_FX;
    int t = ((lvl - a) * INS_FX) / (b - a);
    if (t < 0) t = 0;
    if (t > INS_FX) t = INS_FX;
    return (j - 1) * INS_FX + t;
}

static void scan_edges(const signed char *s, int mid, int hyst)
{
    ned = 0;
    int hi_t = mid + hyst, lo_t = mid - hyst;
    int state = s[A0] >= mid ? 1 : -1;
    int last = A0;
    for (int i = A0 + 1; i < A1 && ned < MAXE; i++) {
        int v = s[i];
        if (state < 0 && v >= hi_t) {
            int j = i;
            while (j > last + 1 && s[j - 1] >= mid) j--;
            ed[ned].pos = cross16(s, j, mid); ed[ned].dir = 1; ned++;
            state = 1; last = i;
        } else if (state > 0 && v <= lo_t) {
            int j = i;
            while (j > last + 1 && s[j - 1] <= mid) j--;
            ed[ned].pos = cross16(s, j, mid); ed[ned].dir = -1; ned++;
            state = -1; last = i;
        }
    }
}

static long long isqrt_ll(long long v)
{
    long long r = 0, b = 1LL << 40;
    while (b > v) b >>= 2;
    while (b) { if (v >= r + b) { v -= r + b; r = (r >> 1) + b; } else r >>= 1; b >>= 2; }
    return r;
}

static int mode_bin(const unsigned *h, int lo, int hi)                     /* strongest bin (three bins wide) of lo..hi */
{
    unsigned best = 0; int bi = lo;
    if (lo < 0) lo = 0;
    if (hi > 255) hi = 255;
    for (int i = lo; i <= hi; i++) {
        unsigned s3 = (i > 0 ? h[i - 1] : 0) + h[i] + (i < 255 ? h[i + 1] : 0);
        if (s3 > best) { best = s3; bi = i; }
    }
    return bi;
}

/* Measurements the features are built from: what the calm gate accepted, else the plain statistics. The features go through
 * their own calm gate (calm_set below), so an unaccepted value cannot reach the screen. */
static const struct xres *xq(int c, int m) { const struct xres *k = xmeas_calm(c, m); return k->have ? k : xmeas_get(c, m); }
static const struct mres *mq(int c)
{
    static struct mres r[2];
    const struct mres *w = meas_get(c), *k = meas_calm(c);
    struct mres *o = &r[c & 1];
    *o = *w;
    if (k->have & 1) { o->f_ok = k->f_ok; o->f_unst = k->f_unst; o->f_mhz = k->f_mhz; o->f_ppm = k->f_ppm; }
    if (k->have & 2) { o->pp_unst = k->pp_unst; o->pp_uv = k->pp_uv; o->pp_sd_uv = k->pp_sd_uv; }
    if (k->have & 4) o->rms_uv = k->rms_uv;
    if (k->have & 8) { o->shape = k->shape; o->shape_pct = k->shape_pct; }
    return o;
}

static void analyze_channel(int c, const signed char *s, unsigned period_ns, int mid_idx_unused)
{
    (void)mid_idx_unused;
    struct ins_chan *ch = &cur.ch[c];
    static unsigned hist[256], dh[256];
    for (int i = 0; i < 256; i++) { hist[i] = 0; dh[i] = 0; }
    long long sum = 0;
    int n = A1 - A0;
    for (int i = A0; i < A1; i++) {
        hist[s[i] + 128]++; sum += s[i];
        if (i > A0) { int d = s[i + 1] - 2 * s[i] + s[i - 1]; d = d < 0 ? -d : d; dh[d > 255 ? 255 : d]++; }       /* second difference: slope drops out */
    }
    ch->mean = (int)(sum >= 0 ? (sum + n / 2) / n : -((-sum + n / 2) / n));
    unsigned lim = (unsigned)n / 200, acc = 0;
    int lo = 0, hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { hi = i; break; } }
    lo -= 128; hi -= 128;
    ch->lo = lo; ch->hi = hi; ch->pp = hi - lo; ch->mid = (lo + hi) / 2;
    ch->lvl_lo = lo; ch->lvl_hi = hi;
    unsigned rail = hist[0] + hist[1] + hist[2] + hist[253] + hist[254] + hist[255];
    ch->clipped = rail * 100u > (unsigned)n;                       /* more than 1 % of the samples at the rails */
    unsigned half = (unsigned)(n - 2) / 2, a2 = 0;
    int med = 0;
    for (int i = 0; i < 256; i++) { a2 += dh[i]; if (a2 > half) { med = i; break; } }
    ch->noise_x10 = med * 605 / 100;                               /* analog: sigma = median |second difference| / 1.652 (replaced below for flat / digital) */
    ch->flat = ch->pp < 6 || ch->pp * 10 < ch->noise_x10 * 8;       /* no swing, or a swing that is only the noise */
    if (ch->flat) {                                                /* flat: the plain standard deviation of the samples */
        long long q = 0;
        for (int i = 0; i < 256; i++) { long long d = (i - 128 - ch->mean) * 100; q += (long long)hist[i] * d * d; }
        ch->noise_x10 = isqrt_ll(q / n) / 10;
    }
    ch->valid = 1;
    ch->nedges = 0;
    const struct mres *r = mq(c);
    ch->shape = r->shape;
    const int uvc = (int)ch->uvc;
    if (ch->clipped) add(IK_CLIP, c, 90, INF_CLIPPED, (long long)(rail * 1000u / (unsigned)n), 0, (int)(A0 + 50) * INS_FX, (A1 - 50) * INS_FX, hi, lo);
    if (ch->flat) {
        long long dc = (long long)(ch->mean - ch->pos) * uvc;
        add(IK_DC, c, 80, 0, dc, (unsigned)(uvc / 2 + 1), A0 * INS_FX, A1 * INS_FX, ch->mean, ch->mean);
        if (ch->noise_x10 >= 10) {
            struct ins_feat *f = add(IK_NOISE, c, 70, 0, (long long)ch->noise_x10 * uvc / 10, (unsigned)uvc, A0 * INS_FX, A1 * INS_FX, ch->mean, ch->mean);
            if (f) f->aux = (unsigned)ch->noise_x10;
        }
        return;
    }
    /* plateaus: a two-peak distribution is a digital signal, its levels are the plateaus; else the percentile peaks */
    int mid = ch->mid, w = ch->pp / 10 > 2 ? ch->pp / 10 : 2;
    int bh = mode_bin(hist, mid + 128, hi + 129), bl = mode_bin(hist, lo + 127, mid + 128);
    unsigned nh = 0, nl = 0; long long sh_sum = 0, sl_sum = 0;
    for (int i = bh - w; i <= bh + w; i++) if (i >= 0 && i < 256) { nh += hist[i]; sh_sum += (long long)hist[i] * (i - 128); }
    for (int i = bl - w; i <= bl + w; i++) if (i >= 0 && i < 256) { nl += hist[i]; sl_sum += (long long)hist[i] * (i - 128); }
    ch->digital = nh * 100u >= (unsigned)n * 20u && nl * 100u >= (unsigned)n * 20u && (nh + nl) * 100u >= (unsigned)n * 60u;
    if (ch->digital && nh && nl) {
        ch->lvl_hi = (int)(sh_sum >= 0 ? (sh_sum + nh / 2) / nh : -((-sh_sum + nh / 2) / nh));
        ch->lvl_lo = (int)(sl_sum >= 0 ? (sl_sum + nl / 2) / nl : -((-sl_sum + nl / 2) / nl));
        ch->mid = (ch->lvl_hi + ch->lvl_lo) / 2;
    }
    if (ch->digital && nh && nl) {                                 /* digital: the spread around the two plateaus (two counts each side at most) */
        long long q = 0; unsigned m = 0;
        for (int i = bh - 2; i <= bh + 2; i++) if (i >= 0 && i < 256) { long long d = (long long)(i - 128 - ch->lvl_hi) * 100; q += (long long)hist[i] * d * d; m += hist[i]; }
        for (int i = bl - 2; i <= bl + 2; i++) if (i >= 0 && i < 256) { long long d = (long long)(i - 128 - ch->lvl_lo) * 100; q += (long long)hist[i] * d * d; m += hist[i]; }
        ch->noise_x10 = m ? (int)(isqrt_ll(q / m) / 10) : 0;
    }
    int pp = ch->lvl_hi - ch->lvl_lo;
    if (pp < 4) pp = ch->pp;
    int noisy = ch->noise_x10 * 8 >= pp * 10;                      /* sigma of the noise above 1/8 of the swing */
    int base = noisy ? 55 : 80;
    unsigned lunc = (unsigned)(uvc / 2 + ch->noise_x10 * uvc / 40);
    add(IK_HIGH, c, base, ch->digital ? 0 : INF_ESTIMATE, (long long)(ch->lvl_hi - ch->pos) * uvc, lunc, A0 * INS_FX, A1 * INS_FX, ch->lvl_hi, ch->lvl_hi);
    add(IK_LOW, c, base, ch->digital ? 0 : INF_ESTIMATE, (long long)(ch->lvl_lo - ch->pos) * uvc, lunc, A0 * INS_FX, A1 * INS_FX, ch->lvl_lo, ch->lvl_lo);
    /* pk-pk: the stable value of stat.c, placed near the middle of the window */
    {
        int fl = r->pp_unst ? INF_UNSTABLE : 0;
        add(IK_PKPK, c, conf_from(r->n, r->pp_unst, 0), fl, (long long)r->pp_uv, r->pp_sd_uv + (unsigned)uvc / 2, CENTER * INS_FX, CENTER * INS_FX, ch->lvl_hi, ch->lvl_lo);
    }
    if (ch->noise_x10 >= 10 && !noisy) { struct ins_feat *f = add(IK_NOISE, c, 65, 0, (long long)ch->noise_x10 * uvc / 10, (unsigned)uvc, A0 * INS_FX, A1 * INS_FX, ch->mid, ch->mid); if (f) f->aux = (unsigned)ch->noise_x10; }
    else if (noisy) { struct ins_feat *f = add(IK_NOISE, c, 80, 0, (long long)ch->noise_x10 * uvc / 10, (unsigned)uvc, A0 * INS_FX, A1 * INS_FX, ch->mid, ch->mid); if (f) f->aux = (unsigned)ch->noise_x10; }
    if (!ch->digital && i_abs(ch->mid - ch->pos) * 8 > ch->pp)     /* centre clearly not zero: DC offset of an analog signal */
        add(IK_DC, c, 70, INF_ESTIMATE, (long long)(ch->mid - ch->pos) * uvc, (unsigned)uvc, A0 * INS_FX, A1 * INS_FX, ch->mid, ch->mid);

    /* edges */
    int hyst = pp / 6 > 1 ? pp / 6 : 1;
    scan_edges(s, ch->mid, hyst);
    ch->nedges = ned;
    if (ned < 1) return;
    const int cen = CENTER * INS_FX;
    const int sine = r->shape == 1;

    /* period from the rising (else the falling) edges */
    int idx[MAXE], niv = 0, ivs[MAXE];
    int dir = 1, ne = 0;
    for (int pass = 0; pass < 2 && niv < 1; pass++) {
        dir = pass == 0 ? 1 : -1; ne = 0; niv = 0;
        for (int i = 0; i < ned; i++) if (ed[i].dir == dir) idx[ne++] = i;
        for (int i = 0; i + 1 < ne; i++) ivs[niv++] = ed[idx[i + 1]].pos - ed[idx[i]].pos;
    }
    int P = 0, p0 = -1;
    if (niv >= 1) {
        int tmp[MAXE];
        for (int i = 0; i < niv; i++) tmp[i] = ivs[i];
        P = median_int(tmp, niv);
        int best = 0x7FFFFFFF;
        for (int i = 0; i < niv; i++) {
            if (i_abs(ivs[i] - P) * 100 > P * 15) continue;
            int d = i_abs((ed[idx[i]].pos + ed[idx[i + 1]].pos) / 2 - cen);
            if (d < best) { best = d; p0 = i; }
        }
    }
    const struct xres *xp = xq(c, M_PERIOD);
    if (p0 >= 0 && P >= 2 * INS_FX) {
        int e0 = ed[idx[p0]].pos, e1 = ed[idx[p0 + 1]].pos;
        long long pps; unsigned punc; int conf, fl = 0;
        if (xp->ok && xp->v > 0) { pps = xp->v; punc = xp->sd + (unsigned)ps_per_sample(period_ns) / 32; conf = conf_from(xp->n, xp->unst, 0); fl = xp->unst ? INF_UNSTABLE : 0; }
        else { pps = x16_to_ps(P, period_ns); punc = (unsigned)ps_per_sample(period_ns) / 2; conf = 55; fl = INF_ESTIMATE; }
        if (niv >= 3 && ne >= 4) conf += 5;
        int yy = ch->lvl_hi;
        add(IK_PERIOD, c, conf, fl, pps, punc, e0, e1, yy, yy);
        unsigned long long fm = pps > 0 ? 1000000000000000ULL / (unsigned long long)pps : 0;     /* mHz */
        unsigned funk = pps > 0 ? (unsigned)(fm * (ps_per_sample(period_ns) / 2) / (unsigned long long)pps) : 0;      /* half a sample of the period */
        if (r->f_ok) { fm = r->f_mhz; funk = (unsigned)(fm * r->f_ppm / 1000000ULL); }
        add(IK_FREQ, c, r->f_ok ? conf_from(r->n, r->f_unst, 0) : 55, (r->f_unst ? INF_UNSTABLE : 0) | (r->f_ok ? 0 : INF_ESTIMATE), (long long)fm, funk, e0, e1, yy, yy);
    }

    /* pulses and duty: not for a sine (the half waves above the middle are no pulses) */
    int wh[MAXE], wl[MAXE], nwh = 0, nwl = 0, whp[MAXE], wlp[MAXE];
    for (int i = 0; i + 1 < ned; i++) {
        int w2 = ed[i + 1].pos - ed[i].pos;
        if (ed[i].dir > 0) { wh[nwh] = w2; whp[nwh++] = i; } else { wl[nwl] = w2; wlp[nwl++] = i; }
    }
    int WH = 0, WL = 0;
    { int t[MAXE]; for (int i = 0; i < nwh; i++) t[i] = wh[i]; WH = median_int(t, nwh); for (int i = 0; i < nwl; i++) t[i] = wl[i]; WL = median_int(t, nwl); }
    if (!sine) {
        const struct xres *xh = xq(c, M_PWPOS), *xl = xq(c, M_PWNEG), *xd = xq(c, M_DUTY);
        if (nwh >= 1) {
            int bi = 0, bd = 0x7FFFFFFF;
            for (int i = 0; i < nwh; i++) { int d = i_abs(ed[whp[i]].pos + wh[i] / 2 - cen); if (d < bd) { bd = d; bi = i; } }
            int e0 = ed[whp[bi]].pos, e1 = e0 + wh[bi];
            int single = ned == 2;
            long long v = xh->ok && xh->v > 0 && !single ? xh->v : x16_to_ps(wh[bi], period_ns);
            unsigned unc = xh->ok && !single ? xh->sd + (unsigned)ps_per_sample(period_ns) / 32 : (unsigned)ps_per_sample(period_ns) / 2;
            add(IK_PULSE_HI, c, xh->ok ? conf_from(xh->n, xh->unst, 0) : 55, (xh->ok ? 0 : INF_ESTIMATE) | (single ? INF_SINGLE : 0), v, unc, e0, e1, ch->lvl_hi, ch->lvl_hi);
        }
        if (nwl >= 1) {
            int bi = 0, bd = 0x7FFFFFFF;
            for (int i = 0; i < nwl; i++) { int d = i_abs(ed[wlp[i]].pos + wl[i] / 2 - cen); if (d < bd) { bd = d; bi = i; } }
            int e0 = ed[wlp[bi]].pos, e1 = e0 + wl[bi];
            int single = ned == 2;
            long long v = xl->ok && xl->v > 0 && !single ? xl->v : x16_to_ps(wl[bi], period_ns);
            unsigned unc = xl->ok && !single ? xl->sd + (unsigned)ps_per_sample(period_ns) / 32 : (unsigned)ps_per_sample(period_ns) / 2;
            add(IK_PULSE_LO, c, xl->ok ? conf_from(xl->n, xl->unst, 0) : 55, (xl->ok ? 0 : INF_ESTIMATE) | (single ? INF_SINGLE : 0), v, unc, e0, e1, ch->lvl_lo, ch->lvl_lo);
        }
        if (WH > 0 && WL > 0 && p0 >= 0) {
            long long dpm = xd->ok ? xd->v : (long long)WH * 1000 / (WH + WL);
            add(IK_DUTY, c, xd->ok ? conf_from(xd->n, xd->unst, 0) : 55, xd->ok ? 0 : INF_ESTIMATE, dpm, xd->ok ? xd->sd : 5, ed[idx[p0]].pos, ed[idx[p0 + 1]].pos, ch->lvl_hi, ch->lvl_lo);
        }
    }

    /* rise / fall: the edge nearest to the centre, its 10 % and 90 % crossings */
    if (!sine) {
        for (int d = 1; d >= -1; d -= 2) {
            int bi = -1, bd = 0x7FFFFFFF;
            for (int i = 0; i < ned; i++) if (ed[i].dir == d) { int dd = i_abs(ed[i].pos - cen); if (dd < bd) { bd = dd; bi = i; } }
            if (bi < 0) continue;
            int e = ed[bi].pos / INS_FX;
            int l10 = ch->lvl_lo + pp / 10, l90 = ch->lvl_lo + pp * 9 / 10;
            int x10 = -1, x90 = -1;
            if (d > 0) {
                int j = e; while (j > A0 + 1 && j > e - 40 && s[j] > l10) j--;          /* last sample <= 10 % before the edge */
                int k = e; while (k < A1 - 1 && k < e + 40 && s[k] < l90) k++;          /* first sample >= 90 % */
                if (s[j] <= l10 && s[j + 1] > l10) x10 = cross16(s, j + 1, l10);
                if (k > 0 && s[k - 1] < l90 && s[k] >= l90) x90 = cross16(s, k, l90);
            } else {
                int j = e; while (j > A0 + 1 && j > e - 40 && s[j] < l90) j--;
                int k = e; while (k < A1 - 1 && k < e + 40 && s[k] > l10) k++;
                if (s[j] >= l90 && s[j + 1] < l90) x90 = cross16(s, j + 1, l90);
                if (k > 0 && s[k - 1] > l10 && s[k] <= l10) x10 = cross16(s, k, l10);
            }
            if (x10 < 0 || x90 < 0) continue;
            int t16 = d > 0 ? x90 - x10 : x10 - x90;
            if (t16 <= 0) continue;
            int xa = d > 0 ? x10 : x90, xb = d > 0 ? x90 : x10;
            const struct xres *xr = xq(c, d > 0 ? M_RISE : M_FALL);
            long long v; unsigned unc; int fl = 0, conf;
            if (xr->ok && xr->v > 0) { v = xr->v; unc = xr->sd + (unsigned)ps_per_sample(period_ns) / 16; conf = conf_from(xr->n, xr->unst, xr->unres); fl = (xr->unst ? INF_UNSTABLE : 0) | (xr->unres ? INF_UNRES : 0); }
            else { v = x16_to_ps(t16, period_ns); unc = (unsigned)ps_per_sample(period_ns) / 2; conf = 50; fl = INF_ESTIMATE | (t16 < 3 * INS_FX ? INF_UNRES : 0); }
            if (t16 < 3 * INS_FX) { fl |= INF_UNRES; if (conf > 40) conf = 40; }
            add(d > 0 ? IK_RISE : IK_FALL, c, conf, fl, v, unc, xa, xb, ch->mid, ch->mid);
            if (d > 0) {                                                                       /* overshoot above the high plateau after the rising edge */
                const struct xres *xo = xq(c, M_OVER);
                if (xo->ok && xo->v >= 50) {
                    int pk = e, pv = s[e];
                    for (int i = e; i < e + 48 && i < A1; i++) if (s[i] > pv) { pv = s[i]; pk = i; }
                    add(IK_OVERSHOOT, c, conf_from(xo->n, xo->unst, 0), xo->unst ? INF_UNSTABLE : 0, xo->v, xo->sd, pk * INS_FX, pk * INS_FX, pv, ch->lvl_hi);
                }
            }
        }
    }

    /* bursts and blocks: edges grouped by long gaps */
    if (ned >= 3 && ned < MAXE) {                                 /* a full (truncated) edge list says nothing about gaps */
        int gp[MAXE], ng = 0, tmp[MAXE];
        for (int i = 0; i + 1 < ned; i++) { gp[ng] = ed[i + 1].pos - ed[i].pos; tmp[ng] = gp[ng]; ng++; }
        int mg = median_int(tmp, ng);
        int LG = mg * 5 > 24 * INS_FX ? mg * 5 : 24 * INS_FX;
        int lead = ed[0].pos - A0 * INS_FX, trail = A1 * INS_FX - ed[ned - 1].pos;
        int nb = 1;
        for (int i = 0; i < ng; i++) if (gp[i] > LG) nb++;
        int has_lead = lead > LG, has_trail = trail > LG;
        if (nb >= 2 || has_lead || has_trail) {
            /* blocks: [b0, b1] edge index ranges; choose the block nearest to the centre that has a determined start or end */
            int bs = 0, best = -1, bb0 = 0, bb1 = 0, bd = 0x7FFFFFFF;
            for (int i = 0; i <= ng; i++) {
                if (i == ng || gp[i] > LG) {
                    int b0 = bs, b1 = i;
                    int start_ok = b0 > 0 || has_lead, end_ok = b1 < ned - 1 || has_trail;
                    int mid_x = (ed[b0].pos + ed[b1].pos) / 2;
                    int d = i_abs(mid_x - cen) - ((start_ok && end_ok) ? 4000 * INS_FX : 0);
                    if ((start_ok || end_ok) && b1 - b0 >= 1 && d < bd) { bd = d; best = 1; bb0 = b0; bb1 = b1; }
                    bs = i + 1;
                }
            }
            if (best >= 0) {
                int start_ok = bb0 > 0 || has_lead, end_ok = bb1 < ned - 1 || has_trail;
                int x0 = ed[bb0].pos, x1 = ed[bb1].pos;
                struct ins_feat *f = add(IK_BURST, c, start_ok && end_ok ? 80 : 55, 0, x16_to_ps(x1 - x0, period_ns), (unsigned)ps_per_sample(period_ns), x0, x1, ch->mid, ch->mid);
                if (f) f->aux = (unsigned)(bb1 - bb0 + 1);
                if (start_ok) add(IK_BLOCK_START, c, 80, 0, 0, (unsigned)ps_per_sample(period_ns) / 2, x0, x0, ch->mid, ch->mid);
                if (end_ok) add(IK_BLOCK_END, c, 80, 0, 0, (unsigned)ps_per_sample(period_ns) / 2, x1, x1, ch->mid, ch->mid);
            }
        }
    }

    /* glitch: a pulse far narrower than the regular ones, where the pulses are regular */
    for (int pol = 0; pol < 2 && ned >= 5; pol++) {
        int *w = pol ? wl : wh, *wp = pol ? wlp : whp, nw = pol ? nwl : nwh, W = pol ? WL : WH;
        if (nw < 3 || W < 6 * INS_FX) continue;
        int reg = 0;
        for (int i = 0; i < nw; i++) if (i_abs(w[i] - W) * 4 <= W) reg++;
        if (reg * 100 < nw * 60) continue;
        int gb = -1, gd = 0x7FFFFFFF, ng2 = 0;
        for (int i = 0; i < nw; i++) {
            if (w[i] * 4 < W || w[i] <= 2 * INS_FX) {
                ng2++;
                int d = i_abs(ed[wp[i]].pos - cen);
                if (d < gd) { gd = d; gb = i; }
            }
        }
        if (gb >= 0) {
            struct ins_feat *f = add(IK_GLITCH, c, 70, 0, x16_to_ps(w[gb], period_ns), (unsigned)ps_per_sample(period_ns), ed[wp[gb]].pos, ed[wp[gb]].pos + w[gb], pol ? ch->lvl_lo : ch->lvl_hi, pol ? ch->lvl_lo : ch->lvl_hi);
            if (f) f->aux = (unsigned)ng2;
            break;
        }
    }
}

static void stabilise(unsigned now, int still)
{
    static unsigned char seen[IK_NKIND][2];
    for (int k = 0; k < IK_NKIND; k++) for (int c = 0; c < 2; c++) seen[k][c] = 0;
    for (int i = 0; i < cur.n; i++) {
        struct ins_feat *f = &cur.f[i];
        struct slot *s = &slots[f->kind][f->ch & 1];
        seen[f->kind][f->ch & 1] = 1;
        long long tol = (long long)f->unc * 3;
        long long pct = ll_abs(s->ref) / 50;
        if (pct > tol) tol = pct;
        if (f->kind == IK_BLOCK_START || f->kind == IK_BLOCK_END) tol = 1000000;
        if (f->kind == IK_GLITCH || f->kind == IK_CLIP) tol = 1000000000000LL;
        if (!s->used || ll_abs(f->value - s->ref) > tol) { s->ref = f->value; s->t_change = now; s->used = 1; }
        s->miss = 0;
        f->stable_ms = still ? 5000u : now - s->t_change;
    }
    for (int k = 0; k < IK_NKIND; k++) for (int c = 0; c < 2; c++)
        if (!seen[k][c] && slots[k][c].used && ++slots[k][c].miss >= 3) slots[k][c].used = 0;
}


/* The calm set: the screen must not follow the analysis record by record. Every feature (kind, channel) and channel summary has a slot;
 * the shown copy changes only when the analysis has agreed on a different one (value inside its tolerance, places inside two pixels)
 * for STABLE_MS and at least 8 records; a vanished feature is removed after the same time. A static record (stop, single, history) is taken as is. */
struct fcal { struct ins_feat sh, cand; unsigned since, ct, at; unsigned short cn; unsigned char have, cvalid, absent; };
struct ccal { struct ins_chan sh, cand; unsigned ct; unsigned short cn; unsigned char have, cvalid; };
static struct fcal fc[IK_NKIND][2];
static struct ccal cc[2];

static void calm_clear(void)
{
    for (unsigned i = 0; i < sizeof fc; i++) ((unsigned char *)fc)[i] = 0;
    for (unsigned i = 0; i < sizeof cc; i++) ((unsigned char *)cc)[i] = 0;
    for (unsigned i = 0; i < sizeof sh; i++) ((unsigned char *)&sh)[i] = 0;
    sh_gen++;
}

static int feat_same(const struct ins_feat *a, const struct ins_feat *b)
{
    if (a->kind != b->kind || a->ch != b->ch) return 0;
    long long tol = (long long)(a->unc > b->unc ? a->unc : b->unc) * 2, pct = ll_abs(a->value) / 50;
    if (pct > tol) tol = pct;
    if (a->kind == IK_BLOCK_START || a->kind == IK_BLOCK_END) tol = 1000000;
    if (a->kind == IK_GLITCH || a->kind == IK_CLIP) tol = 1000000000000LL;
    if (ll_abs(a->value - b->value) > tol) return 0;
    if (i_abs(a->x0 - b->x0) > 10 * INS_FX || i_abs(a->x1 - b->x1) > 10 * INS_FX) return 0;
    if (i_abs(a->y - b->y) > 2 || i_abs(a->y2 - b->y2) > 2) return 0;
    return 1;
}

static int chan_same(const struct ins_chan *a, const struct ins_chan *b)
{
    if (a->valid != b->valid || a->flat != b->flat || a->digital != b->digital || a->clipped != b->clipped || a->pos != b->pos || a->uvc != b->uvc || a->period_ns != b->period_ns) return 0;
    int t = 2 + a->pp / 32;
    if (i_abs(a->lo - b->lo) > t || i_abs(a->hi - b->hi) > t || i_abs(a->mid - b->mid) > t || i_abs(a->lvl_lo - b->lvl_lo) > t || i_abs(a->lvl_hi - b->lvl_hi) > t || i_abs(a->mean - b->mean) > 2 + a->pp / 3) return 0;      /* the mean of a few periods of a square wave wanders by a fraction of the swing */
    if (i_abs(a->noise_x10 - b->noise_x10) > 3 + a->noise_x10 / 4) return 0;
    return 1;
}

static void calm_set(unsigned still)
{
    const unsigned st = calm_stable_ms(), now = calm_now();
    for (int c = 0; c < 2; c++) {
        struct ccal *q = &cc[c];
        const struct ins_chan *r = &cur.ch[c];
        if (still || !r->valid) { if (!q->have || still || q->sh.valid) sh_gen++; q->sh = *r; q->have = 1; q->cvalid = 0; continue; }       /* nothing to hold: no signal or static record */
        if (q->have && chan_same(&q->sh, r)) { q->cvalid = 0; continue; }
        if (q->cvalid && chan_same(&q->cand, r)) { if (q->cn < 65535) q->cn++; }
        else { q->cand = *r; q->cvalid = 1; q->ct = now; q->cn = 1; }
        if (now - q->ct >= st && q->cn >= 8) { q->sh = *r; q->have = 1; q->cvalid = 0; sh_gen++; }
    }
    const struct ins_feat *pf[IK_NKIND][2];
    for (int k = 0; k < IK_NKIND; k++) pf[k][0] = pf[k][1] = 0;
    for (int i = 0; i < cur.n; i++) pf[cur.f[i].kind][cur.f[i].ch & 1] = &cur.f[i];
    for (int k = 0; k < IK_NKIND; k++) for (int c = 0; c < 2; c++) {
        struct fcal *q = &fc[k][c];
        const struct ins_feat *f = pf[k][c];
        if (still) { q->have = f != 0; if (f) q->sh = *f; q->cvalid = 0; q->absent = 0; q->since = now - 5000u; sh_gen++; continue; }
        if (!f) {
            q->cvalid = 0;
            if (!q->have) continue;
            if (!q->absent) { q->absent = 1; q->at = now; }
            else if (now - q->at >= st) { q->have = 0; q->absent = 0; sh_gen++; }
            continue;
        }
        q->absent = 0;
        if (q->have && feat_same(&q->sh, f)) { q->cvalid = 0; continue; }
        if (q->cvalid && feat_same(&q->cand, f)) { if (q->cn < 65535) q->cn++; }
        else { q->cand = *f; q->cvalid = 1; q->ct = now; q->cn = 1; }
        if (now - q->ct >= st && q->cn >= 8) { q->sh = *f; q->have = 1; q->cvalid = 0; q->since = q->ct; sh_gen++; }
    }
    sh.n = 0;
    for (int c = 0; c < 2; c++) sh.ch[c] = cc[c].sh;
    for (int c = 0; c < 2; c++) for (int k = 0; k < IK_NKIND; k++) {
        struct fcal *q = &fc[k][c];
        if (!q->have || sh.n >= INS_MAX) continue;
        sh.f[sh.n] = q->sh;
        sh.f[sh.n].stable_ms = still ? 5000u : now - q->since;
        sh.n++;
    }
    sh.seq = cur.seq; sh.t_ms = cur.t_ms;
}

/* every feature has stood still for `ms` (and there is at least one) */
int insight_all_stable(unsigned ms)
{
    if (!cur.n) return 0;
    for (int i = 0; i < cur.n; i++) if (cur.f[i].stable_ms < ms) return 0;
    return 1;
}

void insight_on_record(int still)
{
    unsigned long long t0 = os_now_us();
    cur.n = 0;
    unsigned now = os_now_ms();
    int nch = 2;
    for (int c = 0; c < nch; c++) {
        struct ins_chan *ch = &cur.ch[c];
        ch->valid = 0; ch->flat = 0; ch->digital = 0; ch->clipped = 0; ch->nedges = 0;
        const signed char *s = proc_samples(c);
        if (!s || !vert_on(c)) continue;
        ch->uvc = vert_uv(c);
        ch->pos = vert_pos(c);
        ch->period_ns = sample_period_ns(hist_disp_tb());
        analyze_channel(c, s, ch->period_ns, 0);
        /* DC offset of a flat or analog signal needs the stable mean when there is one */
        const struct xres *xm = xq(c, M_MEAN);
        if (xm->ok) for (int i = 0; i < cur.n; i++) if (cur.f[i].kind == IK_DC && cur.f[i].ch == c) {
            long long v = cur.f[i].kind == IK_DC && ch->flat ? xm->v : cur.f[i].value;
            cur.f[i].value = v; cur.f[i].flags &= (unsigned char)~INF_ESTIMATE; cur.f[i].unc = xm->sd + ch->uvc / 2;
        }
    }
    cur.seq = ++seq;
    cur.t_ms = now;
    stabilise(now, still);
    calm_set((unsigned)still);
    if (!still) for (int i = 0; i < cur.n; i++) if (cur.f[i].kind == IK_GLITCH) { snd_glitch(); break; }   /* glitch record: one Geiger tick (docs/sound.md), one per second after 5 in a row */
    unsigned long long dt = os_now_us() - t0;
    cost_us = dt > 1000000 ? 1000000 : (unsigned)dt;
    if (cost_us > cost_max_us) cost_max_us = cost_us;
    cost_avg_us = cost_avg_us ? (cost_avg_us * 7 + cost_us) / 8 : cost_us;
}

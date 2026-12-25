/* Signal integrity analysis of one record of one channel (docs/manual/22-signal-integrity.md).
 *
 * Pure function: samples in, quantities with uncertainties and grades out. No libc, no floating point, static memory, no dependency on the rest of otd, so that the unit
 * harness (tools/tests/otd_integrity_unit.c) and the tests measure it against known signals. The calm gate that keeps the numbers still on the screen is in intg_live.c.
 *
 * Method in short (the definitions and thresholds are in the manual):
 *   levels      0.5 / 99.5 % percentiles and a two-peak test of a 256 bin histogram (digital: plateau means)
 *   edges       crossings of the middle with a hysteresis of 1/6 of the swing, position by linear interpolation in 1/16 sample
 *   rise / fall the 10 % and 90 % crossings of every edge, median over up to 24 edges; below 3 samples the value is an upper bound ("unresolved")
 *   over / ring per edge: final level = mean of the last 30 % of the pulse, overshoot = peak beyond it, ringing = zig-zag extremes of the residual (reversal larger than
 *               max(2 counts, 3 sigma, 2 % of the swing)), frequency from the spacing of the extremes (parabolic peak position), damping from the first two peaks
 *   settle      last exit from +-2 % of the swing (not tighter than 3 sigma) after the 50 % crossing
 *   noise       residual about a moving average on the settled end of the pulses (digital, flat), median of the 4th difference (analog); minus the 1/12 count^2 of the
 *               rounding to 8 bit; below 0.3 count the value is an upper bound
 *   jitter      edges of one polarity: residual of a straight line through their times, minus the floor (noise / slope and the sampling of the edge)
 *   droop       straight line through the settled part of every pulse
 *   glitch      pulses far narrower than the regular ones; runts: an excursion beyond 35 % of the swing that falls back without reaching the other level
 *   crosstalk   the other channel's edges stacked on this channel (coherent average)
 *   hum         Hann-windowed Fourier sum at 50 / 60 Hz and 100 / 120 Hz, only at slow time bases (window of 40 ms or more) */
#include "integrity.h"
#pragma GCC optimize ("O2", "no-tree-loop-distribute-patterns")

#define MAXE 240
#define FX 16
typedef long long ll;

static int iabs(int v) { return v < 0 ? -v : v; }
static ll labs_(ll v) { return v < 0 ? -v : v; }
static int imin(int a, int b) { return a < b ? a : b; }
static int imax(int a, int b) { return a > b ? a : b; }

static ll isqrt_ll(ll v)
{
    if (v <= 0) return 0;
    ll r = 0, b = 1LL << 62;
    while (b > v) b >>= 2;
    while (b) { if (v >= r + b) { v -= r + b; r = (r >> 1) + b; } else r >>= 1; b >>= 2; }
    return r;
}

static void sort_int(int *a, int n)
{
    for (int i = 1; i < n; i++) { int x = a[i], j = i - 1; while (j >= 0 && a[j] > x) { a[j + 1] = a[j]; j--; } a[j + 1] = x; }
}
static int median_int(const int *a, int n)
{
    if (n <= 0) return 0;
    int t[MAXE];
    if (n > MAXE) n = MAXE;
    for (int i = 0; i < n; i++) t[i] = a[i];
    sort_int(t, n);
    return n & 1 ? t[n / 2] : (t[n / 2 - 1] + t[n / 2]) / 2;
}

/* log2 of v (v >= 1) in Q8: integer part by shifting, fraction by repeated squaring */
static int log2_q8(ll v)
{
    if (v < 1) return 0;
    int ip = 0;
    while ((v >> ip) > 1) ip++;
    ll m = ip >= 24 ? v >> (ip - 24) : v << (24 - ip);                 /* mantissa 1.0 .. 2.0 in Q24 */
    int fr = 0;
    for (int i = 0; i < 8; i++) {
        m = (m * m) >> 24;
        fr <<= 1;
        if (m >= (2LL << 24)) { m >>= 1; fr |= 1; }
    }
    return ip * 256 + fr;
}
/* 20 log10(a / b) in 1/10 dB (a, b > 0) */
static int db10(ll a, ll b)
{
    if (a <= 0 || b <= 0) return 0;
    ll sa = a, sb = b;
    while (sa > (1LL << 40)) { sa >>= 1; sb >>= 1; }
    if (sb < 1) sb = 1;
    ll q = (sa << 16) / sb;                                            /* ratio x 65536 */
    int l = log2_q8(q) - 16 * 256;
    return (int)((ll)l * 60206 / 256000);                              /* 6.0206 dB per octave, result in 1/10 dB */
}

/* edges */
struct edge { int pos; int dir; };                                     /* 1/16 sample, +1 rising, -1 falling */

static int cross16(const signed char *s, int j, int lvl100)
{
    int a = s[j - 1] * 100, b = s[j] * 100;
    if (a == b) return j * FX;
    int t = ((lvl100 - a) * FX) / (b - a);
    if (t < 0) t = 0;
    if (t > FX) t = FX;
    return (j - 1) * FX + t;
}

static int scan_edges(const signed char *s, int a0, int a1, int mid, int hyst, struct edge *ed)
{
    int ned = 0, hi_t = mid + hyst, lo_t = mid - hyst, state = s[a0] >= mid ? 1 : -1, last = a0;
    for (int i = a0 + 1; i < a1 && ned < MAXE; i++) {
        int v = s[i];
        if (state < 0 && v >= hi_t) {
            int j = i;
            while (j > last + 1 && s[j - 1] >= mid) j--;
            ed[ned].pos = cross16(s, j, mid * 100); ed[ned].dir = 1; ned++;
            state = 1; last = i;
        } else if (state > 0 && v <= lo_t) {
            int j = i;
            while (j > last + 1 && s[j - 1] <= mid) j--;
            ed[ned].pos = cross16(s, j, mid * 100); ed[ned].dir = -1; ned++;
            state = -1; last = i;
        }
    }
    return ned;
}

/* 4 th difference histogram median -> sigma x 100 of the total noise (rounding included); 0 when the median is 0 */
static int noise_d4_x100(const signed char *s, int a0, int a1)
{
    static unsigned h[2100];
    for (int i = 0; i < 2100; i++) h[i] = 0;
    unsigned n = 0;
    for (int i = a0 + 2; i < a1 - 2; i++) {
        int d = s[i - 2] - 4 * s[i - 1] + 6 * s[i] - 4 * s[i + 1] + s[i + 2];
        d = iabs(d);
        h[d > 2099 ? 2099 : d]++; n++;
    }
    if (!n) return 0;
    unsigned acc = 0; int med = 0;
    for (int i = 0; i < 2100; i++) { acc += h[i]; if (acc * 2 >= n) { med = i; break; } }
    return med * 100000 / 5644;                                        /* med / (0.6745 * sqrt(70)) = med / 5.644 */
}

/* plateau noise: moving-average residual on [a, b] segments; accumulates sum of squares and count, and the extremes */
struct nacc { ll q; ll n; int mn, mx; int cnt_seg; ll fac_num; };
static void noise_segment(const signed char *s, int a, int b, int limit100, struct nacc *z, int pass2)
{
    int len = b - a + 1;
    if (len < 5) return;
    int m = len >= 17 ? 17 : (len % 2 ? len : len - 1), h = m / 2;
    int sum = 0;
    for (int i = a; i < a + m; i++) sum += s[i];
    for (int i = a + h; i <= b - h; i++) {
        int r100 = s[i] * 100 - (sum * 100 + m / 2) / m;
        if (!pass2 || iabs(r100) <= limit100) {
            z->q += (ll)r100 * r100; z->n++; z->fac_num += m;
            if (pass2) { if (r100 < z->mn) z->mn = r100; if (r100 > z->mx) z->mx = r100; }
        }
        if (i + h + 1 <= b) sum += s[i + h + 1] - s[i - h];
    }
}

/* sine / cosine of an angle in Q30 radians (|x| <= pi): Taylor series on 0 .. pi/2, the rest by symmetry (x * x stays below 2^63) */
static void sincos_q30(ll x, ll *sn, ll *cs)
{
    int neg = 0, flip = 0;
    if (x < 0) { x = -x; neg = 1; }
    if (x > 1686629713LL) { x = 3373259426LL - x; flip = 1; }
    ll x2 = (x * x) >> 30, t = x, s = x;
    for (int k = 1; k < 12; k++) { t = -((t * x2) >> 30) / ((2 * k) * (2 * k + 1)); s += t; }
    ll c = 1LL << 30; t = c;
    for (int k = 1; k < 12; k++) { t = -((t * x2) >> 30) / ((2 * k - 1) * (2 * k)); c += t; }
    *sn = neg ? -s : s; *cs = flip ? -c : c;
}

/* Fourier sum of x[0..n) at the angle step w (Q30 rad / sample): returns re, im in sample units */
static void dft_one(const int *x, int n, ll w, ll *re, ll *im)
{
    ll sn, cs;
    if (w > 3373259426LL) w -= 6746518852LL;                           /* into -pi .. pi (the Taylor series of sincos_q30 is good there only) */
    sincos_q30(w, &sn, &cs);
    ll zr = 1LL << 30, zi = 0, ar = 0, ai = 0;
    for (int i = 0; i < n; i++) {
        ar += (ll)x[i] * zr; ai += (ll)x[i] * zi;
        ll nr = (zr * cs + zi * sn) >> 30, ni = (zi * cs - zr * sn) >> 30;
        zr = nr; zi = ni;
    }
    *re = ar; *im = ai;
}

/* amplitude (peak, x16 counts) of a sinusoid of frequency f (Hz) in x[0..n) with sample step ts_ns: Hann window by three sums */
static int hum_amp16(const int *x, int n, ll ts_ns, int f_hz)
{
    ll w = (6746518852LL * f_hz * ts_ns) / 1000000000LL;               /* 2 pi f ts in Q30 */
    ll wd = 6746518852LL / n;
    ll r0, i0, r1, i1, r2, i2;
    dft_one(x, n, w, &r0, &i0);
    dft_one(x, n, w + wd, &r1, &i1);
    dft_one(x, n, w - wd, &r2, &i2);
    ll hr = (2 * r0 - r1 - r2) >> 2, hi = (2 * i0 - i1 - i2) >> 2;
    hr >>= 26; hi >>= 26;                                              /* Q30 -> units of 1/16 sample*count */
    ll mag = isqrt_ll(hr * hr + hi * hi);
    return (int)(4 * mag / n);
}

/* grades */
static int g3(ll v, ll good, ll ok) { return v <= good ? IG_GOOD : v <= ok ? IG_OK : IG_BAD; }

static int grade_level(int cls, int high, ll uv)
{
    ll mv = uv / 1000;
    if (cls == SC_L33) {
        if (high) return mv >= 2900 && mv <= 3600 ? IG_GOOD : (mv >= 2000 && mv <= 4000) ? IG_OK : IG_BAD;
        return mv >= -300 && mv <= 400 ? IG_GOOD : (mv >= -600 && mv <= 800) ? IG_OK : IG_BAD;
    }
    if (cls == SC_L5) {
        if (high) return mv >= 4500 && mv <= 5500 ? IG_GOOD : (mv >= 3500 && mv <= 6000) ? IG_OK : IG_BAD;
        return mv >= -300 && mv <= 500 ? IG_GOOD : (mv >= -600 && mv <= 1000) ? IG_OK : IG_BAD;
    }
    return IG_NA;
}

void intg_prof_reset(struct intg_prof *p)
{
    unsigned char *z = (unsigned char *)p;
    for (unsigned i = 0; i < sizeof *p; i++) z[i] = 0;
}

/* measurements on an edge profile (units: 1/16 sample for times, counts x 100 for levels) */
#define pm intg_pm
int intg_prof_measure(const struct intg_prof *pr, int d, int pre100, int sw, int sigma100, struct pm *o)
{
    static int p[IP_B], qq[IP_B];
    unsigned char *z = (unsigned char *)o;
    for (unsigned i = 0; i < sizeof *o; i++) z[i] = 0;
    if (pr->n < 1) return 0;
    const int B0 = 4 * IP_PRE, need = imax(1, pr->n / 8);
    int bmax = -1;
    for (int b = IP_B - 1; b >= 0; b--) if (pr->cnt[b] >= need) { bmax = b; break; }
    if (bmax < B0 + 16) return 0;
    int first = -1;
    for (int b = 0; b <= bmax; b++) if (pr->cnt[b] > 0) { first = b; break; }
    if (first < 0) return 0;
    {
        int lastf = first;
        p[first] = (int)(pr->sum[first] / pr->cnt[first]);
        for (int b = 0; b < first; b++) p[b] = p[first];
        for (int b = first + 1; b <= bmax; b++) {
            if (pr->cnt[b] > 0) {
                int v = (int)(pr->sum[b] / pr->cnt[b]);
                for (int k = lastf + 1; k < b; k++) p[k] = p[lastf] + (v - p[lastf]) * (k - lastf) / (b - lastf);
                p[b] = v; lastf = b;
            }
        }
        for (int k = lastf + 1; k <= bmax; k++) p[k] = p[lastf];
    }
    for (int b = B0 - 16; b < B0 + 16; b++) if (b >= 0 && pr->cnt[b] > 0) o->occ++;
    o->sig_eff = (int)((ll)sigma100 * 1000 / isqrt_ll((ll)pr->n * 1000000));
    /* levels: before the edge and the settled end of the pulse */
    int ta = B0 + (bmax - B0) * 6 / 10;
    ll fs = 0; int fn = 0;
    for (int b = ta; b <= bmax; b++) { fs += p[b]; fn++; }
    int F = fn ? (int)(fs / fn) : p[bmax];
    ll ps = 0; int pn = 0;
    for (int b = B0 - 4 * 30; b <= B0 - 4 * 10; b++) if (b >= 0 && pr->cnt[b] >= need) { ps += p[b]; pn++; }
    int L0 = pn >= 8 ? (int)(ps / pn) : pre100;
    o->F = F;
    for (int b = 0; b <= bmax; b++) qq[b] = d > 0 ? p[b] - L0 : L0 - p[b];
    int Fq = d > 0 ? F - L0 : L0 - F;
    o->F = F;
    if (Fq < 6 * 100 || iabs(Fq - sw * 100) > sw * 50) return 0;
    /* a pulse that sags or climbs: the final level is a straight line through the settled end, so that the droop is not taken for overshoot */
    ll slope1000 = 0; int bmid = (ta + bmax) / 2;
    {
        int n = bmax - ta + 1;
        ll sx = 0, sy = 0, sxy = 0, sxx = 0;
        for (int b = ta; b <= bmax; b++) { ll x = b - ta; sx += x; sy += qq[b]; sxy += x * qq[b]; sxx += x * x; }
        ll dd = n * sxx - sx * sx;
        if (n >= 8 && dd) {
            ll s = (n * sxy - sx * sy) * 1000 / dd;
            ll span = labs_(s * (n - 1)) / 1000, lim = 3 * 2 * (ll)o->sig_eff + 100;
            if (span >= lim) slope1000 = s;
        }
        bmid = ta + (n - 1) / 2;
    }
#define REFB(b) (Fq + (int)(slope1000 * ((b) - bmid) / 1000))
    int T10 = Fq / 10, T50 = Fq / 2, T90 = Fq * 9 / 10;
    int b90 = -1;
    for (int b = B0 - 24; b <= bmax; b++) if (b > 0 && qq[b] >= T90) { b90 = b; break; }
    if (b90 < 0) return 0;
    int b10 = b90 - 1;
    while (b10 > 0 && qq[b10] > T10) b10--;
    int b50 = b10;
    while (b50 < bmax && qq[b50] < T50) b50++;
    if (b90 > b10 && b50 > 0) {
        int x90 = (b90 - 1) * 16 + (qq[b90] != qq[b90 - 1] ? (T90 - qq[b90 - 1]) * 16 / (qq[b90] - qq[b90 - 1]) : 0);
        int x10 = b10 * 16 + (qq[b10 + 1] != qq[b10] ? (T10 - qq[b10]) * 16 / (qq[b10 + 1] - qq[b10]) : 0);
        int x50 = (b50 - 1) * 16 + (qq[b50] != qq[b50 - 1] ? (T50 - qq[b50 - 1]) * 16 / (qq[b50] - qq[b50 - 1]) : 0);
        o->tr16 = (x90 - x10) / 4;                                     /* 1/16 bin -> 1/16 sample: bins are 1/4 sample, 1/16 bin = 1/64 sample */
        o->x10_16 = (x10 - x50) / 4; o->x90_16 = (x90 - x50) / 4; o->x50_16 = 0;
        if (o->tr16 < 1) o->tr16 = 1;
        o->multi = o->occ >= 16 && pr->n >= 6;
        o->unres = o->tr16 < (o->multi ? FX : 3 * FX);
    } else return 0;
    /* overshoot: the highest point after the 50 % crossing, up to 70 % of the pulse */
    int bend = b50 + (bmax - b50) * 7 / 10, pk = 0, pkb = b50;
    for (int b = b50; b <= bend; b++) if (qq[b] - REFB(b) > pk) { pk = qq[b] - REFB(b); pkb = b; }
    pk -= 6 * o->sig_eff;                                              /* the maximum of the noise of ~100 bins lies about 2.8 sigma(bin) = 6 sigma(edge average) above the truth */
    if (pk < 0) pk = 0;
    o->over = pk; o->over_t16 = (pkb - b50) * 4; o->L0 = L0; o->b10 = b10; o->b50 = b50; o->b90 = b90; o->bpk = pkb;
    /* ringing: zig-zag extremes of the profile after the 90 % crossing */
    {
        int th = imax(150, imax(sw * 2, 12 * o->sig_eff));
        int ex_b[8], ex_v[8], nx = 0, seek = 1, mxv = -1000000, mxb = b90, mnv = 1000000, mnb = b90;
        int kend = b50 + (bmax - b50) * 8 / 10;
        for (int b = b90; b <= kend && nx < 8; b++) {
            int r = qq[b] - REFB(b);
            if (seek > 0) { if (r > mxv) { mxv = r; mxb = b; } if (mxv - r >= th) { ex_b[nx] = mxb; ex_v[nx] = mxv; nx++; seek = -1; mnv = r; mnb = b; } }
            else { if (r < mnv) { mnv = r; mnb = b; } if (r - mnv >= th) { ex_b[nx] = mnb; ex_v[nx] = mnv; nx++; seek = 1; mxv = r; mxb = b; } }
        }
        if (nx >= 2 && ex_v[0] > 0 && ex_v[1] < 0) {
            o->ring_a = -ex_v[1];
            for (int k = 0; k < nx; k++) if (iabs(ex_v[k]) * 2 >= th) o->nsw++;
            int tsum = 0, nt = 0;
            for (int k = 0; k + 1 < nx; k++) if (iabs(ex_v[k]) * 2 >= th && iabs(ex_v[k + 1]) * 2 >= th) { tsum += ex_b[k + 1] - ex_b[k]; nt++; }
            if (nt) o->half16 = tsum * 4 / nt;
            int l = log2_q8(((ll)ex_v[0] << 8) / imax(-ex_v[1], 1)) - 8 * 256;
            ll dl = (ll)l * 693 / 256;
            if (dl < 0) dl = 0;
            o->zeta = (int)(dl * 1000 / isqrt_ll(9869600LL + dl * dl));
            o->ring0_t16 = (ex_b[0] - b50) * 4; o->ring1_t16 = (ex_b[1] - b50) * 4;
        }
    }
    /* settling: the last exit from the band of the 5 bin mean (the noise of single bins must not keep the signal from settling) */
    {
        int band = imax(sw * 2, imax(150, 4 * o->sig_eff)), last = -1;
        for (int b = b50; b <= bmax - 2; b++) { int m5 = (qq[b - 2] + qq[b - 1] + qq[b] + qq[b + 1] + qq[b + 2]) / 5; if (iabs(m5 - REFB(b)) > band) last = b; }
        o->settle16 = last < 0 ? 0 : (last + 1 - b50) * 4;
        int half = (bmax - ta) / 2;
        ll s1 = 0, s2 = 0;
        for (int b = ta; b < ta + half; b++) s1 += qq[b];
        for (int b = bmax - half + 1; b <= bmax; b++) s2 += qq[b];
        o->never = half >= 4 && labs_((s2 - s1) / half - slope1000 * (bmax - ta) / 2000) > band;       /* a drift that the straight line does not explain */
    }
#undef REFB
    return 1;
}

void intg_analyze(const struct intg_in *in, struct intg_chan *o)
{
    static struct edge ed[MAXE], eo[MAXE];
    static unsigned hist[256];
    unsigned char *z = (unsigned char *)o;
    for (unsigned i = 0; i < sizeof *o; i++) z[i] = 0;
    const signed char *s = in->s;
    const int a0 = in->a0, a1 = in->a1, n = a1 - a0;
    o->uvc = in->uvc; o->period_ns = in->period_ns; o->pos = in->pos;
    if (!s || n < 200 || !in->uvc || !in->period_ns) return;
    const ll Ts = (ll)in->period_ns * 1000LL;
    const ll uvc = in->uvc;

    /* ---- levels ---- */
    for (int i = 0; i < 256; i++) hist[i] = 0;
    ll sum = 0;
    for (int i = a0; i < a1; i++) { hist[s[i] + 128]++; sum += s[i]; }
    o->mean = (int)(sum >= 0 ? (sum + n / 2) / n : -((-sum + n / 2) / n));
    unsigned lim = (unsigned)n / 200, acc = 0;
    int lo = 0, hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { hi = i; break; } }
    lo -= 128; hi -= 128;
    o->lo = lo; o->hi = hi; o->pp = hi - lo;
    unsigned rail = hist[0] + hist[1] + hist[2] + hist[253] + hist[254] + hist[255];
    o->clipped = rail * 1000u >= (unsigned)n * 2u;
    int lvl_lo = lo, lvl_hi = hi, digital = 0;
    int flat = o->pp < 6;
    if (!flat) {
        int mid0 = (lo + hi) / 2, w = imax(o->pp / 10, 2);
        int bh = mid0 + 128, bl = lo + 127;
        unsigned best = 0;
        for (int i = mid0 + 128; i <= imin(hi + 129, 255); i++) { unsigned s3 = (i > 0 ? hist[i - 1] : 0) + hist[i] + (i < 255 ? hist[i + 1] : 0); if (s3 > best) { best = s3; bh = i; } }
        best = 0;
        for (int i = imax(lo + 127, 0); i <= mid0 + 128; i++) { unsigned s3 = (i > 0 ? hist[i - 1] : 0) + hist[i] + (i < 255 ? hist[i + 1] : 0); if (s3 > best) { best = s3; bl = i; } }
        unsigned nh = 0, nl = 0, nhw = 0, nlw = 0; ll sh = 0, sl = 0;
        for (int i = bh - w; i <= bh + w; i++) if (i >= 0 && i < 256) nhw += hist[i];
        for (int i = bl - w; i <= bl + w; i++) if (i >= 0 && i < 256) nlw += hist[i];
        for (int i = bh - 2; i <= bh + 2; i++) if (i >= 0 && i < 256) { nh += hist[i]; sh += (ll)hist[i] * (i - 128); }
        for (int i = bl - 2; i <= bl + 2; i++) if (i >= 0 && i < 256) { nl += hist[i]; sl += (ll)hist[i] * (i - 128); }
        unsigned nmid = 0;
        for (int i = bl + (bh - bl) / 4 + 1; i < bh - (bh - bl) / 4; i++) if (i >= 0 && i < 256) nmid += hist[i];
        digital = nmid * 100u <= (unsigned)n * 22u && nhw * 100u >= (unsigned)n * 20u && nlw * 100u >= (unsigned)n * 20u && (nhw + nlw) * 100u >= (unsigned)n * 60u;
        if (digital && nh && nl) {
            lvl_hi = (int)((sh + (sh >= 0 ? nh / 2 : -(ll)(nh / 2))) / (ll)nh);
            lvl_lo = (int)((sl + (sl >= 0 ? nl / 2 : -(ll)(nl / 2))) / (ll)nl);
        } else digital = 0;
    }
    o->digital = digital; o->flat = flat;
    int sw = digital ? lvl_hi - lvl_lo : o->pp;
    if (digital && sw < 6) { digital = o->digital = 0; sw = o->pp; }
    if (sw < 1) sw = 1;
    const int mid = digital ? (lvl_hi + lvl_lo) / 2 : (lo + hi) / 2;
    ll sw_uv = (ll)sw * uvc;

    /* class */
    {
        int c = in->cls_override;
        ll hu = (ll)(lvl_hi - in->pos) * uvc, lu = (ll)(lvl_lo - in->pos) * uvc;
        if (c == SC_AUTO) {
            if (!digital) c = SC_ANALOG;
            else if (hu >= 2200000 && hu <= 4200000 && lu <= 1200000) c = SC_L33;
            else if (hu > 4200000 && hu <= 6500000 && lu <= 1500000) c = SC_L5;
            else c = SCI_DIGITAL;
        }
        o->cls = c;
    }
    const int dig_thr = o->cls == SC_ANALOG ? 0 : 1;

    struct intg_q *q = o->q;
    o->valid = 1;

    /* ---- clipping ---- */
    q[IQ_CLIP].have = 1;
    q[IQ_CLIP].v = (ll)rail * 1000 / (unsigned)n;
    q[IQ_CLIP].aux = (int)rail;
    q[IQ_CLIP].unc = 1;
    q[IQ_CLIP].grade = (unsigned char)g3(q[IQ_CLIP].v, 1, 9);
    q[IQ_CLIP].x0 = (a0 + 50) * FX; q[IQ_CLIP].x1 = (a1 - 50) * FX; q[IQ_CLIP].y = (short)hi; q[IQ_CLIP].y2 = (short)lo;

    /* ---- DC ---- */
    q[IQ_DC].have = 1; q[IQ_DC].v = (ll)(o->mean - in->pos) * uvc; q[IQ_DC].unc = (unsigned)uvc / 2 + 1; q[IQ_DC].y = (short)o->mean; q[IQ_DC].y2 = (short)o->mean;

    /* ---- edges ---- */
    int ned = 0;
    if (!flat && sw >= 6) ned = scan_edges(s, a0, a1, mid, imax(sw / 6, 1), ed);
    o->nedges = ned;
    const int cen = in->center * FX;

    /* period from the edges of one polarity */
    int P16 = 0;
    {
        int idx[MAXE], ivs[MAXE], ne = 0, niv = 0;
        for (int pass = 0; pass < 2 && niv < 1; pass++) {
            int d = pass == 0 ? 1 : -1; ne = 0; niv = 0;
            for (int i = 0; i < ned; i++) if (ed[i].dir == d) idx[ne++] = i;
            for (int i = 0; i + 1 < ne; i++) ivs[niv++] = ed[idx[i + 1]].pos - ed[idx[i]].pos;
        }
        if (niv >= 1) P16 = median_int(ivs, niv);
    }
    o->period_samples16 = P16;

    /* pulse widths (between consecutive edges) */
    static int wh[MAXE], wl[MAXE];
    int nwh = 0, nwl = 0;
    for (int i = 0; i + 1 < ned; i++) {
        int w2 = ed[i + 1].pos - ed[i].pos;
        if (ed[i].dir > 0) wh[nwh++] = w2; else wl[nwl++] = w2;
    }
    int WH = median_int(wh, nwh), WL = median_int(wl, nwl);
    int Wmin16 = nwh && nwl ? imin(WH, WL) : 0;

    /* ---- per edge: the pulse after it (length, droop) and the edge profile ---- */
    static struct { int e16, dir, L, droop_pm, droop_unc, ok; } E[MAXE / 2];
    static struct intg_prof scratch[2];
    struct intg_prof *pr[2] = {in->prof[0] ? in->prof[0] : &scratch[0], in->prof[1] ? in->prof[1] : &scratch[1]};
    if (!in->prof[0]) intg_prof_reset(&scratch[0]);
    if (!in->prof[1]) intg_prof_reset(&scratch[1]);
    int nE = 0, sigma100 = 30;
    for (int i = 0; i < ned && nE < MAXE / 2 && digital; i++) {
        int d = ed[i].dir, e = ed[i].pos / FX;
        int pb = i > 0 ? ed[i - 1].pos / FX : a0 + 1, nb = i + 1 < ned ? ed[i + 1].pos / FX : a1 - 2;
        int L = nb - e;
        E[nE].e16 = ed[i].pos; E[nE].dir = d; E[nE].L = L; E[nE].ok = L >= 24 && e + L <= a1 - 1 && e - 2 > a0; E[nE].droop_pm = 0; E[nE].droop_unc = 0x7FFFFFFF;
        if (e - pb >= 16 && L >= 16 && e - IP_PRE > a0 && e + 4 < a1) {
            struct intg_prof *pp = pr[d > 0 ? 0 : 1];
            int fr = ed[i].pos - e * FX, lastk = imin(e + IP_POST - 1, nb - imax(3, L / 6));
            if (pp->n >= 64) { for (int b2 = 0; b2 < IP_B; b2++) { pp->sum[b2] /= 2; pp->cnt[b2] /= 2; } pp->n /= 2; }
            for (int k = e - IP_PRE; k <= lastk; k++) {
                int t16 = FX * (k - e) - fr, tq = t16 >= 0 ? (t16 + 2) / 4 : -((-t16 + 1) / 4);
                int b2 = tq + 4 * IP_PRE;
                if (b2 < 0 || b2 >= IP_B) continue;
                pp->sum[b2] += s[k] * 100; pp->cnt[b2]++;
            }
            pp->n++;
        }
        nE++;
    }
    o->prof_n[0] = pr[0]->n; o->prof_n[1] = pr[1]->n;
    for (int i = 0; i < nE; i++) { int p = E[i].dir > 0 ? 0 : 1; if (!o->near_e16[p] || iabs(E[i].e16 - cen) < iabs(o->near_e16[p] - cen)) o->near_e16[p] = E[i].e16; }
    {
        struct nacc za = {0, 0, 0, 0, 0, 0};
        if (flat) noise_segment(s, a0 + 2, a1 - 3, 0, &za, 0);
        else for (int i = 0; i < nE; i++) { if (!E[i].ok) continue; int e = E[i].e16 / FX; noise_segment(s, e + E[i].L * 6 / 10, e + E[i].L - imax(3, E[i].L / 6), 0, &za, 0); }
        if (za.n > 40) sigma100 = (int)isqrt_ll(za.q / za.n);
    }
    for (int i = 0; i < nE; i++) {
        if (!E[i].ok) continue;
        int e = E[i].e16 / FX, L = E[i].L, d = E[i].dir, mg = imax(3, L / 6), da = e + L / 2, db = e + L - mg, dn = db - da + 1;
        if (dn < 8) continue;
        ll sx = 0, sy = 0, sxy = 0, sxx = 0;
        for (int k = da; k <= db; k++) { ll x = k - da; sx += x; sy += s[k]; sxy += x * s[k]; sxx += x * x; }
        ll dd = dn * sxx - sx * sx;
        ll slope1000 = dd ? (dn * sxy - sx * sy) * 1000 / dd : 0;
        E[i].droop_pm = (int)(-(slope1000 * (ll)L) * (d > 0 ? 1 : -1) / (ll)sw);
        E[i].droop_unc = (int)((ll)imax(sigma100, 30) * L * 10 / sw * isqrt_ll(12LL * 1000000LL * 1000000LL / ((ll)dn * dn * dn)) / 1000000);
    }

    /* ---- noise ---- */
    {
        struct nacc za = {0, 0, 1000000, -1000000, 0, 0};
        int have = 0;
        ll var100 = 0;                                                 /* total variance x10000 (counts^2 x 10^4) */
        if (flat || digital) {
            if (flat) noise_segment(s, a0 + 2, a1 - 3, (int)(5 * sigma100 + 200), &za, 1);
            else for (int i = 0; i < nE; i++) if (E[i].ok) { int e = E[i].e16 / FX; noise_segment(s, e + E[i].L * 6 / 10, e + E[i].L - imax(3, E[i].L / 6), 5 * sigma100 + 200, &za, 1); }
            if (za.n > 40) { var100 = za.q / za.n * (za.fac_num / za.n) / imax((int)(za.fac_num / za.n) - 1, 1); have = 1; }
        }
        if (!have && !flat && !digital) {
            int sg = noise_d4_x100(s, a0, a1);
            var100 = (ll)sg * sg; have = 1; za.mn = za.mx = 0;
            if (sg == 0) var100 = 0;
        }
        if (have) {
            ll v = var100 - 833;                                       /* minus the rounding to 8 bit: 1/12 count^2 = 833 x 1e-4 */
            int unres = v < 900;
            ll sg100 = unres ? 30 : isqrt_ll(v);
            q[IQ_NOISE].have = 1;
            q[IQ_NOISE].v = sg100 * uvc / 100;
            q[IQ_NOISE].aux = (int)sg100;
            q[IQ_NOISE].unc = (unsigned)(q[IQ_NOISE].v / 10 + uvc / 20);
            q[IQ_NOISE].flags = (unsigned char)(unres ? INTG_UNRES : 0);
            int pp100 = (za.mx > za.mn) ? za.mx - za.mn : 0;
            if (pp100 < 100 && !unres) pp100 = 100;
            q[IQ_NOISE].v2 = unres ? 100LL * uvc / 100 : (ll)pp100 * uvc / 100;
            q[IQ_NOISE].y = (short)o->mean; q[IQ_NOISE].y2 = (short)o->mean;
            q[IQ_NOISE].x0 = a0 * FX; q[IQ_NOISE].x1 = a1 * FX;
            if (flat) q[IQ_NOISE].grade = (unsigned char)g3(sg100, 100, 200);
            else q[IQ_NOISE].grade = (unsigned char)g3(sg100 * 1000 / ((ll)sw * 100), dig_thr ? 20 : 20, 50);
            sigma100 = (int)sg100;
            if (!flat && sw > 0 && !unres) {
                ll sig100 = digital ? (ll)sw * 50 : (ll)sw * 100 * 1000 / 2828;      /* signal rms x100: swing / 2 (square) or pk-pk / 2.828 (analog) */
                q[IQ_SNR].have = 1; q[IQ_SNR].v = db10(sig100, sg100); q[IQ_SNR].unc = 5;
                q[IQ_SNR].grade = (unsigned char)(q[IQ_SNR].v >= 340 ? IG_GOOD : q[IQ_SNR].v >= 260 ? IG_OK : IG_BAD);
            }
        }
    }

    /* ---- levels as quantities ---- */
    if (digital) {
        ll uh = (ll)(lvl_hi - in->pos) * uvc, ul = (ll)(lvl_lo - in->pos) * uvc;
        unsigned lu = (unsigned)(uvc / 2 + (ll)sigma100 * uvc / 400);
        q[IQ_HIGH].have = 1; q[IQ_HIGH].v = uh; q[IQ_HIGH].unc = lu; q[IQ_HIGH].grade = (unsigned char)grade_level(o->cls, 1, uh); q[IQ_HIGH].y = (short)lvl_hi; q[IQ_HIGH].y2 = (short)lvl_hi;
        q[IQ_LOW].have = 1; q[IQ_LOW].v = ul; q[IQ_LOW].unc = lu; q[IQ_LOW].grade = (unsigned char)grade_level(o->cls, 0, ul); q[IQ_LOW].y = (short)lvl_lo; q[IQ_LOW].y2 = (short)lvl_lo;
        q[IQ_HIGH].x0 = q[IQ_LOW].x0 = a0 * FX; q[IQ_HIGH].x1 = q[IQ_LOW].x1 = a1 * FX;
    }

    /* ---- rise / fall, overshoot, ring, settle from the edge profiles; droop from the pulses ---- */
    if (digital) {
        struct pm M[2];
        int got[2] = {0, 0};
        for (int p = 0; p < 2; p++) got[p] = intg_prof_measure(pr[p], p == 0 ? 1 : -1, p == 0 ? lvl_lo * 100 : lvl_hi * 100, sw, sigma100, &M[p]);
        for (int p = 0; p < 2; p++) {
            if (!got[p] || !M[p].tr16) continue;
            struct intg_q *r = &q[p == 0 ? IQ_RISE : IQ_FALL];
            r->have = 1;
            r->v = M[p].unres ? 3 * Ts : (ll)M[p].tr16 * Ts / FX;
            r->unc = (unsigned)(M[p].unres ? Ts : Ts / 4 + (ll)M[p].tr16 * Ts / FX / 20 / isqrt_ll((ll)pr[p]->n * 100) * 10);
            r->flags = (unsigned char)(M[p].unres ? INTG_UNRES : 0);
            if (pr[p]->n < 3) r->flags |= INTG_SINGLE;
            if (M[p].multi && M[p].tr16 < 3 * FX && !M[p].unres) r->flags |= INTG_EST;
            r->aux = pr[p]->n; r->aux2 = M[p].occ;
            r->y = (short)(p == 0 ? lvl_lo + sw / 10 : lvl_hi - sw / 10); r->y2 = (short)(p == 0 ? lvl_lo + sw * 9 / 10 : lvl_hi - sw * 9 / 10);
            { int bi = -1, bd = 1 << 30; for (int i = 0; i < nE; i++) if (E[i].dir == (p == 0 ? 1 : -1)) { int dd = iabs(E[i].e16 - cen); if (dd < bd) { bd = dd; bi = i; } }
              if (bi >= 0) { r->x0 = E[bi].e16 + (M[p].x10_16 - M[p].x50_16); r->x1 = E[bi].e16 + (M[p].x90_16 - M[p].x50_16); } }
            r->v2 = (ll)Wmin16 * Ts / FX;
            if (Wmin16 > 0) {
                ll ratio = (ll)(M[p].unres ? 3 * FX : M[p].tr16) * 1000 / Wmin16;
                r->grade = (unsigned char)(M[p].unres ? (ratio <= 50 ? IG_GOOD : IG_NA) : g3(ratio, 50, 200));
            }
        }
        if (q[IQ_RISE].have || q[IQ_FALL].have) {
            struct intg_q *a = &q[IQ_RISE], *b = &q[IQ_FALL];
            ll sl[2] = {0, 0}; int un = 0;
            for (int k = 0; k < 2; k++) { struct intg_q *r = k ? b : a; if (r->have && r->v > 0) { sl[k] = sw_uv * 800 / r->v; if (r->flags & INTG_UNRES) un = 1; } }
            q[IQ_SLEW].have = 1;
            q[IQ_SLEW].v = sl[0] && sl[1] ? (sl[0] > sl[1] ? sl[0] : sl[1]) : sl[0] ? sl[0] : sl[1];
            q[IQ_SLEW].v2 = sl[0] && sl[1] ? (sl[0] < sl[1] ? sl[0] : sl[1]) : q[IQ_SLEW].v;
            q[IQ_SLEW].flags = (unsigned char)(un ? INTG_UNRES : 0);
            q[IQ_SLEW].unc = (unsigned)(q[IQ_SLEW].v / 10 + 1);
            q[IQ_SLEW].grade = IG_NA;
            if (a->have && b->have && a->v > 0 && b->v > 0) {
                ll sl_ = a->v > b->v ? a->v : b->v, fa_ = a->v > b->v ? b->v : a->v;
                q[IQ_SLEW].aux2 = (int)(sl_ * 10 / fa_);
                q[IQ_SLEW].aux = a->v > b->v ? 0 : 1;
                if (!(a->flags & b->flags & INTG_UNRES)) q[IQ_SLEW].grade = (unsigned char)g3(q[IQ_SLEW].aux2, 20, 40);
                if ((a->flags | b->flags) & INTG_UNRES) q[IQ_SLEW].flags |= INTG_EST;
            }
        }
        for (int p = 0; p < 2; p++) {
            if (!got[p]) continue;
            struct intg_q *r = &q[p == 0 ? IQ_OVER : IQ_UNDER];
            r->have = 1;
            r->v = (ll)M[p].over * 1000 / ((ll)sw * 100);
            r->v2 = (ll)M[p].over * uvc / 100;
            ll ph = (ll)(M[p].occ >= 16 ? r->v / 20 : r->v / 5);
            r->unc = (unsigned)(500 / sw + 1 + (ll)M[p].sig_eff * 10 / sw + ph);
            r->aux = pr[p]->n;
            r->grade = (unsigned char)g3(r->v, dig_thr ? 50 : 30, dig_thr ? 150 : 100);
            int bi = -1, bd = 1 << 30; for (int i = 0; i < nE; i++) if (E[i].dir == (p == 0 ? 1 : -1)) { int dd = iabs(E[i].e16 - cen); if (dd < bd) { bd = dd; bi = i; } }
            if (bi >= 0) { r->x0 = r->x1 = E[bi].e16 + M[p].over_t16; r->y = (short)((p == 0 ? M[p].F : M[p].F) / 100 + (p == 0 ? 1 : -1) * M[p].over / 100); r->y2 = (short)(M[p].F / 100); }
        }
        {
            int bp = -1, bv = -1;
            for (int p = 0; p < 2; p++) if (got[p] && M[p].ring_a >= bv && M[p].ring_a > 0) { bv = M[p].ring_a; bp = p; }
            if (bp < 0) for (int p = 0; p < 2; p++) if (got[p]) { bp = p; bv = 0; break; }
            if (bp >= 0) {
                struct intg_q *r = &q[IQ_RING];
                r->have = 1; r->v = (ll)bv * 1000 / ((ll)sw * 100); r->aux = M[bp].nsw; r->aux2 = M[bp].zeta; r->aux = M[bp].nsw;
                r->unc = (unsigned)(500 / sw + 1 + (ll)M[bp].sig_eff * 10 / sw);
                if (bv > 0 && M[bp].half16 > 0) {
                    if (M[bp].half16 < 2 * FX && !(M[bp].occ >= 16)) r->flags |= INTG_UNDER;
                    else r->v2 = (ll)1000000000000000LL / (2 * (ll)M[bp].half16 * Ts / FX);
                } else if (bv > 0) r->flags |= INTG_UNDER;
                r->grade = (unsigned char)g3(r->v, dig_thr ? 30 : 20, dig_thr ? 100 : 60);
                int bi = -1, bd = 1 << 30; for (int i = 0; i < nE; i++) if (E[i].dir == (bp == 0 ? 1 : -1)) { int dd = iabs(E[i].e16 - cen); if (dd < bd) { bd = dd; bi = i; } }
                if (bi >= 0) { r->x0 = E[bi].e16 + M[bp].ring0_t16; r->x1 = E[bi].e16 + M[bp].ring1_t16; }
            }
        }
        {
            int sv = 0, nv = 0, nvv = 0;
            for (int p = 0; p < 2; p++) if (got[p]) { if (M[p].settle16 > sv) sv = M[p].settle16; nv++; nvv += M[p].never; }
            if (nv && Wmin16 > 0) {
                struct intg_q *r = &q[IQ_SETTLE];
                r->have = 1; r->v = (ll)sv * Ts / FX; r->v2 = (ll)Wmin16 * Ts / FX; r->unc = (unsigned)Ts / 2;
                if (nvv) { r->flags |= INTG_NEVER; r->grade = IG_BAD; }
                else r->grade = (unsigned char)g3((ll)sv * 1000 / Wmin16, 100, 300);
            }
        }
        {
            int dr[2][MAXE / 2], ndr[2] = {0, 0}; ll du[2] = {0, 0};
            for (int i = 0; i < nE; i++) if (E[i].ok && E[i].droop_unc != 0x7FFFFFFF) { int p = E[i].dir > 0 ? 0 : 1; if (ndr[p] < MAXE / 2) { dr[p][ndr[p]++] = E[i].droop_pm; du[p] += E[i].droop_unc; } }
            int bd = 0, bp = 0, have = 0; ll bu = 0;
            for (int p = 0; p < 2; p++) if (ndr[p] >= 1) { int m = median_int(dr[p], ndr[p]); if (!have || iabs(m) > iabs(bd)) { bd = m; bp = p; bu = du[p] / ndr[p]; have = 1; } }
            if (have) {
                struct intg_q *r = &q[IQ_DROOP];
                r->have = 1; r->v = bd; r->v2 = (ll)bd * sw_uv / 1000; r->aux = bp; r->unc = (unsigned)(bu > 0 && bu < 100000 ? bu : 1);
                r->grade = (unsigned char)g3(iabs(bd), 20, 50);
                r->x0 = a0 * FX; r->x1 = a1 * FX; r->y = (short)(bp ? lvl_lo : lvl_hi); r->y2 = r->y;
            }
        }
    }

    /* ---- duty cycle (edges, digital or analog) ---- */
    if (ned >= 3) {
        int dv[MAXE], nd = 0, hv[MAXE];
        for (int i = 0; i + 2 < ned && nd < MAXE; i++) {
            if (ed[i].dir > 0 && ed[i + 1].dir < 0 && ed[i + 2].dir > 0) { int per = ed[i + 2].pos - ed[i].pos; if (per > 0) { dv[nd] = (int)((ll)(ed[i + 1].pos - ed[i].pos) * 1000 / per); hv[nd++] = ed[i + 1].pos - ed[i].pos; } }
        }
        if (nd >= 1) {
            int dm = median_int(dv, nd), hm = median_int(hv, nd);
            struct intg_q *r = &q[IQ_DUTY];
            r->have = 1; r->v = dm; r->v2 = (ll)hm * Ts / FX; r->aux = nd;
            r->unc = (unsigned)(1 + (P16 > 0 ? 1000 * FX / 2 / P16 / FX : 0) / (nd > 1 ? 2 : 1));
            r->grade = dm >= 300 && dm <= 700 ? (unsigned char)g3(iabs(dm - 500), 30, 80) : IG_NA;
            r->x0 = ed[0].pos; r->x1 = ed[ned - 1].pos;
        }
    }

    /* ---- jitter: the edges of one polarity on a straight line (extra edges of glitches are left out) ---- */
    if (ned >= 8 && P16 >= 8 * FX) {
        static int pk_[MAXE], py_[MAXE];
        int bm = 0, dirb = 1;
        for (int d = 1; d >= -1; d -= 2) {
            int pos[MAXE], np = 0, k_[MAXE];
            for (int i = 0; i < ned; i++) if (ed[i].dir == d) pos[np++] = ed[i].pos;
            if (np < 8) continue;
            int m = 0;
            for (int i = 0; i < np; i++) {
                ll dt = pos[i] - pos[0];
                int k = (int)((dt + P16 / 2) / P16);
                int off = (int)(dt - (ll)k * P16);
                if (iabs(off) * 100 > P16 * 25) continue;
                if (m && k_[m - 1] == k) continue;
                k_[m] = k; pos[m] = pos[i]; m++;
            }
            if (m > bm) { bm = m; dirb = d; for (int i = 0; i < m; i++) { pk_[i] = k_[i]; py_[i] = pos[i]; } }
        }
        if (bm >= 8) {
            const int m = bm;
            ll rms_x = 0, rmn = 0, rmx = 0, b1000 = 0, a1000 = 0;
            for (int pass = 0; pass < 2; pass++) {
                ll sx = 0, sy = 0, sxy = 0, sxx = 0; int cn = 0;
                static unsigned char use[MAXE];
                for (int i = 0; i < m; i++) {
                    ll y = py_[i] - py_[0];
                    use[i] = 1;
                    if (pass && labs_(y * 1000 - a1000 - b1000 * pk_[i]) > 4 * rms_x + 2000) { use[i] = 0; continue; }
                    sx += pk_[i]; sy += y; sxy += (ll)pk_[i] * y; sxx += (ll)pk_[i] * pk_[i]; cn++;
                }
                ll dd = cn * sxx - sx * sx;
                if (cn < 6 || !dd) break;
                b1000 = (cn * sxy - sx * sy) * 1000 / dd;
                a1000 = (sy * 1000 - b1000 * sx) / cn;
                ll rq = 0; rmn = 1LL << 60; rmx = -(1LL << 60);
                for (int i = 0; i < m; i++) { if (!use[i]) continue; ll r = (ll)(py_[i] - py_[0]) * 1000 - a1000 - b1000 * pk_[i]; rq += r * r; if (r < rmn) rmn = r; if (r > rmx) rmx = r; }
                rms_x = isqrt_ll(rq / (cn > 2 ? cn - 2 : 1));
            }
            int trs = 0;
            { const struct intg_q *rr = dirb > 0 ? &q[IQ_RISE] : &q[IQ_FALL]; if (rr->have && !(rr->flags & INTG_UNRES) && Ts) trs = (int)(rr->v * FX / Ts); }
            ll slope1000;
            if (digital && trs >= 3 * FX) slope1000 = (ll)sw * 12800 / trs;
            else if (digital) slope1000 = (ll)sw * 1000;
            else slope1000 = (ll)sw * 3141 * FX / P16;
            if (slope1000 < 1) slope1000 = 1;
            ll fl_x = (ll)sigma100 * 160000 / slope1000;                /* noise / slope, 1/16 sample x 1000 */
            ll q_x = trs >= 3 * FX ? 800 : trs >= 2 * FX ? 2400 : 4640; /* the sampling of the edge: 0.05 / 0.15 / 0.29 sample */
            ll floor2 = fl_x * fl_x + q_x * q_x, meas2 = rms_x * rms_x;
            struct intg_q *r = &q[IQ_JITTER];
            r->have = 1; r->aux = m;
            ll P_ps = (ll)P16 * Ts / FX;
            if (meas2 > floor2 * 2) {
                ll jr = isqrt_ll(meas2 - floor2);
                r->v = jr * Ts / FX / 1000;
                r->v2 = (rmx - rmn) * Ts / FX / 1000;
                r->unc = (unsigned)(r->v / isqrt_ll(2 * (ll)m) + Ts / 40);
            } else {
                r->v = isqrt_ll(floor2 * 2) * Ts / FX / 1000; r->v2 = r->v * 4; r->flags |= INTG_UNRES; r->unc = (unsigned)(Ts / 10);
            }
            r->aux2 = P_ps > 0 ? (int)(r->v * 1000 / P_ps) : 0;
            r->grade = (unsigned char)g3(r->aux2, 10, 30);
            if ((r->flags & INTG_UNRES) && r->grade != IG_GOOD) r->grade = IG_NA;
            r->x0 = py_[0]; r->x1 = py_[m - 1];
        }
    }

    /* ---- glitches and runts (digital) ---- */
    if (digital && ned >= 2) {
        int ng = 0, nr = 0, narrow_w = 0, gx = 0, gy = 0;
        /* plateau glitches: a pulse far narrower than both neighbours (a clock pulse has neighbours of its own size, a ring pulse a short one next to it) */
        for (int i = 0; i + 1 < ned; i++) {
            int w = ed[i + 1].pos - ed[i].pos;
            int wp = i > 0 ? ed[i].pos - ed[i - 1].pos : ed[0].pos - a0 * FX;
            int wn = i + 2 < ned ? ed[i + 2].pos - ed[i + 1].pos : a1 * FX - ed[i + 1].pos;
            if (!(w * 5 < wp && w * 5 < wn) || wp < 8 * FX) continue;
            ng++;
            int pol = ed[i].dir > 0 ? 1 : 0;
            int x0 = ed[i].pos / FX, x1 = ed[i + 1].pos / FX + 1, ext = pol ? -127 : 127;
            for (int k = x0; k <= x1 && k < a1; k++) { if (pol ? s[k] > ext : s[k] < ext) ext = s[k]; }
            if (o->ngl < IG_MAXGL) {
                struct intg_gl *g = &o->gl[o->ngl++];
                g->delay_ps = (ll)wp * Ts / FX; g->width_ps = (ll)w * Ts / FX; g->dir = pol ? 1 : -1; g->x16 = ed[i].pos;
                g->amp_c = pol ? ext - lvl_lo : lvl_hi - ext;
            }
            if (!narrow_w || w < narrow_w) { narrow_w = w; gx = ed[i].pos; gy = pol ? lvl_lo : lvl_hi; }
        }
        /* runts: an excursion that returns without reaching the other level */
        int a20 = lvl_lo * 100 + sw * 20, a80 = lvl_lo * 100 + sw * 80, a35 = lvl_lo * 100 + sw * 35, a65 = lvl_lo * 100 + sw * 65, a10 = lvl_lo * 100 + sw * 10, a90 = lvl_lo * 100 + sw * 90;
        int st_ = s[a0] * 100 >= lvl_lo * 100 + sw * 50 ? 1 : 0, exc = 0, last_tr = a0, ex_start = 0, ex_pk = 0, worst = 0, rx = 0;
        int Wp_ = imax(imin(WH ? WH : 100 * FX, WL ? WL : 100 * FX) / FX, 40), post = imax(12, Wp_ / 4);
        if (q[IQ_SETTLE].have) post = imax(post, (int)(q[IQ_SETTLE].v / Ts * 3 / 2));
        for (int i = a0; i < a1; i++) {
            int v = s[i] * 100;
            if (st_ == 0) {
                if (v >= a80) { st_ = 1; exc = 0; last_tr = i; continue; }
                if (!exc && v > a20) { exc = 1; ex_start = i; ex_pk = v; }
                if (exc) {
                    if (v > ex_pk) ex_pk = v;
                    if (v < a10) { if (ex_pk >= a35 && ex_start - last_tr >= post) { nr++; int pm = (ex_pk - lvl_lo * 100) * 1000 / (sw * 100); if (pm > worst) { worst = pm; rx = ex_start * FX; } } exc = 0; }
                }
            } else {
                if (v <= a20) { st_ = 0; exc = 0; last_tr = i; continue; }
                if (!exc && v < a80) { exc = 1; ex_start = i; ex_pk = v; }
                if (exc) {
                    if (v < ex_pk) ex_pk = v;
                    if (v > a90) { if (ex_pk <= a65 && ex_start - last_tr >= post) { nr++; int pm = (lvl_hi * 100 - ex_pk) * 1000 / (sw * 100); if (pm > worst) { worst = pm; rx = ex_start * FX; } } exc = 0; }
                }
            }
        }
        struct intg_q *r = &q[IQ_GLITCH];
        r->have = 1; r->v = ng + nr; r->aux = ng; r->aux2 = nr; r->v2 = (ll)narrow_w * Ts / FX; r->y = (short)worst; r->unc = 0;
        r->grade = (unsigned char)(r->v == 0 ? IG_GOOD : r->v == 1 ? IG_OK : IG_BAD);
        if (ng) { r->x0 = gx; r->x1 = gx + narrow_w; r->y2 = (short)gy; } else if (nr) { r->x0 = rx; r->x1 = rx + 4 * FX; r->y2 = (short)lvl_hi; }
    }

    /* ---- crosstalk: the other channel's edges stacked on this channel ---- */
    if (in->other && !digital) {
        const signed char *so = in->other;
        static unsigned ho[256];
        for (int i = 0; i < 256; i++) ho[i] = 0;
        for (int i = a0; i < a1; i++) ho[so[i] + 128]++;
        unsigned l2 = (unsigned)n / 200, ac = 0;
        int olo = 0, ohi = 255;
        for (int i = 0; i < 256; i++) { ac += ho[i]; if (ac > l2) { olo = i; break; } }
        ac = 0;
        for (int i = 255; i >= 0; i--) { ac += ho[i]; if (ac > l2) { ohi = i; break; } }
        olo -= 128; ohi -= 128;
        int opp = in->other_pp ? in->other_pp : ohi - olo;
        ll uvo = in->uvc_other ? in->uvc_other : uvc;
        ll agg_uv = (ll)opp * uvo, vic_uv = (ll)o->pp * uvc;
        if (opp >= 20 && vic_uv * 4 <= agg_uv) {
            int neo = scan_edges(so, a0, a1, (olo + ohi) / 2, imax(opp / 6, 1), eo);
            int use = 0;
            ll acc_[24];
            for (int k = 0; k < 24; k++) acc_[k] = 0;
            for (int i = 0; i < neo; i++) {
                int i0 = eo[i].pos / FX;
                if (i0 - 18 < a0 || i0 + 22 >= a1) continue;
                if (use >= 64) break;
                ll base = 0;
                for (int k = -16; k <= -5; k++) base += s[i0 + k];
                base = base * 100 / 12;
                for (int k = -3; k < 21; k++) acc_[k + 3] += (ll)eo[i].dir * ((ll)s[i0 + k] * 100 - base);
                use++;
            }
            if (use >= 4) {
                int pk_k = 0; ll pkv = 0;
                for (int k = 0; k < 24; k++) { ll v = acc_[k] / use; if (labs_(v) > pkv) { pkv = labs_(v); pk_k = k - 3; } }
                ll sg = imax(sigma100, 30);
                ll sig_avg = sg * 1060 / 1000 / isqrt_ll((ll)use * 100) * 10;      /* sigma / sqrt(n) x1.03, x100 counts */
                struct intg_q *r = &q[IQ_XTALK];
                r->have = 1; r->aux = pk_k; r->x0 = eo[0].pos; r->x1 = eo[neo - 1].pos; r->flags = INTG_NS;
                ll thr = imax((int)(sig_avg * 3), 40);
                if (pkv >= thr) {
                    r->flags = 0;
                    r->v2 = pkv * uvc / 100;
                    r->v = r->v2 * 1000 / agg_uv;
                    r->unc = (unsigned)(sig_avg * uvc / 100 * 1000 / agg_uv + 1);
                } else {
                    r->v2 = thr * uvc / 100; r->v = r->v2 * 1000 / agg_uv; r->flags |= INTG_UNRES; r->unc = 0;
                }
                r->grade = (unsigned char)g3(r->v, 30, 100);
                if ((r->flags & INTG_UNRES) && r->grade != IG_GOOD) r->grade = IG_NA;
            }
        }
    }

    /* ---- hum: slow time bases only ---- */
    if (in->want_hum && in->period_ns <= 4000000u) {
        int m = in->period_ns < 1000000u ? (int)(1000000u / in->period_ns) : 1;
        int N = n / m;
        ll Td = (ll)N * m * in->period_ns;
        int f0ok = 1;
        if (!flat) {
            if (P16 <= 0) f0ok = 0;
            else { ll f0 = 1000000000LL * FX / ((ll)P16 * in->period_ns); if (f0 < 600) f0ok = 0; }
        }
        if (Td >= 40000000LL && N >= 60 && N <= 3300 && f0ok) {
            static int x[3300];
            ll sx = 0;
            for (int i = 0; i < N; i++) { int sm = 0; for (int k = 0; k < m; k++) sm += s[a0 + i * m + k]; x[i] = sm; sx += sm; }
            int mn = (int)(sx / N);
            for (int i = 0; i < N; i++) x[i] -= mn;
            ll tsd = (ll)in->period_ns * m;
            int best = 0, bf = 0;
            for (int f1 = 50; f1 <= 60; f1 += 10) {
                int a1_ = hum_amp16(x, N, tsd, f1), a2_ = hum_amp16(x, N, tsd, 2 * f1);
                ll tot = isqrt_ll((ll)a1_ * a1_ + (ll)a2_ * a2_);
                if (tot > best) { best = (int)tot; bf = f1; }
            }
            ll amp16 = best / m;
            ll swh = imax(sw, 25);
            ll thr16 = imax(4, 5 * (ll)sigma100 * 16 / 100 * isqrt_ll(8000000LL / (3 * (ll)N)) / 1000);
            struct intg_q *r = &q[IQ_HUM];
            r->have = 1;
            ll amp_uv = amp16 * uvc / 16;
            if (amp16 >= thr16) {
                r->v = amp_uv; r->v2 = Td < 100000000LL ? 0 : (ll)bf * 1000; r->unc = (unsigned)(uvc / 16 + 1);
                r->aux = (int)(amp16 * 1000 / 16 / swh);
                r->grade = (unsigned char)g3(r->aux, 20, 50);
            } else {
                r->v = thr16 * uvc / 16; r->v2 = 0; r->aux = (int)(thr16 * 1000 / 16 / swh); r->flags |= INTG_UNRES | INTG_NS; r->unc = 0;
                r->grade = r->aux <= 20 ? IG_GOOD : IG_NA;
            }
            r->x0 = a0 * FX; r->x1 = a1 * FX;
        }
    }

    /* ---- overall ---- */
    int worst = IG_NA, nok = 0;
    for (int k = 0; k < IQ_NQ; k++) {
        if (!q[k].have || q[k].grade == IG_NA) continue;
        nok++;
        if (q[k].grade > worst) worst = q[k].grade;
        if (q[k].grade == IG_GOOD && worst == IG_NA) worst = IG_GOOD;
    }
    (void)nok;
    o->grade = worst;
}

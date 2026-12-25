/* detect.c: signal and bus recognition on the device. C port of tools/analysis (signal.py, classify.py, uart.py, can.py,
 * dmx.py, i2c.py, spi.py, ws2812.py, onewire.py, buses.py, assist.py card ranking, autodet.py card_score).
 *
 * Conventions: time in 1/256 sample ("Q8", int), levels in counts (doubled where a ".5" matters: lo2, hi2, mid2), everything else in
 * per mille or percent. No float, no libc (memset only, from platform_arm.c). Memory is static (struct work, ~130 KB); not re-entrant.
 * The decoders work on the interpolated edge list, not on the samples. */
#include "detect.h"
#pragma GCC optimize("O2")                 /* speed over size */

typedef long long i64;
typedef unsigned long long u64;
void *memset(void *d, int c, __SIZE_TYPE__ n);

#define Q 256
#define NQ (DET_N * Q)
#define MAXE 1024                /* edges per channel; more means noise: the channel is not decoded */
#define MIN_SWING 20


/* Scratch pool: arrays that live only inside one function. SCRATCH at the top of the function releases them on every return path
 * (cleanup attribute); the deepest nesting (WS2812 decoder, glitch search) needs about 8 arrays of MAXE. */
#define POOL_N (12 * MAXE)
static int pool[POOL_N];
static int pool_top;
static void pool_restore(int *m) { pool_top = *m; }
#define SCRATCH int pool_mark_ __attribute__((cleanup(pool_restore))) = pool_top
static int *pool_alloc(int n)
{
    if (pool_top + n > POOL_N) return pool + POOL_N - n;                 /* not reached with the sizes used; keeps the memory valid */
    int *p = pool + pool_top;
    pool_top += n;
    return p;
}

/* helpers */
static int iabs(int a) { return a < 0 ? -a : a; }
static int imin(int a, int b) { return a < b ? a : b; }
static int imax(int a, int b) { return a > b ? a : b; }
static int iclamp(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

static unsigned isqrt64(u64 v)
{
    u64 r = 0, b = 1ULL << 62;
    while (b > v) b >>= 2;
    while (b) {
        if (v >= r + b) { v -= r + b; r = (r >> 1) + b; } else r >>= 1;
        b >>= 2;
    }
    return (unsigned)r;
}

static void isort(int *a, int n)
{
    for (int gap = n / 2; gap > 0; gap /= 2)
        for (int i = gap; i < n; i++) {
            int v = a[i], j = i;
            for (; j >= gap && a[j - gap] > v; j -= gap) a[j] = a[j - gap];
            a[j] = v;
        }
}

static int median_sorted(const int *a, int n) { return !n ? 0 : (n & 1) ? a[n / 2] : (a[n / 2 - 1] + a[n / 2]) / 2; }

/* numpy.percentile (linear interpolation) of a sorted array, pct in 0..100 */
static int pctl(const int *a, int n, int pct)
{
    if (n <= 0) return 0;
    i64 pos = (i64)(n - 1) * pct;
    int lo = (int)(pos / 100), fr = (int)(pos % 100);
    if (lo + 1 >= n) return a[n - 1];
    return a[lo] + (int)(((i64)(a[lo + 1] - a[lo]) * fr) / 100);
}

/* mean and (population) standard deviation of n values */
static void mean_sd(const int *a, int n, int *mean, int *sd)
{
    if (n <= 0) { *mean = 0; *sd = 0; return; }
    i64 s = 0;
    for (int i = 0; i < n; i++) s += a[i];
    int m = (int)(s / n);
    u64 q = 0;
    for (int i = 0; i < n; i++) { i64 d = a[i] - m; q += (u64)(d * d); }
    *mean = m;
    *sd = (int)isqrt64(q / (u64)n);
}

/* text */
struct sb { char *p; int n, cap; };
static void sb_init(struct sb *s, char *b, int cap) { s->p = b; s->n = 0; s->cap = cap; b[0] = 0; }
static void sb_c(struct sb *s, char c) { if (s->n < s->cap - 1) { s->p[s->n++] = c; s->p[s->n] = 0; } }
static void sb_s(struct sb *s, const char *t) { while (*t) sb_c(s, *t++); }
static void sb_u(struct sb *s, u64 v)
{
    char t[24];
    int k = 0;
    do { t[k++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (k) sb_c(s, t[--k]);
}
static void sb_x(struct sb *s, unsigned v, int digits)
{
    static const char hx[] = "0123456789ABCDEF";
    int started = 0;
    for (int sh = 28; sh >= 0; sh -= 4) {
        int d = (int)((v >> sh) & 15);
        if (d || started || sh / 4 < digits) { sb_c(s, hx[d]); started = 1; }
    }
}
/* v1000 / 1000 with up to 3 decimals, trailing zeros removed */
static void sb_milli(struct sb *s, u64 v1000)
{
    sb_u(s, v1000 / 1000);
    unsigned f = (unsigned)(v1000 % 1000);
    if (f) {
        sb_c(s, '.');
        char d[3] = {(char)('0' + f / 100), (char)('0' + f / 10 % 10), (char)('0' + f % 10)};
        int k = 3;
        while (k > 1 && d[k - 1] == '0') k--;
        for (int i = 0; i < k; i++) sb_c(s, d[i]);
    }
}
static void sb_rate(struct sb *s, unsigned bps)         /* "500 kbit/s", "83.333 kbit/s", "1 Mbit/s" */
{
    if (bps >= 1000000) { sb_milli(s, bps / 1000); sb_s(s, " Mbit/s"); }
    else if (bps >= 1000) { sb_milli(s, bps); sb_s(s, " kbit/s"); }
    else { sb_u(s, bps); sb_s(s, " bit/s"); }
}
static void sb_freq(struct sb *s, unsigned long long hz)   /* "10 kHz", "1.5 MHz", "50 Hz" */
{
    if (hz >= 1000000) { sb_milli(s, hz / 1000); sb_s(s, " MHz"); }
    else if (hz >= 1000) { sb_milli(s, hz); sb_s(s, " kHz"); }
    else { sb_u(s, hz); sb_s(s, " Hz"); }
}
static void sb_time_ns(struct sb *s, u64 ns)
{
    if (ns >= 1000000) { sb_milli(s, ns / 1000); sb_s(s, " ms"); }
    else if (ns >= 1000) { sb_milli(s, ns); sb_s(s, " us"); }
    else { sb_u(s, ns); sb_s(s, " ns"); }
}
static void sb_text_byte(struct sb *s, int b)
{
    if (b >= 32 && b < 127) sb_c(s, (char)b);
    else if (b == 10) sb_s(s, "\\n");
    else if (b == 13) sb_s(s, "\\r");
    else if (b == 9) sb_s(s, "\\t");
    else if (b == 0) sb_s(s, "\\0");
    else { sb_s(s, "\\x"); sb_x(s, (unsigned)b, 2); }
}

static int strcmp_s(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a != *b; }

/* timebase */
unsigned detect_period_ns(int tb)
{
    static const unsigned m[3] = {1, 2, 4};
    u64 ps = 2000ULL * m[tb % 3];
    for (int i = 0; i < tb / 3; i++) ps *= 10;
    return (unsigned)(ps / 2000000ULL) * 10u;
}

/* channel preparation */
struct edges { int n, init; int t[MAXE]; };     /* crossing times Q8; edge k is rising iff !(init ^ (k & 1)) */

struct chan {
    short raw[DET_N];
    short x[DET_N];                             /* despiked */
    int period_ns;
    int have;                                   /* data present */
    int lo2, hi2, mid2, swing2;                 /* levels, twice the count value */
    int noise16;                                /* noise rms in 1/16 count */
    int bimodal, usable;
    int p995;                                   /* 99.5 % .. 0.5 % range in counts */
    int edge_ok;                                /* edge list complete (not more than MAXE edges) */
    int clipped_permille;
    struct edges e;
    int grid_state;                             /* 0 not computed, 1 valid, -1 none */
    int grid_T, grid_res, grid_n;               /* bit grid: Q8 samples, residual permille of T */
};

struct wave { int init, ne, hint, lo, hi; const int *t; };      /* lo / hi: t[hint - 1] and t[hint] (cached bounds of the last answer) */

static void w_set(struct wave *w, int k)
{
    w->hint = k;
    w->lo = k > 0 ? w->t[k - 1] : -0x7FFFFFFF;
    w->hi = k < w->ne ? w->t[k] : 0x7FFFFFFF;
}
static void wave_of(struct wave *w, const struct edges *e, int flip) { w->init = e->init ^ flip; w->ne = e->n; w->t = e->t; w_set(w, 0); }
static int w_rising(const struct wave *w, int k) { return !(w->init ^ (k & 1)); }

/* number of edges with t_k <= t (strict = 0) or t_k < t (strict = 1); the last answer and its neighbours are tried before the binary search */
static int w_cnt(struct wave *w, int t, int strict)
{
    int n = w->ne;
#define W_IN(lo_, hi_) (strict ? ((lo_) < t && t <= (hi_)) : ((lo_) <= t && t < (hi_)))
    if (W_IN(w->lo, w->hi)) return w->hint;
    int k = w->hint;
    if (t >= w->hi) {                                                    /* forward: a few edges, then give up */
        for (int i = 0; i < 6 && k < n; i++, k++) if (strict ? w->t[k] >= t : w->t[k] > t) { w_set(w, k); return k; }
        if (k >= n) { w_set(w, n); return n; }
    } else {                                                             /* backward */
        for (int i = 0; i < 6 && k > 0; i++, k--) if (strict ? w->t[k - 1] < t : w->t[k - 1] <= t) { w_set(w, k); return k; }
        if (k <= 0) { w_set(w, 0); return 0; }
    }
    int lo = 0, hi = n;
    while (lo < hi) {
        int m = (lo + hi) / 2;
        if (strict ? w->t[m] < t : w->t[m] <= t) lo = m + 1; else hi = m;
    }
    w_set(w, lo);
    return lo;
#undef W_IN
}
static int w_lvl(struct wave *w, int t) { return w->init ^ (w_cnt(w, t, 0) & 1); }
/* index of the first edge after t (or at / after t if inclusive) with the given polarity (-1 = any), -1 if none */
static int w_edge_after(struct wave *w, int t, int rising, int inclusive)
{
    int k = w_cnt(w, t, inclusive);
    for (; k < w->ne; k++) if (rising < 0 || w_rising(w, k) == rising) return k;
    return -1;
}

/* longest constant run of a wave over the record: level and length (Q8) */
static int w_longest(const struct edges *e, int *len)
{
    int best = e->n ? e->t[0] : NQ, lvl = e->init;
    for (int k = 0; k < e->n; k++) {
        int a = e->t[k], b = k + 1 < e->n ? e->t[k + 1] : NQ;
        if (b - a > best) { best = b - a; lvl = e->init ^ ((k + 1) & 1); }
    }
    if (len) *len = best;
    return lvl;
}

/* noise: 4th difference, median absolute deviation (docs: signal.noise_rms), result in 1/16 count */
static int noise_rms16(const short *x, int n)
{
    static unsigned short h[4001];
    if (n < 8) return 0;
    memset(h, 0, sizeof h);
    int m = n - 4;
    int a = x[0], b = x[1], c = x[2], d = x[3];
    for (int i = 0; i < m; i++) {
        int e = x[i + 4], dd = a - 4 * b + 6 * c - 4 * d + e;
        h[iclamp(dd, -2000, 2000) + 2000]++;
        a = b; b = c; c = d; d = e;
    }
    int acc = 0, med = 0, want = (m - 1) / 2;
    for (int i = 0; i < 4001; i++) { acc += h[i]; if (acc > want) { med = i - 2000; break; } }
    memset(h, 0, sizeof h);
    a = x[0]; b = x[1]; c = x[2]; d = x[3];
    for (int i = 0; i < m; i++) {
        int e = x[i + 4], dd = a - 4 * b + 6 * c - 4 * d + e;
        h[iclamp(iabs(dd - med), 0, 2000)]++;
        a = b; b = c; c = d; d = e;
    }
    acc = 0;
    int mad = 0;
    for (int i = 0; i <= 2000; i++) { acc += h[i]; if (acc > want) { mad = i; break; } }
    return mad * 2835 / 1000;                                   /* 1.4826 / sqrt(70) * 16 */
}

/* Single-sample outliers between two agreeing neighbours (a plateau with one wrong sample) are removed; a one-sample extremum
 * beside an edge (neighbours far apart) is real and stays (a median of three would destroy 1 MHz clock troughs). */
static void despike(const short *in, short *out, int n)
{
    int a = in[0], b = in[1];
    out[0] = (short)a;
    for (int i = 1; i + 1 < n; i++) {
        int c = in[i + 1];
        int lo = a < c ? a : c, hi = a < c ? c : a;
        int dev = imin(iabs(b - a), iabs(b - c));
        out[i] = (short)(((b > hi || b < lo) && iabs(a - c) <= imax(dev / 2, 3)) ? iclamp(b, lo, hi) : b);
        a = b; b = c;
    }
    out[n - 1] = in[n - 1];
}

static int hist_rank(const unsigned short *h, int rank)          /* value (-128..127) of the sample with this rank */
{
    int acc = 0;
    for (int i = 0; i < 256; i++) { acc += h[i]; if (acc > rank) return i - 128; }
    return 127;
}
static int hist_pctl2(const unsigned short *h, int n, int permille)   /* percentile x2, linear interpolation */
{
    i64 pos = (i64)(n - 1) * permille;
    int lo = (int)(pos / 1000), fr = (int)(pos % 1000);
    int a = hist_rank(h, lo), b = lo + 1 < n ? hist_rank(h, lo + 1) : a;
    return 2 * a + (b - a) * 2 * fr / 1000;
}
static int hist_window_median2(const unsigned short *h, int a, int b)    /* 2 x median of the samples with bin a..b */
{
    a = imax(a, 0); b = imin(b, 255);
    int cnt = 0;
    for (int i = a; i <= b; i++) cnt += h[i];
    if (!cnt) return 0;
    int acc = 0, v1 = 0, v2 = 0, w1 = (cnt - 1) / 2, w2 = cnt / 2;
    for (int i = a; i <= b; i++) {
        int before = acc;
        acc += h[i];
        if (before <= w1 && acc > w1) v1 = i - 128;
        if (before <= w2 && acc > w2) { v2 = i - 128; break; }
    }
    return v1 + v2;
}

/* 2 x median of the (true, unclipped) samples whose clipped histogram bin lies in a..b (differential channels exceed +-127) */
static int window_median2(const short *x, int a, int b)
{
    static unsigned short h[512];
    a = imax(a, 0); b = imin(b, 255);
    memset(h, 0, sizeof h);
    int cnt = 0;
    for (int i = 0; i < DET_N; i++) {
        int bin = iclamp(x[i] + 128, 0, 255);
        if (bin >= a && bin <= b) { h[iclamp(x[i] + 256, 0, 511)]++; cnt++; }
    }
    if (!cnt) return 0;
    int acc = 0, v1 = 0, v2 = 0, w1 = (cnt - 1) / 2, w2 = cnt / 2;
    for (int i = 0; i < 512; i++) {
        int before = acc;
        acc += h[i];
        if (before <= w1 && acc > w1) v1 = i - 256;
        if (before <= w2 && acc > w2) { v2 = i - 256; break; }
    }
    return v1 + v2;
}

static void find_levels(struct chan *c)
{
    static unsigned short hist[256];
    static int sm[256];
    int n = DET_N;
    memset(hist, 0, sizeof hist);
    int wide = 0;
    for (int i = 0; i < n; i++) { int v = c->x[i] + 128; if ((unsigned)v > 255u) { wide = 1; v = iclamp(v, 0, 255); } hist[v]++; }
    for (int i = 0; i < 256; i++) {
        int s = 0;
        for (int k = -2; k <= 2; k++) if (i + k >= 0 && i + k < 256) s += hist[i + k];
        sm[i] = s;
    }
    int p1 = 0;
    for (int i = 1; i < 256; i++) if (sm[i] > sm[p1]) p1 = i;
    int half = imax(4, (c->noise16 * 5 + 16) / 32);
    int sep = imax(20, 2 * half + 1);
    int p2 = 0, best = 0;
    for (int i = 0; i < 256; i++) if (iabs(i - p1) >= sep && sm[i] > best) { best = sm[i]; p2 = i; }
    int lo_p = imin(p1, p2), hi_p = imax(p1, p2);
    int f_lo = 0, f_hi = 0;
    for (int i = imax(0, lo_p - half); i <= imin(255, lo_p + half); i++) f_lo += hist[i];
    for (int i = imax(0, hi_p - half); i <= imin(255, hi_p + half); i++) f_hi += hist[i];
    c->bimodal = best > 0 && (f_lo + f_hi) * 100 >= 55 * n && imin(f_lo, f_hi) * 1000 >= 5 * n;
    if (c->bimodal) {
        if (wide) {                                              /* differential channel: medians of the true values, not of the clipped bins */
            c->lo2 = window_median2(c->x, lo_p - half - 2, lo_p + half + 2);
            c->hi2 = window_median2(c->x, hi_p - half - 2, hi_p + half + 2);
        } else {
            c->lo2 = hist_window_median2(hist, lo_p - half - 2, lo_p + half + 2);
            c->hi2 = hist_window_median2(hist, hi_p - half - 2, hi_p + half + 2);
        }
    } else {
        c->lo2 = hist_pctl2(hist, n, 10);
        c->hi2 = hist_pctl2(hist, n, 990);
    }
    c->mid2 = (c->lo2 + c->hi2) / 2;
    c->swing2 = c->hi2 - c->lo2;
    c->usable = c->swing2 >= 2 * MIN_SWING;
    c->p995 = (hist_pctl2(hist, n, 995) - hist_pctl2(hist, n, 5)) / 2;
}

/* Schmitt trigger (hysteresis band 16 % of the swing, at least 3 sigma) and sub-sample mid-level crossings */
static void make_edges(const struct chan *c, struct edges *e, int *edge_ok, int hyst_permille, int min_noise)
{
    const short *x = c->x;
    e->n = 0; e->init = 0; *edge_ok = 1;
    if (c->swing2 < 8) return;
    int half2 = (int)((i64)c->swing2 * hyst_permille / 2000);
    if (min_noise) half2 = imax(half2, 3 * c->noise16 / 8);
    half2 = imin(half2, c->swing2 * 9 / 20);
    int th_hi = c->mid2 + half2, th_lo = c->mid2 - half2, mid2 = c->mid2;
    int state = 0, seen = 0, last = -1;
    for (int i = 0; i < DET_N; i++) {
        int v2 = 2 * x[i], ns = state;
        if (v2 > th_hi) { ns = 1; seen = 1; }
        else if (v2 < th_lo) { ns = 0; seen = 1; }
        else if (!seen) ns = v2 > mid2;
        if (i == 0) { e->init = ns; state = ns; continue; }
        if (ns == state) continue;
        state = ns;
        int j = i - 1, steps = 0, ok;
        if (ns) {
            while (j > 0 && 2 * x[j] >= mid2 && steps < 64) { j--; steps++; }
            ok = 2 * x[j] < mid2 && mid2 <= 2 * x[j + 1];
        } else {
            while (j > 0 && 2 * x[j] <= mid2 && steps < 64) { j--; steps++; }
            ok = 2 * x[j] > mid2 && mid2 >= 2 * x[j + 1];
        }
        int t;
        if (ok && x[j + 1] != x[j]) t = j * Q + ((mid2 - 2 * x[j]) * Q) / (2 * (x[j + 1] - x[j]));
        else t = i * Q - Q / 2;
        if (t < last) t = last;                                   /* keep the list ordered */
        last = t;
        if (e->n >= MAXE) { *edge_ok = 0; return; }
        e->t[e->n++] = t;
    }
}

static void find_edges(struct chan *c) { make_edges(c, &c->e, &c->edge_ok, 160, 1); }

static void chan_prepare(struct chan *c, int period_ns)
{
    c->period_ns = period_ns;
    c->grid_state = 0;
    c->noise16 = noise_rms16(c->raw, DET_N);
    despike(c->raw, c->x, DET_N);
    find_levels(c);
    find_edges(c);
    int clip = 0;
    for (int i = 0; i < DET_N; i++) if (c->raw[i] >= 127 || c->raw[i] <= -127) clip++;
    c->clipped_permille = clip * 1000 / DET_N;
}

/* the same channel with the sign reversed (CAN_L - CAN_H -> A - B): levels mirrored, the edges stay where they are, polarity flips */
static void chan_negate(struct chan *c)
{
    for (int i = 0; i < DET_N; i++) { c->raw[i] = (short)-c->raw[i]; c->x[i] = (short)-c->x[i]; }
    int lo = -c->hi2, hi = -c->lo2;
    c->lo2 = lo; c->hi2 = hi; c->mid2 = (lo + hi) / 2;
    c->e.init ^= 1;
}

/* usable digital channel: two plateaus, enough swing, complete edge list */
static int dig_ok(const struct chan *c, int min_edges) { return c->have && c->usable && c->bimodal && c->edge_ok && c->e.n >= min_edges; }

/* edge list tools */
static struct edges tmp_e[3];                  /* scratch: cleaned copies */

/* drop every pulse (pair of consecutive edges) shorter than minw, shortest first (signal.remove_short_pulses) */
static void edges_clean(const struct edges *in, struct edges *out, int minw)
{
    out->n = in->n; out->init = in->init;
    for (int i = 0; i < in->n; i++) out->t[i] = in->t[i];
    for (;;) {
        if (out->n < 2) break;
        int bi = 0, bd = out->t[1] - out->t[0];
        for (int i = 1; i + 1 < out->n; i++) { int d = out->t[i + 1] - out->t[i]; if (d < bd) { bd = d; bi = i; } }
        if (bd >= minw) break;
        for (int i = bi; i + 2 < out->n; i++) out->t[i] = out->t[i + 2];
        out->n -= 2;
    }
}

/* widths between consecutive edges (Q8) into w, returns the count */
static int edge_widths(const struct edges *e, int *w) { for (int i = 0; i + 1 < e->n; i++) w[i] = e->t[i + 1] - e->t[i]; return e->n > 0 ? e->n - 1 : 0; }

/* times of the rising (pol 1) or falling (pol 0) edges */
static int edge_times(const struct edges *e, int pol, int *out)
{
    int k = 0;
    for (int i = 0; i < e->n; i++) if ((!(e->init ^ (i & 1))) == pol) out[k++] = e->t[i];
    return k;
}

/* bit grid */
/* least-squares NRZ bit time (signal.estimate_bit_time): widths are near integer multiples of T. Returns 0 if no widths. */
static int estimate_bit_time(const int *widths, int nw, int *T_out, int *res_out, int *n_out)
{
    SCRATCH;
    int *ws = pool_alloc(MAXE); int *sub = pool_alloc(256);
    int n = 0;
    for (int i = 0; i < nw; i++) if (widths[i] > 0) ws[n++] = widths[i];
    if (!n) return 0;
    isort(ws, n);
    int base = 0;
    if (n >= 4) {                                             /* the unit must be a width that 10 % of the pulses share: glitches do not set it */
        int need = imax(2, (n + 9) / 10), lo = 0, hi = 0;
        for (int i = 0; i < n; i++) {
            int v = ws[i];
            while (lo < n && (i64)ws[lo] * 10 < (i64)v * 8) lo++;
            if (hi < lo) hi = lo;
            while (hi < n && (i64)ws[hi] * 10 <= (i64)v * 12) hi++;
            if (hi - lo >= need) {
                int cnt = hi - lo, med = (ws[lo + (cnt - 1) / 2] + ws[lo + cnt / 2]) / 2;
                int first = 0;
                while (first < n && (i64)ws[first] * 10 < (i64)med * 6) first++;
                if (n - first >= 3) base = first;
                break;
            }
        }
    }
    int m = n - base;
    const int *w = ws + base;
    int k = imax(1, m / 10);
    int t0 = (w[(k - 1) / 2] + w[k / 2]) / 2;
    if (t0 <= 0) t0 = 1;
    int step = m > 128 ? (m + 127) / 128 : 1, ns = 0;
    for (int i = 0; i < m && ns < 128; i += step) sub[ns++] = w[i];
    u64 bestc = ~0ULL;
    int bestT = t0, best_s = 0;
    for (int pass = 0; pass < 2; pass++) {                    /* 0.75 .. 1.20 of t0 in 0.25 % steps: every 4th step first, then the neighbours of the best */
        int s0 = pass ? imax(best_s - 3, 0) : 0, s1 = pass ? imin(best_s + 3, 180) : 180, sp = pass ? 1 : 4;
        for (int sx = s0; sx <= s1; sx += sp) {
            if (pass && sx % 4 == 0) continue;
            int T = (int)((i64)t0 * (300 + sx) / 400);
            if (T < 16) continue;
            i64 inv = (1LL << 30) / T;
            u64 cost = 0;
            for (int i = 0; i < ns; i++) {
                int nn = (int)(((i64)sub[i] * inv + (1LL << 29)) >> 30);
                if (nn < 1) nn = 1;
                i64 r = (((i64)(sub[i] - nn * T)) * inv) >> 14;
                cost += (u64)(r * r);
            }
            if (cost + (cost >> 20) < bestc) { bestc = cost; bestT = T; best_s = sx; }
        }
    }
    int T = bestT;
    for (int it = 0; it < 3; it++) {
        i64 sn = 0, snn = 0;
        i64 inv = (1LL << 30) / imax(T, 16);
        for (int i = 0; i < m; i++) {
            i64 nn = (((i64)w[i] * inv + (1LL << 29)) >> 30);
            if (nn < 1) nn = 1;
            sn += nn * w[i]; snn += nn * nn;
        }
        if (snn) T = (int)(sn / snn);
    }
    T = imax(T, 16);
    i64 inv = (1LL << 30) / T;
    u64 cost = 0;
    for (int i = 0; i < m; i++) {
        i64 nn = (((i64)w[i] * inv + (1LL << 29)) >> 30);
        if (nn < 1) nn = 1;
        i64 r = (((i64)w[i] - nn * T) * inv) >> 14;
        cost += (u64)(r * r);
    }
    *T_out = T;
    *res_out = (int)((u64)isqrt64(cost / (u64)m) * 1000 >> 16);
    *n_out = m;
    return 1;
}

static int chan_grid(struct chan *c)
{
    SCRATCH;
    if (c->grid_state == 0) {
        int *w = pool_alloc(MAXE);
        int nw = edge_widths(&c->e, w);
        c->grid_state = nw && estimate_bit_time(w, nw, &c->grid_T, &c->grid_res, &c->grid_n) ? 1 : -1;
    }
    return c->grid_state > 0;
}

/* nearest standard rate within tol per mille (signal.snap_rate), 0 if none */
static unsigned snap_rate(u64 rate, const unsigned *std, int n, int tol_permille)
{
    unsigned best = 0;
    u64 bd = ~0ULL;
    for (int i = 0; i < n; i++) {
        u64 d = rate > std[i] ? rate - std[i] : std[i] - rate;
        u64 rel = d * 1000000ULL / std[i];
        if (rel < bd) { bd = rel; best = std[i]; }
    }
    return bd <= (u64)tol_permille * 1000 ? best : 0;
}

/* bus results */
struct bres {
    int proto;                   /* DK_* of a bus */
    int conf;                    /* 0..100 */
    int partial, src, diff;      /* src 0 CH1, 1 CH2, 2 pair */
    unsigned rate;               /* baud / bit rate / SCL / clock in Hz */
    unsigned bit_ns, frame_ns;
    unsigned rate2, fast_ns;     /* CAN FD: data phase bit rate / bit time (ns) */
    int id;                      /* first identifier / address / SPI mode / ..., -1 none */
    int fn;                      /* Modbus: function code of the first frame */
    int units;                   /* number of decoded messages (autodet._units) */
    int crc_ok;                  /* CAN: frames with a verified CRC */
    int idle_low;                /* UART / CAN: idle level is the low level */
    int order1;                  /* I2C: CH1 is SDA; SPI: CH1 is CLK */
    int clk_idle_high;           /* SPI */
    int variant;                 /* UART: 0 TTL, 1 RS-232, 2 RS-485 */
    int nbad;
    char fmt[8];
    char text[80];               /* decoded text / ids */
    char info[56];               /* reasons */
    int lvl_mid2;                /* middle level of the channel the signal is on, x2 */
    unsigned char addrs[4];      /* I2C: first addresses */
    int naddr;
};
#define MAXRES 16
static struct bres RES[MAXRES];
static int nres;

static struct bres *res_new(int proto, int src)
{
    struct bres *r = &RES[nres < MAXRES ? nres : MAXRES - 1];
    if (nres < MAXRES) nres++;
    memset(r, 0, sizeof *r);
    r->proto = proto; r->src = src; r->id = -1;
    return r;
}
static void res_drop(void) { if (nres > 0) nres--; }

/* UART */
static const unsigned std_bauds[] = {300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800, 115200, 230400, 250000,
                                     460800, 500000, 921600, 1000000, 2000000};
#define N_BAUDS ((int)(sizeof std_bauds / sizeof *std_bauds))
struct ufmt { unsigned char nbits, par, stop; };                  /* par: 0 N, 1 E, 2 O */
static const struct ufmt ufmts[7] = {{8, 0, 1}, {8, 1, 1}, {8, 2, 1}, {7, 1, 1}, {7, 2, 1}, {8, 0, 2}, {7, 0, 1}};
static const char *const ufmt_name[7] = {"8N1", "8E1", "8O1", "7E1", "7O1", "8N2", "7N1"};
struct ufr { int t; unsigned char byte, ok, pok; };               /* pok: 0 bad, 1 good, 2 no parity */
#define UMAXF 160
#define UART_MIN_T (7 * Q / 2)

static int popcnt(unsigned v) { int n = 0; while (v) { n += (int)(v & 1); v >>= 1; } return n; }

/* uart.decode_stream: frames of a wave whose idle level is high */
static int uart_stream(struct wave *w, int T, const struct ufmt *f, int t_from, int t_to, struct ufr *fr, int maxf, int *trunc, int *lead, int maxbad)
{
    int nbad = 0;
    int nfr = 1 + f->nbits + (f->par ? 1 : 0) + f->stop;
    int end = t_to < 0 ? NQ : t_to, nf = 0, t = t_from;
    *trunc = 0;
    if (T <= 0) return 0;                                              /* a bit time of zero or less would never advance */
    *lead = !w->init && t_from == 0;
    while (nf < maxf) {
        int k = w_edge_after(w, t, 0, 0);
        if (k < 0) break;
        int ts = w->t[k];
        if (ts > end) break;
        if ((i64)ts + (i64)nfr * T > NQ) { *trunc = 1; break; }
        if (w_lvl(w, ts + T / 2)) { t = ts + T / 2; continue; }
        int val = 0;
        for (int i = 0; i < f->nbits; i++) if (w_lvl(w, ts + (int)(((i64)(2 * (1 + i) + 1) * T) / 2))) val |= 1 << i;
        int pos = 1 + f->nbits, pok = 2;
        if (f->par) {
            int pb = w_lvl(w, ts + (int)(((i64)(2 * pos + 1) * T) / 2));
            int ones = popcnt((unsigned)val) + pb;
            pok = f->par == 1 ? (ones % 2 == 0) : (ones % 2 == 1);
            pos++;
        }
        int sok = 1;
        for (int j = 0; j < f->stop; j++) if (!w_lvl(w, ts + (int)(((i64)(2 * (pos + j) + 1) * T) / 2))) sok = 0;
        int ok = sok && pok != 0;
        fr[nf].t = ts; fr[nf].byte = (unsigned char)val; fr[nf].ok = (unsigned char)ok; fr[nf].pok = (unsigned char)pok;
        nf++;
        if (!ok && maxbad >= 0 && ++nbad > maxbad) break;                /* junk: this rate / format cannot be the best one */
        t = ok ? ts + (int)(((i64)(2 * nfr - 1) * T) / 2) : ts + T * 9 / 10;
    }
    return nf;
}

static void uart_score(const struct ufr *fr, int nf, int lead, int *sc, int *good, int *bad)
{
    int s = (lead && nf && !fr[0].ok) ? 1 : 0, g = 0;
    for (int i = s; i < nf; i++) g += fr[i].ok;
    *good = g; *bad = nf - s - g; *sc = g - 3 * (nf - s - g);
}

struct ucand { int T; u64 rate; int snapped; };

/* the frames of the last successful UART decode (frames of the final stream): Modbus RTU is judged on them (dec_modbus) */
static struct ufr uart_fr[UMAXF];
static struct { int valid, nf, T, nfr, fi, inv; unsigned rate; int snapped; } ul;

static int dec_uart(struct chan *c, int src, int diff)
{
    SCRATCH;
    ul.valid = 0;
    if (!dig_ok(c, 2)) return 0;
    if (!chan_grid(c)) return 0;
    int pns = c->period_ns;
    static struct ucand cd[3];
    int ncd = 0;
    for (int m = 0; m < 3; m++) {                                       /* measured rate, then half and double of it */
        i64 ns256 = (i64)c->grid_T * pns;                              /* ns x 256 */
        i64 rate = m == 0 ? 256000000000LL / ns256 : m == 1 ? 2 * 256000000000LL / ns256 : 128000000000LL / ns256;
        unsigned sn = snap_rate((u64)rate, std_bauds, N_BAUDS, 30);
        int T; u64 rt; int snapped;
        if (sn) { T = (int)(256000000000LL / ((i64)sn * pns)); rt = sn; snapped = 1; }
        else if (m == 0) { T = c->grid_T; rt = (u64)rate; snapped = 0; }
        else continue;
        int dup = 0;
        for (int i = 0; i < ncd; i++) if (cd[i].T == T) dup = 1;
        if (!dup) { cd[ncd].T = T; cd[ncd].rate = rt; cd[ncd].snapped = snapped; ncd++; }
    }
    struct ufr *fr = uart_fr;
    int b_sc = -1000000, b_fi = 0, b_ninv = 0, b_sn = 0, b_ci = -1, b_inv = 0, b_good = 0, b_bad = 0;
    for (int ci = 0; ci < ncd; ci++) {
        int T = cd[ci].T;
        if (T < UART_MIN_T || (!cd[ci].snapped && cd[ci].rate > 2100000)) continue;
        edges_clean(&c->e, &tmp_e[0], T * 35 / 100);
        for (int inv = 0; inv < 2; inv++) {
            struct wave w;
            wave_of(&w, &tmp_e[0], inv);
            for (int fi = 0; fi < 7; fi++) {
                int tr, ld, sc, good, bad;
                int nf = uart_stream(&w, T, &ufmts[fi], 0, -1, fr, UMAXF, &tr, &ld, 8);
                uart_score(fr, nf, ld, &sc, &good, &bad);
                int ksc = sc + (ci == 0 ? 3 : 0);
                int better = 0;
                if (b_ci < 0 || ksc > b_sc) better = 1;
                else if (ksc == b_sc) {
                    if (-fi > b_fi) better = 1;
                    else if (-fi == b_fi) { if ((!inv) > b_ninv) better = 1; else if ((!inv) == b_ninv && cd[ci].snapped > b_sn) better = 1; }
                }
                if (better) { b_sc = ksc; b_fi = -fi; b_ninv = !inv; b_sn = cd[ci].snapped; b_ci = ci; b_inv = inv; b_good = good; b_bad = bad; }
                if (ci == 0 && !inv && fi == 0 && bad == 0 && good >= 3) goto search_done;   /* clean 8N1 at the measured rate: no other combination can beat it */
            }
        }
    }
search_done:
    if (b_ci < 0) return 0;
    int T = cd[b_ci].T, snapped = cd[b_ci].snapped, inv = b_inv, fi = -b_fi;
    u64 rate = cd[b_ci].rate;
    struct ufmt fmt = ufmts[fi];
    int trunc, lead;
    edges_clean(&c->e, &tmp_e[0], T * 35 / 100);
    struct wave w;
    wave_of(&w, &tmp_e[0], inv);
    int nf = uart_stream(&w, T, &fmt, 0, -1, fr, UMAXF, &trunc, &lead, -1);
    int sc, good = b_good, bad = b_bad;
    uart_score(fr, nf, lead, &sc, &good, &bad);
    struct bres *o = res_new(DK_UART, src);
    o->diff = diff; o->idle_low = inv; o->rate = (unsigned)rate; o->bit_ns = (unsigned)((i64)T * pns / Q);
    if (good == 0) {
        o->partial = 1;
        o->conf = (c->grid_n >= 2 && snapped) ? 20 : 10;
        struct sb s; sb_init(&s, o->info, sizeof o->info);
        sb_u(&s, (u64)c->e.n); sb_s(&s, " edges, narrowest pulse suggests "); sb_u(&s, (u64)rate); sb_s(&s, " Bd (unverified)");
        return 1;
    }
    static unsigned char data[UMAXF];
    static int okt[UMAXF];
    int nok = 0;
    for (int i = 0; i < nf; i++) if (fr[i].ok) { data[nok] = fr[i].byte; okt[nok++] = fr[i].t; }
    int nfr = 1 + fmt.nbits + (fmt.par ? 1 : 0) + fmt.stop;
    if (fi == 0 && nok >= 3) {                                          /* 2 stop bits? only if characters are 11 bit times apart */
        int n11 = 0, n10 = 0;
        for (int i = 0; i + 1 < nok; i++) {
            int r = (int)(((i64)(okt[i + 1] - okt[i]) * 1000) / T);
            if (r < 11700) { if (r >= 10700 && r <= 11300) n11++; if (r >= 9500 && r <= 10400) n10++; }
        }
        if (n11 >= 2 && !n10) { fi = 5; fmt = ufmts[5]; nfr = 11; }
    }
    if (fi == 0 && nok >= 5) {
        int hi = 0;
        for (int i = 0; i < nok; i++) if (data[i] >= 0x80) hi = 1;
        if (hi) for (int pp = 1; pp <= 2; pp++) {                       /* 7E1 / 7O1 look like 8N1 with the parity in bit 7 */
            int all = 1;
            for (int i = 0; i < nok; i++) if ((popcnt(data[i]) % 2 == 0) != (pp == 1)) all = 0;
            if (all) { fi = pp == 1 ? 3 : 4; fmt = ufmts[fi]; for (int i = 0; i < nok; i++) data[i] &= 0x7F; break; }
        }
    }
    int npr = 0, distinct = 0;
    for (int i = 0; i < nok; i++) {
        if ((data[i] >= 32 && data[i] < 127) || data[i] == 9 || data[i] == 10 || data[i] == 13) npr++;
        int seen = 0;
        for (int j = 0; j < i; j++) if (data[j] == data[i]) { seen = 1; break; }
        if (!seen) distinct++;
    }
    int printable = npr * 100 / nok;                                    /* percent */
    int conf = 35 + 10 * imin(good, 5) - 60 * bad / imax(good + bad, 1) + (snapped ? 10 : 0) + (printable >= 90 ? 5 : 0);
    int *wd = pool_alloc(MAXE);
    int nw = edge_widths(&c->e, wd);
    int mean, sd;
    if (distinct == 1 && good >= 4 && c->e.n >= 8) {
        mean_sd(wd, nw, &mean, &sd);
        if (sd * 20 < mean) conf = imin(conf, 30);
    }
    if (nw >= 8) {
        int *ws = pool_alloc(MAXE);
        for (int i = 0; i < nw; i++) ws[i] = wd[i];
        isort(ws, nw);
        int med = median_sorted(ws, nw), near = 0;
        for (int i = 0; i < nw; i++) if (iabs(wd[i] - med) * 5 < med) near++;
        if (near * 100 >= 85 * nw) conf = imin(conf, 30);
    }
    int ncw = edge_widths(&tmp_e[0], wd);
    if (ncw >= 6) {
        i64 acc = 0;
        int lt15 = 0;
        for (int i = 0; i < ncw; i++) {
            i64 q = ((i64)wd[i] << 16) / T;
            i64 rr = ((imax((int)q, 65536)) + 32768) & ~65535LL;
            acc += (q - rr) * (q - rr) >> 8;
            if (q < 98304) lt15++;
        }
        int resid = (int)(isqrt64((u64)(acc / ncw)) << 4);              /* Q16 */
        if (resid > 13107) conf = imin(conf, 25);
        else if (resid > 7864) conf = conf * 70 / 100;
        if (ncw >= 8 && lt15 * 10 < ncw) conf = imin(conf, 35);
        int *rt = pool_alloc(MAXE);
        int nr = edge_times(&tmp_e[0], 1, rt);
        if (nr >= 6) {
            int *dr = pool_alloc(MAXE);
            for (int i = 0; i + 1 < nr; i++) dr[i] = rt[i + 1] - rt[i];
            mean_sd(dr, nr - 1, &mean, &sd);
            if (sd * 100 < 3 * mean) conf = imin(conf, 30);
        }
    }
    if (fi == 5 && iabs((int)rate - 250000) * 100 < 3 * 250000 && printable < 50) conf = imin(conf, 55);
    if ((nok >= 5 && distinct <= 2 && !(distinct == 2 && printable >= 99)) || (nok >= 3 && distinct == 1 && (data[0] == 0 || data[0] == 0xFF))) conf = imin(conf, 30);
    if (bad >= imax(3, good)) conf = imin(conf, 30);
    o->conf = iclamp(conf, 5, 97);
    o->variant = diff ? 2 : (inv && c->lo2 < -40 && c->hi2 > 40) ? 1 : 0;
    ul.valid = 1; ul.nf = nf; ul.T = T; ul.nfr = nfr; ul.fi = fi; ul.inv = inv; ul.rate = (unsigned)rate; ul.snapped = snapped;
    int partial = trunc || lead;
    if (!partial && nf) {
        i64 tail = (i64)NQ - (fr[nf - 1].t + (i64)nfr * T);
        partial = tail < 2 * (i64)T;
    }
    if (nf && fr[0].t < 2 * T && !lead) partial = 1;
    o->partial = partial;
    o->id = good; o->units = good; o->nbad = bad; o->frame_ns = (unsigned)((i64)T * pns / Q * nfr);
    int k = 0;
    for (const char *f = ufmt_name[fi]; *f && k < 7; f++) o->fmt[k++] = *f;
    o->fmt[k] = 0;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    sb_c(&s, '"');
    for (int i = 0; i < nok && s.n < 60; i++) sb_text_byte(&s, data[i]);
    sb_c(&s, '"');
    sb_init(&s, o->info, sizeof o->info);
    sb_u(&s, (u64)good); sb_s(&s, " frames, "); sb_u(&s, (u64)bad); sb_s(&s, " errors");
    if (inv) sb_s(&s, ", idle low");
    return 1;
}

/* CAN */
static const unsigned can_rates[] = {10000, 20000, 50000, 83333, 100000, 125000, 250000, 500000, 800000, 1000000};
#define N_CANR ((int)(sizeof can_rates / sizeof *can_rates))

static int crc15(const unsigned char *bits, int n)
{
    int crc = 0;
    for (int i = 0; i < n; i++) {
        int nxt = bits[i] ^ ((crc >> 14) & 1);
        crc = (crc << 1) & 0x7FFF;
        if (nxt) crc ^= 0x4599;
    }
    return crc;
}

struct cfr {
    int t, t_end;
    int has_id, ident, ext, rtr, has_dlc, dlc, nd;
    unsigned char data[8];
    int has_crc, crc_ok, ack, stuff, nerr, complete, eof, fd;
};
#define CMAXF 24

struct crd { struct wave *w; int t0, T, r, run_bit, run_len, stuffing, stuff, nerr; };

static int crd_raw(struct crd *d, int *ts)
{
    int b = d->t0 + d->r * d->T;
    if (d->r > 0) {
        int k = w_cnt(d->w, b - d->T * 3 / 10, 1);
        while (k < d->w->ne && d->w->t[k] <= b + d->T * 3 / 10) {
            if (!w_rising(d->w, k)) { d->t0 += iclamp(d->w->t[k] - b, -(d->T / 4), d->T / 4); break; }
            k++;
        }
    }
    int t = d->t0 + (int)(((i64)d->r * 5 + 4) * d->T / 5);                   /* sample point 80 % */
    if (t >= NQ - Q) return -1;
    d->r++;
    *ts = t;
    return w_lvl(d->w, t);
}

static int crd_bit(struct crd *d)
{
    int ts, b = crd_raw(d, &ts);
    if (b < 0) return -1;
    if (d->stuffing && d->run_len == 5) {
        if (b == d->run_bit) d->nerr++; else d->stuff++;
        d->run_bit = b; d->run_len = 1;
        b = crd_raw(d, &ts);
        if (b < 0) return -1;
    }
    if (b == d->run_bit && d->run_len) d->run_len++; else { d->run_bit = b; d->run_len = 1; }
    return b;
}

static void can_frame(struct wave *w, int ts, int T, struct cfr *fr)
{
    memset(fr, 0, sizeof *fr);
    fr->t = ts;
    struct crd rd = {w, ts, T, 0, 0, 0, 1, 0, 0};
    unsigned char all[128];
    int na = 0;
#define GETBITS(k_, var_) int var_[32]; do { int ok_ = 1; for (int i_ = 0; i_ < (k_); i_++) { int b_ = crd_bit(&rd); if (b_ < 0) { ok_ = 0; break; } var_[i_] = b_; if (na < 128) all[na++] = (unsigned char)b_; } if (!ok_) goto fin; } while (0)
    int sof = crd_bit(&rd);
    if (sof != 0) { fr->nerr++; goto fin; }
    all[na++] = 0;
    {
        GETBITS(11, idb);
        int ident = 0;
        for (int i = 0; i < 11; i++) ident = (ident << 1) | idb[i];
        GETBITS(2, f2);
        if (f2[1]) {
            fr->ext = 1;
            GETBITS(18, ib2);
            for (int i = 0; i < 18; i++) ident = (ident << 1) | ib2[i];
            GETBITS(3, f3);
            fr->has_id = 1; fr->ident = ident;
            fr->rtr = f3[0];
        } else {
            fr->rtr = f2[0];
            GETBITS(1, f1);
            fr->has_id = 1; fr->ident = ident;
            if (f1[0]) { fr->fd = 1; fr->nerr++; goto fin; }
        }
        fr->has_id = 1; fr->ident = ident;
        GETBITS(4, dl);
        fr->has_dlc = 1;
        fr->dlc = (dl[0] << 3) | (dl[1] << 2) | (dl[2] << 1) | dl[3];
        int nbytes = fr->rtr ? 0 : imin(fr->dlc, 8);
        for (int i = 0; i < nbytes; i++) {
            GETBITS(8, db);
            int v = 0;
            for (int k = 0; k < 8; k++) v = (v << 1) | db[k];
            fr->data[fr->nd++] = (unsigned char)v;
        }
        int crc_calc = crc15(all, na);
        int crc = 0;
        for (int i = 0; i < 15; i++) { int b = crd_bit(&rd); if (b < 0) goto fin; crc = (crc << 1) | b; }
        fr->has_crc = 1;
        if (rd.run_len == 5) {
            int t2, v = crd_raw(&rd, &t2);
            if (v < 0) goto fin;
            if (v == rd.run_bit) rd.nerr++; else rd.stuff++;
        }
        rd.stuffing = 0;
        fr->crc_ok = crc == crc_calc;
        int tail[3];
        for (int i = 0; i < 3; i++) { int t2, v = crd_raw(&rd, &t2); if (v < 0) goto fin; tail[i] = v; }
        fr->ack = tail[1] == 0;
        if (!tail[0]) fr->nerr++;
        if (!tail[2]) fr->nerr++;
        fr->complete = 1;
        for (int i = 0; i < 7; i++) {
            int t2, v = crd_raw(&rd, &t2);
            if (v < 0) break;
            if (v != 1) { fr->nerr++; break; }
            fr->eof++;
        }
    }
fin:
    fr->stuff = rd.stuff;
    fr->nerr += rd.nerr;
    fr->t_end = rd.t0 + rd.r * T;
#undef GETBITS
}

static int cfr_ok(const struct cfr *f) { return f->complete && f->crc_ok && !f->nerr; }

static int can_stream(struct wave *w, int T, struct cfr *fr, int maxf)
{
    int nf = 0, t = 0;
    while (nf < maxf) {
        int k = w_edge_after(w, t, 0, 0);
        if (k < 0) break;
        int ts = w->t[k];
        int idle = ts - (k > 0 ? w->t[k - 1] : 0);
        if ((k > 0 && idle < T * 13 / 2) || (k == 0 && idle < 2 * T) || (!w->init && k == 0)) { t = ts + 26; continue; }
        can_frame(w, ts, T, &fr[nf]);
        int ok = cfr_ok(&fr[nf]);
        t = ok ? imax(fr[nf].t_end - T / 2, ts + Q) : ts + T / 2;
        nf++;
    }
    return nf;
}

static int dec_can(struct chan *c, int src, int diff, int flip)
{
    if (!dig_ok(c, 3)) return 0;
    if (!chan_grid(c)) return 0;
    int pns = c->period_ns;
    i64 est_ns = (i64)c->grid_T * pns / Q;
    if (est_ns <= 0) return 0;
    int Ts[N_CANR + 1], nT = 0;
    for (int i = 0; i < N_CANR; i++) {
        i64 bt = 1000000000LL / can_rates[i];
        if (iabs((int)(bt - est_ns)) * 10LL < est_ns) Ts[nT++] = (int)(256000000000LL / ((i64)can_rates[i] * pns));
    }
    for (int i = 1; i < nT; i++) {                                      /* closest to the measured bit time first */
        int v = Ts[i], j = i;
        for (; j > 0 && iabs(Ts[j - 1] - c->grid_T) > iabs(v - c->grid_T); j--) Ts[j] = Ts[j - 1];
        Ts[j] = v;
    }
    Ts[nT++] = c->grid_T;
    static struct cfr fr[CMAXF];
    int bk_ok = -1, bk_h = 0, bk_ninv = 0, bT = 0, binv = 0;
    for (int ti = 0; ti < nT; ti++) {
        int T = Ts[ti];
        if (T < 3 * Q) continue;
        for (int inv = 0; inv < 2; inv++) {
            struct wave w;
            wave_of(&w, &c->e, inv ^ flip);
            int nf = can_stream(&w, T, fr, CMAXF);
            int ok = 0, hdr = 0, errs = 0;
            for (int i = 0; i < nf; i++) { ok += cfr_ok(&fr[i]); hdr += fr[i].has_dlc && !fr[i].fd; errs += fr[i].nerr; }
            int k2 = hdr * 100 - errs;
            int better = bk_ok < 0 || ok > bk_ok || (ok == bk_ok && (k2 > bk_h || (k2 == bk_h && (!inv) > bk_ninv)));
            if (better) { bk_ok = ok; bk_h = k2; bk_ninv = !inv; bT = T; binv = inv; }
            if (ok >= 1 && ok == nf && !errs) goto can_search_done;     /* every frame verified at the closest standard rate: done */
        }
    }
can_search_done:
    if (bk_ok < 0) return 0;
    int T = bT;
    struct wave w;
    wave_of(&w, &c->e, binv ^ flip);
    int nf = can_stream(&w, T, fr, CMAXF);
    if (!nf) return 0;
    u64 bitrate = (u64)(256000000000LL / ((i64)T * pns));
    unsigned snapped = snap_rate(bitrate, can_rates, N_CANR, 30);
    int n_ok = 0, ncomplete = 0, any_ident = 0, any_ack_ok = 0;
    for (int i = 0; i < nf; i++) {
        if (cfr_ok(&fr[i])) { n_ok++; if (fr[i].ack) any_ack_ok = 1; }
        ncomplete += fr[i].complete;
        any_ident |= fr[i].has_id;
    }
    if (n_ok == 0 && !any_ident) return 0;
    int conf;
    if (n_ok >= 1) conf = 90 + (any_ack_ok ? 3 : 0) + (snapped ? 4 : 0) - 10 * (ncomplete - n_ok) / imax(ncomplete, 1);
    else if (ncomplete) conf = 35;
    else conf = 30;
    if (n_ok == 0) {                                                     /* cut behind the payload, no stuff / form error: good, unverified evidence */
        for (int i = 0; i < nf; i++) {
            const struct cfr *f = &fr[i];
            if (f->has_id && !f->nerr && f->has_dlc && f->dlc >= 1 && f->dlc <= 8 && !f->fd && !f->complete && !f->has_crc && f->nd == f->dlc) {
                conf = imax(conf, snapped ? 60 : 50);
                break;
            }
        }
    }
    struct bres *o = res_new(DK_CAN, src);
    o->diff = diff; o->idle_low = binv;
    o->conf = iclamp(conf, 5, 99);
    o->rate = snapped ? snapped : (unsigned)bitrate;
    o->bit_ns = (unsigned)((i64)T * pns / Q);
    o->crc_ok = n_ok;
    const struct cfr *last = &fr[nf - 1];
    int partial = !last->complete || last->eof < 7 || fr[0].t < 2 * T;
    for (int i = 0; i < nf; i++) if (fr[i].has_id && !fr[i].complete) partial = 1;
    o->partial = partial;
    int nid = 0, firstid = -1;
    unsigned ids[CMAXF];
    for (int i = 0; i < nf; i++) if (fr[i].has_id) {
        int seen = 0;
        for (int j = 0; j < nid; j++) if (ids[j] == (unsigned)fr[i].ident) seen = 1;
        if (!seen) ids[nid++] = (unsigned)fr[i].ident;
    }
    for (int i = 1; i < nid; i++) { unsigned v = ids[i]; int j = i; for (; j > 0 && ids[j - 1] > v; j--) ids[j] = ids[j - 1]; ids[j] = v; }
    if (nid) firstid = (int)ids[0];
    o->id = firstid;
    o->units = n_ok * 4 + nid;
    o->nbad = nid;                                                       /* number of distinct identifiers */
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    int shown = 0;
    for (int i = 0; i < nf && s.n < 56; i++) {
        const struct cfr *f = &fr[i];
        if (!f->has_id) continue;
        if (shown++) sb_s(&s, "; ");
        sb_s(&s, "0x"); sb_x(&s, (unsigned)f->ident, 1);
        if (f->ext) sb_c(&s, 'x');
        sb_s(&s, " ["); sb_u(&s, (u64)(f->has_dlc ? f->dlc : 0)); sb_s(&s, "]");
        for (int k = 0; k < f->nd; k++) { sb_c(&s, ' '); sb_x(&s, f->data[k], 2); }
        if (!f->complete) sb_s(&s, " (partial)");
    }
    sb_init(&s, o->info, sizeof o->info);
    if (n_ok) { sb_s(&s, "CRC ok at "); sb_rate(&s, o->rate); sb_s(&s, " ("); sb_u(&s, (u64)n_ok); sb_s(&s, " of "); sb_u(&s, (u64)nf); sb_s(&s, " frames)"); }
    else { sb_s(&s, "frame structure at "); sb_rate(&s, o->rate); sb_s(&s, ", CRC not verified"); }
    return 1;
}

/* Modbus RTU */
static unsigned crc16_mb(const unsigned char *p, int n)
{
    unsigned crc = 0xFFFF;
    for (int i = 0; i < n; i++) {
        crc ^= p[i];
        for (int k = 0; k < 8; k++) crc = (crc & 1) ? (crc >> 1) ^ 0xA001u : crc >> 1;
    }
    return crc;
}

static int mb_known_fn(int f)
{
    return (f >= 1 && f <= 8) || f == 11 || f == 12 || f == 15 || f == 16 || f == 17 || (f >= 20 && f <= 24) || f == 43;
}

/* length check of a frame (address, function, data, CRC: n bytes) against the rules of the function, request or response:
 * 1 = consistent, 0 = inconsistent, 2 = function without a length rule (user defined) */
static int mb_len_class(const unsigned char *b, int n)
{
    int f = b[1];
    if (f & 0x80) return mb_known_fn(f & 0x7F) ? n == 5 : 0;
    switch (f) {
    case 1: case 2: case 3: case 4: case 12: case 17: return n == 8 || n == 4 || (n >= 5 && n == 5 + b[2]);
    case 5: case 6: case 8: return n == 8;
    case 7: case 11: return n == 4 || n == 5 || n == 8;
    case 15: case 16: return n == 8 || (n >= 9 && n == 9 + b[6]);
    case 22: return n == 10;
    case 23: return (n >= 13 && n == 13 + b[10]) || (n >= 5 && n == 5 + b[2]);
    case 20: case 21: case 24: case 43: return n >= 6;
    default: return f >= 65 && f <= 72 ? 2 : f >= 100 && f <= 110 ? 2 : 0;
    }
}

/* Modbus RTU on the characters of the last UART decode: frames are the groups of characters that follow each other closer than 2 character times,
 * every group of >= 4 bytes is checked (address 0..247, function, length rule, CRC16 = poly 0xA001, low byte first). A frame that the record
 * may have cut (first group right at the start, last group right at the end) is not counted as bad. */
#define MB_MAXG 24
static int dec_modbus(struct chan *c, int src, int diff)
{
    if (!ul.valid || ul.nf < 4) return 0;
    const struct ufr *fr = uart_fr;
    int nf = ul.nf, chr = ul.nfr * ul.T, pns = c->period_ns;
    static unsigned char b[UMAXF];
    int n_ok = 0, n_bad = 0, n_ngroups = 0, perr = 0, first_ok = -1, first_bad = -1, nfr_seen = 0, cut_any = 0;
    int first_off[2] = {-1, -1}, first_n[2] = {0, 0}, last_fn[2] = {0, 0}, last_addr[2] = {0, 0};
    unsigned seen_addr = 0;
    (void)first_ok; (void)first_bad;
    for (int i = 0; i < nf && n_ngroups < MB_MAXG;) {
        int j = i;
        while (j + 1 < nf && fr[j + 1].t - (fr[j].t + chr) < 2 * chr) j++;
        int n = j - i + 1, bad_char = 0;
        n_ngroups++;
        for (int k = 0; k < n; k++) { b[k] = fr[i + k].byte; if (!fr[i + k].ok || fr[i + k].pok == 0) bad_char = 1; }
        int head_cut = i == 0 && fr[0].t < 2 * chr, tail_cut = j == nf - 1 && (i64)NQ - (fr[j].t + chr) < 2 * (i64)chr;
        if (n >= 4 && !bad_char && b[0] <= 247) {
            int f = b[1], plaus = (f & 0x80) ? mb_known_fn(f & 0x7F) : (f >= 1 && f <= 127 && (mb_known_fn(f) || f >= 65));
            if (plaus) {
                unsigned crc = crc16_mb(b, n - 2);
                int okc = crc == (unsigned)(b[n - 2] | (b[n - 1] << 8));
                int lc = mb_len_class(b, n);
                nfr_seen++;
                if (okc) {
                    int slot = n_ok == 0 ? 0 : -1;
                    if (slot == 0) { first_off[0] = i; first_n[0] = n; last_addr[0] = b[0]; last_fn[0] = f & 0x7F; }
                    n_ok++;
                    seen_addr |= 1u << (b[0] & 31);
                } else if (lc == 1 && !head_cut && !tail_cut) {
                    if (n_bad == 0) { first_off[1] = i; first_n[1] = n; last_addr[1] = b[0]; last_fn[1] = f & 0x7F; }
                    n_bad++;
                } else if (head_cut || tail_cut) cut_any = 1;
            }
        } else if (bad_char) perr++;
        i = j + 1;
    }
    (void)seen_addr; (void)perr;
    if (n_ok == 0 && n_bad < 2) return 0;
    int conf;
    if (n_ok >= 1) conf = 90 + imin(n_ok, 3) + (ul.snapped ? 3 : 0) - 15 * n_bad / (n_ok + n_bad);
    else conf = 70;
    int which = n_ok ? 0 : 1;
    struct bres *o = res_new(DK_MODBUS, src);
    o->diff = diff; o->idle_low = ul.inv;
    o->conf = iclamp(conf, 5, 99);
    o->rate = ul.rate; o->bit_ns = (unsigned)((i64)ul.T * pns / Q);
    o->crc_ok = n_ok; o->units = n_ok * 4 + n_bad;
    o->id = last_addr[which]; o->fn = last_fn[which]; o->nbad = n_bad;
    o->variant = diff ? 2 : 0;
    o->partial = cut_any;
    o->frame_ns = (unsigned)((i64)ul.T * pns / Q * ul.nfr);
    int k = 0;
    for (const char *f = ufmt_name[ul.fi]; *f && k < 7; f++) o->fmt[k++] = *f;
    o->fmt[k] = 0;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    for (int q = 0; q < first_n[which] && q < 14; q++) { if (q) sb_c(&s, ' '); sb_x(&s, b[0] * 0 + fr[first_off[which] + q].byte, 2); }
    sb_init(&s, o->info, sizeof o->info);
    sb_u(&s, (u64)n_ok); sb_s(&s, " CRC ok");
    if (n_bad) { sb_s(&s, ", "); sb_u(&s, (u64)n_bad); sb_s(&s, " CRC BAD"); }
    return 1;
}

/* LIN */
static const unsigned lin_rates[] = {1200, 2400, 4800, 9600, 10417, 19200, 20000};
struct lfr { int t, T, brk, pid, pid_ok, nb, cut, chk_state; unsigned char b[10]; };   /* chk_state: 0 no response / unknown, 1 classic ok, 2 enhanced ok, 3 bad */
#define LMAXF 12

static int lin_pid_ok(int pid)
{
    int id = pid & 63;
    int p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1, p1 = !(((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5)) & 1);
    return ((pid >> 6) & 1) == p0 && ((pid >> 7) & 1) == p1;
}

static int lin_sum(const unsigned char *d, int n, int init)
{
    int s = init;
    for (int i = 0; i < n; i++) { s += d[i]; if (s > 255) s -= 255; }
    return ~s & 255;
}

/* frames of an idle-high wave: break (low >= 10 bit times), delimiter, sync 0x55 (five falling edges 2 T apart: T is measured here),
 * protected identifier with a valid parity, response bytes, checksum (classic: data only, enhanced: PID + data) */
static int lin_scan(struct wave *w, struct lfr *fr, int maxf, int pns)
{
    static struct ufr ub[11];
    int nf = 0;
    for (int k = 0; k + 11 < w->ne && nf < maxf; k++) {
        if (w_rising(w, k)) continue;
        int brk = w->t[k + 1] - w->t[k], dl = w->t[k + 2] - w->t[k + 1], s = w->t[k + 2];
        int T = (w->t[k + 10] - s) / 8;
        if (T < 3 * Q || brk < 10 * T || brk > 40 * T || dl < T / 2 || dl > 8 * T) continue;
        { i64 bd = 256000000000LL / ((i64)T * pns); if (bd < 900 || bd > 22000) continue; }      /* LIN runs at 1 .. 20 kBd */
        int fit = 1;
        for (int i = 0; i < 5 && fit; i++) {
            if (iabs(w->t[k + 2 + 2 * i] - (s + 2 * i * T)) * 100 > 30 * T) fit = 0;
            if (iabs(w->t[k + 3 + 2 * i] - (s + (2 * i + 1) * T)) * 100 > 30 * T) fit = 0;
        }
        if (!fit) continue;
        int trunc, lead;
        int nb = uart_stream(w, T, &ufmts[0], s + 9 * T + T / 2, -1, ub, 11, &trunc, &lead, -1);
        int n = 0;
        for (int i = 0; i < nb; i++) {
            if (!ub[i].ok) break;
            int prev_end = i == 0 ? s + 10 * T : ub[i - 1].t + 10 * T;
            if (ub[i].t - prev_end > (i == 0 ? 10 : 8) * T) break;
            n++;
        }
        struct lfr *f = &fr[nf];
        f->t = w->t[k]; f->T = T; f->brk = brk; f->nb = n; f->pid = n ? ub[0].byte : -1; f->pid_ok = n && lin_pid_ok(ub[0].byte); f->chk_state = 0;
        for (int i = 0; i < n && i < 10; i++) f->b[i] = ub[i].byte;
        int end = n ? ub[n - 1].t + 10 * T : s + 10 * T;
        f->cut = (trunc && n == nb) || (n > 0 && NQ - end < 2 * 10 * T);
        if (!f->pid_ok) { continue; }
        if (n >= 3) {                                                /* PID, >= 1 data byte, checksum */
            int nd = n - 2, chk = f->b[n - 1];
            if (lin_sum(&f->b[1], nd, 0) == chk) f->chk_state = 1;
            else if (lin_sum(&f->b[1], nd, f->b[0]) == chk) f->chk_state = 2;
            else f->chk_state = f->cut ? 0 : 3;
        }
        nf++;
        while (k + 1 < w->ne && w->t[k + 1] < end) k++;
    }
    return nf;
}

static int dec_lin(struct chan *c, int src)
{
    if (!dig_ok(c, 12)) return 0;
    static struct lfr fr[LMAXF];
    int best_inv = -1, best_n = 0;
    for (int inv = 0; inv < 2; inv++) {
        struct wave w;
        wave_of(&w, &c->e, inv);
        int nf = lin_scan(&w, fr, LMAXF, c->period_ns);
        if (nf > best_n) { best_n = nf; best_inv = inv; }
    }
    if (best_inv < 0) return 0;
    struct wave w;
    wave_of(&w, &c->e, best_inv);
    int nf = lin_scan(&w, fr, LMAXF, c->period_ns);
    int pns = c->period_ns, n_ok = 0, n_resp = 0, n_bad = 0, nid = 0, firstid = -1, partial = 0;
    unsigned ids[LMAXF];
    for (int i = 0; i < nf; i++) {
        const struct lfr *f = &fr[i];
        if (f->chk_state == 1 || f->chk_state == 2) { n_ok++; n_resp++; }
        else if (f->chk_state == 3) { n_bad++; n_resp++; }
        if (f->cut) partial = 1;
        unsigned id = (unsigned)f->pid & 63;
        int seen = 0;
        for (int j = 0; j < nid; j++) if (ids[j] == id) seen = 1;
        if (!seen) ids[nid++] = id;
    }
    if (!nf) return 0;
    if (fr[0].t < 2 * fr[0].T) partial = 1;
    firstid = (int)(fr[0].pid & 63);
    for (int i = 0; i < nf; i++) if (fr[i].chk_state == 1 || fr[i].chk_state == 2) { firstid = fr[i].pid & 63; break; }
    int T = fr[0].T;
    u64 rate = (u64)(256000000000LL / ((i64)T * pns));
    unsigned snapped = snap_rate(rate, lin_rates, (int)(sizeof lin_rates / sizeof *lin_rates), 30);
    int conf;
    if (n_ok >= 1) conf = 90 + (snapped ? 4 : 0) + imin(n_ok, 2) - 12 * n_bad / imax(n_resp, 1);
    else conf = nf >= 2 ? 82 : 70;
    struct bres *o = res_new(DK_LIN, src);
    o->idle_low = best_inv;
    o->conf = iclamp(conf, 5, 99);
    o->rate = snapped ? snapped : (unsigned)((rate + 5) / 10 * 10);
    o->bit_ns = (unsigned)((i64)T * pns / Q);
    o->crc_ok = n_ok; o->nbad = nid; o->id = firstid; o->units = nf + n_ok * 3;
    o->partial = partial;
    o->frame_ns = (unsigned)((i64)T * pns / Q * 34);
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    {
        const struct lfr *f = &fr[0];
        for (int i = 0; i < nf; i++) if ((fr[i].pid & 63) == firstid) { f = &fr[i]; break; }
        sb_s(&s, "ID 0x"); sb_x(&s, (unsigned)(f->pid & 63), 2);
        for (int q = 1; q < f->nb && q < 9; q++) { sb_c(&s, ' '); sb_x(&s, f->b[q], 2); }
        sb_s(&s, f->chk_state == 1 ? " classic ok" : f->chk_state == 2 ? " enhanced ok" : f->chk_state == 3 ? " CHK BAD" : f->nb < 2 ? " header only" : "");
    }
    sb_init(&s, o->info, sizeof o->info);
    sb_u(&s, (u64)nf); sb_s(&s, " frames, "); sb_u(&s, (u64)n_ok); sb_s(&s, " checksum ok");
    if (n_bad) { sb_s(&s, ", "); sb_u(&s, (u64)n_bad); sb_s(&s, " BAD"); }
    return 1;
}

/* CAN FD */
/* ISO 11898-1:2015 frame: SOF, ID, (RRS / SRR, IDE, [ID ext, RRS]), FDF = 1, r0 = 0, BRS, ESI, DLC (arbitration part at the nominal rate, the bit rate
 * switches at the sample point of BRS), data 0..64 bytes, stuff count (3 bit Gray code of the dynamic stuff bits mod 8 + even parity), CRC 17 / 21 bit
 * with fixed stuff bits (one in front of the field and one behind every 4 bits), CRC delimiter (back to the nominal rate at its sample point), ACK, EOF.
 * The CRC covers SOF .. data including the dynamic stuff bits; register start value = 1 at the top bit. */
static const unsigned char fd_dlc_len[16] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64};
#define FD_MAXALL 900

static unsigned crc_fd(const unsigned char *bits, int n, int len)
{
    unsigned poly = len == 17 ? 0x1685Bu : 0x102899u, top = 1u << (len - 1), mask = (1u << len) - 1, crc = top;
    for (int i = 0; i < n; i++) {
        unsigned fb = ((crc & top) ? 1u : 0u) ^ bits[i];
        crc = (crc << 1) & mask;
        if (fb) crc ^= poly;
    }
    return crc;
}

struct fdrd { struct wave *w; int tb, T, run_bit, run_len, stuffing, stuff, nerr, first, last_start, nall; unsigned char all[FD_MAXALL]; };

static int fdr_raw(struct fdrd *d)
{
    if (!d->first) {
        int k = w_cnt(d->w, d->tb - d->T * 3 / 10, 1);
        while (k < d->w->ne && d->w->t[k] <= d->tb + d->T * 3 / 10) {
            if (!w_rising(d->w, k)) { d->tb += iclamp(d->w->t[k] - d->tb, -(d->T / 4), d->T / 4); break; }
            k++;
        }
    }
    d->first = 0;
    int t = d->tb + d->T * 4 / 5;
    if (t >= NQ - Q) return -1;
    d->last_start = d->tb;
    d->tb += d->T;
    int b = w_lvl(d->w, t);
    if (d->nall < FD_MAXALL) d->all[d->nall++] = (unsigned char)b;
    return b;
}

static int fdr_bit(struct fdrd *d)
{
    int b = fdr_raw(d);
    if (b < 0) return -1;
    if (d->stuffing && d->run_len == 5) {
        if (b == d->run_bit) d->nerr++; else d->stuff++;
        d->run_bit = b; d->run_len = 1;
        b = fdr_raw(d);
        if (b < 0) return -1;
    }
    if (b == d->run_bit && d->run_len) d->run_len++; else { d->run_bit = b; d->run_len = 1; }
    return b;
}

struct fdf {
    int t, t_end, fd, ext, ident, brs, esi, dlc, nd, crcn, crc, crc_ok, sc, sc_ok, ack, complete, eof, nerr, stuff, nbits, k, ndata;
    unsigned char data[64];
};

static void fd_frame(struct wave *w, int ts, int Tn, int Td, struct fdf *f)
{
    static struct fdrd d;
    memset(f, 0, sizeof *f);
    f->t = ts; f->k = 1;
    d.w = w; d.tb = ts; d.T = Tn; d.run_bit = 0; d.run_len = 0; d.stuffing = 1; d.stuff = 0; d.nerr = 0; d.first = 1; d.nall = 0;
#define FB(var_) int var_ = fdr_bit(&d); if (var_ < 0 || d.nerr) goto fin
    {
        FB(sof);
        if (sof != 0) { d.nerr++; goto fin; }
        int ident = 0;
        for (int i = 0; i < 11; i++) { FB(b); ident = (ident << 1) | b; }
        FB(b1); FB(b2);
        int fdf;
        if (b2) {
            f->ext = 1;
            for (int i = 0; i < 18; i++) { FB(b); ident = (ident << 1) | b; }
            FB(rrs); (void)rrs;
            FB(fdf_);
            fdf = fdf_;
        } else { (void)b1; FB(fdf_); fdf = fdf_; }
        f->ident = ident;
        if (!fdf) goto fin;
        f->fd = 1;
        FB(r0);
        if (r0) { d.nerr++; goto fin; }
        FB(brs);
        f->brs = brs;
        if (brs) {                                                       /* the bit rate switches at the sample point of BRS */
            int tbrs = d.last_start, eb = tbrs + Tn * 4 / 5 + Td / 5;
            int k = w_cnt(w, eb - Td * 4 / 10, 1);
            while (k < w->ne && w->t[k] <= eb + Td * 4 / 10) { if (!w_rising(w, k)) { eb = w->t[k]; break; } k++; }
            d.tb = eb; d.T = Td;
        }
        FB(esi);
        f->esi = esi;
        int dlc = 0;
        for (int i = 0; i < 4; i++) { FB(b); dlc = (dlc << 1) | b; }
        f->dlc = dlc;
        int nbytes = fd_dlc_len[dlc];
        f->ndata = nbytes;
        for (int i = 0; i < nbytes; i++) {
            int v = 0;
            for (int q = 0; q < 8; q++) { FB(b); v = (v << 1) | b; }
            f->data[f->nd++] = (unsigned char)v;
        }
        int ncrc_in = d.nall, nstuff = d.stuff;
        d.stuffing = 0;
        int crclen = nbytes > 16 ? 21 : 17, prev = ncrc_in ? d.all[ncrc_in - 1] : 1, sc = 0;
        unsigned crc = 0;
        for (int i = 0; i < 4 + crclen; i++) {
            if (i % 4 == 0) {                                            /* fixed stuff bit: the opposite of the bit before it */
                int fsb = fdr_raw(&d);
                if (fsb < 0) goto fin;
                if (fsb == prev) d.nerr++;
                prev = fsb;
            }
            int b = fdr_raw(&d);
            if (b < 0) goto fin;
            prev = b;
            if (i < 4) sc = (sc << 1) | b; else crc = (crc << 1) | b;
        }
        f->crcn = crclen; f->crc = (int)crc;
        f->crc_ok = crc_fd(d.all, ncrc_in, crclen) == crc;
        int cnt = nstuff & 7, gray = cnt ^ (cnt >> 1), par = ((gray >> 2) ^ (gray >> 1) ^ gray) & 1;
        f->sc = sc >> 1; f->sc_ok = sc == ((gray << 1) | par);
        if (d.nerr) goto fin;
        int dl = fdr_raw(&d);                                            /* CRC delimiter: still the data rate, back to the nominal rate at its sample point */
        if (dl < 0) goto fin;
        if (!dl) d.nerr++;
        d.tb = d.last_start + Td * 4 / 5 + Tn / 5; d.T = Tn;
        int a = fdr_raw(&d), ad = fdr_raw(&d);
        if (a < 0 || ad < 0) goto fin;
        f->ack = a == 0;
        if (!ad) d.nerr++;
        f->complete = 1;
        for (int i = 0; i < 7; i++) {
            int v = fdr_raw(&d);
            if (v < 0) break;
            if (v != 1) { d.nerr++; break; }
            f->eof++;
        }
    }
fin:
#undef FB
    f->stuff = d.stuff; f->nerr = d.nerr; f->nbits = d.nall; f->t_end = d.tb;
}

static int fdf_ok(const struct fdf *f) { return f->fd && f->complete && !f->nerr && f->crc_ok && f->sc_ok; }
static int fdf_struct(const struct fdf *f) { return f->fd && f->complete && !f->nerr; }

/* one frame at ts: the data rate is tried as nominal / k (the last successful k first) */
static void fd_try(struct wave *w, int ts, int Tn, int *khint, struct fdf *f)
{
    static const unsigned char ks[] = {2, 4, 5, 8, 3, 6, 10, 16, 12, 7, 9, 20};
    fd_frame(w, ts, Tn, Tn, f);
    if (!f->fd || !f->brs) return;
    static struct fdf g;
    int best = -1, bscore = -1000000000, tried = 0;
    int cand[1 + sizeof ks];
    cand[tried++] = *khint > 1 ? *khint : 0;
    for (unsigned i = 0; i < sizeof ks; i++) if (ks[i] != *khint) cand[tried++] = ks[i];
    static struct fdf keep;
    for (int ci = 0; ci < tried; ci++) {
        int k = cand[ci], Td = k ? Tn / k : 0;
        if (k < 2 || Td < 3 * Q) continue;
        fd_frame(w, ts, Tn, Td, &g);
        g.k = k;
        int score = -g.nerr * 100000 + (g.complete ? 50000 : 0) + (g.crc_ok ? 10000 : 0) + (g.sc_ok ? 5000 : 0) + g.nbits;
        if (score > bscore) { bscore = score; best = k; keep = g; }
        if (fdf_ok(&g)) break;
    }
    if (best >= 0) { *f = keep; if (fdf_ok(f)) *khint = best; }
}

static int fd_stream(struct wave *w, int Tn, int *khint, struct fdf *fr, int maxf, int *n_classic)
{
    int nf = 0, t = 0;
    *n_classic = 0;
    while (nf < maxf) {
        int k = w_edge_after(w, t, 0, 0);
        if (k < 0) break;
        int ts = w->t[k];
        int idle = ts - (k > 0 ? w->t[k - 1] : 0);
        if ((k > 0 && idle < Tn * 13 / 2) || (k == 0 && idle < 2 * Tn) || (!w->init && k == 0)) { t = ts + 26; continue; }
        fd_try(w, ts, Tn, khint, &fr[nf]);
        if (!fr[nf].fd) {                                                /* a classic frame (or noise): skip it */
            struct cfr cf;
            can_frame(w, ts, Tn, &cf);
            (*n_classic) += cfr_ok(&cf);
            t = cfr_ok(&cf) ? imax(cf.t_end - Tn / 2, ts + Q) : ts + Tn / 2;
            continue;
        }
        t = fdf_struct(&fr[nf]) ? imax(fr[nf].t_end - Tn / 2, ts + Q) : ts + Tn / 2;
        nf++;
    }
    return nf;
}

static void sb_rate_s(struct sb *s, unsigned bps)           /* "500k", "2M", "1.5M" */
{
    if (bps >= 1000000) { sb_milli(s, bps / 1000); sb_c(s, 'M'); }
    else { sb_milli(s, bps); sb_c(s, 'k'); }
}

static int dec_canfd(struct chan *c, int src, int diff, int flip)
{
    if (!dig_ok(c, 6)) return 0;
    int pns = c->period_ns;
    if (chan_grid(c) && c->grid_n >= 6) { if (c->grid_T < 0) return 0; }
    static struct fdf fr[CMAXF];
    int bk_ok = -1, bk_st = 0, bk_fd = 0, bk_ninv = 0, bT = 0, binv = 0, bri = -1, khint = 0;
    for (int ri = 0; ri < N_CANR; ri++) {
        int T = (int)(256000000000LL / ((i64)can_rates[ri] * pns));
        if (T < 4 * Q) continue;
        if (c->grid_state > 0 && c->grid_n >= 6 && T * 10 < c->grid_T * 8) continue;     /* the nominal bit cannot be shorter than the shortest bit seen */
        for (int inv = 0; inv < 2; inv++) {
            struct wave w;
            wave_of(&w, &c->e, inv ^ flip);
            int ncl;
            int nf = fd_stream(&w, T, &khint, fr, CMAXF, &ncl), ok = 0, st = 0;
            for (int i = 0; i < nf; i++) { ok += fdf_ok(&fr[i]); st += fdf_struct(&fr[i]); }
            int better = nf > 0 && (bri < 0 || ok > bk_ok || (ok == bk_ok && (st > bk_st || (st == bk_st && (nf > bk_fd || (nf == bk_fd && (!inv) > bk_ninv))))));
            if (better) { bk_ok = ok; bk_st = st; bk_fd = nf; bk_ninv = !inv; bT = T; binv = inv; bri = ri; }
        }
        if (bk_ok >= 1 && bk_ok == bk_fd) break;
    }
    if (bri < 0) return 0;
    int T = bT, ncl;
    struct wave w;
    wave_of(&w, &c->e, binv ^ flip);
    int nf = fd_stream(&w, T, &khint, fr, CMAXF, &ncl);
    if (!nf) return 0;
    int n_ok = 0, n_st = 0, any_ack = 0, kmax = 1, nid = 0, any_ext = 0;
    unsigned ids[CMAXF];
    for (int i = 0; i < nf; i++) {
        if (fdf_ok(&fr[i])) { n_ok++; if (fr[i].ack) any_ack = 1; }
        n_st += fdf_struct(&fr[i]);
        if (fr[i].brs && fdf_struct(&fr[i]) && fr[i].k > kmax) kmax = fr[i].k;
        any_ext |= fr[i].ext;
        int seen = 0;
        for (int j = 0; j < nid; j++) if (ids[j] == (unsigned)fr[i].ident) seen = 1;
        if (!seen) ids[nid++] = (unsigned)fr[i].ident;
    }
    for (int i = 1; i < nid; i++) { unsigned v = ids[i]; int j = i; for (; j > 0 && ids[j - 1] > v; j--) ids[j] = ids[j - 1]; ids[j] = v; }
    u64 bitrate = (u64)(256000000000LL / ((i64)T * pns));
    unsigned snapped = snap_rate(bitrate, can_rates, N_CANR, 30);
    int conf;
    if (n_ok >= 1) conf = 90 + (any_ack ? 3 : 0) + (snapped ? 4 : 0) - 10 * (nf - n_ok) / nf;
    else if (n_st >= 1) conf = 75;
    else {                                                                /* cut frames: the header and the data phase read without an error */
        int good = 0;
        for (int i = 0; i < nf; i++) if (!fr[i].nerr && fr[i].nbits >= 40 && (!fr[i].brs || fr[i].k > 1)) good = 1;
        conf = good && fr[0].nbits >= 400 ? 45 : 30;                      /* a cut frame alone is weak evidence (a fast bus can look like a header) */
    }
    struct bres *o = res_new(DK_CANFD, src);
    o->diff = diff; o->idle_low = binv;
    o->conf = iclamp(conf, 5, 99);
    o->rate = snapped ? snapped : (unsigned)bitrate;
    o->bit_ns = (unsigned)((i64)T * pns / Q);
    o->rate2 = o->rate * (unsigned)kmax;
    o->fast_ns = o->bit_ns / (unsigned)kmax;
    o->crc_ok = n_ok;
    int partial = fr[0].t < 2 * T;
    for (int i = 0; i < nf; i++) if (!fr[i].complete) partial = 1;
    o->partial = partial;
    o->id = (int)ids[0]; o->nbad = nid; o->units = n_ok * 4 + nid;
    o->variant = any_ext;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    int shown = 0;
    for (int i = 0; i < nf && s.n < 50; i++) {
        const struct fdf *f = &fr[i];
        if (shown++) sb_s(&s, "; ");
        sb_s(&s, "0x"); sb_x(&s, (unsigned)f->ident, 1);
        if (f->ext) sb_c(&s, 'x');
        sb_s(&s, " ["); sb_u(&s, (u64)f->ndata); sb_s(&s, "]");
        for (int q = 0; q < f->nd && q < 8; q++) { sb_c(&s, ' '); sb_x(&s, f->data[q], 2); }
        if (f->nd > 8) sb_s(&s, " ..");
        if (!f->complete) sb_s(&s, " (partial)");
    }
    sb_init(&s, o->info, sizeof o->info);
    if (n_ok) { sb_s(&s, "CRC ok at "); sb_rate_s(&s, o->rate); if (kmax > 1) { sb_c(&s, '/'); sb_rate_s(&s, o->rate2); } sb_s(&s, " ("); sb_u(&s, (u64)n_ok); sb_s(&s, " of "); sb_u(&s, (u64)nf); sb_s(&s, " frames)"); }
    else if (n_st) { sb_s(&s, "CRC BAD at "); sb_rate_s(&s, o->rate); if (kmax > 1) { sb_c(&s, '/'); sb_rate_s(&s, o->rate2); } }
    else sb_s(&s, "FD frame cut, CRC not verified");
    return 1;
}

/* DMX512 */
struct dfr { int has_t, brk_us, mab_us, has_sc, sc, nslots, complete, errs, cut, first[8]; };
#define DMX_BIT_NS 4000

static int dec_dmx(struct chan *c, int src, int diff)
{
    if (!c->have || !c->usable || !c->bimodal || !c->edge_ok || c->period_ns > 1300) return 0;
    struct wave w;
    wave_of(&w, &c->e, 0);
    int pns = c->period_ns;
    int T = (int)((i64)DMX_BIT_NS * Q / pns);
    static int bs[16], be[16];
    int nb = 0;
    for (int k = 0; k <= c->e.n && nb < 16; k++) {                       /* low runs of at least 40 us */
        int a = k ? c->e.t[k - 1] : 0, b = k < c->e.n ? c->e.t[k] : NQ;
        int lvl = c->e.init ^ (k & 1);
        if (lvl) continue;
        if ((i64)(b - a) * pns / Q >= 40000) { bs[nb] = a; be[nb] = b; nb++; }
    }
    static struct dfr fr[16];
    static struct ufr uf[UMAXF];
    static const struct ufmt f82 = {8, 0, 2};
    int nfr = 0;
    for (int i = 0; i < nb; i++) {
        struct dfr *d = &fr[nfr++];
        memset(d, 0, sizeof *d);
        int a = bs[i], b = be[i];
        d->cut = a == 0;
        d->brk_us = (int)((i64)(b - a) * pns / Q / 1000);
        if (b >= NQ) continue;                                           /* break runs to the end of the record */
        int k = w_edge_after(&w, b + 1, 0, 0);
        int mab_end = k >= 0 ? w.t[k] : NQ;
        d->mab_us = (int)((i64)(mab_end - b) * pns / Q / 100);          /* x10 us */
        int t_next = i + 1 < nb ? bs[i + 1] : NQ;
        int tr, ld;
        int nf = uart_stream(&w, T, &f82, b, t_next, uf, UMAXF, &tr, &ld, -1);
        int nok = 0;
        for (int j = 0; j < nf; j++) {
            if (!uf[j].ok) continue;
            if (nok == 0) { d->has_sc = 1; d->sc = uf[j].byte; }
            else if (nok - 1 < 8) d->first[nok - 1] = uf[j].byte;
            nok++;
        }
        d->nslots = nok > 0 ? nok - 1 : 0;
        d->errs = nf - nok;
        d->complete = i + 1 < nb;
        d->has_t = 1;
    }
    if (!nfr) {                                                          /* no break: a plain 250 kBd 8N2 stream? */
        int tr, ld;
        int nf = uart_stream(&w, T, &f82, 0, -1, uf, UMAXF, &tr, &ld, -1);
        int good = 0;
        for (int j = 0; j < nf; j++) good += uf[j].ok;
        if (good >= 3 && good * 10 > 9 * nf) {
            struct bres *o = res_new(DK_DMX, src);
            o->diff = diff; o->conf = good >= 8 ? 50 : 45; o->partial = 1; o->bit_ns = DMX_BIT_NS; o->rate = 250000; o->id = good;
            struct sb s; sb_init(&s, o->info, sizeof o->info);
            sb_u(&s, (u64)good); sb_s(&s, " slots at 250 kBd 8N2, no break");
            return 1;
        }
        return 0;
    }
    const struct dfr *f = 0;
    for (int i = 0; i < nfr; i++) if (fr[i].has_sc) { f = &fr[i]; break; }
    struct bres *o = res_new(DK_DMX, src);
    o->diff = diff; o->bit_ns = DMX_BIT_NS; o->rate = 250000;
    if (!f) {
        o->conf = 30; o->partial = 1;
        struct sb s; sb_init(&s, o->info, sizeof o->info);
        sb_s(&s, "break seen, no data after it");
        return 1;
    }
    int ok_break = f->brk_us >= 88, ok_mab = f->mab_us >= 80;
    int conf = 55 + (ok_break ? 15 : 0) + (ok_mab ? 10 : 0) + (f->errs == 0 ? 10 : 0) + (f->nslots >= 3 ? 5 : 0);
    if (!ok_break && !f->cut) conf -= 30;
    if (f->errs > imax(1, f->nslots / 4)) conf -= 30;
    if (f->nslots < 3) conf = imin(conf, 35);
    o->conf = iclamp(conf, 5, 98);
    o->partial = !f->complete || f->cut;
    o->id = f->nslots; o->units = f->nslots / 4;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    sb_s(&s, "SC "); sb_x(&s, (unsigned)f->sc, 2); sb_c(&s, ':');
    for (int i = 0; i < f->nslots && i < 8; i++) { sb_c(&s, ' '); sb_u(&s, (u64)f->first[i]); }
    if (f->nslots > 8) sb_s(&s, " ...");
    sb_init(&s, o->info, sizeof o->info);
    sb_s(&s, "break "); sb_u(&s, (u64)f->brk_us); sb_s(&s, " us, MAB "); sb_milli(&s, (u64)f->mab_us * 100); sb_s(&s, " us");
    return 1;
}

/* I2C */
struct i2ct { int t, addr, rw, ack, nd, stop, restart, leftover, ten; unsigned char d[6], dack[6]; };
#define I2C_MAXT 12
struct i2ev { int t; unsigned char kind, v; };                          /* kind 0 START, 1 STOP, 2 bit */
#define I2C_MAXEV 1024

static int i2c_decode(struct chan *sda, struct chan *scl, struct i2ct *tx, int *orphan, unsigned *fscl, int *n_sp, int *n_b)
{
    SCRATCH;
    static struct i2ev spv[512], bv[512], ev[I2C_MAXEV];
    struct wave ws, wc;
    wave_of(&ws, &sda->e, 0);
    wave_of(&wc, &scl->e, 0);
    int ns = 0, nbv = 0;
    for (int k = 0; k < sda->e.n && ns < 512; k++) {
        int t = sda->e.t[k];
        if (w_lvl(&wc, t)) { spv[ns].t = t; spv[ns].kind = w_rising(&ws, k) ? 1 : 0; spv[ns].v = 0; ns++; }
    }
    int *rt = pool_alloc(MAXE); int *ft = pool_alloc(MAXE); int *hi = pool_alloc(MAXE);
    int nr = edge_times(&scl->e, 1, rt), nf = edge_times(&scl->e, 0, ft), nh = 0;
    for (int i = 0; i < nr; i++) {
        int j = 0;
        while (j < nf && ft[j] <= rt[i]) j++;
        if (j < nf) hi[nh++] = ft[j] - rt[i];
    }
    int hhalf = Q / 2;                                                   /* 0.5 sample if nothing is known */
    if (nh) { isort(hi, nh); hhalf = median_sorted(hi, nh) / 2; }
    else hhalf = Q;
    for (int i = 0; i < nr && nbv < 512; i++) { bv[nbv].t = rt[i]; bv[nbv].kind = 2; bv[nbv].v = (unsigned char)w_lvl(&ws, rt[i] + hhalf / 2); nbv++; }
    int ne = 0, a = 0, b = 0;
    while ((a < ns || b < nbv) && ne < I2C_MAXEV) {
        if (b >= nbv || (a < ns && spv[a].t <= bv[b].t)) ev[ne++] = spv[a++];
        else ev[ne++] = bv[b++];
    }
    int nt = 0, cur = -1, nbits = 0, bits[9];
    *orphan = 0;
    for (int i = 0; i < ne; i++) {
        const struct i2ev *e = &ev[i];
        if (e->kind == 0) {
            int had = cur >= 0;
            if (had) {
                if (nbits == 1) nbits = 0;
                tx[cur].leftover = nbits;
                nt++;
            }
            if (nt >= I2C_MAXT) { cur = -1; break; }
            cur = nt;
            memset(&tx[cur], 0, sizeof tx[cur]);
            tx[cur].t = e->t; tx[cur].addr = -1; tx[cur].restart = had;
            nbits = 0;
        } else if (e->kind == 1) {
            if (cur < 0) continue;
            if (nbits == 1 && tx[cur].addr >= 0) nbits = 0;
            tx[cur].leftover = nbits; tx[cur].stop = 1;
            nt++; cur = -1; nbits = 0;
        } else {
            if (cur < 0) { (*orphan)++; continue; }
            bits[nbits++] = e->v;
            if (nbits == 9) {
                int val = 0;
                for (int k = 0; k < 8; k++) val = (val << 1) | bits[k];
                int ack = bits[8] == 0;
                if (tx[cur].addr < 0) { tx[cur].addr = val >> 1; tx[cur].rw = val & 1; tx[cur].ack = ack; tx[cur].ten = (val >> 3) == 0x1E; }
                else if (tx[cur].nd < 6) { tx[cur].d[tx[cur].nd] = (unsigned char)val; tx[cur].dack[tx[cur].nd] = (unsigned char)ack; tx[cur].nd++; }
                nbits = 0;
            }
        }
    }
    if (cur >= 0 && nt < I2C_MAXT) { tx[cur].leftover = nbits; nt++; }
    int sp = 0, bb = 0;
    for (int i = 0; i < ne; i++) { if (ev[i].kind < 2) sp++; else bb++; }
    *n_sp = sp; *n_b = bb;
    *fscl = 0;
    if (nr >= 3) {
        int *d = pool_alloc(MAXE);
        for (int i = 0; i + 1 < nr; i++) d[i] = rt[i + 1] - rt[i];
        int nd = nr - 1;
        isort(d, nd);
        int mn = pctl(d, nd, 25), k = 0;
        int *inb = pool_alloc(MAXE);
        for (int i = 0; i < nd; i++) if ((i64)d[i] * 2 < (i64)mn * 3) inb[k++] = d[i];
        if (k) *fscl = (unsigned)(256000000000LL / ((i64)median_sorted(inb, k) * sda->period_ns));
    }
    return nt;
}

static int near_rate(unsigned f, unsigned s, int pct) { return (u64)iabs((int)f - (int)s) * 100 < (u64)pct * s; }

static int dec_i2c(struct chan *a, struct chan *b)
{
    if (!dig_ok(a, 2) || !dig_ok(b, 2)) return 0;
    if (a->e.n > 512 || b->e.n > 512) return 0;
    static struct i2ct tx[2][I2C_MAXT];
    int best = -1, best_sc = -1, best_nt = 0, best_orphan = 0;
    unsigned best_f = 0;
    for (int ord = 0; ord < 2; ord++) {
        struct chan *sda = ord ? b : a, *scl = ord ? a : b;
        int len_s, len_c;
        int idle = w_longest(&sda->e, &len_s) && w_longest(&scl->e, &len_c);
        int orphan, n_sp, n_b;
        unsigned f;
        int nt = i2c_decode(sda, scl, tx[ord], &orphan, &f, &n_sp, &n_b);
        int nad = 0, acked = 0, stops = 0, leftstop = 0, reserved_only = 1;
        for (int i = 0; i < nt; i++) {
            if (tx[ord][i].addr < 0) continue;
            nad++; acked += tx[ord][i].ack; stops += tx[ord][i].stop;
            if (tx[ord][i].leftover && tx[ord][i].stop) leftstop++;
            if (!(tx[ord][i].addr <= 7 || tx[ord][i].addr >= 0x78)) reserved_only = 0;
        }
        if (!nad) continue;
        int sc = 35 + 25 * acked / nad + (stops > 0 ? 10 : 0) + (idle ? 10 : 0);
        if (f && (near_rate(f, 10000, 20) || near_rate(f, 50000, 20) || near_rate(f, 100000, 20) || near_rate(f, 400000, 20) || near_rate(f, 1000000, 20))) sc += 10;
        sc -= 15 * leftstop;
        if (n_sp * 10 > 3 * n_b + 20) sc = imin(sc, 30);
        if (!acked) sc = imin(sc, 45);
        if (reserved_only) sc = imin(sc, 45);
        if (!(f && (near_rate(f, 10000, 25) || near_rate(f, 50000, 25) || near_rate(f, 100000, 25) || near_rate(f, 400000, 25) || near_rate(f, 1000000, 25) || near_rate(f, 3400000, 25)))) sc = imin(sc, 50);
        if (best < 0 || sc > best_sc) { best = ord; best_sc = sc; best_nt = nt; best_orphan = orphan; best_f = f; }
    }
    if (best < 0) return 0;
    struct i2ct *t = tx[best];
    int nad = 0, acked = 0;
    unsigned addrs[I2C_MAXT];
    int na = 0;
    for (int i = 0; i < best_nt; i++) if (t[i].addr >= 0) {
        nad++; acked += t[i].ack;
        int seen = 0;
        for (int j = 0; j < na; j++) if (addrs[j] == (unsigned)t[i].addr) seen = 1;
        if (!seen) addrs[na++] = (unsigned)t[i].addr;
    }
    for (int i = 1; i < na; i++) { unsigned v = addrs[i]; int j = i; for (; j > 0 && addrs[j - 1] > v; j--) addrs[j] = addrs[j - 1]; addrs[j] = v; }
    struct bres *o = res_new(DK_I2C, 2);
    o->conf = iclamp(best_sc, 5, 97);
    o->rate = best_f; o->order1 = best == 0;                              /* order 0: CH1 = SDA */
    o->id = na ? (int)addrs[0] : -1;
    o->naddr = imin(na, 4);
    for (int i = 0; i < o->naddr; i++) o->addrs[i] = (unsigned char)addrs[i];
    o->units = na * 3; o->nbad = na;
    o->bit_ns = best_f ? (unsigned)(1000000000ULL / best_f) : 0;
    int partial = best_orphan != 0;
    for (int i = 0; i < best_nt; i++) {
        int complete = t[i].addr >= 0 && t[i].stop && t[i].leftover == 0;
        if (!complete) partial = 1;
    }
    if (best_nt && !t[best_nt - 1].stop) partial = 1;
    o->partial = partial;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    int shown = 0;
    for (int i = 0; i < best_nt && s.n < 60; i++) {
        if (t[i].addr < 0) continue;
        if (shown++) sb_s(&s, "; ");
        sb_c(&s, t[i].rw ? 'R' : 'W'); sb_c(&s, ' '); sb_x(&s, (unsigned)t[i].addr, 2);
        if (!t[i].ack) sb_s(&s, "(NAK)");
        sb_c(&s, ':');
        for (int k = 0; k < t[i].nd; k++) { sb_c(&s, ' '); sb_x(&s, t[i].d[k], 2); if (!t[i].dack[k]) sb_c(&s, '!'); }
    }
    sb_init(&s, o->info, sizeof o->info);
    sb_u(&s, (u64)nad); sb_s(&s, " transaction(s), "); sb_u(&s, (u64)acked); sb_s(&s, " acknowledged");
    return 1;
}

/* SPI */
#define SPI_MAXB 12
struct spiburst { int nbits, nbytes, complete; unsigned char data[24]; };
struct spir { int setup_ok, cnst, reg, cpol, cpha, mode, maj, tot, nb, nbytes_all, mult8, P, tot_bytes; struct spiburst b[SPI_MAXB]; };

/* spi._clock_period: period from same-polarity edges. Returns 0 or fills P (Q8), reg (percent), the edge times used */
static int spi_clock_period(const int *tr, int nr, const int *tf, int nf, int *P, int *reg, const int **ref, int *nref)
{
    SCRATCH;
    int *d = pool_alloc(MAXE); int *inb = pool_alloc(MAXE);
    int found = 0, best_len = 0, best_reg = 0;
    for (int w = 0; w < 2; w++) {
        const int *tt = w ? tf : tr;
        int n = w ? nf : nr;
        if (n < 5) continue;
        int nd = n - 1;
        for (int i = 0; i < nd; i++) d[i] = tt[i + 1] - tt[i];
        int *srt = pool_alloc(MAXE);
        for (int i = 0; i < nd; i++) srt[i] = d[i];
        isort(srt, nd);
        int mn = pctl(srt, nd, 20), k = 0;
        for (int i = 0; i < nd; i++) if ((i64)d[i] * 2 < (i64)mn * 3) inb[k++] = d[i];
        if (k < 4) continue;
        isort(inb, k);
        int Pm = median_sorted(inb, k), near = 0;
        for (int i = 0; i < k; i++) if (iabs(inb[i] - Pm) * 100 < 15 * Pm) near++;
        int rg = near * 100 / k;
        if (!found || k > best_len || (k == best_len && rg > best_reg)) { found = 1; best_len = k; best_reg = rg; *P = Pm; *reg = rg; *ref = tt; *nref = n; }
    }
    return found;
}

static int spi_try(struct chan *clk, struct chan *dat, struct spir *r)
{
    SCRATCH;
    if (clk->e.n < 10) return 0;
    int *tr = pool_alloc(MAXE); int *tf = pool_alloc(MAXE); int *dt = pool_alloc(MAXE);
    int nr = edge_times(&clk->e, 1, tr), nf = edge_times(&clk->e, 0, tf);
    int P, reg, nref;
    const int *ref;
    if (!spi_clock_period(tr, nr, tf, nf, &P, &reg, &ref, &nref)) return 0;
    int minw = imax(Q, P * 12 / 100);
    edges_clean(&clk->e, &tmp_e[1], minw);
    edges_clean(&dat->e, &tmp_e[2], minw);
    if (tmp_e[1].n < 10) return 0;
    nr = edge_times(&tmp_e[1], 1, tr); nf = edge_times(&tmp_e[1], 0, tf);
    if (!spi_clock_period(tr, nr, tf, nf, &P, &reg, &ref, &nref)) return 0;
    struct wave wd;
    wave_of(&wd, &tmp_e[2], 0);
    int ndt = tmp_e[2].n;
    for (int i = 0; i < ndt; i++) dt[i] = tmp_e[2].t[i];
    int G = P * 22 / 10;
    int cpol = w_longest(&tmp_e[1], 0);
    int ph_a = 0, ph_b = 0;
    for (int i = 0; i < ndt; i++) {
        int te = dt[i];
        int lo = 0, hi = nr;                                              /* j = last rising edge <= te */
        while (lo < hi) { int m = (lo + hi) / 2; if (tr[m] <= te) lo = m + 1; else hi = m; }
        int j = lo - 1;
        if (j < 0 || j >= nr - 1 || tr[j + 1] - tr[j] > G || (i64)(te - tr[j]) * 10 > (i64)P * 12) continue;
        i64 ph = (i64)(te - tr[j]) * 100 / (tr[j + 1] - tr[j]);
        if (ph >= 20 && ph < 95) ph_b++; else ph_a++;
    }
    int tot = ph_a + ph_b, sample_rising, maj;
    if (tot) { sample_rising = ph_b >= ph_a; maj = imax(ph_a, ph_b) * 100 / tot; }
    else { sample_rising = cpol == 0; maj = 0; }
    int leading_rising = cpol == 0;
    int cpha = sample_rising == leading_rising ? 0 : 1;
    const int *st = sample_rising ? tr : tf;
    int nst = sample_rising ? nr : nf;
    r->nb = 0; r->nbytes_all = 0; r->mult8 = 0; r->tot_bytes = 0;
    int s0 = 0;
    for (int i = 0; i <= nref; i++) {                                     /* bursts: runs of clock periods without a gap */
        if (i < nref && i > 0 && ref[i] - ref[i - 1] <= G) continue;
        if (i == 0) continue;
        int e0 = i - 1;
        if (e0 - s0 + 1 >= 4 && r->nb < SPI_MAXB) {
            int lo = ref[s0] - P * 9 / 10, hi = ref[e0] + P * 9 / 10;
            struct spiburst *bu = &r->b[r->nb++];
            memset(bu, 0, sizeof *bu);
            int bits = 0, byte = 0;
            for (int k = 0; k < nst; k++) {
                if (st[k] < lo || st[k] > hi) continue;
                int v = w_lvl(&wd, st[k]);
                byte = (byte << 1) | v;
                if (++bits % 8 == 0) { if (bu->nbytes < 24) bu->data[bu->nbytes] = (unsigned char)byte; bu->nbytes++; byte = 0; }
            }
            bu->nbits = bits;
            bu->complete = ref[s0] > 2 * P && ref[e0] < NQ - 2 * P && bits % 8 == 0;
            r->tot_bytes += bu->nbytes;
        }
        s0 = i;
    }
    if (!r->nb) return 0;
    int near = 0;
    for (int k = 0; k < nst; k++) {
        int lo = 0, hi = ndt;
        while (lo < hi) { int m = (lo + hi) / 2; if (dt[m] < st[k]) lo = m + 1; else hi = m; }
        int dmin = 1 << 30;
        if (lo < ndt) dmin = imin(dmin, dt[lo] - st[k]);
        if (lo > 0) dmin = imin(dmin, st[k] - dt[lo - 1]);
        if ((i64)dmin * 100 < (i64)P * 12) near++;
    }
    r->setup_ok = 100 - near * 100 / imax(nst, 1);
    int cn = 1, nb = 0, first = -1, n_all = 0;
    for (int i = 0; i < r->nb; i++) for (int k = 0; k < r->b[i].nbytes && k < 24; k++) {
        n_all++;
        if (first < 0) first = r->b[i].data[k]; else if (r->b[i].data[k] != first) cn = 0;
    }
    (void)nb;
    r->cnst = n_all >= 2 && cn && r->tot_bytes >= 2;
    r->reg = reg; r->cpol = cpol; r->cpha = cpha; r->mode = cpol * 2 + cpha; r->maj = maj; r->tot = tot; r->P = P;
    int m8 = 0;
    for (int i = 0; i < r->nb; i++) m8 += r->b[i].nbits % 8 == 0;
    r->mult8 = m8 * 100 / r->nb;
    return 1;
}

static int dec_spi(struct chan *a, struct chan *b)
{
    if (!dig_ok(a, 2) || !dig_ok(b, 2)) return 0;
    static struct spir r[2];
    int best = -1, best_sc = -1;
    for (int ord = 0; ord < 2; ord++) {
        struct chan *clk = ord ? b : a, *dat = ord ? a : b;
        if (!spi_try(clk, dat, &r[ord])) continue;
        struct spir *p = &r[ord];
        int sc = 25 + 20 * p->reg / 100 + 20 * (p->tot >= 4 ? p->maj : imin(30, p->maj)) / 100 + 20 * p->mult8 / 100 + 5 * imin(p->nb, 2);
        if (p->setup_ok < 70) sc = imin(sc, 30);
        if (p->cnst) sc = imin(sc, 30);
        if (p->tot_bytes < 2) sc = imin(sc, 35);
        if (best < 0 || sc > best_sc) { best = ord; best_sc = sc; }
    }
    if (best < 0) return 0;
    struct spir *p = &r[best];
    struct chan *clk = best ? b : a;
    struct bres *o = res_new(DK_SPI, 2);
    o->conf = iclamp(best_sc, 5, 95);
    o->order1 = best == 0;                                                /* 1: CH1 = CLK */
    o->id = p->mode;
    o->units = 4;
    o->rate = (unsigned)(256000000000LL / ((i64)p->P * clk->period_ns));
    o->bit_ns = (unsigned)((i64)p->P * clk->period_ns / Q);
    o->clk_idle_high = p->cpol;
    int partial = 0;
    for (int i = 0; i < p->nb; i++) if (!p->b[i].complete) partial = 1;
    o->partial = partial;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    for (int i = 0; i < p->nb && s.n < 60; i++) {
        if (i) sb_s(&s, " | ");
        for (int k = 0; k < p->b[i].nbytes && k < 24 && s.n < 60; k++) { if (k) sb_c(&s, ' '); sb_x(&s, p->b[i].data[k], 2); }
    }
    sb_init(&s, o->info, sizeof o->info);
    sb_s(&s, "CPOL "); sb_u(&s, (u64)p->cpol); sb_s(&s, " CPHA "); sb_u(&s, (u64)p->cpha); sb_s(&s, ", ");
    sb_u(&s, (u64)p->nb); sb_s(&s, " burst(s), "); sb_u(&s, (u64)p->tot_bytes); sb_s(&s, " byte(s)");
    return 1;
}

/* WS2812 / WS2811 */
static int dec_ws2812(struct chan *c, int src)
{
    SCRATCH;
    if (!dig_ok(c, 6) || c->period_ns > 410) return 0;                    /* the 0.4 / 0.8 us high times are not resolved at slower sampling */
    int pns = c->period_ns;
    int idle_high = w_longest(&c->e, 0);
    struct wave w;
    wave_of(&w, &c->e, idle_high);
    int *rt = pool_alloc(MAXE); int *ft = pool_alloc(MAXE);
    int *bt = pool_alloc(MAXE); int *hi_ns = pool_alloc(MAXE); int *per_ns = pool_alloc(MAXE); int *hs = pool_alloc(MAXE);
    int nr = 0, nf = 0;
    for (int k = 0; k < w.ne; k++) { if (w_rising(&w, k)) rt[nr++] = w.t[k]; else ft[nf++] = w.t[k]; }
    if (nr < 4) return 0;
    int nbit = 0, fj = 0;
    for (int i = 0; i < nr; i++) {
        while (fj < nf && ft[fj] <= rt[i]) fj++;
        if (fj >= nf) break;
        int f = ft[fj];
        int nxt = i + 1 < nr ? rt[i + 1] : -1;
        if (nxt >= 0 && nxt < f) continue;
        bt[nbit] = rt[i];
        hi_ns[nbit] = (int)((i64)(f - rt[i]) * pns / Q);
        per_ns[nbit] = nxt >= 0 ? (int)((i64)(nxt - rt[i]) * pns / Q) : -1;
        nbit++;
    }
    if (nbit < 4) return 0;
    int nin = 0;
    for (int i = 0; i < nbit; i++) if (per_ns[i] >= 0 && per_ns[i] < 4000) hs[nin++] = per_ns[i];
    if (nin < 3) return 0;
    isort(hs, nin);
    int P = median_sorted(hs, nin);
    int in800 = iabs(P - 1250) * 5 < 1250, in400 = iabs(P - 2500) * 5 < 2500;
    if (c->period_ns > 250 && !in400) return 0;                           /* 800 kHz needs 250 ns or faster; the 400 kHz variant is still readable at 400 ns */
    int thr = P * 48 / 100;
    int *h0 = pool_alloc(MAXE); int *h1 = pool_alloc(MAXE);
    static unsigned char isone[MAXE];
    int n0 = 0, n1 = 0, frac_ok = 0;
    for (int i = 0; i < nbit; i++) {
        isone[i] = hi_ns[i] > thr;
        if (isone[i]) h1[n1++] = hi_ns[i]; else h0[n0++] = hi_ns[i];
        if (hi_ns[i] > P / 5 && hi_ns[i] < P * 8 / 10) frac_ok++;
    }
    isort(h0, n0); isort(h1, n1);
    int m0 = median_sorted(h0, n0), m1 = median_sorted(h1, n1);
    int sc = 0;
    if (in800 || in400) sc += 35;
    if (frac_ok * 10 > 9 * nbit) sc += 20;
    int fine0 = n0 == 0 || iabs(m0 - P * 32 / 100) * 100 < 9 * P;
    int fine1 = n1 == 0 || iabs(m1 - P * 64 / 100) * 100 < 9 * P;
    if (fine0 && fine1) sc += 20;
    if (n0 && n1) { int ratio100 = m1 * 100 / imax(m0, 1); if (ratio100 >= 160 && ratio100 <= 260) sc += 10; }
    static int cutidx[64];
    int ncut = 0;
    for (int i = 0; i + 1 < nbit; i++) {
        int j = 0;
        while (j < nf && ft[j] <= bt[i]) j++;
        if (j >= nf) break;
        int fprev = ft[j];
        i64 gap_us = (i64)(bt[i + 1] - fprev) * pns / Q / 1000;
        if (gap_us >= 50 && ncut < 64) cutidx[ncut++] = i;
    }
    if (ncut) sc += 10;
    if (sc < 40) return 0;
    int npix = 0, partial = 0;
    int first_gap_us = (int)((i64)bt[0] * pns / Q / 1000);
    int lastf = 0;
    while (lastf < nf && ft[lastf] <= bt[nbit - 1]) lastf++;
    int last_gap_us = lastf < nf ? (int)((i64)(NQ - ft[lastf]) * pns / Q / 1000) : 0;
    int nfrm = ncut + 1;
    unsigned firstpx = 0;
    int have_px = 0;
    for (int fi = 0; fi < nfrm; fi++) {
        int s = fi ? cutidx[fi - 1] + 1 : 0, e = fi < ncut ? cutidx[fi] + 1 : nbit;
        int nb = e - s, np = nb / 24;
        int aligned = fi > 0 || first_gap_us >= 50, complete = fi < nfrm - 1 || last_gap_us >= 50;
        if (!(aligned && complete) || nb % 24) partial = 1;
        npix += np;
        if (!have_px && np) {
            unsigned v = 0;
            for (int k = 0; k < 24; k++) v = (v << 1) | isone[s + k];
            firstpx = v; have_px = 1;
        }
    }
    struct bres *o = res_new(DK_WS2812, src);
    o->conf = imin(sc, 98); o->partial = partial; o->rate = in800 ? 800000 : in400 ? 400000 : (unsigned)(1000000000LL / imax(P, 1));
    o->bit_ns = (unsigned)P; o->id = npix; o->units = npix; o->variant = in800 ? 0 : in400 ? 1 : 2;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    if (have_px) { sb_c(&s, '#'); sb_x(&s, ((firstpx >> 8) & 0xFF) << 16 | ((firstpx >> 16) & 0xFF) << 8 | (firstpx & 0xFF), 6); }   /* GRB -> RGB */
    sb_init(&s, o->info, sizeof o->info);
    sb_s(&s, "bit period "); sb_u(&s, (u64)P); sb_s(&s, " ns");
    return 1;
}

/* 1-Wire */
static const struct { unsigned char c; const char *n; } ow_cmds[] = {
    {0x33, "READ ROM"}, {0x55, "MATCH ROM"}, {0xCC, "SKIP ROM"}, {0xF0, "SEARCH ROM"}, {0xEC, "ALARM SEARCH"}, {0x44, "CONVERT T"},
    {0xBE, "READ SCRATCHPAD"}, {0x4E, "WRITE SCRATCHPAD"}, {0x48, "COPY SCRATCHPAD"}, {0xB8, "RECALL E2"}, {0xB4, "READ POWER"}};
static const char *ow_name(int b) { for (unsigned i = 0; i < sizeof ow_cmds / sizeof *ow_cmds; i++) if (ow_cmds[i].c == b) return ow_cmds[i].n; return 0; }

static int dec_onewire(struct chan *c, int src)
{
    SCRATCH;
    if (!dig_ok(c, 2) || c->period_ns > 8000) return 0;
    int pns = c->period_ns;
#define US(x) ((int)((i64)(x) * pns / Q / 100))                          /* Q8 samples -> 0.1 us */
    int *la = pool_alloc(MAXE / 2 + 2); int *lb = pool_alloc(MAXE / 2 + 2);
    int nl = 0;
    for (int k = 0; k <= c->e.n; k++) {
        int a = k ? c->e.t[k - 1] : 0, b = k < c->e.n ? c->e.t[k] : NQ;
        if ((c->e.init ^ (k & 1)) == 0 && nl < MAXE / 2) { la[nl] = a; lb[nl] = b; nl++; }
    }
    int reset = -1;
    for (int i = 0; i < nl; i++) if (lb[i] < NQ && US(lb[i] - la[i]) >= 4000 && US(lb[i] - la[i]) <= 11000) { reset = i; break; }
    int presence = -1, presence_spec = 0, start = 0;
    if (reset >= 0) {
        int rb = lb[reset];
        start = rb;
        for (int i = 0; i < nl; i++) {
            int dur = US(lb[i] - la[i]);
            if (la[i] >= rb && US(la[i] - rb) < 1000 && dur >= 150 && dur <= 3000) {
                presence_spec = US(la[i] - rb) >= 150 && US(la[i] - rb) <= 600 && dur >= 600 && dur <= 2400;
                presence = i; start = lb[i];
                break;
            }
        }
    }
    int *sa = pool_alloc(MAXE / 2 + 2); int *sbit = pool_alloc(MAXE / 2 + 2); int *sdur = pool_alloc(MAXE / 2 + 2);
    int ns = 0;
    for (int i = 0; i < nl; i++) {
        int d = US(lb[i] - la[i]);
        if (la[i] >= start && lb[i] < NQ && d < 2000 && d >= 8) { sa[ns] = la[i]; sdur[ns] = d; sbit[ns] = d < 160 ? 1 : 0; ns++; }
    }
    if (reset < 0 && ns < 8) return 0;
    if (ns < 2 && reset < 0) return 0;
    static unsigned char by[40];
    int nby = 0;
    for (int i = 0; i + 7 < ns && nby < 40; i += 8) {
        int v = 0;
        for (int k = 0; k < 8; k++) v |= sbit[i + k] << k;
        by[nby++] = (unsigned char)v;
    }
    int clusters_ok = 0;
    if (ns) {
        int ones_max = 0, zeros_min = 1 << 30, any1 = 0, any0 = 0;
        for (int i = 0; i < ns; i++) { if (sbit[i]) { any1 = 1; ones_max = imax(ones_max, sdur[i]); } else { any0 = 1; zeros_min = imin(zeros_min, sdur[i]); } }
        clusters_ok = (!any1 || ones_max < 160) && (!any0 || zeros_min >= 200);
    }
    int sc = (reset >= 0 ? 40 : 0) + (presence >= 0 ? 15 : 0) + (clusters_ok && ns >= 8 ? 30 : 0) + (nby ? 10 : 0) + (presence_spec ? 10 : 0);
    int grid_ok = 0;
    if (reset < 0 && ns >= 12) {
        int *dd = pool_alloc(MAXE / 2 + 2);
        for (int i = 0; i + 1 < ns; i++) dd[i] = US(sa[i + 1] - sa[i]);
        int nd = ns - 1;
        int *srt = pool_alloc(MAXE / 2 + 2);
        for (int i = 0; i < nd; i++) srt[i] = dd[i];
        isort(srt, nd);
        int med = median_sorted(srt, nd), near = 0;
        for (int i = 0; i < nd; i++) if (iabs(dd[i] - med) * 10 < med) near++;
        grid_ok = med >= 600 && med <= 950 && near * 100 >= 90 * nd;
        int two = 0, a0 = 0, a1 = 0;
        for (int i = 0; i < ns; i++) { if (sbit[i]) a1 = 1; else a0 = 1; }
        two = a0 && a1;
        if (grid_ok && clusters_ok && two) sc = 60 + (nby && ow_name(by[0]) ? 10 : 0);
    }
    if (ns < 8 && presence < 0) sc = imin(sc, 45);
    if (nby >= 4) {
        int mx = 0, distinct = 0;
        for (int i = 0; i < nby; i++) {
            int cnt = 0, seen = 0;
            for (int j = 0; j < nby; j++) if (by[j] == by[i]) cnt++;
            for (int j = 0; j < i; j++) if (by[j] == by[i]) seen = 1;
            mx = imax(mx, cnt);
            if (!seen) distinct++;
        }
        if (mx * 10 >= 6 * nby) sc = imin(sc, 30);
        if (distinct <= nby / 3) sc = imin(sc, 30);
    }
    if (nby >= 2) {
        int same = 1;
        for (int i = 1; i < nby; i++) if (by[i] != by[0]) same = 0;
        if (same) sc = imin(sc, 30);
    }
    if (presence < 0 && !grid_ok) sc = imin(sc, 50);
    if (reset < 0 && !grid_ok) sc = imin(sc, 30);
    if (sc < 25) return 0;
    struct bres *o = res_new(DK_ONEWIRE, src);
    o->conf = imin(sc, 90);
    o->bit_ns = 70000 / 8; o->id = nby; o->units = nby;
    int leftover = ns % 8;
    int partial = ns ? (reset < 0 || leftover || US(NQ - sa[ns - 1]) < 1200) : 1;
    o->partial = partial;
    struct sb s; sb_init(&s, o->text, sizeof o->text);
    for (int i = 0; i < nby && s.n < 50; i++) { if (i) sb_c(&s, ' '); sb_x(&s, by[i], 2); }
    if (nby && ow_name(by[0])) { sb_s(&s, " ("); sb_s(&s, ow_name(by[0])); sb_c(&s, ')'); }
    sb_init(&s, o->info, sizeof o->info);
    if (reset >= 0) { sb_s(&s, "reset "); sb_u(&s, (u64)(US(lb[reset] - la[reset]) / 10)); sb_s(&s, " us"); sb_s(&s, presence >= 0 ? ", presence" : ", no presence"); }
    else sb_s(&s, "no reset in record");
    return 1;
#undef US
}

/* signal measurements */
struct meas {
    int ned, nr, nf;
    int periodic, P, jit;          /* period and rms jitter of the edges, Q8 samples */
    int nper100;                   /* periods in the record x100 */
    int duty, dspread;             /* permille, -1 none */
    int clustered, nh;
    int rise, fall, edge_limited;  /* 10-90 % times Q8, -1 none */
};
static int mh[MAXE];               /* high times Q8 of the measured signal */

/* linear fit t_k = t0 + k P of edge times; returns 0 if impossible */
static int edge_fit(const int *t, int n, int *P, int *jit, int *consecutive)
{
    SCRATCH;
    int *d = pool_alloc(MAXE);
    if (n < 3) return 0;
    for (int i = 0; i + 1 < n; i++) d[i] = t[i + 1] - t[i];
    isort(d, n - 1);
    int pm = median_sorted(d, n - 1);
    if (pm <= 0) return 0;
    i64 sk = 0, skk = 0, st = 0, skt = 0;
    int prevk = -1;
    *consecutive = 1;
    for (int i = 0; i < n; i++) {
        i64 rel = t[i] - t[0];
        int k = (t[i] - t[0] + pm / 2) / pm;
        if (i && k - prevk != 1) *consecutive = 0;
        prevk = k;
        sk += k; skk += (i64)k * k; st += rel; skt += (i64)k * rel;
    }
    i64 den = (i64)n * skk - sk * sk;
    if (!den) return 0;
    i64 p = ((i64)n * skt - sk * st) / den;
    i64 a = (st - p * sk) / n;
    u64 q = 0;
    for (int i = 0; i < n; i++) {
        i64 rel = t[i] - t[0];
        int k = (t[i] - t[0] + pm / 2) / pm;
        i64 r = rel - (a + p * k);
        q += (u64)(r * r);
    }
    *P = (int)p;
    *jit = (int)isqrt64(q / (u64)n);
    return *P > 0;
}

/* rise / fall time of edge k between 10 % and 90 % (Q8 samples) or -1 */
static int edge_time_1090(const struct chan *c, int k)
{
    const short *x = c->x;
    int rising = !(c->e.init ^ (k & 1));
    int lo10 = c->lo2 + c->swing2 / 10, hi90 = c->lo2 + c->swing2 * 9 / 10;
    int a = rising ? lo10 : hi90, b = rising ? hi90 : lo10;
    int i = c->e.t[k] / Q;
    int prev_t = k > 0 ? c->e.t[k - 1] / Q : -1000000, next_t = k + 1 < c->e.n ? c->e.t[k + 1] / Q : 1000000;
    int j = i, lim = imax(0, imax(prev_t, i - 40));
    if (j >= DET_N - 1) return -1;
#define BEFORE(v_) (rising ? 2 * (v_) > a : 2 * (v_) < a)
    while (j > lim && BEFORE(x[j])) j--;
    if (BEFORE(x[j])) return -1;
    int j2 = j + 1;
    while (j2 < DET_N - 1 && (rising ? 2 * x[j2] <= a : 2 * x[j2] >= a)) j2++;
    int ta = x[j2] != x[j2 - 1] ? (j2 - 1) * Q + (int)((i64)(a - 2 * x[j2 - 1]) * Q / (2 * (x[j2] - x[j2 - 1]))) : j2 * Q;
    int m = j2, hi_lim = imin(DET_N - 1, imin(next_t, i + 40));
    while (m < hi_lim && (rising ? 2 * x[m] < b : 2 * x[m] > b)) m++;
    if (rising ? 2 * x[m] < b : 2 * x[m] > b) return -1;
    int tb = x[m] != x[m - 1] ? (m - 1) * Q + (int)((i64)(b - 2 * x[m - 1]) * Q / (2 * (x[m] - x[m - 1]))) : m * Q;
    return imax(tb - ta, 0);
#undef BEFORE
}

/* signal.measure for a digital channel: period, duty, edge times */
static void measure(struct chan *c, struct meas *m, int want_edge_times)
{
    SCRATCH;
    int *rt = pool_alloc(MAXE); int *ft = pool_alloc(MAXE); int *d = pool_alloc(MAXE); int *inl = pool_alloc(MAXE);
    memset(m, 0, sizeof *m);
    m->duty = -1; m->dspread = -1; m->rise = m->fall = -1;
    m->ned = c->e.n;
    int nr = edge_times(&c->e, 1, rt), nf = edge_times(&c->e, 0, ft);
    m->nr = nr; m->nf = nf;
    if (c->e.n < 2) return;
    const int *use = nr >= nf ? rt : ft;
    int nu = nr >= nf ? nr : nf, P, jit, consec;
    if (edge_fit(use, nu, &P, &jit, &consec)) {
        m->P = P; m->jit = jit;
        m->periodic = (i64)jit * 100 < (i64)P * 3 && consec;
        m->nper100 = (int)((i64)NQ * 100 / P);
        if (!m->periodic && nu >= 6) {                                    /* a few foreign edges break the global fit: use the inlier spacing */
            for (int i = 0; i + 1 < nu; i++) d[i] = use[i + 1] - use[i];
            int nd = nu - 1;
            int *srt = pool_alloc(MAXE);
            for (int i = 0; i < nd; i++) srt[i] = d[i];
            isort(srt, nd);
            int p30 = pctl(srt, nd, 30), k = 0;
            for (int i = 0; i < nd; i++) if ((i64)d[i] * 2 <= (i64)p30 * 3) inl[k++] = d[i];
            isort(inl, k);
            int mode = median_sorted(inl, k);
            if (mode > 0) {
                int near1 = 0, nearint = 0;
                i64 gap = 0, tot = 0;
                int ni = 0;
                for (int i = 0; i < nd; i++) {
                    int n1 = iabs(d[i] - mode) < (3 * mode) / 100 + 282;
                    i64 q100 = (i64)d[i] * 100 / mode;
                    i64 qi = (q100 + 50) / 100 * 100;
                    int ni2 = iabs((int)(q100 - qi)) < 3 + (int)(20 * Q / imax(mode, 1));
                    near1 += n1; nearint += (ni2 || n1);
                    tot += d[i];
                    if (q100 > 150) gap += d[i];
                    if (n1) inl[ni++] = d[i];
                }
                if (near1 * 100 >= 65 * nd && near1 >= 5 && nearint * 100 >= 80 * nd && gap * 100 <= 35 * tot) {
                    isort(inl, ni);
                    int P2 = median_sorted(inl, ni), mn, sd;
                    m->periodic = 1; m->P = P2;
                    mean_sd(inl, ni, &mn, &sd);
                    m->jit = sd;
                    m->nper100 = (int)((i64)NQ * 100 / P2);
                }
            }
        }
        if (nr && nf && m->P > 0) {                                       /* high times: every rising edge to the next falling edge */
            int nh = 0, j = 0;
            for (int i = 0; i < nr; i++) {
                while (j < nf && ft[j] <= rt[i]) j++;
                if (j < nf) mh[nh++] = ft[j] - rt[i];
            }
            m->nh = nh;
            if (nh) {
                int *hs = pool_alloc(MAXE);
                for (int i = 0; i < nh; i++) hs[i] = mh[i];
                isort(hs, nh);
                m->duty = iclamp((int)((i64)median_sorted(hs, nh) * 1000 / m->P), 0, 1000);
                if (nh >= 3) {
                    int mn, sd;
                    mean_sd(mh, nh, &mn, &sd);
                    m->dspread = (int)((i64)sd * 1000 / (mn + 1));
                    int rng = hs[nh - 1] - hs[0];
                    if (rng > 0) {
                        int gi = 0, gm = -1;
                        for (int i = 0; i + 1 < nh; i++) if (hs[i + 1] - hs[i] > gm) { gm = hs[i + 1] - hs[i]; gi = i; }
                        int lo_n = gi + 1, hi_n = nh - gi - 1;
                        m->clustered = (i64)gm * 10 > (i64)rng * 3 && imin(lo_n, hi_n) >= imax(2, nh / 10);
                    }
                }
            }
        }
    }
    if (want_edge_times) {
        static int rs[64], fs[64];
        int nrs = 0, nfs = 0;
        int step = imax(1, c->e.n / 32);
        for (int k = 0; k < c->e.n; k += step) {
            int v = edge_time_1090(c, k);
            if (v < 0) continue;
            if (!(c->e.init ^ (k & 1))) { if (nrs < 64) rs[nrs++] = v; } else if (nfs < 64) fs[nfs++] = v;
        }
        if (nrs) { isort(rs, nrs); m->rise = median_sorted(rs, nrs); }
        if (nfs) { isort(fs, nfs); m->fall = median_sorted(fs, nfs); }
        int tot = nrs + nfs;
        if (tot) {
            static int all[128];
            int k = 0;
            for (int i = 0; i < nrs; i++) all[k++] = rs[i];
            for (int i = 0; i < nfs; i++) all[k++] = fs[i];
            isort(all, k);
            m->edge_limited = median_sorted(all, k) < 2 * Q;
        }
    }
}

/* sine fit */
static short sintab[1024];
static int sin_ready;
static void sin_build(void)
{
    for (int i = 0; i < 1024; i++) {                                     /* Bhaskara approximation, error < 0.2 % */
        int u = i & 511;
        i64 A = (i64)u * (512 - u);
        int v = (int)(4 * A * 16384 / (327680 - A));
        sintab[i] = (short)(i < 512 ? v : -v);
    }
    sin_ready = 1;
}

/* least-squares sine at the period P (Q8 samples): returns the confidence (permille) of a sine, amplitude in counts */
static int sine_fit(const struct chan *c, int P, int nper100, int *amp, int *rr_pm)
{
    if (!sin_ready) sin_build();
    const short *x = c->x;
    i64 sy = 0;
    for (int i = 0; i < DET_N; i++) sy += x[i];
    int my = (int)(sy / DET_N);
    u64 dph = (u64)(((i64)1 << 40) / P) & 0xFFFFFFFFu;
    i64 scc = 0, sss = 0, scs = 0, scy = 0, ssy = 0;
    u64 yy = 0;
    unsigned ph = 0;
    for (int i = 0; i < DET_N; i++, ph += (unsigned)dph) {
        int idx = (int)(ph >> 22);
        int s = sintab[idx] >> 8, cc = sintab[(idx + 256) & 1023] >> 8;      /* Q6 */
        int y = x[i] - my;
        scc += cc * cc; sss += s * s; scs += cc * s; scy += cc * y; ssy += s * y; yy += (u64)(y * y);
    }
    i64 det = scc * sss - scs * scs;
    if (det <= 0 || yy == 0) return 0;
    i64 al = ((scy * sss - ssy * scs) << 12) / det, be = ((ssy * scc - scy * scs) << 12) / det;      /* coefficient x 4096 of the Q6 basis */
    static unsigned short rh[2048];
    memset(rh, 0, sizeof rh);
    ph = 0;
    for (int i = 0; i < DET_N; i++, ph += (unsigned)dph) {
        int idx = (int)(ph >> 22);
        int s = sintab[idx] >> 8, cc = sintab[(idx + 256) & 1023] >> 8;
        i64 fit = (al * cc + be * s) >> 12;                                  /* counts */
        int r = (int)(((x[i] - my) - fit) * 8);                              /* 1/8 count */
        rh[imin(iabs(r), 2047)]++;
    }
    int keep = DET_N * 97 / 100, acc = 0;
    u64 q = 0;
    for (int b = 0; b < 2048 && acc < keep; b++) {
        int take = imin((int)rh[b], keep - acc);
        q += (u64)take * (u64)b * (u64)b;
        acc += take;
    }
    u64 trim = isqrt64(q / (u64)imax(keep, 1));                              /* 1/8 count */
    u64 sd = isqrt64(yy / DET_N);
    if (!sd) return 0;
    int r_pm = (int)(trim * 1000 / (8 * sd));
    int floor_pm = (int)((u64)c->noise16 * 1000 / (16 * sd));
    int exc = (int)isqrt64((u64)imax(r_pm * r_pm - floor_pm * floor_pm, 0));
    int conf = iclamp(1000 - exc * 100 / 9, 0, 1000);
    int few = 600 + 400 * imin(100, nper100 / 2) / 100;                    /* nper/2 capped at 1 */
    *amp = (int)(isqrt64((u64)(al * al + be * be)) / 64);
    *rr_pm = r_pm;
    return (int)((i64)conf * few / 1000 * 97 / 100);
}

/* ringing */
struct ring { int freq_hz_ok; unsigned freq_hz; int over, under, cycles10, spc10, n_edges, n_total, spread_pm; };

/* classify.analyze_ringing, simplified: instead of the damped-sinusoid fit the lobes of the oscillation after an edge (excursions beyond the
 * plateau, hysteresis band) are measured: the first lobe is the overshoot, the lobes must decay, be about equally long (half period) and
 * repeat at several edges. */
static int analyze_ringing(struct chan *c, struct ring *rg)
{
    if (!c->usable || !c->bimodal) return 0;
    const short *x = c->x;
    int sw2 = c->swing2;                                                   /* x2 */
    struct edges *ed = &tmp_e[1];
    int eok;
    make_edges(c, ed, &eok, 500, 0);                                       /* coarse threshold: +-25 % of the swing, so the ringing itself creates no edges */
    if (!ed->n) return 0;
    int band = imax(imax(3 * c->noise16 / 8, sw2 * 4 / 100), 4);           /* hysteresis of the lobe detector, x2 */
    int nres = 0;
    int fr[8], ov[8], un[8], cy[8];
    for (int k = 0; k < ed->n && nres < 6; k++) {
        int rising = !(ed->init ^ (k & 1));
        int i0 = (ed->t[k] + Q - 1) / Q, i1 = k + 1 < ed->n ? ed->t[k + 1] / Q : DET_N;
        i1 = imin(i1, i0 + 400);
        if (i1 - i0 < 14) continue;
        int plat2 = rising ? c->hi2 : c->lo2;
        int state = -1, started = 0, peak = 0, nfl = 0, na = 0;
        int fl[12], am[12];
        for (int i = i0; i < i1; i++) {
            int d = (rising ? 1 : -1) * (2 * x[i] - plat2);
            int ns = state;
            if (d > band) ns = 1; else if (d < -band) ns = -1;
            if (ns != state) {
                if (started && na < 12) am[na++] = peak;
                if (nfl < 12) fl[nfl++] = i;
                state = ns; peak = 0; started = 1;
                if (nfl >= 12) break;
            }
            peak = imax(peak, state > 0 ? d : -d);
        }
        if (!started) continue;
        if (state != -1 || nfl < 12) { if (na < 12 && peak >= band && na + 1 <= nfl) am[na++] = peak; }
        if (na < 2 || nfl < 2) continue;
        int La = 0;
        for (int j = 0; j < na; j++) {                                     /* leading lobes that decay */
            if (am[j] < band) break;
            if (j > 0 && am[j] * 10 > am[0] * 11) break;                     /* no lobe larger than the first one (sampling makes the decay uneven) */
            La++;
        }
        if (La < 2 || nfl < 3) continue;
        int dref[3], nr0 = imin(3, imin(La, nfl - 1));
        for (int j = 0; j < nr0; j++) dref[j] = fl[j + 1] - fl[j];
        isort(dref, nr0);
        int ref = median_sorted(dref, nr0), L = imin(La, nfl - 1);          /* lobes whose length is known (the last one may be cut by the decay) */
        for (int j = 0; j + 1 < L; j++) if (iabs((fl[j + 1] - fl[j]) - ref) * 2 > imax(ref, 4)) { L = j + 1; break; }
        if (L < 2) continue;
        int nd = L - 1, dur[12];
        for (int j = 0; j < nd; j++) dur[j] = fl[j + 1] - fl[j];
        static int srt[12];
        for (int j = 0; j < nd; j++) srt[j] = dur[j];
        isort(srt, nd);
        int hp = median_sorted(srt, nd);
        if (hp < 2) continue;                                              /* fewer than 4 samples per cycle */
        if (am[0] * 100 < sw2 * 5 || am[1] * 100 >= am[0] * 95 || am[1] * 100 < am[0] * 8) continue;
        fr[nres] = 100000 / (2 * hp);                                      /* cycles per sample x 100000 */
        ov[nres] = am[0] * 100 / sw2;
        un[nres] = am[1] * 100 / sw2;
        cy[nres] = L * 5;                                                  /* cycles x 10 */
        nres++;
    }
    if (!nres) return 0;
    int f_sorted[8];
    for (int i = 0; i < nres; i++) f_sorted[i] = fr[i];
    isort(f_sorted, nres);
    int fm = median_sorted(f_sorted, nres);
    int ngood = 0, sum_o = 0, sum_u = 0, sum_c = 0, dev_sum = 0;
    for (int i = 0; i < nres; i++) if (iabs(fr[i] - fm) * 100 < 15 * fm) { ngood++; sum_o += ov[i]; sum_u += un[i]; sum_c += cy[i]; dev_sum += iabs(fr[i] - fm); }
    if (!ngood) return 0;
    rg->over = sum_o / ngood; rg->under = sum_u / ngood; rg->cycles10 = sum_c / ngood;
    rg->spc10 = 1000000 / imax(fm, 1);                                     /* samples per cycle x 10 */
    rg->freq_hz = (unsigned)((i64)fm * 1000000000LL / 100000 / c->period_ns);
    rg->n_edges = ngood; rg->n_total = ed->n; rg->spread_pm = dev_sum * 1000 / ngood / imax(fm, 1);
    /* plausibility (classify._ring_plausible) */
    if (rg->spc10 < 40 || rg->over < 12 || rg->over > 150) return 0;
    if (rg->cycles10 < (rg->over >= 25 ? 12 : 25)) return 0;
    if (rg->n_edges < 2 && !(rg->cycles10 >= 40 && rg->n_total <= 3)) return 0;
    return 1;
}

/* bursts and glitches */
struct burst { int n, burst_ns_ok; unsigned burst_ns, repeat_ns; int idle_pct, cut; };

static int analyze_burst(struct chan *c, struct burst *b)
{
    SCRATCH;
    if (!c->usable || !c->bimodal || c->e.n < 4) return 0;
    const int *t = c->e.t;
    int ne = c->e.n;
    int *d = pool_alloc(MAXE); int *srt = pool_alloc(MAXE);
    for (int i = 0; i + 1 < ne; i++) { d[i] = t[i + 1] - t[i]; srt[i] = d[i]; }
    isort(srt, ne - 1);
    int G = imax(imax(8 * median_sorted(srt, ne - 1), NQ * 3 / 100), 10 * Q);
    static int segs[32], sege[32], pst[32], pen[32];
    int ns = 0, np = 0, ncuts = 0, s = 0;
    i64 cut_idle = 0;
    for (int i = 0; i <= ne - 1; i++) {
        int is_cut = i < ne - 1 && d[i] > G;
        if (i < ne - 1 && !is_cut) continue;
        int e = i;                                                          /* group of edges s..e */
        if (e - s + 1 >= 6 && t[e] - t[s] >= 8 * Q) { if (ns < 32) { segs[ns] = t[s]; sege[ns] = t[e]; ns++; } }
        else if (e - s + 1 == 2 && np < 32) { pst[np] = t[s]; pen[np] = t[e]; np++; }
        if (is_cut) { ncuts++; cut_idle += d[i]; }
        s = i + 1;
    }
    if (!ns && np >= 2) {
        static int wd[32];
        for (int i = 0; i < np; i++) wd[i] = pen[i] - pst[i];
        isort(wd, np);
        int med = median_sorted(wd, np), all = 1;
        for (int i = 0; i < np; i++) if (iabs((pen[i] - pst[i]) - med) * 4 >= med) all = 0;
        if (all) { for (int i = 0; i < np; i++) { segs[i] = pst[i]; sege[i] = pen[i]; } ns = np; }
    }
    int lead = t[0], trail = NQ - t[ne - 1];
    if (!ns) return 0;
    if (!ncuts && lead <= G && trail <= G) return 0;
    i64 idle = (lead > G ? lead : 0) + (trail > G ? trail : 0) + cut_idle;
    b->idle_pct = (int)(idle * 100 / NQ);
    static int ln[32];
    for (int i = 0; i < ns; i++) ln[i] = sege[i] - segs[i];
    isort(ln, ns);
    b->n = ns;
    b->burst_ns = (unsigned)((i64)median_sorted(ln, ns) * c->period_ns / Q);
    b->repeat_ns = 0;
    if (ns >= 3) {
        static int dd[32];
        for (int i = 0; i + 1 < ns; i++) dd[i] = segs[i + 1] - segs[i];
        int mn, sd;
        mean_sd(dd, ns - 1, &mn, &sd);
        if (sd * 10 < mn) b->repeat_ns = (unsigned)((i64)mn * c->period_ns / Q);
    }
    b->cut = segs[0] < 2 * Q || sege[ns - 1] > NQ - 3 * Q;
    return 1;
}

/* glitches (find_glitches): narrow pulses (digital pulses shorter than 3 samples while the typical one is 8 or more, and single-sample
 * outliers that cross the switching threshold) and plain single-sample outliers. *npulse = narrow pulses that are not on the period
 * grid of the signal, *nother = single outliers. */
static int find_runts(struct chan *c, int *npulse, int *nother)
{
    SCRATCH;
    int *ridx = pool_alloc(MAXE);
    *npulse = 0; *nother = 0;
    int cnt = 0, nsp = 0;
    {
        int min_amp = imax(8, 6 * c->noise16 / 16);                         /* counts */
        if (c->bimodal) min_amp = imax(min_amp, c->swing2 / 10);           /* 0.2 swing */
        const short *r = c->raw;
        for (int i = 1; i + 1 < DET_N; i++) {
            int a = r[i - 1], b = r[i], d = r[i + 1];
            if ((b - a) * (b - d) <= 0 || imin(iabs(b - a), iabs(b - d)) < min_amp) continue;
            int cross = 0;
            if (c->bimodal) {
                int mid2 = c->mid2;
                cross = (2 * b - mid2) * (2 * a - mid2) < 0 && (2 * b - mid2) * (2 * d - mid2) < 0 && iabs(2 * b - mid2) * 100 >= 8 * c->swing2;
            }
            if (cross) { if (cnt < MAXE) ridx[cnt++] = i * Q; } else nsp++;
        }
    }
    if (c->bimodal && c->e.n >= 6) {
        int *w = pool_alloc(MAXE); int *ok = pool_alloc(MAXE);
        int nw = edge_widths(&c->e, w), nok = 0;
        for (int i = 0; i < nw; i++) if (w[i] > 3 * Q) ok[nok++] = w[i];
        if (nok >= 4) {
            isort(ok, nok);
            if (pctl(ok, nok, 25) >= 8 * Q)
                for (int i = 0; i < nw; i++) if (w[i] <= 3 * Q && cnt < MAXE) {
                    int dup = 0;
                    for (int j = 0; j < cnt; j++) if (iabs(ridx[j] - c->e.t[i]) <= 3 * Q) dup = 1;
                    if (!dup) ridx[cnt++] = c->e.t[i];
                }
        }
    }
    if (!cnt) { *nother = nsp; return 0; }
    /* period grid of the rising edges (narrow pulses on the grid of a PWM at its duty extremes belong to the signal) */
    edges_clean(&c->e, &tmp_e[2], 4 * Q);
    int *rt = pool_alloc(MAXE); int *d = pool_alloc(MAXE); int *srt = pool_alloc(MAXE);
    int nr = edge_times(&tmp_e[2], 1, rt), Pn = 0;
    if (nr >= 6) {
        int nd = nr - 1;
        for (int i = 0; i < nd; i++) { d[i] = rt[i + 1] - rt[i]; srt[i] = d[i]; }
        isort(srt, nd);
        int p30 = pctl(srt, nd, 30), k = 0;
        int *inl = pool_alloc(MAXE);
        for (int i = 0; i < nd; i++) if ((i64)d[i] * 2 <= (i64)p30 * 3) inl[k++] = d[i];
        isort(inl, k);
        int mode = median_sorted(inl, k);
        if (mode > 0) {
            int near = 0, nint = 0;
            for (int i = 0; i < nd; i++) {
                if (iabs(d[i] - mode) < mode * 3 / 100 + 282) near++;
                i64 q100 = (i64)d[i] * 100 / mode;
                i64 qi = (imax((int)q100, 100) + 50) / 100 * 100;
                if (iabs((int)(q100 - qi)) < 5 + (int)(110 * Q / mode)) nint++;
            }
            if (near * 100 >= 60 * nd && nint * 100 >= 80 * nd) Pn = mode;
        }
    }
    int kept = 0;
    for (int i = 0; i < cnt; i++) {
        int on_grid = 0;
        if (Pn && nr >= 3) {
            int k = 0;
            while (k < nr && rt[k] < ridx[i]) k++;
            int best = 1 << 30;
            for (int j = k - 1; j <= k; j++) { int jj = iclamp(j, 0, nr - 1); if (iabs(rt[jj] - ridx[i]) < iabs(best)) best = rt[jj] - ridx[i]; }
            int tol = imax(3 * Q, Pn * 5 / 100);
            i64 ph = ((i64)best % Pn + Pn) % Pn;
            if (ph > Pn / 2) ph -= Pn;
            on_grid = iabs((int)ph) <= tol;
        }
        if (!on_grid) kept++;
    }
    if (kept > imax(3, 6 * c->e.n / 100)) kept = 0;                      /* so many narrow pulses that they are the signal (aliasing) */
    *npulse = kept; *nother = nsp;
    return kept > 0;
}

/* timebase recommendation (assist.suggest_timebase) */
#define TB_LO 9
#define TB_HI 22
static int suggest_tb(unsigned bit_ns, unsigned packet_ns, unsigned period_ns, unsigned feature_ns, int cur)
{
    if (bit_ns) {
        int i8 = -1, i4 = -1;
        for (int i = TB_LO; i <= TB_HI; i++) {
            u64 P = detect_period_ns(i);
            if ((u64)bit_ns >= 8 * P) i8 = i;
            if ((u64)bit_ns >= 4 * P) i4 = i;
        }
        int i = i8 >= 0 ? i8 : i4 >= 0 ? i4 : TB_LO;
        if (packet_ns) {
            int mx = i4 >= 0 ? i4 : i;
            while ((u64)detect_period_ns(i) * DET_N * 10 < (u64)packet_ns * 11 && i + 1 <= mx) i++;
        }
        return i;
    }
    if (packet_ns) {
        for (int i = TB_LO; i <= TB_HI; i++) if ((u64)detect_period_ns(i) * DET_N * 10 >= (u64)packet_ns * 12) return i;
        return TB_HI;
    }
    if (period_ns) {
        int best = -1, bd = 1 << 30, any = 0, bestall = TB_LO, bdall = 1 << 30;
        for (int i = TB_LO; i <= TB_HI; i++) {
            u64 r100 = (u64)detect_period_ns(i) * DET_N * 100 / period_ns;           /* periods in the record x100 */
            int dev = r100 > 350 ? (int)(r100 * 100 / 350) : (int)(35000 / (r100 ? r100 : 1));
            if (r100 >= 200 && r100 <= 500) { any = 1; if (dev < bd) { bd = dev; best = i; } }
            if (dev < bdall) { bdall = dev; bestall = i; }
        }
        return any ? best : bestall;
    }
    if (feature_ns) {
        int i = -1;
        for (int k = TB_LO; k <= TB_HI; k++) if ((u64)feature_ns >= 8 * (u64)detect_period_ns(k)) i = k;
        if (i < 0) i = TB_LO;
        if (cur >= 0 && i > cur) i = cur;
        return i;
    }
    return -1;
}

/* scoring (autodet.card_score) */
static int log2_q8(unsigned v)                                           /* log2(v) x 256, v >= 1 */
{
    if (v < 1) return 0;
    int ip = 0;
    unsigned u = v;
    while (u > 1) { u >>= 1; ip++; }
    u64 m = ((u64)v << 16) >> ip;                                        /* mantissa 1.0 .. 2.0 in Q16 */
    int frac = 0;
    for (int i = 0; i < 8; i++) {
        m = (m * m) >> 16;
        frac <<= 1;
        if (m >= 2 * 65536) { m >>= 1; frac |= 1; }
    }
    return ip * 256 + frac;
}

static int bus_score(const struct bres *r, int pns)
{
    i64 s = r->conf >= 60 ? r->conf * 10 : r->conf * 7;                   /* permille */
    if (r->bit_ns) {
        i64 spb100 = (i64)(r->fast_ns ? r->fast_ns : r->bit_ns) * 100 / pns;
        i64 f = (spb100 - 200) * 1000 / 600;
        f = f < 350 ? 350 : f > 1000 ? 1000 : f;
        s = s * f / 1000;
        if (spb100 > 12000) s = s * 9 / 10;
    }
    if (r->partial) s = s * 9 / 10;
    int lg = log2_q8((unsigned)(1 + r->units));
    s += 40 * imin(lg, 4 * 256) / 256;
    return (int)s;
}

static int generic_score(int kind, int conf, int rank, int bimodal, unsigned freq_hz, int pns)
{
    switch (kind) {
    case DK_DC: return conf * 5 / 10;
    case DK_RINGING: return rank * 5;
    case DK_SQUARE: case DK_PWM: case DK_SINE: {
        i64 s = conf * 10 * 58 / 100;
        if (kind == DK_SINE && bimodal) s = s * 8 / 10;
        if (freq_hz && (i64)1000000000 / freq_hz / pns < 6) s /= 2;
        return (int)s;
    }
    case DK_GLITCH: return conf * 10 * 45 / 100;
    default: return rank > 0 ? rank * 5 : 0;
    }
}

/* work memory and the main analysis */
static struct chan chn[3];                 /* CH1, CH2, difference CH1 - CH2 */
static struct det_card gen[16];
static int ngen;

static int level_counts(const struct chan *c) { return c->usable ? (c->mid2 >= 0 ? (c->mid2 + 1) / 2 : -((-c->mid2 + 1) / 2)) : 0; }

static struct det_card *card_new(int kind, int src)
{
    struct det_card *k = &gen[ngen < 15 ? ngen : 14];
    if (ngen < 15) ngen++;
    memset(k, 0, sizeof *k);
    k->kind = kind; k->src = src; k->id = -1; k->tb_hint = -1;
    return k;
}

static void ch_tag(struct sb *s, int ch) { sb_s(s, ch ? "CH2: " : "CH1: "); }

/* signal classes of one channel (classify.analyze + assist.build_insights for the generic cards) */
static void classify_chan(struct chan *c, int ci, int explained, int decoded, int top_bus, int cur_tb)
{
    int pns = c->period_ns;
    struct meas m;
    memset(&m, 0, sizeof m);
    unsigned freq = 0;
    int shape_kind = 0, shape_conf = 0, shape_duty = 0, shape_bimodal = c->bimodal;
    int pulse_coded = 0, digital_data = 0, bit_ns = 0, nedges = c->e.n;
    int simple_periodic = 0;
    int is_dc = c->p995 < 12 && !c->bimodal;
    if (is_dc) {
        struct det_card *k = card_new(DK_DC, ci);
        k->conf = c->p995 < 10 ? 97 : 80;
        k->rank = k->conf * 3 / 10;
        k->score = generic_score(DK_DC, k->conf, k->rank, 0, 0, pns);
        struct sb s;
        sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_s(&s, "DC level ");
        int lev = (c->x[DET_N / 2] + c->x[DET_N / 3] + c->x[DET_N / 5]) / 3;
        if (lev >= 0) sb_c(&s, '+'); else { sb_c(&s, '-'); lev = -lev; }
        sb_u(&s, (u64)lev); sb_s(&s, " counts");
        sb_init(&s, k->l1, sizeof k->l1); sb_s(&s, "p-p "); sb_u(&s, (u64)c->p995); sb_s(&s, " counts, flat line");
        if (c->p995 < 12 && iabs(lev) < 12) { sb_init(&s, k->l2, sizeof k->l2); sb_s(&s, "use a more sensitive V/div"); }
        return;
    }
    if (!c->usable) return;
    measure(c, &m, 1);
    if (m.P > 0) freq = (unsigned)(256000000000LL / ((i64)m.P * pns));
    int slow_edges = 0;
    if (c->bimodal && m.rise >= 0 && m.fall >= 0 && m.P > 0)
        slow_edges = (i64)(m.rise + m.fall) * 5 > (i64)m.P * 2 && m.nper100 >= 120;        /* mean edge time > 0.4 x half period */
    int nrf = imax(m.nr, m.nf);
    int ok_dig = c->bimodal && c->edge_ok && !slow_edges;
    if (ok_dig) {
        if (m.periodic && m.P > 0 && nrf >= 4 && m.dspread > 150 && !m.clustered && m.nh >= 6) {
            int mn = 1 << 30, mx = 0;
            for (int i = 0; i < m.nh; i++) { mn = imin(mn, mh[i]); mx = imax(mx, mh[i]); }
            int rng = mx - mn, smooth = 0;
            for (int i = 0; i + 1 < m.nh; i++) if (iabs(mh[i + 1] - mh[i]) * 100 < 12 * rng + 70 * Q / 100) smooth++;
            if (smooth * 100 >= 85 * (m.nh - 1) && rng * 10 >= m.P) { shape_kind = DK_PWM; shape_conf = 85; shape_duty = m.duty; }
            else { pulse_coded = 1; shape_kind = 0; shape_conf = 75; }
        } else if (m.periodic && m.P > 0 && nrf >= 2 && m.dspread > 150) { pulse_coded = 1; shape_conf = 75; }
        else if (m.periodic && m.P > 0 && nrf >= 2) {
            int duty = m.duty >= 0 ? m.duty : 500;
            shape_kind = iabs(duty - 500) <= 40 ? DK_SQUARE : DK_PWM;
            shape_conf = nrf == 2 ? 70 : nrf == 3 ? 85 : 95;
            shape_duty = duty;
        } else if (c->e.n >= 3) {
            if (chan_grid(c)) bit_ns = (int)((i64)c->grid_T * pns / Q);
            digital_data = 1; shape_conf = 50;
        }
    } else if ((m.P > 0 && m.nper100 >= 120) || slow_edges) {
        int amp = 0, rr = 0;
        int cs = m.P > 0 ? sine_fit(c, m.P, m.nper100, &amp, &rr) : 0;
        if (cs > 100) { shape_kind = DK_SINE; shape_conf = cs / 10; }
        else if (m.P > 0 && m.periodic) { shape_kind = DK_PERIODIC; shape_conf = 40; }
    }
    /* edges cover only part of the record: a burst, not a steady square wave */
    if ((shape_kind == DK_SQUARE || shape_kind == DK_PWM) && c->e.n >= 2) {
        int cover = (int)((i64)(c->e.t[c->e.n - 1] - c->e.t[0]) * 100 / NQ);
        if (cover < 45) { shape_conf = shape_conf * 70 / 100; shape_kind = shape_kind | 0x100; }
    }
    simple_periodic = (shape_kind == DK_SQUARE || shape_kind == DK_PWM || shape_kind == DK_SINE) && shape_conf > 60;
    shape_kind &= 0xFF;
    /* shape card */
    if (shape_kind && shape_conf >= 40 && !(explained && 0)) {
        struct det_card *k = card_new(shape_kind, ci);
        k->conf = shape_conf;
        k->rank = shape_conf - (explained ? 50 : 0);
        k->rate = freq;
        k->level = level_counts(c);
        k->slope = 0;
        k->score = generic_score(shape_kind, shape_conf, k->rank, shape_bimodal, freq, pns);
        k->tb_hint = freq ? suggest_tb(0, 0, (unsigned)(1000000000ULL / freq), 0, cur_tb) : -1;
        struct sb s;
        sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_freq(&s, freq);
        sb_s(&s, shape_kind == DK_SINE ? " sine" : shape_kind == DK_SQUARE ? " square wave" : shape_kind == DK_PWM ? " PWM" : " periodic");
        sb_init(&s, k->l1, sizeof k->l1);
        if (shape_kind == DK_PWM || shape_kind == DK_SQUARE) { sb_s(&s, "duty "); sb_milli(&s, (u64)shape_duty * 100); sb_s(&s, " %, "); sb_u(&s, (u64)nrf); sb_s(&s, " edges"); }
        else if (shape_kind == DK_SINE) { sb_s(&s, "amplitude "); sb_u(&s, (u64)(c->swing2 / 4)); sb_s(&s, " counts"); }
        else sb_s(&s, "periodic, shape unknown");
        if (m.rise >= 0 && (shape_kind == DK_SQUARE || shape_kind == DK_PWM)) {
            sb_init(&s, k->l2, sizeof k->l2);
            sb_s(&s, "rise "); sb_time_ns(&s, (u64)m.rise * pns / Q);
            if (m.edge_limited) sb_s(&s, " (sample limited)");
        }
    }
    if (pulse_coded && !explained && shape_conf >= 40) {
        struct det_card *k = card_new(DK_DIGITAL, ci);
        k->conf = shape_conf; k->rank = shape_conf; k->rate = freq;
        k->score = generic_score(DK_DIGITAL, k->conf, k->rank, 0, 0, pns);
        k->tb_hint = freq ? suggest_tb((unsigned)(1000000000ULL / freq), 0, 0, 0, cur_tb) : -1;
        struct sb s; sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_s(&s, "pulse-width coded data ");
        sb_freq(&s, freq);
        sb_init(&s, k->l1, sizeof k->l1); sb_s(&s, "constant rate, varying high time");
    }
    if (digital_data && !explained && top_bus < 50) {
        struct det_card *k = card_new(DK_DIGITAL, ci);
        k->conf = 50; k->rank = 50; k->bit_ns = (unsigned)bit_ns;
        k->score = generic_score(DK_DIGITAL, 50, 50, 0, 0, pns);
        k->tb_hint = bit_ns ? suggest_tb((unsigned)bit_ns, 0, 0, 0, cur_tb) : -1;
        struct sb s; sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_s(&s, "digital data, shortest pulse ");
        sb_time_ns(&s, (u64)bit_ns);
        sb_init(&s, k->l1, sizeof k->l1); sb_u(&s, (u64)nedges); sb_s(&s, " edges, not periodic");
    }
    /* ringing */
    {
        struct ring rg;
        memset(&rg, 0, sizeof rg);
        if (c->bimodal && analyze_ringing(c, &rg) && rg.freq_hz) {
            int conf = 50 + (rg.cycles10 >= 12 ? 20 : 0) + (rg.n_edges >= 2 && rg.spread_pm < 80 ? 10 : 0) + (rg.over >= 10 ? 10 : 0);
            if (rg.spc10 < 50) conf = conf * 60 / 100;
            conf = imin(conf, 94);
            if (conf >= 40) {
                struct det_card *k = card_new(DK_RINGING, ci);
                k->conf = conf;
                k->rank = conf - (explained ? 50 : 0) + (conf >= 70 ? 30 : 0);
                k->rate = rg.freq_hz; k->level = level_counts(c);
                k->score = generic_score(DK_RINGING, conf, k->rank, 1, rg.freq_hz, pns);
                k->tb_hint = suggest_tb(0, 0, 0, (unsigned)(1000000000ULL / rg.freq_hz), cur_tb);
                struct sb s; sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_s(&s, "ringing "); sb_freq(&s, rg.freq_hz);
                sb_s(&s, ", "); sb_u(&s, (u64)rg.over); sb_s(&s, " % overshoot");
                sb_init(&s, k->l1, sizeof k->l1); sb_s(&s, "damped oscillation after the edges, "); sb_milli(&s, (u64)rg.cycles10 * 100); sb_s(&s, " cycles");
                if (rg.over >= 30) { sb_init(&s, k->l2, sizeof k->l2); sb_s(&s, "check probe ground / termination"); }
            }
        }
    }
    /* burst */
    if (!simple_periodic && c->bimodal) {
        struct burst b;
        memset(&b, 0, sizeof b);
        if (analyze_burst(c, &b)) {
            int conf = (b.n >= 2 || !b.cut) ? 85 : 65;
            if (!(explained) && conf >= 40) {
                struct det_card *k = card_new(DK_BURST, ci);
                k->conf = conf; k->rank = conf; k->bit_ns = 0; k->level = level_counts(c);
                k->score = generic_score(DK_BURST, conf, conf, 0, 0, pns);
                k->tb_hint = suggest_tb(0, b.burst_ns, 0, 0, cur_tb);
                struct sb s; sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_u(&s, (u64)b.n); sb_s(&s, " burst(s) of "); sb_time_ns(&s, b.burst_ns);
                sb_init(&s, k->l1, sizeof k->l1); sb_s(&s, "idle "); sb_u(&s, (u64)b.idle_pct); sb_s(&s, " % of the record");
                if (b.repeat_ns) { sb_init(&s, k->l2, sizeof k->l2); sb_s(&s, "repeat every "); sb_time_ns(&s, b.repeat_ns); }
            }
        }
    }
    /* runt pulses */
    {
        int nr, no;
        if (find_runts(c, &nr, &no) && nr > 0) {
            int conf = imin(90, 35 + 10 * (nr + no));
            if (conf >= 40) {
                struct det_card *k = card_new(DK_GLITCH, ci);
                k->conf = conf; k->rank = conf - (explained ? 50 : 0);
                if (!decoded) k->rank = imax(k->rank, 96 + imin(nr, 4));
                k->score = generic_score(DK_GLITCH, conf, k->rank, 0, 0, pns);
                struct sb s; sb_init(&s, k->title, sizeof k->title); ch_tag(&s, ci); sb_u(&s, (u64)nr); sb_s(&s, " runt pulse(s)");
                sb_init(&s, k->l1, sizeof k->l1); sb_s(&s, "pulses shorter than 3 samples");
                sb_init(&s, k->l2, sizeof k->l2); sb_s(&s, "set a pulse-width trigger");
            }
        }
    }
}

/* buses.detect_buses: a confident specific bus on a channel explains UART-like frames there; I2C with acknowledged addresses derates SPI */
static int is_specific(int p) { return p == DK_LIN || p == DK_MODBUS || p == DK_CANFD || p == DK_CAN || p == DK_WS2812 || p == DK_DMX || p == DK_I2C || p == DK_SPI || p == DK_ONEWIRE; }

static void dominance(void)
{
    int strong[2][MAXRES], ns[2] = {0, 0};
    for (int i = 0; i < nres; i++) {
        if (!is_specific(RES[i].proto) || RES[i].conf < 80) continue;
        for (int ch = 0; ch < 2; ch++) if (RES[i].src == 2 || RES[i].src == ch) strong[ch][ns[ch]++] = i;
    }
    for (int i = 0; i < nres; i++) {
        struct bres *r = &RES[i];
        int no = 0, any_single = 0, any_i2c = 0;
        for (int ch = 0; ch < 2; ch++) {
            if (r->src != 2 && r->src != ch) continue;
            for (int k = 0; k < ns[ch]; k++) { no++; if (RES[strong[ch][k]].proto == DK_I2C) any_i2c = 1; }
        }
        for (int ch = 0; ch < 2; ch++)
            for (int k = 0; k < ns[ch]; k++) {
                int p = RES[strong[ch][k]].proto;
                if (p == DK_CAN || p == DK_WS2812 || p == DK_DMX || p == DK_ONEWIRE) any_single = 1;
            }
        if (r->proto == DK_UART && no) r->conf = r->conf * 40 / 100;
        /* a LIN / Modbus / CAN FD result explains the UART / CAN frames of the same line (Modbus and CAN FD from conf 60) */
        for (int j = 0; j < nres; j++) {
            const struct bres *q = &RES[j];
            if (j == i || q->conf < 60 || !(q->src == r->src || q->src == 2 || r->src == 2)) continue;
            if ((q->proto == DK_LIN || q->proto == DK_MODBUS) && r->proto == DK_UART) { r->conf = r->conf * 40 / 100; break; }
            if (q->proto == DK_CANFD && (r->proto == DK_CAN || r->proto == DK_UART)) { r->conf = r->conf * 40 / 100; break; }
        }
        if ((r->proto == DK_SPI || r->proto == DK_I2C) && r->src == 2 && any_single) r->conf = r->conf * 50 / 100;
        if (r->proto == DK_SPI && any_i2c) r->conf = r->conf * 60 / 100;
    }
}

static int cmp_card(const struct det_card *a, const struct det_card *b) { return b->rank - a->rank; }   /* >0: b ranks higher */

static void bus_card(const struct bres *r, struct det_card *k, const struct chan *chs, int cur_tb)
{
    k->kind = r->proto; k->bus = 1; k->conf = r->conf; k->partial = r->partial; k->src = r->src;
    k->rate = r->rate; k->bit_ns = r->bit_ns; k->rate2 = r->rate2; k->id = r->id;
    k->rank = r->conf + (r->conf >= 60 ? 100 : 0);
    k->valid = r->conf >= 60;
    int pns = chs[0].period_ns;
    k->score = bus_score(r, pns);
    k->tb_hint = r->bit_ns || r->frame_ns ? suggest_tb(r->fast_ns ? r->fast_ns : r->bit_ns, r->frame_ns, 0, 0, cur_tb) : -1;
    /* trigger edge and level of the channel the signal is on */
    int ch = r->src == 1 ? 1 : 0;
    k->slope = 1;
    if (r->proto == DK_I2C) ch = r->order1 ? 0 : 1;
    else if (r->proto == DK_SPI) { ch = r->order1 ? 1 - 0 : 1; ch = r->order1 ? 0 : 1; k->slope = r->clk_idle_high ? 1 : 0; }
    else if (r->proto == DK_WS2812 || r->proto == DK_DMX) k->slope = r->proto == DK_WS2812 ? 0 : 0;
    else if ((r->proto == DK_UART || r->proto == DK_CAN || r->proto == DK_LIN || r->proto == DK_MODBUS || r->proto == DK_CANFD) && r->idle_low) k->slope = 0;
    k->level = level_counts(&chs[ch]);
    if (!chs[0].usable && ch == 0) k->level = 0;
    struct sb s;
    sb_init(&s, k->title, sizeof k->title);
    switch (r->proto) {
    case DK_UART:
        sb_s(&s, r->variant == 2 ? "UART (RS-485) " : r->variant == 1 ? "UART (RS-232) " : "UART ");
        sb_u(&s, r->rate); sb_s(&s, " Bd "); sb_s(&s, r->fmt);
        if (r->partial == 0 && r->conf < 40) sb_s(&s, " ?");
        break;
    case DK_CAN:
        sb_s(&s, "CAN "); sb_rate(&s, r->rate);
        if (r->id >= 0) { sb_s(&s, " ID 0x"); sb_x(&s, (unsigned)r->id, 1); }
        if (r->nbad > 1) { sb_s(&s, " +"); sb_u(&s, (u64)(r->nbad - 1)); }
        break;
    case DK_LIN:
        sb_s(&s, "LIN "); sb_u(&s, r->rate); sb_s(&s, " Bd");
        if (r->id >= 0) { sb_s(&s, " ID 0x"); sb_x(&s, (unsigned)r->id, 2); }
        if (r->nbad > 1) { sb_s(&s, " +"); sb_u(&s, (u64)(r->nbad - 1)); }
        break;
    case DK_MODBUS:
        sb_s(&s, r->variant == 2 ? "Modbus (RS-485) " : "Modbus ");
        sb_u(&s, r->rate); sb_s(&s, " Bd "); sb_s(&s, r->fmt);
        sb_s(&s, ": addr "); sb_u(&s, (u64)r->id); sb_s(&s, " fn "); sb_u(&s, (u64)r->fn);
        break;
    case DK_CANFD:
        sb_s(&s, "CAN FD "); sb_rate_s(&s, r->rate);
        if (r->rate2 > r->rate) { sb_c(&s, '/'); sb_rate_s(&s, r->rate2); }
        if (r->id >= 0) { sb_s(&s, " ID 0x"); sb_x(&s, (unsigned)r->id, 1); }
        if (r->nbad > 1) { sb_s(&s, " +"); sb_u(&s, (u64)(r->nbad - 1)); }
        break;
    case DK_WS2812:
        sb_s(&s, r->variant == 0 ? "WS2812: " : r->variant == 1 ? "WS2811 400k: " : "WS2812-like: ");
        sb_u(&s, (u64)r->id); sb_s(&s, " LED(s) decoded");
        break;
    case DK_DMX:
        sb_s(&s, "DMX512: ");
        if (r->text[0] == 'S') { sb_s(&s, "start code "); sb_c(&s, r->text[3]); sb_c(&s, r->text[4]); sb_s(&s, ", "); sb_u(&s, (u64)r->id); sb_s(&s, " slot(s)"); }
        else sb_s(&s, "break seen");
        break;
    case DK_I2C:
        sb_s(&s, "I2C");
        if (r->rate) { sb_c(&s, ' '); sb_u(&s, (u64)((r->rate + 500) / 1000)); sb_s(&s, " kHz"); }
        for (int i = 0; i < r->naddr; i++) { sb_s(&s, i ? ", 0x" : ": 0x"); sb_x(&s, r->addrs[i], 2); }
        break;
    case DK_SPI:
        sb_s(&s, "SPI mode "); sb_u(&s, (u64)r->id); sb_s(&s, ", "); sb_freq(&s, r->rate);
        break;
    case DK_ONEWIRE:
        sb_s(&s, "1-Wire: ");
        for (int i = 0; r->text[i] && r->text[i] != '(' && i < 20; i++) sb_c(&s, r->text[i]);
        break;
    default: sb_s(&s, "bus"); break;
    }
    sb_init(&s, k->l1, sizeof k->l1);
    sb_s(&s, r->text);
    sb_init(&s, k->l2, sizeof k->l2);
    sb_s(&s, r->info);
    if (r->partial) sb_s(&s, "; partial");
}

static void keep_last(void) { if (nres > 0 && RES[nres - 1].conf < 15) res_drop(); }

int detect_analyze(const signed char *ch1, const signed char *ch2, unsigned period_ns, struct det_result *res)
{
    memset(res, 0, sizeof *res);
    res->best = -1;
    if (!ch1 || !period_ns || period_ns > 1000000000u) return 0;   /* longest real sample period is 200 ms (timebase 31); larger would overflow int */
    int pns = (int)period_ns;
    nres = 0; ngen = 0;
    chn[0].have = 1;
    chn[1].have = ch2 != 0;
    for (int i = 0; i < DET_N; i++) { chn[0].raw[i] = ch1[i]; if (ch2) chn[1].raw[i] = ch2[i]; }
    chan_prepare(&chn[0], pns);
    if (chn[1].have) chan_prepare(&chn[1], pns);
    res->ch1_usable = chn[0].usable;
    res->ch1_mid = level_counts(&chn[0]);
    /* decoders on every channel */
    for (int src = 0; src < 2; src++) {
        if (!chn[src].have) continue;
        if (dec_uart(&chn[src], src, 0)) keep_last();
        if (dec_modbus(&chn[src], src, 0)) keep_last();
        if (dec_lin(&chn[src], src)) keep_last();
        if (dec_can(&chn[src], src, 0, 0)) keep_last();
        if (dec_canfd(&chn[src], src, 0, 0)) keep_last();
        if (dec_ws2812(&chn[src], src)) keep_last();
        if (dec_dmx(&chn[src], src, 0)) keep_last();
        if (dec_onewire(&chn[src], src)) keep_last();
    }
    /* pair decoders */
    if (chn[1].have) {
        if (dec_i2c(&chn[0], &chn[1])) keep_last();
        if (dec_spi(&chn[0], &chn[1])) keep_last();
        i64 sa = 0, sb2 = 0, saa = 0, sbb = 0, sab = 0;
        for (int i = 0; i < DET_N; i++) {
            int a = chn[0].raw[i], b = chn[1].raw[i];
            sa += a; sb2 += b; saa += a * a; sbb += b * b; sab += a * b;
        }
        i64 cov = (i64)DET_N * sab - sa * sb2, va = (i64)DET_N * saa - sa * sa, vb = (i64)DET_N * sbb - sb2 * sb2;
        int anti = 0;
        if (va > 0 && vb > 0 && cov < 0) {
            i64 c8 = cov >> 12, a8 = va >> 12, b8 = vb >> 12;
            anti = c8 * c8 * 100 > 36 * a8 * b8;                           /* corr < -0.6 */
        }
        if (anti) {
            struct chan *d = &chn[2];
            d->have = 1;
            for (int i = 0; i < DET_N; i++) d->raw[i] = (short)(chn[1].raw[i] - chn[0].raw[i]);     /* CAN_L - CAN_H: recessive high */
            chan_prepare(d, pns);
            if (dec_can(d, 2, 1, 0)) keep_last();
            if (dec_canfd(d, 2, 1, 0)) keep_last();
            chan_negate(d);                                                                          /* A - B: mark high */
            if (dec_uart(d, 2, 1)) keep_last();
            if (dec_modbus(d, 2, 1)) keep_last();
            if (dec_dmx(d, 2, 1)) keep_last();
        }
    }
    dominance();
    /* cards: buses (pair first, then CH1, CH2; best confidence first, at most two per source) */
    static int order[MAXRES];
    int no = 0;
    for (int pass = 0; pass < 3; pass++) {
        int want = pass == 0 ? 2 : pass == 1 ? 0 : 1;
        for (int i = 0; i < nres; i++) if (RES[i].src == want) order[no++] = i;
    }
    for (int i = 1; i < no; i++) { int v = order[i], j = i; for (; j > 0 && RES[order[j - 1]].conf < RES[v].conf; j--) order[j] = order[j - 1]; order[j] = v; }
    int per_src[3] = {0, 0, 0}, top_bus = 0, explained[2] = {0, 0}, decoded[2] = {0, 0};
    int cur_tb = -1;
    for (int pns2 = 0; pns2 < 0; pns2++) (void)pns2;
    for (int oi = 0; oi < no; oi++) {
        struct bres *r = &RES[order[oi]];
        int dup = 0;
        for (int j = 0; j < oi; j++) {
            const struct bres *q = &RES[order[j]];
            if (q->proto == r->proto && !strcmp_s(q->text, r->text) && q->conf >= 40) dup = 1;
        }
        if (r->conf >= 40 && !dup && per_src[r->src] < 2) {
            per_src[r->src]++;
            struct det_card *k = card_new(r->proto, r->src);
            bus_card(r, k, chn, cur_tb);
            top_bus = imax(top_bus, r->conf);
        }
    }
    for (int i = 0; i < nres; i++) {
        const struct bres *r = &RES[i];
        for (int ch = 0; ch < 2; ch++) {
            if (r->src != 2 && r->src != ch) continue;
            if (r->conf >= 60) explained[ch] = 1;
            if (r->conf >= 40) decoded[ch] = 1;
        }
    }
    for (int ch = 0; ch < 2; ch++) if (chn[ch].have) classify_chan(&chn[ch], ch, explained[ch], decoded[ch], top_bus, cur_tb);
    /* sort by rank (stable) and keep the best DET_MAXCARDS; the best score always stays */
    static int idx[16];
    for (int i = 0; i < ngen; i++) idx[i] = i;
    for (int i = 1; i < ngen; i++) { int v = idx[i], j = i; for (; j > 0 && cmp_card(&gen[idx[j - 1]], &gen[v]) > 0; j--) idx[j] = idx[j - 1]; idx[j] = v; }
    int bi = -1, bs = 0;
    for (int i = 0; i < ngen; i++) if (bi < 0 || gen[i].score > bs) { bi = i; bs = gen[i].score; }
    int nk = imin(ngen, DET_MAXCARDS);
    if (bi >= 0) {
        int pos = -1;
        for (int i = 0; i < ngen; i++) if (idx[i] == bi) pos = i;
        if (pos >= nk) { idx[nk - 1] = bi; pos = nk - 1; }
        res->best = pos; res->best_score = bs;
    }
    for (int i = 0; i < nk; i++) res->c[i] = gen[idx[i]];
    res->n = nk;
    return nk;
}

/* debugging aid of the host harness: levels and edge list of a channel of the last analysis */
int detect_dbg_chan(int ch, int *lo2, int *hi2, int *noise16, int *bimodal, int *init, const int **t)
{
    const struct chan *c = &chn[ch];
    *lo2 = c->lo2; *hi2 = c->hi2; *noise16 = c->noise16; *bimodal = c->bimodal; *init = c->e.init; *t = c->e.t;
    return c->e.n;
}

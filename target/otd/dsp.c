/* Level histogram and spectrum of the current record, integer arithmetic only.
 *
 * Histogram: the 4064 samples of a channel go into 64 bins of 4 counts. Two peaks holding >= 75 % of all samples (within +-3 bins)
 * mean a digital signal, one peak with 90 % a DC level, anything else is analog (a sine has two maxima too, but many samples between).
 *
 * Spectrum: 512 points from the middle of the record (Hann or rectangular window with the same coherent gain), radix-2 decimation in
 * time, Q15 twiddles from a quarter-wave table, scaling by 1/2 per stage. Samples come from proc_samples() (filters, math channel M).
 * spec_peaks() builds the peak table of one channel: the 5 largest local maxima (each pick blocks +-3 bins), frequency from a parabola
 * through three log magnitudes (1/16 bin), level in 1/10 dB relative to the largest, plus a THD estimate (2nd..5th harmonic).
 * Cost on the ARM (35 ns per memory access): about 3.2 ms per channel, ~10 ms for CH1, CH2 and M, peak table ~0.4 ms.
 * The display recomputes at most every 500 ms (ui.c); link command 0x7a computes one channel on request. */
#include "otd.h"

void hist_compute(struct hist_res *h)
{
    for (int c = 0; c < 2; c++) {
        unsigned *b = h->bin[c];
        for (int i = 0; i < HBINS; i++) b[i] = 0;
        const signed char *s = proc_samples(c);
        long long sv[HBINS];                                         /* true sum of sample values per bin: a flat level reads as itself, not as its bin centre */
        for (int i = 0; i < HBINS; i++) sv[i] = 0;
        for (int i = 0; i < NSAMP; i++) { b[((int)s[i] + 128) >> 2]++; sv[((int)s[i] + 128) >> 2] += s[i]; }
        int p1 = 0;
        unsigned mx = 0;
        for (int i = 0; i < HBINS; i++) if (b[i] > mx) { mx = b[i]; p1 = i; }
        h->maxbin[c] = mx;
        unsigned m1 = 0;
        for (int i = p1 - 3; i <= p1 + 3; i++) if (i >= 0 && i < HBINS) m1 += b[i];
        int p2 = -1;
        unsigned m2 = 0, best = 0;
        for (int i = 0; i < HBINS; i++) if ((i < p1 - 6 || i > p1 + 6) && b[i] > best) { best = b[i]; p2 = i; }
        if (p2 >= 0) for (int i = p2 - 3; i <= p2 + 3; i++) if (i >= 0 && i < HBINS) m2 += b[i];
        h->kind[c] = 0; h->pk[c][0] = p1; h->pk[c][1] = -1;
        /* level of a peak: mean of the samples in +-2 bins, in uV at the scale of the shown record, relative to its zero-volt line (the bin centre would read 1.5 counts too high) */
        long long uvc = vert_uv(c);
        int pos = vert_pos(c);
        long long lv[2] = {0, 0};
        for (int k = 0; k < 2; k++) {
            int p = k ? p2 : p1;
            if (p < 0) continue;
            long long w = 0, sum = 0;
            for (int i = p - 2; i <= p + 2; i++) if (i >= 0 && i < HBINS) { w += b[i]; sum += sv[i]; }
            lv[k] = w ? sum * uvc / w - (long long)pos * uvc : 0;
        }
        if (m1 * 10 >= NSAMP * 9) {
            h->kind[c] = 2; h->hi_uv[c] = h->lo_uv[c] = lv[0];
        } else if (p2 >= 0 && (m1 + m2) * 4 >= NSAMP * 3 && m2 * 10 >= NSAMP &&
                   b[(p1 + p2) / 2] * 5 <= (b[p1] < b[p2] ? b[p1] : b[p2])) {      /* empty valley between the peaks */
            h->kind[c] = 1;
            int hi = lv[0] >= lv[1] ? 0 : 1;
            h->hi_uv[c] = lv[hi]; h->lo_uv[c] = lv[1 - hi];
            h->pk[c][0] = hi ? p2 : p1; h->pk[c][1] = hi ? p1 : p2;
        }
    }
}

/* FFT */
static const short sintab[129] = {
    0, 402, 804, 1206, 1608, 2009, 2410, 2811, 3212, 3612, 4011, 4410, 4808, 5205, 5602, 5998, 6393, 6786, 7179, 7571,
    7962, 8351, 8739, 9126, 9512, 9896, 10278, 10659, 11039, 11417, 11793, 12167, 12539, 12910, 13279, 13645, 14010,
    14372, 14732, 15090, 15446, 15800, 16151, 16499, 16846, 17189, 17530, 17869, 18204, 18537, 18868, 19195, 19519,
    19841, 20159, 20475, 20787, 21096, 21403, 21705, 22005, 22301, 22594, 22884, 23170, 23452, 23731, 24007, 24279,
    24547, 24811, 25072, 25329, 25582, 25832, 26077, 26319, 26556, 26790, 27019, 27245, 27466, 27683, 27896, 28105,
    28310, 28510, 28706, 28898, 29085, 29268, 29447, 29621, 29791, 29956, 30117, 30273, 30424, 30571, 30714, 30852,
    30985, 31113, 31237, 31356, 31470, 31580, 31685, 31785, 31880, 31971, 32057, 32137, 32213, 32285, 32351, 32412,
    32469, 32521, 32567, 32609, 32646, 32678, 32705, 32728, 32745, 32757, 32765, 32767};

/* sin(2 pi k / 512) in Q15 */
static int sin512(int k)
{
    k &= 511;
    int neg = 0;
    if (k >= 256) { k -= 256; neg = 1; }
    if (k > 128) k = 256 - k;
    return neg ? -sintab[k] : sintab[k];
}

static int re[NFFT], im[NFFT];

static unsigned isqrt32(unsigned v)
{
    unsigned r = 0, bit = 1u << 30;
    while (bit > v) bit >>= 2;
    while (bit) { if (v >= r + bit) { v -= r + bit; r = (r >> 1) + bit; } else r >>= 1; bit >>= 2; }
    return r;
}

static void fft(void)
{
    for (int i = 0, j = 0; i < NFFT; i++) {                        /* bit reversal */
        if (i < j) { int t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
        int m = NFFT >> 1;
        while (m >= 1 && (j & m)) { j ^= m; m >>= 1; }
        j |= m;
    }
    for (int len = 2; len <= NFFT; len <<= 1) {
        int half = len >> 1, tw = NFFT / len;
        for (int k = 0; k < half; k++) {
            int wr = sin512(k * tw + 128), wi = -sin512(k * tw);   /* cos, -sin */
            for (int i = k; i < NFFT; i += len) {
                int j = i + half;
                int tr = (wr * re[j] - wi * im[j]) >> 15;       /* |values| < 2^14, |w| <= 2^15: fits 32 bits */
                int ti = (wr * im[j] + wi * re[j]) >> 15;
                int ur = re[i], ui = im[i];
                re[i] = (ur + tr) >> 1; im[i] = (ui + ti) >> 1;
                re[j] = (ur - tr) >> 1; im[j] = (ui - ti) >> 1;
            }
        }
    }
}

/* 256 log2(1 + k/16), k = 0 .. 16, and 65536 2^(-k/16) */
static const unsigned short lg_tab[17] = {0, 22, 44, 63, 82, 100, 118, 134, 150, 165, 179, 193, 207, 220, 232, 244, 256};
static const unsigned ex_tab[17] = {65536, 62757, 60097, 57549, 55109, 52773, 50535, 48393, 46341, 44376, 42495, 40693, 38968, 37316, 35734, 34219, 32768};

/* 256 log2(v): eight fractional bits, error below 0.003 octave (0.02 dB) */
static int lg256(unsigned v)
{
    if (!v) return 0;
    int e = 31 - __builtin_clz(v);
    unsigned mant = e >= 8 ? v >> (e - 8) : v << (8 - e);          /* 256 .. 511 */
    unsigned idx = (mant - 256) >> 4, f = (mant - 256) & 15;
    return e * 256 + lg_tab[idx] + (((int)lg_tab[idx + 1] - (int)lg_tab[idx]) * (int)f >> 4);
}

/* 65536 / 2^(q / 256) for q >= 0 */
static unsigned ex256(int q)
{
    if (q < 0) q = 0;
    int e = q >> 8;
    if (e > 20) return 0;
    unsigned idx = ((unsigned)q >> 4) & 15, f = (unsigned)q & 15;
    unsigned v = ex_tab[idx] - (((unsigned)ex_tab[idx] - ex_tab[idx + 1]) * f >> 4);
    return v >> e;
}

int spec_window = 1;                                               /* 0 rectangular, 1 Hann */

void spec_compute(struct spec_res *s, unsigned period_ns, int window, int chmask)
{
    s->top = 0;
    s->window = window;
    s->period_ns = period_ns;
    for (int c = 0; c < 3; c++) {
        s->have[c] = 0;
        s->peak_mhz[c] = 0;
        const signed char *x0 = (chmask >> c) & 1 ? proc_samples(c) : 0;
        if (!x0) continue;
        const signed char *x = x0 + CENTER - NFFT / 2;
        long long sum = 0;
        for (int i = 0; i < NFFT; i++) sum += x[i];
        int mean = (int)(sum / NFFT);                               /* no DC line: it would hide everything */
        for (int i = 0; i < NFFT; i++) {
            int w = window ? (32767 - sin512(i + 128)) >> 1 : 16383;       /* Hann, Q15; rectangular with the same mean (coherent gain) */
            re[i] = ((x[i] - mean) * w) >> 8;
            im[i] = 0;
        }
        fft();
        s->have[c] = 1;
        for (int k = 0; k < NFFT / 2; k++) {
            unsigned a = (unsigned)(re[k] < 0 ? -re[k] : re[k]), b = (unsigned)(im[k] < 0 ? -im[k] : im[k]);
            unsigned mag = isqrt32(a * a + b * b);                  /* below 2^15 + 2^15: the square fits */
            s->mag[c][k] = (unsigned short)(mag > 65535 ? 65535 : mag);
            int v = mag ? lg256(mag) >> 4 : 0;
            s->lg[c][k] = (unsigned char)(v > 255 ? 255 : v);
        }
        int pk = 2;
        for (int k = 2; k < NFFT / 2 - 1; k++) if (s->lg[c][k] > s->lg[c][pk]) pk = k;
        if (s->lg[c][pk] > s->top) s->top = s->lg[c][pk];
        struct spec_peaks pp;
        spec_peaks(s, c, &pp);
        s->peak_mhz[c] = pp.n ? pp.p[0].f_mhz : 0;
    }
}

/* the vertex of the parabola through the log magnitudes around bin k: position in 1/16 bin (-8 .. 8) and level in 1/256 octave */
static void vertex(const struct spec_res *s, int c, int k, int *p16, int *lgv)
{
    int a = lg256(s->mag[c][k - 1]), b = lg256(s->mag[c][k]), d = lg256(s->mag[c][k + 1]), den = a - 2 * b + d, p = 0;
    if (den < 0) p = 8 * (a - d) / den;
    if (p > 8) p = 8;
    if (p < -8) p = -8;
    *p16 = p;
    *lgv = b - (a - d) * p / 64;                                    /* b - (a - d) p / 4, p in 1/16 */
}

static unsigned isqrt64(unsigned long long v)
{
    unsigned long long r = 0, bit = 1ULL << 62;
    while (bit > v) bit >>= 2;
    while (bit) { if (v >= r + bit) { v -= r + bit; r = (r >> 1) + bit; } else r >>= 1; bit >>= 2; }
    return (unsigned)r;
}

void spec_peaks(const struct spec_res *s, int c, struct spec_peaks *o)
{
    o->n = 0; o->thd_ok = 0; o->thd_x100 = 0; o->harmonics = 0; o->bin_mhz = 0;
    if (c < 0 || c > 2 || !s->have[c]) return;
    unsigned long long fs_mhz = s->period_ns ? 1000000000000ULL / s->period_ns : 0;
    o->bin_mhz = fs_mhz / NFFT;
    const unsigned short *m = s->mag[c];
    unsigned char blocked[NFFT / 2];
    for (int k = 0; k < NFFT / 2; k++) blocked[k] = 0;
    int ref_lg = 0, pos0 = 0;
    for (int n = 0; n < SPEC_NPEAKS; n++) {
        int best = -1;
        for (int k = 2; k < NFFT / 2 - 1; k++)
            if (!blocked[k] && m[k] >= m[k - 1] && m[k] > m[k + 1] && (best < 0 || m[k] > m[best])) best = k;
        if (best < 0 || m[best] < 3) break;                         /* below 2^1.5: 8 bit sample noise */
        int p16, lgv;
        vertex(s, c, best, &p16, &lgv);
        if (!n) {
            ref_lg = lgv; pos0 = best * 16 + p16;
        } else if (ref_lg - lgv > 60 * 256 / 6) break;               /* more than 60 dB below the largest */
        struct spec_peak *q = &o->p[n];
        q->bin = best;
        q->f_mhz = fs_mhz * (unsigned long long)(best * 16 + p16) / (16ULL * NFFT);
        q->db10 = (lgv - ref_lg) * 602 / 2560;
        q->mag = (unsigned)m[best];
        q->lg = lgv;
        o->n++;
        for (int k = best - 3; k <= best + 3; k++) if (k >= 0 && k < NFFT / 2) blocked[k] = 1;
    }
    if (!o->n) return;
    /* THD + N: 2nd..5th harmonic of the largest peak, each the largest bin within +-2 bins of the expected place */
    unsigned long long sq = 0;
    int used = 0;
    for (int h = 2; h <= 5; h++) {
        int e16 = h * pos0, kc = (e16 + 8) >> 4;
        if (kc + 2 >= NFFT / 2 - 1) break;                          /* beyond the Nyquist frequency */
        int kb = kc;
        for (int k = kc - 2; k <= kc + 2; k++) if (m[k] > m[kb]) kb = k;
        used++;
        if (kb < 2 || kb >= NFFT / 2 - 1) continue;
        int p16, lgv;
        vertex(s, c, kb, &p16, &lgv);
        unsigned r = ex256(ref_lg - lgv);                           /* amplitude ratio, Q16 */
        sq += (unsigned long long)r * r;
    }
    o->harmonics = used;
    if (used) { o->thd_ok = 1; o->thd_x100 = (unsigned)((unsigned long long)isqrt64(sq) * 10000ULL >> 16); }
}

/* Math channel 'M' and digital filters (integer arithmetic only).
 *
 * Display, measurements, spectrum and histogram read proc_samples(c) instead of rec.ch:
 *   c = 0, 1  CH1 / CH2 after the channel filter (raw samples when the filter is off: no copy)
 *   c = 2     the math channel M, computed from the FILTERED inputs (0 while M is off)
 * Raw data stay untouched: history, references, mask test, software trigger, the link (0x62 ACQUIRE, 0x75 HISTORY, 0x78 REF) and
 * detection (except "DETECT ON M") work on rec.ch. The view is rebuilt lazily when a new record was stored (rec_seq) or a setting
 * changed (proc_gen); roughly 1.5 ms on the ARM926 for what is switched on.
 *
 * Filters (per channel, sample periods N = 2 .. 256 as the time constant):
 *   LP      IIR of the first order y += (x - y) / N, 8 fractional bits, starts at the first sample (cut-off about 1 / (2 pi N) of the sample rate);
 *           the output lags the input by about N samples
 *   HP      x - LP(x), limited to 8 bits
 *   MEDIAN  median of three neighbours (removes single-sample spikes, edges stay sharp); the two end samples are copied
 *
 * Math: a = filtered CH1, b = filtered CH2, every result is an 8 bit sample at 25 counts per division like the channels.
 *   SUB / ADD   a - b, a + b
 *   MUL         a x b / 128 (two full-scale inputs give 126)
 *   DIV         a x 32 / b (one unit = 1/32; |b| < 2 gives 0)
 *   DIFF1/2     d/dt: 2 x (x[i+1] - x[i-1]) = four times the slope in counts per sample (one-sided at the ends)
 *   INT1/2      integral: running sum of (x - mean of the record) with the linear drift removed (the mean of a record is never exact) and centred in
 *               the middle of its range, / 16 (counts x samples)
 * The 32 bit intermediate value is scaled by 2^shift and limited to -128 .. 127. Scale AUTO: only shrinks for SUB / ADD / MUL / DIV (the result keeps its
 * meaning in counts as long as it fits), shrinks or magnifies for DIFF / INT so that the peak lies between 48 and 127 (it keeps the last shift while the
 * peak stays between 24 and 127: no flicker). Manual scale: shift -4 .. +4. proc_math_shift() tells the shift that was used. */
#include "otd.h"

int math_on, math_cards, math_detect;
static int op, scale;                            /* scale 0 auto, 1..9 = shift -4 .. +4 */
static int ftype[2], fn[2] = {8, 8};
static unsigned gen = 1, vseq = ~0u, vgen;
static signed char vbuf[3][NSAMP];
static const signed char *vp[3];
static int eff_shift, auto_shift, auto_op = -1;

static const char *const op_names[NMO] = {"CH1 - CH2", "CH1 + CH2", "CH1 x CH2", "CH1 / CH2", "d/dt CH1", "d/dt CH2", "int CH1", "int CH2"};
static const char *const ft_names[NFT] = {"Off", "Low-pass", "High-pass", "Median 3"};
const char *math_op_name(int o) { return o >= 0 && o < NMO ? op_names[o] : "?"; }
const char *filter_name(int t) { return t >= 0 && t < NFT ? ft_names[t] : "?"; }

int math_get_op(void) { return op; }
int math_get_scale(void) { return scale; }
int filter_get_type(int c) { return ftype[c & 1]; }
int filter_get_n(int c) { return fn[c & 1]; }
unsigned proc_gen(void) { return gen; }
void proc_invalidate(void) { gen++; }                      /* a vertical setting changed: view, layers and statistics restart */
int proc_math_shift(void) { return eff_shift; }

int proc_set_math(int on, int o, int sc, int cards, int det)
{
    if (on > 1 || o >= NMO || sc > 9 || cards > 1 || det > 1) return 1;
    if (on >= 0) math_on = on;
    if (o >= 0) op = o;
    if (sc >= 0) scale = sc;
    if (cards >= 0) math_cards = cards;
    if (det >= 0) math_detect = det;
    auto_op = -1;
    gen++;
    return 0;
}

int proc_set_filter(int c, int type, int n)
{
    if (c < 0 || c > 1 || type >= NFT || (n >= 0 && (n < 2 || n > 256))) return 1;
    if (type >= 0) ftype[c] = type;
    if (n >= 0) fn[c] = n;
    gen++;
    return 0;
}

static const unsigned char fn_steps[13] = {2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 128, 255};   /* 255 + 1 = 256 below */

void proc_filter_n_step(int c, int dir)
{
    int k = 0;
    for (int i = 0; i < 13; i++) if ((fn_steps[i] == 255 ? 256 : fn_steps[i]) <= fn[c & 1]) k = i;
    k = (k + dir + 13) % 13;
    proc_set_filter(c, -1, fn_steps[k] == 255 ? 256 : fn_steps[k]);
}

static signed char sat8(int v) { return (signed char)(v > 127 ? 127 : v < -128 ? -128 : v); }

static void lowpass(const signed char *x, signed char *y, int n)
{
    int alpha = 65536 / n;
    int s = x[0] << 8;
    for (int i = 0; i < NSAMP; i++) {
        s += (int)(((long long)((x[i] << 8) - s) * alpha) >> 16);
        y[i] = sat8((s + 128) >> 8);
    }
}

static void filter_apply(const signed char *x, signed char *y, int type, int n)
{
    if (type == FT_LP) lowpass(x, y, n);
    else if (type == FT_HP) {
        int alpha = 65536 / n, s = x[0] << 8;
        for (int i = 0; i < NSAMP; i++) {
            s += (int)(((long long)((x[i] << 8) - s) * alpha) >> 16);
            y[i] = sat8(x[i] - ((s + 128) >> 8));
        }
    } else {                                                      /* median of three */
        y[0] = x[0]; y[NSAMP - 1] = x[NSAMP - 1];
        for (int i = 1; i < NSAMP - 1; i++) {
            int a = x[i - 1], b = x[i], c = x[i + 1], t;
            if (a > b) { t = a; a = b; b = t; }
            if (b > c) { b = c; }
            y[i] = (signed char)(a > b ? a : b);
        }
    }
}

/* the 32 bit intermediate value of sample i */
static int inter(int o, const signed char *a, const signed char *b, int i)
{
    switch (o) {
    case MO_SUB: return a[i] - b[i];
    case MO_ADD: return a[i] + b[i];
    case MO_MUL: return (a[i] * b[i] + 64) >> 7;
    case MO_DIV: return b[i] > -2 && b[i] < 2 ? 0 : a[i] * 32 / b[i];
    default: {
        const signed char *x = (o == MO_DIFF1) ? a : b;
        int lo = i > 0 ? i - 1 : i, hi = i < NSAMP - 1 ? i + 1 : i;
        return (x[hi] - x[lo]) * (lo == i - 1 && hi == i + 1 ? 2 : 4);
    }
    }
}

/* shift for the peak of the intermediate values (manual: fixed; auto: see the header) */
static int choose_shift(int peak)
{
    if (scale) return scale - 5;
    int grow = op >= MO_DIFF1;
    if (grow && auto_op == op && peak > 0) {                      /* keep the shift while the peak stays in 24 .. 127 */
        long long v = auto_shift >= 0 ? (long long)peak << auto_shift : peak >> -auto_shift;
        if (v <= 127 && v >= 24) return auto_shift;
    }
    int sh = grow ? 6 : 0;
    while (sh > -14 && (sh >= 0 ? (long long)peak << sh : peak >> -sh) > 127) sh--;
    if (!peak) sh = 0;
    auto_shift = sh; auto_op = op;
    return sh;
}

static void math_calc(const signed char *a, const signed char *b, signed char *out)
{
    int peak = 0;
    static short tmp[NSAMP];                                      /* 16 bit intermediate values */
    if (op >= MO_INT1) {
        /* integral of the AC part, drift removed: S[i] = running sum of (x - mean) in 1/256 count; the straight line through S (least squares; a mean that does
         * not fit a whole number of periods makes a ramp) is subtracted, the rest is centred in the middle of its range */
        const signed char *x = op == MO_INT1 ? a : b;
        long long sum = 0;
        for (int i = 0; i < NSAMP; i++) sum += x[i];
        int mean256 = (int)((sum * 256 + (sum < 0 ? -NSAMP / 2 : NSAMP / 2)) / NSAMP);
        long long sumS = 0, sumuS = 0, sumu2 = 0;
        int s = 0;
        for (int i = 0; i < NSAMP; i++) {
            s += x[i] * 256 - mean256;
            long long u = 2 * i - (NSAMP - 1);
            sumS += s; sumuS += u * s; sumu2 += u * u;
        }
        int meanS = (int)(sumS / NSAMP);
        long long slope_q8 = sumu2 ? sumuS * 256 / sumu2 : 0;
        int mn = 0x7FFFFFFF, mx = -0x7FFFFFFF;
        s = 0;
        for (int i = 0; i < NSAMP; i++) {
            s += x[i] * 256 - mean256;
            int d = s - meanS - (int)((slope_q8 * (2 * i - (NSAMP - 1))) >> 8);
            if (d < mn) mn = d;
            if (d > mx) mx = d;
        }
        int centre = (int)(((long long)mn + mx) / 2);
        s = 0;
        for (int i = 0; i < NSAMP; i++) {                         /* (S - fit - centre) / 4096 = counts x samples / 16 */
            s += x[i] * 256 - mean256;
            int v = (s - meanS - (int)((slope_q8 * (2 * i - (NSAMP - 1))) >> 8) - centre) >> 12;
            tmp[i] = (short)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
            int av = tmp[i] < 0 ? -tmp[i] : tmp[i];
            if (av > peak) peak = av;
        }
    } else {
        for (int i = 0; i < NSAMP; i++) {
            int v = inter(op, a, b, i);
            tmp[i] = (short)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
            int av = v < 0 ? -v : v;
            if (av > peak) peak = av;
        }
    }
    int sh = choose_shift(peak);
    eff_shift = sh;
    for (int i = 0; i < NSAMP; i++) out[i] = sat8(sh >= 0 ? (int)tmp[i] << sh : (int)tmp[i] >> -sh);
}

static void refresh(void)
{
    if (vseq == rec_seq && vgen == gen) return;
    vseq = rec_seq; vgen = gen;
    const signed char *in[2];
    for (int c = 0; c < 2; c++) {
        in[c] = rec.ch[c];
        if (ftype[c]) { filter_apply(rec.ch[c], vbuf[c], ftype[c], fn[c]); in[c] = vbuf[c]; }
        if (vert_invert(c)) {                                     /* software invert (vert.c): negate the view, -128 saturates to 127 */
            const signed char *src = in[c];
            for (int i = 0; i < NSAMP; i++) vbuf[c][i] = src[i] == -128 ? 127 : (signed char)-src[i];
            in[c] = vbuf[c];
        }
        vp[c] = in[c];
    }
    vp[2] = 0;
    if (math_on) { math_calc(in[0], in[1], vbuf[2]); vp[2] = vbuf[2]; }
}

const signed char *proc_samples(int c)
{
    if (c < 0 || c > 2) return 0;
    refresh();
    return vp[c];
}

/* the two channels detection analyses: M alone (differential bus CH1 - CH2) or the raw CH1 / CH2 */
void proc_detect_pair(const signed char **a, const signed char **b)
{
    if (math_on && math_detect) { *a = proc_samples(2); *b = 0; return; }
    *a = rec.ch[0]; *b = rec.ch[1];
}

int proc_detect_on_math(void) { return math_on && math_detect; }

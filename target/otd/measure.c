/* More measurements, cursors and the measurement log of otd (integer arithmetic only, no floating point).
 *
 * measure_extra(): per record and channel, in one pass over the histogram and one over the edges:
 *   - levels: the high and the low level are the modes of the upper and the lower half of the histogram (centre of mass of
 *     +-2 bins, 1/16 count), so a ringing edge does not move them; amplitude = high - low
 *   - edges: crossings of the middle level with hysteresis (amplitude / 8), interpolated linearly between the two samples in
 *     1/256 sample; PERIOD = distance of the first and the last rising crossing / (n - 1) (at least three), PULSE + / PULSE - =
 *     mean distance of a rising to the next falling crossing and the other way round, DUTY = high / (high + low). Only complete
 *     pulses inside the record count.
 *   - RISE / FALL: 10 % to 90 % of the amplitude, both crossings interpolated, mean over (at most) 32 edges that lie completely
 *     inside the record. The statistics (stat.c) call an edge shorter than three sample periods "unresolved": two samples do not
 *     tell the shape of an edge.
 *   - OVERSHOOT: the larger of the excess above the high and below the low level, in permille of the amplitude
 *   - MEAN, RMS (AC + DC, sqrt of the mean square): over whole periods when a period was found, else over the whole record
 *   - MIN, MAX: extreme samples of the record
 * Voltages are in microvolts: ADC counts x vert_uv(c) (range and probe of the record, 25 counts per division), minus the position for the absolute values
 * (MIN, MAX, MEAN, RMS, cursors): volts = (sample - position) x scale.
 *
 * Cursors: two time cursors (samples from the trigger point, window +-1600 samples = 640 columns x 5) and two voltage cursors
 * (counts); the values come from the sample period and the scale of the shown record. The display draws them inside its sweep (ui.c).
 *
 * Log: rows of the stable values in RAM, appended to /own/log/measure.csv every flush interval (flash wear), rotation at 1 MB. */
#include "otd.h"
#pragma GCC optimize ("O2", "no-tree-loop-distribute-patterns")                                  /* hot code: speed over size */

unsigned char meas_sel[3][3] = {{M_FREQ, M_PKPK, M_SHAPE}, {M_FREQ, M_PKPK, M_SHAPE}, {M_FREQ, M_PKPK, M_SHAPE}};

static const char *const names[NMEAS] = {"FREQ", "PK-PK", "SHAPE", "PERIOD", "DUTY", "PULSE +", "PULSE -", "RISE", "FALL", "OVERSHOOT", "MEAN", "RMS", "MIN", "MAX"};
const char *meas_name(int m) { return m >= 0 && m < NMEAS ? names[m] : "?"; }

void meas_sel_default(void)
{
    for (int c = 0; c < 3; c++) { meas_sel[c][0] = M_FREQ; meas_sel[c][1] = M_PKPK; meas_sel[c][2] = M_SHAPE; }
    settings_save();
}

static int sel_used(int c, int slot, int m)
{
    for (int s = 0; s < 3; s++) if (s != slot && meas_sel[c][s] == m) return 1;
    return 0;
}

void meas_sel_cycle(int c, int slot)
{
    if (c < 0 || c > 2 || slot < 0 || slot > 2) return;
    int m = meas_sel[c][slot];
    for (int i = 0; i < NMEAS; i++) { m = (m + 1) % NMEAS; if (!sel_used(c, slot, m)) break; }
    meas_sel[c][slot] = (unsigned char)m;
    settings_save();
}

void meas_sel_step(int c, int slot, int dir)
{
    if (c < 0 || c > 2 || slot < 0 || slot > 2) return;
    int m = meas_sel[c][slot], d = dir < 0 ? NMEAS - 1 : 1;
    for (int i = 0; i < NMEAS; i++) { m = (m + d) % NMEAS; if (!sel_used(c, slot, m)) break; }
    meas_sel[c][slot] = (unsigned char)m;
    settings_save();
}

int meas_sel_set(int c, int slot, int m)
{
    if (c < 0 || c > 2 || slot < 0 || slot > 2 || m < 0 || m >= NMEAS) return 1;
    if (meas_sel[c][slot] == m) return 0;
    for (int s = 0; s < 3; s++) if (s != slot && meas_sel[c][s] == m) meas_sel[c][s] = meas_sel[c][slot];
    meas_sel[c][slot] = (unsigned char)m;
    settings_save();
    return 0;
}

void meas_sel_fix(void)
{
    for (int c = 0; c < 3; c++)
        for (int s = 0; s < 3; s++) {
            int m = meas_sel[c][s];
            if (m >= NMEAS || m < 0) m = 0;
            for (int i = 0, j = 0; i < NMEAS && j < s; i++) { for (j = 0; j < s && meas_sel[c][j] != m; j++) {} if (j < s) m = (m + 1) % NMEAS; }
            meas_sel[c][s] = (unsigned char)m;
        }
}

/* number text */
char *put_ull(char *p, unsigned long long v)
{
    char t[24];
    int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = t[--n];
    return p;
}

char *put_ll(char *p, long long v)
{
    if (v < 0) { *p++ = '-'; return put_ull(p, (unsigned long long)(-v)); }
    return put_ull(p, (unsigned long long)v);
}

static unsigned isqrt64(unsigned long long v)
{
    unsigned long long r = 0, bit = 1ULL << 62;
    while (bit > v) bit >>= 2;
    while (bit) { if (v >= r + bit) { v -= r + bit; r = (r >> 1) + bit; } else r >>= 1; bit >>= 2; }
    return (unsigned)r;
}

static unsigned ndig(unsigned long long v) { unsigned n = 1; while (v >= 10) { v /= 10; n++; } return n; }

/* a time in ps with `sig` significant digits: ps, ns, us, ms, s */
const char *meas_fmt_time(char *val, long long ps, int sig)
{
    static const char *const unit[5] = {"ps", "ns", "µs", "ms", "s"};
    unsigned long long a = ps < 0 ? 0 : (unsigned long long)ps, div = 1, dv, r;
    int u = 0, dec;
    while (u < 4 && a >= div * 1000) { div *= 1000; u++; }          /* value in unit u: a / div, 1 .. 999.x */
    for (;;) {
        unsigned long long scaled = a * 1000 / div, step = 1;
        dec = sig - (int)ndig(scaled / 1000);
        if (dec < 0) dec = 0;
        if (dec > 3) dec = 3;
        for (int i = 0; i < 3 - dec; i++) step *= 10;
        dv = 1;
        for (int i = 0; i < dec; i++) dv *= 10;
        r = (scaled + step / 2) / step;
        if (r / dv >= 1000 && u < 4) { u++; div *= 1000; continue; }    /* 999.96 ns rounds to 1000: write 1.00 us */
        break;
    }
    char *p = put_ull(val, r / dv);
    if (dec) {
        *p++ = '.';
        for (unsigned long long d = dv / 10; d; d /= 10) *p++ = (char)('0' + (r / d) % 10);
    }
    *p = 0;
    return unit[u];
}

/* measurements of one record */
#define MAXE 64                 /* edge positions kept per direction */
#define MAXEDGE 32              /* edges used for the rise / fall time */
#define V16(i) (((int)s[i] + 128) << 4)
#define FULL16 (255 << 4)

static long long q8_ps(long long q, unsigned period_ns) { return q * (long long)period_ns * 125 / 32; }

/* centre of mass of +-2 histogram bins around bin b, in 1/16 count (bin index = sample + 128) */
static int centroid16(const unsigned *h, int b)
{
    unsigned long long w = 0, sum = 0;
    for (int i = b - 2; i <= b + 2; i++) if (i >= 0 && i < 256) { w += h[i]; sum += (unsigned long long)h[i] * (unsigned)i; }
    return w ? (int)((sum * 16 + w / 2) / w) : b * 16;
}

/* 10 % to 90 % time of the edge whose middle crossing is at sample j (first sample at or above the middle; inv: falling edge, the
 * signal is mirrored). lo, hi: the search must stay between these samples. Returns the time in 1/256 sample, 0 if the edge is not
 * complete inside the record. */
static int edge_time(const signed char *s, int j, int inv, int base16, int top16, int lo, int hi)
{
    int amp = top16 - base16;
    int t10 = base16 + amp / 10, t90 = base16 + amp * 9 / 10;
#define W(i) (inv ? FULL16 - V16(i) : V16(i))
    int k = j - 1;
    while (k > lo && W(k) > t10) k--;
    if (k < 0 || W(k) > t10) return 0;
    int a = W(k), b = W(k + 1);
    if (b <= a) return 0;
    long long p10 = (long long)k * 256 + (long long)(t10 - a) * 256 / (b - a);
    k = j;
    while (k < hi && W(k) < t90) k++;
    if (k >= NSAMP || W(k) < t90 || k < 1) return 0;
    a = W(k - 1); b = W(k);
    if (b <= a) return 0;
    long long p90 = (long long)(k - 1) * 256 + (long long)(t90 - a) * 256 / (b - a);
#undef W
    return p90 > p10 ? (int)(p90 - p10) : 0;
}

/* mean distance a[i] -> first b after it (before the next a); complete pairs only. trunc: the arrays are cut at MAXE */
static int pair_mean(const int *a, int na, const int *b, int nb, int trunc, long long *mean)
{
    long long sum = 0;
    int n = 0, k = 0;
    for (int i = 0; i < na; i++) {
        while (k < nb && b[k] <= a[i]) k++;
        if (k >= nb) break;
        if (i + 1 < na ? b[k] < a[i + 1] : !trunc) { sum += b[k] - a[i]; n++; }
    }
    if (!n) return 0;
    *mean = sum / n;
    return n;
}

static unsigned hist256[256];

void measure_extra(int c, unsigned period_ns, struct xraw *x)
{
    const signed char *s = proc_samples(c);
    x->valid = 0;
    for (int m = 0; m < NMEAS; m++) x->v[m] = 0;
    if (!s) return;
    long long uvc = vert_uv(c);
    int pos = vert_pos(c);                                      /* zero-volt line in the view (0 for M) */
    for (int i = 0; i < 256; i++) hist256[i] = 0;
    int lo = 127, hi = -128;
    for (int i = 0; i < NSAMP; i++) { int v = s[i]; hist256[v + 128]++; if (v < lo) lo = v; if (v > hi) hi = v; }
    x->v[M_MIN] = (long long)(lo - pos) * uvc; x->valid |= 1u << M_MIN;
    x->v[M_MAX] = (long long)(hi - pos) * uvc; x->valid |= 1u << M_MAX;
    /* 0.5 % / 99.5 % percentiles, as in ui.c measure() */
    unsigned acc = 0, lim = NSAMP / 200;
    int p_lo = 0, p_hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist256[i]; if (acc > lim) { p_lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist256[i]; if (acc > lim) { p_hi = i; break; } }
    int pp = p_hi - p_lo;

    int nr = 0, nf = 0, first_r = 0, last_r = 0;
    int R[MAXE], F[MAXE];
    int base16 = 0, top16 = 0, edges_ok = 0;
    if (pp > 6) {
        int mid_i = (p_lo + p_hi) / 2, bb = p_lo, tt = p_hi;
        unsigned bm = 0, tm = 0;
        for (int i = p_lo; i <= p_hi; i++) {
            unsigned w = (i > 0 ? hist256[i - 1] : 0) + 2 * hist256[i] + (i < 255 ? hist256[i + 1] : 0);
            if (i <= mid_i) { if (w > bm) { bm = w; bb = i; } }
            else if (w > tm) { tm = w; tt = i; }
        }
        base16 = centroid16(hist256, bb);
        top16 = centroid16(hist256, tt);
        int amp = top16 - base16;
        if (amp >= 5 * 16) {
            edges_ok = 1;
            int mid = (base16 + top16) / 2, hy = amp / 8 + 16, lowt = mid - hy, hight = mid + hy;
            int state = V16(0) < lowt ? 1 : V16(0) > hight ? 2 : 0;
            for (int i = 1; i < NSAMP; i++) {
                int v = V16(i);
                if (state == 1 && v >= mid) {
                    int j = i;
                    while (j > 0 && V16(j - 1) >= mid) j--;
                    if (j < 1) { state = 0; continue; }
                    int a = V16(j - 1), b = V16(j);
                    int pos = b > a ? (j - 1) * 256 + (mid - a) * 256 / (b - a) : j * 256;
                    if (nr < MAXE) R[nr] = pos;
                    if (!nr) first_r = pos;
                    last_r = pos;
                    nr++;
                    state = v > hight ? 2 : 0;
                } else if (state == 2 && v <= mid) {
                    int j = i;
                    while (j > 0 && V16(j - 1) <= mid) j--;
                    if (j < 1) { state = 0; continue; }
                    int a = V16(j - 1), b = V16(j);
                    int pos = a > b ? (j - 1) * 256 + (a - mid) * 256 / (a - b) : j * 256;
                    if (nf < MAXE) F[nf] = pos;
                    nf++;
                    state = v < lowt ? 1 : 0;
                } else if (v < lowt) state = 1;
                else if (v > hight) state = 2;
            }
        }
    }
    int nrs = nr < MAXE ? nr : MAXE, nfs = nf < MAXE ? nf : MAXE;
    int have_period = 0;
    if (edges_ok && nr >= 3) {
        x->v[M_PERIOD] = q8_ps((long long)(last_r - first_r) / (nr - 1), period_ns);
        x->valid |= 1u << M_PERIOD;
        have_period = 1;
    }
    if (edges_ok) {
        long long mh = 0, ml = 0;
        int nh = pair_mean(R, nrs, F, nfs, nr > MAXE || nf > MAXE, &mh);
        int nl = pair_mean(F, nfs, R, nrs, nr > MAXE || nf > MAXE, &ml);
        if (nh) { x->v[M_PWPOS] = q8_ps(mh, period_ns); x->valid |= 1u << M_PWPOS; }
        if (nl) { x->v[M_PWNEG] = q8_ps(ml, period_ns); x->valid |= 1u << M_PWNEG; }
        if (nh && nl && mh + ml > 0) { x->v[M_DUTY] = (mh * 1000 + (mh + ml) / 2) / (mh + ml); x->valid |= 1u << M_DUTY; }
        /* rise and fall time */
        for (int dir = 0; dir < 2; dir++) {
            const int *e = dir ? F : R, *o = dir ? R : F;
            int ne = dir ? nfs : nrs, no = dir ? nrs : nfs;
            long long sum = 0;
            int n = 0;
            for (int i = 0; i < ne && n < MAXEDGE; i++) {
                int j = (e[i] + 255) / 256, lo_b = 0, hi_b = NSAMP - 1;
                for (int k = 0; k < no; k++) {
                    int ok = (o[k] + 255) / 256;
                    if (o[k] <= e[i]) lo_b = ok;
                    else { hi_b = ok; break; }
                }
                if (j < 1 || j >= NSAMP) continue;
                int t = dir ? edge_time(s, j, 1, FULL16 - top16, FULL16 - base16, lo_b, hi_b)
                            : edge_time(s, j, 0, base16, top16, lo_b, hi_b);
                if (t > 0) { sum += t; n++; }
            }
            if (n) { x->v[dir ? M_FALL : M_RISE] = q8_ps(sum / n, period_ns); x->valid |= 1u << (dir ? M_FALL : M_RISE); }
        }
        int amp = top16 - base16;
        int up = (hi + 128) * 16 - top16, down = base16 - (lo + 128) * 16;
        int ov = up > down ? up : down;
        x->v[M_OVER] = ov > 0 ? (long long)ov * 1000 / amp : 0;
        x->valid |= 1u << M_OVER;
    }
    /* mean and rms (AC + DC) over whole periods, else the whole record */
    int a0 = 0, a1 = NSAMP;
    if (have_period) {
        int p0 = (first_r + 255) / 256, p1 = (last_r + 255) / 256;
        if (p1 - p0 >= 8) { a0 = p0; a1 = p1; }
    }
    long long sum = 0;
    unsigned long long sq = 0;
    for (int i = a0; i < a1; i++) { int v = s[i] - pos; sum += v; sq += (unsigned long long)((long long)v * v); }
    long long n = a1 - a0;
    x->v[M_MEAN] = (sum * uvc * 2 + (sum < 0 ? -n : n)) / (2 * n);
    x->v[M_RMS] = (long long)isqrt64(sq * 10000ULL / (unsigned long long)n) * uvc / 100;
    x->valid |= (1u << M_MEAN) | (1u << M_RMS);
}

/* the stable value m of channel c as the table of the link (0x77 op 2) shows it; meas_value_uv: voltages in uV (exact) */
int meas_value_uv(int c, int m, long long *vo, unsigned *flo, unsigned *sdo, unsigned *no)
{
    const struct mres *r = meas_get(c);
    unsigned flags = 0, nn = (unsigned)r->n, sd = 0;
    long long v = 0;
    if (m == M_FREQ) { flags = (r->f_ok ? 1u : 0) | (r->f_unst ? 2u : 0); v = (long long)r->f_mhz; sd = r->f_ppm; }
    else if (m == M_PKPK) { flags = 1u | (r->pp_unst ? 2u : 0); v = r->pp_uv; sd = r->pp_sd_uv; }
    else if (m == M_SHAPE) { flags = r->n ? 1u : 0; v = r->shape; sd = (unsigned)r->shape_pct; }
    else if (m >= M_PERIOD && m < NMEAS) {
        const struct xres *x = xmeas_get(c, m);
        flags = (x->ok ? 1u : 0) | (x->unst ? 2u : 0) | (x->unres ? 4u : 0); v = x->v; sd = x->sd; nn = (unsigned)x->n;
    }
    if (vo) *vo = v;
    if (flo) *flo = flags;
    if (sdo) *sdo = sd;
    if (no) *no = nn;
    return flags & 1;
}

/* the same with the voltages (PK-PK, MEAN, RMS, MIN, MAX: value and spread) in mV rounded to the nearest */
int meas_value(int c, int m, long long *vo, unsigned *flo, unsigned *sdo, unsigned *no)
{
    long long v;
    unsigned sd;
    int r = meas_value_uv(c, m, &v, flo, &sd, no);
    if (meas_is_volt(m)) { v = uv_to_mv(v); sd = (unsigned)uv_to_mv(sd); }
    if (vo) *vo = v;
    if (sdo) *sdo = sd;
    return r;
}

/* cursors */
static int c_on, c_sel, c_step = 1, c_t[2] = {-800, 800}, c_v[2] = {25, -25};
static unsigned c_gen = 1;

int cursor_on(void) { return c_on; }
int cursor_sel(void) { return c_sel; }
int cursor_step(void) { return c_step; }
int cursor_t(int k) { return c_t[k & 1]; }
int cursor_v(int k) { return c_v[k & 1]; }
unsigned cursor_gen(void) { return c_gen; }
void cursor_toggle(void) { auto_touch(); c_on = !c_on; c_gen++; }
void cursor_select_next(void) { c_sel = (c_sel + 1) & 3; c_gen++; }
void cursor_step_next(void) { c_step = (c_step + 1) % 3; }

void cursor_move(int dir)
{
    auto_touch();                                               /* a moved cursor is a hand on the display: AUTO is off */
    static const int tstep[3] = {1, 5, 40}, vstep[3] = {1, 2, 10};
    if (c_sel < 2) {
        int t = c_t[c_sel] + dir * tstep[c_step];
        c_t[c_sel] = t < CUR_TMIN ? CUR_TMIN : t > CUR_TMAX ? CUR_TMAX : t;
    } else {
        int v = c_v[c_sel - 2] + dir * vstep[c_step];
        c_v[c_sel - 2] = v < CUR_VMIN ? CUR_VMIN : v > CUR_VMAX ? CUR_VMAX : v;
    }
    c_gen++;
}

void cursor_reset(void)
{
    c_t[0] = -800; c_t[1] = 800; c_v[0] = 25; c_v[1] = -25; c_sel = 0; c_step = 1;
    c_gen++;
}

int cursor_set(int on, int sel, int t0, int t1, int v0, int v1)
{
    if (on > 1 || sel > 3) return 1;
    if ((t0 != 0x7FFF && (t0 < CUR_TMIN || t0 > CUR_TMAX)) || (t1 != 0x7FFF && (t1 < CUR_TMIN || t1 > CUR_TMAX))) return 1;
    if ((v0 != 0x7FFF && (v0 < CUR_VMIN || v0 > CUR_VMAX)) || (v1 != 0x7FFF && (v1 < CUR_VMIN || v1 > CUR_VMAX))) return 1;
    if (on >= 0) c_on = on;
    if (sel >= 0) c_sel = sel;
    if (t0 != 0x7FFF) c_t[0] = t0;
    if (t1 != 0x7FFF) c_t[1] = t1;
    if (v0 != 0x7FFF) c_v[0] = v0;
    if (v1 != 0x7FFF) c_v[1] = v1;
    c_gen++;
    return 0;
}

void cursor_values(struct cur_vals *o, unsigned period_ns)
{
    long long d = (long long)(c_t[1] - c_t[0]);
    o->t0_ns = (long long)c_t[0] * period_ns;
    o->t1_ns = (long long)c_t[1] * period_ns;
    o->dt_ns = (d < 0 ? -d : d) * period_ns;
    o->f_mhz = o->dt_ns ? 1000000000000ULL / (unsigned long long)o->dt_ns : 0;
    int dv = c_v[0] - c_v[1];
    long long uvc = vert_uv(0);                                  /* the voltage cursors read at the scale of CH1; levels relative to its zero-volt line */
    int pos = vert_pos(0);
    o->dv_uv = (long long)(dv < 0 ? -dv : dv) * uvc;
    o->v0_uv = (long long)(c_v[0] - pos) * uvc;
    o->v1_uv = (long long)(c_v[1] - pos) * uvc;
    o->dv_mv = (int)uv_to_mv(o->dv_uv); o->v0_mv = (int)uv_to_mv(o->v0_uv); o->v1_mv = (int)uv_to_mv(o->v1_uv);
}

void cursor_text(char *out, int k)
{
    char *p = out;
    if (k < 2) {
        long long ns = (long long)c_t[k & 1] * sample_period_ns(hist_disp_tb());
        *p++ = ns < 0 ? '-' : '+';
        p = put_time_ns(p, (unsigned long long)(ns < 0 ? -ns : ns));
    } else {
        p = meas_put_signed_uv(p, (long long)(c_v[k & 1] - vert_pos(0)) * vert_uv(0), vert_uv(0));
    }
    *p = 0;
}

/* measurement log */
#define LOG_LINE_MAX 160
static char lbuf[3072];
static int lpend, log_on, lcfg_done;
static unsigned lrows, lflushes, lrot, ldropped, next_ms, last_flush_ms;
static unsigned linterval = 1000, lflush = 10000, lmax = 1048576;
static long fsize = -1, osize;
static int dir_done;

static const char log_header[] = "t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv\n";

static void log_cfg(void)
{
    if (lcfg_done) return;
    lcfg_done = 1;
    const char *e;
    if ((e = os_getenv("OTD_LOG_INTERVAL_MS")) && parse_uint(e) >= 20) linterval = parse_uint(e);
    if ((e = os_getenv("OTD_LOG_FLUSH_MS")) && parse_uint(e) >= 20) lflush = parse_uint(e);
    if ((e = os_getenv("OTD_LOG_MAX")) && parse_uint(e) >= 256) lmax = parse_uint(e);
}

static void log_sizes(void)
{
    if (fsize >= 0) return;
    long a = os_file_size(os_data_path(0)), b = os_file_size(os_data_path(1));
    fsize = a < 0 ? 0 : a;
    osize = b < 0 ? 0 : b;
}

int log_running(void) { return log_on; }

void log_set_running_saved(int on)
{
    log_cfg();
    if (on && !log_on) { log_on = 1; next_ms = last_flush_ms = os_now_ms(); }
}

void log_start(void)
{
    log_cfg();
    if (log_on) return;
    log_on = 1;
    next_ms = last_flush_ms = os_now_ms();
    settings_save();
    log_sizes();
    if (fsize == 0 && !lpend) {
        if (!dir_done) { os_mkdir(os_data_path(2)); dir_done = 1; }
        long fd = os_open(os_data_path(0), OS_WR_APPEND, 0644);
        if (fd >= 0) { os_write(fd, log_header, (long)sizeof log_header - 1); os_close(fd); fsize = (long)sizeof log_header - 1; }
    }
}

/* Writes the pending rows. Failures (directory missing, disk full, file not writable) never lose rows silently and never grow the file past the limit:
 *  - open fails: the rows stay in RAM and are tried again at the next flush, the directory is created again (it may have been removed);
 *  - a short write (disk full): the part that was written is taken off the buffer, the rest is tried again; the size is read from the file again;
 *  - rotation fails (rename): the current file is dropped, so the log cannot grow without limit. */
void log_flush(void)
{
    if (!lpend) return;
    log_cfg();
    log_sizes();
    if (!dir_done) { os_mkdir(os_data_path(2)); dir_done = 1; }
    unsigned hdr = fsize == 0 ? (unsigned)sizeof log_header - 1 : 0;
    if (fsize > 0 && (unsigned long)fsize + (unsigned)lpend > lmax) {          /* rotate: the current file becomes measure.1.csv, an older one is dropped */
        os_unlink(os_data_path(1));
        if (os_rename(os_data_path(0), os_data_path(1)) == 0) { osize = fsize; fsize = 0; lrot++; hdr = (unsigned)sizeof log_header - 1; }
        else { os_unlink(os_data_path(0)); fsize = 0; osize = 0; hdr = (unsigned)sizeof log_header - 1; }
    }
    long fd = os_open(os_data_path(0), OS_WR_APPEND, 0644);
    if (fd < 0) { dir_done = 0; fsize = -1; return; }
    long w = hdr ? os_write(fd, log_header, (long)hdr) : 0;
    if (hdr && w != (long)hdr) { os_close(fd); fsize = -1; return; }
    w = os_write(fd, lbuf, lpend);
    os_close(fd);
    if (w == lpend) { fsize += (long)hdr + lpend; lpend = 0; lflushes++; return; }
    fsize = -1;
    if (w > 0) {
        for (long i = w; i < lpend; i++) lbuf[i - w] = lbuf[i];
        lpend -= (int)w;
    }
}

void log_stop(void)
{
    if (!log_on) return;
    log_flush();
    log_on = 0;
    settings_save();
}

void log_clear(void)
{
    log_cfg();
    lpend = 0; lrows = 0; lrot = 0; ldropped = 0;
    os_unlink(os_data_path(0));
    os_unlink(os_data_path(1));
    fsize = 0; osize = 0;
}

static char *put_row(char *p, unsigned t)
{
    p = put_uint(p, t);
    for (int c = 0; c < 2; c++) {
        const struct mres *r = meas_get(c);
        const struct xres *rm = xmeas_get(c, M_RMS), *mn = xmeas_get(c, M_MEAN);
        *p++ = ','; p = put_ull(p, r->f_ok ? r->f_mhz : 0);
        *p++ = ','; p = put_uint(p, (unsigned)uv_to_mv(r->pp_uv));
        *p++ = ','; p = put_ll(p, rm->ok ? uv_to_mv(rm->v) : 0);
        *p++ = ','; p = put_ll(p, mn->ok ? uv_to_mv(mn->v) : 0);
    }
    *p++ = '\n';
    return p;
}

void log_poll(void)
{
    if (!log_on) return;
    unsigned now = os_now_ms();
    if ((int)(now - next_ms) >= 0) {
        next_ms += linterval;
        if ((int)(now - next_ms) >= 0) next_ms = now + linterval;
        if (rec.valid) {
            if (lpend + LOG_LINE_MAX > (int)sizeof lbuf) ldropped++;
            else { lpend = (int)(put_row(lbuf + lpend, now) - lbuf); lrows++; }
        }
    }
    if ((unsigned)(now - last_flush_ms) >= lflush) { last_flush_ms = now; log_flush(); }
}

void log_info_get(struct log_info *o)
{
    log_cfg();
    log_sizes();
    o->running = log_on;
    o->interval_ms = linterval; o->flush_ms = lflush; o->max_bytes = lmax;
    o->size = (unsigned)fsize + (unsigned)lpend; o->old_size = (unsigned)osize;
    o->rows = lrows; o->flushes = lflushes; o->rotations = lrot; o->pending = (unsigned)lpend; o->dropped = ldropped;
    o->now_ms = os_now_ms();
}

long log_read(int which, unsigned off, unsigned char *buf, long n, unsigned *total)
{
    log_sizes();
    long file = which ? osize : fsize, tot = file + (which ? 0 : lpend);
    *total = (unsigned)tot;
    if (off >= (unsigned)tot) return 0;
    if (n > tot - (long)off) n = tot - (long)off;
    long got = 0;
    if ((long)off < file) {
        long k = file - (long)off < n ? file - (long)off : n;
        long r = os_read_at(os_data_path(which ? 1 : 0), off, buf, k);
        if (r < 0) return -1;
        got = r;
        if (got < k) return got;
    }
    if (!which && got < n) {
        long from = (long)off + got - file;
        for (long i = got; i < n; i++) buf[i] = (unsigned char)lbuf[from + (i - got)];
        got = n;
    }
    return got;
}

/* busdec.c: decoders of the bus view (docs/bus_view.md). A record of int8 samples and the recognition card (detect.c) go in,
 * events with bit cells come out. Independent of the recognition internals: the card gives the bus, the source and the rate,
 * everything else (idle level, SDA / SCL, SPI clock line, frame format ...) is derived here from the samples.
 * Integer arithmetic only, no libc, static memory. Times: Q4 samples while decoding (t16 = 16 x sample), samples in the events. */
#include "busview.h"

#define N DET_N
#define NQ4 (N * 16)
#define MAXE 2048
#define SM(t) (((t) + 8) >> 4)
#define INF 0x7FFFFFFF

typedef long long i64;

/* digital wave */
struct bw { int n, init, lo, hi, ok; int t[MAXE]; };          /* edge k: time t[k] (Q4), level after it = init ^ ((k + 1) & 1) */
static struct bw W[3];
static signed char dbuf[N];

static unsigned short hist[256];

static void bw_build(struct bw *w, const signed char *x)
{
    for (int i = 0; i < 256; i++) hist[i] = 0;
    for (int i = 0; i < N; i++) hist[x[i] + 128]++;
    int acc = 0, lo = -128, hi = 127;
    for (int b = 0; b < 256; b++) { acc += hist[b]; if (acc >= N / 50) { lo = b - 128; break; } }
    acc = 0;
    for (int b = 255; b >= 0; b--) { acc += hist[b]; if (acc >= N / 50) { hi = b - 128; break; } }
    w->lo = lo; w->hi = hi; w->n = 0; w->init = 0; w->ok = hi - lo >= 10;
    if (!w->ok) return;
    int mid2 = lo + hi, d = (hi - lo) / 3;                    /* Schmitt trigger works on 2 x the sample value */
    int st = 2 * x[0] > mid2;
    w->init = st;
    for (int i = 1; i < N; i++) {
        int v2 = 2 * x[i];
        if (st ? v2 > mid2 - d : v2 < mid2 + d) continue;
        int j = i - 1, t16;
        if (!st) {                                            /* rising: last sample at or below the middle, then interpolate */
            while (j > 0 && 2 * x[j] > mid2) j--;
            int a = 2 * x[j], b = 2 * x[j + 1];
            t16 = j * 16 + (b > a ? 16 * (mid2 - a) / (b - a) : 0);
        } else {
            while (j > 0 && 2 * x[j] < mid2) j--;
            int a = 2 * x[j], b = 2 * x[j + 1];
            t16 = j * 16 + (a > b ? 16 * (a - mid2) / (a - b) : 0);
        }
        if (w->n && t16 <= w->t[w->n - 1]) t16 = w->t[w->n - 1] + 1;
        if (w->n >= MAXE) break;
        w->t[w->n++] = t16;
        st = !st;
    }
}

static int bw_next(const struct bw *w, int t16)               /* index of the first edge later than t16 */
{
    int a = 0, b = w->n;
    while (a < b) { int c = (a + b) >> 1; if (w->t[c] <= t16) a = c + 1; else b = c; }
    return a;
}
static int bw_walk(const struct bw *w, int k, int t16) { while (k < w->n && w->t[k] <= t16) k++; return k; }   /* advance k to the first edge later than t16 */
static int bw_lvl(const struct bw *w, int t16) { return w->init ^ (bw_next(w, t16) & 1); }
static int bw_after(const struct bw *w, int k) { return w->init ^ ((k + 1) & 1); }

static int idle_level(const struct bw *w)                     /* the longer-lasting level */
{
    i64 dur[2] = {0, 0};
    int lv = w->init, prev = 0;
    for (int k = 0; k < w->n; k++) { dur[lv] += w->t[k] - prev; prev = w->t[k]; lv ^= 1; }
    dur[lv] += NQ4 - prev;
    return dur[1] >= dur[0];
}

void bvd_diff(const signed char *a, const signed char *b, signed char *out)
{
    for (int i = 0; i < N; i++) { int d = (a[i] - b[i]) / 2; out[i] = (signed char)(d > 127 ? 127 : d < -128 ? -128 : d); }
}

/* model helpers */
static int msg_new(struct bv_model *m)
{
    if (m->n_msg >= BV_MAXMSG) { m->trunc = 1; return m->n_msg - 1 < 0 ? 0 : m->n_msg - 1; }
    struct bv_msg *g = &m->msg[m->n_msg];
    g->s = INF; g->e = 0; g->first = m->n_ev; g->n = 0;
    return m->n_msg++;
}

static struct bv_ev *ev_new(struct bv_model *m, int kind, int s, int e, unsigned v, int flags, int lane, int msg, int idx)
{
    if (m->n_ev >= BV_MAXEV) { m->trunc = 1; return 0; }
    struct bv_ev *x = &m->ev[m->n_ev++];
    x->s = s; x->e = e > s ? e : s + 1; x->v = v; x->kind = (unsigned char)kind; x->flags = (unsigned char)flags; x->lane = (unsigned char)lane;
    x->msg = (unsigned short)msg; x->idx = (unsigned short)idx; x->b0 = (unsigned short)m->n_bit; x->nb = 0;
    if (flags & (FL_ERR | FL_PAR | FL_FRM)) m->nerr++;
    if (msg >= 0 && msg < m->n_msg) {
        struct bv_msg *g = &m->msg[msg];
        if (x->s < g->s) g->s = x->s;
        if (x->e > g->e) g->e = x->e;
        g->n++;
    }
    return x;
}

static void bit_new(struct bv_model *m, struct bv_ev *x, int s, int e, int c0, int v, int kind, int idx)
{
    if (!x) return;
    if (m->n_bit >= BV_MAXBIT || x->nb == 255) { m->trunc = 1; return; }
    struct bv_bit *b = &m->bit[m->n_bit++];
    b->s = s; b->e = e > s ? e : s + 1; b->c0 = c0; b->v = (unsigned char)v; b->kind = (unsigned char)kind; b->idx = (unsigned char)idx; b->fl = 0;
    x->nb++;
}

static void lane_set(struct bv_model *m, int lane, int ch, const struct bw *w)
{
    m->lane_ch[lane] = ch; m->lane_lo[lane] = w->lo; m->lane_hi[lane] = w->hi;
    if (lane + 1 > m->lanes) m->lanes = lane + 1;
}

/* UART */
static int uart_frame(const struct bw *w, int T16, int nb, int par, int stop, int idl, int ts, int *byte)
{
    int fl = 0, v = 0, ones = 0, idx = 1 + nb;
    int k = bw_next(w, ts);                                     /* sampling instants only grow: walk on instead of searching per bit */
#define LVL(t) (w->init ^ ((k = bw_walk(w, k, (t))) & 1))
    if (LVL(ts + T16 / 2) == idl) fl |= FL_FRM;
    for (int i = 0; i < nb; i++) { int b = LVL(ts + (2 * (1 + i) + 1) * T16 / 2) == idl; v |= b << i; ones += b; }
    if (par) {
        ones += LVL(ts + (2 * idx + 1) * T16 / 2) == idl;
        if (par == 1 ? (ones & 1) : !(ones & 1)) fl |= FL_PAR;
        idx++;
    }
    for (int j = 0; j < stop; j++) if (LVL(ts + (2 * (idx + j) + 1) * T16 / 2) != idl) fl |= FL_FRM;
#undef LVL
    *byte = v;
    return fl;
}

static void uart_bits(struct bv_model *m, struct bv_ev *x, int ts, int T16, int nb, int par, int stop, int idl, int byte, int fl, const struct bw *w)
{
    int total = 1 + nb + (par ? 1 : 0) + stop;
    for (int i = 0; i < total; i++) {
        int s = SM(ts + i * T16), e = SM(ts + (i + 1) * T16), c = ts + (2 * i + 1) * T16 / 2;
        int kind, idx = 0, v;
        if (i == 0) { kind = BB_START; v = 0; }
        else if (i <= nb) { kind = BB_DATA; idx = i - 1; v = (byte >> idx) & 1; }
        else if (par && i == nb + 1) { kind = BB_PAR; v = bw_lvl(w, c) == idl; }
        else { kind = BB_STOP; v = bw_lvl(w, c) == idl; idx = i - nb - (par ? 2 : 1); }
        bit_new(m, x, s, e, SM(c), v, kind, idx);
    }
    (void)fl;
}

static int uart_maxfr;                                         /* 0: whole record; else format / phase scans stop after this many frames */
/* scan the record for frames; commit = 0 only counts. Returns the number of good frames, *bad = frames with an error */
static int uart_scan(struct bv_model *m, const struct bw *w, int T16, int nb, int par, int stop, int idl, int commit, int lane, int *bad, int bit_limit, int kfirst)
{
    int good = 0, nbad = 0, nfr = 0, total = 1 + nb + (par ? 1 : 0) + stop, t_free = 0, msg = commit ? msg_new(m) : 0;
    for (int k = kfirst; k < w->n; k++) {
        int t = w->t[k];
        if (t < t_free || bw_after(w, k) == idl) continue;
        if (k > 0 && t - w->t[k - 1] < T16 / 2) continue;
        if (t + total * T16 > NQ4 + T16 / 2) break;
        int byte, fl = uart_frame(w, T16, nb, par, stop, idl, t, &byte);
        t_free = t + total * T16 - T16 / 2;
        if (k == kfirst && kfirst == 0 && fl) continue;       /* the record starts inside a frame */
        nfr++;
        if (fl) nbad++; else good++;
        if (!commit && uart_maxfr && nfr >= uart_maxfr) break;
        if (commit) {
            struct bv_ev *x = ev_new(m, EK_BYTE, SM(t), SM(t + total * T16), (unsigned)byte, fl, lane, msg, nfr - 1);
            if (x && nfr <= bit_limit) uart_bits(m, x, t, T16, nb, par, stop, idl, byte, fl, w);
        }
    }
    *bad = nbad;
    return good;
}

static const struct { unsigned char nb, par, stop; } ufmts[7] = {{8, 0, 1}, {8, 1, 1}, {8, 2, 1}, {7, 1, 1}, {7, 2, 1}, {8, 0, 2}, {7, 0, 1}};

static int parse_fmt(const char *t, int *nb, int *par, int *stop)
{
    for (int i = 0; t[i] && t[i + 1] && t[i + 2]; i++)
        if (t[i] >= '5' && t[i] <= '9' && (t[i + 1] == 'N' || t[i + 1] == 'E' || t[i + 1] == 'O') && (t[i + 2] == '1' || t[i + 2] == '2') && (i == 0 || t[i - 1] == ' ')) {
            *nb = t[i] - '0'; *par = t[i + 1] == 'N' ? 0 : t[i + 1] == 'E' ? 1 : 2; *stop = t[i + 2] - '0';
            return 1;
        }
    return 0;
}

static int dec_uart(struct bv_model *m, const struct bw *w, int ch, int T16, const char *title)
{
    int nb = 8, par = 0, stop = 1, best_sc = -1000, best_idl = 1, bf = 0, bad, hint = -1;
    int cand[8][3], nc = 7;
    for (int i = 0; i < 7; i++) { cand[i][0] = ufmts[i].nb; cand[i][1] = ufmts[i].par; cand[i][2] = ufmts[i].stop; }
    if (parse_fmt(title, &nb, &par, &stop)) {                 /* the card's format is only a tie-breaker, the samples decide (7E1 also reads as a clean 8N1) */
        for (int i = 0; i < 7; i++) if (cand[i][0] == nb && cand[i][1] == par && cand[i][2] == stop) hint = i;
        if (hint < 0) { cand[7][0] = nb; cand[7][1] = par; cand[7][2] = stop; nc = 8; hint = 7; }
    }
    uart_maxfr = 24;
    for (int c = 0; c < nc; c++)
        for (int idl = 0; idl < 2; idl++) {
            int g = uart_scan(m, w, T16, cand[c][0], cand[c][1], cand[c][2], idl, 0, 0, &bad, 0, 0);
            int sc = g * 4 - bad * 3 + (c == hint ? 2 : 0) + (idl ? 12 : 0) + (cand[c][1] && !bad && g >= 3 ? 5 : 0);
            if (sc > best_sc) { best_sc = sc; best_idl = idl; bf = c; }
        }
    nb = cand[bf][0]; par = cand[bf][1]; stop = cand[bf][2];
    /* phase of the first character: a record starting inside a back-to-back stream has no idle line to sync on; the edges of the first
     * character time are tried as the start bit and the one giving the cleanest stream wins (earliest on a tie) */
    uart_maxfr = 40;
    int total = 1 + nb + (par ? 1 : 0) + stop, kbest = 0, tfirst = -1, bsc = -1000000;
    for (int k = 0, nk = 0; k < w->n && nk < 8; k++) {
        if (bw_after(w, k) == best_idl) continue;
        if (tfirst < 0) tfirst = w->t[k];
        if (w->t[k] - tfirst > total * T16) break;
        if (k > 0 && w->t[k] - w->t[k - 1] < T16 / 2) continue;
        nk++;
        int g = uart_scan(m, w, T16, nb, par, stop, best_idl, 0, 0, &bad, 0, k), sc = g * 4 - bad * 3;
        if (sc > bsc) { bsc = sc; kbest = k; }
    }
    uart_maxfr = 0;
    int good = uart_scan(m, w, T16, nb, par, stop, best_idl, 1, 0, &bad, 120, kbest);
    m->nbits = nb; m->par = par; m->stop = stop; m->idle_hi = best_idl;
    lane_set(m, 0, ch, w);
    m->ok = good >= 1 && good >= bad;
    return m->n_ev;
}

/* DMX */
/* chain of valid DMX slots (start bit, 8 data bits, 2 stop bits, next start bit right behind) from edge k0 to before tend (Q4): starts
 * in st[], count returned. Used for slots before the first break and for records without a break. */
static int dmx_chain(const struct bw *w, int T16, int idl, int k0, int tend, int *st, int nmax)
{
    int n = 0, ts = w->t[k0], kk = k0, byte;
    for (;;) {
        if (n >= nmax || ts + 11 * T16 > tend + T16 / 2) break;
        if (uart_frame(w, T16, 8, 0, 2, idl, ts, &byte)) break;
        st[n++] = ts;
        int tn = ts + 11 * T16, j = kk + 1;
        while (j < w->n && (w->t[j] < tn - T16 / 2 || bw_after(w, j) == idl)) j++;
        if (j >= w->n || w->t[j] > tn + 4 * T16) break;
        ts = w->t[j]; kk = j;
    }
    return n;
}

static void dmx_head(struct bv_model *m, const struct bw *w, int T16, int idl, int tend, int has_break)
{
    static int st[520];
    int best = 0, bk = -1, tskip = -1;
    for (int k = 0; k + 1 < w->n; k++) {
        if (w->t[k] >= tend) break;
        if (bw_after(w, k) == idl || w->t[k] < tskip) continue;
        int n = dmx_chain(w, T16, idl, k, tend, st, 520);
        if (!n) continue;
        tskip = st[n - 1] + 11 * T16 - T16 / 2;                    /* a chain starting inside this one cannot be longer */
        int last_end = st[n - 1] + 11 * T16, ok = 1;
        if (has_break) {                                           /* frame ends in this chain: no activity between its last slot and the break */
            int j = k; while (j < w->n && (w->t[j] < last_end - T16 / 2 || bw_after(w, j) == idl)) j++;
            ok = j >= w->n || w->t[j] >= tend;
        }
        if (ok && n > best) { best = n; bk = k; }
        if (best && has_break) break;                              /* first chain reaching the break wins */
    }
    if (bk < 0 || (!has_break && best < 8)) return;
    best = dmx_chain(w, T16, idl, bk, tend, st, 520);
    int msg = msg_new(m);
    for (int i = 0; i < best; i++) {
        int byte, fl = uart_frame(w, T16, 8, 0, 2, idl, st[i], &byte);
        struct bv_ev *x = ev_new(m, EK_DMX_SLOT, SM(st[i]), SM(st[i] + 11 * T16), (unsigned)byte, fl | FL_PART, 0, msg, DMX_FLOAT);
        if (x && i < 40) uart_bits(m, x, st[i], T16, 8, 0, 2, idl, byte, fl, w);
    }
    if (has_break) m->dmx_tail_n = best; else m->dmx_float_n = best;
}

/* longest chain of valid slots for a line polarity (mostly-zero DMX data is low most of the time, so the longer level is not the idle level) */
static int dmx_score(const struct bw *w, int T16, int idl)
{
    static int st[520];
    int best = 0, tskip = -1;
    for (int k = 0; k + 1 < w->n; k++) {
        if (bw_after(w, k) == idl || w->t[k] < tskip) continue;
        int n = dmx_chain(w, T16, idl, k, NQ4, st, 520);
        if (n > best) best = n;
        if (n) tskip = st[n - 1] + 11 * T16 - T16 / 2;
    }
    return best;
}

static int dec_dmx(struct bv_model *m, const struct bw *w, int ch, int T16)
{
    int idl = idle_level(w), total = 11, pns = m->period_ns, msg = -1, nslot_rec = 0;
    { int s1 = dmx_score(w, T16, 1), s0 = dmx_score(w, T16, 0); if (s1 != s0 && (s1 > s0 ? s1 : s0) >= 4) idl = s1 > s0; }
    lane_set(m, 0, ch, w);
    m->idle_hi = idl; m->nbits = 8; m->par = 0; m->stop = 2;
    m->dmx_tail_n = m->dmx_float_n = 0; m->dmx_frame_n = 0;
    int kb = -1;                                                      /* first break */
    for (int k = 0; k + 1 < w->n; k++) if (bw_after(w, k) != idl && (i64)(w->t[k + 1] - w->t[k]) * pns / 16 / 1000 >= 60) { kb = k; break; }
    dmx_head(m, w, T16, idl, kb >= 0 ? w->t[kb] : NQ4, kb >= 0);
    int float_n = m->dmx_float_n;
    for (int k = 0; k + 1 < w->n; k++) {
        if (bw_after(w, k) == idl) continue;
        i64 dur_us = (i64)(w->t[k + 1] - w->t[k]) * pns / 16 / 1000;
        if (dur_us < 60) continue;
        int tb0 = w->t[k], tb1 = w->t[k + 1], done = 0, cnt = 0;
        m->dmx_break_us = (int)dur_us;
        msg = msg_new(m);
        ev_new(m, EK_DMX_BREAK, SM(tb0), SM(tb1), (unsigned)dur_us, 0, 0, msg, 0);
        int j = 0, t_free = tb1, kk = k + 2;
        for (;; j++) {
            while (kk < w->n && (w->t[kk] < t_free || bw_after(w, kk) == idl)) kk++;
            if (kk >= w->n) { done = NQ4 - t_free > 8 * T16 * 2; break; }
            int ts = w->t[kk];
            if (j == 0) m->dmx_mab_us = (int)((i64)(ts - tb1) * pns / 16 / 1000);
            else if (ts - t_free > 4 * T16 * 2) { done = 1; break; }   /* a gap: the frame ends */
            if (kk + 1 < w->n && (i64)(w->t[kk + 1] - w->t[kk]) * pns / 16 / 1000 >= 60) { done = 1; break; }     /* the next break */
            if (ts + total * T16 > NQ4 + T16 / 2) break;
            int byte, fl = uart_frame(w, T16, 8, 0, 2, idl, ts, &byte);
            struct bv_ev *x = ev_new(m, EK_DMX_SLOT, SM(ts), SM(ts + total * T16), (unsigned)byte, fl, 0, msg, j);
            if (x && j < 40) uart_bits(m, x, ts, T16, 8, 0, 2, idl, byte, fl, w);
            if (!fl && j <= 512) { m->dmx[j] = (unsigned char)byte; if (!m->dmx_have[j]) m->dmx_have_n++; m->dmx_have[j] = 1; }
            if (j > 512) break;
            t_free = ts + total * T16 - T16 / 2;
            nslot_rec++; cnt++;
            kk++;
        }
        if (done && cnt > 1) m->dmx_frame_n = cnt - 1;                 /* start code is not a slot */
        k = kk > k ? kk - 1 : k;
        if (nslot_rec) m->dmx_n = nslot_rec;
    }
    m->ok = nslot_rec >= 1 || float_n >= 8 || m->dmx_tail_n >= 1;
    return m->n_ev;
}

/* I2C */
static int i2c_scan(struct bv_model *m, const struct bw *wd, const struct bw *wc, int commit, int *score)
{
    int kd = 0, kc = 0, sda = wd->init, scl = wc->init, infr = 0, msg = -1, nb = 0, bs = 0, first = 1, have_rise = 0, rise_t = 0, rise_v = 0, last_rise = 0;
    int nbytes = 0, nack = 0, nst = 0;
    struct { int s, e, c0, v; } cb[9];
    for (;;) {
        int td = kd < wd->n ? wd->t[kd] : INF, tc = kc < wc->n ? wc->t[kc] : INF;
        if (td == INF && tc == INF) break;
        int isd = td <= tc, t = isd ? td : tc, fin = 0;
        if (isd) {
            kd++; sda ^= 1;
            if (scl) {
                if (!sda) {                                   /* START / repeated START */
                    if (commit) {
                        if (!infr) msg = msg_new(m);
                        ev_new(m, infr ? EK_RSTART : EK_START, SM(t), SM(t) + 1, 0, 0, 1, msg < 0 ? 0 : msg, 0);
                    }
                    infr = 1; nb = 0; first = 1; bs = t; have_rise = 0; nst++;
                } else if (infr) {                            /* STOP */
                    if (commit) ev_new(m, EK_STOP, SM(have_rise ? rise_t : last_rise), SM(t) + 1, 0, 0, 1, msg < 0 ? 0 : msg, 0);
                    infr = 0; have_rise = 0;
                }
            }
        } else {
            kc++; scl ^= 1;
            if (scl) { if (infr) { have_rise = 1; rise_t = t; rise_v = sda; } last_rise = t; }
            else if (infr && have_rise) {
                cb[nb].s = bs; cb[nb].e = t; cb[nb].c0 = rise_t; cb[nb].v = rise_v; nb++; bs = t; have_rise = 0;
                if (nb == 9) fin = 1;
            }
        }
        if (fin) {
            int val = 0;
            for (int i = 0; i < 8; i++) val |= cb[i].v << (7 - i);
            int ack = cb[8].v, fl = ack ? FL_NACK : 0;
            nbytes++;
            if (first && !ack) nack++;
            if (commit) {
                struct bv_ev *x;
                if (first) x = ev_new(m, EK_ADDR, SM(cb[0].s), SM(cb[8].e), (unsigned)(val >> 1), fl | ((val & 1) ? FL_READ : 0), 1, msg < 0 ? 0 : msg, 0);
                else x = ev_new(m, EK_DATA, SM(cb[0].s), SM(cb[8].e), (unsigned)val, fl, 1, msg < 0 ? 0 : msg, 0);
                for (int i = 0; i < 9; i++) {
                    int kind = i == 8 ? BB_ACK : first ? (i == 7 ? BB_RW : BB_ADDR) : BB_DATA;
                    bit_new(m, x, SM(cb[i].s), SM(cb[i].e), SM(cb[i].c0), cb[i].v, kind, i == 8 ? 0 : 7 - i);
                }
                if (x && msg >= 0) x->idx = (unsigned short)(m->msg[msg].n - 1);
            }
            first = 0; nb = 0;
        }
    }
    *score = nbytes * 2 + nack * 6 + (nst ? 2 : 0) + ((wc->n > 4) ? 1 : 0);
    return nbytes;
}

static int dec_i2c(struct bv_model *m, const struct bw *wa, const struct bw *wb, int cha, int chb)
{
    int s0, s1;
    int sa = (i2c_scan(m, wa, wb, 0, &s0), s0);               /* SDA = a, SCL = b */
    int sb = (i2c_scan(m, wb, wa, 0, &s1), s1);               /* SDA = b, SCL = a */
    int swap = sb > sa;
    const struct bw *wd = swap ? wb : wa, *wc = swap ? wa : wb;
    int ok_bytes, sc;
    ok_bytes = i2c_scan(m, wd, wc, 1, &sc);
    m->i2c_swap = swap;
    lane_set(m, 0, swap ? cha : chb, wc);                     /* lane 0: SCL, lane 1: SDA */
    lane_set(m, 1, swap ? chb : cha, wd);
    m->idle_hi = 1;
    m->ok = ok_bytes >= 1 && m->nerr == 0;
    return m->n_ev;
}

/* SPI */
static int spi_scan(struct bv_model *m, const struct bw *wc, const struct bw *wd, int mode, int P16, int lsb, int commit, int *score)
{
    int cpol = mode >> 1, cpha = mode & 1, samp_lvl = cpol == cpha, nbytes = 0, burst_bits = 0, nb = 0, val = 0, msg = -1, last_t = 0, nreg = 0;
    struct { int s, e, c0, v; } cb[8];
    for (int k = 0; k < wc->n; k++) {
        if (bw_after(wc, k) != samp_lvl) continue;
        int t = wc->t[k];
        if (burst_bits == 0 || t - last_t > P16 * 16 / 10) {      /* gap: new burst (chip select released) */
            msg = -1;
            burst_bits = 0; nb = 0; val = 0;
        } else if (t - last_t > P16 * 7 / 10 && t - last_t < P16 * 13 / 10) nreg++;
        last_t = t;
        int v = bw_lvl(wd, t - P16 / 10);
        cb[nb].s = t - P16 / 2; cb[nb].e = t + P16 / 2; cb[nb].c0 = t; cb[nb].v = v; nb++; burst_bits++;
        if (lsb) val |= v << (nb - 1); else val = (val << 1) | v;
        if (nb == 8) {
            nbytes++;
            if (commit) {
                if (msg < 0) msg = msg_new(m);
                struct bv_ev *x = ev_new(m, EK_SPI, SM(cb[0].s), SM(cb[7].e), (unsigned)val, 0, 1, msg < 0 ? 0 : msg, 0);
                for (int i = 0; i < 8; i++) bit_new(m, x, SM(cb[i].s), SM(cb[i].e), SM(cb[i].c0), cb[i].v, BB_DATA, lsb ? i : 7 - i);
                if (x && msg >= 0) x->idx = (unsigned short)(m->msg[msg].n - 1);
            }
            nb = 0; val = 0;
        }
    }
    *score = nbytes * 4 + nreg;
    return nbytes;
}

static int dec_spi(struct bv_model *m, const struct bw *wa, const struct bw *wb, int cha, int chb, const struct det_card *c, const struct bv_opts *o)
{
    int mode = c->id >= 0 && c->id <= 3 ? c->id : 0, pns = m->period_ns;
    i64 P = c->rate ? (i64)16000000000LL / ((i64)c->rate * pns) : 0;
    if (P < 24) return 0;                                      /* no rate (or < 1.5 samples per clock): nothing to decode */
    int P16 = (int)P, lsb = o ? o->spi_lsb : 0, s0, s1;
    int a = spi_scan(m, wa, wb, mode, P16, lsb, 0, &s0), b = spi_scan(m, wb, wa, mode, P16, lsb, 0, &s1);
    int swap = s1 > s0;
    const struct bw *wc = swap ? wb : wa, *wd = swap ? wa : wb;
    (void)a; (void)b;
    int nbytes = spi_scan(m, wc, wd, mode, P16, lsb, 1, &s0);
    m->spi_mode = mode; m->idle_hi = mode >> 1;
    lane_set(m, 0, swap ? chb : cha, wc);                     /* lane 0: clock, lane 1: data */
    lane_set(m, 1, swap ? cha : chb, wd);
    m->ok = nbytes >= 1;
    return m->n_ev;
}

/* CAN */
struct rbit { int s, e, c0; unsigned char v, stuff; short d; };
#define CMAXR 760
static struct rbit RB[CMAXR];
static unsigned char DB[CMAXR];
static short DM[CMAXR + 1];
struct cfr { int ext, rtr, dlc, hdr, total, nd, nraw, nmain, ntail, id, crc, crc_ok, ack, status, t_end;
             int fd, brs, esi, nbytes, dend, crc_r0, sc_ok, crclen; };

static int crc15(const unsigned char *bits, int n)
{
    int crc = 0;
    for (int i = 0; i < n; i++) { int cb = ((crc >> 14) & 1) ^ bits[i]; crc = (crc << 1) & 0x7FFF; if (cb) crc ^= 0x4599; }
    return crc;
}

static int can_bit(const struct bw *w, int rec, int T16, int *tb, struct rbit *r, int *fail)
{
    int samp = *tb + T16 * 7 / 10;
    if (samp >= NQ4) { *fail = 1; return 0; }
    int v = bw_lvl(w, samp) == rec, ne = bw_next(w, samp), tn = *tb + T16;
    if (ne < w->n && w->t[ne] < *tb + T16 * 14 / 10) tn = w->t[ne];
    r->s = *tb; r->e = tn; r->c0 = samp; r->v = (unsigned char)v; r->stuff = 0; r->d = -1;
    *tb = tn;
    return v;
}

static void can_read(const struct bw *w, int rec, int T16, int tsof, struct cfr *f)
{
    int tb = tsof, runv = -1, runlen = 0, nd = 0, rn = 0, fail = 0, total = -1;
    f->fd = f->brs = f->esi = f->nbytes = f->dend = f->crc_r0 = f->sc_ok = f->crclen = 0;
    f->ext = f->rtr = f->dlc = f->hdr = 0; f->total = -1; f->status = 0; f->ack = 0; f->crc_ok = 0; f->ntail = 0; f->id = 0; f->crc = 0;
    for (;;) {
        if (rn >= CMAXR - 12) { f->status = 3; break; }
        struct rbit *r = &RB[rn];
        int v = can_bit(w, rec, T16, &tb, r, &fail);
        if (fail) { f->status = 1; break; }
        int stuff = runlen == 5;
        if (stuff) {
            if (v == runv) { r->stuff = 1; rn++; f->status = 2; break; }
            runv = v; runlen = 1; r->stuff = 1;
        } else {
            DB[nd] = (unsigned char)v; DM[nd] = (short)rn; r->d = (short)nd; nd++;
            if (v == runv) runlen++; else { runv = v; runlen = 1; }
        }
        rn++;
        if (!stuff) {
            if (nd == 14) f->ext = DB[13];
            int hdr = f->ext ? 39 : 19;
            if (nd == hdr) {
                int dlc = 0;
                for (int i = 0; i < 4; i++) dlc = (dlc << 1) | DB[hdr - 4 + i];
                f->dlc = dlc > 8 ? 8 : dlc;
                f->rtr = f->ext ? DB[32] : DB[12];
                f->hdr = hdr;
                total = hdr + (f->rtr ? 0 : 8 * f->dlc) + 15;
                f->total = total;
                f->dend = total - 15;
            }
        }
        if (total > 0 && nd == total && (stuff || runlen < 5)) break;
    }
    f->nd = nd; f->nraw = rn; f->nmain = rn;
    DM[nd] = (short)rn;
    if (f->status) { f->t_end = tb; return; }
    if (total > 0 && nd == total) {
        f->crc = 0;
        for (int i = 0; i < 15; i++) f->crc = (f->crc << 1) | DB[total - 15 + i];
        f->crc_ok = crc15(DB, total - 15) == f->crc;
    }
    for (int i = 0; i < 10; i++) {                           /* CRC delimiter, ACK slot, ACK delimiter, 7 x EOF: no stuffing */
        struct rbit *r = &RB[rn];
        int v = can_bit(w, rec, T16, &tb, r, &fail);
        if (fail) { f->status = f->ntail >= 3 ? 0 : 1; break; }
        if (i == 1) f->ack = !v;
        rn++; f->ntail++;
    }
    f->nraw = rn; f->t_end = tb;
}


/* CAN FD: same raw-bit list as the classic frame (RB / DB / DM), with the bit rate switch at the sample point of BRS and back at the CRC delimiter.
 * DB holds the destuffed bits of SOF .. data and then stuff count + CRC; the stuff bits (dynamic and fixed) are RB entries without a DB bit. */
static const unsigned char fd_len[16] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64};

static unsigned crc_fd(int rn, int len)
{
    unsigned poly = len == 17 ? 0x1685Bu : 0x102899u, top = 1u << (len - 1), mask = (1u << len) - 1, crc = top;
    for (int i = 0; i < rn; i++) {
        unsigned fb = ((crc & top) ? 1u : 0u) ^ RB[i].v;
        crc = (crc << 1) & mask;
        if (fb) crc ^= poly;
    }
    return crc;
}

static int fd_snap(const struct bw *w, int eb, int Td)                 /* the edge nearest to the expected bit boundary, else the expectation */
{
    for (int k = bw_next(w, eb - Td * 4 / 10 - 1); k < w->n && w->t[k] <= eb + Td * 4 / 10; k++) return w->t[k];
    return eb;
}

static void fd_read(const struct bw *w, int rec, int Tn, int Td, int tsof, struct cfr *f)
{
    int tb = tsof, T = Tn, runv = -1, runlen = 0, nd = 0, rn = 0, fail = 0, fdf = -1;
    f->ext = f->rtr = f->dlc = f->hdr = 0; f->total = -1; f->status = 0; f->ack = 0; f->crc_ok = 0; f->ntail = 0; f->id = 0; f->crc = 0;
    f->fd = f->brs = f->esi = f->nbytes = f->dend = f->crc_r0 = f->sc_ok = f->crclen = 0;
    int dend = -1, nstuff = 0;
    for (;;) {
        if (rn >= CMAXR - 40) { f->status = 3; break; }
        struct rbit *r = &RB[rn];
        int v = can_bit(w, rec, T, &tb, r, &fail);
        if (fail) { f->status = 1; break; }
        int stuff = runlen == 5;
        if (stuff) {
            if (v == runv) { r->stuff = 1; rn++; f->status = 2; break; }
            runv = v; runlen = 1; r->stuff = 1; nstuff++;
        } else {
            DB[nd] = (unsigned char)v; DM[nd] = (short)rn; r->d = (short)nd; nd++;
            if (v == runv) runlen++; else { runv = v; runlen = 1; }
        }
        rn++;
        if (stuff) continue;
        if (nd == 14) f->ext = DB[13];
        if (nd == (f->ext ? 34 : 15) && nd >= 14) {                         /* FDF bit reached */
            fdf = DB[f->ext ? 33 : 14];
            if (!fdf) { f->nd = nd; f->nraw = rn; f->t_end = tb; f->total = -1; DM[nd] = (short)rn; return; }
            f->fd = 1;
        }
        if (f->fd && nd == (f->ext ? 36 : 17)) {                            /* BRS reached: rate switches at its sample point */
            f->brs = DB[f->ext ? 35 : 16];
            if (f->brs) { int tb0 = RB[rn - 1].s, eb = tb0 + Tn * 4 / 5 + Td / 5; tb = fd_snap(w, eb, Td); T = Td; RB[rn - 1].e = tb; }
        }
        if (f->fd && nd == (f->ext ? 41 : 22)) {
            int h = f->ext ? 41 : 22, dlc = 0;
            for (int i = 0; i < 4; i++) dlc = (dlc << 1) | DB[h - 4 + i];
            f->dlc = dlc; f->esi = DB[f->ext ? 36 : 17]; f->hdr = h; f->nbytes = fd_len[dlc];
            dend = h + 8 * f->nbytes; f->dend = dend;
        }
        if (dend >= 0 && nd == dend) break;                                 /* last data bit: no dynamic stuff bit after it */
    }
    f->nd = nd; f->nraw = rn; f->nmain = rn;
    DM[nd] = (short)rn;
    if (f->status || dend < 0) { if (dend < 0 && !f->status) f->status = 1; f->t_end = tb; return; }
    int rn_in = rn, clen = f->nbytes > 16 ? 21 : 17, prev = RB[rn - 1].v, sc = 0;
    unsigned crc = 0;
    f->crclen = clen; f->crc_r0 = rn;
    for (int i = 0; i < 4 + clen; i++) {
        if (i % 4 == 0) {                                                   /* fixed stuff bit */
            struct rbit *r = &RB[rn];
            int v = can_bit(w, rec, T, &tb, r, &fail);
            if (fail) { f->status = 1; f->t_end = tb; f->nraw = rn; f->nmain = rn; return; }
            r->stuff = 1;
            if (v == prev) f->status = 2;
            prev = v; rn++;
        }
        struct rbit *r = &RB[rn];
        int v = can_bit(w, rec, T, &tb, r, &fail);
        if (fail) { f->status = 1; f->t_end = tb; f->nraw = rn; f->nmain = rn; return; }
        DB[nd] = (unsigned char)v; DM[nd] = (short)rn; r->d = (short)nd; nd++; rn++;
        prev = v;
        if (i < 4) sc = (sc << 1) | v; else crc = (crc << 1) | v;
    }
    DM[nd] = (short)rn;
    f->nd = nd; f->total = nd; f->nraw = rn; f->nmain = rn; f->crc = (int)crc;
    f->crc_ok = crc_fd(rn_in, clen) == crc;
    { int cnt = nstuff & 7, gray = cnt ^ (cnt >> 1), par = ((gray >> 2) ^ (gray >> 1) ^ gray) & 1; f->sc_ok = sc == ((gray << 1) | par); }
    if (f->status) { f->t_end = tb; return; }
    for (int i = 0; i < 10; i++) {                                          /* CRC delimiter, ACK slot, ACK delimiter, 7 x EOF */
        struct rbit *r = &RB[rn];
        int v = can_bit(w, rec, T, &tb, r, &fail);
        if (fail) { f->status = f->ntail >= 3 ? 0 : 1; break; }
        if (i == 0) { int tdd = f->brs ? Td : Tn, eb = r->s + tdd * 4 / 5 + Tn / 5; tb = fd_snap(w, eb, tdd); T = Tn; r->e = tb; }
        if (i == 1) f->ack = !v;
        rn++; f->ntail++;
    }
    f->nraw = rn; f->t_end = tb;
}

static int id_of(const struct cfr *f)
{
    int id = 0;
    if (!f->ext) { for (int i = 1; i <= 11; i++) id = (id << 1) | DB[i]; return id; }
    for (int i = 1; i <= 11; i++) id = (id << 1) | DB[i];
    for (int i = 14; i < 32; i++) id = (id << 1) | DB[i];
    return id;
}

static int can_kind(const struct cfr *f, int d, int *idx)
{
    *idx = 0;
    if (d == 0) return BB_SOF;
    if (d >= f->hdr) {
        if (d < f->dend) { *idx = 7 - ((d - f->hdr) & 7); return BB_DATA; }
        *idx = f->fd ? (d - f->dend) & 31 : 14 - (d - f->dend); return BB_CRC;
    }
    if (!f->ext) return d <= 11 ? BB_ID : d <= 13 ? BB_CTRL : BB_CTRL;
    return (d <= 11 || (d >= 14 && d <= 31)) ? BB_ID : BB_CTRL;
}

static void can_emit_range(struct bv_model *m, struct bv_ev *x, const struct cfr *f, int r0, int r1, int tail_kind)
{
    for (int r = r0; r < r1; r++) {
        const struct rbit *b = &RB[r];
        int idx = 0, kind;
        if (b->stuff) kind = BB_STUFF;
        else if (b->d >= 0) kind = can_kind(f, b->d, &idx);
        else kind = tail_kind;
        bit_new(m, x, SM(b->s), SM(b->e), SM(b->c0), b->v, kind, idx);
    }
}

static int dme(const struct cfr *f, int d) { return f->fd && d >= f->dend && f->crc_r0 ? f->crc_r0 : DM[d]; }   /* the fixed stuff bit before the CRC field belongs to the CRC */

static int can_commit(struct bv_model *m, const struct cfr *f, int msg)
{
    int ok = 0;
    if (f->status || f->total < 0 || f->nd != f->total) {
        int ee = f->nraw ? RB[f->nraw - 1].e : f->t_end;
        struct bv_ev *x = ev_new(m, EK_CAN_ERR, SM(RB[0].s), SM(ee), f->status, f->status == 1 ? FL_PART : FL_ERR, 0, msg, 0);
        can_emit_range(m, x, f, 0, f->nraw, BB_DELIM);
        return 0;
    }
    int idflag = (f->ext ? FL_EXT : 0) | (f->rtr ? FL_RTR : 0), hdr = f->hdr;
    int idend = f->ext ? 33 : 14, nd = f->nd;
    unsigned ctrl_v = (unsigned)f->dlc;
    if (f->fd) ctrl_v = (unsigned)f->nbytes | CTRL_FD | (f->brs ? CTRL_BRS : 0) | (f->esi ? CTRL_ESI : 0);
    struct bv_ev *x = ev_new(m, EK_CAN_ID, SM(RB[0].s), SM(RB[DM[idend]].s), (unsigned)id_of(f), idflag, 0, msg, 0);
    can_emit_range(m, x, f, 0, DM[idend], BB_CTRL);
    x = ev_new(m, EK_CAN_CTRL, SM(RB[DM[idend]].s), SM(RB[dme(f, hdr)].s), ctrl_v, idflag, 0, msg, 1);
    can_emit_range(m, x, f, DM[idend], dme(f, hdr), BB_CTRL);
    int nbytes = f->fd ? f->nbytes : f->rtr ? 0 : f->dlc;
    for (int i = 0; i < nbytes; i++) {
        int d0 = hdr + 8 * i, v = 0;
        for (int k = 0; k < 8; k++) v = (v << 1) | DB[d0 + k];
        x = ev_new(m, EK_CAN_DATA, SM(RB[DM[d0]].s), SM(RB[dme(f, d0 + 8)].s), (unsigned)v, 0, 0, msg, (2 + i));
        can_emit_range(m, x, f, DM[d0], dme(f, d0 + 8), BB_DATA);
    }
    int c0 = nd - 15, tail = f->nmain;
    int crc_end = f->ntail >= 1 ? tail + 1 : tail;
    int crc_r0 = f->fd ? f->crc_r0 : DM[c0];
    x = ev_new(m, EK_CAN_CRC, SM(RB[crc_r0].s), SM(RB[crc_end - 1].e), (unsigned)f->crc, f->crc_ok && (!f->fd || f->sc_ok) ? 0 : FL_ERR, 0, msg, 2 + nbytes);
    can_emit_range(m, x, f, crc_r0, crc_end, BB_DELIM);
    if (f->ntail >= 3) {
        x = ev_new(m, EK_CAN_ACK, SM(RB[tail + 1].s), SM(RB[tail + 2].e), (unsigned)f->ack, f->ack ? 0 : FL_NACK, 0, msg, 3 + nbytes);
        can_emit_range(m, x, f, tail + 1, tail + 3, BB_ACK);
        if (x && x->nb >= 1) m->bit[x->b0].kind = BB_ACK;
    }
    if (f->ntail > 3) {
        x = ev_new(m, EK_CAN_EOF, SM(RB[tail + 3].s), SM(RB[f->nraw - 1].e), (unsigned)(f->ntail - 3), f->ntail < 10 ? FL_PART : 0, 0, msg, 4 + nbytes);
        can_emit_range(m, x, f, tail + 3, f->nraw, BB_EOF);
    }
    ok = f->crc_ok && (!f->fd || f->sc_ok);
    return ok;
}

static int can_scan(struct bv_model *m, const struct bw *w, int rec, int T16, int Td16, int commit, int *nbad)
{
    int from = 0, good = 0, bad = 0, errpos = -1, kstart = 0;
    struct cfr f;
    for (int guard = 0; guard < 64; guard++) {
        int k, sof = -1;
        for (k = kstart; k < w->n; k++) {
            if (bw_after(w, k) == rec || w->t[k] < from) continue;
            int run = k > 0 ? w->t[k] - w->t[k - 1] : w->t[0];
            if (run >= (k > 0 ? 6 : 4) * T16 && w->t[k] > errpos) { sof = k; break; }
        }
        if (sof < 0) break;
        if (Td16) { fd_read(w, rec, T16, Td16, w->t[sof], &f); if (!f.fd) can_read(w, rec, T16, w->t[sof], &f); }
        else can_read(w, rec, T16, w->t[sof], &f);
        if (f.status == 1 && f.nraw < 40) break;              /* record ends in the first bits */
        int msg = commit ? msg_new(m) : 0, ok;
        if (commit) ok = can_commit(m, &f, msg);
        else ok = f.status == 0 && f.nd == f.total && f.crc_ok && (!f.fd || f.sc_ok);
        if (f.status == 1 && f.nd != f.total) { bad += !ok; break; }
        if (ok) good++; else bad++;
        if (f.status == 2 || f.status == 3 || f.nd != f.total || !ok) { errpos = f.t_end; from = f.t_end; }
        else from = f.t_end - T16;
        kstart = bw_next(w, from - 1);
        if (kstart > 0) kstart--;
    }
    *nbad = bad;
    return good;
}

static int dec_can(struct bv_model *m, const struct bw *w, int ch, int T16, int Td16)
{
    int bad, g1 = can_scan(m, w, 1, T16, Td16, 0, &bad), b1 = bad, g0 = can_scan(m, w, 0, T16, Td16, 0, &bad), b0 = bad;
    int idl = idle_level(w);                                  /* a frame failing only on CRC scores like no frame: the longer level is recessive */
    int rec = (g1 * 4 - b1 + idl) >= (g0 * 4 - b0 + !idl) ? 1 : 0;
    int good = can_scan(m, w, rec, T16, Td16, 1, &bad);
    lane_set(m, 0, ch, w);
    m->idle_hi = rec;
    m->ok = good >= 1;
    return m->n_ev;
}

/* 1-Wire */
static const struct { unsigned char c; const char *n; } ow_cmds[] = {
    {0x33, "READ ROM"}, {0x55, "MATCH ROM"}, {0xCC, "SKIP ROM"}, {0xF0, "SEARCH ROM"}, {0xEC, "ALARM SEARCH"}, {0x44, "CONVERT T"},
    {0xBE, "READ SCRATCHPAD"}, {0x4E, "WRITE SCRATCHPAD"}, {0x48, "COPY SCRATCHPAD"}, {0xB8, "RECALL E2"}, {0xB4, "READ POWER"}};
const char *bv_ow_name(unsigned b) { for (unsigned i = 0; i < sizeof ow_cmds / sizeof *ow_cmds; i++) if (ow_cmds[i].c == b) return ow_cmds[i].n; return 0; }

static int dec_onewire(struct bv_model *m, const struct bw *w, int ch)
{
    int pns = m->period_ns;
#define US01(dt) ((int)((i64)(dt) * pns / 16 / 100))
    static int la[MAXE / 2 + 2], lb[MAXE / 2 + 2];
    int nl = 0;
    for (int k = 0; k <= w->n; k++) {
        int a = k ? w->t[k - 1] : 0, b = k < w->n ? w->t[k] : NQ4;
        if ((w->init ^ (k & 1)) == 0 && nl < MAXE / 2) { la[nl] = a; lb[nl] = b; nl++; }
    }
    lane_set(m, 0, ch, w);
    m->idle_hi = 1;
    int reset = -1, pres = -1, start = 0, msg = msg_new(m);
    for (int i = 0; i < nl; i++) if (lb[i] < NQ4 && US01(lb[i] - la[i]) >= 4000 && US01(lb[i] - la[i]) <= 11000) { reset = i; break; }
    if (reset >= 0) {
        int rb = lb[reset];
        start = rb;
        for (int i = 0; i < nl; i++) {
            int dur = US01(lb[i] - la[i]);
            if (la[i] >= rb && US01(la[i] - rb) < 1000 && dur >= 150 && dur <= 3000) { pres = i; start = lb[i]; break; }
        }
        struct bv_ev *x = ev_new(m, EK_OW_RESET, SM(la[reset]), SM(pres >= 0 ? lb[pres] : lb[reset]), pres >= 0 ? (unsigned)(US01(lb[pres] - la[pres]) / 10) : 0, pres >= 0 ? 0 : FL_NACK, 0, msg, 0);
        bit_new(m, x, SM(la[reset]), SM(lb[reset]), SM(lb[reset]), 0, BB_RST, 0);
        if (pres >= 0) bit_new(m, x, SM(la[pres]), SM(lb[pres]), SM(lb[pres]), 0, BB_PRES, 0);
    }
    static int sa[MAXE / 2 + 2], sc[MAXE / 2 + 2], sv[MAXE / 2 + 2];
    int ns = 0;
    for (int i = 0; i < nl; i++) {
        int d = US01(lb[i] - la[i]);
        if (la[i] >= start && lb[i] < NQ4 && d < 2000 && d >= 8 && ns < MAXE / 2) { sa[ns] = la[i]; sc[ns] = lb[i]; sv[ns] = d < 160; ns++; }
    }
    int nby = 0;
    for (int i = 0; i + 7 < ns; i += 8) {
        int v = 0;
        for (int k = 0; k < 8; k++) v |= sv[i + k] << k;
        struct bv_ev *x = ev_new(m, nby == 0 && reset >= 0 ? EK_OW_ROM : EK_OW_BYTE, SM(sa[i]), SM(i + 8 < ns ? sa[i + 8] : sc[i + 7] + 1), (unsigned)v, 0, 0, msg, nby);
        for (int k = 0; k < 8; k++) bit_new(m, x, SM(sa[i + k]), SM(k < 7 ? sa[i + k + 1] : sc[i + 7] + 1), SM(sc[i + k]), sv[i + k], BB_DATA, k);
        nby++;
    }
    m->ok = (reset >= 0 && pres >= 0) || nby >= 1;
    return m->n_ev;
#undef US01
}

/* WS2812 / SK6812: pixels of 24 bits (3 bytes) or 32 bits (RGBW), selectable byte order. A pause longer than two bit times ends a segment.
 * A segment behind a pause (or at the record start in a long low) is a frame head and numbers its LEDs from 0; the segment before the
 * first pause is a frame tail (grouped backwards, numbered once the frame length is known); a run without any pause is not placed.
 * A frame with a pause before and after is complete: its LED count is the frame length. */
static const unsigned char ws_pos[6][3] = {{1, 0, 2}, {0, 1, 2}, {2, 0, 1}, {1, 2, 0}, {0, 2, 1}, {2, 1, 0}};     /* colour (0 R, 1 G, 2 B) of wire byte 0..2 for GRB RGB BRG GBR RBG BGR */

static unsigned ws_col(unsigned raw, int four, int order)
{
    unsigned by[4], col = 0;
    int nby = four ? 4 : 3;
    for (int k = 0; k < nby; k++) by[k] = (raw >> (8 * (nby - 1 - k))) & 255;
    for (int k = 0; k < 3; k++) col |= by[k] << (16 - 8 * ws_pos[order][k]);
    if (four) col |= by[3] << 24;
    return col;
}

static int dec_ws(struct bv_model *m, const struct bw *w, int ch, int T16, const struct bv_opts *o)
{
    lane_set(m, 0, ch, w);
    m->idle_hi = 0;
    static int rs[MAXE / 2 + 2], fl[MAXE / 2 + 2];
    int nb = 0, ord = o ? o->ws_rgb : 0, four = ord >= 6 && ord < WS_ORDERS, pxb = four ? 32 : 24;
    ord = ord < 0 || ord >= WS_ORDERS ? 0 : ord % 6;
    m->ws_frame_n = m->ws_tail_n = m->ws_float_n = m->ws_known = 0;
    for (int i = 0; i < WS_MAX; i++) { m->ws[i] = 0; m->ws_have[i] = 0; }
    for (int k = 0; k + 1 < w->n; k++) {
        if (bw_after(w, k) != 1) continue;
        if (nb >= MAXE / 2) break;
        rs[nb] = w->t[k]; fl[nb] = w->t[k + 1]; nb++;
    }
    int thr = T16 * 48 / 100, first_seg = 1, seg_tail_start = -1, seg_tail_n = 0;
    for (int a = 0; a < nb;) {
        int b = a + 1;
        while (b < nb && rs[b] - rs[b - 1] <= T16 * 2) b++;                          /* the segment [a, b) */
        int bits = b - a;
        int rst_after = b < nb || (w->n < MAXE && NQ4 - fl[b - 1] >= T16 * 32);     /* a reset (>= 32 bit times low) follows in the record */
        int head = a > 0 || rs[a] >= T16 * 32;
        int lead = head || !rst_after ? 0 : bits % pxb;                              /* a tail is grouped from its end */
        int msg = msg_new(m), npix = (bits - lead) / pxb;
        unsigned v = 0;
        int placed = 0;
        for (int p = 0; p < npix; p++) {
            int b0 = a + lead + p * pxb;
            v = 0;
            for (int k = 0; k < pxb; k++) v = (v << 1) | (unsigned)(fl[b0 + k] - rs[b0 + k] > thr);
            int last = b0 + pxb;
            unsigned col = ws_col(v, four, ord);
            int idx = head ? p : WS_FLOAT;
            struct bv_ev *x = ev_new(m, EK_WS_PIX, SM(rs[b0]), SM(last < b ? rs[last] : fl[last - 1] + T16 / 2), col, 0, 0, msg, idx);
            for (int k = 0; k < pxb; k++) bit_new(m, x, SM(rs[b0 + k]), SM(k < pxb - 1 ? rs[b0 + k + 1] : fl[b0 + k] + T16 / 2), SM(fl[b0 + k]), (int)((v >> (pxb - 1 - k)) & 1), BB_DATA, pxb - 1 - k);
            if (head && p < WS_MAX) { if (!m->ws_have[p]) m->ws_known++; m->ws[p] = col; m->ws_have[p] = 1; }
            placed++;
        }
        if (head && rst_after && bits % pxb == 0 && npix > 0) m->ws_frame_n = npix;
        else if (!head && rst_after && first_seg) { m->ws_tail_n = placed; seg_tail_start = m->n_ev - placed; seg_tail_n = placed; }
        else if (!head && !rst_after && first_seg) m->ws_float_n = placed;
        first_seg = 0;
        a = b;
    }
    int L = o && o->ws_len ? (int)o->ws_len : m->ws_frame_n;                         /* tail: its last LED is the frame's last LED */
    if (seg_tail_n && L > 0 && seg_tail_n <= L && seg_tail_start >= 0)
        for (int k = 0; k < seg_tail_n && seg_tail_start + k < m->n_ev; k++) {
            int slot = L - seg_tail_n + k;
            if (slot < 0 || slot >= WS_MAX) continue;
            if (!m->ws_have[slot]) m->ws_known++;
            m->ws[slot] = m->ev[seg_tail_start + k].v; m->ws_have[slot] = 1;
        }
    m->ok = m->n_ev >= 1;
    return m->n_ev;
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

static int mb_fn_ok(int f)
{
    int g = f & 0x7F;
    return (g >= 1 && g <= 8) || g == 11 || g == 12 || g == 15 || g == 16 || g == 17 || (g >= 20 && g <= 24) || g == 43 || (!(f & 0x80) && g >= 65 && g <= 110);
}

/* UART characters become frames: a gap of two character times ends a frame; address, function, data and a two-byte CRC event */
static void mb_regroup(struct bv_model *m)
{
    static struct bv_ev tmp[BV_MAXEV];
    static unsigned char b[BV_MAXEV];
    int n = m->n_ev, i = 0, nok = 0, nplaus = 0;
    for (int k = 0; k < n; k++) tmp[k] = m->ev[k];
    m->n_ev = 0; m->n_msg = 0;
    while (i < n) {
        int j = i;
        while (j + 1 < n && tmp[j + 1].s - tmp[j].e < 2 * (tmp[j].e - tmp[j].s)) j++;
        int cnt = j - i + 1, msg = msg_new(m), plaus = 0, crc_ok = 0, cut = j == n - 1 && N - tmp[j].e < 2 * (tmp[j].e - tmp[j].s);
        for (int k = 0; k < cnt; k++) b[k] = (unsigned char)tmp[i + k].v;
        if (cnt >= 4 && b[0] <= 247 && mb_fn_ok(b[1])) {
            plaus = 1;
            crc_ok = crc16_mb(b, cnt - 2) == (unsigned)(b[cnt - 2] | (b[cnt - 1] << 8));
            nplaus += !cut || crc_ok; nok += crc_ok;
        }
        for (int k = 0; k < cnt; k++) {
            struct bv_ev x = tmp[i + k];
            if (plaus && k == cnt - 2) {
                x.kind = EK_MB_CRC; x.e = tmp[i + k + 1].e; x.v = (unsigned)(b[cnt - 2] | (b[cnt - 1] << 8)); x.nb = (unsigned char)(x.nb + tmp[i + k + 1].nb);
                x.flags = (unsigned char)((x.flags | tmp[i + k + 1].flags) | (crc_ok ? 0 : cut ? FL_PART : FL_ERR));
                k++;
            } else x.kind = plaus && k == 0 ? EK_MB_ADDR : plaus && k == 1 ? EK_MB_FUNC : EK_MB_DATA;
            x.msg = (unsigned short)msg; x.idx = (unsigned short)k;
            if (m->n_ev >= BV_MAXEV) { m->trunc = 1; break; }
            m->ev[m->n_ev++] = x;
            struct bv_msg *g = &m->msg[msg];
            if (x.s < g->s) g->s = x.s;
            if (x.e > g->e) g->e = x.e;
            g->n++;
        }
        i = j + 1;
    }
    m->nerr = 0;
    for (int k = 0; k < m->n_ev; k++) if (m->ev[k].flags & (FL_ERR | FL_PAR | FL_FRM)) m->nerr++;
    m->ok = nok >= 1 || nplaus >= 2;
}

static int dec_modbus(struct bv_model *m, const struct bw *w, int ch, int T16, const char *title)
{
    dec_uart(m, w, ch, T16, title);
    mb_regroup(m);
    return m->n_ev;
}

/* LIN */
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

static int dec_lin1(struct bv_model *m, const struct bw *w, int ch, int idl)
{
    int nfr = 0;
    lane_set(m, 0, ch, w);
    m->idle_hi = idl; m->nbits = 8; m->par = 0; m->stop = 1;
    for (int k = 0; k + 11 < w->n; k++) {
        if (bw_after(w, k) == idl) continue;
        int brk = w->t[k + 1] - w->t[k], dl = w->t[k + 2] - w->t[k + 1], s = w->t[k + 2];
        int T = (w->t[k + 10] - s) / 8;
        if (T < 48 || brk < 10 * T || brk > 40 * T || dl < T / 2 || dl > 8 * T) continue;
        int fit = 1;
        for (int i = 0; i < 5 && fit; i++) {
            int a = w->t[k + 2 + 2 * i] - (s + 2 * i * T), b2 = w->t[k + 3 + 2 * i] - (s + (2 * i + 1) * T);
            if ((a < 0 ? -a : a) * 100 > 30 * T || (b2 < 0 ? -b2 : b2) * 100 > 30 * T) fit = 0;
        }
        if (!fit) continue;
        int ts[10], val[10], fl[10], n = 0, kk = bw_next(w, s + 9 * T + T / 2), end = s + 10 * T;
        while (n < 10) {
            while (kk < w->n && bw_after(w, kk) == idl) kk++;
            if (kk >= w->n) break;
            int t0 = w->t[kk], byte;
            if (t0 - end > (n == 0 ? 10 : 8) * T || t0 + 10 * T > NQ4 + T / 2) break;
            int f = uart_frame(w, T, 8, 0, 1, idl, t0, &byte);
            if (f) break;
            ts[n] = t0; val[n] = byte; fl[n] = f; n++;
            end = t0 + 10 * T;
            kk = bw_next(w, end - T / 2);
        }
        int msg = msg_new(m);
        struct bv_ev *x = ev_new(m, EK_LIN_BREAK, SM(w->t[k]), SM(s), (unsigned)((brk + T / 2) / T), 0, 0, msg, 0);
        bit_new(m, x, SM(w->t[k]), SM(w->t[k + 1]), SM(w->t[k]), 0, BB_START, 0);
        bit_new(m, x, SM(w->t[k + 1]), SM(s), SM(w->t[k + 1]), 1, BB_STOP, 0);
        x = ev_new(m, EK_LIN_SYNC, SM(s), SM(s + 10 * T), 0x55, 0, 0, msg, 1);
        uart_bits(m, x, s, T, 8, 0, 1, idl, 0x55, 0, w);
        int pid_ok = n && lin_pid_ok(val[0]), chk_state = 0, nd = n - 2;
        unsigned char d[10];
        for (int i = 0; i < n; i++) d[i] = (unsigned char)val[i];
        if (n >= 3) chk_state = lin_sum(d + 1, nd, 0) == d[n - 1] ? 1 : lin_sum(d + 1, nd, d[0]) == d[n - 1] ? 2 : 3;
        for (int i = 0; i < n; i++) {
            int kind = i == 0 ? EK_LIN_PID : (i == n - 1 && n >= 3) ? EK_LIN_CHK : EK_LIN_DATA, flags = 0;
            if (i == 0 && !pid_ok) flags = FL_ERR;
            if (kind == EK_LIN_CHK) flags = chk_state == 3 ? FL_ERR : chk_state == 2 ? FL_READ : 0;
            x = ev_new(m, kind, SM(ts[i]), SM(ts[i] + 10 * T), (unsigned)val[i], flags, 0, msg, 2 + i);
            uart_bits(m, x, ts[i], T, 8, 0, 1, idl, val[i], fl[i], w);
        }
        nfr++;
        while (k + 1 < w->n && w->t[k + 1] < end) k++;
    }
    m->ok = nfr >= 1;
    return m->n_ev;
}

static int dec_lin(struct bv_model *m, const struct bw *w, int ch)              /* idle high first, then the inverted line */
{
    dec_lin1(m, w, ch, 1);
    if (m->ok) return m->n_ev;
    m->n_ev = m->n_bit = m->n_msg = 0; m->nerr = 0; m->trunc = 0;
    return dec_lin1(m, w, ch, 0);
}

/* entry */
int bvd_supported(int kind) { return kind == DK_LIN || kind == DK_MODBUS || kind == DK_CANFD || kind == DK_UART || kind == DK_I2C || kind == DK_SPI || kind == DK_CAN || kind == DK_ONEWIRE || kind == DK_DMX || kind == DK_WS2812; }

int bvd_decode(struct bv_model *m, const signed char *a, const signed char *b, unsigned period_ns, const struct det_card *c, const struct bv_opts *o)
{
    int keep_dmx = m->bus == DK_DMX && c && c->kind == DK_DMX;
    m->n_ev = m->n_bit = m->n_msg = 0; m->nerr = 0; m->trunc = 0; m->ok = 0; m->lanes = 0;
    if (!keep_dmx) { for (int i = 0; i < 513; i++) { m->dmx[i] = 0; m->dmx_have[i] = 0; } m->dmx_have_n = 0; m->dmx_n = 0; }
    m->bus = 0;
    if (!c || !a || !period_ns || period_ns > 100000000u || !bvd_supported(c->kind)) return 0;
    m->bus = c->kind; m->period_ns = (int)period_ns;
    m->bit_ns = c->bit_ns;
    i64 T = c->bit_ns ? (i64)c->bit_ns * 16 / (i64)period_ns : c->rate ? 16000000000LL / ((i64)c->rate * (i64)period_ns) : 0;
    int T16 = T > 1000000 ? 1000000 : (int)T;
    const signed char *x = a;
    int ch = 0;
    if (c->kind == DK_I2C || c->kind == DK_SPI) {
        if (!b) { m->bus = 0; return 0; }
        bw_build(&W[0], a); bw_build(&W[1], b);
        if (!W[0].ok || !W[1].ok) { m->bus = 0; return 0; }
        return c->kind == DK_I2C ? dec_i2c(m, &W[0], &W[1], 0, 1) : dec_spi(m, &W[0], &W[1], 0, 1, c, o);
    }
    if (c->src == 1) { if (!b) { m->bus = 0; return 0; } x = b; ch = 1; }
    else if (c->src == 2) { if (!b) { m->bus = 0; return 0; } bvd_diff(a, b, dbuf); x = dbuf; ch = 2; }
    struct bw *w = &W[ch];
    bw_build(w, x);
    if (!w->ok) { m->bus = 0; return 0; }
    switch (c->kind) {
    case DK_UART: if (T16 < 56) break; return dec_uart(m, w, ch, T16, c->title);
    case DK_CAN: if (T16 < 56) break; return dec_can(m, w, ch, T16, 0);
    case DK_CANFD: {
        int k = c->rate && c->rate2 > c->rate ? (int)((c->rate2 + c->rate / 2) / c->rate) : 1;
        if (T16 < 56 || T16 / k < 40) break;
        return dec_can(m, w, ch, T16, T16 / k);
    }
    case DK_LIN: return dec_lin(m, w, ch);
    case DK_MODBUS: if (T16 < 56) break; return dec_modbus(m, w, ch, T16, c->title);
    case DK_DMX: return dec_dmx(m, w, ch, (int)(4000LL * 16 / period_ns));
    case DK_ONEWIRE: return period_ns > 8000 ? 0 : dec_onewire(m, w, ch);
    case DK_WS2812: if (!T16) T16 = (int)(1250LL * 16 / period_ns); return dec_ws(m, w, ch, T16, o);
    default: break;
    }
    m->bus = 0;
    return 0;
}

/* reconstruction */
static void rfill(signed char *o, int a, int b, int v)
{
    if (a < 0) a = 0;
    if (b > N) b = N;
    for (int i = a; i < b; i++) o[i] = (signed char)v;
}

static int lvl_of(const struct bv_model *m, int lane, int logic1_high) { return logic1_high ? m->lane_hi[lane] : m->lane_lo[lane]; }

/* SPI data line: the last bit keeps its value to the record end, the others end with their cell */
static int spi_last_hold(const struct bv_model *m, const struct bv_ev *x, int k)
{
    return x == &m->ev[m->n_ev - 1] && k == x->nb - 1;
}

void bvd_recon(const struct bv_model *m, signed char *o0, signed char *o1)
{
    int spi_first = 1;
    signed char *o[2] = {o0, o1};
    for (int l = 0; l < 2; l++) {
        if (!o[l]) continue;
        int idle_hi = (m->bus == DK_SPI && l == 0) ? m->idle_hi : (m->bus == DK_I2C || m->bus == DK_ONEWIRE) ? 1 : m->bus == DK_WS2812 ? 0 : m->idle_hi;
        int idle = idle_hi ? m->lane_hi[l] : m->lane_lo[l];
        rfill(o[l], 0, N, l < m->lanes ? idle : 0);
    }
    if (!m->bus || !m->ok) return;
    /* idle-level logic: logic 1 is the idle level (UART, DMX, CAN) */
    int hi1 = m->idle_hi, lo1 = !m->idle_hi;
    (void)lo1;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        switch (m->bus) {
        case DK_UART: case DK_DMX: case DK_CAN: case DK_CANFD: case DK_LIN: case DK_MODBUS: {
            if (m->bus == DK_DMX && x->kind == EK_DMX_BREAK) { rfill(o[0], x->s, x->e, m->idle_hi ? m->lane_lo[0] : m->lane_hi[0]); break; }
            if (BV_IS_CAN(m->bus) && x->kind == EK_CAN_ERR) break;
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                rfill(o[0], b->s, b->e, lvl_of(m, 0, b->v ? hi1 : !hi1));
            }
            if (!BV_IS_CAN(m->bus) && !x->nb) {                      /* no stored cells (list full): derive them from byte value and frame format */
                int total = 1 + m->nbits + (m->par ? 1 : 0) + m->stop, w = x->e - x->s;
                for (int k = 0; k < total; k++) {
                    int v = k == 0 ? 0 : k <= m->nbits ? (int)((x->v >> (k - 1)) & 1) : 1;
                    if (m->par && k == m->nbits + 1) { int ones = 0; for (int q = 0; q < m->nbits; q++) ones += (int)((x->v >> q) & 1); v = m->par == 1 ? ones & 1 : !(ones & 1); }
                    rfill(o[0], x->s + k * w / total, x->s + (k + 1) * w / total, lvl_of(m, 0, v ? hi1 : !hi1));
                }
            }
            break;
        }
        case DK_I2C: {
            if (x->kind == EK_START || x->kind == EK_RSTART) { rfill(o[1], x->s, x->e + 1000, m->lane_lo[1]); rfill(o[0], x->s, x->e + 1000, m->lane_lo[0]); break; }
            if (x->kind == EK_STOP) { rfill(o[0], x->s, N, m->lane_hi[0]); rfill(o[1], x->e, N, m->lane_hi[1]); break; }
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                int sd0 = (b->s + b->c0) / 2;
                rfill(o[1], sd0, b->e, b->v ? m->lane_hi[1] : m->lane_lo[1]);
                rfill(o[0], b->c0, b->e, m->lane_hi[0]);
            }
            break;
        }
        case DK_SPI: {
            int cpol = m->spi_mode >> 1, cpha = m->spi_mode & 1;
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                int half = (b->e - b->s) / 2;
                if (spi_first) { rfill(o[1], 0, N, b->v ? m->lane_hi[1] : m->lane_lo[1]); spi_first = 0; }       /* data line keeps its last value between bursts */
                rfill(o[1], b->s, spi_last_hold(m, x, k) ? N : b->e, b->v ? m->lane_hi[1] : m->lane_lo[1]);
                int a0 = cpha ? b->c0 - half : b->c0, a1 = cpha ? b->c0 : b->c0 + half;
                rfill(o[0], a0, a1, cpol ? m->lane_lo[0] : m->lane_hi[0]);
            }
            break;
        }
        case DK_ONEWIRE:
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                rfill(o[0], b->s, b->kind == BB_DATA ? b->c0 : b->e, m->lane_lo[0]);
            }
            break;
        case DK_WS2812:
            for (int k = 0; k < x->nb; k++) {
                const struct bv_bit *b = &m->bit[x->b0 + k];
                rfill(o[0], b->s, b->c0, m->lane_hi[0]);
            }
            break;
        default: break;
        }
    }
}

/* deviation of the reconstruction from the record (host tests): samples per lane where the thresholded record and the ideal curve
 * differ, ignoring a +-3 sample zone around every record edge */
void bvd_recon_error(const struct bv_model *m, const signed char *a, const signed char *b, int *mism, int *tot)
{
    static signed char r[2][N];
    bvd_recon(m, r[0], r[1]);
    for (int l = 0; l < 2; l++) {
        mism[l] = tot[l] = 0;
        if (l >= m->lanes) continue;
        const signed char *x = m->lane_ch[l] == 0 ? a : m->lane_ch[l] == 1 ? b : (bvd_diff(a, b, dbuf), dbuf);
        int mid2 = m->lane_lo[l] + m->lane_hi[l];
        for (int i = 0; i < N; i++) {
            int near = 0;
            for (int d = -3; d <= 3; d++) {
                int j = i + d;
                if (j < 1 || j >= N) continue;
                if ((2 * x[j] > mid2) != (2 * x[j - 1] > mid2)) { near = 1; break; }
            }
            if (near) continue;
            tot[l]++;
            if ((2 * x[i] > mid2) != (2 * r[l][i] > mid2)) mism[l]++;
        }
    }
}

/* formatting */
const char *bv_mb_name(unsigned f)
{
    switch (f & 0x7F) {
    case 1: return "READ COILS"; case 2: return "READ DISCRETE"; case 3: return "READ HOLDING"; case 4: return "READ INPUT";
    case 5: return "WRITE COIL"; case 6: return "WRITE REG"; case 8: return "DIAGNOSTIC"; case 15: return "WRITE COILS"; case 16: return "WRITE REGS";
    case 17: return "SLAVE ID"; case 22: return "MASK WRITE"; case 23: return "READ/WRITE REGS"; case 43: return "DEVICE ID";
    default: return 0;
    }
}

char *bv_fmt(char *p, unsigned v, int radix, int nbits)
{
    static const char hx[] = "0123456789ABCDEF";
    if (radix == 2) { *p++ = v >= 32 && v < 127 ? (char)v : '.'; return p; }
    if (radix == 3) { for (int i = nbits - 1; i >= 0; i--) *p++ = (char)('0' + ((v >> i) & 1)); return p; }
    if (radix == 1) {
        char t[12]; int n = 0;
        do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
        while (n) *p++ = t[--n];
        return p;
    }
    int digits = (nbits + 3) / 4;
    if (digits < 1) digits = 1;
    for (int i = digits - 1; i >= 0; i--) *p++ = hx[(v >> (4 * i)) & 15];
    return p;
}

/* Record history, scrubbing and search.
 * A ring of HIST_N records (2 x 4064 int8 + status words, time base and trigger settings) in RAM. The main loop stores every record of the run
 * mode; if copying costs more than 1/8 of the record interval the ring takes only every n-th record (stride). While the history is shown nothing is stored.
 * The history view loads a stored record into `rec` (the live record waits in live_bak), so display, measurements and link commands need no special case.
 * Search: integer analysis of one channel per record (Schmitt trigger on the 2 % / 98 % levels) in small time slices; hits are flags in the ring
 * and show up as marks in the browse bar. */
#include "otd.h"
#include "busview.h"

typedef unsigned __attribute__((may_alias)) word_t;

#ifdef HOST
static inline void burst8(volatile word_t *d, const word_t *s) { for (int i = 0; i < 8; i++) d[i] = s[i]; }
#else
static inline void burst8(volatile word_t *d, const word_t *s)
{
    __asm__ volatile("ldmia %1, {r2-r9}\n\tstmia %0, {r2-r9}" : : "r"(d), "r"(s) : "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "memory");
}
#endif

static void copy_words(void *dst, const void *src, int n)
{
    volatile word_t *d = (volatile word_t *)dst;
    const word_t *s = (const word_t *)src;
    int i = 0;
    for (; i + 8 <= n; i += 8) burst8(d + i, s + i);
    for (; i < n; i++) d[i] = s[i];
}

static signed char hdata[HIST_N][2][NSAMP] __attribute__((aligned(8)));
static struct hmeta hmeta_[HIST_N];
static unsigned char hhit[HIST_N];
static unsigned hscore[HIST_N];
static struct record live_bak __attribute__((aligned(8)));
static unsigned h_total, h_base, h_skipped, copy_us, copy_max_us;
static int view, store_on = 1, stride = 1, skip_left;

/* Pinned records. When the ring is about to overwrite a pinned slot, the record moves to the pin pool (PIN_N entries, 8 KB each). Pool records come
 * first in the position space (all older than the ring), so every position stays valid while pinned records leave the ring.
 * Quota: PIN_N pinned records in total (ring + pool); a new pin on a full quota evicts the oldest pin not set by hand (else the oldest pin). */
static signed char pdata[PIN_N][2][NSAMP] __attribute__((aligned(8)));
static struct hmeta pmeta[PIN_N];
static unsigned pscore[PIN_N], pin_evicted;
static unsigned char phit[PIN_N], preason[PIN_N], pused[PIN_N], pord[PIN_N];
static unsigned char hpin[HIST_N];  /* pin reason bits of a ring slot (PINR_*), 0 = not pinned */
static unsigned char hfail[HIST_N];
static int npool, auto_pin = 3, h_filter;

static unsigned oldest(void)
{
    unsigned o = h_total > HIST_N ? h_total - HIST_N : 0;
    return o < h_base ? h_base : o;
}
static int ring_count(void) { return (int)(h_total - oldest()); }
int hist_count(void) { return npool + ring_count(); }
int hist_view(void) { return view; }
static unsigned slot_of(int pos) { return (oldest() + (unsigned)(pos - npool) - 1) % HIST_N; }  /* ring positions only (pos > npool) */
int hist_store_on(void) { return store_on; }
void hist_store_enable(int on) { store_on = on != 0; }
unsigned hist_stored_total(void) { return h_total; }
unsigned hist_skipped(void) { return h_skipped; }
unsigned hist_stride(void) { return (unsigned)stride; }
unsigned hist_copy_us(void) { return copy_us; }

const struct hmeta *hist_meta(int pos)
{
    if (pos < 1 || pos > hist_count()) return 0;
    return pos <= npool ? &pmeta[pord[pos - 1]] : &hmeta_[slot_of(pos)];
}
const signed char *hist_samples(int pos, int ch)
{
    if (pos < 1 || pos > hist_count() || (ch != 0 && ch != 1)) return 0;
    return pos <= npool ? pdata[pord[pos - 1]][ch] : hdata[slot_of(pos)][ch];
}
unsigned hist_newest_seq(void) { int n = hist_count(); return n ? hist_meta(n)->rec_seq : 0; }
int hist_disp_tb(void) { const struct hmeta *m = view ? hist_meta(view) : 0; return m ? m->tb : cfg.tb; }

unsigned hist_age_ms(int pos)
{
    const struct hmeta *m = hist_meta(pos), *n = hist_meta(hist_count());
    return m && n ? n->t_ms - m->t_ms : 0;
}

static void fill_meta(struct hmeta *m, unsigned idx)
{
    m->idx = idx; m->rec_seq = rec_seq; m->t_ms = os_now_ms();
    m->status = rec.status; m->count = rec.count; m->void_groups = rec.void_groups; m->tdc = rec.tdc; m->cnt = rec.cnt;
    m->pulse_time_ns = cfg.pulse_time_ns; m->period_ns = sample_period_ns(cfg.tb);
    m->read_us = dead.last_read_us; m->blind_us = dead.last_blind_us;
    m->sens = (unsigned short)cfg.sens; m->level = (short)cfg.level;
    m->tb = (unsigned char)cfg.tb; m->slope = (unsigned char)cfg.slope; m->autotrig = (unsigned char)cfg.autotrig;
    m->trig_type = (unsigned char)cfg.trig_type; m->pulse_neg = (unsigned char)cfg.pulse_neg; m->pulse_when = (unsigned char)cfg.pulse_when;
    m->vs = rec.vs;  /* range, probe and position (voltage scale) */
}

static int live_check(unsigned *score);
static void live_hit(int slot, unsigned score);
static void pin_to_pool(unsigned slot);
static void pin_slot(unsigned slot, int reason);

/* stores the record (force: also when the stride would skip it); returns the slot or -1 */
static int store_rec(int force)
{
    if (!store_on) return -1;
    if (skip_left > 0 && !force) { skip_left--; h_skipped++; return -1; }
    unsigned t0 = (unsigned)os_now_us();
    unsigned slot = h_total % HIST_N;
    if (hpin[slot]) pin_to_pool(slot);  /* leaves the ring, not the history */
    copy_words(hdata[slot], rec.ch, 2 * NSAMP / 4);
    fill_meta(&hmeta_[slot], h_total);
    hhit[slot] = 0; hscore[slot] = 0; hpin[slot] = 0; hfail[slot] = 0;
    h_total++;
    unsigned dt = (unsigned)os_now_us() - t0;
    copy_us = copy_us ? (copy_us * 3 + dt) / 4 : dt;
    if (dt > copy_max_us) copy_max_us = dt;
    if (dead.interval_us) {  /* the copy may cost 1/8 of the record interval, else store every n-th */
        unsigned need = (copy_us * 8 + dead.interval_us - 1) / dead.interval_us;
        stride = need < 1 ? 1 : need > 64 ? 64 : (int)need;
    }
    skip_left = stride - 1;
    return (int)slot;
}

int hist_store_current(void)
{
    if (view) return 0;
    if (hist_count() > 0 && hist_meta(hist_count())->rec_seq == rec_seq) return 1;
    return store_rec(1) >= 0;
}

void hist_on_record(void)
{
    if (cfg.mode != MODE_RUN || view) return;
    unsigned score = 0, mscore = 0;
    int hit = live_check(&score);  /* software trigger: a hit is always stored */
    int mfail = mask_check(&mscore);  /* mask test (mask.c): a fail record is always stored */
    int slot = store_rec(hit || mfail);
    if (hit) live_hit(slot, score);
    if (mfail) mask_fail(slot, mscore);
}

/* a fail record of the mask test: marked in the ring (like a search hit) and appended to the hit list of the software trigger */
static struct hl_ent *hl_push(int slot, unsigned score);
void hist_mark_fail(int slot, unsigned score)
{
    if (slot >= 0 && !hhit[slot]) { hhit[slot] = 1; hscore[slot] = score; }
    if (slot >= 0) { hfail[slot] = 1; if (auto_pin & 2) pin_slot((unsigned)slot, PINR_FAIL); }
    hl_push(slot, score);
}

/* the live record, also while the history is shown (it waits in live_bak then); 0 if there is none */
const signed char *hist_live_rec(int ch)
{
    const struct record *r = view ? &live_bak : &rec;
    return r->valid && (ch == 0 || ch == 1) ? r->ch[ch] : 0;
}

static void load(int pos)
{
    const struct hmeta *m = hist_meta(pos);
    copy_words(rec.ch, hist_samples(pos, 0), 2 * NSAMP / 4);  /* both channels are contiguous in a slot */
    rec.status = m->status; rec.count = m->count; rec.void_groups = m->void_groups; rec.tdc = m->tdc; rec.cnt = m->cnt;
    rec.vs = m->vs;  /* measured with the scale it was taken with */
    rec.valid = 1;
    rec_seq++;
    rec_new = 1;
    meas_reset();
    ui_persist_reset();
}

int hist_goto(int pos)
{
    if (pos == 0) { hist_leave(); return 0; }
    int n = hist_count();
    if (n == 0) return 2;
    if (pos == 0xFFFF) pos = n;
    if (pos < 1 || pos > n) return 1;
    if (!view) {
        autodet_cancel();  /* a running DETECT / autoset would only wait until its timeout */
        autoset_running = 0;
        copy_words(&live_bak, &rec, (int)(sizeof rec / 4));
        static const unsigned char stop[8] = {CFG_KEEP8, CFG_KEEP8, 0xFF, 0x7F, 0xFF, 0xFF, CFG_KEEP8, MODE_STOP};
        cfg_apply_payload(stop, 8);  /* browsing needs a stopped acquisition */
    }
    view = pos;
    load(pos);
    return 0;
}

static int filter_step(int delta);

int hist_step(int delta)
{
    int n = hist_count();
    if (!n) return 2;
    if (h_filter && delta) return filter_step(delta);
    long p = (view ? view : n) + (long)delta;
    if (p < 1) p = 1;
    if (p > n) p = n;
    return hist_goto((int)p);
}

void hist_leave(void)
{
    if (!view) return;
    view = 0;
    copy_words(&rec, &live_bak, (int)(sizeof rec / 4));
    rec_seq++;
    rec_new = 1;
    meas_reset();
    ui_persist_reset();
}

static void clear_hits(void);
static void clear_hits(void)
{
    for (int i = 0; i < HIST_N; i++) { hhit[i] = 0; hscore[i] = 0; }
    for (int i = 0; i < PIN_N; i++) { phit[i] = 0; pscore[i] = 0; }
}

int hist_pin_count(void)
{
    int t = npool;
    for (unsigned q = oldest(); q < h_total; q++) t += hpin[q % HIST_N] != 0;
    return t;
}

/* the oldest ring record is overwritten next and carries a pin: copy it into a free pool entry (the pool holds at most PIN_N - 1 records while a ring record is pinned) */
static void pin_to_pool(unsigned slot)
{
    if (h_total < HIST_N || h_total - HIST_N < h_base) { hpin[slot] = 0; return; }  /* not a valid record (after a clear) */
    int f = 0;
    while (f < PIN_N && pused[f]) f++;
    if (f == PIN_N) { hpin[slot] = 0; return; }
    copy_words(pdata[f], hdata[slot], 2 * NSAMP / 4);
    pmeta[f] = hmeta_[slot]; phit[f] = hhit[slot]; pscore[f] = hscore[slot];
    preason[f] = (unsigned char)(hpin[slot] | (hfail[slot] ? PINR_FAIL : 0));
    pused[f] = 1; pord[npool++] = (unsigned char)f;
}

/* drops the pool record at position pos (1..npool); the view follows */
static void pool_remove(int pos)
{
    int f = pord[pos - 1];
    for (int i = pos - 1; i + 1 < npool; i++) pord[i] = pord[i + 1];
    npool--; pused[f] = 0;
    if (!view) return;
    if (view > pos) view--;
    else if (view == pos) {
        int n = hist_count();
        if (!n) hist_leave();
        else { if (view > n) view = n; load(view); }
    }
}

/* picks and removes the oldest pin that was not pinned by hand (else the oldest pin); pool records are older than ring records */
static void evict_one(void)
{
    for (int p = 1; p <= npool; p++)
        if (!(preason[pord[p - 1]] & PINR_MANUAL)) { pool_remove(p); pin_evicted++; return; }
    for (unsigned q = oldest(); q < h_total; q++)
        if (hpin[q % HIST_N] && !(hpin[q % HIST_N] & PINR_MANUAL)) { hpin[q % HIST_N] = 0; pin_evicted++; return; }
    if (npool) { pool_remove(1); pin_evicted++; return; }
    for (unsigned q = oldest(); q < h_total; q++)
        if (hpin[q % HIST_N]) { hpin[q % HIST_N] = 0; pin_evicted++; return; }
}

static void pin_slot(unsigned slot, int reason)
{
    if (hpin[slot]) { hpin[slot] |= (unsigned char)reason; return; }
    if (hist_pin_count() >= PIN_N) evict_one();
    hpin[slot] = (unsigned char)reason;
}

/* pos: 0 = the shown record (the newest stored one while live), 0xFFFF = newest; returns 0 ok, 1 bad position, 2 empty */
static int resolve(int pos)
{
    int n = hist_count();
    if (!n) return -2;
    if (pos == 0xFFFF) return n;
    if (pos == 0) return view ? view : n;
    return pos >= 1 && pos <= n ? pos : -1;
}
int hist_pin(int pos)
{
    int p = resolve(pos);
    if (p < 0) return -p;
    if (p <= npool) { preason[pord[p - 1]] |= PINR_MANUAL; return 0; }
    unsigned slot = slot_of(p);
    if (hpin[slot]) { hpin[slot] |= PINR_MANUAL; return 0; }
    pin_slot(slot, PINR_MANUAL);
    return 0;
}
int hist_unpin(int pos)
{
    int p = resolve(pos);
    if (p < 0) return -p;
    if (p <= npool) { pool_remove(p); return 0; }
    unsigned slot = slot_of(p);
    if (!hpin[slot]) return 4;
    hpin[slot] = 0;
    return 0;
}
void hist_unpin_all(void)
{
    while (npool) pool_remove(1);
    for (int i = 0; i < HIST_N; i++) hpin[i] = 0;
}
int hist_pin_state(int pos)                                     /* reason bits (PINR_*) of a position, 0 = not pinned */
{
    if (pos < 1 || pos > hist_count()) return 0;
    return pos <= npool ? preason[pord[pos - 1]] : hpin[slot_of(pos)];
}
int hist_pin_toggle(void)                                       /* menu / key: pin or unpin the shown record; returns 1 if pinned now */
{
    int p = view ? view : hist_count();
    if (!p) return 0;
    if (hist_pin_state(p)) { hist_unpin(p); return 0; }
    hist_pin(p);
    return hist_pin_state(view ? view : hist_count()) != 0;
}
int hist_pin_list(int first, int max, unsigned short *out)
{
    int n = hist_count(), k = 0, h = 0;
    for (int p = 1; p <= n && k < max; p++) {
        if (!hist_pin_state(p)) continue;
        if (h++ >= first) out[k++] = (unsigned short)p;
    }
    return k;
}
unsigned hist_pin_evicted(void) { return pin_evicted; }
int hist_pool_count(void) { return npool; }
int hist_auto_pin(void) { return auto_pin; }
void hist_set_auto_pin(int flags) { auto_pin = flags & 3; }
int hist_filter(void) { return h_filter; }
int hist_set_filter(int mode) { if (mode < 0 || mode >= HF_N) return 1; h_filter = mode; return 0; }
const char *hist_filter_name(int mode) { static const char *const nm[HF_N] = {"All", "Pinned", "Hits", "Fails"}; return mode >= 0 && mode < HF_N ? nm[mode] : "?"; }

static int match_pos(int p)
{
    switch (h_filter) {
    case HF_PINNED: return hist_pin_state(p) != 0;
    case HF_HITS: return hist_hit(p, 0);
    case HF_FAILS: return p <= npool ? (preason[pord[p - 1]] & PINR_FAIL) != 0 : hfail[slot_of(p)];
    }
    return 1;
}

/* next / previous record that passes the filter (dir 0 next, 1 previous; from the live record every direction starts behind the newest);
 * shows it and returns its position, 0 if there is none */
int hist_nav(int dir)
{
    int n = hist_count(), cur = view ? view : n + 1, found = 0;
    if (!n) return 0;
    if (!view) dir = 1;
    if (dir == 0) { for (int p = cur + 1; p <= n && !found; p++) if (match_pos(p)) found = p; }
    else for (int p = cur - 1; p >= 1 && !found; p--) if (match_pos(p)) found = p;
    if (found) hist_goto(found);
    return found;
}

static int filter_step(int delta)
{
    int moved = 0, st = delta < 0 ? -delta : delta;
    if (st > 64) st = 64;
    if (!view && delta > 0) delta = 1;
    for (int i = 0; i < st; i++) {
        if (!hist_nav(delta < 0 ? 1 : 0)) break;
        moved++;
    }
    return moved ? 0 : 4;
}

struct an { int span, nedges, wmax, wmin, glitch_w, nrunt, vmax, vmin; };
#define MAXPH 512
static short ph_w[MAXPH];

/* One channel of one record: edges (Schmitt trigger at the middle of the 2 % / 98 % levels, hysteresis 1/8 of the swing), widths of complete
 * high pulses (wmax / wmin, samples), the narrowest glitch (a pulse of either polarity at most a quarter as wide as both neighbours, or a single
 * sample sticking out by half the swing: width 1), runts (excursion above 25 % of the swing that stays below runt_pct %). Swing < 12 counts = no edges. */
static void analyze(const signed char *s, int runt_pct, struct an *a)
{
    static unsigned hist[256];
    for (int i = 0; i < 256; i++) hist[i] = 0;
    int vmin = 127, vmax = -128;
    for (int i = 0; i < NSAMP; i++) { int v = s[i]; hist[v + 128]++; if (v < vmin) vmin = v; if (v > vmax) vmax = v; }
    unsigned lim = NSAMP / 50, acc = 0;
    int lo = 0, hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { hi = i; break; } }
    lo -= 128; hi -= 128;
    a->span = hi - lo; a->nedges = 0; a->wmax = a->wmin = a->glitch_w = a->nrunt = 0; a->vmax = vmax; a->vmin = vmin;
    int span = a->span, flat = span < 12;
    int T = span / 2 < 20 ? 20 : span / 2;
    int mid = (lo + hi) / 2, hyst = span / 8 + 1;
    int lowthr = lo + span * 25 / 100, peakthr = lo + span * runt_pct / 100;
    int st = -1, start = 0, pol0 = 0, nph = 0;
    int ex_on = 0, ex_start = 0, ex_peak = 0, ex_ok = 0;
    for (int i = 0; i < NSAMP; i++) {
        int v = s[i];
        if (i > 0 && i < NSAMP - 1) {
            int d1 = v - s[i - 1], d2 = v - s[i + 1];
            if ((d1 >= T && d2 >= T) || (d1 <= -T && d2 <= -T)) a->glitch_w = 1;
        }
        if (flat) continue;
        int ns = v >= mid + hyst ? 1 : v <= mid - hyst ? 0 : st;
        if (ns != st) {
            if (st >= 0) { if (nph < MAXPH) ph_w[nph] = (short)(i - start); nph++; }
            else pol0 = ns;
            start = i; st = ns;
        }
        if (v <= lowthr) {
            if (ex_on && i - ex_start >= 2 && ex_peak < peakthr) a->nrunt++;
            ex_on = 0; ex_ok = 1;
        } else if (ex_ok) {
            if (!ex_on) { ex_on = 1; ex_start = i; ex_peak = v; }
            else if (v > ex_peak) ex_peak = v;
        }
    }
    a->nedges = nph;
    int np = nph < MAXPH ? nph : MAXPH;
    for (int k = 1; k < np; k++) {  /* phase 0 began before the record, the last one ends after it: not complete */
        int w = ph_w[k], pol = pol0 ^ (k & 1);
        int prev = ph_w[k - 1], next = k + 1 < np ? ph_w[k + 1] : (k + 1 < nph ? 0x7FFF : NSAMP - start);
        if (pol) { if (!a->wmax || w > a->wmax) a->wmax = w; if (!a->wmin || w < a->wmin) a->wmin = w; }
        if (w * 4 <= prev && w * 4 <= next && (!a->glitch_w || w < a->glitch_w)) a->glitch_w = w;
    }
}

static unsigned diff_score(const signed char *a, const signed char *b)
{
    unsigned mx = 0;
    for (int i = 1; i < NSAMP - 1; i++) {
        int v = a[i], d = v - b[i], e = v - b[i - 1], f = v - b[i + 1];
        if (d < 0) d = -d;
        if (e < 0) e = -e;
        if (f < 0) f = -f;
        if (e < d) d = e;
        if (f < d) d = f;
        if ((unsigned)d > mx) mx = (unsigned)d;
    }
    return mx;
}

static struct { int type, chan; unsigned thr; int state; unsigned seq0, seq1, cur; } sr;
static int s_type = SR_WIDER, s_chan;
static unsigned s_thr = 50000;

static int thr_ok(int type, unsigned thr)
{
    int t = (int)thr;
    switch (type) {
    case SR_WIDER: case SR_NARROWER: case SR_GLITCH: return thr >= PULSE_MIN_NS && thr <= PULSE_MAX_NS;
    case SR_RUNT: return t >= 10 && t <= 99;
    case SR_EDGES: return t >= 1 && t <= 4000;
    case SR_LEVEL: return t >= -127 && t <= 127;
    case SR_DIFFER: return t >= 1 && t <= 254;
    case SR_BUS: return busview_search_ready();
    }
    return 0;
}

/* width in samples x sample period in ns, saturated at 2^32 - 1 (4064 samples at 200 ms per sample are 813 s and would wrap in 32 bit). The largest threshold is 4 s. */
static unsigned width_ns(int w, unsigned period)
{
    unsigned long long v = (unsigned long long)(unsigned)w * period;
    return v > 0xFFFFFFFFULL ? 0xFFFFFFFFu : (unsigned)v;
}

/* one record; prev = the record before it (or 0); score: width in ns / count / counts */
static int test_rec(int type, int chan, unsigned thr, const signed char *s, const signed char *s2, unsigned period, const signed char *prev, unsigned *score)
{
    struct an a;
    *score = 0;
    if (type == SR_BUS) return busview_search_rec(s, s2, period, score);
    if (type == SR_LEVEL) {
        int t = (int)thr, mx = -128, mn = 127;
        for (int i = 0; i < NSAMP; i++) { int v = s[i]; if (v > mx) mx = v; if (v < mn) mn = v; }
        *score = (unsigned)(t >= 0 ? mx : -mn);
        return t >= 0 ? mx >= t : mn <= t;
    }
    if (type == SR_DIFFER) {
        if (!prev) return 0;
        *score = diff_score(s, prev);
        return *score >= thr;
    }
    analyze(s, type == SR_RUNT ? (int)thr : 70, &a);
    (void)chan;
    switch (type) {
    case SR_WIDER: *score = width_ns(a.wmax, period); return a.wmax && *score > thr;
    case SR_NARROWER: *score = width_ns(a.wmin, period); return a.wmin && *score < thr;
    case SR_GLITCH: *score = width_ns(a.glitch_w, period); return a.glitch_w && *score <= thr;
    case SR_RUNT: *score = (unsigned)a.nrunt; return a.nrunt > 0;
    case SR_EDGES: *score = (unsigned)a.nedges; return (unsigned)a.nedges > thr;
    }
    return 0;
}

int hist_search_start(int type, int chan, unsigned thr, int incl_cur, int *cur_hit, unsigned *cur_score)
{
    if (type < 0 || type >= NSR || chan < 0 || chan > 1 || !thr_ok(type, thr)) return 1;
    clear_hits();
    sr.type = type; sr.chan = chan; sr.thr = thr;
    sr.seq0 = oldest(); sr.seq1 = h_total; sr.cur = sr.seq0;
    sr.state = sr.seq1 > sr.seq0 ? 1 : 2;
    if (cur_hit) {
        *cur_hit = 0; *cur_score = 0;
        if (incl_cur && rec.valid) {
            unsigned period = sample_period_ns(hist_disp_tb());
            *cur_hit = test_rec(type, chan, thr, type == SR_BUS ? rec.ch[0] : rec.ch[chan], rec.ch[1], period, 0, cur_score);
        }
    }
    return 0;
}

int hist_search_step(unsigned nmax, unsigned budget_us)
{
    if (sr.state != 1) return sr.state;
    unsigned t0 = (unsigned)os_now_us();
    for (unsigned k = 0; k < nmax && sr.cur < sr.seq1; k++) {
        unsigned seq = sr.cur++;
        if (seq >= oldest()) {
            unsigned slot = seq % HIST_N;
            const signed char *prev = 0;
            if (seq > oldest()) {
                const struct hmeta *pm = &hmeta_[(seq - 1) % HIST_N];
                if (pm->tb == hmeta_[slot].tb) prev = hdata[(seq - 1) % HIST_N][sr.chan];
            }
            unsigned sc;
            int hit = test_rec(sr.type, sr.chan, sr.thr, hdata[slot][sr.type == SR_BUS ? 0 : sr.chan], hdata[slot][1], hmeta_[slot].period_ns, prev, &sc);
            hhit[slot] = (unsigned char)hit;
            hscore[slot] = sc;
        }
        if (budget_us && (unsigned)os_now_us() - t0 > budget_us) break;
    }
    if (sr.cur >= sr.seq1) sr.state = 2;
    return sr.state;
}

int hist_search_state(void) { return sr.state; }
int hist_search_type(void) { return sr.type; }
void hist_search_cancel(void)
{
    sr.state = 0;
    clear_hits();
}
void hist_search_progress(unsigned *done, unsigned *total) { *done = sr.cur - sr.seq0; *total = sr.seq1 - sr.seq0; }

int hist_hit(int pos, unsigned *score)
{
    if (pos < 1 || pos > hist_count()) return 0;
    if (pos <= npool) { if (score) *score = pscore[pord[pos - 1]]; return phit[pord[pos - 1]]; }
    unsigned slot = slot_of(pos);
    if (score) *score = hscore[slot];
    return hhit[slot];
}

int hist_hits(void)
{
    int n = hist_count(), h = 0;
    for (int p = 1; p <= n; p++) h += hist_hit(p, 0);
    return h;
}

int hist_best(int *pos, unsigned *score)
{
    int n = hist_count(), found = 0;
    unsigned bs = 0;
    for (int p = 1; p <= n; p++) {
        unsigned sc;
        if (!hist_hit(p, &sc)) continue;
        if (!found || (sr.type == SR_NARROWER ? sc < bs : sc > bs)) { found = 1; bs = sc; *pos = p; }
    }
    *score = bs;
    return found;
}

int hist_search_list(int first, int max, unsigned short *out)
{
    int n = hist_count(), k = 0, h = 0;
    for (int p = 1; p <= n && k < max; p++) {
        if (!hist_hit(p, 0)) continue;
        if (h++ >= first) out[k++] = (unsigned short)p;
    }
    return k;
}

int hist_search_jump(int dir)
{
    int n = hist_count(), cur = view ? view : n + 1, found = 0;
    if (dir == 0) { for (int p = cur + 1; p <= n && !found; p++) if (hist_hit(p, 0)) found = p; }
    else for (int p = cur - 1; p >= 1 && !found; p--) if (hist_hit(p, 0)) found = p;
    if (found) hist_goto(found);
    return found;
}

void hist_clear(void)
{
    hist_leave();
    h_base = h_total;
    sr.state = 0;
    clear_hits();
    npool = 0;  /* the pins go, too */
    for (int i = 0; i < PIN_N; i++) pused[i] = 0;
    for (int i = 0; i < HIST_N; i++) { hpin[i] = 0; hfail[i] = 0; }
}

static const char *const sr_names[NSR] = {"Wider", "Narrower", "Glitch", "Runt", "Edges >", "Level", "Differs", "Bus data"};
const char *hist_srch_name(int type) { return type >= 0 && type < NSR ? sr_names[type] : "?"; }
int hist_srch_type(void) { return s_type; }
int hist_srch_chan(void) { return s_chan; }
unsigned hist_srch_thr(void) { return s_thr; }
void hist_srch_toggle_chan(void) { s_chan = !s_chan; }

void hist_srch_set_type(int t)
{
    static const unsigned def[NSR] = {50000, 10000, 5000, 70, 8, 50, 20, 0};
    s_type = t < 0 || t >= NSR ? 0 : t;
    s_thr = def[s_type];
}

void hist_srch_step_thr(int dir)
{
    int t = (int)s_thr;
    switch (s_type) {
    case SR_WIDER: case SR_NARROWER: case SR_GLITCH: s_thr = time_step(s_thr, dir); return;
    case SR_RUNT: t += 5 * dir; if (t < 10) t = 10; if (t > 95) t = 95; break;
    case SR_EDGES: t += dir * (t < 10 ? 1 : t < 50 ? 5 : 10); if (t < 1) t = 1; if (t > 4000) t = 4000; break;
    case SR_LEVEL: t += 5 * dir; if (t < -125) t = -125; if (t > 125) t = 125; break;
    case SR_DIFFER: t += 5 * dir; if (t < 5) t = 5; if (t > 250) t = 250; break;
    case SR_BUS: busview_query_step(dir); return;
    }
    s_thr = (unsigned)t;
}

void hist_srch_thr_text(char *out)
{
    char *p = out;
    int t = (int)s_thr;
    switch (s_type) {
    case SR_WIDER: case SR_NARROWER: case SR_GLITCH: p = put_time_ns(p, s_thr); break;
    case SR_RUNT: p = put_uint(p, (unsigned)t); p = put_str(p, " %"); break;
    case SR_EDGES: p = put_uint(p, (unsigned)t); break;
    case SR_LEVEL: *p++ = t < 0 ? '-' : '+'; p = put_fixed(p, (unsigned long long)(t < 0 ? -t : t) * 4, 2); p = put_str(p, " V"); break;
    case SR_DIFFER: p = put_fixed(p, (unsigned long long)t * 4, 2); p = put_str(p, " V"); break;
    case SR_BUS: p = busview_query_text(p); break;
    }
    *p = 0;
}

void hist_srch_run(void)
{
    int r = hist_search_start(s_type, s_chan, s_thr, 0, 0, 0);
    if (r) { notice(s_type == SR_BUS ? "search: set FIND on the page Bus and let the view find a bus" : "search: bad threshold"); return; }
    if (!hist_count()) { notice("search: history is empty"); return; }
    notice("search ...");
}

/* live software trigger (stop on match / count): every new record of the run mode is tested with test_rec() (same semantics as the search).
 * If the test costs more than 1/5 of the record interval only every n-th record is tested; the records in between are a blind time
 * (counted in `skipped`, shown on the card). A hit is always stored in the ring; stop mode then stops the acquisition, count mode goes on
 * and keeps the last HL_N hit records in a list of its own. */
#define HL_N 32
static struct hl_ent { signed char d[2][NSAMP] __attribute__((aligned(8))); struct hmeta m; unsigned score; } hl[HL_N];
static unsigned hl_total;
static signed char lv_prev[NSAMP] __attribute__((aligned(8)));
static struct {
    int mode, state, type, chan, min_n, nth, skip_left, prev_ok, prev_tb;
    unsigned thr, checked, hits, skipped, t0, t_end, pause_t, cost_us, last_score, card_ms;
} lv = {.min_n = 1, .nth = 1};

static unsigned lv_elapsed(void)
{
    unsigned end = lv.state == 2 ? lv.t_end : lv.pause_t ? lv.pause_t : os_now_ms();
    return end - lv.t0;
}
static unsigned lv_rate(void)
{
    unsigned e = lv_elapsed();
    return e ? (unsigned)((unsigned long long)lv.hits * 100000ULL / e) : 0;
}

static int live_check(unsigned *score)
{
    *score = 0;
    if (!lv.mode || lv.state != 1) return 0;
    if (autodet_state() == 1 || autoset_running) return 0;  /* DETECT / autoset change settings record by record */
    if (lv.skip_left > 0) { lv.skip_left--; lv.skipped++; return 0; }
    unsigned t0 = (unsigned)os_now_us();
    const signed char *prev = 0;
    if (lv.type == SR_DIFFER && lv.prev_ok && lv.prev_tb == cfg.tb) prev = lv_prev;
    int hit = test_rec(lv.type, lv.chan, lv.thr, lv.type == SR_BUS ? rec.ch[0] : rec.ch[lv.chan], rec.ch[1], sample_period_ns(cfg.tb), prev, score);
    if (lv.type == SR_DIFFER) { copy_words(lv_prev, rec.ch[lv.chan], NSAMP / 4); lv.prev_ok = 1; lv.prev_tb = cfg.tb; }
    lv.checked++;
    unsigned dt = (unsigned)os_now_us() - t0;
    lv.cost_us = lv.cost_us ? (lv.cost_us * 3 + dt) / 4 : dt;
    unsigned need = 1;
    if (dead.interval_us) need = (lv.cost_us * 5 + dead.interval_us - 1) / dead.interval_us;
    if (need < 1) need = 1;
    if (need > 64) need = 64;
    lv.nth = (int)need < lv.min_n ? lv.min_n : (int)need;
    lv.skip_left = lv.nth - 1;
    return hit;
}

static const char *const lv_names[NSR] = {"wider", "narrower", "glitch", "runt", "edges", "level", "differs", "bus"};

static char *put_score(char *p, int type, int neg, unsigned sc)
{
    switch (type) {
    case SR_WIDER: case SR_NARROWER: case SR_GLITCH: return put_time_ns(p, sc);
    case SR_RUNT: p = put_str(p, "x"); return put_uint(p, sc);
    case SR_EDGES: return put_uint(p, sc);
    case SR_LEVEL: *p++ = neg ? '-' : '+'; p = put_fixed(p, (unsigned long long)sc * 4, 2); return put_str(p, " V");
    case SR_DIFFER: p = put_fixed(p, (unsigned long long)sc * 4, 2); return put_str(p, " V");
    case SR_BUS: p = put_uint(p, sc); return put_str(p, sc == 1 ? " event" : " events");
    }
    return p;
}

static char *put_nth(char *p, int n, int shortform)
{
    if (n <= 1) return put_str(p, shortform ? "all records" : "every record is checked");
    p = put_str(p, shortform ? "every " : "checks every "); p = put_uint(p, (unsigned)n);
    int u = n % 100 >= 11 && n % 100 <= 13 ? 0 : n % 10;
    p = put_str(p, u == 1 ? "st" : u == 2 ? "nd" : u == 3 ? "rd" : "th");
    return shortform ? p : put_str(p, " record");
}

static void live_card(int final)
{
    if (autodet_state() == 1) return;
    char t[40], l1[48], l2[48], *p = t;
    int neg = lv.type == SR_LEVEL && (int)lv.thr < 0;
    if (lv.state == 2) { p = put_str(p, "MATCH: "); p = put_str(p, lv_names[lv.type]); *p++ = ' '; p = put_score(p, lv.type, neg, lv.last_score); }
    else if (lv.mode == 2) { p = put_str(p, "COUNT: "); p = put_str(p, lv_names[lv.type]); p = put_str(p, " "); p = put_uint(p, lv.hits); p = put_str(p, lv.hits == 1 ? " hit" : " hits"); }
    else { p = put_str(p, "SW trigger: "); p = put_str(p, lv_names[lv.type]); p = put_str(p, " ..."); }
    *p = 0;
    p = put_str(l1, "checked "); p = put_uint(p, lv.checked); p = put_str(p, " rec, "); p = put_fixed(p, lv_elapsed() / 100, 1); p = put_str(p, " s since start"); *p = 0;
    p = l2;
    if (lv.mode == 2) {
        p = put_fixed(p, lv_rate(), 2); p = put_str(p, "/s, list "); p = put_uint(p, hl_total < HL_N ? hl_total : HL_N); p = put_str(p, ", ");
        p = put_nth(p, lv.nth, 1);
    } else p = put_nth(p, lv.nth, 0);
    *p = 0;
    ui_set_card(t, l1, l2, lv.state == 2 || lv.mode == 2 ? 2 : 0, final ? 600 : 3);
}

static struct hl_ent *hl_push(int slot, unsigned score)
{
    struct hl_ent *e = &hl[hl_total % HL_N];
    copy_words(e->d, rec.ch, 2 * NSAMP / 4);
    fill_meta(&e->m, slot >= 0 ? hmeta_[slot].idx : h_total);
    e->score = score;
    hl_total++;
    return e;
}

static void live_hit(int slot, unsigned score)
{
    lv.hits++; lv.last_score = score;
    snd_tick();
    if (slot >= 0) { hhit[slot] = 1; hscore[slot] = score; if (auto_pin & 1) pin_slot((unsigned)slot, PINR_HIT); }
    hl_push(slot, score);
    if (lv.mode == 1) {
        lv.state = 2; lv.t_end = os_now_ms();
        otd_set_mode(MODE_STOP);
        live_card(1);
        char t[40], *p = put_str(t, "MATCH: ");
        p = put_str(p, lv_names[lv.type]); *p++ = ' '; p = put_score(p, lv.type, lv.type == SR_LEVEL && (int)lv.thr < 0, score); *p = 0;
        notice(t);
    }
}

int hist_live_set(int mode, int type, int chan, unsigned thr, int min_n)
{
    if (mode < 0 || mode > 2) return 1;
    if (mode) {
        if (type < 0 || type >= NSR || chan < 0 || chan > 1 || !thr_ok(type, thr) || min_n < 0 || min_n > 64) return 1;
        lv.type = type; lv.chan = chan; lv.thr = thr; lv.min_n = min_n < 1 ? 1 : min_n;
        lv.checked = lv.hits = lv.skipped = lv.last_score = 0;
        lv.t0 = os_now_ms(); lv.t_end = lv.pause_t = 0; lv.cost_us = 0;
        lv.nth = lv.min_n; lv.skip_left = 0; lv.prev_ok = 0;
        hl_total = 0;
        lv.state = 1; lv.mode = mode;
        live_card(0); lv.card_ms = os_now_ms();
    } else if (lv.mode) {
        lv.mode = 0; lv.state = 0;
        ui_set_card("", "", "", 0, 0);
    }
    return 0;
}

void hist_live_rearm(void)                                      /* RUN pressed after a stop on match: watch again */
{
    if (lv.mode && lv.state == 2) hist_live_set(lv.mode, lv.type, lv.chan, lv.thr, lv.min_n);
}

void hist_live_info(struct live_info *o)
{
    o->mode = lv.mode; o->state = lv.state; o->type = lv.type; o->chan = lv.chan; o->nth = lv.nth; o->min_n = lv.min_n;
    o->thr = lv.thr; o->checked = lv.checked; o->hits = lv.hits; o->skipped = lv.skipped; o->elapsed_ms = lv_elapsed();
    o->rate_x100 = lv_rate(); o->last_score = lv.last_score; o->nlist = hl_total < HL_N ? (int)hl_total : HL_N;
    o->cost_us = lv.cost_us;
}

static struct hl_ent *hl_at(int k)
{
    int n = hl_total < HL_N ? (int)hl_total : HL_N;
    return k >= 1 && k <= n ? &hl[(hl_total - (unsigned)n + (unsigned)k - 1) % HL_N] : 0;
}
const struct hmeta *hist_live_meta(int k, unsigned *score) { struct hl_ent *e = hl_at(k); if (!e) return 0; if (score) *score = e->score; return &e->m; }
const signed char *hist_live_samples(int k, int ch) { struct hl_ent *e = hl_at(k); return e && (ch == 0 || ch == 1) ? e->d[ch] : 0; }
void hist_live_clear(void) { lv.checked = lv.hits = lv.skipped = 0; lv.t0 = os_now_ms(); lv.t_end = 0; lv.pause_t = 0; hl_total = 0; if (lv.mode) lv.state = 1; }

int hist_live_mode(void) { return lv.mode; }
int hist_live_min_n(void) { return lv.min_n; }
void hist_live_set_min_n(int n) { lv.min_n = n < 1 ? 1 : n > 64 ? 64 : n; if (lv.nth < lv.min_n) lv.nth = lv.min_n; }

/* menu: LIVE cycles off -> stop -> count with the condition of the Search page */
void hist_live_cycle(void)
{
    int m = (lv.mode + 1) % 3;
    if (hist_live_set(m, s_type, s_chan, s_thr, lv.min_n)) notice("live: bad threshold");
    else notice(m == 0 ? "live trigger off" : m == 1 ? "live: stop on match" : "live: count matches");
}

static void live_poll(void)
{
    if (!lv.mode) return;
    unsigned now = os_now_ms();
    if (lv.state == 1) {
        if (cfg.mode != MODE_RUN) { if (!lv.pause_t) lv.pause_t = now ? now : 1; }
        else if (lv.pause_t) { lv.t0 += now - lv.pause_t; lv.pause_t = 0; }
        if (cfg.mode == MODE_RUN && now - lv.card_ms >= 250) { lv.card_ms = now; live_card(0); }
    }
}

static int announced = 1;

void hist_poll(void)
{
    live_poll();
    if (sr.state == 1) {
        announced = 0;
        hist_search_step(64, 4000);
    }
    if (sr.state == 2 && !announced) {
        announced = 1;
        char t[48], *p = put_str(t, "search: ");
        int h = hist_hits();
        p = put_uint(p, (unsigned)h);
        p = put_str(p, h == 1 ? " match" : " matches");
        *p = 0;
        notice(t);
    }
}

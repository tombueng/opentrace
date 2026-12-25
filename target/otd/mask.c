/* Mask test (pass / fail): a tolerance band around one reference curve (ref.c).
 *
 * A sample passes if it lies between (lowest reference value in the window +-y samples) - x counts and (highest) + x counts
 * (1 count = 40 mV at 1 V/div, 25 counts per division). The band is computed once (sliding window min / max, O(n)).
 * Only the visible window (3200 samples) is tested; a record without trigger is tested too (a signal that stops fails).
 *
 * If a test costs more than 1/5 of the record interval, only every n-th record is tested (the rest count as skipped).
 * Records of another time base than the reference are not tested. Actions on a fail: count, stop, log
 * (/own/log/mask.csv, flushed every 10 s, at most 256 KB to limit flash wear). */
#include "otd.h"

#define MW 3200                                 /* visible window: samples CENTER - 1600 .. CENTER + 1599 */
#define MS (CENTER - 1600)
#define LOG_MAX_DEFAULT 262144u

static struct {
    int on, state, slot, chan, x, y, action, min_n, max_out, nth, skip_left, env_ok, tb_ok;
    unsigned pass, fail, skipped, notb, cost_us, last_dev, last_ms, last_seq, card_ms, fch, first, nviol, last_viol, max_viol;
    int card_shown;
} m = {.chan = 3, .x = 4, .y = 4, .min_n = 1, .max_out = 4, .nth = 1};

static signed char elo[2][MW], ehi[2][MW];

/* the band */
static short dq[NSAMP];

/* window [s - y, s + y] of the reference around every sample s of the visible window: minimum (ismax 0) or maximum */
static void slide(const signed char *r, int y, signed char *out, int ismax)
{
    int head = 0, tail = 0, next = MS - y;
    if (next < 0) next = 0;
    for (int i = 0; i < MW; i++) {
        int s = MS + i, hi = s + y, lo = s - y;
        if (hi > NSAMP - 1) hi = NSAMP - 1;
        if (lo < 0) lo = 0;
        while (next <= hi) {
            int v = r[next];
            while (tail > head && (ismax ? r[dq[tail - 1]] <= v : r[dq[tail - 1]] >= v)) tail--;
            dq[tail++] = (short)next;
            next++;
        }
        while (dq[head] < lo) head++;
        out[i] = r[dq[head]];
    }
}

static int env_build(void)
{
    m.env_ok = 0;
    if (!ref_samples(m.slot, 0)) return 0;
    for (int c = 0; c < 2; c++) {
        const signed char *r = ref_samples(m.slot, c);
        slide(r, m.y, elo[c], 0);
        slide(r, m.y, ehi[c], 1);
        for (int i = 0; i < MW; i++) {
            int lo = elo[c][i] - m.x, hi = ehi[c][i] + m.x;
            elo[c][i] = (signed char)(lo < -128 ? -128 : lo);
            ehi[c][i] = (signed char)(hi > 127 ? 127 : hi);
        }
    }
    m.env_ok = 1;
    return 1;
}

/* the log /own/log/mask.csv */
static char mbuf[2048];
static int mpend, mrows_pend, mlog_cfg;
static unsigned mrows, mdropped, mlast_flush, mflush_ms = 10000, mmax = LOG_MAX_DEFAULT;
static const char mheader[] = "t_ms,rec_seq,fail_no,chan,first_sample,dev_counts,violations\n";

static void mlog_init(void)
{
    if (mlog_cfg) return;
    mlog_cfg = 1;
    const char *e;
    if ((e = os_getenv("OTD_MASK_FLUSH_MS")) && parse_uint(e) >= 20) mflush_ms = parse_uint(e);
    if ((e = os_getenv("OTD_MASK_MAX")) && parse_uint(e) >= 256) mmax = parse_uint(e);
    mlast_flush = os_now_ms();
}

static void mlog_flush(void)
{
    if (!mpend) return;
    mlog_init();
    os_mkdir(os_data_path(2));
    long size = os_file_size(os_data_path(4));
    if (size < 0) size = 0;
    unsigned hdr = size == 0 ? (unsigned)sizeof mheader - 1 : 0;
    if ((unsigned long)size + hdr + (unsigned)mpend > mmax) {                   /* never grow past the limit: rows that do not fit are dropped */
        long room = (long)mmax - size - (long)hdr;
        int keep = 0, kept_rows = 0;
        for (int i = 0; i < mpend && i < room; i++) if (mbuf[i] == '\n') { keep = i + 1; kept_rows++; }
        mdropped += (unsigned)(mrows_pend - kept_rows);
        mpend = keep; mrows_pend = kept_rows;
        if (!mpend) return;
    }
    long fd = os_open(os_data_path(4), OS_WR_APPEND, 0644);
    if (fd < 0) return;                                                         /* rows stay in RAM, next flush retries */
    long w = hdr ? os_write(fd, mheader, (long)hdr) : 0;
    if (!hdr || w == (long)hdr) w = os_write(fd, mbuf, mpend);
    else w = -1;
    os_close(fd);
    if (w == mpend) { mpend = 0; mrows_pend = 0; return; }
    if (w > 0) { for (long i = w; i < mpend; i++) mbuf[i - w] = mbuf[i]; mpend -= (int)w; }
}

static void mlog_row(void)
{
    mlog_init();
    if (mpend + 100 > (int)sizeof mbuf) { mdropped++; return; }
    char *p = mbuf + mpend;
    p = put_uint(p, m.last_ms); *p++ = ',';
    p = put_uint(p, m.last_seq); *p++ = ',';
    p = put_uint(p, m.fail); *p++ = ',';
    p = put_uint(p, m.fch + 1); *p++ = ',';
    p = put_ll(p, (long long)m.first - CENTER); *p++ = ',';
    p = put_uint(p, m.last_dev); *p++ = ',';
    p = put_uint(p, m.nviol); *p++ = '\n';
    mpend = (int)(p - mbuf);
    mrows_pend++;
    mrows++;
}

void mask_flush(void) { mlog_flush(); }

long mask_log_read(unsigned off, unsigned char *buf, long n, unsigned *total)
{
    long file = os_file_size(os_data_path(4));
    if (file < 0) file = 0;
    long tot = file + mpend;
    *total = (unsigned)tot;
    if (off >= (unsigned)tot) return 0;
    if (n > tot - (long)off) n = tot - (long)off;
    long got = 0;
    if ((long)off < file) {
        long k = file - (long)off < n ? file - (long)off : n;
        long r = os_read_at(os_data_path(4), off, buf, k);
        if (r < 0) return -1;
        got = r;
        if (got < k) return got;
    }
    if (got < n) {
        long from = (long)off + got - file;
        for (long i = got; i < n; i++) buf[i] = (unsigned char)mbuf[from + (i - got)];
        got = n;
    }
    return got;
}

/* control */

int mask_set(int slot, int chan, int x, int y, int action, int min_n, int max_out)
{
    if (slot < 0 || slot >= REF_N || chan < 1 || chan > 3 || x < 0 || x > 127 || y < 0 || y > 200 || action < 0 || action > 2 || min_n < 0 || min_n > 64 || max_out < 0 || max_out > 255) return 1;
    if (!ref_samples(slot, 0)) return 2;
    m.slot = slot; m.chan = chan; m.x = x; m.y = y; m.action = action; m.min_n = min_n < 1 ? 1 : min_n; m.max_out = max_out;
    env_build();
    m.on = 1; m.state = 1; m.nth = m.min_n; m.skip_left = 0;
    mask_reset_counters();
    m.card_ms = 0;
    settings_save();
    return 0;
}

void mask_reset_counters(void)
{
    m.pass = m.fail = m.skipped = m.notb = m.cost_us = m.last_dev = m.last_ms = m.last_seq = m.last_viol = m.max_viol = 0;
    if (m.on && m.state == 2) m.state = 1;
}

void mask_clear(void)
{
    if (!m.on) return;
    m.on = 0; m.state = 0;
    if (m.card_shown) { ui_set_card("", "", "", 0, 0); m.card_shown = 0; }
    settings_save();
}

void mask_rearm(void)
{
    if (m.on && m.state == 2) { m.state = 1; m.skip_left = 0; m.card_ms = 0; }
}

void mask_ref_changed(int slot, int gone)
{
    if (!m.on || slot != m.slot) return;
    if (gone) { mask_clear(); notice("mask off: reference changed"); }
    else { env_build(); mask_reset_counters(); }
}

void mask_info_get(struct mask_info *o)
{
    o->on = m.on; o->state = m.state; o->slot = m.slot; o->chan = m.chan; o->x = m.x; o->y = m.y; o->action = m.action;
    o->min_n = m.min_n; o->max_out = m.max_out; o->last_viol = m.last_viol; o->max_viol = m.max_viol; o->nth = m.nth; o->tb_ok = ref_matches(m.slot, cfg.tb);
    o->pass = m.pass; o->fail = m.fail; o->skipped = m.skipped; o->notb = m.notb; o->cost_us = m.cost_us;
    o->last_dev = m.last_dev; o->last_ms = m.last_ms; o->last_seq = m.last_seq;
    unsigned long long tot = (unsigned long long)m.pass + m.fail;
    o->rate_permille = tot ? (unsigned)((unsigned long long)m.fail * 1000ULL / tot) : 0;
    o->log_rows = mrows; o->log_dropped = mdropped; o->log_pending = (unsigned)mpend;
}

/* the test */
/* Samples outside the band, over the tested channels. A single sample outside the band that differs from both neighbours (same side)
 * by more than half the band width is an ADC / read-out spike and is not counted. Fails if more than max_out samples remain.
 * Returns the worst deviation of the counted samples (0 = none); nviol / first / fch describe them. */
static unsigned check_rec(void)
{
    unsigned worst = 0, nviol = 0, first = 0xFFFFFFFFu, chbest = 0;
    for (int c = 0; c < 2; c++) {
        if (!((m.chan >> c) & 1)) continue;
        const signed char *s = rec.ch[c] + MS, *lo = elo[c], *hi = ehi[c];
        unsigned cw = 0;
        for (int i = 0; i < MW; i++) {
            int v = s[i], d = 0;
            if (v < lo[i]) d = lo[i] - v;
            else if (v > hi[i]) d = v - hi[i];
            if (!d) continue;
            int hb = (hi[i] - lo[i]) / 2;
            if (hb < 1) hb = 1;
            int a = i > 0 ? v - s[i - 1] : 0, b = i < MW - 1 ? v - s[i + 1] : 0;
            if (i > 0 && i < MW - 1 && ((a > hb && b > hb) || (a < -hb && b < -hb))) continue;        /* despike */
            nviol++;
            if ((unsigned)d > cw) cw = (unsigned)d;
            if ((unsigned)(MS + i) < first) first = (unsigned)(MS + i);
        }
        if (cw > worst) { worst = cw; chbest = (unsigned)c; }
    }
    m.nviol = nviol; m.first = nviol ? first : 0; m.fch = nviol ? chbest : 0;
    return worst;
}

int mask_check(unsigned *score)
{
    *score = 0;
    if (!m.on || m.state != 1) return 0;
    if (autodet_state() == 1 || autoset_running) return 0;                      /* DETECT and autoset change the settings per record */
    if (!m.env_ok && !env_build()) return 0;
    if (!ref_matches(m.slot, cfg.tb)) { m.notb++; return 0; }
    if (m.skip_left > 0) { m.skip_left--; m.skipped++; return 0; }
    unsigned t0 = (unsigned)os_now_us();
    unsigned worst = check_rec();
    unsigned dt = (unsigned)os_now_us() - t0;
    m.cost_us = m.cost_us ? (m.cost_us * 3 + dt) / 4 : dt;
    unsigned need = 1;
    if (dead.interval_us) need = (m.cost_us * 5 + dead.interval_us - 1) / dead.interval_us;
    if (need < 1) need = 1;
    if (need > 64) need = 64;
    m.nth = (int)need < m.min_n ? m.min_n : (int)need;
    m.skip_left = m.nth - 1;
    m.last_viol = m.nviol;
    if (m.nviol > m.max_viol) m.max_viol = m.nviol;
    if (m.nviol <= (unsigned)m.max_out) { m.pass++; return 0; }
    m.fail++;
    *score = worst;
    return 1;
}

/* card */
static char *put_ordinal(char *p, int n)
{
    p = put_uint(p, (unsigned)n);
    int u = n % 100 >= 11 && n % 100 <= 13 ? 0 : n % 10;
    return put_str(p, u == 1 ? "st" : u == 2 ? "nd" : u == 3 ? "rd" : "th");
}

static void card(int final)
{
    char t[40], l1[48], l2[48], *p = t;
    struct mask_info i;
    mask_info_get(&i);
    int acc = 1;
    p = put_str(p, "MASK R"); p = put_uint(p, (unsigned)i.slot + 1);
    if (i.state == 2) { p = put_str(p, " FAIL: stopped"); acc = 3; }
    else if (!i.tb_ok) { p = put_str(p, ": time base differs"); acc = 2; }
    else if (i.fail) { p = put_str(p, ": FAIL "); p = put_fixed(p, i.rate_permille, 1); p = put_str(p, " %"); acc = 2; }
    else { p = put_str(p, ": PASS"); }
    *p = 0;
    p = put_str(l1, "pass "); p = put_uint(p, i.pass); p = put_str(p, ", fail "); p = put_uint(p, i.fail);
    if (i.tb_ok && i.pass + i.fail) { p = put_str(p, " ("); p = put_fixed(p, i.rate_permille, 1); p = put_str(p, " %)"); }
    *p = 0;
    p = l2;
    if (!i.tb_ok) { p = put_str(p, "not tested: "); p = put_uint(p, i.notb); p = put_str(p, " records"); }
    else if (i.nth > 1) { p = put_str(p, "checks every "); p = put_ordinal(p, i.nth); p = put_str(p, " record"); }
    else { p = put_str(p, "all records, +-"); p = put_uint(p, (unsigned)i.x); p = put_str(p, " cnt +-"); p = put_uint(p, (unsigned)i.y); p = put_str(p, " smp"); }
    *p = 0;
    ui_set_card(t, l1, l2, acc, final ? 600 : 3);
    m.card_shown = 1;
}

void mask_fail(int slot, unsigned score)
{
    m.last_ms = os_now_ms(); m.last_seq = rec_seq; m.last_dev = score;
    snd_tick();
    hist_mark_fail(slot, score);
    if (m.action == MA_LOG) mlog_row();
    if (m.action == MA_STOP) {
        snd_alarm();
        m.state = 2;
        otd_set_mode(MODE_STOP);
        card(1);
        char t[48], *p = put_str(t, "MASK FAIL: ");
        p = put_uint(p, score); p = put_str(p, " cnt outside");
        *p = 0;
        notice(t);
    }
}

void mask_poll(void)
{
    unsigned now = os_now_ms();
    if (mpend) {
        mlog_init();
        if (now - mlast_flush >= mflush_ms || mpend > (int)sizeof mbuf - 400) { mlast_flush = now; mlog_flush(); }
    }
    if (!m.on || m.state != 1 || cfg.mode != MODE_RUN) return;
    if (now - m.card_ms < 250) return;
    m.card_ms = now ? now : 1;
    if (autodet_state() == 1 || hist_live_mode()) return;                       /* detection and software trigger own the card meanwhile */
    card(0);
}

/* menu */
void mask_menu(int what)
{
    static const int xs[] = {1, 2, 3, 4, 6, 8, 12, 16, 25};
    static const int ys[] = {0, 1, 2, 4, 8, 16, 32, 64};
    switch (what) {
    case 0:                                                                     /* on / off */
        if (m.on) { mask_clear(); notice("mask off"); }
        else {
            int r = mask_set(m.slot, m.chan, m.x, m.y, m.action, m.min_n, m.max_out);
            if (r == 2) notice("mask: this reference is empty");
            else if (r) notice("mask: bad setting");
            else notice("mask test on");
        }
        return;
    case 1: m.slot = (m.slot + 1) % REF_N; break;
    case 2: { int k = 0; for (int j = 0; j < 9; j++) if (xs[j] <= m.x) k = j + 1; m.x = xs[k % 9]; break; }
    case 3: { int k = 0; for (int j = 0; j < 8; j++) if (ys[j] <= m.y) k = j + 1; m.y = ys[k % 8]; break; }
    case 4: m.action = (m.action + 1) % 3; break;
    case 5: m.chan = m.chan % 3 + 1; break;
    case 6: { static const int os_[] = {0, 1, 2, 4, 8, 16, 32}; int k = 0; for (int j = 0; j < 7; j++) if (os_[j] <= m.max_out) k = j + 1; m.max_out = os_[k % 7]; break; }
    }
    if (m.on) { if (mask_set(m.slot, m.chan, m.x, m.y, m.action, m.min_n, m.max_out)) mask_clear(); }
    else settings_save();
}

/* settings.cfg: mask, msl, mch, mx, my, mact, mmin, mout */
static struct { int on, slot, chan, x, y, act, min, out; } ld = {0, 0, 3, 4, 4, 0, 1, 4};

void mask_load_kv(const char *key, unsigned v)
{
    if (str_eq(key, "mask")) ld.on = v != 0;
    else if (str_eq(key, "msl") && v < REF_N) ld.slot = (int)v;
    else if (str_eq(key, "mch") && v >= 1 && v <= 3) ld.chan = (int)v;
    else if (str_eq(key, "mx") && v <= 127) ld.x = (int)v;
    else if (str_eq(key, "my") && v <= 200) ld.y = (int)v;
    else if (str_eq(key, "mact") && v <= 2) ld.act = (int)v;
    else if (str_eq(key, "mmin") && v <= 64) ld.min = (int)v;
    else if (str_eq(key, "mout") && v <= 255) ld.out = (int)v;
}

void mask_load_done(void)
{
    m.slot = ld.slot; m.chan = ld.chan; m.x = ld.x; m.y = ld.y; m.action = ld.act; m.min_n = ld.min < 1 ? 1 : ld.min; m.max_out = ld.out;
    if (ld.on) mask_set(m.slot, m.chan, m.x, m.y, m.action, m.min_n, m.max_out);
}

/* busgold.c: search condition and "golden bus" of the bus view (docs/bus_view.md sections 12 and 13). No UI, no libc, host testable.
 *
 * Search (bq): one condition over the decoded events: I2C address, data byte, CAN identifier, error, or text (data bytes of one message in a row,
 * case sensitive). bq_scan() marks matching events of an array (shown record, stored record or stream).
 *
 * Golden bus (gold): the event list of a good run (the longest gap-free run of complete messages) kept as a reference. gd_compare() pairs every new
 * complete message of the live stream with a reference message (the reference is cyclic; after a gap or at the start the most similar one is taken)
 * and compares event by event: different value or flag = DV_DIFF, event after the end of the reference message = DV_EXTRA, missing event = DV_MISS
 * (on the last event of the message), start or distance outside the tolerance = DV_TIME. A whole message the reference lacks = extra, a reference
 * message the live bus skipped = missing. A message cut by the record (FL_PART) or that may still grow is not compared yet. */
#include "busview.h"

/* search */
struct bus_query bq;

static int is_data(int kind) { return kind == EK_BYTE || kind == EK_DATA || kind == EK_SPI || kind == EK_CAN_DATA || kind == EK_OW_BYTE || kind == EK_LIN_DATA || kind == EK_MB_DATA; }
static int is_err_ev(const struct bq_ev *x) { return (x->flags & (FL_ERR | FL_PAR | FL_FRM | FL_NACK)) != 0 || x->kind == EK_CAN_ERR; }

static int single(const struct bq_ev *x)
{
    switch (bq.kind) {
    case BQ_ADDR: return (x->kind == EK_ADDR && x->v == (bq.v & 0x7F)) || (x->kind == EK_MB_ADDR && x->v == (bq.v & 0xFF));
    case BQ_BYTE: return (is_data(x->kind) || x->kind == EK_OW_ROM) && x->v == (bq.v & 0xFF);
    case BQ_ID: return (x->kind == EK_CAN_ID && x->v == bq.v) || (x->kind == EK_LIN_PID && (x->v & 63) == bq.v);
    case BQ_ERR: return is_err_ev(x);
    }
    return 0;
}

int bq_ready(void) { return bq.kind > BQ_OFF && bq.kind < BQ_N && (bq.kind != BQ_TEXT || bq.tn > 0); }

int bq_scan(const struct bq_ev *e, int n, int from, unsigned char *hit)
{
    int found = 0;
    if (!bq_ready()) return 0;
    for (int i = 0; i < n; i++) {
        if (bq.kind != BQ_TEXT) {
            if (single(&e[i])) { hit[i] = 1; if (i >= from) found++; }
            continue;
        }
        if (!is_data(e[i].kind) || (unsigned char)e[i].v != (unsigned char)bq.text[bq.tn - 1]) continue;
        int j = i, k = bq.tn - 1, idx[BQ_TEXT_MAX], ok = 1;                /* backwards over the data bytes of the same message */
        while (k >= 0) {
            while (j >= 0 && e[j].msg == e[i].msg && !is_data(e[j].kind) && e[j].kind != EK_GAP) j--;
            if (j < 0 || e[j].msg != e[i].msg || !is_data(e[j].kind) || (unsigned char)e[j].v != (unsigned char)bq.text[k]) { ok = 0; break; }
            idx[k] = j; j--; k--;
        }
        if (!ok) continue;
        for (k = 0; k < bq.tn; k++) hit[idx[k]] = 1;
        if (i >= from) found++;
    }
    return found;
}

int bq_model(const struct bv_model *m, unsigned char *hit)
{
    static struct bq_ev a[BV_MAXEV];
    int n = m->n_ev < BV_MAXEV ? m->n_ev : BV_MAXEV;
    for (int i = 0; i < n; i++) { a[i].v = m->ev[i].v; a[i].msg = m->ev[i].msg; a[i].kind = m->ev[i].kind; a[i].flags = m->ev[i].flags; hit[i] = 0; }
    return bq_scan(a, n, 0, hit);
}

/* a record on its own (history search): the number of matching events */
int bq_count_model(const struct bv_model *m)
{
    static unsigned char h[BV_MAXEV];
    return bq_model(m, h);
}

/* first item of the message that holds item lo: a text lies inside one message (the data bytes may be far apart: ACK / CRC events between them), so this is all the context a
 * new item needs */
int bq_context(int lo)
{
    if (lo < 0) lo = 0;
    if (lo >= bst.n) return bst.n;
    while (lo > 0 && bst.it[lo - 1].gmsg == bst.it[lo].gmsg) lo--;
    return lo;
}

/* the stream: items [lo .. n) are scanned (items before lo give the context of a text); a match whose last event is at or after `from` counts.
 * Marks go to bst.it[].hit; returns the number of new matches and the stream time of the newest one (0 if none) */
int bq_stream(int lo, int from, unsigned long long *last_t)
{
    static struct bq_ev a[BS_MAX];
    static unsigned char h[BS_MAX];
    int found = 0;
    if (lo < 0) lo = 0;
    int n = bst.n - lo;
    if (n < 0) n = 0;
    for (int i = 0; i < n; i++) {
        const struct bs_item *t = &bst.it[lo + i];
        a[i].v = t->v; a[i].msg = t->gmsg; a[i].kind = t->kind; a[i].flags = t->flags; h[i] = 0;
    }
    found = bq_scan(a, n, from - lo > 0 ? from - lo : 0, h);
    for (int i = 0; i < n; i++) {
        if (lo + i < from) bst.it[lo + i].hit |= h[i];
        else bst.it[lo + i].hit = h[i];
        if (h[i] && last_t && lo + i >= from) *last_t = bst.it[lo + i].t;
    }
    return found;
}

/* golden bus */
struct gd_ref gold;
struct gd_stat gds;
unsigned char gd_on, gd_tol = 2;                             /* check on / off; tolerance 0 timing not checked, 1..3: 10, 25, 50 % */
static int gd_next = -1, gd_prev_g = -1;
static unsigned gd_from, gd_recs_seen;
static unsigned long long gd_prev_t;
static int gd_prev_ok;
static unsigned gd_work;
static int gd_more_f;
#define GD_WORK_MAX 20000u

#define ERRMASK (FL_ERR | FL_PAR | FL_FRM | FL_NACK | FL_READ | FL_EXT | FL_RTR)

int gd_have(void) { return gold.n > 0; }
int gd_more(void) { return gd_more_f && gd_on && gold.n > 0; }
unsigned gd_total(void) { return gds.diff + gds.extra + gds.miss + gds.time; }
void gd_reset_counts(int from_start)
{
    unsigned char *p = (unsigned char *)&gds;
    for (unsigned i = 0; i < sizeof gds; i++) p[i] = 0;
    gd_next = -1; gd_prev_g = -1; gd_prev_ok = 0; gd_from = from_start || !bst.n ? 0 : bst.it[bst.n - 1].gmsg + 1; gd_recs_seen = bst.recs;
}
void gd_clear(void)
{
    unsigned char *p = (unsigned char *)&gold;
    for (unsigned i = 0; i < sizeof gold; i++) p[i] = 0;
    gd_reset_counts(0);
}

static int msg_end(int a)
{
    unsigned g = bst.it[a].gmsg;
    int b = a + 1;
    while (b < bst.n && bst.it[b].gmsg == g) b++;
    return b;
}

/* may the last message of the stream still grow? I2C / CAN: only a stop / end of frame closes it, other buses: idle behind it */
static int closed_last(int b)
{
    if (bst.open_n) return 0;
    const struct bs_item *l = &bst.it[b - 1];
    if (bst.bus == DK_I2C) return l->kind == EK_STOP;
    if (BV_IS_CAN(bst.bus)) return l->kind == EK_CAN_EOF || l->kind == EK_CAN_ERR;
    unsigned long long rec_end = bst.last_org + (unsigned long long)DET_N * bst.period_ns, e = l->t + l->dur;
    unsigned need = 2u * (l->dur ? l->dur : 1u);
    return rec_end > e && rec_end - e >= need;
}

static int part_of(int a, int b)
{
    for (int i = a; i < b; i++) if (bst.it[i].flags & FL_PART) return 1;
    return 0;
}

/* the longest gap-free run of complete messages of the stream becomes the reference; returns the events, -1 nothing usable, -2 not supported (DMX) */
int gd_capture(void)
{
    if (bst.bus == DK_DMX) return -2;
    int best_a = -1, best_b = -1, run_a = -1, a = 0;
    while (a < bst.n) {
        int b = msg_end(a);
        int ok = (b < bst.n || closed_last(b)) && !part_of(a, b);
        if (!ok) run_a = -1;
        else {
            if (run_a < 0 || bst.it[a].gap) run_a = a;                    /* a gap in front of the message starts a new run */
            if (b - run_a > best_b - best_a) { best_a = run_a; best_b = b; }
        }
        a = b;
    }
    if (best_a < 0) return -1;
    while (best_b - best_a > GD_MAX) best_a = msg_end(best_a);           /* the newest messages that fit */
    if (best_b <= best_a) return -1;
    gd_clear();
    gold.bus = bst.bus; gold.period_ns = bst.period_ns;
    unsigned long long t0 = bst.it[best_a].t;
    unsigned g0 = bst.it[best_a].gmsg;
    int nm = 0;
    unsigned lastg = 0xFFFFFFFFu;
    for (int i = best_a; i < best_b; i++) {
        const struct bs_item *t = &bst.it[i];
        struct gd_item *d = &gold.it[gold.n];
        if (t->gmsg != lastg) { gold.mfirst[nm++] = (unsigned short)gold.n; lastg = t->gmsg; }
        unsigned long long dt = (t->t - t0) / 1000;
        d->t_us = dt > 0xFFFFFFFFull ? 0xFFFFFFFFu : (unsigned)dt;
        d->v = t->v; d->kind = t->kind; d->flags = t->flags & ERRMASK; d->msg = (unsigned short)(nm - 1);
        gold.n++;
    }
    (void)g0;
    gold.nmsg = nm; gold.mfirst[nm] = (unsigned short)gold.n;
    gd_reset_counts(0);
    return gold.n;
}

/* the comparison */
static int ev_eq(const struct bs_item *x, const struct gd_item *y)
{
    if (x->kind != y->kind) return 0;
    if ((x->flags ^ y->flags) & ERRMASK) return 0;
    if (x->kind == EK_OW_RESET) return 1;                                /* the presence length jitters */
    return x->v == y->v;
}

static int gmsg_n(int g) { return gold.mfirst[g + 1] - gold.mfirst[g]; }

/* Do a live message and a reference message belong together? Structural events (start / stop, DLC, CRC, ACK, end of frame) are equal in every frame
 * and do not count: what counts is the data (identifier, address, bytes, pixels). At least half of the data events of the longer one must be equal. */
static int weight(int kind)
{
    switch (kind) {
    case EK_START: case EK_RSTART: case EK_STOP: case EK_CAN_CTRL: case EK_CAN_CRC: case EK_CAN_ACK: case EK_CAN_EOF: case EK_OW_RESET: case EK_LIN_BREAK: case EK_LIN_SYNC: case EK_LIN_CHK: case EK_MB_CRC: return 0;
    }
    return 1;
}
static int related(int a, int b, int g)
{
    int gn = gmsg_n(g), n = b - a, k = n < gn ? n : gn, s = 0, wl = 0, wg = 0;
    gd_work += (unsigned)(n + gn + 2 * k);
    for (int i = 0; i < n; i++) wl += weight(bst.it[a + i].kind);
    for (int i = 0; i < gn; i++) wg += weight(gold.it[gold.mfirst[g] + i].kind);
    for (int i = 0; i < k; i++) if (weight(bst.it[a + i].kind) && ev_eq(&bst.it[a + i], &gold.it[gold.mfirst[g] + i])) s++;
    int wt = wl > wg ? wl : wg;
    if (!wt) {
        for (int i = 0; i < k; i++) if (ev_eq(&bst.it[a + i], &gold.it[gold.mfirst[g] + i])) s++;
        wt = n > gn ? n : gn;
    }
    return s > 0 && s * 2 >= wt ? s : 0;
}
static int best_score(int a, int b, int g)
{
    int gn = gmsg_n(g), n = b - a, k = n < gn ? n : gn, s = 0;
    gd_work += (unsigned)k + 1;
    for (int i = 0; i < k; i++) if (weight(bst.it[a + i].kind) && ev_eq(&bst.it[a + i], &gold.it[gold.mfirst[g] + i])) s++;
    return s;
}

static unsigned tol_pct(void) { return gd_tol == 1 ? 10u : gd_tol == 2 ? 25u : 50u; }

/* one pair: the events are compared, the flags go to the stream items; returns the number of deviations */
static unsigned pair(int a, int b, int g)
{
    unsigned before = gd_total();
    int n = b - a, gn = gmsg_n(g), mf = gold.mfirst[g], k = n < gn ? n : gn;
    unsigned long long t0 = bst.it[a].t;
    long long gt0 = gold.it[mf].t_us, lim0 = 3ll * (long long)bst.period_ns;
    for (int i = 0; i < k; i++) {
        struct bs_item *x = &bst.it[a + i];
        const struct gd_item *y = &gold.it[mf + i];
        if (!ev_eq(x, y)) { x->dev |= DV_DIFF; gds.diff++; }
        else if (gd_tol) {
            long long lo = (long long)(x->t - t0), go = ((long long)y->t_us - gt0) * 1000, d = lo - go;
            if (d < 0) d = -d;
            if (d > go * (long long)tol_pct() / 100 + lim0) { x->dev |= DV_TIME; gds.time++; }
        }
    }
    for (int i = gn; i < n; i++) { bst.it[a + i].dev |= DV_EXTRA; gds.extra++; }
    if (n < gn) { bst.it[b - 1].dev |= DV_MISS; gds.miss += (unsigned)(gn - n); }
    if (gd_tol && gd_prev_ok && g > 0 && gd_prev_g == g - 1 && !bst.it[a].gap) {      /* the distance to the message before */
        long long live = (long long)(t0 - gd_prev_t), ref = ((long long)gold.it[mf].t_us - (long long)gold.it[gold.mfirst[g - 1]].t_us) * 1000, d = live - ref;
        if (d < 0) d = -d;
        if (d > ref * (long long)tol_pct() / 100 + lim0 && !(bst.it[a].dev & DV_TIME)) { bst.it[a].dev |= DV_TIME; gds.time++; }
    }
    gds.msgs++;
    unsigned dv = gd_total() - before;
    if (dv) gds.devmsgs++; else gds.okmsgs++;
    gd_prev_g = g; gd_prev_t = t0; gd_prev_ok = 1;
    gd_next = (g + 1) % gold.nmsg;
    return dv;
}

static void describe(const struct bs_item *x, unsigned flag)
{
    gds.last_kind = x->kind; gds.last_v = x->v; gds.last_what = (unsigned char)flag;
}

unsigned gd_compare(void)
{
    if (!gd_on || gold.n <= 0 || bst.bus != gold.bus || bst.n <= 0) return 0;
    if (bst.recs < gd_recs_seen) { gd_next = -1; gd_prev_ok = 0; gd_from = 0; }       /* the stream started again */
    gd_recs_seen = bst.recs;
    unsigned before = gd_total();
    int a = 0;
    gd_work = 0; gd_more_f = 0;
    while (a < bst.n && bst.it[a].gmsg < gd_from) a++;
    while (a < bst.n) {
        int b = msg_end(a);
        if (!(b < bst.n || closed_last(b))) break;
        if (gd_work > GD_WORK_MAX) { gd_more_f = 1; break; }              /* the slice is used up: the rest follows in the next call (gd_more) */
        gd_from = bst.it[a].gmsg + 1;
        if (part_of(a, b)) { gd_prev_ok = 0; a = b; continue; }
        int n = b - a, nm = gold.nmsg, g, premiss = 0;
        if (bst.it[a].gap) { gd_next = -1; gd_prev_ok = 0; }
        if (gd_next < 0) {                                                 /* no alignment: the most similar message, the first of equals */
            int bs = -1;
            g = 0;
            for (int k = 0; k < nm; k++) { int s = best_score(a, b, k); if (s > bs) { bs = s; g = k; } }
        } else {
            g = gd_next;
            if (!related(a, b, g)) {
                int found = -1;
                for (int d = 1; d <= 3 && d < nm && found < 0; d++) {      /* the live bus skipped reference messages */
                    int g2 = (g + d) % nm;
                    if (related(a, b, g2)) found = d;
                }
                if (found > 0) {
                    for (int d = 0; d < found; d++) gds.miss += (unsigned)gmsg_n((g + d) % nm);
                    bst.it[a].dev |= DV_MISS; premiss = 1; describe(&bst.it[a], DV_MISS);
                    g = (g + found) % nm;
                } else if (b < bst.n && related(b, msg_end(b), g)) {      /* the next live message is the expected one: this one is extra */
                    for (int i = a; i < b; i++) bst.it[i].dev |= DV_EXTRA;
                    gds.extra += (unsigned)n; gds.devmsgs++; gds.msgs++;
                    describe(&bst.it[a], DV_EXTRA);
                    gd_prev_ok = 0;
                    a = b;
                    continue;
                }
            }
        }
        unsigned dv = pair(a, b, g);
        if (premiss && !dv) { gds.devmsgs++; gds.okmsgs--; }
        if (dv) for (int i = a; i < b; i++) if (bst.it[i].dev) { describe(&bst.it[i], bst.it[i].dev & DV_DIFF ? DV_DIFF : bst.it[i].dev & DV_MISS ? DV_MISS : bst.it[i].dev & DV_EXTRA ? DV_EXTRA : DV_TIME); break; }
        a = b;
    }
    return gd_total() - before;
}

/* the file: "OTDG", version, bus, period, n, n x (t_us, v, kind, flags, msg), version 2: + a 32-bit checksum (FNV-1a) of everything before it; version 1 files are still read */
static unsigned fnv(const unsigned char *p, int n)
{
    unsigned h = 2166136261u;
    for (int i = 0; i < n; i++) { h ^= p[i]; h *= 16777619u; }
    return h;
}
static void w32(unsigned char **p, unsigned v) { *(*p)++ = (unsigned char)v; *(*p)++ = (unsigned char)(v >> 8); *(*p)++ = (unsigned char)(v >> 16); *(*p)++ = (unsigned char)(v >> 24); }
static unsigned r32(const unsigned char *p) { return (unsigned)p[0] | (unsigned)p[1] << 8 | (unsigned)p[2] << 16 | (unsigned)p[3] << 24; }

int gd_pack(unsigned char *out, int max)
{
    int need = 12 + gold.n * 12 + 4;
    if (gold.n <= 0 || max < need) return 0;
    unsigned char *p = out;
    *p++ = 'O'; *p++ = 'T'; *p++ = 'D'; *p++ = 'G';
    *p++ = 2; *p++ = (unsigned char)gold.bus; *p++ = (unsigned char)gold.n; *p++ = (unsigned char)(gold.n >> 8);
    w32(&p, gold.period_ns);
    for (int i = 0; i < gold.n; i++) {
        const struct gd_item *d = &gold.it[i];
        w32(&p, d->t_us); w32(&p, d->v);
        *p++ = d->kind; *p++ = d->flags; *p++ = (unsigned char)d->msg; *p++ = (unsigned char)(d->msg >> 8);
    }
    w32(&p, fnv(out, (int)(p - out)));
    return (int)(p - out);
}

int gd_unpack(const unsigned char *in, int n)                           /* 0 ok, else the file is refused (a damaged file never leaves half a reference) */
{
    if (n < 12 || in[0] != 'O' || in[1] != 'T' || in[2] != 'D' || in[3] != 'G' || (in[4] != 1 && in[4] != 2)) return 1;
    int cnt = in[6] | in[7] << 8, bus = in[5];
    if (cnt <= 0 || cnt > GD_MAX || bus <= 0 || !bvd_supported(bus) || bus == DK_DMX || r32(in + 8) == 0) return 1;
    int body = 12 + cnt * 12;
    if (n < body) return 1;
    if (in[4] == 2 && (n < body + 4 || fnv(in, body) != r32(in + body))) return 1;     /* bit errors in the flash */
    static struct gd_ref tmp;
    unsigned char *q = (unsigned char *)&tmp;
    for (unsigned i = 0; i < sizeof tmp; i++) q[i] = 0;
    tmp.bus = bus; tmp.period_ns = r32(in + 8); tmp.n = cnt;
    const unsigned char *p = in + 12;
    int nm = 0, lastmsg = -1;
    for (int i = 0; i < cnt; i++, p += 12) {
        struct gd_item *d = &tmp.it[i];
        d->t_us = r32(p); d->v = r32(p + 4); d->kind = p[8]; d->flags = p[9]; d->msg = (unsigned short)(p[10] | p[11] << 8);
        if (d->kind == EK_NONE || d->kind > EK_GAP) return 1;
        if ((int)d->msg != lastmsg) { if ((int)d->msg != lastmsg + 1 || nm >= GD_MAX) return 1; tmp.mfirst[nm++] = (unsigned short)i; lastmsg = d->msg; }
    }
    tmp.nmsg = nm; tmp.mfirst[nm] = (unsigned short)cnt;
    gold = tmp;
    gd_reset_counts(0);
    return 0;
}

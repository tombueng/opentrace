/* Data stream of the bus view over many records (docs/bus_view.md section 8). No UI, no libc, host testable (busstream_host.c).
 * Records are not gapless, so nothing is invented; what was not seen is marked:
 *  - a record identical to the previous one (same raw samples) is a re-delivery and is dropped;
 *  - a new record is joined to the stream tail only if its first events repeat the last ones (kind, value, error flags; at least 2 events)
 *    AND the record time stamps agree with the implied overlap (compared as a difference of time stamps, so the constant read-out delay cancels);
 *    of several candidate overlaps the one the time stamp prefers wins; records further apart than their length are never overlapped;
 *  - otherwise the events are appended behind a gap marker (estimated from the time stamps, 0 = unknown);
 *  - a message cut by the record end stays flagged "open" until a later record completes it, else it is marked cut;
 *  - DMX: slots form a universe of up to 512 slots, numbered after a break, backwards from the frame end before the first break (needs the
 *    frame length), and a run without any break is placed by its content only where it agrees with known slots. */
#include "busview.h"

struct bs_stream bst;


unsigned bst_hash(const signed char *a, const signed char *b)
{
    unsigned h = 2166136261u;
    for (int i = 0; i < DET_N; i++) h = (h ^ (unsigned char)a[i]) * 16777619u;
    if (b) for (int i = 0; i < DET_N; i++) h = (h ^ (unsigned char)b[i]) * 16777619u;
    return h ? h : 1;
}

void bst_reset(int bus, unsigned period_ns)
{
    unsigned char *p = (unsigned char *)&bst;
    for (unsigned i = 0; i < sizeof bst; i++) p[i] = 0;
    bst.bus = bus; bst.period_ns = period_ns;
}

static int same(const struct bs_item *a, const struct bv_ev *x)
{
    if (a->kind != x->kind) return 0;
    if ((a->flags ^ x->flags) & (FL_ERR | FL_PAR | FL_FRM | FL_NACK | FL_READ | FL_EXT | FL_RTR)) return 0;
    if (x->kind == EK_OW_RESET) return 1;
    return a->v == x->v;
}

static int is_open_last(const struct bv_model *m)
{
    if (!m->n_ev || m->bus == DK_UART) return 0;
    const struct bv_ev *l = &m->ev[m->n_ev - 1];
    if (m->bus == DK_I2C && l->kind != EK_STOP) return 1;
    if (BV_IS_CAN(m->bus) && l->kind != EK_CAN_EOF) return 1;
    return l->e > DET_N - DET_N / 30;
}

static void drop_oldest(int k)
{
    if (k <= 0) return;
    if (k > bst.n) k = bst.n;
    for (int i = k; i < bst.n; i++) bst.it[i - k] = bst.it[i];
    bst.n -= k; bst.dropped += (unsigned)k;
    if (bst.open_n > bst.n) bst.open_n = bst.n;
    if (bst.n) bst.it[0].gap = 0;
}

static void dmx_put(int slot, int v, unsigned serial)
{
    if (slot < 0 || slot > 512) return;
    if (!bst.dmx_have[slot]) bst.dmx_known++;
    bst.dmx[slot] = (unsigned char)v; bst.dmx_have[slot] = 1; bst.dmx_rec[slot] = (unsigned short)serial;
}

static int dmx_merge(const struct bv_model *m, unsigned serial, int len_cfg)
{
    int ch = 0, nb = bst.dmx_known;
    if (m->dmx_frame_n > 0 && m->dmx_frame_n <= 512) { if (bst.dmx_len != m->dmx_frame_n) ch = 1; bst.dmx_len = m->dmx_frame_n; }
    if (m->dmx_break_us) bst.dmx_break_us = m->dmx_break_us;
    if (m->dmx_mab_us) bst.dmx_mab_us = m->dmx_mab_us;
    int L = len_cfg > 0 ? len_cfg : bst.dmx_len;
    if (L > 512) L = 512;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        if (x->kind != EK_DMX_SLOT || x->idx == DMX_FLOAT || (x->flags & (FL_ERR | FL_FRM))) continue;
        if (!bst.dmx_have[x->idx] || bst.dmx[x->idx] != x->v) ch = 1;
        dmx_put(x->idx, (int)x->v, serial);
    }
    /* slots before the first break: the last of them is the last slot of the frame */
    int first = -1, nf = 0;
    for (int i = 0; i < m->n_ev; i++) if (m->ev[i].kind == EK_DMX_SLOT && m->ev[i].idx == DMX_FLOAT) { if (first < 0) first = i; nf++; }
    if (nf && m->dmx_tail_n == nf && L > 0 && nf <= L + 1) {
        for (int k = 0; k < nf; k++) {
            const struct bv_ev *x = &m->ev[first + k];
            if (x->flags & (FL_ERR | FL_FRM)) continue;
            int slot = L - nf + 1 + k;
            if (!bst.dmx_have[slot] || bst.dmx[slot] != x->v) ch = 1;
            dmx_put(slot, (int)x->v, serial);
        }
        bst.dmx_placed++;
    } else if (nf && m->dmx_float_n == nf && nf >= 8) {
        int top = (L > 0 ? L : 512) + 1, best = -1, ncand = 0;
        for (int o = 1; o + nf <= top; o++) {  /* offsets >= 1 (start code is no slot); needs >= 24 known slots, >= 85 % equal */
            int known = 0, hit = 0;
            for (int k = 0; k < nf; k++) {
                int s = o + k;
                if (!bst.dmx_have[s]) continue;
                known++;
                if (bst.dmx[s] == m->ev[first + k].v) hit++;
            }
            if (known < 24 || hit * 100 < known * 85) continue;
            ncand++; best = o;
        }
        if (ncand == 1) {  /* periodic or constant data fit at several offsets: not placed on a guess */
            for (int k = 0; k < nf; k++) {
                const struct bv_ev *x = &m->ev[first + k];
                if (x->flags & (FL_ERR | FL_FRM)) continue;
                int slot = best + k;
                if (!bst.dmx_have[slot] || bst.dmx[slot] != x->v) ch = 1;
                dmx_put(slot, (int)x->v, serial);
            }
            bst.dmx_placed++;
        }
    }
    return ch || bst.dmx_known != nb;
}

/* WS2812 frame: the LEDs of a frame span many records like DMX slots. The head behind a reset is numbered from 0, the tail before the
 * first reset backwards from the frame end (length learned from a complete frame, or from the matrix size). */
static void ws_put(int slot, unsigned v)
{
    if (slot < 0 || slot >= WS_MAX) return;
    if (!bst.ws_have[slot]) bst.ws_known++;
    bst.ws[slot] = v; bst.ws_have[slot] = 1;
}

static int ws_merge(const struct bv_model *m, int len_cfg)
{
    int ch = 0, nb = bst.ws_known;
    if (m->ws_frame_n > 0 && m->ws_frame_n <= WS_MAX) { if (bst.ws_len != m->ws_frame_n) ch = 1; bst.ws_len = m->ws_frame_n; }
    int L = len_cfg > 0 ? len_cfg : bst.ws_len;
    if (L > WS_MAX) L = WS_MAX;
    for (int i = 0; i < WS_MAX; i++) {
        if (!m->ws_have[i]) continue;
        if (!bst.ws_have[i] || bst.ws[i] != m->ws[i]) ch = 1;
        ws_put(i, m->ws[i]);
    }
    int first = -1, nf = 0;
    for (int i = 0; i < m->n_ev; i++) if (m->ev[i].kind == EK_WS_PIX && m->ev[i].idx == WS_FLOAT) { if (first < 0) first = i; nf++; }
    if (nf && m->ws_tail_n == nf && L > 0 && nf <= L) {
        for (int k = 0; k < nf; k++) {
            int slot = L - nf + k;
            if (!bst.ws_have[slot] || bst.ws[slot] != m->ev[first + k].v) ch = 1;
            ws_put(slot, m->ev[first + k].v);
        }
        bst.ws_placed++;
    }
    return ch || bst.ws_known != nb;
}

int bst_feed(const struct bv_model *m, unsigned long long end_ns, unsigned raw_hash, unsigned serial, int dmx_len_cfg, unsigned tol_ns)
{
    if (!m->bus) return 0;
    if (m->bus != bst.bus || (unsigned)m->period_ns != bst.period_ns) bst_reset(m->bus, (unsigned)m->period_ns);
    if (raw_hash && raw_hash == bst.last_hash && bst.recs) { bst.dups++; return 0; }
    bst.last_hash = raw_hash;
    bst.recs++; bst.serial = serial;
    unsigned long long span = (unsigned long long)DET_N * (unsigned)m->period_ns;
    unsigned long long org_w = end_ns > span ? end_ns - span : 0;
    long long cofs = bst.recs > 1 ? (long long)bst.last_org - (long long)bst.last_wall_org : 0;  /* stream clock - wall clock */
    unsigned long long org = (unsigned long long)((long long)org_w + cofs);
    if (m->bus == DK_DMX) return dmx_merge(m, serial, dmx_len_cfg);
    int wch = m->bus == DK_WS2812 ? ws_merge(m, dmx_len_cfg) : 0;
    int nN = m->n_ev;
    if (!nN) return wch;
    long long tol = (long long)tol_ns + (long long)(span / 100);
    int near_ = bst.recs > 1 && (long long)org < (long long)(bst.last_org + span) + tol;  /* records can only overlap if not further apart than their length */
    int ns = bst.n - bst.open_n, k = 0, mode = 0;  /* mode 1: against the stream without its open tail, 2: replaces the open tail */
    long long tmatch = 0, dbest = tol + 1;
    int kmax = ns < nN ? ns : nN;
    for (int kk = near_ ? kmax : 0; kk >= 1; kk--) {
        if (kk < 3 && ns >= 3 && nN >= 3) break;  /* two events are no proof */
        int ok = 1;
        for (int i = 0; i < kk && ok; i++) ok = same(&bst.it[ns - kk + i], &m->ev[i]);
        if (!ok) continue;
        if (bst.open_n) {
            int need = bst.open_n < nN - kk ? bst.open_n : nN - kk, c = 0;
            while (c < need && same(&bst.it[ns + c], &m->ev[kk + c])) c++;
            if (need > 0 && c < need - 1) continue;
        }
        long long imp = (long long)bst.it[ns - kk].t - (long long)m->ev[0].s * m->period_ns, d = imp - (long long)org;
        if (d < 0) d = -d;
        if (d < dbest) { dbest = d; mode = 1; k = kk; tmatch = imp; }
    }
    if (!mode && bst.open_n && near_) {
        int c = 0;
        while (c < bst.open_n && c < nN && same(&bst.it[ns + c], &m->ev[c])) c++;
        if (c >= 1 && c >= bst.open_n - 1) {
            long long imp = (long long)bst.it[ns].t - (long long)m->ev[0].s * m->period_ns, d = imp - (long long)org;
            if (d < 0) d = -d;
            if (d <= tol) { mode = 2; k = 0; tmatch = imp; }
        }
    }
    int before = bst.n, chg = 1;
    unsigned long long base = mode ? (unsigned long long)tmatch : org;
    int start = 0;
    if (mode == 1) { bst.n = ns; bst.open_n = 0; start = k; bst.joins++; }
    else if (mode == 2) { bst.n = ns; bst.open_n = 0; start = 0; bst.joins++; }
    else for (int i = ns; i < bst.n; i++) { bst.it[i].open = 0; bst.it[i].flags |= FL_PART; }
    if (!mode) bst.open_n = 0;
    int add = nN - start;
    if (bst.n + add > BS_MAX) drop_oldest(bst.n + add - BS_MAX);
    if (mode == 1 && add == 0 && before == bst.n) chg = wch;
    int open_from = nN;
    if (is_open_last(m)) { open_from = nN - 1; unsigned g = m->ev[nN - 1].msg; while (open_from > start && m->ev[open_from - 1].msg == g) open_from--; }
    unsigned prev_msg = 0xFFFFFFFFu, cur_g = bst.gmsg;
    if (mode && bst.n > 0 && start > 0) prev_msg = m->ev[start - 1].msg, cur_g = bst.it[bst.n - 1].gmsg;
    for (int i = start; i < nN; i++) {
        const struct bv_ev *x = &m->ev[i];
        struct bs_item *t = &bst.it[bst.n++];
        if (x->msg != prev_msg) { cur_g = bst.gmsg++; prev_msg = x->msg; }
        t->t = base + (unsigned long long)x->s * (unsigned)m->period_ns;
        t->dur = (unsigned)((x->e - x->s) * m->period_ns); t->v = x->v; t->gmsg = cur_g;
        t->idx = x->idx; t->rec = (unsigned short)serial; t->ev = (unsigned short)i; t->kind = x->kind; t->flags = x->flags;
        t->gap = 0; t->gap_us = 0; t->open = i >= open_from; t->dev = 0; t->hit = 0;
        if (i == start && !mode && bst.n > 1) {
            const struct bs_item *p = &bst.it[bst.n - 2];
            unsigned long long pe = p->t + p->dur;
            t->gap = 1;
            t->gap_us = t->t > pe ? (unsigned)((t->t - pe) / 1000) : 0;
            bst.gaps++; bst.gap_ns += t->t > pe ? t->t - pe : 0;
        }
    }
    bst.open_n = nN - open_from;
    if (bst.open_n > bst.n) bst.open_n = bst.n;
    bst.last_org = base; bst.last_wall_org = org_w;
    return chg || wch;
}

int bst_fill_view(struct bv_model *dm, int first, short *map, unsigned long long *msg_t)
{
    int n = bst.n;
    if (first < 0) {
        int ev = 0, msgs = 0, i = n - 1;
        unsigned lastg = 0xFFFFFFFFu;
        for (; i >= 0; i--) {
            int gm = bst.it[i].gap ? 1 : 0, nm = bst.it[i].gmsg != lastg;
            if (ev + 1 + gm > BV_MAXEV || msgs + nm + gm > BV_MAXMSG) break;
            ev += 1 + gm; msgs += nm + gm; lastg = bst.it[i].gmsg;
        }
        first = i + 1;
    }
    if (first < 0) first = 0;
    dm->bus = bst.bus; dm->period_ns = (int)bst.period_ns; dm->n_ev = dm->n_msg = dm->n_bit = 0; dm->nerr = 0; dm->trunc = 0; dm->ok = 1; dm->lanes = 0;
    for (int i = 0; i < 513; i++) { dm->dmx[i] = bst.dmx[i]; dm->dmx_have[i] = bst.dmx_have[i]; }
    dm->dmx_have_n = bst.dmx_known; dm->dmx_break_us = bst.dmx_break_us; dm->dmx_mab_us = bst.dmx_mab_us;
    for (int i = 0; i < WS_MAX; i++) { dm->ws[i] = bst.ws[i]; dm->ws_have[i] = bst.ws_have[i]; }
    dm->ws_known = bst.ws_known; dm->ws_frame_n = bst.ws_len;
    unsigned lastg = 0xFFFFFFFFu;
    int pos = 0;
    for (int i = first; i < n; i++) {
        const struct bs_item *t = &bst.it[i];
        if (dm->n_ev + 2 > BV_MAXEV || dm->n_msg + 2 > BV_MAXMSG) { dm->trunc = 1; break; }
        if (t->gap) {
            struct bv_msg *g = &dm->msg[dm->n_msg];
            g->s = pos; g->e = pos + 3; g->first = dm->n_ev; g->n = 1; msg_t[dm->n_msg] = t->t > (unsigned long long)t->gap_us * 1000 ? t->t - (unsigned long long)t->gap_us * 1000 : t->t;
            struct bv_ev *x = &dm->ev[dm->n_ev];
            x->s = pos; x->e = pos + 3; x->v = t->gap_us; x->kind = EK_GAP; x->flags = FL_PART; x->lane = 0; x->msg = (unsigned short)dm->n_msg; x->idx = 0; x->b0 = 0; x->nb = 0;
            map[dm->n_ev] = (short)i;
            dm->n_ev++; dm->n_msg++; pos += 4;
            lastg = 0xFFFFFFFFu;
        }
        if (t->gmsg != lastg) {
            struct bv_msg *g = &dm->msg[dm->n_msg];
            g->s = pos; g->e = pos; g->first = dm->n_ev; g->n = 0; msg_t[dm->n_msg] = t->t;
            dm->n_msg++; lastg = t->gmsg;
        }
        struct bv_ev *x = &dm->ev[dm->n_ev];
        x->s = pos; x->e = pos + 3; x->v = t->v; x->kind = t->kind; x->flags = t->flags; x->lane = 0; x->msg = (unsigned short)(dm->n_msg - 1); x->idx = t->idx; x->b0 = 0; x->nb = 0;
        if (t->flags & (FL_ERR | FL_PAR | FL_FRM | FL_NACK)) dm->nerr++;
        dm->msg[dm->n_msg - 1].n++; dm->msg[dm->n_msg - 1].e = pos + 3;
        map[dm->n_ev] = (short)i;
        dm->n_ev++; pos += 4;
    }
    return first;
}

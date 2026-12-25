/* busview.c: mode logic, cursor, configuration and menu page "Bus" of the bus view (docs/bus_view.md).
 *
 * Modes: OFF -> CAND (a decoded bus was seen) -> SURE after N consistent decoded records (default 1.5 s, at least 3) -> ACTIVE (setting Auto)
 * or OFFER (setting Offer). A bus the user left is not opened again until FORGET.
 * V0 with the menu closed and the view active: turn = step through events (freezes the view on the record), click = zoom
 * (whole record -> message -> bit level -> live again), hold = leave. */
#include "otd.h"
#include "busview.h"
#include "insight.h"

struct bv_cfg bvc = {BVM_AUTO, 0, 1, 2, 0, 1, 0, 2, 0, 0, 0, 0, 1, 0, 0, 1, 0, 0};
struct bv_ui bvu = {.state = BVS_OFF, .cur = -1, .scur = -1, .ncur = -1};
struct det_card bv_card;

static struct bv_model MA, MB, MD;
static struct bv_model *cur_m = &MA, *work_m = &MB;
/* the last records as raw samples: the shown (possibly held) record is one of them, so the curve always belongs to the decoded events */
#define NRAW 4
static struct { signed char a[DET_N], b[DET_N]; unsigned period, serial; } RAW[NRAW];
static int raw_cur = -1, raw_n;
static unsigned serial_ctr;
#define NENV 48
static struct bv_env ENV[NENV];
static short dm_map[BV_MAXEV];
static unsigned long long dm_msg_t[BV_MAXMSG];
static int dm_id[BV_MAXMSG];
static int dm_first = -1, dm_cur = -1, dm_gen = -1;
static struct bv_geo geo_last;
static signed char recon_buf[2][DET_N], diff_buf[DET_N];
static int recon_gen = -1, recon_have;
static int msg_id[BV_MAXMSG];
static unsigned key_cur, dismissed[8];
static int ndis;
static unsigned first_ms, last_ok_ms, st_tb;
static int cons, miss;
static int dirty_state;
static unsigned char mk_rec[BV_MAXEV];                /* marks of the events of the shown record: bit 0 search hit, bits 1..4 golden deviation (DV_* << 1) */
static int mk_gen = -1;
static unsigned long long last_hit_t;                 /* stream time of the newest counted hit: a replaced open tail is not counted twice */
static int want_find;                                 /* after a jump to a stored record: show its first (1) / last (-1) hit event */
static unsigned card_period, gd_card_ms;
static int gold_loaded;
static struct bv_model MS;
static void stream_scan(int lo);
static void find_in_record(int dir);
static void golden_scan(void);
static void gold_ensure(void);

static const unsigned dmx_lens[6] = {0, 512, 256, 128, 64, 32};
#define DECODE_GAP_MS 80u
static const unsigned sure_ms[5] = {500, 1000, 1500, 3000, 5000};

static unsigned class_key(const struct det_card *c) { return ((unsigned)c->kind << 24) ^ (c->rate >> 3) ^ ((unsigned)c->src << 20); }
static int dis_has(unsigned k) { for (int i = 0; i < ndis; i++) if (dismissed[i] == k) return 1; return 0; }
static void dis_add(unsigned k)
{
    if (dis_has(k)) return;
    if (ndis == 8) { for (int i = 1; i < 8; i++) dismissed[i - 1] = dismissed[i]; ndis--; }
    dismissed[ndis++] = k;
    settings_save();
}

const struct bv_model *busview_model(void) { return cur_m; }
int busview_active(void) { return bvu.state == BVS_ACTIVE && cur_m->bus; }
int busview_wants_scan(void) { return bvc.mode != BVM_OFF; }
int busview_msg_id(int msg) { return msg >= 0 && msg < cur_m->n_msg ? msg_id[msg] : -1; }

/* the view of the bus (layout 2): CAN / CAN FD node table, DMX grid, WS2812 matrix, UART text */
static int has_view(int bus) { return BV_IS_CAN(bus) || bus == DK_DMX || bus == DK_WS2812 || bus == DK_UART; }
static int view_bus(void) { return cur_m->bus ? cur_m->bus : bv_card.kind; }
int busview_layout(void) { return bvc.layout == 2 && !has_view(view_bus()) ? 1 : bvc.layout; }
int busview_ws_len(void) { return bn_ws_grid_w[bvc.ws_grid % BN_WS_GRIDS] * bn_ws_grid_h[bvc.ws_grid % BN_WS_GRIDS]; }
static int len_cfg(void) { return view_bus() == DK_WS2812 ? busview_ws_len() : (int)dmx_lens[bvc.dmx_len]; }
int busview_node_visible(int i)
{
    if (i < 0 || i >= bnt.count) return 0;
    if (bvc.filter == 1 && !bnt.n[i].errs) return 0;
    if (bvu.idf_on && (int)bnt.n[i].id != bvu.idf_val) return 0;
    return 1;
}

#ifdef HOST
/* host tests read the state from $OTD_TMP/busview.state (and the decoded events from busview.events) */
static void host_dump(void)
{
    const char *d = os_getenv("OTD_TMP");
    if (!d) d = ".";
    char path[300], b[400], *p = b, *q = path;
    q = put_str(q, d); q = put_str(q, "/busview.state"); *q = 0;
    static const char *const sn[4] = {"off", "cand", "offer", "active"};
    p = put_str(p, "state="); p = put_str(p, sn[bvu.state]);
    p = put_str(p, " bus="); p = put_uint(p, (unsigned)cur_m->bus);
    p = put_str(p, " ev="); p = put_uint(p, (unsigned)cur_m->n_ev);
    p = put_str(p, " msg="); p = put_uint(p, (unsigned)cur_m->n_msg);
    p = put_str(p, " err="); p = put_uint(p, (unsigned)cur_m->nerr);
    p = put_str(p, " cur="); if (bvu.cur < 0) *p++ = '-'; else p = put_uint(p, (unsigned)bvu.cur);
    p = put_str(p, " scur="); if (bvu.scur < 0) *p++ = '-'; else p = put_uint(p, (unsigned)bvu.scur);
    p = put_str(p, " sn="); p = put_uint(p, (unsigned)bst.n);
    p = put_str(p, " sgaps="); p = put_uint(p, bst.gaps);
    p = put_str(p, " sjoin="); p = put_uint(p, bst.joins);
    p = put_str(p, " srec="); p = put_uint(p, bst.recs);
    p = put_str(p, " layout="); p = put_uint(p, bvc.layout);
    p = put_str(p, " zoom="); p = put_uint(p, (unsigned)bvu.zoom);
    p = put_str(p, " frozen="); p = put_uint(p, (unsigned)bvu.frozen);
    p = put_str(p, " gen="); p = put_uint(p, bvu.gen);
    p = put_str(p, " cost="); p = put_uint(p, bvu.cost_us);
    p = put_str(p, " nrec="); p = put_uint(p, bvu.nrec);
    p = put_str(p, " dis="); p = put_uint(p, (unsigned)ndis);
    p = put_str(p, " env="); p = put_uint(p, (unsigned)(busview_env_get() ? bvu.env : 0));
    p = put_str(p, " hits="); p = put_uint(p, bvu.hits);
    p = put_str(p, " gdev="); p = put_uint(p, gd_total());
    p = put_str(p, " gmsg="); p = put_uint(p, gds.msgs);
    p = put_str(p, " nodes="); p = put_uint(p, (unsigned)bnt.count);
    p = put_str(p, " nframes="); p = put_uint(p, bnt.frames);
    p = put_str(p, " ncur="); if (bvu.ncur < 0) *p++ = '-'; else p = put_uint(p, (unsigned)bvu.ncur);
    p = put_str(p, " wsn="); p = put_uint(p, (unsigned)bst.ws_known);
    p = put_str(p, " wslen="); p = put_uint(p, (unsigned)bst.ws_len);
    p = put_str(p, " dmxn="); p = put_uint(p, (unsigned)bst.dmx_known);
    *p++ = '\n';
    long fd = os_open(path, OS_WR_TRUNC, 0644);
    if (fd >= 0) { os_write(fd, b, p - b); os_close(fd); }
}

/* the grid of the last drawing (DMX grid, WS2812 matrix, node table rows): where the cells are, for the pixel tests ($OTD_TMP/busview.grid) */
void busview_grid_geo(int x, int y, int cw, int ch, int cols, int rows)
{
    static int last[6];
    int v[6] = {x, y, cw, ch, cols, rows};
    int same = 1;
    for (int i = 0; i < 6; i++) if (last[i] != v[i]) same = 0;
    if (same) return;
    for (int i = 0; i < 6; i++) last[i] = v[i];
    const char *d = os_getenv("OTD_TMP");
    char path[300], b[120], *p = b, *q = path;
    q = put_str(q, d ? d : "."); q = put_str(q, "/busview.grid"); *q = 0;
    for (int i = 0; i < 6; i++) { p = put_uint(p, (unsigned)v[i]); *p++ = i < 5 ? ' ' : '\n'; }
    long fd = os_open(path, OS_WR_TRUNC, 0644);
    if (fd >= 0) { os_write(fd, b, p - b); os_close(fd); }
}
#else
static void host_dump(void) {}
void busview_grid_geo(int x, int y, int cw, int ch, int cols, int rows) { (void)x; (void)y; (void)cw; (void)ch; (void)cols; (void)rows; }
#endif

static void set_state(int s)
{
    if (bvu.state == s) return;
    bvu.state = s; bvu.gen++; dirty_state = 1;
    if (s == BVS_OFF) { bvu.cur = -1; bvu.scur = -1; bvu.zoom = 0; bvu.frozen = 0; bvu.stale = 0; cons = 0; first_ms = 0; miss = 0; bst_reset(0, 0); bn_reset(); bvu.ncur = -1; raw_cur = -1; raw_n = 0; dm_gen = -1; for (int k = 0; k < NENV; k++) ENV[k].period = 0; bvu.env = 0; want_find = 0; }
    host_dump();
}

void busview_leave(int remember)
{
    if (bvu.state == BVS_OFF) return;
    if (remember) dis_add(key_cur);
    set_state(BVS_OFF);
    cur_m->bus = 0;
    work_m->bus = 0;
}

/* events */
static int is_err(const struct bv_ev *x) { return (x->flags & (FL_ERR | FL_PAR | FL_FRM | FL_NACK)) != 0; }

int busview_ev_visible(int ev)
{
    const struct bv_model *m = cur_m;
    if (ev < 0 || ev >= m->n_ev) return 0;
    const struct bv_ev *x = &m->ev[ev];
    if (bvc.filter == 1 && !is_err(x)) return 0;
    if (bvu.idf_on && busview_msg_id(x->msg) != bvu.idf_val && x->kind != EK_DMX_SLOT && x->kind != EK_WS_PIX) return 0;
    return 1;
}

static unsigned model_hash(const struct bv_model *m)
{
    unsigned h = (unsigned)m->n_ev * 2654435761u + (unsigned)m->bus;
    int base = m->n_ev ? m->ev[0].s : 0;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        h = (h ^ (unsigned)((x->s - base + 2) >> 2)) * 16777619u; h = (h ^ (unsigned)((x->e - base + 2) >> 2)) * 16777619u;
        if (x->kind != EK_DMX_BREAK && x->kind != EK_OW_RESET) h = (h ^ x->v) * 16777619u;
        h = (h ^ x->flags) * 16777619u;
    }
    if (m->bus == DK_DMX) for (int i = 0; i < 513; i++) h = (h ^ m->dmx[i]) * 16777619u;
    return h;
}

static void post_model(struct bv_model *m)
{
    for (int g = 0; g < m->n_msg; g++) msg_id[g] = -1;
    for (int i = 0; i < m->n_ev; i++) {
        const struct bv_ev *x = &m->ev[i];
        if (x->msg >= m->n_msg || msg_id[x->msg] >= 0) continue;
        if (x->kind == EK_CAN_ID || x->kind == EK_ADDR || x->kind == EK_MB_ADDR) msg_id[x->msg] = (int)x->v;
        else if (x->kind == EK_LIN_PID) msg_id[x->msg] = (int)(x->v & 63);
    }
    recon_gen = -1; mk_gen = -1;
}

/* the id filter steps through the identifiers / addresses of the shown record (the node table: the identifiers of the table) */
static int idf_list(int *out, int max)
{
    int n = 0;
    if (busview_layout() == 2 && BV_IS_CAN(cur_m->bus)) {
        for (int i = 0; i < bnt.count && n < max; i++) { int v = (int)bnt.n[i].id; if (!n || out[n - 1] != v) out[n++] = v; }
        return n;
    }
    for (int g = 0; g < cur_m->n_msg; g++) {
        int v = msg_id[g], k = 0;
        if (v < 0) continue;
        while (k < n && out[k] < v) k++;
        if (k < n && out[k] == v) continue;
        if (n >= max) continue;
        for (int q = n; q > k; q--) out[q] = out[q - 1];
        out[k] = v; n++;
    }
    return n;
}

static void idf_step(int dir)
{
    int ids[BV_MAXMSG + 1], n = idf_list(ids, BV_MAXMSG), pick = -1;
    if (!bvu.idf_on) { if (n) { bvu.idf_on = 1; bvu.idf_val = dir > 0 ? ids[0] : ids[n - 1]; } }
    else {
        for (int k = 0; k < n; k++) if (dir > 0 ? ids[k] > bvu.idf_val : ids[k] < bvu.idf_val) { pick = ids[k]; if (dir > 0) break; }
        if (pick >= 0) bvu.idf_val = pick; else bvu.idf_on = 0;
    }
    bvu.gen++;
}
static void idf_next(void) { idf_step(1); }

const signed char *busview_lane_samples(int lane)
{
    int ch = cur_m->lane_ch[lane];
    if (lane >= cur_m->lanes || raw_cur < 0) return 0;
    if (ch == 2) { bvd_diff(RAW[raw_cur].a, RAW[raw_cur].b, diff_buf); return diff_buf; }
    return ch == 1 ? RAW[raw_cur].b : RAW[raw_cur].a;
}

const signed char *busview_lane_recon(int lane)
{
    if (recon_gen != (int)bvu.gen || !recon_have) { bvd_recon(cur_m, recon_buf[0], recon_buf[1]); recon_gen = (int)bvu.gen; recon_have = 1; }
    return lane < 2 ? recon_buf[lane] : 0;
}

/* sample window of the curve (Timeline and strip): the decoded span of the record at zoom 0; every zoom step narrows it by 2^(1/3) around the cursor event
 * (the middle of the span without a cursor), down to about 24 samples: the bit level */
void busview_window(int *w0, int *w1)
{
    const struct bv_model *m = cur_m;
    static const unsigned short f3[3] = {1024, 813, 645};            /* 2^(-k/3) x 1024 */
    int a = 0, b = DET_N, c;
    if (m->n_ev) {
        a = DET_N; b = 0;
        for (int i = 0; i < m->n_ev; i++) { if (m->ev[i].s < a) a = m->ev[i].s; if (m->ev[i].e > b) b = m->ev[i].e; }
        int pad = (b - a) / 25 + 4;
        a -= pad; b += pad;
        if (a < 0) a = 0;
        if (b > DET_N) b = DET_N;
        if (b - a < 16) { a = 0; b = DET_N; }
    }
    c = (a + b) / 2;
    int w = b - a;
    if (bvu.zoom > 0) {
        if (bvu.cur >= 0 && bvu.cur < m->n_ev) c = (m->ev[bvu.cur].s + m->ev[bvu.cur].e) / 2;
        w = (int)((long long)w * f3[bvu.zoom % 3] >> (10 + bvu.zoom / 3));
        if (w < 24) w = 24;
    }
    a = c - w / 2; b = a + w;
    if (a < 0) { b -= a; a = 0; }
    if (b > DET_N) { a -= b - DET_N; b = DET_N; if (a < 0) a = 0; }
    *w0 = a; *w1 = b;
}

static char *put_hex(char *p, unsigned v, int digits) { return bv_fmt(p, v, 0, digits * 4); }

char *busview_ev_text_x(char *p, const struct bv_ev *x)
{
    switch (x->kind) {
    case EK_BYTE: p = put_str(p, "UART byte 0x"); p = put_hex(p, x->v, 2); p = put_str(p, " = "); p = put_uint(p, x->v);
        if (x->v >= 32 && x->v < 127) { p = put_str(p, " '"); *p++ = (char)x->v; *p++ = '\''; }
        if (x->flags & FL_PAR) p = put_str(p, "  PARITY ERROR");
        if (x->flags & FL_FRM) p = put_str(p, "  FRAMING ERROR");
        break;
    case EK_START: p = put_str(p, "I2C START"); break;
    case EK_RSTART: p = put_str(p, "I2C repeated START"); break;
    case EK_STOP: p = put_str(p, "I2C STOP"); break;
    case EK_ADDR: p = put_str(p, "I2C address 0x"); p = put_hex(p, x->v, 2); p = put_str(p, x->flags & FL_READ ? " read" : " write"); p = put_str(p, x->flags & FL_NACK ? " NACK" : " ACK"); break;
    case EK_DATA: p = put_str(p, "I2C data 0x"); p = put_hex(p, x->v, 2); p = put_str(p, x->flags & FL_NACK ? " NACK" : " ACK"); break;
    case EK_SPI: p = put_str(p, "SPI byte 0x"); p = put_hex(p, x->v, 2); p = put_str(p, " burst "); p = put_uint(p, (unsigned)x->msg + 1); break;
    case EK_CAN_ID: p = put_str(p, x->flags & FL_EXT ? "CAN extended ID 0x" : "CAN ID 0x"); p = put_hex(p, x->v, x->flags & FL_EXT ? 8 : 3); if (x->flags & FL_RTR) p = put_str(p, " remote frame"); break;
    case EK_CAN_CTRL:
        if (x->v & CTRL_FD) { p = put_str(p, "CAN FD, "); p = put_uint(p, x->v & 0xFF); p = put_str(p, " data bytes"); p = put_str(p, x->v & CTRL_BRS ? ", bit rate switch" : ", no rate switch"); if (x->v & CTRL_ESI) p = put_str(p, ", ESI"); }
        else { p = put_str(p, "CAN DLC "); p = put_uint(p, x->v); }
        break;
    case EK_CAN_DATA: p = put_str(p, "CAN data byte "); p = put_uint(p, (unsigned)x->idx - 2); p = put_str(p, " = 0x"); p = put_hex(p, x->v, 2); break;
    case EK_CAN_CRC: p = put_str(p, "CAN CRC 0x"); p = put_hex(p, x->v, 6); p = put_str(p, x->flags & FL_ERR ? " BAD" : " ok"); break;
    case EK_CAN_ACK: p = put_str(p, x->flags & FL_NACK ? "CAN ACK slot: nobody acknowledged" : "CAN ACK slot: acknowledged"); break;
    case EK_CAN_EOF: p = put_str(p, "CAN end of frame"); break;
    case EK_CAN_ERR: p = put_str(p, x->v == 1 ? "CAN frame cut by the record end" : "CAN stuff / format error"); break;
    case EK_LIN_BREAK: p = put_str(p, "LIN break, "); p = put_uint(p, x->v); p = put_str(p, " bit times"); break;
    case EK_LIN_SYNC: p = put_str(p, "LIN sync field 0x55"); break;
    case EK_LIN_PID: p = put_str(p, "LIN frame ID 0x"); p = put_hex(p, x->v & 63, 2); p = put_str(p, ", protected ID 0x"); p = put_hex(p, x->v, 2); if (x->flags & FL_ERR) p = put_str(p, "  PARITY BAD"); break;
    case EK_LIN_DATA: p = put_str(p, "LIN data byte "); p = put_uint(p, (unsigned)x->idx - 2); p = put_str(p, " = 0x"); p = put_hex(p, x->v, 2); break;
    case EK_LIN_CHK: p = put_str(p, "LIN checksum 0x"); p = put_hex(p, x->v, 2); p = put_str(p, x->flags & FL_ERR ? " BAD" : x->flags & FL_READ ? " ok (enhanced)" : " ok (classic)"); break;
    case EK_MB_ADDR: p = put_str(p, "Modbus address "); p = put_uint(p, x->v); break;
    case EK_MB_FUNC: p = put_str(p, "Modbus function "); p = put_uint(p, x->v & 0x7F); if (x->v & 0x80) p = put_str(p, " EXCEPTION response"); { const char *n = bv_mb_name(x->v); if (n) { *p++ = ' '; p = put_str(p, n); } } break;
    case EK_MB_DATA: p = put_str(p, "Modbus data byte "); p = put_uint(p, (unsigned)x->idx - 2); p = put_str(p, " = 0x"); p = put_hex(p, x->v, 2); break;
    case EK_MB_CRC: p = put_str(p, "Modbus CRC16 0x"); p = put_hex(p, x->v, 4); p = put_str(p, x->flags & FL_ERR ? " BAD" : " ok"); break;
    case EK_OW_RESET: p = put_str(p, "1-Wire reset"); if (x->v) { p = put_str(p, ", presence "); p = put_uint(p, x->v); p = put_str(p, " us"); } else p = put_str(p, ", NO presence"); break;
    case EK_OW_ROM: { p = put_str(p, "1-Wire ROM command 0x"); p = put_hex(p, x->v, 2); const char *n = bv_ow_name(x->v); if (n) { *p++ = ' '; p = put_str(p, n); } break; }
    case EK_OW_BYTE: p = put_str(p, "1-Wire byte 0x"); p = put_hex(p, x->v, 2); break;
    case EK_DMX_BREAK: p = put_str(p, "DMX break "); p = put_uint(p, x->v); p = put_str(p, " us"); break;
    case EK_DMX_SLOT: if (x->idx == DMX_FLOAT) { p = put_str(p, "DMX slot (number not known) = "); p = put_uint(p, x->v); break; }
        p = put_str(p, x->idx ? "DMX slot " : "DMX start code "); if (x->idx) p = put_uint(p, x->idx); else p = put_str(p, "0x"), p = put_hex(p, x->v, 2); if (x->idx) { p = put_str(p, " = "); p = put_uint(p, x->v); } break;
    case EK_WS_PIX:
        if (x->idx == WS_FLOAT) p = put_str(p, "LED (number not known) = #"); else { p = put_str(p, "LED "); p = put_uint(p, (unsigned)x->idx + 1); p = put_str(p, " = #"); }
        p = put_hex(p, x->v & 0xFFFFFF, 6);
        if (x->v >> 24) { p = put_str(p, " W "); p = put_uint(p, x->v >> 24); }
        break;
    case EK_GAP: p = put_str(p, "not seen: "); if (x->v) { p = put_uint(p, x->v); p = put_str(p, " us between two records"); } else p = put_str(p, "time between two records"); break;
    default: break;
    }
    return p;
}

char *busview_ev_text(char *p, int ev)
{
    if (ev < 0 || ev >= cur_m->n_ev) return p;
    return busview_ev_text_x(p, &cur_m->ev[ev]);
}

/* display model of the stream */
static void dm_post(void)
{
    for (int g = 0; g < MD.n_msg; g++) dm_id[g] = -1;
    for (int i = 0; i < MD.n_ev; i++) {
        const struct bv_ev *x = &MD.ev[i];
        if (x->msg >= MD.n_msg || dm_id[x->msg] >= 0) continue;
        if (x->kind == EK_CAN_ID || x->kind == EK_ADDR || x->kind == EK_MB_ADDR) dm_id[x->msg] = (int)x->v;
        else if (x->kind == EK_LIN_PID) dm_id[x->msg] = (int)(x->v & 63);
    }
}

static void dm_build(void)
{
    if (dm_gen == (int)bvu.gen) return;
    dm_gen = (int)bvu.gen;
    int first = -1;
    if (bvu.hist) {
        dm_cur = bvu.cur;
        return;
    }
    if (bvu.scur >= 0 && bvu.frozen && cur_m->bus != DK_DMX) first = bvu.scur > 160 ? bvu.scur - 160 : 0;
    if (bvu.scur >= 0 && dm_first >= 0 && !bvu.frozen) bvu.scur = -1;
    bst_fill_view(&MD, first, dm_map, dm_msg_t);
    dm_post();
    dm_cur = -1;
    if (bvu.scur >= 0 && cur_m->bus != DK_DMX) for (int i = 0; i < MD.n_ev; i++) if (dm_map[i] == bvu.scur && MD.ev[i].kind != EK_GAP) { dm_cur = i; break; }
    dm_first = 0;
}

const struct bv_model *busview_dmodel(void) { dm_build(); return bvu.hist ? cur_m : &MD; }
int busview_dcur(void) { dm_build(); return dm_cur; }
unsigned long long busview_dmsg_ns(int msg)
{
    dm_build();
    if (bvu.hist) return msg >= 0 && msg < cur_m->n_msg ? (unsigned long long)cur_m->msg[msg].s * (unsigned)cur_m->period_ns : 0;
    return msg >= 0 && msg < MD.n_msg ? dm_msg_t[msg] - (bst.n ? bst.it[0].t : 0) : 0;
}
int busview_dmsg_id(int msg) { dm_build(); return bvu.hist ? busview_msg_id(msg) : msg >= 0 && msg < MD.n_msg ? dm_id[msg] : -1; }
int busview_dev_visible(int ev)
{
    const struct bv_model *m = busview_dmodel();
    if (ev < 0 || ev >= m->n_ev) return 0;
    const struct bv_ev *x = &m->ev[ev];
    if (x->kind == EK_GAP) return bvc.filter == 0 && !bvu.idf_on;
    if (bvc.filter == 1 && !is_err(x)) return 0;
    if (bvu.idf_on && busview_dmsg_id(x->msg) != bvu.idf_val && x->kind != EK_DMX_SLOT && x->kind != EK_WS_PIX) return 0;
    return 1;
}
char *busview_dev_text(char *p, int ev)
{
    const struct bv_model *m = busview_dmodel();
    if (ev < 0 || ev >= m->n_ev) return p;
    return busview_ev_text_x(p, &m->ev[ev]);
}

/* decode and mode logic */
static int raw_pick(void)
{
    static int next;
    for (int i = 0; i < NRAW; i++) { int s = (next + i) % NRAW; if (s != raw_cur) { next = (s + 1) % NRAW; return s; } }
    return 0;
}

static void do_decode(int slot)
{
    const signed char *a, *b;
    proc_detect_pair(&a, &b);
    unsigned period = sample_period_ns(hist_disp_tb());
    for (int i = 0; i < DET_N; i++) { RAW[slot].a[i] = a[i]; RAW[slot].b[i] = b ? b[i] : 0; }
    RAW[slot].period = period; RAW[slot].serial = ++serial_ctr;
    struct bv_opts o = {bvc.spi_lsb, bvc.ws_rgb, (unsigned short)busview_ws_len()};
    work_m->bus = cur_m->bus;
    if (cur_m->bus == DK_DMX) {                           /* the slot values live over many records */
        for (int i = 0; i < 513; i++) { work_m->dmx[i] = cur_m->dmx[i]; work_m->dmx_have[i] = cur_m->dmx_have[i]; }
        work_m->dmx_have_n = cur_m->dmx_have_n; work_m->dmx_n = cur_m->dmx_n; work_m->dmx_break_us = cur_m->dmx_break_us; work_m->dmx_mab_us = cur_m->dmx_mab_us;
    }
    unsigned long long t0 = os_now_us();
    bvd_decode(work_m, RAW[slot].a, RAW[slot].b, period, &bv_card, &o);
    unsigned long long dt = os_now_us() - t0;
    bvu.cost_us = dt > 1000000 ? 1000000 : (unsigned)dt;
    if (bvu.cost_us > bvu.cost_max_us || bvu.nrec % 64 == 0) bvu.cost_max_us = bvu.cost_us;
    bvu.nrec++;
}

/* min / max envelopes of the last NENV records (about 530 bytes each): items of a record that left the ring of raw records keep a coarse curve */
static int env_next;
static void env_store(int slot)
{
    struct bv_env *e = &ENV[env_next];
    env_next = (env_next + 1) % NENV;
    e->serial = (unsigned short)(RAW[slot].serial & 0xFFFF); e->period = RAW[slot].period; e->org = bst.last_org;
    e->lanes = (unsigned char)(work_m->lanes > 1 ? 2 : 1);
    for (int ln = 0; ln < 2; ln++) {
        const signed char *s = ln ? RAW[slot].b : RAW[slot].a;
        for (int c = 0; c < ENV_COLS; c++) {
            int a = c * DET_N / ENV_COLS, b = (c + 1) * DET_N / ENV_COLS, mn = 127, mx = -128;
            for (int i = a; i < b; i++) { if (s[i] < mn) mn = s[i]; if (s[i] > mx) mx = s[i]; }
            e->mn[ln][c] = (signed char)mn; e->mx[ln][c] = (signed char)mx;
        }
    }
}
const struct bv_env *busview_env_get(void)
{
    if (bvu.env <= 0 || bvu.env > NENV || bvu.scur < 0 || bvu.scur >= bst.n) return 0;
    const struct bv_env *e = &ENV[bvu.env - 1];
    return e->period && e->serial == bst.it[bvu.scur].rec ? e : 0;
}

static const unsigned join_ns[3] = {200000, 500000, 2000000};

static void feed_stream(int slot)
{
    if (hist_view()) return;
    unsigned long long t0 = os_now_us();
    unsigned dr = bst.dropped, rec0 = bst.recs;
    int ns0 = bst.n - bst.open_n;
    if (bst_feed(work_m, t0 * 1000ull, bst_hash(RAW[slot].a, RAW[slot].b), RAW[slot].serial & 0xFFFF, len_cfg(), join_ns[bvc.join % 3])) {
        dm_gen = -1;
        env_store(slot);
        if (bst.recs <= rec0) bn_reset();
        bn_update();
        if (busview_layout() != 0 || (bvu.frozen && bvu.scur >= 0)) bvu.gen++;
        int lo = bst.recs <= rec0 ? 0 : ns0 - (int)(bst.dropped - dr);
        stream_scan(lo < 0 ? 0 : lo);
    }
    if (bst.dropped != dr && bvu.scur >= 0) { unsigned d = bst.dropped - dr; bvu.scur = (unsigned)bvu.scur > d ? bvu.scur - (int)d : -1; }
    unsigned long long dt = os_now_us() - t0;
    bvu.feed_us = dt > 1000000 ? 1000000 : (unsigned)dt;
}

static void sure(void)
{
    snd_bus_sure();
    if (bvc.mode == BVM_AUTO) { set_state(BVS_ACTIVE); st_tb = (unsigned)cfg.tb; ui_set_card("", "", "", 0, 0); notice("bus view: click V0 for the knob menu, hold to leave"); }
    else {
        set_state(BVS_OFFER);
        ui_set_card("BUS VIEW", bv_card.title, "click V0 to open the bus view", 1, 12);
    }
}

/* the record of the ring that holds the item (by the serial of its record), -1 if it is gone */
static int raw_of(unsigned short serial)
{
    for (int i = 0; i < NRAW; i++) if (RAW[i].serial && (RAW[i].serial & 0xFFFF) == serial) return i;
    return -1;
}

void busview_record(void)
{
    if (bvu.state == BVS_OFF || bvc.mode == BVM_OFF) { if (bvu.state != BVS_OFF && bvc.mode == BVM_OFF) busview_leave(0); return; }
    if (asleep || !rec.valid) return;
    if (bvu.state == BVS_ACTIVE && (unsigned)cfg.tb != st_tb) {
        if (!hist_view()) { busview_leave(0); notice("bus view: time base changed"); }
        return;
    }
    int hv = hist_view() != 0;
    if (hv != bvu.hist) { bvu.hist = hv; bvu.gen++; dm_gen = -1; }
    unsigned now = os_now_ms();
    static unsigned last_dec_ms;
    if (!hv && now - last_dec_ms < DECODE_GAP_MS) return;
    last_dec_ms = now;
    int slot = raw_pick();
    do_decode(slot);
    int ok = work_m->ok && work_m->bus == bv_card.kind;
    if (ok) feed_stream(slot);
    if (ok && work_m->nerr > 0 && bvu.state == BVS_ACTIVE) snd_status(SND_ST_FAULT);
    if (bvu.state == BVS_CAND || bvu.state == BVS_OFFER) {
        if (!ok) { if (first_ms && now - last_ok_ms > 3 * sure_ms[bvc.sure] + 1000) { cons = 0; first_ms = 0; } if (bvu.state == BVS_CAND) return; }
        else {
            if (!first_ms) first_ms = now;
            last_ok_ms = now; cons++;
        }
        if (ok) { struct bv_model *t = cur_m; cur_m = work_m; work_m = t; raw_cur = slot; post_model(cur_m); }
        if (bvu.state == BVS_CAND && cons >= 3 && first_ms && now - first_ms >= sure_ms[bvc.sure]) sure();
        return;
    }
    /* active */
    if (bvu.frozen && !hv) { if (ok) last_ok_ms = now; bvu.age_ms = now - last_ok_ms; return; }
    if (ok) {
        unsigned h0 = model_hash(cur_m), h1 = model_hash(work_m);
        struct bv_model *t = cur_m; cur_m = work_m; work_m = t; raw_cur = slot;
        post_model(cur_m);
        last_ok_ms = now;
        if (h0 != h1 || bvu.stale || bvu.cur >= 0) { bvu.stale = 0; bvu.gen++; if (bvu.cur >= cur_m->n_ev) bvu.cur = -1; host_dump(); }
        if (hv && want_find) { find_in_record(want_find); want_find = 0; }
    } else if (!bvu.stale) { bvu.stale = 1; bvu.gen++; }
    bvu.age_ms = now - last_ok_ms;
}

void busview_card(const struct det_card *top, int tb)
{
    (void)tb;
    if (bvc.mode == BVM_OFF) return;
    int ok = top && top->bus && top->conf >= 80 && bvd_supported(top->kind);
    if (bvu.state == BVS_OFF) {
        if (!ok || dis_has(class_key(top)) || !rec.valid || cfg.mode != MODE_RUN) return;
        bv_card = *top; key_cur = class_key(top); cur_m->bus = 0; work_m->bus = 0; card_period = sample_period_ns(cfg.tb);
        cons = 0; first_ms = 0; miss = 0; bvu.nrec = 0;
        set_state(BVS_CAND);
        return;
    }
    if (ok && class_key(top) == key_cur) { miss = 0; bv_card = *top; card_period = sample_period_ns(cfg.tb); return; }
    /* a record of a DMX universe without a break is a plain 250 kBd 8N2 stream to the recognition: the DMX view stays open (the decoder places such a run) */
    if (bv_card.kind == DK_DMX && top && top->bus && top->src == bv_card.src && (top->kind == DK_DMX ? top->conf >= 40 : top->kind == DK_UART && top->conf >= 60 && top->rate >= 245000 && top->rate <= 255000)) { miss = 0; return; }
    if (cfg.mode != MODE_RUN) return;
    if (++miss >= (bvu.state == BVS_ACTIVE ? 3 : 2)) {
        int was = bvu.state == BVS_ACTIVE;
        busview_leave(0);
        if (was) notice("bus view: signal changed");
    }
}

/* V0 */
static int step_ev(int dir)
{
    const struct bv_model *m = cur_m;
    int i = bvu.cur;
    for (int n = 0; n < m->n_ev + 1; n++) {
        i = i < 0 ? (dir > 0 ? 0 : m->n_ev - 1) : i + dir;
        if (i < 0 || i >= m->n_ev) return -1;
        if (busview_ev_visible(i)) return i;
    }
    return -1;
}

/* visibility of a stream item (the filters of the page Bus) */
static int item_msg_id(int i)
{
    unsigned g = bst.it[i].gmsg;
    for (int k = i; k >= 0 && k > i - 24 && bst.it[k].gmsg == g; k--) if (bst.it[k].kind == EK_CAN_ID || bst.it[k].kind == EK_ADDR || bst.it[k].kind == EK_MB_ADDR) return (int)bst.it[k].v; else if (bst.it[k].kind == EK_LIN_PID) return (int)(bst.it[k].v & 63);
    for (int k = i; k < bst.n && k < i + 24 && bst.it[k].gmsg == g; k++) if (bst.it[k].kind == EK_CAN_ID || bst.it[k].kind == EK_ADDR || bst.it[k].kind == EK_MB_ADDR) return (int)bst.it[k].v; else if (bst.it[k].kind == EK_LIN_PID) return (int)(bst.it[k].v & 63);
    return -1;
}
static int item_visible(int i)
{
    if (i < 0 || i >= bst.n) return 0;
    const struct bs_item *t = &bst.it[i];
    if (bvc.filter == 1 && !(t->flags & (FL_ERR | FL_PAR | FL_FRM | FL_NACK))) return 0;
    if (bvu.idf_on && item_msg_id(i) != bvu.idf_val) return 0;
    return 1;
}
static int step_item(int from, int dir)
{
    for (int i = from + dir; i >= 0 && i < bst.n; i += dir) if (item_visible(i)) return i;
    return -1;
}

/* the cursor moved to stream item i: show its record (from the ring) with the event under the cursor */
static void select_item(int i)
{
    bvu.scur = i;
    bvu.cur = -1;
    bvu.env = 0;
    if (i >= 0 && i < bst.n && cur_m->bus != DK_DMX && raw_of(bst.it[i].rec) < 0) {
        for (int k = 0; k < NENV && !bvu.env; k++) if (ENV[k].serial == bst.it[i].rec && ENV[k].period) {
            bvu.env = k + 1;
            bvu.env_s = (int)(((long long)bst.it[i].t - (long long)ENV[k].org) / (long long)(ENV[k].period ? ENV[k].period : 1));
        }
    }
    if (i >= 0 && i < bst.n && cur_m->bus != DK_DMX) {
        const struct bs_item *t = &bst.it[i];
        int slot = raw_of(t->rec);
        if (slot >= 0 && slot != raw_cur) {
            struct bv_opts o = {bvc.spi_lsb, bvc.ws_rgb, (unsigned short)busview_ws_len()};
            work_m->bus = 0;
            bvd_decode(work_m, RAW[slot].a, RAW[slot].b, RAW[slot].period, &bv_card, &o);
            if (work_m->bus) { struct bv_model *tm = cur_m; cur_m = work_m; work_m = tm; raw_cur = slot; post_model(cur_m); }
        }
        if (slot >= 0 && slot == raw_cur && t->ev < cur_m->n_ev && cur_m->ev[t->ev].kind == t->kind) bvu.cur = t->ev;
    }
}

static int newest_in_record(void)
{
    unsigned short r = raw_cur >= 0 ? (unsigned short)(RAW[raw_cur].serial & 0xFFFF) : 0;
    int found = 0;
    for (int i = 0; i < bst.n && !found; i++) found = bst.it[i].rec == r;
    if (!found && bst.n) r = bst.it[bst.n - 1].rec;
    for (int i = 0; i < bst.n; i++) if (bst.it[i].rec == r && bst.it[i].kind != EK_GAP) return i;
    return bst.n - 1;
}

int busview_hook(int what)
{
    if (bvu.state == BVS_OFFER && what == BVK_CLICK) { set_state(BVS_ACTIVE); st_tb = (unsigned)cfg.tb; return 1; }
    if (!busview_active()) return 0;
    if (what == BVK_LEFT || what == BVK_RIGHT) {
        int dir = what == BVK_RIGHT ? 1 : -1;
        int lay = busview_layout();
        if (BV_IS_CAN(cur_m->bus) && lay == 2) {
            int cur = -1, pick = -1;
            for (int i = 0; i < bnt.count; i++) if (bvu.ncur >= 0 && (int)bnt.n[i].id == bvu.ncur && cur < 0) cur = i;
            for (int i = cur < 0 ? (dir > 0 ? 0 : bnt.count - 1) : cur + dir; i >= 0 && i < bnt.count && pick < 0; i += dir) if (busview_node_visible(i)) pick = i;
            if (pick >= 0) bvu.ncur = (int)bnt.n[pick].id;
            else if (dir > 0 && bvu.ncur >= 0) { bvu.ncur = -1; notice("bus view: live again"); }
        } else if (cur_m->bus == DK_DMX && lay >= 1) {
            int lo = lay == 2 ? 1 : 0;
            if (!bvu.frozen) { bvu.frozen = 1; bvu.scur = -1; }
            int s = bvu.scur < 0 ? (dir > 0 ? lo - 1 : 513) : bvu.scur;
            for (s += dir; s >= lo && s <= 512 && !bst.dmx_have[s]; s += dir) {}
            if (s >= lo && s <= 512) bvu.scur = s;
        } else if (cur_m->bus == DK_WS2812 && lay == 2 && !bvu.hist) {
            if (!bvu.frozen) { bvu.frozen = 1; bvu.scur = -1; }
            int s = bvu.scur < 0 ? (dir > 0 ? -1 : WS_MAX) : bvu.scur;
            for (s += dir; s >= 0 && s < WS_MAX && !bst.ws_have[s]; s += dir) {}
            if (s >= 0 && s < WS_MAX) bvu.scur = s;
        } else if (bvu.hist || cur_m->bus == DK_DMX) {
            if (!bvu.frozen) { bvu.frozen = 1; bvu.cur = -1; }
            int i = step_ev(dir);
            if (i >= 0) bvu.cur = i;
        } else {
            if (!bvu.frozen) {
                int i0 = newest_in_record();
                bvu.frozen = 1;
                int i = i0;
                if (dir < 0) { i = bst.n - 1; while (i >= 0 && !item_visible(i)) i--; if (i < 0) i = i0; }
                else while (i < bst.n && !item_visible(i)) i++;
                select_item(i < bst.n ? i : -1);
            } else {
                int from = bvu.scur < 0 ? (dir > 0 ? -1 : bst.n) : bvu.scur;
                int i = step_item(from, dir);
                if (i >= 0) select_item(i);
                else if (dir > 0) { bvu.frozen = 0; bvu.scur = -1; bvu.cur = -1; bvu.zoom = 0; bvu.gen++; dm_gen = -1; notice("bus view: live again"); host_dump(); return 1; }
            }
        }
        bvu.gen++; dm_gen = -1; host_dump();
        return 1;
    }
    if (what == BVK_HOLD) { busview_leave(1); notice("bus view closed (menu Bus: NOW, FORGET)"); return 1; }
    return 0;
}

/* search (busgold.c bq_*): hits, stop at hit, find */
char *busview_query_text(char *p)
{
    switch (bq.kind) {
    case BQ_ADDR: p = put_str(p, "addr 0x"); return put_hex(p, bq.v & 0x7F, 2);
    case BQ_BYTE: p = put_str(p, "byte 0x"); return put_hex(p, bq.v & 0xFF, 2);
    case BQ_ID: p = put_str(p, "id 0x"); return put_hex(p, bq.v, bq.v > 0xFFF ? 8 : 3);
    case BQ_ERR: return put_str(p, "error");
    case BQ_TEXT: *p++ = '"'; for (int i = 0; i < bq.tn; i++) *p++ = bq.text[i]; *p++ = '"'; return p;
    }
    return put_str(p, "off");
}

/* history search type Bus: a stored record is decoded with the card of the view and the events are tested; only for records of the time base the card was found at */
int busview_search_rec(const signed char *a, const signed char *b, unsigned period_ns, unsigned *score)
{
    *score = 0;
    if (!busview_search_ready() || period_ns != card_period) return 0;
    struct bv_opts o = {bvc.spi_lsb, bvc.ws_rgb, (unsigned short)busview_ws_len()};
    MS.bus = 0;
    bvd_decode(&MS, a, b ? b : a, period_ns, &bv_card, &o);
    if (!MS.ok || MS.bus != bv_card.kind) return 0;
    unsigned n = (unsigned)bq_count_model(&MS);
    *score = n;
    return n > 0;
}
int busview_search_ready(void) { return bq_ready() && bv_card.kind && bv_card.kind != DK_DMX; }

static int str_len(const char *s) { int n = 0; while (s[n]) n++; return n; }

static void hit_text(char *out, int i)
{
    const struct bs_item *t = &bst.it[i];
    struct bv_ev x;
    x.s = 0; x.e = 1; x.v = t->v; x.msg = 0; x.idx = t->idx; x.b0 = 0; x.kind = t->kind; x.flags = t->flags; x.lane = 0; x.nb = 0;
    char *p = put_str(out, "bus hit: ");
    p = busview_ev_text_x(p, &x);
    *p = 0;
}

static void query_changed(void)
{
    bvu.hits = 0; last_hit_t = 0; want_find = 0;
    hist_search_cancel();
    for (int i = 0; i < bst.n; i++) bst.it[i].hit = 0;
    if (bq_ready() && bst.n) { unsigned long long lt = 0; bvu.hits = (unsigned)bq_stream(0, 0, &lt); last_hit_t = lt; }
    bvu.gen++; dm_gen = -1; mk_gen = -1;
    settings_save();
    host_dump();
}

/* The golden bus lives in its own file (busgold.bin, flash, written only when the reference is saved), read once. One buffer for all file work. */
static unsigned char gold_buf[GD_FILE_MAX];
static int gold_read(void)
{
    long fd = os_open(os_ui_path(8), OS_RDONLY, 0);
    if (fd < 0) return 1;
    long n = os_read(fd, gold_buf, (long)sizeof gold_buf);
    os_close(fd);
    if (n <= 0) return 1;
    return gd_unpack(gold_buf, (int)n) ? 2 : 0;
}
static void gold_ensure(void)
{
    if (gold_loaded) return;
    gold_loaded = 1;
    if (gold_read() == 2) { gd_on = 0; notice("golden bus: file damaged, ignored"); }
}
/* written to busgold.tmp first and renamed over busgold.bin when complete: a power loss or full flash keeps the old reference */
static int gold_save(void)
{
    int n = gd_pack(gold_buf, (int)sizeof gold_buf);
    if (!n) return 1;
    char tp[320];
    const char *fp = os_ui_path(8);
    int l = 0;
    while (fp[l] && l < (int)sizeof tp - 5) { tp[l] = fp[l]; l++; }
    if (fp[l]) return 2;
    int e = l;
    if (e > 4 && tp[e - 4] == '.' && tp[e - 3] == 'b' && tp[e - 2] == 'i' && tp[e - 1] == 'n') e -= 3;     /* busgold.bin -> busgold.tmp */
    else tp[e++] = '.';
    tp[e++] = 't'; tp[e++] = 'm'; tp[e++] = 'p'; tp[e] = 0;
    long fd = os_open(tp, OS_WR_TRUNC, 0644);
    if (fd < 0) return 2;
    long w = os_write(fd, gold_buf, n);
    os_close(fd);
    if (w != n || os_rename(tp, fp) != 0) { os_unlink(tp); return 2; }
    return 0;
}

static const char *bus_nm(int bus)
{
    switch (bus) { case DK_UART: return "UART"; case DK_I2C: return "I2C"; case DK_SPI: return "SPI"; case DK_CAN: return "CAN"; case DK_CANFD: return "CAN FD"; case DK_LIN: return "LIN"; case DK_MODBUS: return "Modbus"; case DK_ONEWIRE: return "1-Wire"; case DK_DMX: return "DMX"; case DK_WS2812: return "WS2812"; }
    return "bus";
}

static int gold_do_save(void)
{
    gold_ensure();
    int n = gd_capture();
    if (n == -2) { notice("golden bus: DMX is not supported"); return 2; }
    if (n < 0) { notice("golden bus: no complete message in the stream yet"); return 2; }
    gd_on = 1;
    if (gold_save()) { notice("golden bus kept, but the file could not be written"); return 3; }
    char t[64], *p = put_str(t, "golden bus saved: "); p = put_uint(p, (unsigned)n); p = put_str(p, " events, "); p = put_uint(p, (unsigned)gold.nmsg); p = put_str(p, " messages"); *p = 0;
    notice(t);
    for (int i = 0; i < bst.n; i++) bst.it[i].dev = 0;
    bvu.gen++; dm_gen = -1; mk_gen = -1;
    sug_force();
    return 0;
}
static void gold_do_clear(void)
{
    gold_ensure();
    gd_clear(); gd_on = 0;
    os_unlink(os_ui_path(8));
    for (int i = 0; i < bst.n; i++) bst.it[i].dev = 0;
    bvu.gen++; dm_gen = -1; mk_gen = -1;
    sug_force();
}

/* the golden bus: new complete messages of the stream against the reference (also called when the check is switched on or the counters start again) */
static void golden_scan(void)
{
    gold_ensure();
    if (gd_on && gd_have()) {
        unsigned nd = gd_compare();
        if (nd) {
            bvu.gen++; dm_gen = -1; mk_gen = -1;
            snd_status(SND_ST_DEV);
            sug_force();
            host_dump();
            unsigned now = os_now_ms();
            if (!gd_card_ms || now - gd_card_ms > 500) {
                gd_card_ms = now ? now : 1;
                char l1[48], l2[48], *p = put_uint(l1, gd_total()); p = put_str(p, " deviations in "); p = put_uint(p, gds.msgs); p = put_str(p, " messages"); *p = 0;
                p = put_str(l2, "last: "); p = put_str(p, gds.last_what == DV_DIFF ? "other value 0x" : gds.last_what == DV_EXTRA ? "extra event 0x" : gds.last_what == DV_MISS ? "events missing after 0x" : "timing off at 0x");
                p = put_hex(p, gds.last_v, 2); *p = 0;
                ui_set_card("GOLDEN BUS", l1, l2, 3, 4);
            }
        }
    }
}

/* the stream grew from item lo on: hits of the search condition (counter, tick, tone, stop), then the golden bus */
static void stream_scan(int lo)
{
    if (bq_ready()) {
        unsigned long long lt = 0;
        int ctx = bq_context(lo);
        int n = bq_stream(ctx, lo, &lt);
        if (n > 0 && lt > last_hit_t + 4ull * bst.period_ns) {
            last_hit_t = lt; bvu.hits += (unsigned)n; bvu.gen++; dm_gen = -1; mk_gen = -1; host_dump();
            int hi = -1;
            for (int i = bst.n - 1; i >= 0 && hi < 0; i--) if (bst.it[i].hit && bst.it[i].t == lt) hi = i;
            snd_hit_tick();
            snd_status(SND_ST_HIT);
            sug_force();
            if (hi >= 0 && bvc.stop_hit && cfg.mode == MODE_RUN) {
                char t[112];
                hit_text(t, hi);
                int stored = hist_store_current();
                otd_set_mode(MODE_STOP);
                if (hist_auto_pin() & 1) {
                    if (!stored || hist_pin(0xFFFF) != 0) put_str(t + str_len(t), "  (record not stored)");
                }
                if (busview_active()) { bvu.frozen = 1; select_item(hi); }
                notice(t);
                host_dump();
            }
        }
    }
    golden_scan();
}

/* the golden comparison works in slices (busgold.c gd_compare): what is left after a slice goes on here, between two other jobs of the main loop */
void busview_poll(void)
{
    if (gd_more()) golden_scan();
}

/* marks of the events: bit 0 = matches the search condition, bits 1.. = DV_* << 1 (golden bus) */
static void mk_build(void)
{
    if (mk_gen == (int)bvu.gen) return;
    mk_gen = (int)bvu.gen;
    for (int i = 0; i < BV_MAXEV; i++) mk_rec[i] = 0;
    if (!cur_m->bus) return;
    if (bq_ready()) {
        static unsigned char h[BV_MAXEV];
        bq_model(cur_m, h);
        for (int i = 0; i < cur_m->n_ev && i < BV_MAXEV; i++) if (h[i]) mk_rec[i] |= 1;
    }
    if (!bvu.hist && raw_cur >= 0) {
        unsigned short r = (unsigned short)(RAW[raw_cur].serial & 0xFFFF);
        for (int i = 0; i < bst.n; i++) {
            const struct bs_item *t = &bst.it[i];
            if (t->rec != r || t->ev >= cur_m->n_ev || cur_m->ev[t->ev].kind != t->kind) continue;
            mk_rec[t->ev] |= (unsigned char)(t->dev << 1);
        }
    }
}
int busview_mark(int ev) { mk_build(); return ev >= 0 && ev < cur_m->n_ev && ev < BV_MAXEV ? mk_rec[ev] : 0; }
int busview_dmark(int ev)
{
    dm_build();
    if (bvu.hist) return busview_mark(ev);
    if (ev < 0 || ev >= MD.n_ev || MD.ev[ev].kind == EK_GAP) return 0;
    int i = dm_map[ev];
    return i >= 0 && i < bst.n ? (bst.it[i].hit | bst.it[i].dev << 1) : 0;
}
const char *busview_mark_text(int mk)
{
    if (mk & (DV_DIFF << 1)) return "GOLDEN: other value";
    if (mk & (DV_EXTRA << 1)) return "GOLDEN: not in the reference";
    if (mk & (DV_MISS << 1)) return "GOLDEN: events missing after this";
    if (mk & (DV_TIME << 1)) return "GOLDEN: timing outside the tolerance";
    if (mk & 1) return "FOUND";
    return "";
}

/* header of the view: counters of the search and the golden bus */
char *busview_status(char *p)
{
    if (bq_ready()) { p = put_str(p, "   find "); p = busview_query_text(p); p = put_str(p, ": "); p = put_uint(p, bvu.hits); p = put_str(p, bvu.hits == 1 ? " hit" : " hits"); }
    if (gd_on && gd_have()) { p = put_str(p, "   golden: "); p = put_uint(p, gd_total()); p = put_str(p, gd_total() == 1 ? " deviation" : " deviations"); }
    return p;
}

static void find_in_record(int dir)
{
    mk_build();
    int pick = -1;
    for (int i = 0; i < cur_m->n_ev; i++) if ((mk_rec[i] & 1) && busview_ev_visible(i)) { pick = i; if (dir > 0) break; }
    if (pick >= 0) { bvu.frozen = 1; bvu.cur = pick; bvu.gen++; host_dump(); }
}

static int find_item(int from, int d)
{
    for (int i = from + d; i >= 0 && i < bst.n; i += d) if (bst.it[i].hit && item_visible(i)) return i;
    return -1;
}

/* FIND NEXT / PREVIOUS (dir 0 / 1): the next hit in the stream (live view), else in the shown stored record, else the next stored record with a hit
 * (the history search of type Bus is started first: it runs in the background, press again when it is done). 0 shown, 1 search started, 2 nothing */
int busview_find(int dir)
{
    if (!bq_ready()) { notice("find: set FIND on the Bus page first (address, byte, ID, error, text)"); return 2; }
    int d = dir ? -1 : 1;
    if (busview_active() && !bvu.hist && cur_m->bus != DK_DMX) {
        int from = bvu.frozen && bvu.scur >= 0 ? bvu.scur : (d > 0 ? -1 : bst.n);
        int i = find_item(from, d);
        if (i >= 0) { bvu.frozen = 1; select_item(i); bvu.gen++; dm_gen = -1; host_dump(); return 0; }
        if (hist_count() == 0 || bvu.frozen) { notice(d > 0 ? "find: no later hit in the stream" : "find: no earlier hit in the stream"); if (!hist_count()) return 2; }
    } else if (busview_active() && bvu.hist) {
        mk_build();
        int from = bvu.cur, pick = -1;
        for (int i = from + d; i >= 0 && i < cur_m->n_ev && pick < 0; i += d) if ((mk_rec[i] & 1) && busview_ev_visible(i)) pick = i;
        if (pick >= 0) { bvu.frozen = 1; bvu.cur = pick; bvu.gen++; host_dump(); return 0; }
    }
    if (!hist_count()) { notice("find: no hit, the history is empty"); return 2; }
    if (!busview_search_ready()) { notice("find: the history search needs a bus the view has found"); return 2; }
    if (hist_search_state() == 2 && hist_search_type() == SR_BUS) {
        if (!hist_hits()) { notice("find: no stored record has a hit"); return 2; }
        int p = hist_search_jump(dir);
        if (!p) { notice("find: no further stored record with a hit"); return 2; }
        want_find = d;
        return 0;
    }
    if (hist_search_start(SR_BUS, 0, 0, 0, 0, 0)) { notice("find: the history search could not start"); return 2; }
    notice("find: searching the stored records, press again when done");
    return 1;
}

int busview_query_set(int kind, unsigned v, const char *text, int tn)
{
    if (kind < 0 || kind >= BQ_N || tn < 0 || tn > BQ_TEXT_MAX) return 1;
    if (kind == BQ_ADDR && v > 0x7F) return 1;
    if (kind == BQ_BYTE && v > 0xFF) return 1;
    if (kind == BQ_ID && v > 0x1FFFFFFF) return 1;
    if (kind == BQ_TEXT && tn < 1) return 1;
    if (kind == BQ_TEXT) for (int i = 0; i < tn; i++) if ((unsigned char)text[i] < 32 || (unsigned char)text[i] > 126) return 1;
    bq.kind = (unsigned char)kind; bq.v = v; bq.tn = (unsigned char)tn;
    for (int i = 0; i < BQ_TEXT_MAX; i++) bq.text[i] = i < tn && text ? text[i] : 0;
    query_changed();
    return 0;
}

/* link command 0x6e op 14 (golden bus) and op 15 (search): out[0] = result, then the answer; returns the length. docs/bus_view.md sections 12, 13 */
static void w32le(unsigned char **q, unsigned v) { *(*q)++ = (unsigned char)v; *(*q)++ = (unsigned char)(v >> 8); *(*q)++ = (unsigned char)(v >> 16); *(*q)++ = (unsigned char)(v >> 24); }
int busview_link(const unsigned char *p, int n, unsigned char *out)
{
    int op = n > 0 ? p[0] : 0, cmd = n > 1 ? p[1] : 0, arg = n > 2 ? p[2] : 0;
    unsigned char *q = out + 1;
    out[0] = 0;
    gold_ensure();
    if (op == 14) {
        switch (cmd) {
        case 0: { int r = gold_do_save(); out[0] = (unsigned char)r; *q++ = (unsigned char)gold.n; *q++ = (unsigned char)(gold.n >> 8); break; }
        case 1: gold_do_clear(); break;
        case 2:
            *q++ = (unsigned char)gold.n; *q++ = (unsigned char)(gold.n >> 8); *q++ = (unsigned char)gold.nmsg; *q++ = (unsigned char)(gold.nmsg >> 8);
            *q++ = (unsigned char)gold.bus; *q++ = gd_on; *q++ = gd_tol;
            w32le(&q, gds.msgs); w32le(&q, gds.okmsgs); w32le(&q, gds.devmsgs); w32le(&q, gds.diff); w32le(&q, gds.extra); w32le(&q, gds.miss); w32le(&q, gds.time);
            *q++ = gds.last_what; *q++ = (unsigned char)gds.last_kind; w32le(&q, gds.last_v); *q++ = os_file_size(os_ui_path(8)) > 0;
            break;
        case 3: if (arg > 1) out[0] = 1; else if (arg && !gd_have()) out[0] = 2; else { gd_on = (unsigned char)arg; if (gd_on) { gd_reset_counts(1); golden_scan(); } settings_save(); bvu.gen++; sug_force(); } break;
        case 4: if (arg > 3) out[0] = 1; else { gd_tol = (unsigned char)arg; settings_save(); } break;
        case 5: gd_reset_counts(arg != 0); for (int i = 0; i < bst.n; i++) bst.it[i].dev = 0; bvu.gen++; dm_gen = -1; mk_gen = -1; if (arg) golden_scan(); break;
        case 6: gold_loaded = 1; out[0] = (unsigned char)(gold_read() ? 2 : 0); break;                  /* a missing or damaged file leaves the reference in memory alone */
        case 7: {
            int k = bst.n < 400 ? bst.n : 400, base = bst.n - k;
            *q++ = (unsigned char)k; *q++ = (unsigned char)(k >> 8);
            for (int i = 0; i < k; i++) *q++ = (unsigned char)(bst.it[base + i].hit | bst.it[base + i].dev << 1);
            break;
        }
        case 8: {                                               /* the newest items: mark, kind, flags, gap, value u32 */
            int k = bst.n < 200 ? bst.n : 200, base = bst.n - k;
            *q++ = (unsigned char)k; *q++ = (unsigned char)(k >> 8);
            for (int i = 0; i < k; i++) { const struct bs_item *t = &bst.it[base + i]; *q++ = (unsigned char)(t->hit | t->dev << 1); *q++ = t->kind; *q++ = t->flags; *q++ = t->gap; w32le(&q, t->v); }
            break;
        }
        default: out[0] = 1; break;
        }
        return (int)(q - out);
    }
    switch (cmd) {
    case 0: {                                                   /* set: kind, value u32, length, text */
        if (n < 8) { out[0] = 1; break; }
        unsigned v = (unsigned)p[3] | (unsigned)p[4] << 8 | (unsigned)p[5] << 16 | (unsigned)p[6] << 24;
        int tn = p[7];
        if (tn > BQ_TEXT_MAX || n < 8 + tn) { out[0] = 1; break; }
        out[0] = (unsigned char)busview_query_set(arg, v, (const char *)p + 8, tn);
        break;
    }
    case 1:
        *q++ = bq.kind; *q++ = bq.tn; w32le(&q, bq.v);
        for (int i = 0; i < BQ_TEXT_MAX; i++) *q++ = (unsigned char)bq.text[i];
        w32le(&q, bvu.hits); *q++ = bvc.stop_hit; *q++ = (unsigned char)bvu.hist;
        *q++ = (unsigned char)hist_search_state(); *q++ = (unsigned char)(hist_search_type() == SR_BUS); *q++ = (unsigned char)(hist_hits() & 255);
        break;
    case 2: out[0] = (unsigned char)busview_find(arg ? 1 : 0); break;
    case 3: if (arg > 1) out[0] = 1; else { bvc.stop_hit = (unsigned char)arg; settings_save(); bvu.gen++; } break;
    case 4: out[0] = (unsigned char)(snd_status(arg) ? 1 : 0); break;
    case 5: bvu.hits = 0; last_hit_t = 0; break;
    default: out[0] = 1; break;
    }
    return (int)(q - out);
}

static const char *const radix_n[4] = {"Hex", "Decimal", "ASCII", "Binary"};
static const char *const curve_n[3] = {"Real", "Rebuilt", "Both"};
static const char *const hil_n[4] = {"None", "Address / ID", "Data", "Errors"};
static const char *const mode_n[3] = {"Off", "Offer", "Auto"};
static const char *const sure_n[5] = {"0.5 s", "1 s", "1.5 s", "3 s", "5 s"};
static const char *const ws_n[6] = {"GRB", "RGB", "BRG", "GBR", "RBG", "BGR"};
static const char *const corner_n[4] = {"top left", "top right", "bottom left", "bottom right"};
static const char *lay_name(int lay, int bus)
{
    if (lay == 0) return "Timeline";
    if (lay == 1) return "Table";
    return BV_IS_CAN(bus) ? "Nodes" : bus == DK_DMX ? "Grid" : bus == DK_WS2812 ? "Matrix" : bus == DK_UART ? "Text" : "Table";
}
static const char *const join_n[3] = {"Strict", "Normal", "Loose"};
static const char *const kind_n[BQ_N] = {"Off", "I2C address", "Data byte", "CAN ID", "Error", "Text"};
static const char *const gold_tol_n[4] = {"Off", "10 %", "25 %", "50 %"};

/* the value of the search condition: V0 steps by one, a click by 16 (addresses, bytes, IDs) or appends a character (text, up to 8) */
static unsigned query_max(void) { return bq.kind == BQ_ADDR ? 0x7F : bq.kind == BQ_BYTE ? 0xFF : 0x7FF; }
void busview_query_step(int dir)
{
    if (bq.kind == BQ_TEXT) {
        if (!bq.tn) { bq.text[0] = 'A'; bq.tn = 1; }
        int c = (unsigned char)bq.text[bq.tn - 1] + (dir > 0 ? 1 : -1);
        if (c < 32) c = 126;
        if (c > 126) c = 32;
        bq.text[bq.tn - 1] = (char)c;
    } else if (bq.kind != BQ_OFF && bq.kind != BQ_ERR) {
        unsigned m = query_max();
        bq.v = dir > 0 ? (bq.v >= m ? 0 : bq.v + 1) : (bq.v == 0 ? m : bq.v - 1);
    } else { notice("find: choose what to look for first (FIND)"); return; }
    query_changed();
    host_dump();
}
static void query_value_press(void)
{
    if (bq.kind == BQ_TEXT) {
        if (bq.tn >= BQ_TEXT_MAX) { for (int k = 0; k < BQ_TEXT_MAX; k++) bq.text[k] = 0; bq.text[0] = 'A'; bq.tn = 1; }
        else { bq.text[bq.tn] = bq.tn ? bq.text[bq.tn - 1] : 'A'; bq.tn++; }
    } else if (bq.kind != BQ_OFF && bq.kind != BQ_ERR) { unsigned m = query_max(); bq.v = bq.v + 16 > m ? bq.v & 15 : bq.v + 16; }
    else notice("find: choose what to look for first (FIND)");
}

int busview_menu_item(int i, const char **label, char *value, int *state)
{
    char *p = value;
    *state = 0;
    switch (i) {
    case 0: *label = "VIEW"; put_str(p, mode_n[bvc.mode]); *state = bvc.mode ? 1 : 2; return 1;
    case 1: *label = "NOW"; put_str(p, bvu.state == BVS_ACTIVE ? "open (leave)" : bvu.state == BVS_OFFER ? "sure (open)" : bvu.state == BVS_CAND ? "seen (open)" : "no bus"); *state = bvu.state == BVS_ACTIVE ? 1 : 0; return 1;
    case 2: *label = "RADIX"; put_str(p, radix_n[bvc.radix]); return 1;
    case 3: *label = "GROUP"; p = put_uint(p, 1u << bvc.group); put_str(p, bvc.group ? " bytes" : " byte"); return 1;
    case 4: *label = "CURVE"; put_str(p, curve_n[bvc.curve]); return 1;
    case 5: *label = "FILTER"; put_str(p, bvc.filter ? "Errors only" : "All"); *state = bvc.filter ? 1 : 0; return 1;
    case 6: *label = "ID FILTER"; if (bvu.idf_on) { p = put_str(p, "0x"); put_hex(p, (unsigned)bvu.idf_val, bvu.idf_val > 255 ? 3 : 2); *state = 1; } else put_str(p, "Off"); return 1;
    case 7: *label = "HIGHLIGHT"; put_str(p, hil_n[bvc.hilite]); return 1;
    case 8: *label = "HOLD"; put_str(p, bvu.frozen ? "Held" : "Live"); *state = bvu.frozen ? 2 : 0; return 1;
    case 9: *label = "ZOOM"; if (!bvu.zoom) put_str(p, "Fit"); else { p = put_uint(p, bvu.zoom); put_str(p, bvu.zoom >= 22 ? "  bits" : bvu.zoom >= 12 ? "  event" : "  in"); } return 1;
    case 10: *label = "SPI LINE"; put_str(p, bvc.spi_miso ? "MISO" : "MOSI"); return 1;
    case 11: *label = "SPI ORDER"; put_str(p, bvc.spi_lsb ? "LSB first" : "MSB first"); return 1;
    case 12: *label = "WS ORDER"; { int o = bvc.ws_rgb % WS_ORDERS; p = put_str(p, ws_n[o % 6]); put_str(p, o >= 6 ? "W  4 byte" : "  3 byte"); } return 1;
    case 13: *label = "SURE AFTER"; put_str(p, sure_n[bvc.sure]); return 1;
    case 14: *label = "FORGET"; p = put_uint(p, (unsigned)ndis); put_str(p, " left"); return 1;
    case 15: *label = "COST"; p = put_uint(p, bvu.cost_us); p = put_str(p, " us dec, "); p = put_uint(p, bvu.draw_us / 1000); p = put_str(p, " ms draw"); *state = 3; return 1;
    case 16: *label = "LAYOUT"; put_str(p, lay_name(busview_layout(), view_bus())); return 1;
    case 17: *label = "DMX SLOTS"; if (!bvc.dmx_len) { p = put_str(p, "Learn"); if (bst.dmx_len) { *p++ = ' '; put_uint(p, (unsigned)bst.dmx_len); } } else put_uint(p, dmx_lens[bvc.dmx_len]); return 1;
    case 18: *label = "JOIN"; put_str(p, join_n[bvc.join % 3]); return 1;
    case 19: *label = "STREAM"; p = put_uint(p, (unsigned)bst.n); p = put_str(p, " ev, "); p = put_uint(p, bst.gaps); put_str(p, " gaps"); *state = 3; return 1;
    case 20: *label = "FIND"; put_str(p, kind_n[bq.kind % BQ_N]); *state = bq.kind ? 1 : 0; return 1;
    case 21: *label = "FIND VALUE";
        switch (bq.kind) {
        case BQ_ADDR: p = put_str(p, "0x"); put_hex(p, bq.v & 0x7F, 2); break;
        case BQ_BYTE: p = put_str(p, "0x"); p = put_hex(p, bq.v & 0xFF, 2); if ((bq.v & 0xFF) >= 32 && (bq.v & 0xFF) < 127) { p = put_str(p, " '"); *p++ = (char)(bq.v & 0xFF); *p++ = '\''; *p = 0; } break;
        case BQ_ID: p = put_str(p, "0x"); put_hex(p, bq.v, bq.v > 0xFFF ? 8 : 3); break;
        case BQ_TEXT: *p++ = '"'; for (int k = 0; k < bq.tn; k++) *p++ = bq.text[k]; *p++ = '"'; *p = 0; break;
        default: put_str(p, "-"); break;
        }
        return 1;
    case 22: *label = "FIND NEXT"; p = put_uint(p, bvu.hits); put_str(p, bvu.hits == 1 ? " hit" : " hits"); *state = bvu.hits ? 1 : 0; return 1;
    case 23: *label = "FIND PREVIOUS"; put_str(p, bq_ready() ? "press" : "-"); return 1;
    case 24: *label = "STOP AT HIT"; put_str(p, bvc.stop_hit ? "On" : "Off"); *state = bvc.stop_hit ? 1 : 2; return 1;
    case 25: gold_ensure(); *label = "GOLDEN BUS";
        if (gd_have()) { p = put_uint(p, (unsigned)gold.n); p = put_str(p, " ev "); put_str(p, bus_nm(gold.bus)); *state = 1; } else put_str(p, "save");
        return 1;
    case 26: *label = "GOLDEN CHECK"; put_str(p, gd_on && gd_have() ? "On" : "Off"); *state = gd_on && gd_have() ? 1 : 2; return 1;
    case 27: *label = "GOLDEN TIMING"; put_str(p, gold_tol_n[gd_tol & 3]); return 1;
    case 28: *label = "GOLDEN DEV"; p = put_uint(p, gd_total()); p = put_str(p, " in "); put_uint(p, gds.msgs); *state = gd_total() ? 3 : 0; return 1;
    case 29: *label = "GOLDEN CLEAR"; put_str(p, gd_have() ? "press" : "-"); return 1;
    case 30: *label = "GRID";
        if (view_bus() == DK_DMX) { int c, r; bn_dmx_grid(bvc.dmx_grid, &c, &r); p = put_uint(p, (unsigned)c); p = put_str(p, " x "); p = put_uint(p, (unsigned)r); put_str(p, " slots"); }
        else if (view_bus() == DK_WS2812) { int g = bvc.ws_grid % BN_WS_GRIDS; if (!g) put_str(p, "Strip"); else { p = put_uint(p, bn_ws_grid_w[g]); p = put_str(p, " x "); p = put_uint(p, bn_ws_grid_h[g]); put_str(p, " LEDs"); } }
        else put_str(p, "-");
        return 1;
    case 31: *label = "GRID OPT";
        if (view_bus() == DK_DMX) put_str(p, bvc.dmx_num ? "Numbers" : "Colours only");
        else if (view_bus() == DK_WS2812) { p = put_str(p, bvc.ws_opt & 1 ? "Zigzag " : "Rows "); put_str(p, corner_n[(bvc.ws_opt >> 1) & 3]); }
        else put_str(p, "-");
        return 1;
    default: return 0;
    }
}

static void stream_clear(void)
{
    bst_reset(cur_m->bus, (unsigned)cur_m->period_ns);
    bn_reset();
    bvu.scur = -1; bvu.cur = -1; bvu.ncur = -1; dm_gen = -1;
}

void busview_menu_press(int i)
{
    switch (i) {
    case 0: bvc.mode = (unsigned char)((bvc.mode + 1) % 3); if (!bvc.mode) busview_leave(0); break;
    case 1:
        if (bvu.state == BVS_ACTIVE) { busview_leave(1); notice("bus view closed"); }
        else if (bvu.state == BVS_CAND || bvu.state == BVS_OFFER) { if (cur_m->bus) { set_state(BVS_ACTIVE); st_tb = (unsigned)cfg.tb; } else notice("bus view: waiting for the first decoded record"); }
        else { notice("bus view: no bus recognised yet"); }
        break;
    case 2: bvc.radix = (unsigned char)((bvc.radix + 1) & 3); break;
    case 3: bvc.group = (unsigned char)((bvc.group + 1) & 3); break;
    case 4: bvc.curve = (unsigned char)((bvc.curve + 1) % 3); break;
    case 5: bvc.filter ^= 1; break;
    case 6: idf_next(); break;
    case 7: bvc.hilite = (unsigned char)((bvc.hilite + 1) & 3); break;
    case 8: if (busview_active()) { bvu.frozen ^= 1; if (!bvu.frozen) { bvu.cur = -1; bvu.scur = -1; bvu.zoom = 0; } } else notice("bus view: not open"); break;
    case 9: bvu.zoom = bvu.zoom + 3 > BV_ZMAX ? 0 : bvu.zoom + 3; break;  /* a click steps one octave */
    case 10: bvc.spi_miso ^= 1; break;
    case 11: bvc.spi_lsb ^= 1; stream_clear(); break;
    case 12: bvc.ws_rgb = (unsigned char)((bvc.ws_rgb + 1) % WS_ORDERS); stream_clear(); break;
    case 13: bvc.sure = (unsigned char)((bvc.sure + 1) % 5); break;
    case 14: ndis = 0; notice("bus view: all signals may open again"); break;
    case 16: bvc.layout = (unsigned char)((bvc.layout + 1) % 3); if (bvc.layout == 2 && !has_view(view_bus())) bvc.layout = 0; bvu.ncur = -1; break;
    case 17: bvc.dmx_len = (unsigned char)((bvc.dmx_len + 1) % 6); stream_clear(); break;
    case 18: bvc.join = (unsigned char)((bvc.join + 1) % 3); break;
    case 19: stream_clear(); notice("bus view: stream cleared"); break;
    case 20: bq.kind = (unsigned char)((bq.kind + 1) % BQ_N); if (bq.kind == BQ_TEXT && !bq.tn) { bq.text[0] = 'A'; bq.tn = 1; } query_changed(); break;
    case 21: query_value_press(); query_changed(); break;
    case 22: busview_find(0); break;
    case 23: busview_find(1); break;
    case 24: bvc.stop_hit ^= 1; break;
    case 25: gold_do_save(); break;
    case 26: gold_ensure(); if (!gd_have()) notice("golden bus: save a reference first"); else { gd_on ^= 1; if (gd_on) { gd_reset_counts(1); golden_scan(); } sug_force(); } break;
    case 27: gd_tol = (unsigned char)((gd_tol + 1) & 3); break;
    case 28: gd_reset_counts(1); for (int k = 0; k < bst.n; k++) bst.it[k].dev = 0; dm_gen = -1; mk_gen = -1; golden_scan(); sug_force(); notice("golden bus: counters cleared, stream compared again"); break;
    case 29: if (gd_have()) { gold_do_clear(); notice("golden bus cleared"); } break;
    case 30:
        if (view_bus() == DK_DMX) bvc.dmx_grid = (unsigned char)((bvc.dmx_grid + 1) & 3);
        else if (view_bus() == DK_WS2812) { bvc.ws_grid = (unsigned char)((bvc.ws_grid + 1) % BN_WS_GRIDS); stream_clear(); }
        else notice("grid: only for DMX and WS2812");
        break;
    case 31:
        if (view_bus() == DK_DMX) bvc.dmx_num ^= 1;
        else if (view_bus() == DK_WS2812) bvc.ws_opt = (unsigned char)((bvc.ws_opt + 1) & 7);
        else notice("grid options: only for DMX and WS2812");
        break;
    default: return;
    }
    bvu.gen++;
    settings_save();
    host_dump();
}

static void idf_prev(void) { idf_step(-1); }

/* V0 in the value mode of an entry: zoom and find step both ways, every cyclic entry has its own way back; actions and read-only lines are not turned */
int busview_step_kind(int i)
{
    switch (i) {
    case 0: case 2: case 3: case 4: case 5: case 6: case 7: case 8: case 9: case 10: case 11: case 12: case 13: case 16: case 17: case 18:
    case 20: case 21: case 22: case 23: case 24: case 26: case 27: case 30: case 31: return VK_STEP;
    case 1: case 14: case 19: case 25: case 28: case 29: return VK_ACT;
    default: return VK_RO;
    }
}

/* V0 in the value mode of an entry of the page Bus: both ways for every entry that is a value */
void busview_menu_step(int i, int dir)
{
    if (i == 9) { int z = bvu.zoom + dir; bvu.zoom = z < 0 ? 0 : z > BV_ZMAX ? BV_ZMAX : z; bvu.gen++; host_dump(); return; }
    if (i == 21) { busview_query_step(dir); return; }
    if (i == 22) { busview_find(dir < 0 ? 1 : 0); return; }
    if (i == 23) { busview_find(dir > 0 ? 1 : 0); return; }
    if (busview_step_kind(i) != VK_STEP) { notice(busview_step_kind(i) == VK_ACT ? "press to run: click V0" : "read only: nothing to turn"); return; }
    if (dir > 0) { busview_menu_press(i); return; }
    switch (i) {
    case 0: bvc.mode = (unsigned char)((bvc.mode + 2) % 3); if (!bvc.mode) busview_leave(0); break;
    case 2: bvc.radix = (unsigned char)((bvc.radix + 3) & 3); break;
    case 3: bvc.group = (unsigned char)((bvc.group + 3) & 3); break;
    case 4: bvc.curve = (unsigned char)((bvc.curve + 2) % 3); break;
    case 6: idf_prev(); break;
    case 7: bvc.hilite = (unsigned char)((bvc.hilite + 3) & 3); break;
    case 12: bvc.ws_rgb = (unsigned char)((bvc.ws_rgb + WS_ORDERS - 1) % WS_ORDERS); stream_clear(); break;
    case 13: bvc.sure = (unsigned char)((bvc.sure + 4) % 5); break;
    case 16: bvc.layout = (unsigned char)((bvc.layout + 2) % 3); if (bvc.layout == 2 && !has_view(view_bus())) bvc.layout = 1; bvu.ncur = -1; break;
    case 17: bvc.dmx_len = (unsigned char)((bvc.dmx_len + 5) % 6); stream_clear(); break;
    case 18: bvc.join = (unsigned char)((bvc.join + 2) % 3); break;
    case 20: bq.kind = (unsigned char)(bq.kind ? bq.kind - 1 : BQ_N - 1); if (bq.kind == BQ_TEXT && !bq.tn) { bq.text[0] = 'A'; bq.tn = 1; } query_changed(); break;
    case 27: gd_tol = (unsigned char)((gd_tol + 3) & 3); break;
    case 30:
        if (view_bus() == DK_DMX) bvc.dmx_grid = (unsigned char)((bvc.dmx_grid + 3) & 3);
        else if (view_bus() == DK_WS2812) { bvc.ws_grid = (unsigned char)((bvc.ws_grid + BN_WS_GRIDS - 1) % BN_WS_GRIDS); stream_clear(); }
        else notice("grid: only for DMX and WS2812");
        break;
    case 31:
        if (view_bus() != DK_WS2812) { busview_menu_press(i); return; }
        bvc.ws_opt = (unsigned char)((bvc.ws_opt + 7) & 7);
        break;
    default: busview_menu_press(i); return;
    }
    bvu.gen++;
    settings_save();
    host_dump();
}

/* places and cost for other modules */
void busview_geo_set(const struct bv_geo *g) { geo_last = *g; }

/* the band the view keeps free for one line of hints, tips and badges of other modules (insight / tour / tips): the right half of the upper header line,
 * left of the state word. The title on the left is cut at 45 % of the view. */
int busview_hint_area(struct bv_geo *g)
{
    if (!busview_active() || geo_last.w <= 0) return 0;
    g->x = geo_last.x + geo_last.w * 45 / 100; g->y = geo_last.y + 2; g->w = geo_last.w - geo_last.w * 45 / 100 - 96; g->h = 22;
    return g->w > 80;
}

/* link command 0x6e op 10: state u8, decode us u32, worst decode us u32, redraw us u32, worst redraw us u32, stream items u16, gaps u16, records u32, joins u32, hint area x y w h u16 (0 = none), stream alignment us u32 */
int busview_stats(unsigned char *o)
{
    unsigned char *q = o;
    unsigned v[4] = {bvu.cost_us, bvu.cost_max_us, bvu.draw_us, bvu.draw_max_us};
    *q++ = (unsigned char)bvu.state;
    for (int i = 0; i < 4; i++) { *q++ = (unsigned char)v[i]; *q++ = (unsigned char)(v[i] >> 8); *q++ = (unsigned char)(v[i] >> 16); *q++ = (unsigned char)(v[i] >> 24); }
    *q++ = (unsigned char)bst.n; *q++ = (unsigned char)(bst.n >> 8); *q++ = (unsigned char)bst.gaps; *q++ = (unsigned char)(bst.gaps >> 8);
    unsigned w[2] = {bst.recs, bst.joins};
    for (int i = 0; i < 2; i++) { *q++ = (unsigned char)w[i]; *q++ = (unsigned char)(w[i] >> 8); *q++ = (unsigned char)(w[i] >> 16); *q++ = (unsigned char)(w[i] >> 24); }
    struct bv_geo h = {0, 0, 0, 0};
    int hv = busview_hint_area(&h);
    int hh[4] = {hv ? h.x : 0, hv ? h.y : 0, hv ? h.w : 0, hv ? h.h : 0};
    for (int i = 0; i < 4; i++) { *q++ = (unsigned char)hh[i]; *q++ = (unsigned char)(hh[i] >> 8); }
    *q++ = (unsigned char)bvu.feed_us; *q++ = (unsigned char)(bvu.feed_us >> 8); *q++ = (unsigned char)(bvu.feed_us >> 16); *q++ = (unsigned char)(bvu.feed_us >> 24);
    *q++ = (unsigned char)bvu.bub; *q++ = (unsigned char)(busview_env_get() ? bvu.env : 0);
    return (int)(q - o);
}

char *busview_settings(char *p)
{
    static const struct { const char *k; const unsigned char *v; } kv[] = {
        {"bvm", &bvc.mode}, {"bvr", &bvc.radix}, {"bvg", &bvc.group}, {"bvc", &bvc.curve}, {"bvf", &bvc.filter}, {"bvh", &bvc.hilite},
        {"bvs", &bvc.spi_miso}, {"bvt", &bvc.sure}, {"bvw", &bvc.ws_rgb}, {"bvl", &bvc.spi_lsb}, {"bvy", &bvc.layout}, {"bvn", &bvc.dmx_len}, {"bvj", &bvc.join},
        {"bvk", &bvc.stop_hit}, {"bvo", &gd_on}, {"bvp", &gd_tol}, {"bvq", &bq.kind}, {"bve", &bq.tn}};
    for (unsigned i = 0; i < sizeof kv / sizeof kv[0]; i++) { p = put_str(p, kv[i].k); *p++ = '='; p = put_uint(p, *kv[i].v); *p++ = '\n'; }
    p = put_str(p, "bvz="); p = put_uint(p, (unsigned)(bvc.dmx_grid & 3) | (unsigned)(bvc.dmx_num & 1) << 2 | (unsigned)(bvc.ws_opt & 7) << 3 | (unsigned)(bvc.ws_grid % BN_WS_GRIDS) << 6); *p++ = '\n';  /* grid settings packed in one key */
    p = put_str(p, "bvv="); p = put_uint(p, bq.v); *p++ = '\n';
    for (int h = 0; h < 2; h++) { unsigned w = 0; for (int k = 3; k >= 0; k--) w = w << 8 | (unsigned char)bq.text[h * 4 + k]; p = put_str(p, h ? "bvb=" : "bva="); p = put_uint(p, w); *p++ = '\n'; }
    for (int i = 0; i < ndis; i++) { char k[5] = {'b', 'v', 'd', (char)('0' + i), 0}; p = put_str(p, k); *p++ = '='; p = put_uint(p, dismissed[i]); *p++ = '\n'; }
    return p;
}

void busview_load_done(void)
{
    for (int i = 0; i < bq.tn && i < BQ_TEXT_MAX; i++) if (!bq.text[i]) { bq.tn = (unsigned char)i; break; }
    if (bq.kind == BQ_TEXT && !bq.tn) bq.kind = BQ_OFF;
}

int busview_load_kv(const char *k, unsigned v)
{
    if (k[0] != 'b' || k[1] != 'v') return 0;
    if (!k[2]) return 0;
    if (k[2] == 'd' && k[3] >= '0' && k[3] <= '7' && !k[4]) { if (ndis < 8) dismissed[ndis++] = v; return 1; }
    if (k[3]) return 0;
    switch (k[2]) {
    case 'm': if (v <= 2) bvc.mode = (unsigned char)v; break;
    case 'r': if (v <= 3) bvc.radix = (unsigned char)v; break;
    case 'g': if (v <= 3) bvc.group = (unsigned char)v; break;
    case 'c': if (v <= 2) bvc.curve = (unsigned char)v; break;
    case 'f': if (v <= 1) bvc.filter = (unsigned char)v; break;
    case 'h': if (v <= 3) bvc.hilite = (unsigned char)v; break;
    case 's': bvc.spi_miso = v != 0; break;
    case 't': if (v <= 4) bvc.sure = (unsigned char)v; break;
    case 'w': if (v < WS_ORDERS) bvc.ws_rgb = (unsigned char)v; break;
    case 'z': if (v < 1024 && (v >> 6) < BN_WS_GRIDS) { bvc.dmx_grid = (unsigned char)(v & 3); bvc.dmx_num = (unsigned char)(v >> 2 & 1); bvc.ws_opt = (unsigned char)(v >> 3 & 7); bvc.ws_grid = (unsigned char)(v >> 6); } break;
    case 'l': bvc.spi_lsb = v != 0; break;
    case 'y': if (v <= 2) bvc.layout = (unsigned char)v; break;
    case 'n': if (v <= 5) bvc.dmx_len = (unsigned char)v; break;
    case 'j': if (v <= 2) bvc.join = (unsigned char)v; break;
    case 'k': bvc.stop_hit = v != 0; break;
    case 'o': gd_on = v != 0; break;
    case 'p': if (v <= 3) gd_tol = (unsigned char)v; break;
    case 'q': if (v < BQ_N) bq.kind = (unsigned char)v; break;
    case 'e': if (v <= BQ_TEXT_MAX) bq.tn = (unsigned char)v; break;
    case 'v': bq.v = v; break;
    case 'a': case 'b': for (int h = 0; h < 4; h++) { unsigned c = v >> (8 * h) & 255; bq.text[(k[2] == 'b' ? 4 : 0) + h] = c >= 32 && c <= 126 ? (char)c : 0; } break;
    default: return 0;
    }
    return 1;
}

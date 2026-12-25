/* Vertical operation of otd: range, coupling, bandwidth limit, position, probe, invert and channel on / off, per channel.
 *
 * What is hardware and what is software:
 *   hardware (analog.c, behind the gate or in the -K mode): range vb 0..10 (2 mV .. 5 V per division AT THE INSTRUMENT INPUT), coupling DC / AC / GND,
 *     bandwidth limit, position (a DAC, in ADC counts, 25 counts per division). The truth is afe_get(); this file mirrors it.
 *   software only: probe 1x / 10x / 100x (no register changes), invert (the samples of the channel are negated
 *     in the view, proc.c), channel on / off (the trace is not drawn). They are saved in settings.cfg (keys vp0, vp1, vi0, vi1, vo0, vo1).
 *
 * Voltage scale: one ADC count = (volts per division at the input) x probe / 25. In microvolts that is an integer for every combination:
 *   vdiv_uv[vb] x probe / 25, e.g. 2 mV, 10x: 800 uV per count; 100 mV, 10x (vb 5): 40000 uV.
 * Every record carries the scale it was taken with (struct record.vs, copied into the history), so a stored record is measured with its own scale.
 * UI values are computed in microvolts (stat.c, measure.c, dsp.c, ui.c); only the link replies are rounded to mV (see docs/manual/reference.md).
 *
 * Changes of the range happen one step per 100 ms (afe_set_vb has its own minimum gap): the knob only moves a target, vert_poll() walks to it. After every
 * change that alters the signal (range, coupling, bandwidth, probe, invert, on / off) the measurements restart (proc_invalidate -> meas_reset in ui.c),
 * the acquisition is re-armed and the next two records are not measured (the analog stage and the FIFO settle). */
#include "otd.h"
#include "insight.h"

static const unsigned vdiv_uv[VB_N] = {2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000};
static const unsigned char probe_x[3] = {1, 10, 100};

static struct vstamp live = {{5, 5}, {1, 1}, {0, 0}};          /* range, probe index (1 = 10x), position: the state the next record is taken with */
static int couple[2], bw[2];                                    /* DC / AC / GND, limit on */
static int inv[2], on[2] = {1, 1};
static int pend_vb[2] = {-1, -1};                               /* target of a knob that has not been walked yet */
static unsigned gen, discard_n;
static unsigned last_vb_ms[2];

static unsigned zq(int ch, int vb) { return afe_zoom_q10(ch & 1, vb); }

unsigned vert_uv_of(int ch, int vb, int probe)
{
    if (vb < 0) vb = 0;
    if (vb > VB_N - 1) vb = VB_N - 1;
    if (probe < 0) probe = 0;
    if (probe > 2) probe = 2;
    return (unsigned)(((unsigned long long)vdiv_uv[vb] * probe_x[probe] * zq(ch, vb) + 12800) / 25600);      /* x zoom / 1024 / 25, rounded */
}

unsigned vert_uv_nom(int c) { c &= 1; return vdiv_uv[live.vb[c]] * probe_x[live.probe[c]] / 25; }

/* a position (calibrated counts) as RAW counts of the channel at its range: x 1024 / zoom, rounded away from zero */
static int raw_pos(int ch, int vb, int p)
{
    long long n = (long long)p * 1024, z = zq(ch, vb);
    return (int)(n >= 0 ? (n + z / 2) / z : -((-n + z / 2) / z));
}

/* scale of the shown record (live record or a stored one); M (c = 2) uses the scale of CH1 */
unsigned vert_uv(int c)
{
    c = c == 1 ? 1 : 0;
    const struct vstamp *s = rec.valid ? &rec.vs : &live;
    return vert_uv_of(c, s->vb[c], s->probe[c]);
}
/* position of the zero-volt line in the VIEW of the shown record: negated while the channel is inverted, 0 for M (a sum or difference of two positions) */
int vert_pos(int c)
{
    if (c > 1) return 0;
    int p = rec.valid ? raw_pos(c, rec.vs.vb[c], rec.vs.pos[c]) : raw_pos(c, live.vb[c], live.pos[c]);
    return inv[c] ? -p : p;
}

void vert_stamp(struct record *r) { r->vs = live; }

int vert_vb(int c) { return live.vb[c & 1]; }
int vert_probe(int c) { return live.probe[c & 1]; }
int vert_probe_x(int c) { return probe_x[live.probe[c & 1]]; }
int vert_couple(int c) { return couple[c & 1]; }
int vert_bw(int c) { return bw[c & 1]; }
int vert_invert(int c) { return inv[c & 1]; }
int vert_on(int c) { return on[c & 1]; }
int vert_live_pos(int c) { return live.pos[c & 1]; }
int vert_live_view_pos(int c) { c &= 1; int p = raw_pos(c, live.vb[c], live.pos[c]); return inv[c] ? -p : p; }          /* where the zero-volt line of the live state is in the view */
unsigned vert_gen(void) { return gen; }
unsigned vert_div_uv(int c) { return vdiv_uv[live.vb[c & 1]] * probe_x[live.probe[c & 1]]; }

/* a signal-changing setting changed */
static void changed(void)
{
    gen++;
    discard_n = 2;
    proc_invalidate();
    acq_restart();
}

int vert_skip_record(void)
{
    if (!discard_n) return 0;
    discard_n--;
    return 1;
}

/* the text of a refusal of the analog writer (analog.c reason codes) */
static const char *why_text(int r, char *buf)
{
    switch (r) {
    case 2: return "front end locked: start otd with -K";
    case 3: return "front end not initialised: start otd with -K";
    case 4: case 11: return "front end locked (fault), restart";
    case 8: return "no hardware";
    case 13: return "front end locked: start otd with -K";
    case 17: {
        unsigned w = afe_relay_wait_s();
        char *p = put_str(buf, "relay limit: 40 per 10 min, wait ");
        if (w >= 90) { p = put_uint(p, (w + 59) / 60); p = put_str(p, " min"); } else { p = put_uint(p, w); p = put_str(p, " s"); }
        *p = 0;
        return buf;
    }
    case 18: return "limit reached";
    default: {
        char *p = put_str(buf, "front end refused, code ");
        p = put_uint(p, (unsigned)r); *p = 0;
        return buf;
    }
    }
}

static int usable(void)
{
    int r = afe_usable();
    if (r) { char b[48]; notice(why_text(r, b)); }
    return r;
}

/* A record that stands still (stop, single, history) does not change when the position knob turns: the hardware offset moves (through the gated writer, as for the
 * live trace) and the record on the screen is shifted in display space by the same number of counts; its samples stay as captured (docs/ui/stable_display.md).
 * dpos: calibrated counts, 2 rows each; an inverted channel moves the other way in the view. */
static void shift_view(int c, int dpos)
{
    if (!dpos || !rec.valid || !(cfg.mode == MODE_STOP || single_done || hist_view())) return;
    overlay_disp_shift(c, overlay_disp_dy(c) - 2 * (inv[c] ? -dpos : dpos));
}

/* the hardware is the truth: take over what afe_get() says (also after a change made through the link) */
static void adopt(void)
{
    struct afe_info a;
    afe_get(&a);
    if (!a.armed) return;
    int ch = 0;
    for (int c = 0; c < 2; c++) {
        if (pend_vb[c] < 0 && live.vb[c] != a.vb[c]) { live.vb[c] = (signed char)a.vb[c]; ch = 1; }
        if (couple[c] != a.couple[c]) { couple[c] = a.couple[c]; ch = 1; }
        if (bw[c] != a.bw[c]) { bw[c] = a.bw[c]; ch = 1; }
        if (live.pos[c] != a.pos[c]) { trig_follow_position(c, a.pos[c] - live.pos[c]); shift_view(c, a.pos[c] - live.pos[c]); live.pos[c] = (short)a.pos[c]; gen++; }
    }
    if (ch) changed();
}

void vert_poll(void)
{
    static unsigned t;
    unsigned now = os_now_ms();
    if (now - t < 20) return;
    t = now;
    adopt();
    for (int c = 0; c < 2; c++) {
        if (pend_vb[c] < 0) continue;
        if (pend_vb[c] == live.vb[c]) { pend_vb[c] = -1; continue; }
        if (last_vb_ms[c] && now - last_vb_ms[c] < 110) continue;       /* afe_set_vb: 100 ms between two range changes of a channel */
        int nxt = live.vb[c] + (pend_vb[c] > live.vb[c] ? 1 : -1);
        int r = afe_set_vb(c, nxt, 1);                                    /* a knob is an explicit action: the sensitive ranges are allowed */
        if (r == 16) continue;                                            /* too fast: the next pass */
        last_vb_ms[c] = now ? now : 1;
        if (r) { char b[56]; notice(why_text(r, b)); pend_vb[c] = -1; continue; }
        live.vb[c] = (signed char)nxt;
        changed();
        if (pend_vb[c] == nxt) pend_vb[c] = -1;
    }
}

void vert_vb_step(int c, int dir)
{
    c &= 1;
    auto_touch();
    if (usable()) { pend_vb[c] = -1; return; }
    int base = pend_vb[c] >= 0 ? pend_vb[c] : live.vb[c], t = base + (dir > 0 ? 1 : -1);
    if (t < 0 || t > VB_N - 1) { notice(t < 0 ? "most sensitive range" : "largest range"); return; }
    pend_vb[c] = t;
}

static int pos_batch, pos_bat[2];                              /* vert_batch: knob steps are summed up and written once (vert_pos_move) */
void vert_batch(int on)
{
    if (on) { pos_batch = 1; pos_bat[0] = pos_bat[1] = 0; return; }
    pos_batch = 0;
    for (int c = 0; c < 2; c++) if (pos_bat[c]) { vert_pos_move(c, pos_bat[c]); pos_bat[c] = 0; }
}

/* position += n counts in one write of the front end; at the limit of the range the move is cut there (one notice when nothing at all is possible) */
void vert_pos_move(int c, int n)
{
    c &= 1;
    if (!n) return;
    auto_touch();
    if (usable()) return;
    int back = n > 0 ? -1 : 1, p = live.pos[c] + n, r = 18;
    while (p != live.pos[c]) {
        r = afe_set_pos(c, p);
        if (r != 18) break;                                      /* beyond the limit: nothing was written, one count less */
        p += back;
    }
    if (r) { char b[56]; notice(why_text(r, b)); return; }
    trig_follow_position(c, p - live.pos[c]);                   /* the trigger level moves with the curve (same voltage) */
    shift_view(c, p - live.pos[c]);
    live.pos[c] = (short)p;
    gen++;
}

void vert_pos_step(int c, int dir)
{
    c &= 1;
    auto_touch();
    if (pos_batch) { pos_bat[c] += dir > 0 ? 1 : -1; return; }
    if (usable()) return;
    int p = live.pos[c] + (dir > 0 ? 1 : -1);
    int r = afe_set_pos(c, p);
    if (r) { char b[56]; notice(why_text(r, b)); return; }
    trig_follow_position(c, p - live.pos[c]);                   /* the trigger level moves with the curve (same voltage) */
    shift_view(c, p - live.pos[c]);
    live.pos[c] = (short)p;
    gen++;
}

void vert_pos_zero(int c)
{
    c &= 1;
    auto_touch();
    if (usable()) return;
    int r = afe_set_pos(c, 0);
    if (r) { char b[56]; notice(why_text(r, b)); return; }
    trig_follow_position(c, -live.pos[c]);
    shift_view(c, -live.pos[c]);
    live.pos[c] = 0;
    gen++;
}

/* formatting */
static const char *const cn[2] = {"CH1", "CH2"};

/* volts per division as shown on the card: "1.00" "V" */
const char *vert_fmt_div(char *val, int c)
{
    unsigned long long d = vert_div_uv(c);
    return meas_fmt_uv(val, d, meas_step_uv(d, 0));
}

char *vert_fmt_level(char *p, int counts)
{
    return meas_put_signed_uv(p, (long long)counts * vert_uv_nom(0), vert_uv_nom(0));          /* the level is in calibrated counts */
}

static const char *couple_name(int m) { return m == 1 ? "AC" : m == 2 ? "GND" : "DC"; }
const char *vert_couple_name(int c) { return couple_name(couple[c & 1]); }
const char *vert_probe_name(int c) { return live.probe[c & 1] == 0 ? "1x" : live.probe[c & 1] == 1 ? "10x" : "100x"; }

/* soft-key page of a channel */
int vert_menu_item(int c, int i, const char **label, char *value, int *state)
{
    char *p = value;
    c &= 1;
    switch (i) {
    case 0: *label = "COUPLING"; put_str(p, couple_name(couple[c])); return 1;
    case 1: *label = "BW LIMIT"; put_str(p, bw[c] ? "20 MHz" : "Full"); *state = bw[c] ? 1 : 0; return 1;
    case 2: *label = "PROBE"; put_str(p, vert_probe_name(c)); return 1;
    case 3: *label = "INVERT"; put_str(p, inv[c] ? "On" : "Off"); *state = inv[c] ? 1 : 2; return 1;
    case 4: *label = "CHANNEL"; put_str(p, on[c] ? "On" : "Off"); *state = on[c] ? 1 : 2; return 1;
    case 5: {
        char t[24];
        const char *u = vert_fmt_div(t, c);
        *label = "V/DIV"; p = put_str(p, t); p = put_str(p, " "); put_str(p, u);
        *state = 3; return 1;
    }
    case 6: *label = "POSITION"; p = put_uint(p, (unsigned)(live.pos[c] < 0 ? -live.pos[c] : live.pos[c])); put_str(p, live.pos[c] < 0 ? " cnt -" : " cnt"); if (live.pos[c] > 0) { p = value; p = put_str(p, "+"); p = put_uint(p, (unsigned)live.pos[c]); put_str(p, " cnt"); } return 1;
    }
    return 0;
}

void vert_menu_press(int c, int i)
{
    c &= 1;
    if (i != 5) auto_touch();                                   /* coupling, bandwidth, probe, invert, channel on / off, position zero change the picture; V/DIV only shows a notice */
    switch (i) {
    case 0: {
        if (usable()) break;
        int r = afe_set_couple(c, (couple[c] + 1) % 3);
        if (r) { char b[56]; notice(why_text(r, b)); break; }
        couple[c] = (couple[c] + 1) % 3;
        changed();
        break;
    }
    case 1: {
        if (usable()) break;
        int r = afe_set_bw(c, !bw[c]);
        if (r) { char b[56]; notice(why_text(r, b)); break; }
        bw[c] = !bw[c];
        changed();
        break;
    }
    case 2: live.probe[c] = (unsigned char)((live.probe[c] + 1) % 3); changed(); settings_save(); break;
    case 3: inv[c] = !inv[c]; changed(); settings_save(); break;
    case 4: on[c] = !on[c]; gen++; settings_save(); break;
    case 5: {
        char t[24], m[48];
        const char *u = vert_fmt_div(t, c);
        char *p = put_str(m, cn[c]); p = put_str(p, ": "); p = put_str(p, t); p = put_str(p, " "); p = put_str(p, u);
        p = put_str(p, "/div, knob VOLTS/DIV"); *p = 0;
        notice(m);
        break;
    }
    case 6: vert_pos_zero(c); break;
    }
}

/* settings.cfg */
char *vert_settings(char *p)
{
    for (int c = 0; c < 2; c++) {
        p = put_str(p, c ? "vp1=" : "vp0="); p = put_uint(p, live.probe[c]); *p++ = '\n';
        p = put_str(p, c ? "vi1=" : "vi0="); p = put_uint(p, (unsigned)inv[c]); *p++ = '\n';
        p = put_str(p, c ? "vo1=" : "vo0="); p = put_uint(p, (unsigned)on[c]); *p++ = '\n';
    }
    return p;
}

void vert_load_kv(const char *k, unsigned x)
{
    if (k[0] != 'v' || (k[2] != '0' && k[2] != '1') || k[3]) return;
    int c = k[2] - '0';
    if (k[1] == 'p' && x < 3) live.probe[c] = (unsigned char)x;
    else if (k[1] == 'i') inv[c] = x != 0;
    else if (k[1] == 'o') on[c] = x != 0;
}

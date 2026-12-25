/* Zoom round trip (docs/insight_overlay.md): digital zoom on a window of the 4k record, full -> feature -> full, cycling through the
 * most important measurements. Started by F1 with the menu closed; any other key ends it (menu.c calls tour_stop). Display only:
 * overlay_set_view() tells ui.c which samples fill the grid. The animation interpolates start and span with a smoothstep over 350 ms. */
#include "otd.h"
#include "insight.h"
#include "busview.h"

#include "integrity.h"

#define NSTEP 14
/* TOUR SPEED (Display page): Fast = 350 ms zoom, 2.2 s hold; Normal = twice as long, Slow = three times. Lens and popup add their own time. */
enum { TS_IDLE, TS_ZIN, TS_HOLD, TS_ZOUT, TS_PAUSE };
static unsigned spd_mul(void) { return tour_speed == 0 ? 3u : tour_speed == 1 ? 2u : 1u; }       /* tour_speed 0 slow, 1 normal, 2 fast */
static unsigned zms(void) { return tour_speed == 0 ? 900u : tour_speed == 1 ? 600u : 350u; }
#define T_ZIN zms()
#define T_ZOUT zms()
#define T_HOLD (2200u * spd_mul())
#define T_PAUSE (800u * spd_mul())
#define PASSES (tour_text ? 1 : 2)
int tour_badge_on = 1;
static struct { int kind, ch, start, span; } step[NSTEP];
static int nstep, cur, phase, pass, full_start, full_span;
static unsigned t_phase;
static int manual, from_start, from_span;                 /* manual: V0 stepped, hold waits for the user */

static unsigned hold_t0, hold_total, lens_total, pop_at, pop_dur;
static int step_has_lens, step_lens_kind, step_ch_type, popup_open;

static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

static void add_step(int kind, int ch, int center, int span)
{
    if (nstep >= NSTEP) return;
    int lo_lim = 0, hi_lim = NSAMP;
    span = clampi(span, 48, full_span);
    int start = clampi(center - span / 2, lo_lim, hi_lim - span);
    step[nstep].kind = kind; step[nstep].ch = ch; step[nstep].start = start; step[nstep].span = span; nstep++;
}

static int build(void)
{
    const struct ins_set *is = insight_get();
    overlay_view(&full_start, &full_span);
    if (full_span <= 0) { full_start = CENTER - 1600; full_span = 3200; }
    nstep = 0;
    static const unsigned char order[] = {IK_PERIOD, IK_RISE, IK_FALL, IK_OVERSHOOT, IK_PULSE_HI, IK_PULSE_LO, IK_GLITCH, IK_BURST, IK_BLOCK_START, IK_CLIP};
    for (unsigned o = 0; o < sizeof order; o++) {
        for (int c = 0; c < 2; c++) {
            for (int i = 0; i < is->n; i++) {
                const struct ins_feat *f = &is->f[i];
                if (f->kind != order[o] || f->ch != c || f->conf < 40 || f->stable_ms < 300) continue;
                int x0 = f->x0 / INS_FX, x1 = f->x1 / INS_FX, w = x1 - x0, mid = (x0 + x1) / 2;
                switch (f->kind) {
                case IK_PERIOD: add_step(f->kind, c, mid, 3 * w + 2); break;
                case IK_RISE: case IK_FALL: add_step(f->kind, c, mid, w * 12 + 24); break;
                case IK_OVERSHOOT: add_step(f->kind, c, x0, 80); break;
                case IK_PULSE_HI: case IK_PULSE_LO: add_step(f->kind, c, mid, w * 2 + 8); break;
                case IK_GLITCH: add_step(f->kind, c, mid, w * 8 + 40); break;
                case IK_BURST: add_step(f->kind, c, mid, w + w / 4 + 16); break;
                case IK_BLOCK_START: add_step(f->kind, c, x0, 200); break;
                default: break;
                }
                break;
            }
            if (nstep >= NSTEP) return nstep;
        }
    }
    if (intg_on) {                                                 /* steps only the integrity measurement finds: ringing, noise, jitter, droop, crosstalk, hum, duty */
        struct intg_find f[INTG_MAXF];
        int nf = intg_findings(f, INTG_MAXF);
        static const unsigned char want[] = {FD_SLOW, FD_OVER, FD_RING, FD_NOISE, FD_JITTER, FD_DROOP, FD_XTALK, FD_HUM, FD_DUTY};
        for (int c = 0; c < 2; c++)
            for (unsigned w = 0; w < sizeof want; w++)
                for (int i = 0; i < nf; i++) {
                    if (f[i].ch != c || f[i].type != want[w] || f[i].grade < IG_OK) continue;
                    int dup = 0;                                   /* insight steps already cover rise, fall, overshoot of this channel */
                    for (int s2 = 0; s2 < nstep; s2++) if (step[s2].ch == c && (want[w] == FD_SLOW ? (step[s2].kind == IK_RISE || step[s2].kind == IK_FALL) : want[w] == FD_OVER && step[s2].kind == IK_OVERSHOOT)) dup = 1;
                    if (dup) break;
                    const struct intg_chan *h = intg_get(c);
                    int dir = want[w] == FD_SLOW && h->q[IQ_SLEW].have && h->q[IQ_SLEW].aux ? 1 : (want[w] == FD_OVER && h->q[IQ_UNDER].v > h->q[IQ_OVER].v ? 1 : 0);
                    int ne = h->near_e16[dir] / INS_FX;
                    if ((want[w] == FD_RING || want[w] == FD_SLOW || want[w] == FD_OVER) && ne > 0) add_step(100 + want[w], c, ne + (want[w] == FD_RING ? 20 : 8), want[w] == FD_RING ? 120 : 160);
                    else add_step(100 + want[w], c, CENTER, full_span);
                    break;
                }
    }
    return nstep;
}

/* finding, lens kind (0 edge, 1 overshoot, 2 ring, 3 jitter, -1 none) and edge polarity of a step */
static void map_step(int i, int *type, int *lk, int *dir)
{
    int k = step[i].kind;
    *type = -1; *lk = -1; *dir = 0;
    switch (k) {
    case IK_RISE: *type = FD_SLOW; *lk = 0; *dir = 0; break;
    case IK_FALL: *type = FD_SLOW; *lk = 0; *dir = 1; break;
    case IK_OVERSHOOT: *type = FD_OVER; *lk = 1; break;
    case IK_GLITCH: *type = FD_GLITCH; break;
    case IK_CLIP: *type = FD_CLIP; break;
    case IK_PERIOD: case IK_PULSE_HI: case IK_PULSE_LO: *type = FD_DUTY; break;
    default:
        if (k >= 100) {
            *type = k - 100;
            const struct intg_chan *h = intg_get(step[i].ch);
            if (*type == FD_RING) *lk = 2;
            else if (*type == FD_JITTER) *lk = 3;
            else if (*type == FD_SLOW) { *lk = 0; *dir = h->q[IQ_SLEW].have && h->q[IQ_SLEW].aux ? 1 : 0; }
            else if (*type == FD_OVER) { *lk = 1; *dir = h->q[IQ_UNDER].v > h->q[IQ_OVER].v ? 1 : 0; }
        }
        break;
    }
}
static int finding_exists(int ch, int type)
{
    struct intg_find f[INTG_MAXF];
    int n = intg_findings(f, INTG_MAXF);
    for (int i = 0; i < n; i++) if (f[i].ch == ch && f[i].type == type) return 1;
    return 0;
}
static void close_popup(void) { if (popup_open || intg_popup_in_tour()) { intg_popup_close(); overlay_event(); } popup_open = 0; }

static void hold_enter(unsigned now)
{
    int type, lk, dir;
    map_step(cur, &type, &lk, &dir);
    const int ch = step[cur].ch;
    const unsigned m = spd_mul();
    hold_t0 = now; popup_open = 0; step_ch_type = type; step_has_lens = 0; lens_total = 0; pop_at = 0; pop_dur = 0;
    if (lk >= 0 && intg_on && intg_lens(ch, dir)) { step_has_lens = 1; step_lens_kind = lk; lens_total = (1200u + 800u + 1200u + 800u) * m; }
    const int want_popup = tour_text && intg_on && type >= 0 && finding_exists(ch, type);
    if (want_popup) { pop_at = step_has_lens ? lens_total : 600u * m; pop_dur = (tour_text == 2 ? 6000u : 2500u) * m; hold_total = pop_at + pop_dur; }
    else hold_total = step_has_lens ? lens_total + 800u * m : 0;
    if (hold_total < T_HOLD) hold_total = T_HOLD;
}

int tour_lens_info(int *kind, int *ch, int *dir, int *stage, unsigned *ms, unsigned *dur)
{
    if (!tour_active() || phase != TS_HOLD || !step_has_lens || cur >= nstep) return 0;
    if (popup_open && tour_text == 2) return 0;                    /* the big popup takes over */
    unsigned dt = os_now_ms() - t_phase, m = spd_mul();
    const unsigned d[4] = {1200u * m, 800u * m, 1200u * m, 800u * m};
    int type, lk, dr;
    map_step(cur, &type, &lk, &dr);
    int s = 0; unsigned a = 0;
    while (s < 3 && dt >= a + d[s]) { a += d[s]; s++; }
    *kind = step_lens_kind; *ch = step[cur].ch; *dir = dr; *stage = s; *ms = dt - a > d[s] ? d[s] : dt - a; *dur = d[s];
    return 1;
}

int tour_available(void)
{
    if (tour_active()) return 1;
    if (busview_active()) return 0;                            /* bus view owns the screen */
    return !cursor_on() && build() > 0;
}
int tour_active(void) { return phase != TS_IDLE; }
int tour_step_index(void) { return cur; }
int tour_steps(void) { return nstep; }
int tour_step_kind(int *ch) { if (!tour_active() || cur >= nstep) { *ch = 0; return 255; } *ch = step[cur].ch; return step[cur].kind; }

int tour_start(void)
{
    if (tour_active() || cursor_on() || busview_active()) return 0;
    if (build() <= 0) return 0;
    cur = 0; pass = 0; phase = TS_ZIN; t_phase = os_now_ms(); manual = 0; from_start = full_start; from_span = full_span;
    overlay_event();
    overlay_badge_off(1);
    snd_seq(SND_SEQ_TOUR_ON);
    return 1;
}

void tour_stop(void)
{
    if (!tour_active()) return;
    phase = TS_IDLE; manual = 0;
    close_popup();
    overlay_set_view(0, 0);
    overlay_caption(0);
    overlay_event();
    snd_seq(SND_SEQ_TOUR_OFF);
}

int tour_f1(void)
{
    if (tour_active()) { tour_stop(); return 1; }
    if (menu_page >= 0 || help_page() >= 0 || probe_open()) return 0;
    if (intg_popup_active()) { intg_popup_close(); return 1; }       /* F1 closes an open explanation */
    if (tour_start()) return 1;
    return intg_popup_open(0);                                       /* nothing to zoom to, but integrity has something to explain */
}

static int ease(unsigned t, unsigned dur)                  /* smoothstep, 0..1024 */
{
    int x = dur ? (int)(t * 1024u / dur) : 1024;
    if (x > 1024) x = 1024;
    return (int)(((long long)x * x * (3 * 1024 - 2 * x)) >> 20);
}

static void caption(int zoomed)
{
    if (popup_open && tour_text == 2) { overlay_caption(0); return; }       /* the big popup has its own title */
    char t[OV_TXT * 2], *p = t;
    p = put_str(p, "TOUR "); p = put_uint(p, (unsigned)cur + 1); p = put_str(p, "/"); p = put_uint(p, (unsigned)nstep); p = put_str(p, "  ");
    if (zoomed && step[cur].kind < IK_NKIND && sub_has(step[cur].kind, step[cur].ch)) p = put_str(p, "[kept] ");
    if (zoomed) {
        const struct ins_feat *f = step[cur].kind < IK_NKIND ? insight_find(step[cur].kind, step[cur].ch) : 0;
        char b[OV_TXT];
        if (f) overlay_fmt_feature(b, f); else if (step[cur].kind >= 100) *put_str(b, intg_find_name(step[cur].kind - 100)) = 0; else *put_str(b, insight_name(step[cur].kind)) = 0;
        p = put_str(p, b);
    } else p = put_str(p, "full view");
    *p = 0;
    t[OV_TXT - 1] = 0;
    overlay_caption(t);
}

void tour_poll(unsigned now, unsigned idle_ms, int menu_open)
{
    if (tour_active()) {
        unsigned dt = now - t_phase;
        int s0 = full_start, n0 = full_span;
        switch (phase) {
        case TS_ZIN: {
            int e = ease(dt, T_ZIN);
            overlay_set_view(from_start + (int)((long long)(step[cur].start - from_start) * e / 1024), from_span + (int)((long long)(step[cur].span - from_span) * e / 1024));
            caption(1);
            if (dt >= T_ZIN) { phase = TS_HOLD; t_phase = now; hold_enter(now); }
            break; }
        case TS_HOLD:
            overlay_set_view(step[cur].start, step[cur].span);
            caption(1);
            if (!popup_open && pop_dur && dt >= pop_at && intg_popup_open_kind(step[cur].ch, step_ch_type)) { intg_popup_set_tour(1); popup_open = 1; overlay_caption(0); overlay_event(); }
            if (popup_open && !intg_popup_active()) popup_open = 0;
            if (dt >= hold_total && !manual) { close_popup(); phase = TS_ZOUT; t_phase = now; }
            else if (manual && dt >= 30000u) { tour_stop(); return; }          /* inactive for 30 s */
            break;
        case TS_ZOUT: {
            int e = ease(dt, T_ZOUT);
            overlay_set_view(step[cur].start + (int)((long long)(s0 - step[cur].start) * e / 1024), step[cur].span + (int)((long long)(n0 - step[cur].span) * e / 1024));
            caption(1);
            if (dt >= T_ZOUT) { overlay_set_view(0, 0); phase = TS_PAUSE; t_phase = now; close_popup(); }
            break; }
        default:
            overlay_set_view(0, 0);
            caption(0);
            if (dt >= T_PAUSE) {
                if (++cur >= nstep) {
                    cur = 0;
                    if (++pass >= PASSES) { tour_stop(); tips_event(TIP_TOURDONE); return; }
                    build();                                           /* signal may have changed: rebuild the steps */
                    if (nstep <= 0) { tour_stop(); return; }
                }
                phase = TS_ZIN; t_phase = now; from_start = full_start; from_span = full_span;
            }
            break;
        }
        return;
    }
    int want = tour_badge_on && annotate_mode != ANN_OFF && !menu_open && idle_ms >= 3000 && tour_available();
    if (want && !overlay_badge_on(1)) overlay_badge(1, "F1 > TOUR", 3, 0);
    else if (!want && overlay_badge_on(1)) overlay_badge_off(1);
}

/* V0 in the tour: step, keep, forget */
int tour_v0_turn(int dir)
{
    if (!tour_active() || nstep <= 0) return 0;
    int s, n;
    overlay_view(&s, &n);                                           /* next zoom starts at the current view */
    from_start = s; from_span = n;
    cur = (cur + (dir > 0 ? 1 : nstep - 1)) % nstep;
    close_popup();
    manual = 1; phase = TS_ZIN; t_phase = os_now_ms();
    overlay_event();
    return 1;
}
int tour_v0_click(void)
{
    if (!tour_active() || nstep <= 0) return 0;
    manual = 1;
    if (step[cur].kind >= IK_NKIND) { notice("nothing to keep for this step"); return 1; }
    int r = sub_add(step[cur].kind, step[cur].ch);
    if (r == 0) notice("kept: on the right cards and in the overlay");
    else if (r == 1) notice("already kept");
    return 1;
}
int tour_v0_hold(void)
{
    if (!tour_active()) return 0;
    sub_clear();
    notice("kept measurements cleared");
    return 1;
}

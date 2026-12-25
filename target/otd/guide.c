/* Guidance (docs/insight_overlay.md section 10): the suggestions of the knob menu, the "press here ->" pointer, the hint arbiter and the measurements
 * kept from the tour. The rules read the features of the insight engine; every suggestion is a real menu entry (page, entry) so that click and value mode
 * of the knob menu work on it unchanged. */
#include "otd.h"
#include "insight.h"
#include "busview.h"

int suggest_on = 1;
static struct sug list[SUG_MAX];
static int nlist;
static unsigned t_last;

/* rules */
static void add(int rule, int pg, int e, int ch, const char *a, const char *b)
{
    if (nlist >= SUG_MAX) return;
    for (int i = 0; i < nlist; i++) if (list[i].pg == pg && list[i].e == e) return;
    struct sug *s = &list[nlist++];
    s->pg = (signed char)pg; s->e = (signed char)e; s->rule = (signed char)rule; s->ch = (signed char)ch;
    char *p = s->why;
    if (ch >= 0) { p = put_str(p, ch ? "CH2 " : "CH1 "); }
    p = put_str(p, a);
    if (b) p = put_str(p, b);
    *p = 0;
    s->why[sizeof s->why - 1] = 0;
}

static void build(void)
{
    nlist = 0;
    const struct ins_set *is = insight_get();
    int burst = 0, glitch = 0;
    for (int i = 0; i < is->n; i++) {
        const struct ins_feat *f = &is->f[i];
        if (f->stable_ms < 1000) continue;
        if (f->kind == IK_BURST) burst = 1;
        else if (f->kind == IK_GLITCH) glitch = 1;
    }
    for (int c = 0; c < 2; c++) {
        const struct ins_chan *ci = &is->ch[c];
        if (!ci->valid || !vert_on(c)) continue;
        const struct ins_feat *clip = insight_find(IK_CLIP, c);
        if (ci->clipped || (clip && clip->stable_ms >= 500)) add(SG_CLIP, PG_CH1 + c, 5, c, "clipped: turn V/DIV up", 0);
        else if (!ci->flat && ci->pp < 18 && vert_vb(c) > 0) add(SG_SMALL, PG_CH1 + c, 5, c, "is small: turn V/DIV down", 0);
    }
    if (bvu.state == BVS_CAND || bvu.state == BVS_OFFER) add(SG_BUS, PG_BUS, 1, -1, "Bus found: open the BUS VIEW", 0);
    if (busview_active() && bq_ready() && bvu.hits) { char t[40], *q = put_uint(t, bvu.hits); q = put_str(q, bvu.hits == 1 ? " hit of " : " hits of "); q = busview_query_text(q); q = put_str(q, ": FIND NEXT"); *q = 0; add(SG_HIT, PG_BUS, 22, -1, t, 0); }
    if (busview_active() && gd_on && gd_have() && gd_total()) { char t[40], *q = put_uint(t, gd_total()); q = put_str(q, gd_total() == 1 ? " deviation from the golden bus" : " deviations from the golden bus"); *q = 0; add(SG_GOLD, PG_BUS, 28, -1, t, 0); }
    if (burst) add(SG_BURST, PG_PULSE, 0, -1, "Burst: Pulse / Overtime trigger locks its start", 0);
    if (glitch) add(SG_GLITCH, PG_ACQ, 5, -1, "Glitch seen: HISTORY search finds more", 0);
    for (int s = 0; s < 2; s++) if (snap_differs(s)) add(SG_SETUP, PG_ACQ, SNAP_E0 + s, -1, s ? "Saved setup B: " : "Saved setup A: ", snap_name(s));
    for (int c = 0; c < 2; c++) {
        const struct ins_chan *ci = &is->ch[c];
        if (ci->valid && !ci->flat && ci->noise_x10 * 6 >= ci->pp * 10 && ci->pp >= 8) { add(SG_NOISE, PG_ACQ, 3, -1, "Noisy: AVERAGING calms the numbers", 0); break; }
    }
}

void sug_force(void) { t_last = os_now_ms(); build(); }
void sug_refresh(unsigned now)
{
    if (t_last && now - t_last < 1000) return;
    t_last = now ? now : 1;
    build();
}
int sug_n(void) { return suggest_on ? nlist : 0; }
const struct sug *sug_get(int i) { return i >= 0 && i < nlist ? &list[i] : 0; }
const char *sug_why(int pg, int e)
{
    for (int i = 0; i < nlist; i++) if (list[i].pg == pg && list[i].e == e) return list[i].why;
    return "";
}
int sug_rule_target(int rule, int *pg, int *e)
{
    for (int i = 0; i < nlist; i++) if (list[i].rule == rule) { *pg = list[i].pg; *e = list[i].e; return 1; }
    return 0;
}

/* the pointer */
static struct { int on, pg, e; unsigned until; } tg;
void guide_target_set(int pg, int e, unsigned now, unsigned ttl)
{
    tg.on = 1; tg.pg = pg; tg.e = e; tg.until = now + ttl;
    if (!tg.until) tg.until = 1;
}
void guide_target_clear(void) { tg.on = 0; }
int guide_target(int *pg, int *e)
{
    if (!tg.on) return 0;
    if ((int)(os_now_ms() - tg.until) >= 0) { tg.on = 0; return 0; }
    *pg = tg.pg; *e = tg.e;
    return 1;
}
void guide_target_pressed(int pg, int e) { if (tg.on && tg.pg == pg && tg.e == e) tg.on = 0; }
int guide_blink_page(int pg)
{
    int p, q;
    if (!guide_target(&p, &q) || p != pg) return 0;
    return 1 + (int)((os_now_ms() / 400u) & 1u);
}
int guide_blink(int pg, int e)
{
    int p, q;
    if (!guide_target(&p, &q) || p != pg || q != e) return 0;
    return 1 + (int)((os_now_ms() / 400u) & 1u);
}

/* the arbiter */
int hint_winner(void)
{
    if (bvu.state == BVS_OFFER && !busview_active()) return HINT_OFFER;
    if (detect_hint_on && autodet_hint_live()) return HINT_AUTO;
    if (overlay_badge_on(2)) return HINT_TIP;
    if (overlay_badge_on(1)) return HINT_TOURBADGE;
    return HINT_NONE;
}
int hint_blocked(int owner)
{
    if (busview_active() && owner < HINT_AUTO) return 1;
    return hint_winner() > owner;
}

/* measurements kept from the tour */
static unsigned smask[2];
static struct { signed char c, slot, old, m; } sv[6];
static int nsv;
static unsigned char nextslot[2];

static int meas_of(int kind)
{
    switch (kind) {
    case IK_PERIOD: return M_PERIOD;
    case IK_FREQ: return M_FREQ;
    case IK_PKPK: return M_PKPK;
    case IK_RISE: return M_RISE;
    case IK_FALL: return M_FALL;
    case IK_OVERSHOOT: return M_OVER;
    case IK_DUTY: return M_DUTY;
    case IK_PULSE_HI: return M_PWPOS;
    case IK_PULSE_LO: return M_PWNEG;
    case IK_DC: return M_MEAN;
    case IK_HIGH: return M_MAX;
    case IK_LOW: return M_MIN;
    default: return -1;                                              /* burst, glitch, clipping, blocks, noise: no card, the overlay keeps them */
    }
}
unsigned sub_mask(int ch) { return ch >= 0 && ch < 2 ? smask[ch] : 0; }
int sub_has(int kind, int ch) { return ch >= 0 && ch < 2 && kind >= 0 && kind < 32 && (smask[ch] >> kind & 1u); }
int sub_add(int kind, int ch)
{
    if (ch < 0 || ch > 1 || kind < 0 || kind >= IK_NKIND) return -1;
    if (sub_has(kind, ch)) return 1;
    smask[ch] |= 1u << kind;
    int m = meas_of(kind);
    if (m >= 0) {
        int shown = 0;
        for (int s = 0; s < 3; s++) if (meas_sel[ch][s] == m) shown = 1;
        if (!shown) {
            static const unsigned char order[3] = {2, 1, 0};         /* the card nearest to the bottom first: the default top card stays */
            int slot = order[nextslot[ch]++ % 3];
            int k = 0;
            while (k < nsv && !(sv[k].c == ch && sv[k].slot == slot)) k++;                  /* a slot taken over again keeps the value from before the first take-over */
            if (k < nsv) sv[k].m = (signed char)m;
            else if (nsv < 6) { sv[nsv].c = (signed char)ch; sv[nsv].slot = (signed char)slot; sv[nsv].old = (signed char)meas_sel[ch][slot]; sv[nsv].m = (signed char)m; nsv++; }
            meas_sel_set(ch, slot, m);
        }
    }
    settings_save();
    overlay_event();
    return 0;
}
void sub_clear(void)
{
    while (nsv > 0) { nsv--; if (meas_sel[(int)sv[nsv].c][(int)sv[nsv].slot] == sv[nsv].m) meas_sel_set(sv[nsv].c, sv[nsv].slot, sv[nsv].old); }
    smask[0] = smask[1] = 0; nextslot[0] = nextslot[1] = 0;
    settings_save();
    overlay_event();
}
int guide_load_kv(const char *k, unsigned v)
{
    if (str_eq(k, "suggest")) { suggest_on = v != 0; return 1; }
    if (str_eq(k, "sub0")) { smask[0] = v; return 1; }
    if (str_eq(k, "sub1")) { smask[1] = v; return 1; }
    if (k[0] == 's' && k[1] == 'v' && k[2] >= '0' && k[2] <= '5' && !k[3]) {                  /* kept measurements: 1 | ch << 1 | slot << 2 | old << 4 | m << 12 */
        int i = k[2] - '0';
        if (!(v & 1) || (v >> 2 & 3) > 2 || (v >> 4 & 255) >= NMEAS || (v >> 12 & 255) >= NMEAS) return 1;
        sv[i].c = (signed char)(v >> 1 & 1); sv[i].slot = (signed char)(v >> 2 & 3); sv[i].old = (signed char)(v >> 4 & 255); sv[i].m = (signed char)(v >> 12 & 255);
        if (i >= nsv) nsv = i + 1;
        return 1;
    }
    return snap_load_kv(k, v);
}
char *guide_settings(char *p)
{
    p = put_str(p, "suggest="); p = put_uint(p, (unsigned)suggest_on); *p++ = '\n';
    p = put_str(p, "sub0="); p = put_uint(p, smask[0]); *p++ = '\n';
    p = put_str(p, "sub1="); p = put_uint(p, smask[1]); *p++ = '\n';
    for (int i = 0; i < nsv; i++) {
        p = put_str(p, "sv"); *p++ = (char)('0' + i); *p++ = '=';
        p = put_uint(p, 1u | (unsigned)sv[i].c << 1 | (unsigned)sv[i].slot << 2 | (unsigned)(unsigned char)sv[i].old << 4 | (unsigned)(unsigned char)sv[i].m << 12); *p++ = '\n';
    }
    return snap_settings(p);
}

/* link command 0x6e op 7 */
void guide_dump(unsigned char *o, int *n)
{
    unsigned char *s = o;
    int pg = -1, e = -1;
    int live = guide_target(&pg, &e);
    *o++ = (unsigned char)suggest_on; *o++ = (unsigned char)nlist; *o++ = (unsigned char)hint_winner(); *o++ = (unsigned char)live;
    *o++ = (unsigned char)pg; *o++ = (unsigned char)e; *o++ = (unsigned char)nsv; *o++ = 0;
    for (int c = 0; c < 2; c++) { *o++ = (unsigned char)smask[c]; *o++ = (unsigned char)(smask[c] >> 8); *o++ = (unsigned char)(smask[c] >> 16); *o++ = (unsigned char)(smask[c] >> 24); }
    {
        int fpg = 255, fe = 255, fsec = 255, dummy; char l[MENU_VAL], v[MENU_VAL]; const char *h;
        if (menu_page == PG_CAR && car_info(car_focus(), &fpg, &fe, &fsec, l, v, &dummy, &h) == 2) {}
        else fpg = fe = fsec = 255;
        *o++ = (unsigned char)fpg; *o++ = (unsigned char)fe; *o++ = (unsigned char)fsec; *o++ = (unsigned char)(menu_page == PG_CAR ? car_n() : 0);
        int tc = 0, tk = tour_step_kind(&tc);
        *o++ = (unsigned char)tk; *o++ = (unsigned char)tc;
    }
    for (int i = 0; i < nlist; i++) {
        *o++ = (unsigned char)list[i].pg; *o++ = (unsigned char)list[i].e; *o++ = (unsigned char)list[i].rule; *o++ = (unsigned char)list[i].ch;
        for (int k = 0; k < (int)sizeof list[i].why; k++) *o++ = (unsigned char)list[i].why[k];
    }
    { int f = menu_page == PG_CAR ? car_focus() : 0, t = menu_page == PG_CAR ? car_n() : 0;     /* after the list: index of the carousel focus and length of the list (16 bit) */
      *o++ = (unsigned char)f; *o++ = (unsigned char)(f >> 8); *o++ = (unsigned char)t; *o++ = (unsigned char)(t >> 8); }
    { int mc = menu_cur;                                            /* then: the F menu: cursor (16 bit), columns, entries per column, rows used, columns that fit; entries and capacity of each page */
      *o++ = (unsigned char)mc; *o++ = (unsigned char)(mc >> 8); *o++ = (unsigned char)menu_ncols(); *o++ = (unsigned char)menu_per(); *o++ = (unsigned char)menu_rows_eff(); *o++ = (unsigned char)menu_maxcols();
      *o++ = PAGES;
      for (int pg = 0; pg < PAGES; pg++) { int cap; int n = menu_page_fill(pg, &cap); *o++ = (unsigned char)n; *o++ = (unsigned char)cap; } }
    *n = (int)(o - s);
}

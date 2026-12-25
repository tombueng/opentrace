/* autodet.c: automatic recognition on the device (docs/manual/08-insight.md). Both parts run from the main loop without blocking.
 *
 *  1. DETECT (menu slot, link command 0x74): probes timebases 11, 13, 15, 17, 19, 21 with two records each, analyses every record with detect.c,
 *     picks the timebase with the best card score (a decoded bus beats generic cards, ties go to the recommended timebase; autodet.py), also tries
 *     the recommended timebase of the best card, sets the winner and shows its card (green for a valid bus, 30 s). Nothing recognisable: the
 *     previous setting is restored and the card "Nothing recognisable" appears.
 *  2. Passive hint: every 2 s one record of the current timebase is analysed; a decoded bus with confidence >= 80 seen three times in a row
 *     gets a card (6 s, refreshed while it stays); the setting is not touched. Menu: Display, AUTO HINT. */
#include "otd.h"
#include "detect.h"
#include "busview.h"
#include "insight.h"

enum { ADS_IDLE = 0, ADS_RUN = 1, ADS_FOUND = 2, ADS_NONE = 3, ADS_CANCEL = 4 };

#define NCAND 6
#define TB_LO 9
#define TB_HI 22
#define PROBE_TIMEOUT_MS 4000u
#define HINT_PERIOD_MS 2000u
#define HINT_NEED 3
#define SCORE_NONE 50                                   /* per mille: at or below this nothing was recognised (autodet.py: 0.05) */

static const signed char cand_tb[NCAND] = {11, 13, 15, 17, 19, 21};

int detect_hint_on = 1;
static int state, step, nsteps, got, skip, refined, have_level, level_mid;
static int plan[NCAND + 1];
static unsigned probe_ms;
static struct { int tb, slope, level, autotrig, mode; } saved;
static struct det_result R;
static struct det_card topc[TB_HI + 1];
static int topscore[TB_HI + 1], probed[TB_HI + 1];
static struct det_card last_card;
static int last_tb;
static unsigned hint_ms;
static int hint_cnt, hint_key, hint_pend, hint_shown;
static unsigned hint_card_ms;
static char hint_title[48];

int autodet_state(void) { return state; }
int autodet_step(void) { return step + 1; }
int autodet_steps(void) { return nsteps; }
int autodet_tb(void) { return state == ADS_FOUND ? last_tb : state == ADS_RUN ? cfg.tb : 0; }
int autodet_kind(void) { return state == ADS_FOUND ? last_card.kind : 0; }
int autodet_conf(void) { return state == ADS_FOUND ? last_card.conf : 0; }
int autodet_valid(void) { return state == ADS_FOUND ? last_card.valid : 0; }
const char *autodet_hint_title(void) { return hint_title; }
int autodet_hint_live(void) { return hint_title[0] && os_now_ms() - hint_card_ms < 7000u; }
const char *autodet_title(void) { return state == ADS_FOUND ? last_card.title : ""; }

static void cfg_set(int tb, int slope, int level_valid, int level, int mode)
{
    unsigned char p[8];
    unsigned lv = level_valid ? (unsigned)level & 0xFFFF : CFG_KEEP16;
    p[0] = tb < 0 ? CFG_KEEP8 : (unsigned char)tb;
    p[1] = slope < 0 ? CFG_KEEP8 : (unsigned char)slope;
    p[2] = (unsigned char)lv; p[3] = (unsigned char)(lv >> 8);
    p[4] = 0xFF; p[5] = 0xFF;
    p[6] = 1;                                           /* auto trigger: records arrive even without an edge */
    p[7] = mode < 0 ? CFG_KEEP8 : (unsigned char)mode;
    cfg_apply_payload(p, 8);
}

static void show_running(void)
{
    char t[40], l1[48], l2[48], *p;
    p = put_str(t, "DETECT running"); *p = 0;
    p = put_str(l1, "timebase ");
    p = put_uint(p, (unsigned)cfg.tb);
    p = put_str(p, " (");
    p = put_uint(p, (unsigned)(step + 1));
    p = put_str(p, "/");
    p = put_uint(p, (unsigned)nsteps);
    p = put_str(p, ")"); *p = 0;
    p = put_str(l2, "CH1 / CH2, 2 records each"); *p = 0;
    ui_set_card(t, l1, l2, 2, 5);
}

static void probe(int tb)
{
    cfg_set(tb, 0, have_level, level_mid, MODE_RUN);
    skip = 1; got = 0;                                  /* the record that was in flight during the change is dropped */
    probe_ms = os_now_ms();
    show_running();
}

static void restore_setting(void)
{
    cfg_set(saved.tb, saved.slope, 1, saved.level, saved.mode);
    unsigned char p[8] = {CFG_KEEP8, CFG_KEEP8, 0xFF, 0x7F, 0xFF, 0xFF, (unsigned char)saved.autotrig, CFG_KEEP8};
    cfg_apply_payload(p, 8);
}

static void finish_nothing(int st)
{
    state = st;
    restore_setting();
    if (st == ADS_CANCEL) ui_set_card("DETECT", "cancelled", "setting restored", 2, 6);
    else ui_set_card("Nothing recognisable", "no signal or bus found on 11..21", "setting restored, check probe and level", 2, 12);
    notice(st == ADS_CANCEL ? "detect: cancelled" : "detect: nothing recognisable");
}

static void finish_found(int tb, const struct det_card *c)
{
    state = ADS_FOUND;
    last_card = *c; last_tb = tb;
    cfg_set(tb, c->slope, c->src != 1 && !proc_detect_on_math(), c->level, MODE_RUN);      /* the device triggers on CH1: a signal on CH2 (or on M) keeps the level */
    char l2[120], *p = put_str(l2, "tb ");
    p = put_uint(p, (unsigned)tb);
    p = put_str(p, " (");
    p = put_time_ns(p, sample_period_ns(tb));
    p = put_str(p, "/pt)");
    p = put_str(p, c->partial ? ", partial record" : c->valid ? ", valid" : "");
    *p = 0;
    ui_set_card(c->title, c->l1[0] ? c->l1 : c->l2, l2, c->valid ? 1 : c->conf >= 50 ? 0 : 2, 30);
    notice("detect: done");
}

static void evaluate(void)
{
    int best_tb = -1, best = 0;
    for (int tb = TB_LO; tb <= TB_HI; tb++)             /* ascending: ties keep the faster timebase (autodet.py) */
        if (probed[tb] && topscore[tb] > best + 1) { best = topscore[tb]; best_tb = tb; }
    if (best_tb < 0 || best <= SCORE_NONE) { finish_nothing(ADS_NONE); return; }
    int h = topc[best_tb].tb_hint;                      /* the recommended timebase wins when it was probed and is not worse (3 %) */
    if (h >= TB_LO && h <= TB_HI && probed[h] && topscore[h] * 1000 >= best * 970) best_tb = h;
    finish_found(best_tb, &topc[best_tb]);
}

int autodet_start(void)
{
    if (state == ADS_RUN) return 1;
    if (!hw_ok()) return 2;
    if (autoset_running) return 1;
    saved.tb = cfg.tb; saved.slope = cfg.slope; saved.level = cfg.level; saved.autotrig = cfg.autotrig; saved.mode = cfg.mode;
    for (int i = 0; i <= TB_HI; i++) { probed[i] = 0; topscore[i] = 0; }
    for (int i = 0; i < NCAND; i++) plan[i] = cand_tb[i];
    nsteps = NCAND; step = 0; refined = 0; have_level = 0; level_mid = 0;
    state = ADS_RUN;
    hint_cnt = 0;
    probe(plan[0]);
    return 0;
}

void autodet_cancel(void)
{
    if (state == ADS_RUN) finish_nothing(ADS_CANCEL);
}

/* the analysis of one record taken at the timebase of the current step */
static void probe_record(void)
{
    if (skip > 0) { skip--; probe_ms = os_now_ms(); return; }
    int tb = cfg.tb;
    if (tb != plan[step]) { probe(plan[step]); return; }     /* CONFIG or a key changed the timebase during the scan: back to the step (and tb is always inside probed[]) */
    const signed char *d1, *d2;
    proc_detect_pair(&d1, &d2);
    detect_analyze(d1, d2, sample_period_ns(tb), &R);
    if (R.ch1_usable && !have_level && !proc_detect_on_math()) { have_level = 1; level_mid = R.ch1_mid; }
    if (R.best >= 0 && (!probed[tb] || R.best_score > topscore[tb])) { topc[tb] = R.c[R.best]; topscore[tb] = R.best_score; }
    probed[tb] = 1;
    probe_ms = os_now_ms();
    if (++got < 2) return;
    step++;
    if (step < nsteps) { probe(plan[step]); return; }
    if (!refined) {
        refined = 1;
        int best_tb = -1, best = 0;
        for (int t = TB_LO; t <= TB_HI; t++) if (probed[t] && topscore[t] > best + 1) { best = topscore[t]; best_tb = t; }
        if (best_tb >= 0 && best > SCORE_NONE) {
            int h = topc[best_tb].tb_hint;
            if (h >= TB_LO && h <= TB_HI && !probed[h]) { plan[nsteps++] = h; probe(h); return; }
        }
    }
    evaluate();
}

/* passive hint */
static int hint_class(const struct det_card *c) { return (c->kind << 24) ^ (int)c->rate ^ (c->src << 20); }

static void hint_record(void)
{
    hint_pend = 0;
    const signed char *d1, *d2;
    proc_detect_pair(&d1, &d2);
    detect_analyze(d1, d2, sample_period_ns(cfg.tb), &R);
    const struct det_card *c = R.n ? &R.c[0] : 0;
    busview_card(c, cfg.tb);
    if (!detect_hint_on) return;
    if (busview_active()) { hint_cnt = 0; return; }
    if (!c || !c->bus || c->conf < 80) { hint_cnt = 0; hint_key = 0; if (os_now_ms() - hint_card_ms > 7000u) hint_title[0] = 0; return; }
    int k = hint_class(c);
    if (k == hint_key) hint_cnt++; else { hint_key = k; hint_cnt = 1; }
    if (hint_cnt < HINT_NEED) return;
    hint_card_ms = os_now_ms();
    hint_shown = 1;
    { int i = 0; for (; c->title[i] && i < 47; i++) hint_title[i] = c->title[i]; hint_title[i] = 0; }
    char l2[56], *p = put_str(l2, "seen at tb ");
    p = put_uint(p, (unsigned)cfg.tb);
    p = put_str(p, " (setting unchanged)");
    *p = 0;
    ui_set_card(c->title, c->l1[0] ? c->l1 : c->l2, l2, c->valid ? 1 : 0, 6);
}

void autodet_on_record(void)
{
    if (state == ADS_RUN) { probe_record(); return; }
    if (hint_pend && (detect_hint_on || auto_level >= 3 || busview_wants_scan()) && !asleep && cfg.mode == MODE_RUN && !autoset_running && rec.valid) hint_record();
}

void autodet_poll(void)
{
    unsigned now = os_now_ms();
    if (state == ADS_RUN) {
        if (now - probe_ms > PROBE_TIMEOUT_MS) finish_nothing(ADS_NONE);                /* no record comes: give up, restore */
        else if (now - hint_ms > 1000u) { hint_ms = now; show_running(); }
        return;
    }
    static unsigned period;
    if (!period) {                                      /* OTD_HINT_MS: shorter check interval for the host tests */
        const char *e = os_getenv("OTD_HINT_MS");
        period = e && parse_uint(e) >= 100 ? parse_uint(e) : HINT_PERIOD_MS;
    }
    if (now - hint_ms >= period) { hint_ms = now; hint_pend = 1; }
    (void)hint_card_ms; (void)hint_shown;
}

/* Tips and guidance (docs/insight_overlay.md): a context -> one short friendly hint, shown as a badge at the right edge (the badge system of overlay.c),
 * once per function (the "seen" bits are saved in settings.cfg), at most one at a time, never while the user is busy. The same texts are the page TIPS of
 * the HELP key, and the explanations of the menu entries of this module for the knob menu. */
#include "otd.h"
#include "insight.h"
#include "integrity.h"

int tips_on = 1;
static unsigned seen_bits;
static unsigned shown_ms, last_poll_ms, first_ms;
static int pending = -1;
static unsigned shown_ttl = 7000;

static const char *const tip_text[TIP_N] = {
    "F1 (menu closed) > a guided tour of this signal",
    "Labels: Display > ANNOTATE Off/Auto/Full",
    "CH1/CH2 moved apart on screen only",
    "Noisy: Acquire > AVERAGING calms numbers",
    "Clipped: turn VOLTS/DIV up",
    "Small signal: turn VOLTS/DIV down",
    "Burst: a pulse or overtime trigger locks its start",
    "Glitch seen: HISTORY search finds more",
    "Tour done. F1 (menu closed) runs it again",
    "Zoom is display only. V0: step, click keeps, hold clears",
    "Tip: click V0 for the knob menu",
    "Bus found: Bus page > NOW opens the BUS VIEW",
    "Sound: UTILITY > GEIGER ticks on events",
    "Colours: UTILITY > COLOUR SCHEME",
    "Hold V0 on an entry to pin it: pins come first",
    "Welcome! V0: turn = browse, click = select, hold = pin",
};
static const char *const tip_help[TIP_N] = {
    "F1 with the menu closed starts a tour: the scope zooms to what it found",
    "ANNOTATE (Display page): measurements are written on the picture",
    "In Auto and Full, overlapping CH1 / CH2 are moved apart on screen only",
    "Noisy signals: Acquire > AVERAGING makes the cards calm",
    "Clipped signal: the trace touches the rails, turn VOLTS/DIV up",
    "Small signal: turn VOLTS/DIV down, the ADC has 8 bits only",
    "Burst: a pulse or overtime trigger (Trigger 2nd page) locks its start",
    "Glitch: Acquire > HISTORY > search finds narrow pulses",
    "After the tour: F1 starts it again, any other key leaves it",
    "Tour: V0 turn steps, click keeps the value on a card, hold clears",
    "V0 (the big knob) click opens the knob menu, hold pins an entry",
    "A bus was recognised: the Bus page entry NOW opens the bus view",
    "UTILITY: SOUND, KEY CLICK and GEIGER (ticks on trigger hits / events)",
    "UTILITY > COLOUR SCHEME: Classic, Panel, High contrast, Colour-blind safe",
    "Knob menu: hold V0 on an entry to pin it, pinned entries come first",
    "First start: V0 turn browses, click selects, hold pins, F0 = menu",
};
/* which tips point at a menu entry ("press here ->"): the entry of a suggestion rule, or a fixed entry */
static int tip_target(int tip, int *pg, int *e)
{
    switch (tip) {
    case TIP_CLIPPED: return sug_rule_target(SG_CLIP, pg, e);
    case TIP_SMALL: return sug_rule_target(SG_SMALL, pg, e);
    case TIP_BURST: return sug_rule_target(SG_BURST, pg, e);
    case TIP_GLITCH: return sug_rule_target(SG_GLITCH, pg, e);
    case TIP_NOISY: return sug_rule_target(SG_NOISE, pg, e);
    case TIP_BUS: return sug_rule_target(SG_BUS, pg, e);
    case TIP_ANNOTATE: *pg = PG_DISP; *e = ANN_E0; return 1;
    case TIP_SOUND: *pg = PG_SYS; *e = SND_E0 + 2; return 1;
    case TIP_SCHEME: *pg = PG_SYS; *e = 12; return 1;
    default: return 0;
    }
}

const char *tips_text(int tip) { return tip >= 0 && tip < TIP_N ? tip_text[tip] : ""; }
unsigned tips_seen_bits(void) { return seen_bits; }
void tips_reset_seen(void) { seen_bits = 0; settings_save(); }
void tips_used(int tip) { if (tip >= 0 && tip < TIP_N && !(seen_bits & (1u << tip))) { seen_bits |= 1u << tip; settings_save(); } }
void tips_toggle_on(void) { tips_on = !tips_on; if (!tips_on) overlay_badge_off(2); settings_save(); }

int tips_load_kv(const char *k, unsigned v)
{
    if (str_eq(k, "tips")) { seen_bits = v & ((1u << TIP_N) - 1); return 1; }
    if (str_eq(k, "tipson")) { tips_on = v != 0; return 1; }
    if (str_eq(k, "annot")) { if (v < ANN_N) annotate_mode = (int)v; return 1; }
    if (str_eq(k, "tourbadge")) { tour_badge_on = v != 0; return 1; }
    if (intg_load_kv(k, v)) return 1;
    return guide_load_kv(k, v);
}

char *tips_settings(char *p)
{
    static const char *const k[4] = {"tips", "tipson", "annot", "tourbadge"};
    unsigned v[4] = {seen_bits, (unsigned)tips_on, (unsigned)annotate_mode, (unsigned)tour_badge_on};
    for (int i = 0; i < 4; i++) { p = put_str(p, k[i]); *p++ = '='; p = put_uint(p, v[i]); *p++ = '\n'; }
    return intg_settings(guide_settings(p));
}

static void show(int tip, unsigned now)
{
    if (seen_bits & (1u << tip)) return;
    seen_bits |= 1u << tip;
    char t[OV_TXT], *q = put_str(t, tip_text[tip]);
    int pg, e;
    shown_ttl = tip == TIP_WELCOME ? 12000u : 7000u;
    if (tip_target(tip, &pg, &e)) { q = put_str(q, "   F0 ->"); guide_target_set(pg, e, now, 25000u); }      /* press here: F0 opens that page, then its tile blinks and names the key (ui.c draw_menu_col) */
    *q = 0;
    t[OV_TXT - 1] = 0;
    overlay_badge(2, t, 3, shown_ttl);
    shown_ms = now;
    settings_save();
}

void tips_event(int tip)
{
    if (!tips_on || tip < 0 || tip >= TIP_N) return;
    if (seen_bits & (1u << tip)) return;
    pending = tip;                                              /* shown by the next poll, when no other tip is up */
}

void tips_poll(unsigned now, int idle_ms, int menu_open)
{
    if (!first_ms) first_ms = now ? now : 1;
    sug_refresh(now);
    if (hint_blocked(HINT_TIP)) overlay_badge_off(2);              /* the arbiter: an offer card or the bus view wins over a tip, a tip over the tour badge */
    if (hint_blocked(HINT_TOURBADGE)) overlay_badge_off(1);
    if (!tips_on || now - last_poll_ms < 500) return;
    last_poll_ms = now;
    if (overlay_badge_on(2) && now - shown_ms < shown_ttl) return;
    if (now - shown_ms < shown_ttl + 2000 && shown_ms) return;
    if (menu_open || idle_ms < 1500 || hint_blocked(HINT_TIP)) return;
    if (pending >= 0) { int t = pending; pending = -1; show(t, now); return; }
    const struct ov_state *ov = overlay_get();
    int pg, e;
    int clip = sug_rule_target(SG_CLIP, &pg, &e), small = sug_rule_target(SG_SMALL, &pg, &e), burst = sug_rule_target(SG_BURST, &pg, &e);
    int glitch = sug_rule_target(SG_GLITCH, &pg, &e), noisy = sug_rule_target(SG_NOISE, &pg, &e), bus = sug_rule_target(SG_BUS, &pg, &e);
    int bubbles = 0;
    for (int i = 0; i < ov->nprim; i++) if (ov->p[i].type == OVP_BUBBLE) bubbles++;
#define TRY(t, cond) if ((cond) && !(seen_bits & (1u << (t)))) { show(t, now); return; }       /* the first unseen tip whose context holds */
    TRY(TIP_WELCOME, now - first_ms > 2500)
    TRY(TIP_CLIPPED, clip)
    TRY(TIP_BUS, bus)
    TRY(TIP_SEPARATED, annotate_mode != ANN_OFF && bubbles >= 2 && ov->sep_active)
    TRY(TIP_ANNOTATE, annotate_mode != ANN_OFF && bubbles >= 2)
    TRY(TIP_TOUR, tour_badge_on && now - first_ms > 6000 && tour_available())
    TRY(TIP_BURST, burst)
    TRY(TIP_GLITCH, glitch)
    TRY(TIP_NOISY, noisy)
    TRY(TIP_SMALL, small)
    TRY(TIP_ZOOM, tour_active())
    TRY(TIP_MENU, now - first_ms > 30000)
    TRY(TIP_SOUND, now - first_ms > 60000)
    TRY(TIP_SCHEME, now - first_ms > 120000)
#undef TRY
}

/* help page TIPS: every tip, marked when it has been shown */
int tips_help_lines(void) { return TIP_N + 2; }
int tips_help_line(int i, char *out)
{
    out[0] = 0;
    if (i < 0 || i >= TIP_N + 2) return -1;
    char *p = out;
    if (i == 0) { p = put_str(p, tips_on ? "Tips are on (Display page > TIPS). A tip is shown once." : "Tips are off (Display page > TIPS)."); *p = 0; return 2; }
    if (i == 1) { *p = 0; return 1; }
    int t = i - 2;
    p = put_str(p, seen_bits & (1u << t) ? "[x] " : "[ ] ");
    p = put_str(p, tip_help[t]);
    *p = 0;
    return seen_bits & (1u << t) ? 1 : 0;
}

const char *tips_entry_help(int pg, int e)
{
    if (pg == PG_INTEG || (pg == PG_DISP && e >= 16)) return intg_entry_help(pg, e);
    if (pg != PG_DISP) return "";
    switch (e) {
    case ANN_E0: return "Writes the measurements on the picture.|Off, Auto (calm signals) or Full (everything).";
    case ANN_E0 + 1: return "Shows the F1 > TOUR badge when the scope is idle|and has found something to zoom to.";
    case ANN_E0 + 2: return "Short friendly hints, each shown once, pointing|at the entry (F0 ->). The HELP page TIPS lists them.";
    case ANN_E0 + 3: return "Adds the section Suggested on top of the knob menu:|entries that fit what the scope sees in the signal.";
    default: return "";
    }
}

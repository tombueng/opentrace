/* AUTO mode: the scope helps until the user takes over (docs/ui/auto_mode.md).
 * auto_level 0 = off (never saved), 1 = LAYOUT, 2 = SETUP (plus autoset), 3 = DETECT (plus signal recognition); the AUTOSET key steps through them.
 * auto_touch() is called by every manual path and switches AUTO off before the manual change is applied.
 * Nothing here writes the analog stage: only trigger configuration and display mapping. */
#include "otd.h"
#include "insight.h"

int auto_level;  /* 0..3, not persistent */
int auto_presses;
unsigned auto_touches;
static unsigned press_ms, level_ms, follow_ms, lost_ms;
static int pend_detect, follow_have, follow_bad;
static unsigned long long ref_f;
static unsigned ref_pp;
static int was_autoset;

#define PRESS_WINDOW_MS 3000u
#define FOLLOW_MS 1500u
#define FOLLOW_BAD 3
#define FOLLOW_GAP_MS 6000u

const char *auto_name(int lv) { return lv == 1 ? "LAYOUT" : lv == 2 ? "SETUP" : lv == 3 ? "DETECT" : "off"; }

/* stop what AUTO started: a running autoset or DETECT would fight the manual change */
static void cancel_runs(void)
{
    pend_detect = 0;
    if (autoset_running) autoset_running = 0;
    if (autodet_state() == 1) autodet_cancel();
}

void auto_touch(void)
{
    if (!auto_level) return;
    auto_level = 0;
    auto_touches++;
    follow_have = 0;
    cancel_runs();
    notice("AUTO off (you took over)");
    overlay_event();
}

static void enter(int lv)
{
    auto_level = lv;
    level_ms = os_now_ms();
    follow_have = 0; follow_bad = 0;
    overlay_event();
    char t[40], *p = put_str(t, "AUTO ");
    if (lv == 0) {
        cancel_runs();
        p = put_str(p, "off");
    } else {
        p = put_uint(p, (unsigned)lv); p = put_str(p, "/3 "); p = put_str(p, auto_name(lv));
    }
    *p = 0;
    notice(t);
    if (lv == 2) { was_autoset = 0; autoset_start(); was_autoset = autoset_running; }
    else if (lv == 3) pend_detect = 1;
}

void auto_key(void)
{
    unsigned now = os_now_ms();
    if (!press_ms || now - press_ms > PRESS_WINDOW_MS) auto_presses = 0;
    press_ms = now ? now : 1;
    auto_presses++;
    enter((auto_level + 1) & 3);
}

void auto_set_level(int lv)
{
    if (lv < 0 || lv > 3 || lv == auto_level) return;
    enter(lv);
}

/* LED of the AUTOSET key: on while AUTO is on; level 2 blinks off once every 2 s, level 3 twice (LEDs are on/off only) */
int auto_led(unsigned now)
{
    if (!auto_level) return 0;
    unsigned t = (now - level_ms) % 2000u;
    if (auto_level == 2) return !(t >= 1000u && t < 1250u);
    if (auto_level == 3) return !((t >= 1000u && t < 1250u) || (t >= 1500u && t < 1750u));
    return 1;
}

static int stable_signal(unsigned long long *f, unsigned *pp)
{
    for (int c = 0; c < 2; c++) {
        const struct mres *r = meas_get(c);
        if (r->n >= 8 && r->f_ok && !r->f_unst && r->pp_uv) { *f = r->f_mhz; *pp = r->pp_uv; return 1; }
    }
    return 0;
}

void auto_poll(void)
{
    if (!auto_level) return;
    unsigned now = os_now_ms();
    if (pend_detect && !autoset_running && autodet_state() != 1 && cfg.mode == MODE_RUN) {
        pend_detect = 0;
        autodet_start();
    }
    if (auto_level < 2) return;
    if (was_autoset && !autoset_running) {
        was_autoset = 0; follow_have = 0; follow_ms = now;
    }
    if (autoset_running || autodet_state() == 1 || now - follow_ms < FOLLOW_MS) return;
    follow_ms = now;
    unsigned long long f; unsigned pp;
    if (!stable_signal(&f, &pp)) { follow_bad = 0; return; }
    if (!follow_have) { ref_f = f; ref_pp = pp; follow_have = 1; follow_bad = 0; return; }
    int big = f * 5 > ref_f * 13 || f * 13 < ref_f * 5 || (unsigned long long)pp * 5 > (unsigned long long)ref_pp * 13 || (unsigned long long)pp * 13 < (unsigned long long)ref_pp * 5;  /* factor > 2.6 */
    if (!big) { follow_bad = 0; return; }
    if (++follow_bad < FOLLOW_BAD || now - lost_ms < FOLLOW_GAP_MS) return;
    follow_bad = 0; lost_ms = now ? now : 1;
    autoset_start();
    was_autoset = autoset_running;
}

/* status bar text, e.g. "AUTO 2/3 SETUP" (empty while off) */
char *auto_status(char *p)
{
    if (!auto_level) return p;
    p = put_str(p, "AUTO ");
    p = put_uint(p, (unsigned)auto_level);
    p = put_str(p, "/3 ");
    return put_str(p, auto_name(auto_level));
}

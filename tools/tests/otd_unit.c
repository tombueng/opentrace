/* Unit harness for tools/tests/test_otd_robust2.py: history.c (search, software trigger, browsing) and stat.c of otd with stubs for the rest.
 *   gcc -DHOST -I target/otd -o otd_unit tools/tests/otd_unit.c target/otd/history.c target/otd/stat.c
 * The scenario is the first argument; every scenario prints "key=value" lines. */
#include <stdio.h>
#include <string.h>
#include "otd.h"

struct cfg cfg;
struct record rec;
int rec_new, autoset_running, g_det_state, g_cancel_calls, g_stop_calls, g_set_mode_calls;
unsigned rec_seq;
struct deadtime dead;
static unsigned g_period = 400;
static unsigned long long g_now_us;

unsigned long long os_now_us(void) { return g_now_us += 3; }
unsigned os_now_ms(void) { return (unsigned)(g_now_us / 1000); }
unsigned sample_period_ns(int idx) { (void)idx; return g_period; }
int cfg_apply_payload(const unsigned char *p, int n) { (void)p; (void)n; return 0; }
void ui_persist_reset(void) {}
void otd_set_mode(int mode) { g_set_mode_calls++; if (mode == MODE_STOP) g_stop_calls++; cfg.mode = mode; }
void ui_set_card(const char *t, const char *a, const char *b, int c, unsigned s) { (void)t; (void)a; (void)b; (void)c; (void)s; }
void notice(const char *t) { (void)t; }
void snd_tick(void) {}
unsigned vert_uv(int c) { (void)c; return 40000; }          /* the scale of the default state (vert.c): stat.c multiplies counts with it */
int autodet_state(void) { return g_det_state; }
void autodet_cancel(void) { g_cancel_calls++; }
char *put_uint(char *p, unsigned v) { return p + sprintf(p, "%u", v); }
char *put_fixed(char *p, unsigned long long v, int dec) { (void)dec; return p + sprintf(p, "%llu", v); }
char *put_str(char *p, const char *s) { while (*s) *p++ = *s++; return p; }
char *put_time_ns(char *p, unsigned long long ns) { return p + sprintf(p, "%llu ns", ns); }
unsigned time_step(unsigned cur, int dir) { (void)dir; return cur; }

static void pulse_record(int lo_len, int hi_len)           /* low, one high pulse of hi_len samples, low again */
{
    memset(rec.ch, -50, sizeof rec.ch);
    for (int i = lo_len; i < lo_len + hi_len && i < NSAMP; i++) rec.ch[0][i] = 50;
    rec.valid = 1;
}

static int search(int type, unsigned thr, int *score_ok, unsigned *best)
{
    int hit = 0;
    unsigned sc = 0;
    if (hist_search_start(type, 0, thr, 0, &hit, &sc)) return -1;
    hist_search_step(HIST_N, 0);
    int pos = 0;
    *score_ok = hist_best(&pos, best);
    return hist_hits();
}

int main(int argc, char **argv)
{
    const char *sc = argc > 1 ? argv[1] : "";
    cfg.tb = 26; cfg.mode = MODE_RUN; cfg.autotrig = 1;
    if (!strcmp(sc, "wide_pulse_slow_timebase")) {
        /* 3000 samples at 4 ms = 12 s: 12e9 ns wrapped to 3.4e9 in 32 bit */
        g_period = 4000000;
        pulse_record(500, 3000);
        for (int i = 0; i < 3; i++) { rec_seq++; hist_on_record(); }
        int ok; unsigned best = 0;
        printf("count=%d\n", hist_count());
        printf("wider_hits=%d\n", search(SR_WIDER, 4000000000u, &ok, &best)); printf("best=%u\n", best);
        printf("narrower_hits=%d\n", search(SR_NARROWER, 4000000000u, &ok, &best));
        printf("glitch_hits=%d\n", search(SR_GLITCH, 4000000000u, &ok, &best));
        return 0;
    }
    if (!strcmp(sc, "browse_cancels_detect_and_autoset")) {
        g_period = 400; cfg.tb = 14;
        pulse_record(500, 300);
        for (int i = 0; i < 3; i++) { rec_seq++; hist_on_record(); }
        g_det_state = 1; autoset_running = 1;
        int r = hist_goto(0xFFFF);
        printf("result=%d view=%d cancel_calls=%d autoset=%d\n", r, hist_view(), g_cancel_calls, autoset_running);
        return 0;
    }
    if (!strcmp(sc, "live_pauses_during_detect_and_autoset")) {
        g_period = 400; cfg.tb = 14;
        pulse_record(500, 300);
        hist_live_set(1, SR_LEVEL, 0, 1, 0);                  /* every record matches: the maximum is above +1 */
        g_det_state = 1;
        for (int i = 0; i < 5; i++) { rec_seq++; hist_on_record(); }
        struct live_info li; hist_live_info(&li);
        printf("detect: state=%d hits=%u checked=%u stops=%d\n", li.state, li.hits, li.checked, g_stop_calls);
        g_det_state = 0; autoset_running = 1;
        for (int i = 0; i < 5; i++) { rec_seq++; hist_on_record(); }
        hist_live_info(&li);
        printf("autoset: state=%d hits=%u checked=%u stops=%d\n", li.state, li.hits, li.checked, g_stop_calls);
        autoset_running = 0;
        rec_seq++; hist_on_record();
        hist_live_info(&li);
        printf("free: state=%d hits=%u checked=%u stops=%d\n", li.state, li.hits, li.checked, g_stop_calls);
        return 0;
    }
    if (!strcmp(sc, "period_spread_overflow")) {
        /* PERIOD values of 100 and 300 s (ps), alternating, at the slowest timebase: the spread x 10^6 does not fit in 64 bit */
        struct xraw x;
        memset(&x, 0, sizeof x);
        x.valid = 1u << M_PERIOD;
        meas_set_window(40);
        for (int i = 0; i < 60; i++) { x.v[M_PERIOD] = (i & 1) ? 300000000000000LL : 100000000000000LL; xmeas_update(0, &x, 200000000u); }
        const struct xres *r = xmeas_get(0, M_PERIOD);
        printf("n=%d ok=%d ppm=%u\n", r->n, r->ok, r->ppm);
        return 0;
    }
    fprintf(stderr, "unknown scenario\n");
    return 2;
}

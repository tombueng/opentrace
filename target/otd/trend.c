/* Trend of one measurement: the last 600 values (one per second = 10 minutes) of the chosen channel and measurement, in a RAM ring.
 *
 * Once per interval the stable value (stat.c, as shown on the card and in link command 0x77) is appended; an unusable value
 * (no edge, no signal) is stored as a gap. Changing the selection restarts the ring. 5.4 KB RAM, nothing is written to flash.
 * Drawn by the popup in ui.c; link command 0x7b (link.c) sends it to the PC.
 * Interval: 1000 ms (OTD_TREND_MS shortens it for host tests, minimum 20 ms). */
#include "otd.h"

static long long ring[TREND_N];
static unsigned char okv[TREND_N];
static int head, cnt, chan, meas = M_FREQ;
static unsigned seq, next_ms, last_ms, interval_ms = 1000, gen = 1;
static int cfg_done;
int pop_trend;

static void cfg_env(void)
{
    if (cfg_done) return;
    cfg_done = 1;
    const char *e = os_getenv("OTD_TREND_MS");
    if (e && parse_uint(e) >= 20) interval_ms = parse_uint(e);
    next_ms = os_now_ms();
}

int trend_chan(void) { return chan; }
int trend_meas(void) { return meas; }
int trend_count(void) { return cnt; }
unsigned trend_gen(void) { return gen; }

void trend_clear(void)
{
    head = cnt = 0;
    gen++;
}

int trend_select(int c, int m)
{
    if (c < -1 || c > 2 || m < -1 || m >= NMEAS) return 1;
    if ((c >= 0 && c != chan) || (m >= 0 && m != meas)) {
        if (c >= 0) chan = c;
        if (m >= 0) meas = m;
        trend_clear();
        settings_save();
    }
    return 0;
}

void trend_load_kv(const char *key, unsigned v)
{
    if (str_eq(key, "tchan") && v <= 2) chan = (int)v;
    else if (str_eq(key, "tmeas") && v < NMEAS) meas = (int)v;
}

void trend_poll(void)
{
    cfg_env();
    unsigned now = os_now_ms();
    if ((int)(now - next_ms) < 0) return;
    next_ms += interval_ms;
    if ((int)(now - next_ms) >= 0) next_ms = now + interval_ms;      /* after a pause: no burst of catch-up values */
    long long v = 0;
    unsigned fl = 0;
    int ok = rec.valid && (chan < 2 || math_on) && meas_value_uv(chan, meas, &v, &fl, 0, 0);
    ring[head] = ok ? v : 0;
    okv[head] = (unsigned char)ok;
    head = (head + 1) % TREND_N;
    if (cnt < TREND_N) cnt++;
    seq++;
    last_ms = now;
    gen++;
}

int trend_at(int i, long long *v)
{
    if (i < 0 || i >= cnt) { *v = 0; return 0; }
    int k = (head - cnt + i + 2 * TREND_N) % TREND_N;
    *v = ring[k];
    return okv[k];
}

void trend_info_get(struct trend_info *o)
{
    o->chan = chan; o->meas = meas; o->n = cnt; o->valid_n = 0;
    o->min = o->max = o->mean = 0;
    long long sum = 0, v;
    for (int i = 0; i < cnt; i++) {
        if (!trend_at(i, &v)) continue;
        if (!o->valid_n || v < o->min) o->min = v;
        if (!o->valid_n || v > o->max) o->max = v;
        sum += v;
        o->valid_n++;
    }
    if (o->valid_n) o->mean = sum / o->valid_n;
    o->interval_ms = interval_ms; o->seq = seq; o->last_ms = last_ms;
}

/* value text with its unit: "10.00 kHz", "-1.25 V", "50.0 %", "SINE" */
int trend_fmt(char *buf, int m, long long v)
{
    char *p = buf;
    char t[24];
    const char *u = "";
    if (m == M_FREQ) { u = meas_fmt_freq(t, v < 0 ? 0 : (unsigned long long)v, 4); p = put_str(p, t); }
    else if (m == M_SHAPE) p = put_str(p, v == 1 ? "SINE" : v == 2 ? "SQUARE" : "SIGNAL");
    else if (m == M_DUTY || m == M_OVER) { if (v < 0) { *p++ = '-'; v = -v; } p = put_fixed(p, (unsigned long long)v, 1); u = "%"; }
    else if (m == M_PERIOD || m == M_PWPOS || m == M_PWNEG || m == M_RISE || m == M_FALL) { u = meas_fmt_time(t, v, 4); p = put_str(p, t); }
    else { u = meas_fmt_signed_uv(t, v, meas_step_uv((unsigned long long)(v < 0 ? -v : v), 0)); p = put_str(p, t); }       /* v in uV */
    if (*u) { *p++ = ' '; p = put_str(p, u); }
    *p = 0;
    return (int)(p - buf);
}

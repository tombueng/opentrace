/* Timebase and trigger configuration: C port of tools/tbtrig.py (timebase_image, level_to_dac, configure).
 * Only registers on the positive list (hw_reg_allowed) are touched; the analogue front end is never written. */
#include "otd.h"
#include "profile.h"
#include "insight.h"

#define TB_MIN 9
#define TB_MAX 31
#define DAC_ZERO 19347
#define DAC_PER_COUNT 70
#define LEVEL_AT_ZERO (-5)
#define SENS_DEFAULT 0x39c0          /* default sensitivity for ranges from 20 mV up; autosens_step() widens it */
#define SENS_WIDE 0x5500             /* wide hysteresis: clean edges for large signals (>= ~56 counts); small ones never trigger */

struct cfg cfg;

unsigned long long tb_ps(int idx)
{
    static const unsigned m[3] = {1, 2, 4};
    if (idx < 0) idx = 0;                               /* clamp: no index outside the table, no 10^n overflow */
    if (idx > 40) idx = 40;
    unsigned long long v = 2000ULL * m[idx % 3];
    for (int i = 0; i < idx / 3; i++) v *= 10;
    return v;
}

unsigned sample_period_ns(int idx) { return (unsigned)(tb_ps(idx) / 2000000ULL) * 10u; }

int level_to_dac(int level)
{
    int v = DAC_ZERO + (LEVEL_AT_ZERO - level) * DAC_PER_COUNT;
    return v < 0 ? 0 : v > 0xFFFF ? 0xFFFF : v;
}

#define W16(reg, val) hw_write((reg), (val))
#define PAUSE10() os_sleep_us(10)

/* Register order identical to tbtrig.configure(). */
int cfg_configure(int tb, int slope, int level_valid, int level, int sens_valid, unsigned sens, int autotrig, const struct trigsel *ts)
{
    if (tb < TB_MIN || tb > TB_MAX || (slope != 0 && slope != 1)) return -1;
    if (ts->type != TRIG_EDGE && ts->type != TRIG_PULSE && ts->type != TRIG_OVERTIME) return -1;
    if (ts->type != TRIG_EDGE && (ts->time_ns < PULSE_MIN_NS || ts->time_ns > PULSE_MAX_NS || ts->neg > 1 || ts->neg < 0 || ts->when < 0 || ts->when > 3)) return -1;
    if (!hw_ok()) return -2;
    unsigned long long ps = tb_ps(tb);
    unsigned long long n = ps / 2000000ULL, pre = ps / 984ULL, acq = pre + 16;
    int scan = tb >= 23;
    /* reg 0x01 and reg 0x00 are always formed completely, so a change of trigger type leaves no stale bits
     * (docs/trigger_types.md 2.3 and 10):
     *   edge      reg1 0x0200  reg0 0x8000 | slope<<3
     *   pulse     reg1 0x0204  reg0 0x8000 | 1 | neg<<4 | when<<5
     *   overtime  reg1 0x0202  reg0 0x8000 | 4 | neg<<4      (condition bits 0) */
    static const unsigned when_code[4] = {0x00, 0x20, 0x40, 0x60};
    unsigned reg0 = 0x8000u | (scan ? 0x80u : 0), reg1 = 0x0200u;
    unsigned ticks = 0;
    if (ts->type == TRIG_EDGE) reg0 |= (unsigned)slope << 3;
    else {
        reg0 |= (unsigned)ts->type | ((unsigned)ts->neg << 4);
        if (ts->type == TRIG_PULSE) reg0 |= when_code[ts->when];
        reg1 |= ts->type == TRIG_PULSE ? 0x04u : 0x02u;
        ticks = ts->time_ns / 10u;                             /* 10 ns clock for timebases 9..22 and above */
    }
    unsigned a = autotrig ? 1u : 0u;
    W16(0x01, reg1);
    W16(0x00, reg0);
    if (ts->type != TRIG_EDGE) {                               /* T, T*95/100 (low width), T*105/100 (high width), low word first */
        unsigned lo = (unsigned)((unsigned long long)ticks * 95 / 100), hi = (unsigned)((unsigned long long)ticks * 105 / 100);
        W16(0x04, ticks & 0xFFFF); W16(0x05, ticks >> 16);
        W16(0x08, lo & 0xFFFF); W16(0x09, lo >> 16);
        W16(0x06, hi & 0xFFFF); W16(0x07, hi >> 16);
    }
    W16(0x02, (unsigned)((n - 1) & 0xFFFF)); W16(0x03, (unsigned)((n - 1) >> 16));
    W16(0x13, (unsigned)(acq & 0xFFFF)); W16(0x14, (unsigned)((acq >> 16) & 0xFFFF)); W16(0x15, (unsigned)(acq >> 32));
    W16(0x10, 0); W16(0x11, 0); W16(0x12, 0);
    W16(0x0d, (unsigned)(pre & 0xFFFF)); W16(0x0e, (unsigned)((pre >> 16) & 0xFFFF)); W16(0x0f, (unsigned)(pre >> 32));
    hw_wr(0x2d, 2); hw_wr(0x2d, 0); PAUSE10();                 /* clear FIFO */
    W16(0x01, reg1);
    W16(0x0a, cfg.holdoff & 0xFFFF); W16(0x0b, cfg.holdoff >> 16);   /* hold-off in 10 ns clocks (default 50) */
    W16(0x2e, a);                                              /* auto trigger */
    W16(0x2e, a | 2); W16(0x2e, a);                            /* take over hold-off (pulse on bit 1) */
    if (level_valid) {
        int dac = level_to_dac(level);
        W16(0x18, (unsigned)dac); W16(0x19, 0x30); W16(0x1a, (unsigned)dac); W16(0x1b, 0x30);
    }
    if (sens_valid) { W16(0x22, sens); W16(0x23, 0x30); }
    hw_wr(0x2d, 2); hw_wr(0x2d, 0);
    return 0;
}

int cfg_init(int tb)
{
    cfg.tb = tb; cfg.slope = 0; cfg.level = 0; cfg.sens = SENS_DEFAULT; cfg.autotrig = 1; cfg.mode = MODE_RUN;
    cfg.sleep_after_s = SLEEP_DEFAULT_S;
    cfg.trig_type = TRIG_EDGE; cfg.pulse_neg = 0; cfg.pulse_when = 2; cfg.pulse_time_ns = 1000; cfg.holdoff = HOLDOFF_DEFAULT;
    struct trigsel ts = {cfg.trig_type, cfg.pulse_neg, cfg.pulse_when, cfg.pulse_time_ns};
    return cfg_configure(cfg.tb, cfg.slope, 1, cfg.level, 1, cfg.sens, cfg.autotrig, &ts);
}

static int autosens_on = 1, in_autosens, in_autolevel, no_save;           /* no_save: automatic changes (restore at start, auto sensitivity / level) do not mark settings.cfg dirty */
int cfg_sens_by_user(void) { return !autosens_on; }

/* Hold-off (registers 0x0a / 0x0b, 10 ns clocks, 100 ns .. 10 s, docs/trigger_types.md section 5; experimental, not verified on a real burst signal).
 * Written once, then the "take over" pulse (reg 0x2e bit 1) as in cfg_configure; the FIFO is cleared so no record with the old hold-off is shown. */
int cfg_set_holdoff(unsigned ticks)
{
    if (ticks < HOLDOFF_MIN || ticks > HOLDOFF_MAX) return 1;
    if (!hw_ok()) return 2;
    if (ticks == cfg.holdoff) return 0;
    unsigned a = cfg.autotrig ? 1u : 0u;
    cfg.holdoff = ticks;
    W16(0x0a, ticks & 0xFFFF); W16(0x0b, ticks >> 16);
    W16(0x2e, a); W16(0x2e, a | 2); W16(0x2e, a);
    hw_wr(0x2d, 2); hw_wr(0x2d, 0); PAUSE10();
    acq_restart();
    if (!no_save) settings_save();
    return 0;
}

/* next longer / shorter value of the 1-2-5 series from 100 ns (10 clocks) to 10 s; an off-series value moves to its neighbour first */
unsigned holdoff_step(unsigned ticks, int dir)
{
    unsigned long long dec = 10, best = dir > 0 ? HOLDOFF_MAX : HOLDOFF_MIN;
    static const unsigned m[3] = {1, 2, 5};
    for (int d = 0; d < 10; d++, dec *= 10)
        for (int i = 0; i < 3; i++) {
            unsigned long long v = (dec / 10) * m[i];
            if (v < HOLDOFF_MIN || v > HOLDOFF_MAX) continue;
            if (dir > 0 && v > ticks && v < best) best = v;
            if (dir < 0 && v < ticks && v > best) best = v;
        }
    return (unsigned)best;
}

/* settings.cfg (menu.c): time base, trigger and hold-off of the last session, applied via cfg_apply_payload() / cfg_set_holdoff()
 * (out-of-range values are refused as on the link). The sensitivity is restored only if chosen by hand. The mode is never restored: always starts in RUN. */
void cfg_restore_saved(const struct cfg_saved *sv)
{
    if (!sv->have || !hw_ok()) return;
    unsigned char p[19] = {CFG_KEEP8, CFG_KEEP8, 0xFF, 0x7F, 0xFF, 0xFF, CFG_KEEP8, CFG_KEEP8, 0xFF, 0xFF, 0xFF, 0xFF, CFG_KEEP8, CFG_KEEP8, CFG_KEEP8, 0xFF, 0xFF, 0xFF, 0xFF};
    if (sv->have & 1) p[0] = (unsigned char)sv->tb;
    if (sv->have & 2) p[1] = (unsigned char)sv->slope;
    if (sv->have & 4) { p[2] = (unsigned char)(sv->level & 255); p[3] = (unsigned char)((sv->level >> 8) & 255); }
    if (sv->have & 16) { p[4] = (unsigned char)(sv->sens & 255); p[5] = (unsigned char)(sv->sens >> 8); }
    if (sv->have & 8) p[6] = (unsigned char)sv->autot;
    if (sv->have & 32) p[12] = (unsigned char)sv->type;
    if (sv->have & 64) p[13] = (unsigned char)sv->pneg;
    if (sv->have & 128) p[14] = (unsigned char)sv->pwhen;
    if (sv->have & 256) for (int i = 0; i < 4; i++) p[15 + i] = (unsigned char)(sv->ptime >> (8 * i));
    no_save = 1;
    if (sv->have & 0x1FF) cfg_apply_payload(p, 19);           /* refused as a whole if one value is bad */
    if (sv->have & 512) cfg_set_holdoff(sv->hold);
    no_save = 0;
}

/* 0x70 CONFIG payload: [tb u8][slope u8][level i16][sens u16][auto u8][mode u8][sleep_after_s u32 optional]
 *   then optional (offsets 12..18, each part only when the payload is long enough):
 *   12 trig_type u8 (0 edge, 1 pulse, 4 overtime)   13 pulse_neg u8   14 pulse_when u8 (0 '=', 1 '!=', 2 '>', 3 '<')
 *   15 pulse_time_ns u32 (20 .. 4000000000)
 * "keep" values (0xFF, 0x7FFF, 0xFFFF, 0xFFFFFFFF) leave a field as it is. Payloads of 8 or 12 bytes work as before.
 * From offset 19: math, filter, spectrum and trend settings (link.c, config_tail). */
int cfg_apply_payload(const unsigned char *p, int n)
{
    if (n < 8) return 1;
    int tb = p[0] == CFG_KEEP8 ? cfg.tb : p[0];
    int slope = p[1] == CFG_KEEP8 ? cfg.slope : p[1];
    int lv = (short)(p[2] | (p[3] << 8));
    int level_valid = lv != CFG_KEEP16;
    unsigned sens = (unsigned)(p[4] | (p[5] << 8));
    int sens_valid = sens != CFG_KEEP_SENS;
    if (sens_valid && sens == 0) sens = SENS_DEFAULT;
    int autotrig = p[6] == CFG_KEEP8 ? cfg.autotrig : p[6];
    int mode = p[7] == CFG_KEEP8 ? cfg.mode : p[7];
    unsigned sleep_s = n >= 12 ? (unsigned)(p[8] | (p[9] << 8) | (p[10] << 16) | ((unsigned)p[11] << 24)) : CFG_KEEP32;
    int ttype = n >= 13 && p[12] != CFG_KEEP8 ? p[12] : cfg.trig_type;
    int pneg = n >= 14 && p[13] != CFG_KEEP8 ? p[13] : cfg.pulse_neg;
    int pwhen = n >= 15 && p[14] != CFG_KEEP8 ? p[14] : cfg.pulse_when;
    unsigned ptime = n >= 19 ? (unsigned)(p[15] | (p[16] << 8) | (p[17] << 16) | ((unsigned)p[18] << 24)) : CFG_KEEP32;
    if (ptime == CFG_KEEP32) ptime = cfg.pulse_time_ns;
    if (tb < TB_MIN || tb > TB_MAX || slope > 1 || autotrig > 1 || mode > MODE_SINGLE) return 1;
    if ((ttype != TRIG_EDGE && ttype != TRIG_PULSE && ttype != TRIG_OVERTIME) || pneg > 1 || pwhen > 3) return 1;
    if (ptime < PULSE_MIN_NS || ptime > PULSE_MAX_NS) return 1;
    if (level_valid && (lv < -1000 || lv > 1000)) return 1;
    int level = level_valid ? lv : cfg.level;
    if (!hw_ok()) return 2;
    if (sens_valid && !in_autosens) autosens_on = 0;                   /* sensitivity chosen externally: auto sensitivity off */
    int changed = tb != cfg.tb || slope != cfg.slope || level_valid || sens_valid || autotrig != cfg.autotrig ||
                  ttype != cfg.trig_type || pneg != cfg.pulse_neg || pwhen != cfg.pulse_when || ptime != cfg.pulse_time_ns;
    if (changed) {
        struct trigsel ts = {ttype, pneg, pwhen, ptime};
        if (cfg_configure(tb, slope, level_valid, level, sens_valid, sens_valid ? sens : cfg.sens, autotrig, &ts)) return 1;
        if (tb != cfg.tb) meas_reset();                              /* new timebase resets statistics */
        acq_restart();
    }
    /* a level-only change must neither re-arm a finished single nor drop the display shift: the position knob moves the
     * trigger level with the curve (vert.c trig_follow_position; docs/ui/stable_display.md) */
    int level_only = p[7] == CFG_KEEP8 && tb == cfg.tb && slope == cfg.slope && autotrig == cfg.autotrig && ttype == cfg.trig_type && pneg == cfg.pulse_neg
                     && pwhen == cfg.pulse_when && ptime == cfg.pulse_time_ns && !sens_valid;
    int keep_done = level_only && single_done;
    cfg.tb = tb; cfg.slope = slope; cfg.level = level; cfg.autotrig = autotrig;
    cfg.trig_type = ttype; cfg.pulse_neg = pneg; cfg.pulse_when = pwhen; cfg.pulse_time_ns = ptime;
    if (sens_valid) cfg.sens = sens;
    if (sleep_s != CFG_KEEP32) cfg.sleep_after_s = sleep_s;
    otd_set_mode(mode);
    if (keep_done) single_done = 1;
    if (changed && !in_autosens && !in_autolevel && !no_save) settings_save();
    if (p[7] != CFG_KEEP8 || !level_only) overlay_disp_clear();     /* mode, time base or trigger type changed: the shown record is stale */
    return 0;
}

static unsigned char *w16(unsigned char *o, unsigned v) { *o++ = (unsigned char)v; *o++ = (unsigned char)(v >> 8); return o; }
static unsigned char *w32(unsigned char *o, unsigned v) { o = w16(o, v & 0xFFFF); return w16(o, v >> 16); }

/* 0x71 STATUS reply, little endian:
 *  0 state u8      0 run, 1 stopped, 2 single armed, 3 single done
 *  1 flags u8      bit0 last record signal triggered, bit1 asleep, bit2 simulated hardware, bit3 FPGA present
 *  2 tb u8   3 slope u8   4 level i16   6 sens u16   8 auto u8   9 mode u8 (configured)
 * 10 sleep_after_s u32   14 idle_s u32   18 backlight u8   19 wfm/s u32   23 frames total u32
 * 27 period_ns u32   31 last status reg u16   33 trigger-level DAC code u16
 * 35 per channel (2x): f_mhz u64 (frequency in mHz, 0 = none), pp_counts i16, rms_x100 u16, shape u8  (13 bytes)
 *    these are the stable values of stat.c (median / trimmed mean of the window)
 * 61 per channel (2x): f_ppm u32 (relative spread of the frequency), pp_sd_mv u16, window n u8, flags u8 (bit0 frequency
 *    "+-" shown, bit1 amplitude "+-" shown, bit2 frequency usable), jumps u16 (signal changes detected)  (10 bytes)
 * 81 menu page i8 (-1 closed), popups u8 (bit0 histogram, bit1 spectrum), cards u8, persistence u8, averaging window u8,
 *    autoset running u8, brightness level u8, remote active u8
 * 89 histogram kind per channel (u8 x2: 0 analog, 1 digital, 2 DC, 255 popup closed), 91 spectrum peak in Hz (u32 x2)
 * 99 trig_type u8 (0 edge, 1 pulse, 4 overtime), 100 pulse_neg u8, 101 pulse_when u8, 102 pulse_time_ns u32  (length 106)
 * 106 detect state u8 (0 idle, 1 running, 2 found, 3 nothing, 4 cancelled), 107 detect step u8, 108 detect timebase u8, 109 passive hint on u8  (length 110)
 * 110 history: count u16, 112 capacity u16, 114 shown position u16 (0 = live), 116 stored since start u32, 120 newest rec_seq u32,
 *     124 flags u8 (bit0 storing on, bit1 history shown, bit2 stride > 1), 125 stride u8, 126 search type u8, 127 search state u8 (0 idle, 1 running, 2 done),
 *     128 search hits u16, 130 copy time of one record u32 (us)  (length 134)
 * 134 dead time (microseconds, moving averages): read u32, 138 clear u32, 142 interval between records u32, 146 pre-trigger refill u32,
 *     150 blind time (read + clear + refill) u32, 154 rate x100 u32 (records per second), 158 blind / interval in 1/1000 u16,
 *     160 last read u32, 164 min read u32, 168 max read u32  (length 172)
 * 172 software trigger: mode u8, state u8, nth u8, listed u8, 176 checked u32, 180 hits u32, 184 rate x100 u32  (length 188)
 * 188 settings.cfg writes since start u32
 * 192 cursors: on u8, selected u8 (0 T1, 1 T2, 2 V1, 3 V2), 194 T1 i16, 196 T2 i16 (samples from the trigger point), 198 V1 i16, 200 V2 i16 (counts)
 * 202 measurement of each right-column card, CH1 slots 1..3 then CH2 slots 1..3 (u8 x6, enum M_*)
 * 208 log: running u8, 209 rows u32, 213 size u32 (bytes, with the rows not yet written)  (length 217)
 * 217 mask test: state u8 (0 off, 1 testing, 2 stopped on a fail), 218 pass u32, 222 fail u32, 226 references: used bits u8, 227 shown bits u8  (length 228)
 * 228 mask: max_out u8, 229 violations of the last tested record u16 (saturated)  (length 231)
 * 231 math channel: on u8, operation u8 (MO_*), scale u8 (0 auto, 1..9 = shift -4..+4), shift in use i8, cards show M u8, recognition on M u8  (length 237)
 * 237 filters: CH1 type u8 (0 off, 1 low-pass, 2 high-pass, 3 median), 238 CH1 n u16 (sample periods), 240 CH2 type u8, 241 CH2 n u16  (length 243)
 * 243 spectrum: window u8 (0 rectangular, 1 Hann), source of the peak table u8 (0 CH1, 1 CH2, 2 M), peak table popup u8, trend popup u8, 247 FFT time of the popup in us u32  (length 251)
 * 251 trend: channel u8, measurement u8 (M_*), values in the ring u16, 255 interval ms u32  (length 259)
 * 259 stable values of M: f_mhz u64, pp_counts i16, rms_x100 u16, shape u8 (13 bytes, zero while M is off)  (length 272)
 * 272 vertical, per channel (2x, 12 bytes): range vb u8 (0..10, 2 mV .. 5 V per division at the input), coupling u8 (0 DC, 1 AC, 2 GND), bandwidth limit u8, probe u8
 *     (0 1x, 1 10x, 2 100x), invert u8, channel on u8, position i16 (counts), uV per count u32 (live state: range x probe / 25)  (length 296)
 * 296 front end: live u8 (started with -K, cold start done), armed u8, relay changes in the last 10 minutes u8, seconds until the next relay change is allowed u16  (length 301)
 * 301 horizontal: position i16 (samples the trigger point sits right of the screen centre), zoom u8 (0..5 = x1..x32), window samples u16, first visible sample u16,
 *     hold-off u32 (10 ns clocks)  (length 312)
 * Units of the older fields: pp_sd_mv (offset 61) is the spread of the peak-to-peak value in mV rounded to the nearest mV (the exact value in uV is on 0x77 op 2);
 * pp_counts and rms_x100 are ADC counts and do not depend on the scale. */
int cfg_status_payload(unsigned char *o0)
{
    unsigned char *o = o0;
    int state = cfg.mode == MODE_STOP ? 1 : cfg.mode == MODE_SINGLE ? (single_done ? 3 : 2) : 0;
    if (single_done) state = 3;
    unsigned flags = ((rec.status & 0x40) ? 1 : 0) | (asleep ? 2 : 0) | (hw_ok() ? 8 : 0) | (autolevel_on ? 16 : 0);
#ifdef HOST
    flags |= 4;
#endif
    *o++ = (unsigned char)state; *o++ = (unsigned char)flags;
    *o++ = (unsigned char)cfg.tb; *o++ = (unsigned char)cfg.slope;
    o = w16(o, (unsigned)cfg.level & 0xFFFF); o = w16(o, cfg.sens);
    *o++ = (unsigned char)cfg.autotrig; *o++ = (unsigned char)cfg.mode;
    o = w32(o, cfg.sleep_after_s); o = w32(o, idle_ms / 1000);
    *o++ = (unsigned char)os_backlight_get();
    o = w32(o, wfm_per_s); o = w32(o, (unsigned)frames_total);
    o = w32(o, sample_period_ns(cfg.tb)); o = w16(o, rec.status);
    o = w16(o, (unsigned)level_to_dac(cfg.level));
    for (int c = 0; c < 2; c++) {
        o = w32(o, (unsigned)(last_meas[c].f_mhz & 0xFFFFFFFFu)); o = w32(o, (unsigned)(last_meas[c].f_mhz >> 32));
        o = w16(o, (unsigned)last_meas[c].pp_counts & 0xFFFF); o = w16(o, last_meas[c].rms_x100 & 0xFFFF);
        *o++ = (unsigned char)last_meas[c].shape;
    }
    for (int c = 0; c < 2; c++) {
        const struct mres *r = meas_get(c);
        o = w32(o, r->f_ppm); o = w16(o, (unsigned)uv_to_mv(r->pp_sd_uv) > 65535 ? 65535 : (unsigned)uv_to_mv(r->pp_sd_uv));
        *o++ = (unsigned char)r->n;
        *o++ = (unsigned char)((r->f_unst ? 1 : 0) | (r->pp_unst ? 2 : 0) | (r->f_ok ? 4 : 0));
        o = w16(o, r->jumps);
    }
    *o++ = (unsigned char)menu_page;
    *o++ = (unsigned char)((pop_hist ? 1 : 0) | (pop_spec ? 2 : 0));
    *o++ = (unsigned char)show_cards; *o++ = (unsigned char)persist_k; *o++ = (unsigned char)avg_win;
    *o++ = (unsigned char)autoset_running; *o++ = (unsigned char)bkl_level; *o++ = (unsigned char)remote_active();
    *o++ = (unsigned char)ui_hist_kind(0); *o++ = (unsigned char)ui_hist_kind(1);
    o = w32(o, ui_spec_peak_hz(0)); o = w32(o, ui_spec_peak_hz(1));
    *o++ = (unsigned char)cfg.trig_type; *o++ = (unsigned char)cfg.pulse_neg; *o++ = (unsigned char)cfg.pulse_when;
    o = w32(o, cfg.pulse_time_ns);
    *o++ = (unsigned char)autodet_state(); *o++ = (unsigned char)(autodet_state() == 1 ? autodet_step() : 0);
    *o++ = (unsigned char)autodet_tb(); *o++ = (unsigned char)detect_hint_on;
    o = w16(o, (unsigned)hist_count()); o = w16(o, HIST_N); o = w16(o, (unsigned)hist_view());
    o = w32(o, hist_stored_total()); o = w32(o, hist_newest_seq());
    *o++ = (unsigned char)((hist_store_on() ? 1 : 0) | (hist_view() ? 2 : 0) | (hist_stride() > 1 ? 4 : 0));
    *o++ = (unsigned char)hist_stride(); *o++ = (unsigned char)hist_search_type(); *o++ = (unsigned char)hist_search_state();
    o = w16(o, (unsigned)hist_hits()); o = w32(o, hist_copy_us());
    o = w32(o, dead.read_us); o = w32(o, dead.clear_us); o = w32(o, dead.interval_us); o = w32(o, dead.pre_us); o = w32(o, dead.blind_us);
    o = w32(o, dead.rate_x100); o = w16(o, dead.dead_permille);
    o = w32(o, dead.last_read_us); o = w32(o, dead.read_min_us); o = w32(o, dead.read_max_us);
    struct live_info lv;                                                         /* software trigger (history.c) */
    hist_live_info(&lv);
    *o++ = (unsigned char)lv.mode; *o++ = (unsigned char)lv.state; *o++ = (unsigned char)lv.nth; *o++ = (unsigned char)lv.nlist;
    o = w32(o, lv.checked); o = w32(o, lv.hits); o = w32(o, lv.rate_x100);
    o = w32(o, settings_writes());
    *o++ = (unsigned char)cursor_on(); *o++ = (unsigned char)cursor_sel();
    o = w16(o, (unsigned)cursor_t(0) & 0xFFFF); o = w16(o, (unsigned)cursor_t(1) & 0xFFFF);
    o = w16(o, (unsigned)cursor_v(0) & 0xFFFF); o = w16(o, (unsigned)cursor_v(1) & 0xFFFF);
    for (int i = 0; i < 6; i++) *o++ = meas_sel[i / 3][i % 3];
    struct log_info li;
    log_info_get(&li);
    *o++ = (unsigned char)li.running; o = w32(o, li.rows); o = w32(o, li.size);
    struct mask_info mi;                                                         /* mask test and references (mask.c, ref.c) */
    mask_info_get(&mi);
    *o++ = (unsigned char)(mi.on ? mi.state : 0); o = w32(o, mi.pass); o = w32(o, mi.fail);
    *o++ = (unsigned char)ref_used_bits(); *o++ = (unsigned char)ref_shown_bits();
    *o++ = (unsigned char)mi.max_out; o = w16(o, mi.last_viol > 65535 ? 65535 : mi.last_viol);
    *o++ = (unsigned char)math_on; *o++ = (unsigned char)math_get_op(); *o++ = (unsigned char)math_get_scale(); *o++ = (unsigned char)(signed char)proc_math_shift();
    *o++ = (unsigned char)math_cards; *o++ = (unsigned char)math_detect;
    *o++ = (unsigned char)filter_get_type(0); o = w16(o, (unsigned)filter_get_n(0)); *o++ = (unsigned char)filter_get_type(1); o = w16(o, (unsigned)filter_get_n(1));
    *o++ = (unsigned char)spec_window; *o++ = (unsigned char)spec_src; *o++ = (unsigned char)pop_peaks; *o++ = (unsigned char)pop_trend; o = w32(o, ui_spec_cost_us());
    struct trend_info ti;
    trend_info_get(&ti);
    *o++ = (unsigned char)ti.chan; *o++ = (unsigned char)ti.meas; o = w16(o, (unsigned)ti.n); o = w32(o, ti.interval_ms);
    o = w32(o, (unsigned)(last_meas[2].f_mhz & 0xFFFFFFFFu)); o = w32(o, (unsigned)(last_meas[2].f_mhz >> 32));
    o = w16(o, (unsigned)last_meas[2].pp_counts & 0xFFFF); o = w16(o, last_meas[2].rms_x100 & 0xFFFF);
    *o++ = (unsigned char)last_meas[2].shape;
    for (int c = 0; c < 2; c++) {                                                /* vertical (vert.c) */
        *o++ = (unsigned char)vert_vb(c); *o++ = (unsigned char)vert_couple(c); *o++ = (unsigned char)vert_bw(c); *o++ = (unsigned char)vert_probe(c);
        *o++ = (unsigned char)vert_invert(c); *o++ = (unsigned char)vert_on(c);
        o = w16(o, (unsigned)vert_live_pos(c) & 0xFFFF); o = w32(o, vert_uv_of(c, vert_vb(c), vert_probe(c)));
    }
    struct afe_info ai;
    afe_get(&ai);
    *o++ = (unsigned char)ai.live; *o++ = (unsigned char)ai.armed; *o++ = (unsigned char)(ai.relay_used > 255 ? 255 : ai.relay_used);
    o = w16(o, ai.relay_wait_s > 65535 ? 65535 : ai.relay_wait_s);
    horiz_apply();
    o = w16(o, (unsigned)horiz_pos() & 0xFFFF); *o++ = (unsigned char)horiz_zoom(); o = w16(o, (unsigned)horiz_span()); o = w16(o, (unsigned)horiz_start());
    o = w32(o, cfg.holdoff);
    *o++ = (unsigned char)prof.state; *o++ = (unsigned char)prof.reason; o = w32(o, prof.fp);        /* offset 312: device profile (profile.h): 0 supported, 1 readonly, 2 unknown, 3 unchecked; reason; fingerprint */
    return (int)(o - o0);
}

/* Automatic trigger level: if nothing triggers and auto trigger is on, the level moves to the middle of CH1. A level that triggers is never touched. */
int autolevel_on;                     /* -L option */
static int al_untrig, al_cooldown;

/* The trigger sensitivity DAC is a hysteresis whose right width depends on the signal size in ADC counts.
 * Large signals (>= ~56 counts) need the wide value 0x5500; a small one (14 counts at 500 mV) never crosses it and needs 0x39c0.
 * The amplitude is measured on CH1 (0.5 % trimmed) at most every 1.5 s, with its own hysteresis; off after a CONFIG sets the sensitivity. */
static void autosens_step(void)
{
    static unsigned last_ms;
    unsigned now = os_now_ms();
    if (!autosens_on || !rec.valid || cfg.mode != MODE_RUN || cfg.trig_type != TRIG_EDGE || now - last_ms < 1500) return;
    last_ms = now;
    static unsigned hist[256];
    for (int i = 0; i < 256; i++) hist[i] = 0;
    for (int i = 0; i < NSAMP; i++) hist[rec.ch[0][i] + 128]++;
    unsigned lim = NSAMP / 200, acc = 0;
    int lo = 0, hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { hi = i; break; } }
    int pp = hi - lo;
    if (pp < 8) return;                                  /* no signal: leave as is */
    unsigned want = cfg.sens;
    if (pp >= 36 && cfg.sens != SENS_WIDE) want = SENS_WIDE;
    else if (pp <= 26 && cfg.sens != SENS_DEFAULT) want = SENS_DEFAULT;
    if (want == cfg.sens) return;
    unsigned char p[8] = {CFG_KEEP8, CFG_KEEP8, (unsigned char)(CFG_KEEP16 & 255), (unsigned char)(CFG_KEEP16 >> 8), (unsigned char)(want & 255), (unsigned char)(want >> 8), CFG_KEEP8, CFG_KEEP8};
    in_autosens = 1;
    cfg_apply_payload(p, 8);
    in_autosens = 0;
}

#ifdef HOST
#define AL_HOLD_MS 2000                     /* short hold for simulation tests */
#else
#define AL_HOLD_MS 30000                    /* after a manual level change, auto level waits this long */
#endif
static int al_last = -1000000;              /* level the automatic function set last */
static unsigned al_hold_until;
void autolevel_step(void)
{
    autosens_step();
    if (al_last == -1000000) al_last = cfg.level;
    if (cfg.level != al_last) {             /* moved by knob, menu or remote: the user is in charge */
        al_last = cfg.level;
        al_hold_until = os_now_ms() + AL_HOLD_MS;
        al_untrig = 0;
    }
    if (al_hold_until && (int)(os_now_ms() - al_hold_until) < 0) { al_untrig = 0; return; }
    if (!autolevel_on || !rec.valid || !cfg.autotrig || cfg.mode != MODE_RUN || cfg.trig_type != TRIG_EDGE) { al_untrig = 0; return; }   /* passive for pulse / overtime */
    if (al_cooldown > 0) { al_cooldown--; return; }
    if (rec.status & 0x40) { al_untrig = 0; return; }
    if (++al_untrig < 3) return;
    al_untrig = 0;
    static unsigned hist[256];
    for (int i = 0; i < 256; i++) hist[i] = 0;
    for (int i = 0; i < NSAMP; i++) hist[rec.ch[0][i] + 128]++;
    unsigned lim = NSAMP / 200, acc = 0;
    int lo = 0, hi = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { hi = i; break; } }
    if (hi - lo < 12) return;                           /* flat line: nothing to trigger on */
    int level = (lo + hi) / 2 - 128;
    if (level == cfg.level) return;
    unsigned char p[8] = {CFG_KEEP8, CFG_KEEP8, (unsigned char)(level & 255), (unsigned char)((level >> 8) & 255), 0xFF, 0xFF,
                          CFG_KEEP8, CFG_KEEP8};
    in_autolevel = 1;
    cfg_apply_payload(p, 8);
    in_autolevel = 0;
    al_last = cfg.level;                    /* own change, not manual */
    al_cooldown = 8;
}

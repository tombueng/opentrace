/* Soft-key menu, key handling, settings, autoset and the remote ticker of otd (the logic; ui.c draws it).
 *
 * Keys: the front panel is read in the main loop (main.c: status bit 0x20 -> register 0x0e, never the FIFO) and the raw
 * code goes through panel_key(): keymap (default: code = index in hantek.KEYS, overridable by keys.cfg) -> ui_key().
 * The link command 0x72 UI_KEY [key u16] calls ui_key() with the same index, so tests and remote control run the very
 * same logic as a finger on the panel. Every change of the acquisition goes through cfg_apply_payload(), the routine
 * of the link command CONFIG (0x70). */
#include "otd.h"
#include "busview.h"
#include "pairing.h"

/* key indices = order of tools/hantek.py KEYS */
enum {
    K_FN0 = 0, K_FN7 = 7, K_FN_MLEFT = 8, K_FN_MRIGHT = 9, K_FN_MZERO = 10, K_MENU_SR = 11, K_MEASURE = 12, K_ACQUIRE = 13, K_UTILITY = 14, K_DISPLAY = 16,
    K_CURSOR = 15, K_AUTOSET = 17, K_SINGLE = 18, K_RS = 19, K_MATH = 23, K_HZ_MENU = 36, K_HZ_PSUB = 37, K_HZ_PADD = 38, K_TBSUB = 40, K_TBADD = 41,
    K_TG_MENU = 42, K_PSUB = 43, K_PADD = 44, K_PZERO = 45, K_PHALF = 46, K_FORCE = 47,
    K_VT1_MENU = 24, K_VT1_PSUB = 25, K_VT1_PADD = 26, K_VT1_PZERO = 27, K_VT1_VBSUB = 28, K_VT1_VBADD = 29,
    K_VT2_MENU = 30, K_VT2_PSUB = 31, K_VT2_PADD = 32, K_VT2_PZERO = 33, K_VT2_VBSUB = 34, K_VT2_VBADD = 35
};

static const char *const key_names[NKEYS] = {
    "FN-0", "FN-1", "FN-2", "FN-3", "FN-4", "FN-5", "FN-6", "FN-7", "FN-MLEFT", "FN-MRIGHT", "FN-MZERO",
    "MENU-SR", "MENU-MEASURE", "MENU-ACQUIRE", "MENU-UTILITY", "MENU-CURSOR", "MENU-DISPLAY",
    "CT-AUTOSET", "CT-SINGLESEQ", "CT-RS", "CT-HELP", "CT-DS", "CT-STU", "VT-MATH-MENU",
    "VT-CH1-MENU", "VT-CH1-PSUB", "VT-CH1-PADD", "VT-CH1-PZERO", "VT-CH1-VBSUB", "VT-CH1-VBADD",
    "VT-CH2-MENU", "VT-CH2-PSUB", "VT-CH2-PADD", "VT-CH2-PZERO", "VT-CH2-VBSUB", "VT-CH2-VBADD",
    "HZ-MENU", "HZ-PSUB", "HZ-PADD", "HZ-PZERO", "HZ-TBSUB", "HZ-TBADD",
    "TG-MENU", "TG-PSUB", "TG-PADD", "TG-PZERO", "TG-PHALF", "TG-FORCE", "TG-PROBECHECK"};

const char *key_name(int idx) { return idx >= 0 && idx < NKEYS ? key_names[idx] : "?"; }

#include "insight.h"
#include "integrity.h"
#include "menu_help.inc"
#include "sound_help.inc"
#include "busview_help.inc"
#define MAXENT 32
#define MAXPINS 16
static unsigned short pins[MAXPINS];
static int npins;
static int car_last_pg = PG_HORIZ, car_last_e;
int menu_page = -1, menu_focus = -1;
unsigned menu_focus_ms;
int pop_peaks, spec_src;
int fkey_panel = 1;                                                  /* 1: F0 = MENU ON/OFF, F1..F5 = rows, F6 (MODE) = next column (as printed on the panel); 0: F0..F6 = rows 0..6 */
int pop_hist, pop_spec, show_cards = 1, persist_k = 1, avg_win = 40, bkl_level = BKL_NORMAL;
int autoset_running;
static int last_page = PG_TRIG;
static unsigned menu_t, remote_t, note_t, unk_count, as_t;
static char note[48];
#ifdef HOST
#define MENU_TIMEOUT_MS 10000            /* the simulation tests must not wait a minute */
#else
#define MENU_TIMEOUT_MS 60000            /* a menu stays open while it is in use: the F keys only act on an open menu */
#endif
#define STEP_LEVEL 2

/* small text helpers */
static char *put_tb(char *p, int tb)
{
    unsigned long long ps = tb_ps(tb);
    const char *unit = "ns";
    unsigned long long div = 1000;
    if (ps >= 1000000000000ULL) { unit = "s"; div = 1000000000000ULL; }
    else if (ps >= 1000000000ULL) { unit = "ms"; div = 1000000000ULL; }
    else if (ps >= 1000000ULL) { unit = "µs"; div = 1000000ULL; }
    p = put_uint(p, (unsigned)(ps / div));
    p = put_str(p, " ");
    return put_str(p, unit);
}

char *put_time_ns(char *p, unsigned long long ns)
{
    const char *unit = "ns";
    unsigned long long div = 1;
    int digits = 0;
    if (ns >= 1000000000ULL) { unit = "s"; div = 1000000000ULL; digits = 9; }
    else if (ns >= 1000000ULL) { unit = "ms"; div = 1000000ULL; digits = 6; }
    else if (ns >= 1000ULL) { unit = "us"; div = 1000ULL; digits = 3; }
    p = put_uint(p, (unsigned)(ns / div));
    unsigned long long frac = ns % div;
    if (frac) {
        *p++ = '.';
        unsigned long long d = div / 10;
        for (int i = 0; i < digits && frac; i++, d /= 10) { *p++ = (char)('0' + frac / d); frac %= d; }
    }
    *p++ = ' ';
    return put_str(p, unit);
}

/* 1-2-5 series of the pulse / overtime time from 20 ns to 1 s: next larger (dir > 0) or smaller value */
unsigned time_step(unsigned cur, int dir)
{
    static const unsigned m[3] = {1, 2, 5};
    unsigned up = 1000000000u, down = PULSE_MIN_NS;
    for (unsigned long long dec = 10; dec <= 1000000000ULL; dec *= 10)
        for (int k = 0; k < 3; k++) {
            unsigned long long vv = dec * m[k];                    /* 64 bit: 5 x 10^9 would wrap around to 705 ms */
            if (vv < PULSE_MIN_NS || vv > 1000000000ULL) continue;
            unsigned v = (unsigned)vv;
            if (v > cur && v < up) up = v;
            if (v < cur && v > down) down = v;
        }
    return dir > 0 ? (cur >= 1000000000u ? 1000000000u : up) : down;
}

static char *put_volt(char *p, int counts)
{
    return vert_fmt_level(p, counts);
}

/* notice and remote ticker */
void notice(const char *text)
{
    char *p = note;
    for (const char *s = text; *s && p < note + sizeof note - 1; s++) *p++ = *s;
    *p = 0;
    note_t = os_now_ms();
}

const char *notice_text(void)
{
    if (!note[0]) return "";
    if (autoset_running) return note;
    return os_now_ms() - note_t < 3500 ? note : "";
}

struct tk { char text[48]; unsigned t, rep; };
static struct tk tk[4];

void remote_log(const char *text)
{
    unsigned now = os_now_ms();
    remote_t = now;
    if (tk[0].text[0] && now - tk[0].t < 1000 && str_eq(tk[0].text, text)) { if (tk[0].rep < 9999) tk[0].rep++; tk[0].t = now; return; }   /* 4 digits: the ticker line of 48 bytes must not overflow */
    for (int i = 3; i > 0; i--) tk[i] = tk[i - 1];
    char *p = tk[0].text;
    for (const char *s = text; *s && p < tk[0].text + 40; s++) *p++ = *s;
    *p = 0;
    tk[0].t = now; tk[0].rep = 1;
}

int ticker_lines(int n, char *text, unsigned *age_ms)
{
    unsigned now = os_now_ms();
    int k = 0;
    for (int i = 0; i < 4 && k < n; i++) {
        if (!tk[i].text[0] || now - tk[i].t > 8000) continue;
        char *p = put_str(text + 48 * k, tk[i].text);
        if (tk[i].rep > 1) { p = put_str(p, " x"); p = put_uint(p, tk[i].rep); }
        *p = 0;
        age_ms[k++] = now - tk[i].t;
    }
    return k;
}

int remote_active(void) { return remote_t && os_now_ms() - remote_t < 8000; }

/* configuration through the CONFIG routine */
#define KEEP (-1)
static int do_cfg(int tb, int slope, int level, int sens, int autot, int mode)
{
    unsigned char p[8];
    p[0] = tb < 0 ? CFG_KEEP8 : (unsigned char)tb;
    p[1] = slope < 0 ? CFG_KEEP8 : (unsigned char)slope;
    unsigned lv = level == CFG_KEEP16 ? CFG_KEEP16 : (unsigned)level & 0xFFFF;
    p[2] = (unsigned char)lv; p[3] = (unsigned char)(lv >> 8);
    unsigned sv = sens < 0 ? CFG_KEEP_SENS : (unsigned)sens;
    p[4] = (unsigned char)sv; p[5] = (unsigned char)(sv >> 8);
    p[6] = autot < 0 ? CFG_KEEP8 : (unsigned char)autot;
    p[7] = mode < 0 ? CFG_KEEP8 : (unsigned char)mode;
    return cfg_apply_payload(p, 8);
}

/* trigger type, polarity, condition and time through CONFIG (19 byte payload, everything else kept) */
static int do_trig(int type, int neg, int when, long long time_ns)
{
    unsigned char p[19] = {CFG_KEEP8, CFG_KEEP8, 0xFF, 0x7F, 0xFF, 0xFF, CFG_KEEP8, CFG_KEEP8, 0xFF, 0xFF, 0xFF, 0xFF};
    p[12] = type < 0 ? CFG_KEEP8 : (unsigned char)type;
    p[13] = neg < 0 ? CFG_KEEP8 : (unsigned char)neg;
    p[14] = when < 0 ? CFG_KEEP8 : (unsigned char)when;
    unsigned t = time_ns < 0 ? CFG_KEEP32 : (unsigned)time_ns;
    for (int i = 0; i < 4; i++) p[15 + i] = (unsigned char)(t >> (8 * i));
    return cfg_apply_payload(p, 19);
}

static const char *const type_n[3] = {"Edge", "Pulse", "Overtime"};
static const int type_v[3] = {TRIG_EDGE, TRIG_PULSE, TRIG_OVERTIME};
static const char *const when_n[4] = {"=", "!=", ">", "<"};

static void apply_sleep(unsigned s)
{
    unsigned char p[12] = {CFG_KEEP8, CFG_KEEP8, 0xFF, 0x7F, 0xFF, 0xFF, CFG_KEEP8, CFG_KEEP8};
    for (int i = 0; i < 4; i++) p[8 + i] = (unsigned char)(s >> (8 * i));
    cfg_apply_payload(p, 12);
}

static void act_tb(int dir)
{
    auto_touch();
    int tb = cfg.tb + dir;
    if (tb < 9 || (tb > 22 && dir > 0)) return;                     /* above 22 the FPGA scans: not by keys */
    do_cfg(tb, KEEP, CFG_KEEP16, KEEP, KEEP, KEEP);
}

static int lvl_batch, lvl_pend;
static int level_cur(void) { return lvl_batch ? lvl_pend : cfg.level; }
static void act_level(int level)
{
    auto_touch();
    if (level > 100) level = 100;
    if (level < -100) level = -100;
    if (lvl_batch) { lvl_pend = level; return; }
    do_cfg(KEEP, KEEP, level, KEEP, KEEP, KEEP);
}

/* The trigger level is a voltage: when the trigger channel (CH1) is moved on screen, the level in ADC counts moves with it, so the marker stays on the same point of the curve. */
void trig_follow_position(int c, int dpos)
{
    if ((c & 1) != 0 || dpos == 0) return;
    act_level(cfg.level + dpos);
}

static void act_level_half(void)
{
    struct meas m;
    measure_rec(0, &m);
    act_level(m.mid);
}

/* browse the history: only while stopped (or already browsing); delta in records */
static void act_hist(int delta)
{
    if (!hist_count()) { notice("history: empty"); return; }
    if (!hist_view() && cfg.mode != MODE_STOP && !single_done) { notice("history: press STOP first"); return; }
    hist_step(delta);
}

/* The horizontal position knob: moves the cursor on the cursor page, walks through stored records while a history record is shown or one of the pages History, Search and Software trigger is open, otherwise moves the display window over the record (horiz.c). */
static void hz_knob(int dir)
{
    if (menu_page == PG_CURSOR) cursor_move(dir);
    else if (hist_view() || menu_page == PG_HIST || menu_page == PG_SEARCH || menu_page == PG_SWTRIG) act_hist(dir);
    else horiz_step(dir);
}

/* pin or unpin the shown history record (the newest one while live); FN-MLEFT */
static void act_pin(void)
{
    if (!hist_count()) { notice("history: empty"); return; }
    if (hist_pin_toggle()) { notice("record pinned"); snd_seq(SND_SEQ_PIN); }
    else { notice("record unpinned"); snd_seq(SND_SEQ_UNPIN); }
}

/* FN-MRIGHT: filter of the browse keys */
static void act_filter(void)
{
    char t[40], *p = put_str(t, "history filter: ");
    hist_set_filter((hist_filter() + 1) % HF_N);
    p = put_str(p, hist_filter_name(hist_filter()));
    *p = 0;
    notice(t);
}

static void act_rs(void) { do_cfg(KEEP, KEEP, CFG_KEEP16, KEEP, KEEP, cfg.mode == MODE_RUN ? MODE_STOP : MODE_RUN); }
static void act_single(void) { do_cfg(KEEP, KEEP, CFG_KEEP16, KEEP, KEEP, MODE_SINGLE); }

static const unsigned sens_v[3] = {0x5500, 0x4000, 0x39C0};
static const char *const sens_n[3] = {"High", "Mid", "Low"};
static int sens_idx(void) { for (int i = 0; i < 3; i++) if (cfg.sens == sens_v[i]) return i; return -1; }

static const unsigned sleep_v[5] = {60, 300, 900, 3600, 0};
static const int avg_v[4] = {1, 20, 40, 80};
static const char *const avg_n[4] = {"off", "2 s", "4 s", "8 s"};

/* settings.cfg: "key=value" lines */
static char *put_kv(char *p, const char *k, int v) { p = put_str(p, k); *p++ = '='; p = put_uint(p, (unsigned)v); *p++ = '\n'; return p; }

/* settings.cfg is flash: a change only marks the settings as dirty, the file is written at most every 5 s (OTD_SETTINGS_MS for tests),
 * at once only on quit and when the display goes to sleep, and never when nothing changed since the last write. */
static int settings_dirty;
static unsigned settings_last_ms, settings_nwrite, settings_gap_ms = 5000;
static int settings_timing;

void settings_save(void)
{
    if (!settings_timing) {
        settings_timing = 1;
        const char *e = os_getenv("OTD_SETTINGS_MS");
        if (e && parse_uint(e) >= 10) settings_gap_ms = parse_uint(e);
        settings_last_ms = os_now_ms() - settings_gap_ms;
    }
    settings_dirty = 1;
}

static void settings_write(void)
{
    char b[4096], *p = b;
    /* every block that comes from another module can add up to FIT_BLOCK bytes (busview 30 lines, snapshots 19, tips and guide 7, vert 6, each with 10-digit values: below 700);
     * before each block the room is checked, so the buffer is never overrun; the largest case of the key set is tested (test_otd_golden_bus) */
#define FIT_BLOCK 768
#define FIT() if (p - b > (int)sizeof b - FIT_BLOCK) goto write_out
    p = put_kv(p, "sleep", (int)cfg.sleep_after_s);
    /* tcfg packs the time base and the trigger: bits 0..4 time base - 9, 5 slope, 6 auto, 7..8 type (0 edge, 1 pulse, 2 overtime), 9 pulse polarity, 10..11 pulse condition,
     * 12..22 level + 1000; tpt = pulse / overtime time in ns, thold = hold-off in 10 ns clocks, hz = position + 4096 (bits 0..12) and zoom (bits 13..15) of the display window */
    p = put_kv(p, "tcfg", (cfg.tb - 9) | cfg.slope << 5 | cfg.autotrig << 6 | (cfg.trig_type == TRIG_PULSE ? 1 : cfg.trig_type == TRIG_OVERTIME ? 2 : 0) << 7 |
               cfg.pulse_neg << 9 | cfg.pulse_when << 10 | (cfg.level + 1000) << 12);
    p = put_kv(p, "tpt", (int)cfg.pulse_time_ns); p = put_kv(p, "thold", (int)cfg.holdoff);
    if (cfg_sens_by_user()) p = put_kv(p, "tsens", (int)cfg.sens);
    p = put_kv(p, "hz", (horiz_pos() + 4096) | horiz_zoom() << 13);
    p = put_kv(p, "brightness", bkl_level);
    p = put_kv(p, "persist", persist_k);
    p = put_kv(p, "compare", compare_mode); p = put_kv(p, "toastch", toast_chan);
    p = put_kv(p, "avg", avg_win);
    p = put_kv(p, "cards", show_cards);
    p = put_kv(p, "hint", detect_hint_on);
    p = put_kv(p, "fkeys", fkey_panel);
    p = put_kv(p, "ledlevel", led_level);
    p = put_kv(p, "menurows", menu_rows); p = put_kv(p, "uizoom", ui_zoom); p = put_kv(p, "v0div", v0div); p = put_kv(p, "bussound", snd_bus_on);
    FIT(); p = tips_settings(p);
    p = put_kv(p, "sound", snd_level); p = put_kv(p, "click", snd_click_on); p = put_kv(p, "geiger", snd_geiger); p = put_kv(p, "jingle", snd_jingle); p = put_kv(p, "sound_direct", snd_direct);
    p = put_kv(p, "scheme", ui_scheme_get());
    p = put_kv(p, "rcards", ui_rcards_get());
    if (ui_bg_saved()[0]) { p = put_str(p, "bg="); p = put_str(p, ui_bg_saved()); *p++ = '\n'; }
    p = put_kv(p, "carpg", car_last_pg);
    p = put_kv(p, "care", car_last_e);
    for (int i = 0; i < npins; i++) { char k[8] = {'p', 'i', 'n', (char)('a' + i), 0}; p = put_kv(p, k, pins[i] + 1); }
    FIT(); p = busview_settings(p);
    FIT(); p = vert_settings(p);
    FIT();
    static const char *const mk[6] = {"m10", "m11", "m12", "m20", "m21", "m22"};
    for (int i = 0; i < 6; i++) p = put_kv(p, mk[i], meas_sel[i / 3][i % 3]);
    for (int i = 0; i < 3; i++) p = put_kv(p, i == 0 ? "xc0" : i == 1 ? "xc1" : "xc2", meas_sel[2][i]);
    p = put_kv(p, "pmath", math_on); p = put_kv(p, "pmop", math_get_op()); p = put_kv(p, "pmsc", math_get_scale()); p = put_kv(p, "pmcd", math_cards);
    p = put_kv(p, "pmdt", math_detect);
    p = put_kv(p, "pf1t", filter_get_type(0)); p = put_kv(p, "pf1n", filter_get_n(0)); p = put_kv(p, "pf2t", filter_get_type(1)); p = put_kv(p, "pf2n", filter_get_n(1));
    p = put_kv(p, "pwin", spec_window); p = put_kv(p, "psrc", spec_src);
    p = put_kv(p, "tchan", trend_chan()); p = put_kv(p, "tmeas", trend_meas());
    p = put_kv(p, "log", log_running());
    p = put_kv(p, "refshow", (int)ref_shown_bits());
    struct mask_info mi;
    mask_info_get(&mi);
    p = put_kv(p, "mask", mi.on); p = put_kv(p, "msl", mi.slot); p = put_kv(p, "mch", mi.chan); p = put_kv(p, "mx", mi.x);
    p = put_kv(p, "my", mi.y); p = put_kv(p, "mact", mi.action); p = put_kv(p, "mmin", mi.min_n); p = put_kv(p, "mout", mi.max_out);
write_out:
    settings_last_ms = os_now_ms();
    long fd = os_open(os_ui_path(0), OS_WR_TRUNC, 0644);
    if (fd < 0) return;
    long w = os_write(fd, b, p - b);
    os_close(fd);
    if (w != p - b) return;
    settings_dirty = 0;
    settings_nwrite++;
}

void settings_poll(void)
{
    if (settings_dirty && os_now_ms() - settings_last_ms >= settings_gap_ms) settings_write();
}

void settings_flush(void) { if (settings_dirty) settings_write(); }
unsigned settings_writes(void) { return settings_nwrite; }

static unsigned parse_num(const char **sp)
{
    const char *s = *sp;
    unsigned v = 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        s += 2;
        for (;; s++) {
            int d = *s >= '0' && *s <= '9' ? *s - '0' : *s >= 'a' && *s <= 'f' ? *s - 'a' + 10 : *s >= 'A' && *s <= 'F' ? *s - 'A' + 10 : -1;
            if (d < 0) break;
            v = v * 16 + (unsigned)d;
        }
    } else for (; *s >= '0' && *s <= '9'; s++) v = v * 10 + (unsigned)(*s - '0');
    *sp = s;
    return v;
}

static void load_settings(void)
{
    static char buf[4096];
    struct cfg_saved sv = {0};
    long fd = os_open(os_ui_path(0), OS_RDONLY, 0);
    if (fd < 0) return;
    long n = os_read(fd, buf, sizeof buf - 1);
    os_close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    for (char *l = buf; *l;) {
        char *e = l;
        while (*e && *e != '\n') e++;
        char *eq = l;
        while (eq < e && *eq != '=') eq++;
        if (eq < e) {
            const char *v = eq + 1;
            *eq = 0;
            unsigned x = parse_num(&v);
            if (str_eq(l, "sleep") && !sleep_arg) cfg.sleep_after_s = x;
            else if (str_eq(l, "tcfg") && (x & 31) <= 13 && ((x >> 7) & 3) <= 2 && ((x >> 12) & 0x7FF) <= 2000 && x < (1u << 23)) {      /* tb 9 .. 22 (23 and up scan: not restored) */
                if (!tb_arg) { sv.tb = (int)(x & 31) + 9; sv.have |= 1; }
                sv.slope = (int)((x >> 5) & 1); sv.autot = (int)((x >> 6) & 1);
                sv.type = ((x >> 7) & 3) == 1 ? TRIG_PULSE : ((x >> 7) & 3) == 2 ? TRIG_OVERTIME : TRIG_EDGE;
                sv.pneg = (int)((x >> 9) & 1); sv.pwhen = (int)((x >> 10) & 3); sv.level = (int)((x >> 12) & 0x7FF) - 1000;
                sv.have |= 2 | 4 | 8 | 32 | 64 | 128;
            }
            else if (str_eq(l, "tpt") && x >= PULSE_MIN_NS && x <= PULSE_MAX_NS) { sv.ptime = x; sv.have |= 256; }
            else if (str_eq(l, "tsens") && x >= 0x1000 && x <= 0xFFFE) { sv.sens = x; sv.have |= 16; }
            else if (str_eq(l, "thold") && x >= HOLDOFF_MIN && x <= HOLDOFF_MAX) { sv.hold = x; sv.have |= 512; }
            else if (str_eq(l, "hz")) horiz_load_kv(l, x);
            else if (str_eq(l, "brightness") && x >= 1 && x <= 109) { bkl_level = (int)x; os_backlight(bkl_level); }
            else if (str_eq(l, "persist") && x >= 1 && x <= 3) persist_k = (int)x;
            else if (str_eq(l, "compare") && x <= 2) compare_mode = (int)x;
            else if (str_eq(l, "toastch") && x <= 2) toast_chan = (int)x;
            else if (str_eq(l, "avg") && x >= 1 && x <= STAT_MAX) avg_win = (int)x;
            else if (str_eq(l, "cards")) show_cards = x != 0;
            else if (str_eq(l, "hint")) detect_hint_on = x != 0;
            else if (str_eq(l, "fkeys")) fkey_panel = x != 0;
            else if (str_eq(l, "ledlevel")) led_level = x > 2 ? 2 : (int)x;
            else if (str_eq(l, "menurows") && x >= 3 && x <= 7) menu_rows = (int)x;
            else if (tips_load_kv(l, x)) {}
            else if (str_eq(l, "sound") && x <= 3) snd_level = (int)x;
            else if (str_eq(l, "click")) snd_click_on = x != 0;
            else if (str_eq(l, "geiger") && x <= 2) snd_geiger = (int)x;
            else if (str_eq(l, "v0div") && (x == 4 || x == 8 || x == 12 || x == 16)) v0div = (int)x;
            else if (str_eq(l, "uizoom") && (x == 100 || x == 125 || x == 150)) ui_zoom = (int)x;
            else if (str_eq(l, "bussound")) snd_bus_on = x != 0;
            else if (str_eq(l, "jingle") && x <= 2) snd_jingle = (int)x;
            else if (str_eq(l, "sound_direct")) snd_direct = x != 0;
            else if (str_eq(l, "scheme") && x < (unsigned)ui_scheme_count()) ui_set_scheme((int)x);
            else if (str_eq(l, "rcards") && x <= 3) ui_set_rcards((int)x);
            else if (str_eq(l, "bg")) { char nm[24]; int k = 0; for (const char *c = eq + 1; c < e && k < 23; c++) nm[k++] = *c; nm[k] = 0; ui_bg_set(nm); }
            else if (str_eq(l, "carpg") && (x <= PG_CH2 || x == PG_BUS)) car_last_pg = (int)x;
            else if (str_eq(l, "care") && x < MAXENT) car_last_e = (int)x;
            else if (l[0] == 'p' && l[1] == 'i' && l[2] == 'n' && l[3] >= 'a' && l[3] < 'a' + MAXPINS && !l[4] && x >= 1 && ((x - 1) >> 8 <= PG_CH2 || (x - 1) >> 8 == PG_BUS) && ((x - 1) & 255) < MAXENT && npins < MAXPINS) pins[npins++] = (unsigned short)(x - 1);
            else if (l[0] == 'b' && l[1] == 'v' && busview_load_kv(l, x)) {}
            else if (l[0] == 'v') vert_load_kv(l, x);
            else if (str_eq(l, "log")) log_set_running_saved(x != 0);
            else if (str_eq(l, "pmath")) proc_set_math(x != 0, -1, -1, -1, -1);
            else if (str_eq(l, "pmop") && x < NMO) proc_set_math(-1, (int)x, -1, -1, -1);
            else if (str_eq(l, "pmsc") && x <= 9) proc_set_math(-1, -1, (int)x, -1, -1);
            else if (str_eq(l, "pmcd")) proc_set_math(-1, -1, -1, x != 0, -1);
            else if (str_eq(l, "pmdt")) proc_set_math(-1, -1, -1, -1, x != 0);
            else if (str_eq(l, "pf1t") && x < NFT) proc_set_filter(0, (int)x, -1);
            else if (str_eq(l, "pf1n") && x >= 2 && x <= 256) proc_set_filter(0, -1, (int)x);
            else if (str_eq(l, "pf2t") && x < NFT) proc_set_filter(1, (int)x, -1);
            else if (str_eq(l, "pf2n") && x >= 2 && x <= 256) proc_set_filter(1, -1, (int)x);
            else if (str_eq(l, "pwin")) spec_window = x != 0;
            else if (str_eq(l, "psrc") && x <= 2) spec_src = (int)x;
            else if (str_eq(l, "tchan") || str_eq(l, "tmeas")) trend_load_kv(l, x);
            else if (l[0] == 'x' && l[1] == 'c' && l[2] >= '0' && l[2] <= '2' && !l[3] && x < NMEAS) meas_sel[2][l[2] - '0'] = (unsigned char)x;
            else if (str_eq(l, "refshow")) ref_set_shown_bits(x);
            else if (l[0] == 'm' && l[1] != '1' && l[1] != '2') mask_load_kv(l, x);
            else if (l[0] == 'm' && (l[1] == '1' || l[1] == '2') && l[2] >= '0' && l[2] <= '2' && !l[3] && x < NMEAS) meas_sel[l[1] - '1'][l[2] - '0'] = (unsigned char)x;
        }
        l = *e ? e + 1 : e;
    }
    meas_sel_fix();
    mask_load_done();
    busview_load_done();
    horiz_load_done();
    cfg_restore_saved(&sv);
}

/* ---------- key map ----------
 * Register 0x0e delivers code = (pin address << 1) | level. A plain key gives an even code on press and the odd code (+1) on
 * release; only the press acts. A rotary encoder uses two pins (A, B) and therefore four codes {A0,A1,B0,B1} in a cyclic
 * quadrature sequence; four steps in one direction make one detent. The tables below are the codes of a DSO5072P;
 * /own/ui/keys.cfg overrides them. */
typedef struct { unsigned char code; const char *name; } keydef_t;
static const keydef_t default_keys[] = {
    {2, "CT-AUTOSET"}, {0, "CT-SINGLESEQ"}, {48, "CT-RS"}, {66, "CT-HELP"}, {52, "CT-DS"}, {70, "CT-STU"},
    {16, "MENU-SR"}, {22, "MENU-MEASURE"}, {18, "MENU-ACQUIRE"}, {36, "MENU-UTILITY"}, {20, "MENU-CURSOR"}, {4, "MENU-DISPLAY"},
    {84, "VT-MATH-MENU"}, {50, "VT-CH1-MENU"}, {68, "VT-CH2-MENU"}, {64, "HZ-MENU"}, {96, "TG-MENU"},
    {42, "VT-CH1-PZERO"}, {122, "VT-CH2-PZERO"}, {106, "HZ-PZERO"}, {74, "TG-PZERO"}, {58, "FN-MZERO"},
    {98, "TG-PHALF"}, {102, "TG-FORCE"}, {118, "TG-PROBECHECK"},
    {34, "FN-0"}, {38, "FN-1"}, {54, "FN-2"}, {86, "FN-3"}, {6, "FN-4"}, {80, "FN-5"}, {82, "FN-6"}, {32, "FN-7"},
};
#define NDEFKEYS ((int)(sizeof default_keys / sizeof default_keys[0]))
/* knobs: turning right gives the cycle c[0] -> c[1] -> c[2] -> c[3] -> c[0]; add = right, sub = left */
typedef struct { const char *add, *sub; unsigned char c[4]; } knobdef_t;
static const knobdef_t default_knobs[] = {
    {"VT-CH1-PADD", "VT-CH1-PSUB", {41, 45, 40, 44}}, {"VT-CH2-PADD", "VT-CH2-PSUB", {120, 124, 121, 125}},
    {"VT-CH1-VBADD", "VT-CH1-VBSUB", {92, 89, 93, 88}}, {"VT-CH2-VBADD", "VT-CH2-VBSUB", {12, 9, 13, 8}},
    {"HZ-PADD", "HZ-PSUB", {108, 105, 109, 104}}, {"HZ-TBADD", "HZ-TBSUB", {28, 25, 29, 24}},
    {"TG-PADD", "TG-PSUB", {72, 76, 73, 77}}, {"FN-MRIGHT", "FN-MLEFT", {56, 60, 57, 61}},
};
#define MAXKNOB 12
static signed char keymap[256];                                      /* code -> key index (plain keys, press codes only) */
static signed char relmap[256];                                      /* 1 = release code of a plain key: silently ignored */
static struct { signed char add, sub; unsigned char c[4]; signed char pos, acc, dir, pend, fine; int net; unsigned t; } knob[MAXKNOB];
static signed char knob_of[256], knob_pos[256];                      /* code -> knob / position in its cycle, -1 = none */
static int nknob;

static int name_eq(const char *a, const char *b, int n)
{
    for (int i = 0; i < n; i++) { char c = a[i]; if (c >= 'a' && c <= 'z') c = (char)(c - 32); if (c != b[i]) return 0; }
    return b[n] == 0;
}
static int slen_(const char *s) { int n = 0; while (s[n]) n++; return n; }
static int key_by_name(const char *s, int n)
{
    for (int k = 0; k < NKEYS; k++) if (name_eq(s, key_names[k], n)) return k;
    return -1;
}
static void set_key(unsigned code, int idx)
{
    if (code >= 256 || idx < 0) return;
    keymap[code] = (signed char)idx;
    if (!(code & 1)) relmap[code + 1] = 1;
}
static void add_knob(int add, int sub, const unsigned char *c)
{
    if (nknob >= MAXKNOB || add < 0 || sub < 0) return;
    for (int i = 0; i < 4; i++) { knob_of[c[i]] = (signed char)nknob; knob_pos[c[i]] = (signed char)i; knob[nknob].c[i] = c[i]; }
    knob[nknob].add = (signed char)add; knob[nknob].sub = (signed char)sub; knob[nknob].pos = -1; knob[nknob].acc = 0; knob[nknob].dir = 0; knob[nknob].pend = 0;
    knob[nknob].fine = (signed char)(add == 26 || add == 32 || add == 38 || add == 44);   /* the position knobs and the trigger level; V0 (FN-MRIGHT) is stepped: one event per detent */
    nknob++;
}

/* ---------- knob lab: several ways to turn the same quadrature codes into steps, shown as bars (keys.learn starts with "l") ----------
 * Turn any knob: every variant counts steps independently, the UI draws one bar per variant, so the feel can be compared at the device. */
#define LABV 6
static const char *const lab_names[LABV] = {
    "A  every code = 1 step (4 per detent)", "B  2 codes = 1 step (half detent)", "C  4 codes = 1 step (current)",
    "D  like C, answers at the first code", "E  once per detent (one phase only)", "F  like C, fast turning = bigger steps"};
static int lab_val[LABV], lab_knob_id = -1;
static unsigned lab_t[LABV], lab_last_code_t;
static struct { signed char pos, cold, acc2, acc4, dir, cnt; unsigned detent_t; } lab_st[MAXKNOB];
static int lab_mode;
int lab_active(void) { return lab_mode; }
const char *lab_name(int v) { return v >= 0 && v < LABV ? lab_names[v] : ""; }
int lab_value(int v) { return v >= 0 && v < LABV ? lab_val[v] : 0; }
unsigned lab_age_ms(int v) { return v >= 0 && v < LABV && lab_t[v] ? os_now_ms() - lab_t[v] : 0xFFFFFFFFu; }
int lab_count(void) { return LABV; }
const char *lab_knob_name(void) { return lab_knob_id >= 0 && lab_knob_id < nknob ? key_names[knob[lab_knob_id].add] : ""; }
static void lab_add(int v, int d) { lab_val[v] += d; lab_t[v] = os_now_ms(); }
static void lab_code(unsigned code)
{
    if (code >= 256 || knob_of[code] < 0) return;
    int k = knob_of[code], p = knob_pos[code];
    unsigned now = os_now_ms();
    if (k != lab_knob_id) { lab_knob_id = k; for (int v = 0; v < LABV; v++) lab_val[v] = 0; }
    lab_last_code_t = now;
    typeof(lab_st[0]) *s = &lab_st[k];
    if (s->pos >= 0 && now - knob[k].t > 1000) { s->acc2 = s->acc4 = 0; s->dir = 0; s->cnt = 0; s->cold = 0; }
    int step = 0;
    if (s->pos >= 0) {
        int d = (p - s->pos) & 3;
        if (d == 1) step = 1; else if (d == 3) step = -1; else if (d == 2) { s->acc2 = s->acc4 = 0; s->dir = 0; s->cnt = 0; }
    } else s->cold = 1;
    s->pos = (signed char)p;
    knob[k].t = now;
    if (!step) return;
    lab_add(0, step);
    s->acc2 += (signed char)step;
    if (s->acc2 >= 2 || s->acc2 <= -2) { lab_add(1, step); s->acc2 = 0; }
    int w = s->cold ? 2 : 1;
    s->cold = 0;
    s->acc4 += (signed char)(step * w);
    if (s->acc4 >= 4 || s->acc4 <= -4) {
        lab_add(2, step);
        unsigned dt = now - s->detent_t;
        lab_add(5, step * (dt < 60 ? 8 : dt < 120 ? 4 : dt < 250 ? 2 : 1));
        s->detent_t = now;
        s->acc4 = 0;
    }
    if (s->dir != step) { s->dir = (signed char)step; s->cnt = 0; lab_add(3, step); }
    else if (++s->cnt >= 4) { s->cnt = 0; lab_add(3, step); }
    if (p == 0) lab_add(4, step);
}

static void lab_reset(void) { for (int k = 0; k < MAXKNOB; k++) { lab_st[k].pos = -1; lab_st[k].cold = 0; lab_st[k].acc2 = lab_st[k].acc4 = lab_st[k].dir = lab_st[k].cnt = 0; } }

/* keys.cfg, one entry per line (# comments):
 *   <code> <name or index>               a plain key (press code; the release code +1 is implied)
 *   knob <add key> <sub key> c0 c1 c2 c3 an encoder, c0..c3 = codes seen when turning right
 *   reset                                 clears the built-in table first */
static void load_keys(void)
{
    static char buf[2048];
    for (int i = 0; i < 256; i++) { keymap[i] = -1; relmap[i] = 0; knob_of[i] = -1; knob_pos[i] = -1; }
    nknob = 0;
    for (int i = 0; i < NDEFKEYS; i++) set_key(default_keys[i].code, key_by_name(default_keys[i].name, (int)slen_(default_keys[i].name)));
    for (int i = 0; i < (int)(sizeof default_knobs / sizeof default_knobs[0]); i++)
        add_knob(key_by_name(default_knobs[i].add, (int)slen_(default_knobs[i].add)), key_by_name(default_knobs[i].sub, (int)slen_(default_knobs[i].sub)), default_knobs[i].c);
    long fd = os_open(os_ui_path(1), OS_RDONLY, 0);
    if (fd < 0) return;
    long n = os_read(fd, buf, sizeof buf - 1);
    os_close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    for (char *l = buf; *l;) {
        char *e = l;
        while (*e && *e != '\n') e++;
        char *q = l;
        while (q < e && (*q == ' ' || *q == '\t')) q++;
        if (q < e && *q != '#') {
            if (e - q >= 5 && name_eq(q, "RESET", 5)) {
                for (int i = 0; i < 256; i++) { keymap[i] = -1; relmap[i] = 0; knob_of[i] = -1; knob_pos[i] = -1; }
                nknob = 0;
            } else if (e - q >= 5 && name_eq(q, "KNOB ", 5)) {
                const char *s = q + 5;
                int idx[2] = {-1, -1};
                for (int w = 0; w < 2; w++) {
                    while (s < e && (*s == ' ' || *s == '\t')) s++;
                    const char *t = s;
                    while (t < e && *t != ' ' && *t != '\t' && *t != '\r') t++;
                    idx[w] = key_by_name(s, (int)(t - s));
                    s = t;
                }
                unsigned char c[4];
                int ok = 1;
                for (int i = 0; i < 4; i++) {
                    while (s < e && (*s == ' ' || *s == '\t' || *s == ',')) s++;
                    if (!(*s >= '0' && *s <= '9')) { ok = 0; break; }
                    unsigned v = parse_num(&s);
                    if (v > 255) ok = 0;
                    c[i] = (unsigned char)v;
                }
                if (ok) add_knob(idx[0], idx[1], c);
            } else if (*q >= '0' && *q <= '9') {
                const char *s = q;
                unsigned code = parse_num(&s);
                while (s < e && (*s == ' ' || *s == '\t' || *s == '=' || *s == ':' || *s == ',')) s++;
                int idx = -1;
                if (*s >= '0' && *s <= '9') { unsigned v = parse_num(&s); idx = v < NKEYS ? (int)v : -1; }
                else {
                    const char *t = s;
                    while (t < e && *t != ' ' && *t != '\t' && *t != '\r' && *t != '#') t++;
                    idx = key_by_name(s, (int)(t - s));
                }
                set_key(code, idx);
            }
        }
        l = *e ? e + 1 : e;
    }
}

void menu_init(void)
{
    load_keys();
    lab_reset();
    load_settings();
    meas_set_window(avg_win);
}

/* ---------- soft-key menu navigation ----------
 * The panel has F1..F5 next to the screen (F0 = MENU ON/OFF above them, F6 = MODE below). A page has any number of entries; they are shown in
 * columns of menu_rows entries (the same as the number of keys), the column nearest to the keys first. F1..F5 press the rows of the active column
 * (the column of the cursor), F6 moves to the next column. The multi-purpose knob V0 walks the cursor through all entries; a click presses the entry
 * and, when that changed its value, switches to value mode (turning changes the value, the next click leads back to the walk). A click with the menu
 * closed opens the pinned menu, holding V0 (0.6 s) on an entry opens its pin / unpin choice. */
static void menu_press(int slot);
int menu_rows = 5;
int v0div = 8;                                                      /* settings 'v0div': quadrature codes per step of V0 (4 / 8 / 12 / 16); one detent can give more than 4 codes */
int ui_zoom = 100;                                                  /* settings 'uizoom' 100 / 125 / 150: scales the geometry and picks larger fonts of the F menu and the knob menu */
static void v0div_step(int dir)
{
    int i = v0div / 4 - 1;
    if (i < 0 || i > 3) i = 1;
    i = dir == 0 ? (i + 1) % 4 : dir > 0 ? (i < 3 ? i + 1 : 3) : (i > 0 ? i - 1 : 0);
    v0div = 4 * (i + 1);
}
static void zoom_step(int dir)
{
    static const int z[3] = {100, 125, 150};
    int i = ui_zoom >= 150 ? 2 : ui_zoom >= 125 ? 1 : 0;
    i = dir == 0 ? (i + 1) % 3 : dir > 0 ? (i < 2 ? i + 1 : 2) : (i > 0 ? i - 1 : 0);
    ui_zoom = z[i];
}
int menu_cur = -1, menu_mode;
static int ctx_page, ctx_entry, ctx_ret, ctx_ret_cur, seen_page = -1;
static unsigned v0_t; static int v0_held, v0_code = -1;

static int raw_item(int pg, int e, const char **lb, char *v, int *st)
{
    int sv = menu_page, r;
    if (pg < 0 || pg >= PAGES || pg == PG_PIN || pg == PG_CTX || pg == PG_CAR) return 0;    /* pseudo pages would call themselves (a damaged pin in settings.cfg) */
    menu_page = pg; r = menu_item(e, lb, v, st); menu_page = sv;
    return r;
}
static void press_in(int pg, int e)
{
    int sv = menu_page;
    menu_page = pg; menu_press(e);
    if (menu_page == pg) menu_page = sv;
}
static int is_pinned(int pg, int e) { for (int i = 0; i < npins; i++) if (pins[i] == (pg << 8 | e)) return i; return -1; }
static void toggle_pin(int pg, int e)
{
    int i = is_pinned(pg, e);
    if (i >= 0) { for (; i + 1 < npins; i++) pins[i] = pins[i + 1]; npins--; notice("unpinned"); snd_seq(SND_SEQ_UNPIN); }
    else if (npins < MAXPINS) { pins[npins++] = (unsigned short)(pg << 8 | e); notice("pinned: open it with a click of V0"); snd_seq(SND_SEQ_PIN); }
    else notice("16 pins at most");
    settings_save();
}
int menu_count(void)
{
    int n = 0;
    for (int e = 0; e < MAXENT; e++) { const char *l; char v[MENU_VAL]; int s; if (menu_item(e, &l, v, &s)) n = e + 1; }
    return n;
}
/* rows per column: menu_rows (the keys), more only when the columns would not fit into the picture otherwise (menu_maxcols, ui.c; the extra rows are reached with V0) */
int menu_rows_eff(void)
{
    int n = menu_count(), r = menu_rows < 1 ? 1 : menu_rows, mc = menu_maxcols();
    if (mc < 1) mc = 1;
    while (r < 12 && (n + r - 1) / r > mc) r++;
    return r;
}
/* entries of a page and the room it has (16: the switch key page * 16 + i; the page Bus 32 = MAXENT); a page that is full silently drops a further entry: tests/test_otd_menu_cards.py
 * fails as soon as another page reaches its limit (link 0x6e op 7 reports both) */
int menu_page_fill(int pg, int *cap)
{
    if (pg < 0 || pg >= PAGES || pg == PG_PIN || pg == PG_CTX || pg == PG_CAR) { *cap = 0; return 0; }
    int sv = menu_page; menu_page = pg;
    int n = menu_count();
    menu_page = sv;
    *cap = pg == PG_BUS ? MAXENT : pg == PG_DISP || pg == PG_SYS ? 18 : 16;
    return n;
}
int menu_ncols(void) { int n = menu_count(), r = menu_rows_eff(); return n > r ? (n + r - 1) / r : 1; }
int menu_per(void)
{
    int n = menu_count(), r = menu_rows_eff();
    if (n <= r) return r;
    int nc = (n + r - 1) / r;
    return (n + nc - 1) / nc;
}
static int cur_col(void) { return menu_cur < 0 ? 0 : menu_cur / menu_per(); }
static int has_item(int e) { const char *l; char v[MENU_VAL]; int s; return e >= 0 && e < MAXENT && menu_item(e, &l, v, &s); }
static void page_sync(void)
{
    if (menu_page != seen_page) { seen_page = menu_page; menu_cur = -1; menu_mode = 0; }
}
static void menu_walk(int dir)
{
    int n = menu_count();
    if (n <= 0) return;
    int e = menu_cur < 0 ? (dir > 0 ? -1 : n) : menu_cur;
    for (int k = 0; k < n; k++) {
        e = (e + dir + n) % n;
        if (has_item(e)) { menu_cur = e; return; }
    }
}
static void entry_text(int e, char *t)
{
    const char *l; char v[MENU_VAL]; int s, k = 0;
    if (menu_item(e, &l, v, &s)) { while (v[k] && k < MENU_VAL - 1) { t[k] = v[k]; k++; } }
    t[k] = 0;
}
static int same_text(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }

/* ---------- knob menu: one list of everything ----------
 * All entries of all pages in one list, a header per page (colour and title), the pinned entries first. The focused entry stays in the middle (ui.c draws
 * the carousel), V0 turns through the list: slow = one entry per two detents, quicker = one per detent, fast = from section to section. The
 * position is remembered between two uses. */
#define CAR_MAX 440
static struct { signed char pg, e, sec; } car[CAR_MAX];
static int ncar, car_i, car_pin_n;

static const char *entry_help(int pg, int e)
{
    { const char *h = tips_entry_help(pg, e); if (*h) return h; }
    for (unsigned i = 0; i < sizeof menu_help_tab / sizeof menu_help_tab[0]; i++) if (menu_help_tab[i].pg == pg && menu_help_tab[i].e == e) return menu_help_tab[i].t;
    for (unsigned i = 0; i < sizeof bus_help_tab / sizeof bus_help_tab[0]; i++) if (bus_help_tab[i].pg == pg && bus_help_tab[i].e == e) return bus_help_tab[i].t;
    for (unsigned i = 0; i < sizeof snd_help_tab / sizeof snd_help_tab[0]; i++) if (snd_help_tab[i].pg == pg && snd_help_tab[i].e == e) return snd_help_tab[i].t;
    return "";
}
const char *car_section_help(int pg) { return pg == PG_BUS ? bus_page_help : pg >= 0 && pg < PAGES && page_help[pg] ? page_help[pg] : ""; }

static void car_build(void)
{
    ncar = 0; car_pin_n = npins;
    if (sug_n() > 0 && ncar < CAR_MAX) {
        car[ncar].pg = PAGES + 1; car[ncar].e = -1; car[ncar].sec = CAR_SEC_SUG; ncar++;
        for (int i = 0; i < sug_n() && ncar < CAR_MAX; i++) { const struct sug *g = sug_get(i); car[ncar].pg = g->pg; car[ncar].e = g->e; car[ncar].sec = CAR_SEC_SUG; ncar++; }
    }
    if (npins && ncar < CAR_MAX) { car[ncar].pg = PAGES; car[ncar].e = -1; car[ncar].sec = 0; ncar++; }
    for (int i = 0; i < npins && ncar < CAR_MAX; i++) { car[ncar].pg = (signed char)(pins[i] >> 8); car[ncar].e = (signed char)(pins[i] & 255); car[ncar].sec = 0; ncar++; }
    for (int pi = 0; pi <= PG_CH2 + 2; pi++) {
        int pg = pi > PG_CH2 + 1 ? PG_INTEG : pi > PG_CH2 ? PG_BUS : pi;
        int start = ncar;
        if (ncar < CAR_MAX) { car[ncar].pg = (signed char)pg; car[ncar].e = -1; car[ncar].sec = (signed char)(pg + 1); ncar++; }
        for (int e = 0; e < MAXENT && ncar < CAR_MAX; e++) {
            const char *l; char v[MENU_VAL]; int s;
            if (!raw_item(pg, e, &l, v, &s)) continue;
            car[ncar].pg = (signed char)pg; car[ncar].e = (signed char)e; car[ncar].sec = (signed char)(pg + 1); ncar++;
        }
        if (ncar == start + 1) ncar = start;
    }
}
int car_n(void) { return ncar; }
int car_focus(void) { return car_i; }
int car_info(int k, int *pg, int *e, int *sec, char *label, char *value, int *state, const char **help)
{
    if (k < 0 || k >= ncar) return 0;
    *pg = car[k].pg; *e = car[k].e; *sec = car[k].sec;
    value[0] = 0; *state = 0; *help = "";
    if (car[k].e < 0) {
        const char *t = car[k].pg == PAGES + 1 ? "Suggested" : car[k].pg >= PAGES ? "Pinned" : (const char *)0;
        if (!t) { int sv = menu_page; menu_page = car[k].pg; t = menu_title(); menu_page = sv; }
        int n = 0; while (t[n] && n < MENU_VAL - 1) { label[n] = t[n]; n++; }
        label[n] = 0;
        return 1;
    }
    const char *l = ""; int ok = raw_item(car[k].pg, car[k].e, &l, value, state);
    int n = 0; while (ok && l[n] && n < MENU_VAL - 1) { label[n] = l[n]; n++; }
    label[n] = 0;
    *help = entry_help(car[k].pg, car[k].e);
    if (car[k].sec == CAR_SEC_SUG) {
        static char hb[256];
        char *end = hb + sizeof hb - 1, *q = hb;
        for (const char *w = sug_why(car[k].pg, car[k].e); *w && q < end; ) *q++ = *w++;
        if (**help && q < end) { *q++ = '|'; for (const char *w = *help; *w && q < end; ) *q++ = *w++; }
        *q = 0;
        *help = hb;
    }
    return 2;
}
int car_is_pinned(int pg, int e) { return is_pinned(pg, e) >= 0; }
static int car_find(int pg, int e) { for (int k = 0; k < ncar; k++) if (car[k].e == e && car[k].pg == pg && car[k].sec != 0 && car[k].sec != CAR_SEC_SUG) return k; return -1; }
static int car_is_entry(int k) { return k >= 0 && k < ncar && car[k].e >= 0; }
static void car_open(void)
{
    sug_force();
    car_build();
    int k = car_find(car_last_pg, car_last_e);
    if (sug_n() > 0) { k = 0; while (k < ncar && !car_is_entry(k)) k++; }
    else if (k < 0) { k = 0; while (k < ncar && !car_is_entry(k)) k++; }
    tips_used(TIP_MENU); tips_event(TIP_PINS);
    car_i = k < ncar ? k : 0;
    menu_page = PG_CAR; seen_page = PG_CAR; menu_cur = car_i; menu_mode = 0; menu_focus = -1;
}
static void car_open_at(int pg, int e)
{
    car_open();
    int k = car_find(pg, e);
    if (k >= 0) { car_i = k; menu_cur = k; }
}
static void car_remember(void) { if (car_is_entry(car_i)) { car_last_pg = car[car_i].pg; car_last_e = car[car_i].e; settings_save(); } }
static void car_step(int dir)
{
    for (int k = car_i + dir; k >= 0 && k < ncar; k += dir) if (car_is_entry(k)) { car_i = k; break; }
}
static void car_jump(int dir)
{
    int sec = car[car_i].sec, k = car_i;
    if (dir > 0) { while (k < ncar && car[k].sec == sec) k++; while (k < ncar && !car_is_entry(k)) k++; if (k < ncar) car_i = k; }
    else {
        while (k >= 0 && car[k].sec == sec) k--;
        if (k < 0) return;
        int s2 = car[k].sec;
        while (k >= 0 && car[k].sec == s2) k--;
        k++;
        while (k < ncar && !car_is_entry(k)) k++;
        if (k < ncar) car_i = k;
    }
}
static int car_real(int *pg, int *e) { if (!car_is_entry(car_i)) return 0; *pg = car[car_i].pg; *e = car[car_i].e; return 1; }
/* The section marks at the edge of the carousel (ui.c): runs of equal `sec` in the list. start[i] = first item, sec[i] = its section; returns the count */
int car_marks(int *start, int *sec, int max)
{
    int n = 0;
    for (int k = 0; k < ncar && n < max; k++) if (k == 0 || car[k].sec != car[k - 1].sec) { start[n] = k; sec[n] = car[k].sec; n++; }
    return n;
}
static void car_leap(int dir, int items)
{
    for (int i = 0; i < items; i++) { int before = car_i; car_step(dir); if (car_i == before) break; }
}
/* V0 turning: slow and quick = one entry per step (v0div codes), clearly fast (< 40 ms between two steps) = from section to section, and a half turn (8 steps within
 * 300 ms at v0div 4, longer with a larger v0div) leaps a 24th of the whole list per detent: from the top to the bottom in about one turn. A pause or a change of direction starts again. */
#define CAR_BURST 8
#define CAR_BURST_MS 300u                                                /* at 4 codes per step; scaled with v0div (the same turning speed in codes per second) */
#define CAR_JUMP_MS 40u                                                  /* only a clearly fast turn jumps from section to section */
static void car_turn(int dir)
{
    static unsigned t_last, ring[CAR_BURST]; static int last_dir, rn;
    unsigned now = os_now_ms(), dt = now - t_last;
    t_last = now;
    if (dt > 250 || dir != last_dir) { rn = 0; }
    last_dir = dir;
    ring[rn % CAR_BURST] = now; rn++;
    if (rn >= CAR_BURST && now - ring[rn % CAR_BURST] <= CAR_BURST_MS * (unsigned)(v0div < 4 ? 1 : v0div / 4)) { car_leap(dir, ncar / 24 > 2 ? ncar / 24 : 2); }
    else if (dt < CAR_JUMP_MS) { car_jump(dir); }
    else car_step(dir);
    menu_cur = car_i;
    car_remember();
}

static void open_target(void)
{
    int pg, e;
    if (!guide_target(&pg, &e) || pg < 0 || pg >= PAGES || pg == PG_PIN || pg == PG_CTX || pg == PG_CAR) return;
    menu_page = pg; seen_page = pg; menu_cur = e; menu_mode = 0;
    last_page = pg;
}
/* the F key that presses entry e of page pg right now, for the pointer of a tip ("F2 ->", tips.c): F0 (MENU ON/OFF) while the page is closed, the row key when the entry
 * is in the column the keys act on, else the key that moves to the next column (the one labelled MODE, F6 with five rows). */
void menu_key_for(int pg, int e, char *out)
{
    char *p = out;
    if (menu_page != pg || pg == PG_CAR) { p = put_str(p, "F0"); *p = 0; return; }
    int per = menu_per(), col = e / per, row = e % per;
    if (col == cur_col() && row >= menu_rows) { p = put_str(p, "V0"); *p = 0; return; }
    if (col == cur_col()) { *p++ = 'F'; *p++ = (char)((fkey_panel ? '1' : '0') + row); *p = 0; return; }
    if (fkey_panel) { *p++ = 'F'; *p++ = (char)('0' + (menu_rows > 6 ? 7 : menu_rows + 1)); *p = 0; return; }
    p = put_str(p, "V0"); *p = 0;
}
static void phys_fkey(int k)
{
    menu_t = os_now_ms();
    if (tour_active()) { tour_stop(); if (k == 1) return; }
    if (extras_phys_fkey(k)) return;
    if (k == 0 && menu_page >= 0 && menu_page != PG_CAR) {
        int tp, te;
        if (guide_target(&tp, &te) && tp != menu_page && tp >= 0 && tp < PAGES && tp != PG_PIN && tp != PG_CTX && tp != PG_CAR) { open_target(); return; }
    }
    page_sync();
    if (fkey_panel && k == 0) {
        if (menu_page < 0) { menu_page = last_page; menu_focus = -1; open_target(); } else menu_page = -1;
        return;
    }
    if (menu_page < 0) { if (k == 1 && tour_f1()) return; menu_page = last_page; menu_focus = -1; open_target(); return; }
    if (menu_page == PG_CAR) { notice("knob menu: turn V0 to browse, click to select"); return; }
    int row = fkey_panel ? k - 1 : k;
    if (fkey_panel && k == (menu_rows > 6 ? 7 : menu_rows + 1)) {      /* the key labelled MODE: next column (with 7 rows F7 takes this job; the 7th row is reached with V0) */
        int nc = menu_ncols();
        if (nc > 1) { int c = (cur_col() + 1) % nc; menu_cur = c * menu_per(); if (!has_item(menu_cur)) menu_walk(1); menu_mode = 0; }
        return;
    }
    int per = menu_per();
    if (row < 0 || row >= menu_rows) { notice("this F key has no function in the menu"); return; }
    if (row >= per) return;
    int e = cur_col() * per + row;
    if (!has_item(e)) return;
    menu_cur = e; menu_mode = 0;
    menu_press(e);
}

/* value mode: turning changes the entry under the cursor, right = forward, left = back. Every entry that holds a value has a way back (v0_kind):
 *   VK_STEP  a step function that goes both ways (pairs of minus / plus entries use the matching one, vert_*_step, snd_menu_step, busview_menu_step, zoom, ...)
 *   VK_CYC   a cycle with n states and no side effect: back = n-1 forward steps (a toggle: one)
 *   VK_ACT   an action (clear, store, run, open a page): not turned, "press to run"
 *   VK_RO    a display line: nothing to turn
 *   VK_NO    forward only, because the way round would switch a relay through a state in between (the coupling of a channel): refused with a message */
static const struct { signed char pg, minus, plus; } pairs[] = {
    {PG_HORIZ, 0, 1}, {PG_HORIZ, 4, 5}, {PG_TRIG, 1, 2}, {PG_TRIG, 7, 8}, {PG_PULSE, 3, 4}, {PG_DISP, 3, 4}, {PG_HIST, 1, 2}, {PG_HIST, 3, 4}, {PG_SEARCH, 1, 2}, {PG_SEARCH, 4, 3}, {PG_CURSOR, 2, 3}};
#define CY(k) do { *n = (k); return VK_CYC; } while (0)
static int v0_kind(int pg, int e, int *n)
{
    *n = 0;
    for (unsigned i = 0; i < sizeof pairs / sizeof pairs[0]; i++) if (pairs[i].pg == pg && (e == pairs[i].minus || e == pairs[i].plus)) return VK_STEP;
    switch (pg) {
    case PG_HORIZ: switch (e) { case 6: CY(HZ_NZOOM); case 7: return VK_ACT; default: return VK_RO; }
    case PG_TRIG: switch (e) { case 0: case 3: CY(2); case 4: CY(3); default: return VK_ACT; }
    case PG_PULSE: switch (e) { case 0: CY(3); case 1: CY(2); case 2: CY(4); default: return VK_RO; }
    case PG_ACQ:
        if (e >= SNAP_E0 && e <= SNAP_E0 + 2) return VK_SNAP;
        switch (e) { case 0: CY(2); case 2: CY(3); case 3: CY(4); case CMP_E: CY(3); default: return VK_ACT; }
    case PG_DISP:
        switch (e) {
        case 0: case 1: case 2: case 6: case ANN_E0 + 1: case ANN_E0 + 2: case ANN_E0 + 3: CY(2);
        case 7: CY(4);
        case ANN_E0: CY(ANN_N);
        case UIZOOM_E: case BUSSND_E: case V0SPEED_E: return VK_STEP;
        case 16: case 17: CY(3);
        default: return VK_ACT;
        }
    case PG_SYS:
        switch (e) {
        case 0: case 8: CY(5);
        case 3: CY(2);
        case 7: case SND_E0: case SND_E0 + 1: case SND_E0 + 2: case SND_E1: case SND_E1 + 1: return VK_STEP;
        case 12: CY(ui_scheme_count());
        case 13: CY(ui_bg_count());
        case 16: case 17: return VK_ACT;
        default: return VK_RO;
        }
    case PG_HIST: switch (e) { case 0: case 5: CY(2); default: return VK_ACT; }
    case PG_SEARCH: switch (e) { case 0: CY(NSR); case 6: CY(2); default: return VK_ACT; }
    case PG_SWTRIG: switch (e) { case 0: CY(3); case 6: return VK_STEP; case 5: return VK_ACT; default: return VK_RO; }
    case PG_CURSOR: switch (e) { case 0: CY(2); case 1: CY(4); case 4: CY(3); default: return VK_RO; }
    case PG_MEASURE: if (e == TOASTCH_E) CY(3); return e < 6 ? VK_STEP : VK_ACT;
    case PG_LOG: switch (e) { case 0: CY(2); case 1: return VK_ACT; default: return VK_RO; }
    case PG_REF: switch (e) { case 0: CY(REF_N); case 2: CY(2); case 1: case 3: case 4: return VK_ACT; default: return VK_RO; }
    case PG_MASK: switch (e) { case 0: CY(2); case 1: CY(REF_N); case 2: CY(9); case 3: CY(8); case 4: case 5: CY(3); default: CY(7); }
    case PG_MATH: switch (e) { case 0: case 3: CY(2); case 1: CY(NMO); case 2: CY(10); default: return VK_STEP; }
    case PG_FILTER: switch (e) { case 0: case 2: CY(NFT); case 1: case 3: return VK_STEP; case 4: CY(2); default: return VK_RO; }
    case PG_SPEC: switch (e) { case 0: case 1: case 2: CY(2); case 3: CY(3); default: return VK_RO; }
    case PG_TREND: switch (e) { case 0: CY(2); case 1: CY(3); case 2: CY(NMEAS); case 3: return VK_ACT; default: return VK_RO; }
    case PG_CH1: case PG_CH2: switch (e) { case 0: return VK_NO; case 1: case 3: case 4: CY(2); case 2: CY(3); default: return VK_STEP; }
    case PG_BUS: return busview_step_kind(e);
    case PG_INTEG: switch (e) { case 0: CY(2); case 4: CY(3); case 5: CY(SC_N); case 6: case 7: CY(3); case 1: case 2: return VK_RO; default: return VK_ACT; }
    }
    return VK_RO;
}
static int v0_res;                                                          /* last v0_edit: 0 = done, 1 = refused (message given) */
static void v0_edit(int dir)
{
    int pg = menu_page, e = menu_cur;
    if (pg == PG_CAR) { if (!car_real(&pg, &e)) return; }
    else if (pg == PG_PIN) { if (e < 0 || e >= npins) return; pg = pins[e] >> 8; e = pins[e] & 255; }
    int n, k = v0_kind(pg, e, &n);
    v0_res = 0;
    if (k == VK_ACT) { notice("press to run: click V0"); v0_res = 1; return; }
    if (k == VK_RO) { notice("read only: nothing to turn"); v0_res = 1; return; }
    if (k == VK_NO && dir < 0) { notice("relay: this value steps forward only, turn right"); v0_res = 1; return; }
    if (pg == PG_BUS) { busview_menu_step(e, dir); return; }
    for (unsigned i = 0; i < sizeof pairs / sizeof pairs[0]; i++)
        if (pairs[i].pg == pg && (e == pairs[i].minus || e == pairs[i].plus)) { press_in(pg, dir > 0 ? pairs[i].plus : pairs[i].minus); return; }
    if (pg == PG_CH1 || pg == PG_CH2) {
        if (e == 5) { vert_vb_step(pg - PG_CH1, dir); return; }
        if (e == 6) { vert_pos_step(pg - PG_CH1, dir); return; }
    }
    if (pg == PG_SYS && e == 7) { led_level = dir > 0 ? (led_level < 2 ? led_level + 1 : 2) : (led_level > 0 ? led_level - 1 : 0); settings_save(); return; }
    if (pg == PG_SYS && ((e >= SND_E0 && e < SND_E0 + 3) || e == SND_E1 || e == SND_E1 + 1)) { snd_menu_step(SND_IDX(e), dir); settings_save(); return; }
    if (pg == PG_ACQ && e >= SNAP_E0 && e <= SNAP_E0 + 2) { snap_menu_step(e - SNAP_E0, dir); return; }
    if (pg == PG_DISP && e == UIZOOM_E) { zoom_step(dir); settings_save(); return; }
    if (pg == PG_DISP && e == BUSSND_E) { snd_menu_step(5, dir); settings_save(); return; }
    if (pg == PG_DISP && e == V0SPEED_E) { v0div_step(dir); settings_save(); return; }
    if (pg == PG_SWTRIG && e == 6) { int m = hist_live_min_n(); hist_live_set_min_n(dir > 0 ? (m >= 64 ? 1 : m * 2) : (m <= 1 ? 64 : m / 2)); return; }
    if (pg == PG_MEASURE && e < 6) { meas_sel_step(e / 3, e % 3, dir); return; }
    if (pg == PG_MATH && e >= 4 && e <= 6) { meas_sel_step(2, e - 4, dir); return; }
    if (pg == PG_FILTER && (e == 1 || e == 3)) { if (filter_get_type(e / 2) != FT_MED) { proc_filter_n_step(e / 2, dir > 0 ? 1 : -1); settings_save(); } return; }
    if (k == VK_CYC) {
        int keep = menu_cur, sp = menu_page;
        for (int i = 0; i < (dir > 0 ? 1 : n - 1); i++) press_in(pg, e);
        if (menu_page == sp && menu_cur < 0) menu_cur = keep;
        return;
    }
    if (dir > 0) { press_in(pg, e); return; }
    notice("no way back for this value: turn right"); v0_res = 1;
}

/* link 0x6e op 16 (test access): cmd 0 = entry pg, e: [exists, state, kind, n, label 0 value 0]; cmd 1 = value mode on that entry; cmd 2 = [last result, page, cursor, mode, v0div] */
int menu_probe(int cmd, int pg, int e, unsigned char *out)
{
    unsigned char *o = out;
    if (cmd == 1) { if (pg < 0 || pg >= PAGES || pg == PG_CAR || pg == PG_CTX) return 0; menu_page = pg; seen_page = pg; menu_cur = e; menu_mode = 1; return 0; }
    if (cmd == 2) { *o++ = (unsigned char)v0_res; *o++ = (unsigned char)menu_page; *o++ = (unsigned char)menu_cur; *o++ = (unsigned char)menu_mode; *o++ = (unsigned char)v0div; return (int)(o - out); }
    if (pg < 0 || pg >= PAGES || pg == PG_PIN || pg == PG_CTX || pg == PG_CAR) return 0;
    const char *l = ""; char v[MENU_VAL]; int st = 0, n = 0;
    int ex = raw_item(pg, e, &l, v, &st);
    *o++ = (unsigned char)ex; *o++ = (unsigned char)st; *o++ = (unsigned char)(ex ? v0_kind(pg, e, &n) : 0); *o++ = (unsigned char)n;
    if (ex) { while (*l) *o++ = (unsigned char)*l++; *o++ = 0; for (int i = 0; v[i]; i++) *o++ = (unsigned char)v[i]; *o++ = 0; }
    return (int)(o - out);
}

static void v0_turn(int dir)
{
    menu_t = os_now_ms();
    if (intg_popup_active() && !intg_popup_in_tour()) { intg_popup_step(dir); return; }
    if (tour_v0_turn(dir)) return;
    page_sync();
    if (menu_page < 0 && busview_hook(dir < 0 ? BVK_LEFT : BVK_RIGHT)) return;
    if (menu_page < 0) {
        if (hist_view()) { if (dir < 0) act_pin(); else act_filter(); }
        else notice("click V0 to open your pinned menu");
        return;
    }
    if (menu_page == PG_CAR) { if (menu_mode) v0_edit(dir); else car_turn(dir); return; }
    if (menu_mode && menu_cur >= 0) v0_edit(dir); else menu_walk(dir);
}

static void v0_click(void)
{
    menu_t = os_now_ms();
    if (intg_popup_active() && !intg_popup_in_tour()) { intg_popup_close(); return; }
    if (tour_v0_click()) return;
    page_sync();
    if (help_page() >= 0 || probe_open()) { extras_key(K_FN_MZERO); return; }
    if (menu_page < 0 && busview_hook(BVK_CLICK)) return;
    if (menu_page < 0) {
        if (pop_hist || pop_spec || pop_peaks || pop_trend) { pop_hist = pop_spec = pop_peaks = pop_trend = 0; return; }
        if (busview_active()) car_open_at(PG_BUS, 9);
        else car_open();
        return;
    }
    if (menu_mode) {
        menu_mode = 0;
        if (menu_page == PG_CAR) { int cp, ce; if (car_real(&cp, &ce) && cp == PG_ACQ && ce >= SNAP_E0 && ce <= SNAP_E0 + 1) snap_menu_commit(ce - SNAP_E0); }
        else if (menu_page == PG_ACQ && menu_cur >= SNAP_E0 && menu_cur <= SNAP_E0 + 1) snap_menu_commit(menu_cur - SNAP_E0);
        return;
    }
    if (menu_page == PG_CAR) {
        int pg, e; char before[MENU_VAL], after[MENU_VAL];
        if (!car_real(&pg, &e)) return;
        before[0] = after[0] = 0;
        { const char *l; int s; raw_item(pg, e, &l, before, &s); }
        press_in(pg, e);
        { const char *l; int s; raw_item(pg, e, &l, after, &s); }
        if (menu_page == PG_CAR && !same_text(before, after)) menu_mode = 1;
        return;
    }
    if (menu_cur < 0) { menu_walk(1); return; }
    int pg = menu_page;
    char before[MENU_VAL], after[MENU_VAL];
    entry_text(menu_cur, before);
    menu_press(menu_cur);
    if (menu_page != pg) { page_sync(); return; }
    entry_text(menu_cur, after);
    if (!same_text(before, after)) menu_mode = 1;
}

static void v0_long(void)
{
    if (tour_v0_hold()) return;
    page_sync();
    if (menu_page < 0 && busview_hook(BVK_HOLD)) return;
    if (menu_page == PG_CAR) {
        int cp, ce;
        if (!car_real(&cp, &ce)) return;
        int on_sug = car[car_i].sec == CAR_SEC_SUG;
        toggle_pin(cp, ce);
        car_build();
        if (on_sug) { for (int k = 0; k < ncar; k++) if (car[k].sec == CAR_SEC_SUG && car[k].pg == cp && car[k].e == ce) { car_i = k; break; } }
        else { int k = car_find(cp, ce); if (k >= 0) car_i = k; }
        menu_cur = car_i; menu_t = os_now_ms();
        return;
    }
    if (menu_page < 0 || menu_page == PG_CTX || menu_cur < 0) return;
    int pg = menu_page, e = menu_cur;
    if (pg == PG_PIN) { if (e >= npins) return; pg = pins[e] >> 8; e = pins[e] & 255; }
    ctx_page = pg; ctx_entry = e; ctx_ret = menu_page; ctx_ret_cur = menu_cur;
    menu_page = PG_CTX; seen_page = PG_CTX; menu_cur = 0; menu_mode = 0; menu_t = os_now_ms();
}

/* keys.learn: is the file there (and does it start with "l": knob lab)? Looked at most every 100 ms to avoid an open() per key code. */
static void learn_state(int *learn, int *lab)
{
    static unsigned t_chk; static int c_learn, c_lab, have;
    unsigned now = os_now_ms();
    if (!have || key_legacy || now - t_chk >= 100u) {
        have = 1; t_chk = now; c_learn = c_lab = 0;
        long lf = os_open(os_ui_path(3), 0 /* O_RDONLY */, 0);
        if (lf >= 0) { char c0 = 0; c_learn = 1; if (os_read(lf, &c0, 1) == 1 && (c0 == 'l' || c0 == 'L')) c_lab = 1; os_close(lf); }
    }
    *learn = c_learn; *lab = c_lab;
}

/* a raw key code from register 0x0e. The steps of the fine knobs (position, level) are only summed up here (knob[k].net); panel_flush() applies the net step. */
void panel_key_q(unsigned code)
{
    int idx = code < 256 ? keymap[code] : -1;
    int learn, lab;
    learn_state(&learn, &lab);
    lab_mode = lab;
    if (lab_mode) { lab_code(code); menu_t = os_now_ms(); return; }
    if (pair_modal()) {                                              /* the pairing question (pairing.c) takes every code: a key press answers it, knob turns and releases do nothing */
        pair_key(code < 256 && knob_of[code] < 0 && !(relmap[code] && idx < 0) ? idx : -1, key_src_inj);
        v0_held = 0;
        menu_t = os_now_ms();
        return;
    }
    if (!learn && code < 256) {
        if (knob_of[code] >= 0) {
            int k = knob_of[code], p = knob_pos[code];
            unsigned now = os_now_ms();
            if (knob[k].pos >= 0 && now - knob[k].t > 1000) { knob[k].pos = -1; knob[k].dir = 0; knob[k].acc = 0; knob[k].pend = 0; }
            int step = 0;
            if (knob[k].pos >= 0) {
                int d = (p - knob[k].pos) & 3;
                if (d == 1) step = 1; else if (d == 3) step = -1;
                else if (d == 2) { knob[k].dir = 0; knob[k].acc = 0; }
            }
            knob[k].pos = (signed char)p;
            knob[k].t = now;
            if (!step) return;
            int act = 0;
            if (knob[k].fine) { knob[k].net += step; key_st[KS_STEPS_IN]++; key_st[KS_KNOB_CODES]++; menu_t = os_now_ms(); return; }
            else if (knob[k].add == K_FN_MRIGHT) {
                if (knob[k].dir != step) { knob[k].dir = (signed char)step; knob[k].acc = 0; }
                if (++knob[k].acc >= v0div) { knob[k].acc = 0; act = 1; }
            }
            else if (knob[k].dir != step) {
                if (knob[k].pend == step) { knob[k].dir = (signed char)step; knob[k].acc = 0; knob[k].pend = 0; act = 1; }
                else knob[k].pend = (signed char)step;
            } else { knob[k].pend = 0; if (++knob[k].acc >= 4) { knob[k].acc = 0; act = 1; } }
            if (act) { snd_click(); ui_key(step > 0 ? knob[k].add : knob[k].sub, 0); }
            return;
        }
        if (v0_held && code == (unsigned)v0_code + 1) { v0_held = 0; v0_click(); return; }
        if (relmap[code] && idx < 0) return;
    }
    if (idx < 0 || learn) {
        char b[96], *p = b;
        p = put_str(p, "t="); p = put_uint(p, os_now_ms()); p = put_str(p, " code=0x");
        static const char hex[] = "0123456789abcdef";
        for (int s = 12; s >= 0; s -= 4) if (s <= 4 || (code >> s)) *p++ = hex[(code >> s) & 15];
        p = put_str(p, " ("); p = put_uint(p, code); p = put_str(p, ")\n");
        if (unk_count < 2000) {                                     /* a stuck key register must not fill /tmp (RAM) */
            long fd = os_open(os_ui_path(2), OS_WR_APPEND, 0644);
            if (fd >= 0) { os_write(fd, b, p - b); os_close(fd); }
        }
        if (!learn && unk_count < 0x7FFFFFFF) unk_count++;
        char m[48];
        p = put_str(m, learn ? "learn: key code " : "unknown key code "); p = put_uint(p, code); p = put_str(p, " (logged)"); *p = 0;
        notice(m);
        menu_t = os_now_ms();
        return;
    }
    snd_click();
    if (idx == K_FN_MZERO) { v0_held = 1; v0_t = os_now_ms(); v0_code = (int)code; menu_t = v0_t; return; }
    if (idx >= 0 && idx <= K_FN7) { phys_fkey(idx); return; }
    ui_key(idx, 0);
}

/* the net step of every fine knob that moved: one action per knob, however many codes came (a turn that reverses cancels out) */
void panel_flush(void)
{
    for (int k = 0; k < nknob; k++) {
        int n = knob[k].net;
        if (!n) continue;
        knob[k].net = 0;
        key_st[KS_FLUSHES]++;
        key_st[KS_STEPS_OUT] += (unsigned)(n < 0 ? -n : n);
        snd_click();
        ui_key_n(n > 0 ? knob[k].add : knob[k].sub, n < 0 ? -n : n);
    }
}

void panel_key(unsigned code) { panel_key_q(code); panel_flush(); }

/* menu pages */
const char *menu_title(void)
{
    static const char *const t[PAGES] = {"Horizontal", "Trigger", "Acquire", "Display", "System", "Trigger type", "History", "Search", "SW trigger", "Cursor", "Measure", "Log", "Reference", "Mask", "Math", "Filter", "Spectrum", "Trend", "CH1", "CH2", "Pinned", "Pin", "Menu", "Bus", "Integrity"};
    return menu_page >= 0 && menu_page < PAGES ? t[menu_page] : "";
}

int menu_item(int i, const char **label, char *value, int *state)
{
    *state = 0;
    for (int k = 0; k < MENU_VAL; k++) value[k] = 0;
    char *p = value;
    if (menu_page == PG_PIN) {
        if (!npins) {
            if (i == 0) { *label = "PINNED"; put_str(value, "none yet"); *state = 3; return 1; }
            if (i == 1) { *label = "HOW TO PIN"; put_str(value, "hold V0"); *state = 3; return 1; }
            return 0;
        }
        return i < npins ? raw_item(pins[i] >> 8, pins[i] & 255, label, value, state) : 0;
    }
    if (menu_page == PG_CTX) {
        if (i == 0) {
            const char *tl; char tv[MENU_VAL]; int ts;
            *label = is_pinned(ctx_page, ctx_entry) >= 0 ? "UNPIN" : "PIN";
            if (raw_item(ctx_page, ctx_entry, &tl, tv, &ts)) { int k = 0; while (tl[k] && k < MENU_VAL - 1) { value[k] = tl[k]; k++; } }
            return 1;
        }
        if (i == 1) { *label = "CANCEL"; return 1; }
        return 0;
    }
    if (menu_page == PG_CH1 || menu_page == PG_CH2) return vert_menu_item(menu_page - PG_CH1, i, label, value, state);
    if (menu_page == PG_BUS) return busview_menu_item(i, label, value, state);
    if (menu_page == PG_INTEG) return intg_menu_item(PG_INTEG, i, label, value, state);
    if (menu_page == PG_DISP && (i == 16 || i == 17)) return intg_menu_item(PG_DISP, i, label, value, state);
    if (menu_page == PG_SYS && (i == 16 || i == 17)) return pair_menu_item(i - 16, label, value, state);
    if (i < 0 || i >= 16) return 0;
    switch (menu_page * 16 + i) {
    case PG_HORIZ * 16 + 0: *label = "TIME/DIV -"; put_tb(p, cfg.tb); return 1;
    case PG_HORIZ * 16 + 1: *label = "TIME/DIV +"; put_tb(p, cfg.tb); return 1;
    case PG_HORIZ * 16 + 2: {
        *label = "SAMPLE RATE";
        unsigned rate = 1000000000u / (sample_period_ns(cfg.tb) ? sample_period_ns(cfg.tb) : 1);
        if (rate >= 1000000) { p = put_fixed(p, rate / 100000, 1); put_str(p, " MS/s"); }
        else if (rate >= 1000) { p = put_fixed(p, rate / 100, 1); put_str(p, " kS/s"); }
        else { p = put_uint(p, rate); put_str(p, " S/s"); }
        *state = 3; return 1;
    }
    case PG_HORIZ * 16 + 3: {
        *label = "WINDOW";
        int sp = horiz_span();
        if (sp % 200) { p = put_fixed(p, (unsigned long long)sp * 10 / 200, 1); put_str(p, " div"); }
        else { p = put_uint(p, (unsigned)(sp / 200)); put_str(p, " div"); }
        *state = 3; return 1;
    }
    case PG_HORIZ * 16 + 4: *label = "POSITION -"; horiz_put_pos(p); return 1;
    case PG_HORIZ * 16 + 5: *label = "POSITION +"; horiz_put_pos(p); return 1;
    case PG_HORIZ * 16 + 6: { *label = "ZOOM"; *p++ = 'x'; p = put_uint(p, 1u << horiz_zoom()); *p = 0; *state = horiz_zoom() ? 1 : 2; return 1; }
    case PG_HORIZ * 16 + 7: *label = "CENTER"; put_str(p, horiz_pos() ? "press" : "centred"); *state = horiz_pos() ? 0 : 3; return 1;
    case PG_TRIG * 16 + 0: *label = "EDGE"; put_str(p, cfg.slope ? "Falling" : "Rising"); return 1;
    case PG_TRIG * 16 + 1: *label = "LEVEL -"; put_volt(p, cfg.level); return 1;
    case PG_TRIG * 16 + 2: *label = "LEVEL +"; put_volt(p, cfg.level); return 1;
    case PG_TRIG * 16 + 3: *label = "MODE"; put_str(p, cfg.autotrig ? "Auto" : "Normal"); return 1;
    case PG_TRIG * 16 + 4: { int s = sens_idx(); *label = "SENSITIVITY"; put_str(p, s < 0 ? "Custom" : sens_n[s]); return 1; }
    case PG_TRIG * 16 + 5: *label = "LEVEL 0"; put_str(p, "zero"); return 1;
    case PG_TRIG * 16 + 6: *label = "LEVEL 50 %"; put_str(p, "centre"); return 1;
    case PG_TRIG * 16 + 7: *label = "HOLDOFF -"; put_time_ns(p, (unsigned long long)cfg.holdoff * 10); return 1;
    case PG_TRIG * 16 + 8: *label = "HOLDOFF +"; put_time_ns(p, (unsigned long long)cfg.holdoff * 10); return 1;
    case PG_PULSE * 16 + 0: {
        auto_touch();
        int k = cfg.trig_type == TRIG_PULSE ? 1 : cfg.trig_type == TRIG_OVERTIME ? 2 : 0;
        *label = "TYPE"; put_str(p, type_n[k]); return 1;
    }
    case PG_PULSE * 16 + 1:
        *label = "POLARITY";
        if (cfg.trig_type == TRIG_EDGE) { put_str(p, cfg.slope ? "Falling" : "Rising"); *state = 3; }
        else put_str(p, cfg.pulse_neg ? "Negative" : "Positive");
        return 1;
    case PG_PULSE * 16 + 2:
        *label = "WHEN";
        if (cfg.trig_type == TRIG_PULSE) put_str(p, when_n[cfg.pulse_when & 3]);
        else { put_str(p, cfg.trig_type == TRIG_OVERTIME ? ">" : "-"); *state = 3; }
        return 1;
    case PG_PULSE * 16 + 3: *label = "TIME -"; put_time_ns(p, cfg.pulse_time_ns); if (cfg.trig_type == TRIG_EDGE) *state = 3; return 1;
    case PG_PULSE * 16 + 4: *label = "TIME +"; put_time_ns(p, cfg.pulse_time_ns); if (cfg.trig_type == TRIG_EDGE) *state = 3; return 1;
    case PG_ACQ * 16 + 0: *label = "RUN / STOP"; put_str(p, cfg.mode == MODE_RUN ? "Run" : "Stop"); *state = cfg.mode == MODE_RUN ? 1 : 2; return 1;
    case PG_ACQ * 16 + 1: *label = "SINGLE"; put_str(p, cfg.mode != MODE_SINGLE ? "-" : single_done ? "done" : "armed"); return 1;
    case PG_ACQ * 16 + SNAP_E0: case PG_ACQ * 16 + SNAP_E0 + 1: case PG_ACQ * 16 + SNAP_E0 + 2: return snap_menu_item(i - SNAP_E0, label, value, state);
    case PG_ACQ * 16 + 5: *label = "HISTORY"; p = put_uint(p, (unsigned)hist_count()); put_str(p, " rec"); return 1;
    case PG_ACQ * 16 + 4: *label = "DETECT"; put_str(p, autodet_state() == 1 ? "running" : "press"); *state = autodet_state() == 1 ? 1 : 0; return 1;
    case PG_ACQ * 16 + 2: *label = "PERSISTENCE"; p = put_uint(p, (unsigned)persist_k); put_str(p, persist_k == 1 ? " layer" : " layers"); return 1;
    case PG_ACQ * 16 + 3: {
        *label = "AVERAGING";
        int k = 0;
        for (int j = 0; j < 4; j++) if (avg_v[j] == avg_win) k = j;
        put_str(p, avg_n[k]);
        return 1;
    }
    case PG_DISP * 16 + 0: *label = "CARDS"; put_str(p, show_cards ? "On" : "Off"); *state = show_cards ? 1 : 2; return 1;
    case PG_DISP * 16 + 1: *label = "HISTOGRAM"; put_str(p, pop_hist ? "On" : "Off"); *state = pop_hist ? 1 : 2; return 1;
    case PG_DISP * 16 + 2: *label = "SPECTRUM"; put_str(p, pop_spec ? "On" : "Off"); *state = pop_spec ? 1 : 2; return 1;
    case PG_DISP * 16 + 5: *label = "DETECT"; put_str(p, autodet_state() == 1 ? "running" : "press"); *state = autodet_state() == 1 ? 1 : 0; return 1;
    case PG_DISP * 16 + 6: *label = "AUTO HINT"; put_str(p, detect_hint_on ? "On" : "Off"); *state = detect_hint_on ? 1 : 2; return 1;
    case PG_DISP * 16 + 3: *label = "BRIGHTNESS -"; p = put_uint(p, (unsigned)bkl_level * 100 / 109); put_str(p, " %"); return 1;
    case PG_DISP * 16 + 4: *label = "BRIGHTNESS +"; p = put_uint(p, (unsigned)bkl_level * 100 / 109); put_str(p, " %"); return 1;
    case PG_SYS * 16 + 0:
        *label = "SLEEP";
        if (!cfg.sleep_after_s) put_str(p, "never");
        else if (cfg.sleep_after_s % 60 == 0) { p = put_uint(p, cfg.sleep_after_s / 60); put_str(p, " min"); }
        else { p = put_uint(p, cfg.sleep_after_s); put_str(p, " s"); }
        return 1;
    case PG_SYS * 16 + 1: *label = "VERSION"; put_str(p, "otd " OTD_VERSION); *state = 3; return 1;
    case PG_SYS * 16 + 2: *label = "INFO"; p = put_uint(p, wfm_per_s); put_str(p, " wfm/s"); *state = 3; return 1;
    case PG_SYS * 16 + 3: *label = "F KEYS"; put_str(p, fkey_panel ? "F0 = menu" : "F0..F6 rows"); *state = fkey_panel ? 1 : 0; return 1;
    case PG_SYS * 16 + 4: *label = "KEYS"; p = put_uint(p, unk_count); put_str(p, " unknown"); *state = 3; return 1;
    case PG_SYS * 16 + 5:
        *label = "DEAD TIME";
        if (!dead.n) put_str(p, "-");
        else if (dead.blind_us >= 10000) { p = put_fixed(p, dead.blind_us / 100000, 1); p = put_str(p, " ms"); }
        else { p = put_fixed(p, dead.blind_us / 10, 2); p = put_str(p, " ms"); }
        *state = 3; return 1;
    case PG_SYS * 16 + 6:
        *label = "REC RATE";
        if (!dead.n || !dead.interval_us) put_str(p, "-");
        else { p = put_fixed(p, dead.rate_x100 / 10, 1); put_str(p, " /s"); }
        *state = 3; return 1;
    case PG_SYS * 16 + 7:
        *label = "KEY LEDS";
        put_str(p, led_level == 2 ? "On, pulse tips" : led_level ? "On" : "Off");
        *state = led_level ? 1 : 2; return 1;
    case PG_SYS * 16 + 12: *label = "COLOUR SCHEME"; put_str(p, ui_scheme_name(ui_scheme_get())); *state = ui_scheme_get() ? 1 : 0; return 1;
    case PG_SYS * 16 + 13: *label = "BACKGROUND"; put_str(p, ui_bg_name()); *state = ui_bg_saved()[0] ? 1 : 0; return 1;
    case PG_DISP * 16 + ANN_E0: *label = "ANNOTATE"; put_str(p, annotate_mode == ANN_OFF ? "Off" : annotate_mode == ANN_AUTO ? "Auto" : "Full"); *state = annotate_mode == ANN_OFF ? 2 : 1; return 1;
    case PG_DISP * 16 + ANN_E0 + 1: *label = "TOUR BADGE"; put_str(p, tour_badge_on ? "On" : "Off"); *state = tour_badge_on ? 1 : 2; return 1;
    case PG_DISP * 16 + ANN_E0 + 2: *label = "TIPS"; put_str(p, tips_on ? "On" : "Off"); *state = tips_on ? 1 : 2; return 1;
    case PG_DISP * 16 + ANN_E0 + 3: *label = "SUGGEST"; put_str(p, suggest_on ? "On" : "Off"); *state = suggest_on ? 1 : 2; return 1;
    case PG_DISP * 16 + 7: {
        static const char *const rc[4] = {"CH1 + CH2", "CH1", "CH2", "M"};
        *label = "RIGHT CARDS"; put_str(p, rc[ui_rcards_get() & 3]); return 1;
    }
    case PG_DISP * 16 + BUSSND_E: return snd_menu_item(5, label, value, state);
    case PG_ACQ * 16 + CMP_E: *label = "COMPARE"; put_str(p, compare_mode == 0 ? "Off" : compare_mode == 1 ? "Faint" : "Strong"); *state = compare_mode ? 1 : 2; return 1;
    case PG_MEASURE * 16 + TOASTCH_E: *label = "TOAST CH"; put_str(p, toast_chan == 0 ? "Auto" : toast_chan == 1 ? "CH1" : "CH2"); *state = toast_chan ? 1 : 0; return 1;
    case PG_DISP * 16 + V0SPEED_E: *label = "V0 SPEED"; p = put_uint(p, (unsigned)v0div); put_str(p, v0div <= 4 ? " fast" : v0div <= 8 ? " normal" : v0div <= 12 ? " slow" : " slowest"); *state = v0div != 8 ? 1 : 0; return 1;
    case PG_DISP * 16 + UIZOOM_E: *label = "UI ZOOM"; p = put_uint(p, (unsigned)ui_zoom); put_str(p, " %"); *state = ui_zoom != 100 ? 1 : 0; return 1;
    case PG_SYS * 16 + 8:
        *label = "MENU ROWS"; p = put_uint(p, (unsigned)menu_rows); put_str(p, " = F1.."); *state = 0;
        { char *q = value; while (*q) q++; q = put_str(q, "F"); put_uint(q, (unsigned)menu_rows); }
        return 1;
    case PG_SYS * 16 + SND_E0: case PG_SYS * 16 + SND_E0 + 1: case PG_SYS * 16 + SND_E0 + 2: case PG_SYS * 16 + SND_E1: case PG_SYS * 16 + SND_E1 + 1: return snd_menu_item(SND_IDX(i), label, value, state);
    case PG_HIST * 16 + 0: *label = "BROWSE"; put_str(p, hist_view() ? "On" : "Off"); *state = hist_view() ? 1 : 2; return 1;
    case PG_HIST * 16 + 1: case PG_HIST * 16 + 2: {
        *label = i == 1 ? "OLDER -1" : "NEWER +1";
        if (hist_filter()) { p = put_str(p, hist_filter_name(hist_filter())); *p++ = ' '; }
        if (hist_view()) { p = put_uint(p, (unsigned)hist_view()); *p++ = '/'; p = put_uint(p, (unsigned)hist_count()); }
        else p = put_uint(p, (unsigned)hist_count());
        return 1;
    }
    case PG_HIST * 16 + 3: *label = "BACK 10"; put_str(p, "-10"); return 1;
    case PG_HIST * 16 + 4: *label = "FORWARD 10"; put_str(p, "+10"); return 1;
    case PG_HIST * 16 + 5: *label = "STORE"; put_str(p, !hist_store_on() ? "Off" : hist_stride() > 1 ? "1 in n" : "On"); *state = hist_store_on() ? 1 : 2; return 1;
    case PG_HIST * 16 + 6: *label = "CLEAR"; put_str(p, "press"); return 1;
    case PG_SEARCH * 16 + 0: *label = "TYPE"; put_str(p, hist_srch_name(hist_srch_type())); return 1;
    case PG_SEARCH * 16 + 1: *label = "THRESH -"; hist_srch_thr_text(p); return 1;
    case PG_SEARCH * 16 + 2: *label = "THRESH +"; hist_srch_thr_text(p); return 1;
    case PG_SEARCH * 16 + 3: *label = "NEXT"; p = put_uint(p, (unsigned)hist_hits()); put_str(p, " hits"); return 1;
    case PG_SEARCH * 16 + 4: *label = "PREV"; p = put_uint(p, (unsigned)hist_hits()); put_str(p, " hits"); return 1;
    case PG_SEARCH * 16 + 5: *label = "RUN SEARCH"; put_str(p, hist_search_state() == 1 ? "running" : "press"); *state = hist_search_state() == 1 ? 1 : 0; return 1;
    case PG_SEARCH * 16 + 6: *label = "CHANNEL"; put_str(p, hist_srch_chan() ? "CH2" : "CH1"); return 1;
    case PG_SWTRIG * 16 + 0: {
        struct live_info lv;
        hist_live_info(&lv);
        *label = "LIVE"; put_str(p, lv.mode == 0 ? "off" : lv.mode == 1 ? (lv.state == 2 ? "stopped" : "stop") : "count"); *state = lv.mode ? (lv.state == 2 ? 2 : 1) : 0; return 1;
    }
    case PG_SWTRIG * 16 + 1: *label = hist_srch_name(hist_srch_type()); hist_srch_thr_text(p); *state = 3; return 1;
    case PG_SWTRIG * 16 + 2: { struct live_info lv; hist_live_info(&lv); *label = "CHECKED"; p = put_uint(p, lv.checked); *state = 3; return 1; }
    case PG_SWTRIG * 16 + 3: { struct live_info lv; hist_live_info(&lv); *label = "MATCHES"; p = put_uint(p, lv.hits); p = put_str(p, " ("); p = put_fixed(p, lv.rate_x100, 2); put_str(p, "/s)"); *state = 3; return 1; }
    case PG_SWTRIG * 16 + 4: { struct live_info lv; hist_live_info(&lv); *label = "HIT LIST"; p = put_uint(p, (unsigned)lv.nlist); put_str(p, "/32"); *state = 3; return 1; }
    case PG_SWTRIG * 16 + 5: *label = "CLEAR"; put_str(p, "press"); return 1;
    case PG_CURSOR * 16 + 0: *label = "CURSORS"; put_str(p, cursor_on() ? "On" : "Off"); *state = cursor_on() ? 1 : 2; return 1;
    case PG_CURSOR * 16 + 1: { static const char *const sn[4] = {"T1 time", "T2 time", "V1 level", "V2 level"}; *label = "SELECT"; put_str(p, sn[cursor_sel()]); return 1; }
    case PG_CURSOR * 16 + 2: *label = "MOVE -"; cursor_text(p, cursor_sel()); return 1;
    case PG_CURSOR * 16 + 3: *label = "MOVE +"; cursor_text(p, cursor_sel()); return 1;
    case PG_CURSOR * 16 + 4: { static const char *const st[3] = {"fine", "normal", "coarse"}; *label = "STEP"; put_str(p, st[cursor_step()]); return 1; }
    case PG_CURSOR * 16 + 5: {
        struct cur_vals cv;
        cursor_values(&cv, sample_period_ns(hist_disp_tb()));
        *label = "T2 - T1"; put_time_ns(p, (unsigned long long)cv.dt_ns); *state = 3; return 1;
    }
    case PG_CURSOR * 16 + 6: {
        struct cur_vals cv;
        cursor_values(&cv, 0);
        char t[24];
        const char *u = meas_fmt_uv(t, (unsigned long long)cv.dv_uv, meas_step_uv((unsigned long long)cv.dv_uv, vert_uv(0)));
        *label = "V1 - V2"; p = put_str(p, t); p = put_str(p, " "); put_str(p, u); *state = 3; return 1;
    }
    case PG_MEASURE * 16 + 0: case PG_MEASURE * 16 + 1: case PG_MEASURE * 16 + 2: case PG_MEASURE * 16 + 3: case PG_MEASURE * 16 + 4: case PG_MEASURE * 16 + 5: {
        static const char *const ln[6] = {"CH1 CARD 1", "CH1 CARD 2", "CH1 CARD 3", "CH2 CARD 1", "CH2 CARD 2", "CH2 CARD 3"};
        *label = ln[i]; put_str(p, meas_name(meas_sel[i / 3][i % 3])); return 1;
    }
    case PG_MEASURE * 16 + 6: *label = "DEFAULT"; put_str(p, "FREQ PP SHAPE"); return 1;
    case PG_LOG * 16 + 0: *label = "LOG"; put_str(p, log_running() ? "Running" : "Stopped"); *state = log_running() ? 1 : 2; return 1;
    case PG_LOG * 16 + 1: *label = "CLEAR"; put_str(p, "press"); return 1;
    case PG_LOG * 16 + 2: { struct log_info li; log_info_get(&li); *label = "ROWS"; put_uint(p, li.rows); *state = 3; return 1; }
    case PG_LOG * 16 + 3: {
        struct log_info li;
        log_info_get(&li);
        *label = "SIZE";
        if (li.size >= 10240) { p = put_uint(p, li.size / 1024); put_str(p, " kB"); }
        else { p = put_uint(p, li.size); put_str(p, " B"); }
        *state = 3; return 1;
    }
    case PG_LOG * 16 + 4: { struct log_info li; log_info_get(&li); *label = "FILE WRITES"; put_uint(p, li.flushes); *state = 3; return 1; }
    case PG_REF * 16 + 0: {
        const struct ref_info *r = ref_get(ref_sel());
        *label = "SLOT"; p = put_str(p, "R"); p = put_uint(p, (unsigned)ref_sel() + 1);
        put_str(p, !r->used ? " empty" : r->shown ? " shown" : " hidden");
        return 1;
    }
    case PG_REF * 16 + 1: *label = "STORE"; put_str(p, "shown record"); return 1;
    case PG_REF * 16 + 2: {
        const struct ref_info *r = ref_get(ref_sel());
        *label = "SHOW"; put_str(p, !r->used ? "-" : r->shown ? "On" : "Off"); *state = !r->used ? 3 : r->shown ? 1 : 2;
        return 1;
    }
    case PG_REF * 16 + 3: *label = "CLEAR"; put_str(p, "press"); return 1;
    case PG_REF * 16 + 4: {
        unsigned sb = ref_shown_bits(), ub = ref_used_bits(), n = 0, u = 0;
        for (int k = 0; k < REF_N; k++) { n += (sb >> k) & 1; u += (ub >> k) & 1; }
        *label = "ALL"; p = put_uint(p, n); p = put_str(p, " of "); p = put_uint(p, u); put_str(p, " shown");
        return 1;
    }
    case PG_REF * 16 + 5: {
        const struct ref_info *r = ref_get(ref_sel());
        *label = "TIME BASE";
        if (!r->used) put_str(p, "-");
        else { p = put_tb(p, r->tb); if (r->tb != hist_disp_tb()) put_str(p, " !"); }
        *state = !r->used ? 3 : r->tb != hist_disp_tb() ? 2 : 3;
        return 1;
    }
    case PG_REF * 16 + 6: {
        const struct ref_info *r = ref_get(ref_sel());
        *label = "FILE"; put_str(p, !r->used ? "-" : r->saved ? "saved" : "RAM only"); *state = 3;
        return 1;
    }
    case PG_MASK * 16 + 0: { struct mask_info mi; mask_info_get(&mi); *label = "MASK"; put_str(p, !mi.on ? "Off" : mi.state == 2 ? "Failed" : "Testing"); *state = !mi.on ? 2 : mi.state == 2 ? 2 : 1; return 1; }
    case PG_MASK * 16 + 1: { struct mask_info mi; mask_info_get(&mi); *label = "REFERENCE"; p = put_str(p, "R"); p = put_uint(p, (unsigned)mi.slot + 1); put_str(p, ref_get(mi.slot)->used ? "" : " empty"); return 1; }
    case PG_MASK * 16 + 2: { struct mask_info mi; mask_info_get(&mi); *label = "TOLERANCE V"; p = put_str(p, "±"); p = put_uint(p, (unsigned)mi.x); put_str(p, " cnt"); return 1; }
    case PG_MASK * 16 + 3: { struct mask_info mi; mask_info_get(&mi); *label = "TOLERANCE T"; p = put_str(p, "±"); p = put_uint(p, (unsigned)mi.y); put_str(p, " smp"); return 1; }
    case PG_MASK * 16 + 4: { struct mask_info mi; mask_info_get(&mi); static const char *const an[3] = {"count", "stop", "log"}; *label = "ON FAIL"; put_str(p, an[mi.action]); return 1; }
    case PG_MASK * 16 + 5: { struct mask_info mi; mask_info_get(&mi); *label = "CHANNELS"; put_str(p, mi.chan == 1 ? "CH1" : mi.chan == 2 ? "CH2" : "CH1 + CH2"); return 1; }
    case PG_MASK * 16 + 6: { struct mask_info mi; mask_info_get(&mi); *label = "OUTLIERS"; p = put_uint(p, (unsigned)mi.max_out); put_str(p, " smp"); return 1; }
    case PG_MATH * 16 + 0: *label = "MATH M"; put_str(p, math_on ? "On" : "Off"); *state = math_on ? 1 : 2; return 1;
    case PG_MATH * 16 + 1: *label = "OPERATION"; put_str(p, math_op_name(math_get_op())); return 1;
    case PG_MATH * 16 + 2:
        *label = "SCALE";
        if (!math_get_scale()) {
            p = put_str(p, "Auto ");
            if (math_on) { int sh = proc_math_shift(); if (sh >= 0) { p = put_str(p, "x"); p = put_uint(p, 1u << sh); } else { p = put_str(p, "x1/"); p = put_uint(p, 1u << -sh); } }
            *p = 0;
        } else { int sh = math_get_scale() - 5; if (sh >= 0) { p = put_str(p, "x"); p = put_uint(p, 1u << sh); } else { p = put_str(p, "x1/"); p = put_uint(p, 1u << -sh); } *p = 0; }
        return 1;
    case PG_MATH * 16 + 3: *label = "CARDS"; put_str(p, math_cards ? "CH1 + M" : "CH1 + CH2"); *state = math_cards ? 1 : 0; return 1;
    case PG_MATH * 16 + 4: case PG_MATH * 16 + 5: case PG_MATH * 16 + 6: {
        static const char *const ln[3] = {"M CARD 1", "M CARD 2", "M CARD 3"};
        *label = ln[i - 4]; put_str(p, meas_name(meas_sel[2][i - 4])); return 1;
    }
    case PG_FILTER * 16 + 0: case PG_FILTER * 16 + 2: {
        int c = i / 2;
        *label = c ? "CH2 FILTER" : "CH1 FILTER"; put_str(p, filter_name(filter_get_type(c))); *state = filter_get_type(c) ? 1 : 2; return 1;
    }
    case PG_FILTER * 16 + 1: case PG_FILTER * 16 + 3: {
        int c = i / 2;
        *label = c ? "CH2 CUTOFF" : "CH1 CUTOFF";
        if (filter_get_type(c) == FT_MED) { put_str(p, "-"); *state = 3; return 1; }
        p = put_uint(p, (unsigned)filter_get_n(c)); put_str(p, " smp");
        if (!filter_get_type(c)) *state = 3;
        return 1;
    }
    case PG_FILTER * 16 + 4: *label = "DETECT ON M"; put_str(p, math_detect ? "On" : "Off"); *state = math_detect ? 1 : 2; return 1;
    case PG_FILTER * 16 + 5: *label = "RAW DATA"; put_str(p, "unchanged"); *state = 3; return 1;
    case PG_SPEC * 16 + 0: *label = "SPECTRUM"; put_str(p, pop_spec ? "On" : "Off"); *state = pop_spec ? 1 : 2; return 1;
    case PG_SPEC * 16 + 1: *label = "PEAK TABLE"; put_str(p, pop_peaks ? "On" : "Off"); *state = pop_peaks ? 1 : 2; return 1;
    case PG_SPEC * 16 + 2: *label = "WINDOW"; put_str(p, spec_window ? "Hann" : "Rect"); return 1;
    case PG_SPEC * 16 + 3: *label = "SOURCE"; put_str(p, spec_src == 1 ? "CH2" : spec_src == 2 ? "M" : "CH1"); return 1;
    case PG_SPEC * 16 + 4: *label = "FFT TIME"; if (!ui_spec_cost_us()) put_str(p, "-"); else { p = put_fixed(p, ui_spec_cost_us() / 100, 1); put_str(p, " ms"); } *state = 3; return 1;
    case PG_TREND * 16 + 0: *label = "TREND"; put_str(p, pop_trend ? "On" : "Off"); *state = pop_trend ? 1 : 2; return 1;
    case PG_TREND * 16 + 1: *label = "CHANNEL"; put_str(p, trend_chan() == 1 ? "CH2" : trend_chan() == 2 ? "M" : "CH1"); return 1;
    case PG_TREND * 16 + 2: *label = "MEASURE"; put_str(p, meas_name(trend_meas())); return 1;
    case PG_TREND * 16 + 3: *label = "RESTART"; put_str(p, "press"); return 1;
    case PG_TREND * 16 + 4: *label = "VALUES"; p = put_uint(p, (unsigned)trend_count()); p = put_str(p, " / "); put_uint(p, TREND_N); *state = 3; return 1;
    case PG_TREND * 16 + 5: {
        struct trend_info ti;
        trend_info_get(&ti);
        *label = "MEAN";
        if (ti.valid_n) trend_fmt(p, ti.meas, ti.mean); else put_str(p, "-");
        *state = 3; return 1;
    }
    case PG_SWTRIG * 16 + 6: {
        struct live_info lv;
        hist_live_info(&lv);
        *label = "CHECK"; if (lv.nth > 1) { p = put_str(p, "every "); p = put_uint(p, (unsigned)lv.nth); put_str(p, lv.min_n > 1 ? "" : " auto"); } else put_str(p, "all");
        return 1;
    }
    }
    return 0;
}

static void cycle_sleep(void)
{
    int k = 0;
    for (int j = 0; j < 5; j++) if (sleep_v[j] == cfg.sleep_after_s) k = j + 1;
    apply_sleep(sleep_v[k % 5]);
}

static void menu_press(int slot)
{
    menu_focus = slot; menu_focus_ms = os_now_ms();
    guide_target_pressed(menu_page, slot);
    if (menu_page == PG_PIN) {
        if (slot >= 0 && slot < npins) { press_in(pins[slot] >> 8, pins[slot] & 255); menu_focus = slot; }
        return;
    }
    if (menu_page == PG_CTX) {
        if (slot == 0) toggle_pin(ctx_page, ctx_entry);
        menu_page = ctx_ret; menu_cur = ctx_ret_cur; menu_mode = 0; seen_page = menu_page;
        if (menu_cur >= menu_count()) menu_cur = menu_count() - 1;
        return;
    }
    int save = 0;
    if (menu_page == PG_CH1 || menu_page == PG_CH2) { vert_menu_press(menu_page - PG_CH1, slot); return; }
    if (menu_page == PG_BUS) { busview_menu_press(slot); return; }
    if (menu_page == PG_INTEG || (menu_page == PG_DISP && (slot == 16 || slot == 17))) { if (intg_menu_press(menu_page, slot)) menu_page = -1; return; }
    if (menu_page == PG_SYS && (slot == 16 || slot == 17)) { pair_menu_press(slot - 16); return; }
    if (slot < 0 || slot >= 16) return;
    switch (menu_page * 16 + slot) {
    case PG_HORIZ * 16 + 0: act_tb(-1); break;
    case PG_HORIZ * 16 + 1: act_tb(1); break;
    case PG_HORIZ * 16 + 4: horiz_step(-1); break;
    case PG_HORIZ * 16 + 5: horiz_step(1); break;
    case PG_HORIZ * 16 + 6: horiz_zoom_step(horiz_zoom() == HZ_NZOOM - 1 ? -(HZ_NZOOM - 1) : 1); break;
    case PG_HORIZ * 16 + 7: horiz_reset(); break;
    case PG_TRIG * 16 + 0: auto_touch(); do_cfg(KEEP, !cfg.slope, CFG_KEEP16, KEEP, KEEP, KEEP); break;
    case PG_TRIG * 16 + 1: act_level(cfg.level - STEP_LEVEL); break;
    case PG_TRIG * 16 + 2: act_level(cfg.level + STEP_LEVEL); break;
    case PG_TRIG * 16 + 3: auto_touch(); do_cfg(KEEP, KEEP, CFG_KEEP16, KEEP, !cfg.autotrig, KEEP); break;
    case PG_TRIG * 16 + 4: { auto_touch(); int s = sens_idx(); do_cfg(KEEP, KEEP, CFG_KEEP16, (int)sens_v[(s + 1) % 3], KEEP, KEEP); break; }
    case PG_TRIG * 16 + 5: act_level(0); break;
    case PG_TRIG * 16 + 6: act_level_half(); break;
    case PG_TRIG * 16 + 7: auto_touch(); cfg_set_holdoff(holdoff_step(cfg.holdoff, -1)); break;
    case PG_TRIG * 16 + 8: auto_touch(); cfg_set_holdoff(holdoff_step(cfg.holdoff, 1)); break;
    case PG_PULSE * 16 + 0: {
        int k = cfg.trig_type == TRIG_PULSE ? 1 : cfg.trig_type == TRIG_OVERTIME ? 2 : 0;
        do_trig(type_v[(k + 1) % 3], KEEP, KEEP, KEEP);
        break;
    }
    case PG_PULSE * 16 + 1:
        auto_touch();
        if (cfg.trig_type == TRIG_EDGE) do_cfg(KEEP, !cfg.slope, CFG_KEEP16, KEEP, KEEP, KEEP);
        else do_trig(KEEP, !cfg.pulse_neg, KEEP, KEEP);
        break;
    case PG_PULSE * 16 + 2: if (cfg.trig_type == TRIG_PULSE) { auto_touch(); do_trig(KEEP, KEEP, (cfg.pulse_when + 1) & 3, KEEP); } break;
    case PG_PULSE * 16 + 3: auto_touch(); do_trig(KEEP, KEEP, KEEP, time_step(cfg.pulse_time_ns, -1)); break;
    case PG_PULSE * 16 + 4: auto_touch(); do_trig(KEEP, KEEP, KEEP, time_step(cfg.pulse_time_ns, 1)); break;
    case PG_ACQ * 16 + 0: act_rs(); break;
    case PG_ACQ * 16 + 1: act_single(); break;
    case PG_ACQ * 16 + 2: persist_k = persist_k % 3 + 1; save = 1; break;
    case PG_ACQ * 16 + 3: {
        int k = 0;
        for (int j = 0; j < 4; j++) if (avg_v[j] == avg_win) k = j;
        avg_win = avg_v[(k + 1) % 4];
        meas_set_window(avg_win);
        save = 1;
        break;
    }
    case PG_DISP * 16 + 0: show_cards = !show_cards; save = 1; break;
    case PG_DISP * 16 + 1: pop_hist = !pop_hist; break;
    case PG_DISP * 16 + 2: pop_spec = !pop_spec; break;
    case PG_DISP * 16 + 5: case PG_ACQ * 16 + 4: if (autodet_state() == 1) autodet_cancel(); else if (autodet_start()) notice("detect: not possible now"); break;
    case PG_DISP * 16 + 6: detect_hint_on = !detect_hint_on; save = 1; break;
    case PG_DISP * 16 + 3: case PG_DISP * 16 + 4:
        bkl_level += slot == 3 ? -10 : 10;
        if (bkl_level < 9) bkl_level = 9;
        if (bkl_level > 109) bkl_level = 109;
        if (!asleep) os_backlight(bkl_level);
        save = 1;
        break;
    case PG_SYS * 16 + 0: cycle_sleep(); save = 1; break;
    case PG_SYS * 16 + 1: notice("otd " OTD_VERSION " - OpenTrace device service"); break;
    case PG_SYS * 16 + 2: notice("link, capture, display and sleep in one program; restart: power cycle or 0x7e"); break;
    case PG_SYS * 16 + 3: fkey_panel = !fkey_panel; notice(fkey_panel ? "F keys as printed: F0 menu on/off, F1..F5 rows, F6 next column" : "F keys: F0..F6 are rows 1-7"); save = 1; break;
    case PG_SYS * 16 + 4: notice("unknown key codes go to /tmp/otd.keys"); break;
    case PG_SYS * 16 + 7: led_level = (led_level + 1) % 3; save = 1; break;
    case PG_SYS * 16 + 12: ui_set_scheme((ui_scheme_get() + 1) % ui_scheme_count()); save = 1; break;
    case PG_SYS * 16 + 13: ui_bg_cycle(); save = 1; break;
    case PG_DISP * 16 + 7: ui_set_rcards((ui_rcards_get() + 1) & 3); save = 1; break;
    case PG_DISP * 16 + ANN_E0: annotate_mode = (annotate_mode + 1) % ANN_N; overlay_event(); save = 1; break;
    case PG_DISP * 16 + ANN_E0 + 1: tour_badge_on = !tour_badge_on; save = 1; break;
    case PG_DISP * 16 + ANN_E0 + 2: tips_toggle_on(); save = 1; break;
    case PG_DISP * 16 + ANN_E0 + 3: suggest_on = !suggest_on; sug_force(); save = 1; break;
    case PG_SYS * 16 + 8: menu_rows = menu_rows >= 7 ? 3 : menu_rows + 1; menu_cur = -1; save = 1; break;
    case PG_SYS * 16 + SND_E0: case PG_SYS * 16 + SND_E0 + 1: case PG_SYS * 16 + SND_E0 + 2: case PG_SYS * 16 + SND_E1: case PG_SYS * 16 + SND_E1 + 1: snd_menu_step(SND_IDX(slot), 0); save = 1; break;
    case PG_DISP * 16 + BUSSND_E: snd_menu_step(5, 0); save = 1; break;
    case PG_DISP * 16 + UIZOOM_E: zoom_step(0); save = 1; break;
    case PG_DISP * 16 + V0SPEED_E: v0div_step(0); save = 1; break;
    case PG_ACQ * 16 + CMP_E: compare_mode = (compare_mode + 1) % 3; save = 1; break;
    case PG_MEASURE * 16 + TOASTCH_E: toast_chan = (toast_chan + 1) % 3; save = 1; break;
    case PG_SYS * 16 + 5: case PG_SYS * 16 + 6: {
        char t[48], *q = put_str(t, "blind ");
        q = put_time_ns(q, (unsigned long long)dead.blind_us * 1000ULL);
        q = put_str(q, " = read "); q = put_time_ns(q, (unsigned long long)dead.read_us * 1000ULL);
        *q = 0;
        notice(t);
        break;
    }
    case PG_ACQ * 16 + SNAP_E0: case PG_ACQ * 16 + SNAP_E0 + 1: case PG_ACQ * 16 + SNAP_E0 + 2: snap_menu_press(slot - SNAP_E0); break;
    case PG_ACQ * 16 + 5: menu_page = PG_HIST; last_page = PG_HIST; menu_focus = -1; break;
    case PG_HIST * 16 + 0:
        if (hist_view()) hist_leave();
        else if (hist_goto(0xFFFF)) notice("history: empty");
        break;
    case PG_HIST * 16 + 1: act_hist(-1); break;
    case PG_HIST * 16 + 2: act_hist(1); break;
    case PG_HIST * 16 + 3: act_hist(-10); break;
    case PG_HIST * 16 + 4: act_hist(10); break;
    case PG_HIST * 16 + 5: hist_store_enable(!hist_store_on()); break;
    case PG_HIST * 16 + 6: hist_clear(); notice("history cleared"); break;
    case PG_SEARCH * 16 + 0: hist_srch_set_type((hist_srch_type() + 1) % NSR); break;
    case PG_SEARCH * 16 + 1: hist_srch_step_thr(-1); break;
    case PG_SEARCH * 16 + 2: hist_srch_step_thr(1); break;
    case PG_SEARCH * 16 + 3: case PG_SEARCH * 16 + 4:
        if (!hist_hits()) notice(hist_search_state() ? "search: no matches" : "search: run the search first");
        else if (!hist_search_jump(slot == 4)) notice("search: no more matches");
        break;
    case PG_SEARCH * 16 + 5: hist_srch_run(); break;
    case PG_SEARCH * 16 + 6: hist_srch_toggle_chan(); break;
    case PG_SWTRIG * 16 + 0: hist_live_cycle(); break;
    case PG_SWTRIG * 16 + 1: notice("condition: set it on the Search page"); break;
    case PG_SWTRIG * 16 + 2: case PG_SWTRIG * 16 + 3: case PG_SWTRIG * 16 + 4: {
        struct live_info lv;
        char t[48], *p = t;
        hist_live_info(&lv);
        p = put_str(p, "checked "); p = put_uint(p, lv.checked); p = put_str(p, ", skipped "); p = put_uint(p, lv.skipped); *p = 0;
        notice(t);
        break;
    }
    case PG_CURSOR * 16 + 0: cursor_toggle(); break;
    case PG_CURSOR * 16 + 1: cursor_select_next(); break;
    case PG_CURSOR * 16 + 2: cursor_move(-1); break;
    case PG_CURSOR * 16 + 3: cursor_move(1); break;
    case PG_CURSOR * 16 + 4: cursor_step_next(); break;
    case PG_CURSOR * 16 + 5: case PG_CURSOR * 16 + 6: {
        struct cur_vals cv;
        char t[48], v[16], *q = put_str(t, "f = 1/dt = ");
        cursor_values(&cv, sample_period_ns(hist_disp_tb()));
        const char *u = meas_fmt_freq(v, cv.f_mhz, 4);
        q = put_str(q, v); q = put_str(q, " "); q = put_str(q, u); *q = 0;
        notice(t);
        break;
    }
    case PG_MEASURE * 16 + 0: case PG_MEASURE * 16 + 1: case PG_MEASURE * 16 + 2: case PG_MEASURE * 16 + 3: case PG_MEASURE * 16 + 4: case PG_MEASURE * 16 + 5:
        meas_sel_cycle(slot / 3, slot % 3);
        break;
    case PG_MEASURE * 16 + 6: meas_sel_default(); break;
    case PG_LOG * 16 + 0: if (log_running()) log_stop(); else log_start(); break;
    case PG_LOG * 16 + 1: log_clear(); notice("log cleared"); break;
    case PG_LOG * 16 + 2: case PG_LOG * 16 + 3: case PG_LOG * 16 + 4: notice("log: /own/log/measure.csv, written every 10 s"); break;
    case PG_REF * 16 + 0: ref_sel_next(); break;
    case PG_REF * 16 + 1: {
        int r = ref_store(ref_sel(), 0xFFFF);
        char t[48], *q = put_str(t, "reference R"); q = put_uint(q, (unsigned)ref_sel() + 1);
        q = put_str(q, r == 0 ? " stored" : r == 5 ? " stored (file not written)" : " not stored: no record"); *q = 0;
        notice(t);
        break;
    }
    case PG_REF * 16 + 2: if (ref_show(ref_sel(), !ref_get(ref_sel())->shown)) notice("reference: slot is empty"); break;
    case PG_REF * 16 + 3: ref_clear(ref_sel()); notice("reference cleared"); break;
    case PG_REF * 16 + 4: {
        unsigned any = ref_shown_bits();
        for (int k = 0; k < REF_N; k++) if (ref_get(k)->used) ref_show(k, !any);
        break;
    }
    case PG_REF * 16 + 5: notice("a reference is only drawn at its own time base"); break;
    case PG_REF * 16 + 6: notice("files: /own/ref/r1.ref ... written only by STORE"); break;
    case PG_MASK * 16 + 0: case PG_MASK * 16 + 1: case PG_MASK * 16 + 2: case PG_MASK * 16 + 3: case PG_MASK * 16 + 4: case PG_MASK * 16 + 5: case PG_MASK * 16 + 6:
        mask_menu(slot);
        break;
    case PG_MATH * 16 + 0: proc_set_math(!math_on, -1, -1, -1, -1); save = 1; break;
    case PG_MATH * 16 + 1: proc_set_math(-1, (math_get_op() + 1) % NMO, -1, -1, -1); save = 1; break;
    case PG_MATH * 16 + 2: proc_set_math(-1, -1, (math_get_scale() + 1) % 10, -1, -1); save = 1; break;
    case PG_MATH * 16 + 3: proc_set_math(-1, -1, -1, !math_cards, -1); save = 1; break;
    case PG_MATH * 16 + 4: case PG_MATH * 16 + 5: case PG_MATH * 16 + 6: meas_sel_cycle(2, slot - 4); break;
    case PG_FILTER * 16 + 0: case PG_FILTER * 16 + 2: proc_set_filter(slot / 2, (filter_get_type(slot / 2) + 1) % NFT, -1); save = 1; break;
    case PG_FILTER * 16 + 1: case PG_FILTER * 16 + 3: proc_filter_n_step(slot / 2, 1); save = 1; break;
    case PG_FILTER * 16 + 4: proc_set_math(-1, -1, -1, -1, !math_detect); save = 1; break;
    case PG_FILTER * 16 + 5: notice("filters act on display and measurement only; history and references keep raw data"); break;
    case PG_SPEC * 16 + 0: pop_spec = !pop_spec; break;
    case PG_SPEC * 16 + 1: pop_peaks = !pop_peaks; break;
    case PG_SPEC * 16 + 2: spec_window = !spec_window; save = 1; break;
    case PG_SPEC * 16 + 3: spec_src = (spec_src + 1) % 3; save = 1; break;
    case PG_SPEC * 16 + 4: notice("spectrum: 512 points, updated at most every 500 ms"); break;
    case PG_TREND * 16 + 0: pop_trend = !pop_trend; break;
    case PG_TREND * 16 + 1: trend_select((trend_chan() + 1) % 3, -1); break;
    case PG_TREND * 16 + 2: trend_select(-1, (trend_meas() + 1) % NMEAS); break;
    case PG_TREND * 16 + 3: trend_clear(); notice("trend restarted"); break;
    case PG_TREND * 16 + 4: case PG_TREND * 16 + 5: notice("trend: one value per second, the last 10 minutes"); break;
    case PG_SWTRIG * 16 + 5: hist_live_clear(); notice("live counters cleared"); break;
    case PG_SWTRIG * 16 + 6: { int n = hist_live_min_n(); hist_live_set_min_n(n >= 64 ? 1 : n * 2); break; }
    }
    if (save) settings_save();
}

static void open_page(int pg)
{
    if (menu_page == pg) { menu_page = -1; return; }
    menu_page = pg; last_page = pg; menu_focus = -1;
}

/* the key logic */
int ui_key(int idx, int remote)
{
    if (idx < 0 || idx >= NKEYS) return 1;
    if (pair_modal()) return 0;
    unsigned now = os_now_ms();
    if (remote) { char t[48], *p = put_str(t, "UI_KEY "); p = put_str(p, key_names[idx]); *p = 0; remote_log(t); }
    menu_t = now;
    if (intg_popup_active() && !intg_popup_in_tour() && idx != K_FN_MLEFT && idx != K_FN_MRIGHT && idx != K_FN_MZERO) { intg_popup_close(); if (idx == 1) return 0; }
    if (tour_active() && idx != K_FN_MLEFT && idx != K_FN_MRIGHT && idx != K_FN_MZERO) { tour_stop(); if (idx == 1) return 0; }
    if (extras_key(idx)) return 0;
    switch (idx) {
    case 0: case 1: case 2: case 3: case 4: case 5: case 6: case K_FN7:
        if (menu_page < 0) { if (idx == 1 && tour_f1()) break; menu_page = last_page; menu_focus = -1; open_target(); }
        else menu_press(idx);
        break;
    case K_FN_MLEFT: v0_turn(-1); break;
    case K_FN_MRIGHT: v0_turn(1); break;
    case K_FN_MZERO: if (intg_popup_active() && !intg_popup_in_tour()) { intg_popup_close(); break; } if (tour_v0_click()) break; if (menu_page < 0 && busview_hook(BVK_CLICK)) break; if (menu_page < 0 && busview_active() && !pop_hist && !pop_spec && !pop_peaks && !pop_trend) { car_open_at(PG_BUS, 9); break; } menu_page = -1; pop_hist = pop_spec = pop_peaks = pop_trend = 0; break;
    case K_HZ_MENU: open_page(PG_HORIZ); break;
    case K_HZ_PSUB: hz_knob(-1); break;
    case K_HZ_PADD: hz_knob(1); break;
    case K_CURSOR:
        if (menu_page == PG_CURSOR) { menu_page = PG_HIST; last_page = PG_HIST; menu_focus = -1; }
        else if (menu_page == PG_HIST) { menu_page = PG_SEARCH; last_page = PG_SEARCH; menu_focus = -1; }
        else if (menu_page == PG_SEARCH) { menu_page = PG_SWTRIG; last_page = PG_SWTRIG; menu_focus = -1; }
        else if (menu_page == PG_SWTRIG) menu_page = -1;
        else { menu_page = PG_CURSOR; last_page = PG_CURSOR; menu_focus = -1; }
        break;
    case K_TG_MENU:
        if (menu_page == PG_TRIG) { menu_page = PG_PULSE; last_page = PG_PULSE; menu_focus = -1; }
        else if (menu_page == PG_PULSE) menu_page = -1;
        else open_page(PG_TRIG);
        break;
    case K_ACQUIRE: open_page(PG_ACQ); break;
    case K_DISPLAY:
        if (menu_page == PG_DISP && bvu.state >= BVS_OFFER) { menu_page = PG_BUS; last_page = PG_BUS; menu_focus = -1; }
        else if (menu_page == PG_BUS) menu_page = -1;
        else open_page(PG_DISP);
        break;
    case K_UTILITY: open_page(PG_SYS); break;
    case K_MENU_SR:
        if (menu_page == PG_REF) { menu_page = PG_MASK; last_page = PG_MASK; menu_focus = -1; }
        else if (menu_page == PG_MASK) menu_page = -1;
        else { menu_page = PG_REF; last_page = PG_REF; menu_focus = -1; }
        break;
    case K_MEASURE:
        if (menu_page == PG_MEASURE) { menu_page = PG_LOG; last_page = PG_LOG; menu_focus = -1; }
        else if (menu_page == PG_LOG) { menu_page = PG_INTEG; last_page = PG_INTEG; menu_focus = -1; }
        else if (menu_page == PG_INTEG) menu_page = -1;
        else { menu_page = PG_MEASURE; last_page = PG_MEASURE; menu_focus = -1; }
        break;
    case K_MATH:
        if (menu_page == PG_MATH) { menu_page = PG_FILTER; last_page = PG_FILTER; menu_focus = -1; }
        else if (menu_page == PG_FILTER) { menu_page = PG_SPEC; last_page = PG_SPEC; menu_focus = -1; }
        else if (menu_page == PG_SPEC) { menu_page = PG_TREND; last_page = PG_TREND; menu_focus = -1; }
        else if (menu_page == PG_TREND) menu_page = -1;
        else { menu_page = PG_MATH; last_page = PG_MATH; menu_focus = -1; }
        break;
    case K_VT1_MENU: case K_VT2_MENU: open_page(idx == K_VT1_MENU ? PG_CH1 : PG_CH2); break;
    case K_VT1_PSUB: case K_VT2_PSUB: vert_pos_step(idx == K_VT1_PSUB ? 0 : 1, -1); break;
    case K_VT1_PADD: case K_VT2_PADD: vert_pos_step(idx == K_VT1_PADD ? 0 : 1, 1); break;
    case K_VT1_PZERO: case K_VT2_PZERO: vert_pos_zero(idx == K_VT1_PZERO ? 0 : 1); break;
    case K_VT1_VBSUB: case K_VT2_VBSUB: vert_vb_step(idx == K_VT1_VBSUB ? 0 : 1, -1); break;
    case K_VT1_VBADD: case K_VT2_VBADD: vert_vb_step(idx == K_VT1_VBADD ? 0 : 1, 1); break;
    case K_TBADD: act_tb(1); break;
    case K_TBSUB: act_tb(-1); break;
    case K_PADD: if ((cfg.mode == MODE_STOP || single_done || hist_view()) && hist_count()) act_hist(10); else act_level(level_cur() + STEP_LEVEL); break;
    case K_PSUB: if ((cfg.mode == MODE_STOP || single_done || hist_view()) && hist_count()) act_hist(-10); else act_level(level_cur() - STEP_LEVEL); break;
    case K_PZERO: act_level(0); break;
    case K_PHALF: act_level_half(); break;
    case K_RS: act_rs(); break;
    case K_SINGLE: act_single(); break;
    case K_AUTOSET: auto_key(); break;
    default:
        if (!remote) notice(key_names[idx]);
        break;
    }
    return 0;
}

/* n steps of a fine knob key at once: the same logic as n times ui_key, but the position DAC and the trigger level are written once with the net result */
int ui_key_n(int idx, int n)
{
    if (n <= 1 || key_legacy) return ui_key(idx, 0);
    lvl_batch = 1; lvl_pend = cfg.level;
    vert_batch(1);
    for (int i = 0; i < n; i++) ui_key(idx, 0);
    vert_batch(0);
    lvl_batch = 0;
    if (lvl_pend != cfg.level) act_level(lvl_pend);
    return 0;
}

void menu_poll(void)
{
    unsigned now = os_now_ms();
    static unsigned lab_chk;
    if (now - lab_chk > 500) {
        lab_chk = now;
        long lf = os_open(os_ui_path(3), 0, 0);
        int on = 0;
        if (lf >= 0) { char c0 = 0; on = os_read(lf, &c0, 1) == 1 && (c0 == 'l' || c0 == 'L'); os_close(lf); }
        if (on && !lab_mode) for (int v = 0; v < LABV; v++) { lab_val[v] = 0; lab_t[v] = 0; }
        lab_mode = on;
        afe_warn_poll();
    }
    if (menu_page >= 0 && now - menu_t > MENU_TIMEOUT_MS) menu_page = -1;
    if (menu_focus >= 0 && now - menu_focus_ms > 1000) menu_focus = -1;
    if (v0_held && now - v0_t >= 600) { v0_held = 0; v0_long(); }
    page_sync();
    if (autoset_running && now - as_t > 25000) { autoset_running = 0; notice("autoset: timeout"); }
    settings_poll();
    extras_poll();
    auto_poll();
}

/* ---------- autoset ----------
 * Simple version: find the frequency (current timebase first, then a search over the timebases), choose the timebase
 * that shows 3..5 periods (16 divisions are visible), trigger level to the middle of the signal, rising edge, auto,
 * run. Runs as a state machine, one step per new record (after a change of the timebase the first record is skipped). */
static struct { int ci, iter, skip; } as;
static const signed char as_order[] = {14, 13, 15, 12, 16, 11, 17, 10, 18, 9, 19, 20, 21, 22};

static int pick_tb(unsigned long long f_mhz)
{
    unsigned long long period_ps = 1000000000000000ULL / f_mhz;
    int best = -1, best_in = -1;
    unsigned bc = ~0u, bci = ~0u;
    for (int tb = 9; tb <= 22; tb++) {
        unsigned long long p = 1600ULL * tb_ps(tb) / (period_ps ? period_ps : 1);
        if (!p) p = 1;
        unsigned c = (unsigned)(p > 400 ? p * 1000 / 400 : 400000 / p);
        if (c < bc) { bc = c; best = tb; }
        if (p >= 300 && p <= 500 && c < bci) { bci = c; best_in = tb; }
    }
    return best_in >= 0 ? best_in : best;
}

static void as_finish(const char *msg) { autoset_running = 0; notice(msg); }
static void as_done(void) { snd_seq(SND_SEQ_AUTOSET); }

void autoset_start(void)
{
    if (!hw_ok()) { notice("autoset: no FPGA"); return; }
    if (autodet_state() == 1) { notice("autoset: detect is running"); return; }
    do_cfg(KEEP, 0, 0, KEEP, 1, MODE_RUN);
    as.ci = -1; as.iter = 0; as.skip = 1;
    autoset_running = 1;
    as_t = os_now_ms();
    notice("AUTOSET ...");
}

void autoset_step(void)
{
    if (!autoset_running) return;
    if (as.skip > 0) { as.skip--; return; }
    struct meas m;
    int c = 0;
    measure_rec(0, &m);
    if (m.pp_counts <= 6) {
        struct meas m2;
        measure_rec(1, &m2);
        if (m2.pp_counts > 6) { c = 1; m = m2; }
    }
    if (m.pp_counts <= 6) { as_finish("autoset: no signal"); return; }
    int level = c == 0 ? m.mid : 0;
    if (m.f_mhz) {
        int tb = pick_tb(m.f_mhz);
        if (tb == cfg.tb || as.iter >= 2) {
            do_cfg(KEEP, 0, level, KEEP, 1, MODE_RUN);
            char t[48], v[16], *p = put_str(t, "autoset: ");
            const char *u = meas_fmt_freq(v, m.f_mhz, 4);
            p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u);
            p = put_str(p, m.shape == 1 ? " sine" : m.shape == 2 ? " square" : " signal");
            if (c) p = put_str(p, " (CH2)");
            *p = 0;
            as_finish(t); as_done();
            return;
        }
        as.iter++;
        do_cfg(tb, 0, level, KEEP, 1, MODE_RUN);
        as.skip = 1;
        return;
    }
    for (;;) {
        as.ci++;
        if (as.ci >= (int)sizeof as_order) { do_cfg(14, 0, 0, KEEP, 1, MODE_RUN); as_finish("autoset: no period found"); return; }
        if (as_order[as.ci] != cfg.tb) break;
    }
    do_cfg(as_order[as.ci], 0, level, KEEP, 1, MODE_RUN);
    as.skip = 1;
}

/* Remaining front panel keys: HELP, DEFAULT SETUP, SAVE TO USB, FORCE TRIG, PROBE CHECK and HZ-PZERO.
 * ui_key() offers every key to extras_key() first; the pages are drawn by ui.c (ui_extra.inc).
 * SAVE TO USB: the screen (composed from the back buffer, never read from /dev/fb0) and the measurements are captured at the key press;
 * a shell child mounts the stick (time limit), opentrace_NNNN.png and .csv are written, the stick is unmounted, all without blocking the main loop. */
#include "otd.h"
#include "insight.h"

#define K_FN0 0
#define K_FN7 7
#define K_FN_MZERO 10
#define K_HELP 20
#define K_DEFSETUP 21
#define K_SAVEUSB 22
#define K_HZ_PZERO 39
#define K_FORCE 47
#define K_PROBE 48

static int help_pg = -1;
int help_page(void) { return help_pg; }
#define NHELP 7
static const char *const help_tab[NHELP] = {"KEYS", "KNOBS", "MENUS", "STATUS", "FILES", "ABOUT", "TIPS"};
const char *help_tab_name(int pg) { return pg >= 0 && pg < NHELP ? help_tab[pg] : ""; }
int help_pages(void) { return NHELP; }

static const char *const help_keys[] = {
    "AUTOSET     find the signal, set time base and trigger",
    "RUN/STOP    freeze or run      SINGLE   one record, then stop",
    "TG-MENU     trigger page, 2nd press: type (edge, pulse, overtime)",
    "TG FORCE    take one record now (auto trigger for one record)",
    "HZ-MENU, MENU-ACQUIRE, -DISPLAY, -MEASURE, -CURSOR, -SR, -UTILITY",
    "            open a soft key page (the same key closes it)",
    "VT-MATH     math, filter, spectrum, trend pages",
    "DEFAULT SETUP   time base 14, rising edge, auto, level 0;",
    "            press twice within 3 s to confirm",
    "SAVE TO USB     screenshot (PNG) and measurements (CSV) to a USB",
    "            stick at the FRONT port: opentrace_0001.png / .csv",
    "PROBE CHECK     probe compensation help with live check on CH1",
    "FN-MZERO    close menus, popups, help",
    "HELP        this help; HELP again or FN-MZERO closes it",
    0};
static const char *const help_knobs[] = {
    "TIME/DIV (HZ)       time base slower / faster",
    "HZ position         window left / right; browsing: record older / newer",
    "TRIGGER level       level up / down; while stopped with a history:",
    "                    10 records newer / older",
    "TG PZERO            level 0        TG PHALF   level to the middle",
    "HZ PZERO            position 0, live record",
    "VOLTS/DIV and vertical position knobs: CH1 and CH2 (vertical page)",
    "V0 (the multi knob), menu closed:",
    "  click   open the knob menu: Suggested, pins, then every page",
    "  turn    in the knob menu browse; click selects, turn changes, click done",
    "  hold    on an entry of the knob menu: pin / unpin it",
    "  turn    stopped with a history: left pins the record, right filters",
    "V0 in the bus view: turn steps, click = knob menu (ZOOM), hold leaves",
    "V0 in the tour (F1): turn = previous / next feature,",
    "  click = keep the measurement on a card, hold = clear, any key ends",
    0};
static const char *const help_menus[] = {
    "F1 .. F5 press the rows of the open page; F6 (MODE) the next column",
    "F0 = MENU ON/OFF (as printed). UTILITY > F KEYS: F0 .. F6 are rows 1-7",
    "F1 with the menu closed: the tour when the scope found something",
    "  (badge F1 > TOUR), else it opens the last page. F0 always opens it",
    "A tip with F0 -> : F0 opens the page, the F tag of the entry blinks",
    "Menus close after 60 s without a key",
    "Values: white = plain, green = on, grey = off, light grey = info",
    "Popups: histogram and spectrum (Display), peak table, trend (Math)",
    "Cursor page: HZ position knob moves the selected cursor",
    "Remote control: the orange REMOTE badge shows commands from the PC",
    0};
static const char *const help_files[] = {
    "SAVE TO USB writes to the stick at the front USB port:",
    "  opentrace_0001.png   the screen",
    "  opentrace_0001.csv   measurements of CH1, CH2 (and M) and the setup",
    "The counter goes up, nothing is overwritten.",
    "The stick must be FAT (vfat). Message: saved ... / no USB stick.",
    "Do not pull the stick while the message 'saving' is shown.",
    "Measurement log: Measure page, 2nd press: /own/log/measure.csv",
    0};
static const char *const help_about[] = {
    "OpenTrace otd - own firmware for the Hantek DSO5072P",
    "Display, measurements, history, search, mask test, math, FFT",
    "Keys and knobs are read by this firmware, the original program is not running",
    "Settings: /own/ui/settings.cfg    key map: /own/ui/keys.cfg",
    "Hold HELP: not available (the release of a key is not evaluated)",
    0};

static char *fmt_tb(char *p)
{
    return put_time_ns(p, tb_ps(cfg.tb) / 1000ULL);
}

/* line i of page pg into out (80 bytes); returns the colour class: 0 normal, 1 dim, 2 value (live) */
int help_line(int pg, int i, char *out)
{
    if (pg == 6) { int cl = tips_help_line(i, out); return cl; }  /* the tips (tips.c), marking those already shown */
    const char *const *t = pg == 0 ? help_keys : pg == 1 ? help_knobs : pg == 2 ? help_menus : pg == 4 ? help_files : pg == 5 ? help_about : 0;
    out[0] = 0;
    if (t) {
        for (int k = 0; k <= i; k++) if (!t[k]) return -1;
        *put_str(out, t[i]) = 0;
        return 0;
    }
    char *p = out;
    switch (i) {
    case 0: p = put_str(p, "Mode          "); p = put_str(p, cfg.mode == MODE_STOP || single_done ? "STOP" : cfg.mode == MODE_SINGLE ? "SINGLE" : "RUN");
            p = put_str(p, cfg.autotrig ? ", auto trigger" : ", normal trigger"); break;
    case 1: p = put_str(p, "Time base     "); p = fmt_tb(p); p = put_str(p, " / div, sample period "); p = put_uint(p, sample_period_ns(cfg.tb)); p = put_str(p, " ns"); break;
    case 2: p = put_str(p, "Trigger       "); p = put_str(p, cfg.trig_type == TRIG_PULSE ? "pulse" : cfg.trig_type == TRIG_OVERTIME ? "overtime" : "edge");
            p = put_str(p, cfg.slope ? ", falling, level " : ", rising, level "); if (cfg.level < 0) { *p++ = '-'; p = put_uint(p, (unsigned)-cfg.level); } else p = put_uint(p, (unsigned)cfg.level);
            p = put_str(p, " counts"); break;
    case 3: p = put_str(p, "Acquisition   "); p = put_uint(p, wfm_per_s); p = put_str(p, " waveforms/s, "); p = put_uint(p, (unsigned)hist_count()); p = put_str(p, " records in the history"); break;
    case 4: p = put_str(p, "Software      otd "); p = put_str(p, OTD_VERSION); break;
    case 5: p = put_str(p, "Display       persistence "); p = put_uint(p, (unsigned)persist_k); p = put_str(p, show_cards ? ", cards on" : ", cards off"); break;
    default: return -1;
    }
    *p = 0;
    return 2;
}

static int probe_on;
int probe_open(void) { return probe_on; }
static struct { int valid; int over_pm, slope_pm, swing, n; } pr;  /* per mille of the swing, smoothed */

static int probe_analyze(const signed char *s, int n, int *over_pm, int *slope_pm, int *swing)
{
    int mn = 127, mx = -128;
    for (int i = 0; i < n; i++) { if (s[i] < mn) mn = s[i]; if (s[i] > mx) mx = s[i]; }
    if (mx - mn < 8) return 0;
    int mid = (mn + mx) / 2, hys = (mx - mn) / 10;
    long long top_sum = 0, bot_sum = 0, top_n = 0, bot_n = 0, sl = 0;
    int nseg = 0, over_max = -128;
    int start = -1, state = -1;  /* 1 high, 0 low, -1 unknown */
    for (int i = 0; i < n; i++) {
        int hi = s[i] > mid + hys, lo = s[i] < mid - hys;
        if (!hi && !lo) continue;
        int ns = hi ? 1 : 0;
        if (ns == state) continue;
        if (state >= 0 && start >= 0) {
            int L = i - start, q = L / 4;
            if (L >= 16) {
                long long m1 = 0, m2 = 0;
                for (int k = start + q; k < start + 2 * q; k++) m1 += s[k];
                for (int k = start + 2 * q; k < start + 3 * q; k++) m2 += s[k];
                if (state == 1) {
                    top_sum += (m1 + m2); top_n += 2 * q; sl += (m1 - m2) * 1000 / q; nseg++;
                    for (int k = start; k < start + q; k++) if (s[k] > over_max) over_max = s[k];
                } else { bot_sum += (m1 + m2); bot_n += 2 * q; }
            }
        }
        state = ns; start = i;
    }
    if (!nseg || !bot_n) return 0;
    long long top = top_sum * 1000 / top_n, bot = bot_sum * 1000 / bot_n;  /* counts x 1000 */
    long long sw = top - bot;
    if (sw < 6000) return 0;
    *swing = (int)(sw / 1000);
    *over_pm = (int)(((long long)over_max * 1000 - top) * 1000 / sw);
    if (*over_pm < 0) *over_pm = 0;
    *slope_pm = (int)(sl / nseg * 1000 / sw);
    return 1;
}

/* verdict: 0 no signal, 1 flat, 2 overcompensated, 3 undercompensated, 4 overshoot only, 5 time base unsuitable */
static int probe_det;  /* a 1 kHz signal is on CH1 */
int probe_state(int *over_pm, int *slope_pm, int *swing, unsigned long long *f_mhz)
{
    if (f_mhz) *f_mhz = last_meas[0].f_mhz;
    if (!probe_det) return 0;
    if (!pr.valid) return 5;
    *over_pm = pr.over_pm; *slope_pm = pr.slope_pm; *swing = pr.swing;
    if (pr.slope_pm > 25) return 2;
    if (pr.slope_pm < -25) return 3;
    if (pr.over_pm > 50) return 4;
    return 1;
}

static unsigned probe_seq;
static void probe_poll(void)
{
    if (!probe_on) { pr.valid = 0; pr.n = 0; return; }
    unsigned long long f = last_meas[0].f_mhz;  /* mHz: 1 kHz = 1 000 000 */
    probe_det = rec.valid && f >= 850000ULL && f <= 1150000ULL && last_meas[0].pp_counts > 6;
    if (!probe_det) { pr.valid = 0; pr.n = 0; return; }
    if (rec_seq == probe_seq || hist_view()) return;
    probe_seq = rec_seq;
    int o, s, w;
    if (!probe_analyze(rec.ch[0], NSAMP, &o, &s, &w)) { pr.valid = 0; pr.n = 0; return; }
    if (!pr.valid || pr.n == 0) { pr.over_pm = o; pr.slope_pm = s; pr.n = 1; }
    else { pr.over_pm += (o - pr.over_pm) / 4; pr.slope_pm += (s - pr.slope_pm) / 4; if (pr.n < 100) pr.n++; }
    pr.swing = w;
    pr.valid = 1;
}

static int force_wait = -1, force_auto;  /* saved auto trigger, -1 = nothing pending */
static unsigned force_seq, force_t;

static int cfg8(int tb, int slope, int level, int sens, int autot, int mode)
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

static void force_trig(void)
{
    if (!hw_ok()) { notice("force: no FPGA"); return; }
    if (force_wait >= 0) { notice("force: waiting for the record"); return; }
    int stopped = cfg.mode == MODE_STOP || single_done;
    if (cfg.mode == MODE_RUN && cfg.autotrig) { notice("force: the auto trigger forces records by itself"); return; }
    /* no register forces a trigger: switch the auto trigger on for exactly one record; the FPGA forces it after about 100 ms */
    force_auto = cfg.autotrig;
    force_seq = rec_seq;
    force_t = os_now_ms();
    if (cfg8(-1, -1, CFG_KEEP16, -1, 1, stopped ? MODE_SINGLE : -1)) { force_auto = -1; notice("force: refused"); return; }
    force_wait = force_auto;
    notice(stopped ? "FORCE: one record" : "FORCE TRIG");
}

static void force_poll(void)
{
    if (force_wait < 0) return;
    unsigned now = os_now_ms();
    int got = rec_seq != force_seq;
    if (!got && now - force_t < 3000) return;
    cfg8(-1, -1, CFG_KEEP16, -1, force_wait, -1);
    force_wait = -1;
    notice(got ? "forced record taken" : "force: no record");
}

static int ds_armed;
static unsigned ds_t;

static void default_setup(void)
{
    auto_touch();
    unsigned char p[19] = {14, 0, 0, 0, 0, 0, 1, MODE_RUN, 0xFF, 0xFF, 0xFF, 0xFF, TRIG_EDGE, 0, 2, 0xE8, 0x03, 0, 0};  /* tb 14, rising, level 0, default sens, auto, run; edge, positive, '>', 1000 ns */
    help_pg = -1; probe_on = 0;
    menu_page = -1; pop_hist = pop_spec = pop_peaks = pop_trend = 0;
    persist_k = 1; avg_win = 40; show_cards = 1;
    meas_set_window(avg_win);
    autoset_running = 0;
    if (force_wait >= 0) force_wait = -1;
    hist_leave();
    int r = hw_ok() ? cfg_apply_payload(p, 19) : 2;
    settings_save();
    if (r) { ui_set_card("DEFAULT SETUP", "menus closed, popups off", "no FPGA: acquisition unchanged", 2, 4); notice("default setup (display only)"); return; }
    ui_set_card("DEFAULT SETUP", "time base 14, rising edge, auto", "level 0, run, menus and popups closed", 1, 4);
    notice("default setup done");
}

static void key_default(void)
{
    unsigned now = os_now_ms();
    if (ds_armed && now - ds_t <= 3000) { ds_armed = 0; default_setup(); return; }
    ds_armed = 1; ds_t = now;
    ui_set_card("DEFAULT SETUP", "press DEFAULT SETUP again", "to confirm (within 3 s)", 2, 3);
}
int default_armed(void) { return ds_armed && os_now_ms() - ds_t <= 3000; }

static unsigned short shot[FB_W * FB_H] __attribute__((aligned(4)));
static char csv[6144];
static int csv_n;
enum { U_IDLE, U_MOUNT, U_UMOUNT };
static int u_state, u_ok;
static long u_pid;
static unsigned u_t;
static char u_msg[48];
static unsigned crc_table[256];

static unsigned crc32_update(unsigned crc, const unsigned char *p, unsigned n)
{
    if (!crc_table[1])
        for (unsigned i = 0; i < 256; i++) { unsigned c = i; for (int k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1; crc_table[i] = c; }
    crc = ~crc;
    while (n--) crc = crc_table[(crc ^ *p++) & 255] ^ (crc >> 8);
    return ~crc;
}
static void be32(unsigned char *p, unsigned v) { p[0] = (unsigned char)(v >> 24); p[1] = (unsigned char)(v >> 16); p[2] = (unsigned char)(v >> 8); p[3] = (unsigned char)v; }

static int write_all(long fd, const void *buf, long n)
{
    const char *p = buf;
    while (n > 0) {
        long w = os_write(fd, p, n);
        if (w <= 0) return -1;
        p += w; n -= w;
    }
    return 0;
}

/* PNG writer: 8 bit RGB, zlib stream of stored blocks (no compression, no libc); the IDAT length is known in advance */
static struct { long fd; int err; unsigned crc, a, b; unsigned bn; unsigned long done, total; unsigned char blk[65535]; } pw;

static void png_out(const void *d, unsigned n)
{
    if (pw.err) return;
    pw.crc = crc32_update(pw.crc, d, n);
    if (write_all(pw.fd, d, n)) pw.err = 1;
}

static void png_flush_block(void)
{
    if (!pw.bn) return;
    unsigned char h[5];
    unsigned n = pw.bn;
    h[0] = pw.done >= pw.total; h[1] = (unsigned char)n; h[2] = (unsigned char)(n >> 8); h[3] = (unsigned char)~n; h[4] = (unsigned char)(~n >> 8);
    png_out(h, 5);
    png_out(pw.blk, n);
    pw.bn = 0;
    otd_beat();
}

static void png_raw(const unsigned char *d, unsigned n)
{
    for (unsigned i = 0; i < n; i++) { pw.a += d[i]; if (pw.a >= 65521) pw.a -= 65521; pw.b += pw.a; if (pw.b >= 65521) pw.b -= 65521; }
    while (n) {
        unsigned c = 65535 - pw.bn;
        if (c > n) c = n;
        for (unsigned i = 0; i < c; i++) pw.blk[pw.bn + i] = d[i];
        pw.bn += c; pw.done += c; d += c; n -= c;
        if (pw.bn == 65535 || pw.done >= pw.total) png_flush_block();
    }
}

static void png_chunk(const char *type, const unsigned char *d, unsigned n)
{
    unsigned char h[8], t[4];
    be32(h, n); for (int i = 0; i < 4; i++) h[4 + i] = (unsigned char)type[i];
    if (write_all(pw.fd, h, 8)) pw.err = 1;
    unsigned crc = crc32_update(0, h + 4, 4);
    if (n) { crc = crc32_update(crc, d, n); if (write_all(pw.fd, d, n)) pw.err = 1; }
    be32(t, crc);
    if (write_all(pw.fd, t, 4)) pw.err = 1;
}

static int png_write(const char *path)
{
    pw.fd = os_open(path, OS_WR_TRUNC, 0644);
    if (pw.fd < 0) return -1;
    pw.err = 0; pw.a = 1; pw.b = 0; pw.bn = 0; pw.done = 0;
    pw.total = (unsigned long)FB_H * (1 + FB_W * 3);
    static const unsigned char sig[8] = {0x89, 'P', 'N', 'G', 13, 10, 26, 10};
    if (write_all(pw.fd, sig, 8)) pw.err = 1;
    unsigned char ihdr[13];
    be32(ihdr, FB_W); be32(ihdr + 4, FB_H);
    ihdr[8] = 8; ihdr[9] = 2; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
    png_chunk("IHDR", ihdr, 13);
    unsigned nblk = (unsigned)((pw.total + 65534) / 65535);
    unsigned idat_len = 2 + (unsigned)pw.total + 5 * nblk + 4;
    unsigned char h[8] = {0, 0, 0, 0, 'I', 'D', 'A', 'T'};
    be32(h, idat_len);
    if (write_all(pw.fd, h, 8)) pw.err = 1;
    pw.crc = crc32_update(0, h + 4, 4);
    static const unsigned char zh[2] = {0x78, 0x01};
    png_out(zh, 2);
    static unsigned char row[1 + FB_W * 3];
    for (int y = 0; y < FB_H; y++) {
        unsigned char *q = row;
        *q++ = 0;
        for (int x = 0; x < FB_W; x++) {
            unsigned v = shot[y * FB_W + x];
            unsigned r = (v >> 11) & 31, g = (v >> 5) & 63, b = v & 31;
            *q++ = (unsigned char)((r << 3) | (r >> 2));
            *q++ = (unsigned char)((g << 2) | (g >> 4));
            *q++ = (unsigned char)((b << 3) | (b >> 2));
        }
        png_raw(row, sizeof row);
    }
    unsigned char ad[4];
    be32(ad, (pw.b << 16) | pw.a);
    png_out(ad, 4);
    unsigned char t[4];
    be32(t, pw.crc);
    if (write_all(pw.fd, t, 4)) pw.err = 1;
    png_chunk("IEND", 0, 0);
    os_close(pw.fd);
    return pw.err ? -1 : 0;
}

static char *csv_row(char *p, const char *ch, const char *name, long long v, const char *unit, int usable, int noisy, unsigned sd, unsigned n)
{
    p = put_str(p, ch); *p++ = ','; p = put_str(p, name); *p++ = ',';
    p = put_ll(p, v); *p++ = ','; p = put_str(p, unit); *p++ = ',';
    p = put_uint(p, (unsigned)usable); *p++ = ','; p = put_uint(p, (unsigned)noisy); *p++ = ',';
    p = put_uint(p, sd); *p++ = ','; p = put_uint(p, n); *p++ = '\n';
    return p;
}

static void csv_build(void)
{
    static const char *const unit[NMEAS] = {"mHz", "uV", "code", "ps", "permille", "ps", "ps", "ps", "ps", "permille", "uV", "uV", "uV", "uV"};
    char *p = csv;
    p = put_str(p, "channel,measurement,value,unit,usable,noisy,spread,n\n");
    p = csv_row(p, "SETUP", "time_per_div", (long long)(tb_ps(cfg.tb) / 1000ULL), "ns", 1, 0, 0, 0);
    p = csv_row(p, "SETUP", "sample_period", (long long)sample_period_ns(cfg.tb), "ns", 1, 0, 0, 0);
    p = csv_row(p, "SETUP", "trigger_level", cfg.level, "counts", 1, 0, 0, 0);
    p = csv_row(p, "SETUP", "trigger_falling", cfg.slope, "flag", 1, 0, 0, 0);
    p = csv_row(p, "SETUP", "trigger_auto", cfg.autotrig, "flag", 1, 0, 0, 0);
    for (int c = 0; c < (math_on ? 3 : 2); c++) {
        const char *cn = c == 0 ? "CH1" : c == 1 ? "CH2" : "M";
        for (int m = 0; m < NMEAS; m++) {
            long long v; unsigned fl, sd, n;
            int ok = meas_value_uv(c, m, &v, &fl, &sd, &n);  /* voltages in uV, exact */
            if (p > csv + sizeof csv - 96) break;
            p = csv_row(p, cn, meas_name(m), ok ? v : 0, unit[m], ok, (int)((fl >> 1) & 1), sd, n);
        }
    }
    *p = 0;
    csv_n = (int)(p - csv);
}

static char *put_n4(char *p, unsigned n)
{
    *p++ = (char)('0' + n / 1000 % 10); *p++ = (char)('0' + n / 100 % 10); *p++ = (char)('0' + n / 10 % 10); *p++ = (char)('0' + n % 10);
    return p;
}

static int usb_write_files(char *name)
{
    char png[96], cs[96];
    const char *d = os_usb_dir();
    unsigned n;
    for (n = 1; n < 10000; n++) {
        char *p = put_str(png, d); p = put_str(p, "/opentrace_"); p = put_n4(p, n); p = put_str(p, ".png"); *p = 0;
        p = put_str(cs, d); p = put_str(p, "/opentrace_"); p = put_n4(p, n); p = put_str(p, ".csv"); *p = 0;
        if (os_file_size(png) < 0 && os_file_size(cs) < 0) break;
    }
    if (n >= 10000) return 2;
    char *q = put_str(name, "opentrace_"); q = put_n4(q, n); q = put_str(q, ".png"); *q = 0;
    if (png_write(png)) return 1;
    long fd = os_open(cs, OS_WR_TRUNC, 0644);
    if (fd < 0) return 1;
    int r = write_all(fd, csv, csv_n);
    os_close(fd);
    return r ? 1 : 0;
}

static void usb_done(const char *msg) { u_state = U_IDLE; notice(msg); }

static void usb_start(void)
{
    if (u_state != U_IDLE) { notice("save: busy"); return; }
    ui_snapshot_begin();
    for (int y = 0; y < FB_H; y++) ui_snapshot_row(y, shot + y * FB_W);
    csv_build();
    os_unlink(os_usb_marker());
    u_pid = os_shell_start(os_usb_cmd(0), "/dev/null");
    if (u_pid < 0) { notice("USB: cannot start"); return; }
    u_state = U_MOUNT; u_t = os_now_ms(); u_ok = 0;
    notice("USB: saving ...");
}

static void usb_poll(void)
{
    if (u_state == U_IDLE) return;
    unsigned now = os_now_ms();
    int done = os_shell_done(u_pid);
    if (u_state == U_MOUNT) {
        if (!done && now - u_t < 10000) return;
        if (!done) { os_shell_kill(u_pid); os_shell_done(u_pid); }
        if (os_file_size(os_usb_marker()) < 0) {
            usb_done("no USB stick");
            return;
        }
        char name[24];
        int r = usb_write_files(name);
        char *p = put_str(u_msg, r == 0 ? "saved " : r == 2 ? "USB: no free file number" : "USB: write failed");
        if (r == 0) p = put_str(p, name);
        *p = 0;
        u_ok = r == 0;
        u_pid = os_shell_start(os_usb_cmd(1), "/dev/null");
        u_state = U_UMOUNT; u_t = now;
        if (u_pid < 0) usb_done(u_msg);
        return;
    }
    if (!done && now - u_t < 10000) return;
    if (!done) { os_shell_kill(u_pid); os_shell_done(u_pid); char *p = put_str(u_msg + 0, u_ok ? "saved, unmount timeout: wait before removing" : "USB: write failed"); *p = 0; }
    usb_done(u_msg);
}

int usb_busy(void) { return u_state != U_IDLE; }

static void hz_pzero(void)
{
    int moved = horiz_pos() != 0, hist = hist_view();
    if (moved) horiz_reset();
    if (hist) hist_leave();
    if (hist && moved) notice("back to the live record, position 0");
    else if (hist) notice("back to the live record");
    else if (moved) notice("horizontal position 0: trigger point at the centre");
    else notice("horizontal position is 0: the trigger point is at the centre");
}

/* physical F keys (menu.c phys_fkey): while the help is open they choose its pages: F1..F6 (F0..F5 with UTILITY > F KEYS = rows), F0 closes */
int extras_phys_fkey(int k)
{
    if (help_pg < 0) return 0;
    if (fkey_panel) {
        if (k == 0) help_pg = -1;
        else if (k - 1 < NHELP) help_pg = k - 1;
    } else if (k < NHELP) help_pg = k;
    return 1;
}

int extras_key(int idx)
{
    switch (idx) {
    case K_HELP: help_pg = help_pg < 0 ? 0 : -1; if (help_pg >= 0) menu_page = -1; return 1;
    case K_DEFSETUP: key_default(); return 1;
    case K_SAVEUSB: usb_start(); return 1;
    case K_FORCE: force_trig(); return 1;
    case K_PROBE: probe_on = !probe_on; if (!probe_on) pr.valid = 0; return 1;
    case K_HZ_PZERO: hz_pzero(); return 1;
    case K_FN_MZERO: if (help_pg >= 0 || probe_on) { help_pg = -1; probe_on = 0; pr.valid = 0; return 1; } return 0;
    case 11: case 12: case 13: case 14: case 15: case 16: case 23: case 24: case 30: case 36: case 42:  /* keys that open a soft key page */
        help_pg = -1; return 0;
    default: break;
    }
    if (idx >= K_FN0 && idx <= K_FN7 && help_pg >= 0) {
        if (idx < NHELP) help_pg = idx;
        return 1;
    }
    return 0;
}

void extras_poll(void)
{
    usb_poll();
    force_poll();
    probe_poll();
    if (ds_armed && os_now_ms() - ds_t > 3000) ds_armed = 0;
}

/* Gated writer for the analog front end (position DACs, relays, gain, divider). The analog stage is controlled ONLY on a scope started with
 * -K (cold start: otd writes the whole front end itself from the calibration file). In the default boot (the original program first, then otd)
 * the writer stays closed and otd never writes the analog stage. The writer is open only when ALL hold:
 *   - the cold start of this run succeeded (afe_live)
 *   - for the position DAC link ops 1 / 2 additionally: the file analog.enable exists (/own/ui/analog.enable)
 *   - no fault is latched (a fault needs a restart)
 * Every refusal is counted and has its own reason code. Limits: a position code may differ from the cold-start value by at most AFE_MAX_DELTA,
 * AFE_MIN_GAP_MS between writes, AFE_MAX_WRITES writes per start. A DAC word is written as data word, then command word 0x0030. */
#include "otd.h"
#include "profile.h"
#include "hw.h"

#define AFE_MAX_DELTA 300
#define AFE_MIN_GAP_MS 50
#define AFE_MAX_WRITES 200

static const unsigned pos_reg[2] = {0x24, 0x20};            /* CH1, CH2 position DAC data word (command word = reg + 1) */
static int afe_live, fault;
static unsigned base[2], last_code[2], nwrites, nrefused, last_reason, last_ms;
static unsigned short sh[0x50];                             /* what the analog stage holds: every write of this file */

static int enabled(void)
{
    long fd = os_open(os_ui_path(4), OS_RDONLY, 0);
    if (fd < 0) return 0;
    os_close(fd);
    return 1;
}

/* write the position DAC of channel ch with an absolute code; 0 ok, else the reason (1 ch, 2 closed, 3 front end not initialised, 4 fault, 5 range, 6 too fast, 7 cap, 8 no hardware) */
int afe_write_pos(int ch, unsigned code)
{
    unsigned now = os_now_ms();
    int why = 0;
    if (ch < 0 || ch > 1) why = 1;
    else if (fault) why = 4;
    else if (!enabled()) why = 2;
    else if (!afe_live) why = 3;
    else if (!hw_ok()) why = 8;
    else if (!prof_analog_ok()) why = 22;
    else if (code > 0xffff || (code > base[ch] ? code - base[ch] : base[ch] - code) > AFE_MAX_DELTA) why = 5;
    else if (nwrites && now - last_ms < AFE_MIN_GAP_MS) why = 6;
    else if (nwrites >= AFE_MAX_WRITES) why = 7;
    if (why) { nrefused++; last_reason = (unsigned)why; return why; }
    hw_wr(pos_reg[ch], code);
    hw_wr(pos_reg[ch] + 1, 0x0030);
    sh[pos_reg[ch]] = (unsigned short)code; sh[pos_reg[ch] + 1] = 0x0030;
    last_code[ch] = code;
    last_ms = now;
    nwrites++;
    return 0;
}

/* same, relative to the position code written by the cold start */
int afe_write_pos_delta(int ch, int delta)
{
    if (ch < 0 || ch > 1 || !afe_live) return afe_write_pos(ch, 0xffffu + 1);
    int c = (int)base[ch] + delta;
    return afe_write_pos(ch, c < 0 ? 0x10000u : (unsigned)c);
}

/* STATUS of the writer: [enabled][front end initialised][fault][writes u16][refused u16][last reason][cold-start CH1 u16][cold-start CH2 u16][now CH1 u16][now CH2 u16][0 u16][0 u16][0 u16]
 * (the last three words are reserved and always 0; the layout is unchanged) */
int afe_status(unsigned char *o)
{
    unsigned char *p = o;
    *p++ = (unsigned char)enabled(); *p++ = (unsigned char)afe_live; *p++ = (unsigned char)fault;
    unsigned w[10] = {nwrites, nrefused, last_reason, base[0], base[1], last_code[0], last_code[1], 0, 0, 0};
    for (int i = 0; i < 10; i++) {
        if (i == 2) { *p++ = (unsigned char)w[i]; continue; }
        *p++ = (unsigned char)w[i]; *p++ = (unsigned char)(w[i] >> 8);
    }
    return (int)(p - o);
}

/* ---------- raw register access for bring-up (link command 0x7d) ----------
 * Any register 0x00..0x4f can be written, but only under these rules. Gate: file raw.enable (/own/ui/raw.enable) plus the cold start of this run (-K).
 * reg 0x40: never both max-sps bits (0x0011), never the self-calibration bits (0x0040, 0x2000) nor 0x8000, >= 10 ms between writes, 400 writes per start.
 * reg 0x41: only targets 0x000 (trigger byte), 0x100 (LED), 0x200 / 0x400 (VGA code <= 0xff). reg 0x42: never bit 1 (internal test signal).
 * 0x43..0x4f: never. Command word of every DAC pair (0x17, 0x19, ...): only 0x0030.
 * A violation of a rule that protects hardware latches a fault: no write is accepted until otd restarts.
 * Reasons: 1 unknown register, 2 gate closed, 3 front end not initialised, 4 fault, 7 cap, 8 no hardware, 9 too fast, 10 bad value (not latched), 11 bad value (latched). */
#define RAW_MAX_R40 400
#define RAW_R40_GAP_MS 10
static unsigned r40_count, r40_ms, raw_writes, raw_refused;

static int raw_enabled(void)
{
    long fd = os_open(os_ui_path(5), OS_RDONLY, 0);
    if (fd < 0) return 0;
    os_close(fd);
    return 1;
}

static int is_dac_cmd(unsigned reg) { return reg == 0x17 || reg == 0x19 || reg == 0x1b || reg == 0x1d || reg == 0x1f || reg == 0x21 || reg == 0x23 || reg == 0x25; }

int afe_raw_write(unsigned reg, unsigned val)
{
    unsigned now = os_now_ms();
    int why = 0;
    if (reg >= 0x50) why = 1;
    else if (fault) why = 4;
    else if (!raw_enabled()) why = 2;
    else if (!afe_live) why = 3;
    else if (!hw_ok()) why = 8;
    else if (!prof_analog_ok()) why = 22;
    else if (val > 0xffff) why = 10;
    else if (reg == 0x40) {
        if ((val & 0x0011) == 0x0011 || (val & 0x2040) || (val & 0x8000)) { fault = 1; why = 11; }
        else if (r40_count >= RAW_MAX_R40) why = 7;
        else if (r40_count && now - r40_ms < RAW_R40_GAP_MS) why = 9;
    } else if (reg == 0x41) {
        unsigned t = val & 0x0700;
        if (val > 0x07ff || t == 0x0300 || t > 0x0400) { fault = 1; why = 11; }                 /* 0x300 and 0x500..0x700: unknown latches */
        else if (t && (val & 0xff) > 0xff) why = 10;
    } else if (reg == 0x42) {
        if (val & 0x0002) { fault = 1; why = 11; }
    } else if (reg >= 0x43) { fault = 1; why = 11; }
    else if (is_dac_cmd(reg)) {
        if (val != 0x0030) why = 10;
    } else if (!(reg <= 0x15 || (reg >= 0x16 && reg <= 0x17) || (reg >= 0x18 && reg <= 0x25) || (reg >= 0x2b && reg <= 0x2e))) why = 1;
    if (why) { raw_refused++; last_reason = (unsigned)why; return why; }
    hw_wr(reg, val);
    sh[reg] = (unsigned short)val;
    if (reg == 0x40) { r40_count++; r40_ms = now; }
    raw_writes++;
    return 0;
}

/* shadow of the analog stage for 0x00..0x4f (160 bytes, little endian) followed by [writes u16][refused u16][fault u8][r40 writes u16] */
int afe_raw_shadow(unsigned char *o)
{
    unsigned char *p = o;
    for (int r = 0; r < 0x50; r++) { *p++ = (unsigned char)sh[r]; *p++ = (unsigned char)(sh[r] >> 8); }
    *p++ = (unsigned char)raw_writes; *p++ = (unsigned char)(raw_writes >> 8);
    *p++ = (unsigned char)raw_refused; *p++ = (unsigned char)(raw_refused >> 8);
    *p++ = (unsigned char)fault;
    *p++ = (unsigned char)r40_count; *p++ = (unsigned char)(r40_count >> 8);
    return (int)(p - o);
}

/* Security warning on the screen for as long as a gate is open (called twice a second): the analog stage can be damaged by wrong writes. */
void afe_warn_poll(void)
{
    if (fault) { ui_set_card("ANALOG WRITER LOCKED (FAULT)", "a rule that protects the hardware was hit", "restart the scope to unlock", 3, 2); return; }
    if (raw_enabled()) ui_set_card("WARNING: RAW REGISTER ACCESS ON", "wrong writes can damage the analog input stage", "lock: delete /own/ui/raw.enable", 3, 2);
    else if (enabled()) ui_set_card("ANALOG WRITER ENABLED", "position DAC writes allowed (limited)", "lock: delete /own/ui/analog.enable", 2, 2);
}

/* ---------- ranges, coupling, bandwidth and position with safe ordering (link command 0x7c, ops 4..10) ----------
 * The state is declared by the cold start (-K). Orders: insert the 1:25 divider relay first, wait, then gain; remove it gain first, wait, then relay;
 * coupling DC <-> GND only through AC; relay bits >= 10 ms apart; a range change of one channel at most every 100 ms; the three most sensitive
 * ranges only with an explicit "allow". Every write goes into a log (op 9). Extra reasons: 12 (unused), 13 not armed (no cold start),
 * 14 calibration file missing or implausible, 15 sensitive range without "allow", 16 range change too fast, 17 relay rate limit, 18 bad parameter.
 *
 * Gate (gate_ok()): only with -K (otd did the cold start itself, afe_live = 1) a change is possible; without -K the writer stays locked.
 * The hardware rules and the relay rate limit always apply.
 *
 * Relay rate limit: at most AFE_MAX_RELAY relay-bit changes in any AFE_RELAY_WINDOW_MS (40 in 10 minutes) over the whole run. It protects the relays
 * from chatter and wear, not from a long session. The -K cold start (16 changes) is not counted. */
#define CAL_SIZE 0x8a20
#define CAL_VERT 0x8894
#define AFE_MAX_RELAY 40
#define AFE_RELAY_WINDOW_MS 600000u
#define AFE_VB_GAP_MS 100
#define AFE_STEP_US 10000
static const unsigned char vga_code[11] = {213, 162, 121, 60, 24, 12, 6, 65, 33, 16, 7};
static const int vmove_k[11] = {1, 2, 4, 8, 20, 40, 80, 8, 16, 32, 80};
static const int vpos_limit[11] = {5000, 2000, 1000, 500, 1000, 500, 250, 2000, 1000, 500, 250};
static const unsigned r40_couple_b[2] = {0x0004, 0x0400}, r40_couple_dc[2] = {0x0080, 0x4000};
static const unsigned r40_bw_off[2] = {0x0008, 0x0800}, r40_div25[2] = {0x0020, 0x1000};
static int cal_zero[2][11];
static float cal_fact[2][11];
static int cal_ok, afe_armed;
static struct { int vb[2], pos[2], couple[2], bw[2]; unsigned vb_ms[2]; } st;
static unsigned relay_total, relay_t[AFE_MAX_RELAY], relay_window_ms = AFE_RELAY_WINDOW_MS;
static int relay_uncounted, afe_live;
static struct { unsigned char reg; unsigned short val; } wlog[96];
static unsigned wlog_n;

/* zoomFactorM1k[2][11] (1/1024) of the calibration file at 0x899c: calibrated counts = raw counts x zoom / 1024 (measured: the position DAC
 * moves the trace by p x 1024 / zoom raw counts). Volts per RAW count = V/div / 25 x zoom / 1024. Without a plausible file (size, all 22
 * values 900..1200) every factor is 1024 (= 1.0). Loaded on first use and with every afe_load_cal. */
#define CAL_ZOOM 0x899c
static unsigned short zoom_q10[2][11];
static int zoom_loaded;
static void zoom_load(void)
{
    zoom_loaded = 1;
    for (int c = 0; c < 2; c++) for (int v = 0; v < 11; v++) zoom_q10[c][v] = 1024;
    const char *path = os_ui_path(6);
    unsigned char b[2 * 11 * 4];
    if (os_file_size(path) != CAL_SIZE || os_read_at(path, CAL_ZOOM, b, sizeof b) != (long)sizeof b) return;
    unsigned z[22];
    for (int i = 0; i < 22; i++) {
        z[i] = (unsigned)b[4 * i] | (unsigned)b[4 * i + 1] << 8 | (unsigned)b[4 * i + 2] << 16 | (unsigned)b[4 * i + 3] << 24;
        if (z[i] < 900 || z[i] > 1200) return;
    }
    for (int i = 0; i < 22; i++) zoom_q10[i / 11][i % 11] = (unsigned short)z[i];
}
unsigned afe_zoom_q10(int ch, int vb)
{
    if (!zoom_loaded) zoom_load();
    if (ch < 0 || ch > 1 || vb < 0 || vb > 10) return 1024;
    return zoom_q10[ch][vb];
}

static void afe_load_cal(void)
{
    zoom_loaded = 0;
    cal_ok = 0;
    const char *path = os_ui_path(6);
    if (os_file_size(path) != CAL_SIZE) return;
    unsigned char b[2 * 11 * 8];
    if (os_read_at(path, CAL_VERT, b, sizeof b) != (long)sizeof b) return;
    for (int c = 0; c < 2; c++)
        for (int v = 0; v < 11; v++) {
            const unsigned char *p = b + (c * 11 + v) * 8;
            int z = (int)((unsigned)p[0] | (unsigned)p[1] << 8 | (unsigned)p[2] << 16 | (unsigned)p[3] << 24);
            unsigned fb = (unsigned)p[4] | (unsigned)p[5] << 8 | (unsigned)p[6] << 16 | (unsigned)p[7] << 24;
            float f;
            __builtin_memcpy(&f, &fb, 4);
            if (z < 28000 || z > 31000 || !(f > 0.5f && f < 2.0f)) return;
            cal_zero[c][v] = z; cal_fact[c][v] = f;
        }
    cal_ok = 1;
}

static void put(unsigned reg, unsigned val, int shadow)
{
    if (!prof_analog_ok()) return;
    hw_wr(reg, val);
    if (shadow) sh[reg] = (unsigned short)val;
    wlog[wlog_n % 96].reg = (unsigned char)reg; wlog[wlog_n % 96].val = (unsigned short)val; wlog_n++;
}
static void untarget(void) { put(0x41, sh[0x41] & ~0x0700u, 1); }
static void settle(void) { os_sleep_us(AFE_STEP_US); otd_beat(); }

/* the window is a test hook (OTD_RELAY_WINDOW_MS, at least 100 ms), the same way as OTD_SETTINGS_MS */
static unsigned relay_window(void)
{
    static int done;
    if (!done) {
        done = 1;
        const char *e = os_getenv("OTD_RELAY_WINDOW_MS");
        if (e && parse_uint(e) >= 100) relay_window_ms = parse_uint(e);
    }
    return relay_window_ms;
}

/* milliseconds until the next relay change is allowed (0 = now) */
static unsigned relay_wait_ms(unsigned now)
{
    if (relay_total < AFE_MAX_RELAY) return 0;
    unsigned age = now - relay_t[relay_total % AFE_MAX_RELAY], w = relay_window();
    return age >= w ? 0 : w - age;
}
unsigned afe_relay_wait_s(void) { return (relay_wait_ms(os_now_ms()) + 999) / 1000; }

static unsigned relay_used(unsigned now)
{
    unsigned n = 0, w = relay_window();
    for (unsigned i = 0; i < AFE_MAX_RELAY && i < relay_total; i++) if (now - relay_t[i] < w) n++;
    return n;
}

static int relay_bit(int bit, int on)
{
    unsigned v = on ? (sh[0x40] | (unsigned)bit) : (sh[0x40] & ~(unsigned)bit);
    if ((v & 0x0011) == 0x0011 || (v & 0xa040)) { fault = 1; return 11; }
    if (v == sh[0x40]) return 0;
    if (!relay_uncounted) {
        unsigned now = os_now_ms();
        if (relay_wait_ms(now)) return 17;
        relay_t[relay_total % AFE_MAX_RELAY] = now ? now : 1;
        relay_total++;
    }
    put(0x40, v, 1);
    untarget();
    settle();
    return 0;
}
static void dac_pair(unsigned reg, int code)
{
    if (code < 0) code = 0;
    if (code > 0xffff) code = 0xffff;
    put(reg, (unsigned)code, 1);
    put(reg + 1, 0x0030, 1);
}
static int pos_code(int ch, int vb, int p)
{
    float c = (float)cal_zero[ch][vb] + (float)vmove_k[vb] * cal_fact[ch][vb] * (float)p;
    return (int)c;
}
static int gate_ok(void)
{
    if (fault) return 4;
    if (!afe_live) return 2;
    if (!hw_ok()) return 8;
    if (!prof_analog_ok()) return 22;
    return 0;
}
int afe_set_vb(int ch, int vb, int allow)
{
    int why = gate_ok();
    if (why) return why;
    if (!afe_armed) return 13;
    if (ch < 0 || ch > 1 || vb < 0 || vb > 10) return 18;
    if (vb < 3 && !allow) return 15;
    unsigned now = os_now_ms();
    if (st.vb_ms[ch] && now - st.vb_ms[ch] < AFE_VB_GAP_MS) return 16;
    int old = st.vb[ch], r;
    if (old >= 7 && vb < 7) {
        put(0x41, (unsigned)vga_code[vb] | (ch ? 0x400u : 0x200u), 0); untarget(); settle();
        if ((r = relay_bit((int)r40_div25[ch], 0))) return r;
    } else if (old < 7 && vb >= 7) {
        if ((r = relay_bit((int)r40_div25[ch], 1))) return r;
        put(0x41, (unsigned)vga_code[vb] | (ch ? 0x400u : 0x200u), 0); untarget(); settle();
    } else if (vb != old) {
        put(0x41, (unsigned)vga_code[vb] | (ch ? 0x400u : 0x200u), 0); untarget(); settle();
    }
    st.vb[ch] = vb; st.vb_ms[ch] = now ? now : 1;
    if (st.pos[ch] > vpos_limit[vb]) st.pos[ch] = vpos_limit[vb];
    if (st.pos[ch] < -vpos_limit[vb]) st.pos[ch] = -vpos_limit[vb];
    dac_pair(pos_reg[ch], pos_code(ch, vb, st.pos[ch]));
    return 0;
}

int afe_set_couple(int ch, int mode)
{
    int why = gate_ok(), r;
    if (why) return why;
    if (!afe_armed) return 13;
    if (ch < 0 || ch > 1 || mode < 0 || mode > 2) return 18;
    while (st.couple[ch] != mode) {
        int cur = st.couple[ch];
        if (cur == 0) { if ((r = relay_bit((int)r40_couple_dc[ch], 0))) return r; st.couple[ch] = 1; }
        else if (cur == 1 && mode == 0) { if ((r = relay_bit((int)r40_couple_dc[ch], 1))) return r; st.couple[ch] = 0; }
        else if (cur == 1) { if ((r = relay_bit((int)r40_couple_b[ch], 0))) return r; st.couple[ch] = 2; }
        else { if ((r = relay_bit((int)r40_couple_b[ch], 1))) return r; st.couple[ch] = 1; }
    }
    return 0;
}

int afe_set_bw(int ch, int on)
{
    int why = gate_ok(), r;
    if (why) return why;
    if (!afe_armed) return 13;
    if (ch < 0 || ch > 1) return 18;
    if ((r = relay_bit((int)r40_bw_off[ch], !on))) return r;
    dac_pair(ch ? 0x1e : 0x1c, on ? 0xed80 : 0xa8c0);
    st.bw[ch] = on ? 1 : 0;
    return 0;
}

int afe_set_pos(int ch, int p)
{
    int why = gate_ok();
    if (why) return why;
    if (!afe_armed) return 13;
    if (ch < 0 || ch > 1) return 18;
    int lim = vpos_limit[st.vb[ch]];
    if (p < -lim || p > lim) return 18;
    st.pos[ch] = p;
    dac_pair(pos_reg[ch], pos_code(ch, st.vb[ch], p));
    return 0;
}

/* ---------- cold start without the original program (op 11) ----------
 * Writes the whole front end from nothing, in a safe order: relay word and trigger byte to 0, then per channel bandwidth limit off, divider
 * (before the gain) if needed, gain code, coupling bit by bit, position DAC at its calibrated zero. Needs: the gate, the calibration file,
 * FPGA design version in register 0x13 (0x81xx), DAC control enabled in register 0, and no earlier cold start unless forced. The three most sensitive
 * ranges are refused. Extra reasons: 19 FPGA not configured, 20 already initialised (force repeats it), 21 DACs not enabled yet, 22 profile forbids the analog stage. */
static int cold(int vb0, int vb1, int couple0, int couple1, int force, int bypass)
{
    if (fault) return 4;
    if (!hw_ok()) return 8;
    if (!prof_analog_ok()) return 22;
    if (afe_live && !force) return 20;
    afe_load_cal();
    if (!cal_ok) return 14;
    int vb[2] = {vb0, vb1}, cp[2] = {couple0, couple1};
    for (int c = 0; c < 2; c++) {
        if (vb[c] >= 0 && vb[c] < 3) return 15;
        if (vb[c] < 0 || vb[c] > 10 || cp[c] < 0 || cp[c] > 2) return 18;
    }
    if ((hw_rd(0x13) & 0xff00) != 0x8100) return 19;
    if (!(hw_r0 & 0x8000)) return 21;
    wlog_n = 0;
    relay_uncounted = bypass;
    sh[0x40] = 0; sh[0x41] = 0;                               /* the trigger DACs (0x18.., 0x22) belong to otd's trigger configuration: not touched here */
    put(0x40, 0, 1); put(0x41, 0, 1); settle();
    for (int c = 0; c < 2; c++) {
        int r;
        if ((r = relay_bit((int)r40_bw_off[c], 1))) return r;
        dac_pair(c ? 0x1e : 0x1c, 0xa8c0);
        if (vb[c] >= 7 && (r = relay_bit((int)r40_div25[c], 1))) return r;
        put(0x41, (unsigned)vga_code[vb[c]] | (c ? 0x400u : 0x200u), 0); untarget(); settle();
        if ((r = relay_bit(c ? 0x0200 : 0x0002, 1))) return r;
        if (cp[c] != 2 && (r = relay_bit((int)r40_couple_b[c], 1))) return r;
        if (cp[c] == 0 && (r = relay_bit((int)r40_couple_dc[c], 1))) return r;
        dac_pair(pos_reg[c], pos_code(c, vb[c], 0));
        st.vb[c] = vb[c]; st.pos[c] = 0; st.couple[c] = cp[c]; st.bw[c] = 0; st.vb_ms[c] = 0;
    }
    sh[0x41] = (unsigned short)((sh[0x41] & ~0x00fcu) | 0x0008u);
    put(0x41, sh[0x41], 1);
    settle();
    afe_live = 1;
    base[0] = last_code[0] = sh[0x24]; base[1] = last_code[1] = sh[0x20];
    afe_armed = 1;
    relay_uncounted = 0;
    return 0;
}

/* link op 11: repeat the cold start; only on a scope started with -K (the first one is done by afe_boot_poll) */
int afe_cold_start(int vb0, int vb1, int couple0, int couple1, int force)
{
    if (!afe_live) return 2;
    return cold(vb0, vb1, couple0, couple1, force, 0);
}

/* Started with "-K vb0,vb1" (no original program): cold start once, as soon as the first trigger configuration has enabled the DACs.
 * The start option replaces the gate file. The result is shown on screen and written to /tmp/otd.cold. */
static int boot_cold, boot_vb0, boot_vb1;
void afe_boot_request(int vb0, int vb1) { boot_cold = 1; boot_vb0 = vb0; boot_vb1 = vb1; }
void afe_boot_poll(void)
{
    static unsigned t0;
    if (!boot_cold || !hw_ok()) return;
    unsigned now = os_now_ms();
    if (!t0) t0 = now;
    if (now - t0 < 500 || !(hw_r0 & 0x8000)) { if (now - t0 > 15000) boot_cold = 0; return; }
    boot_cold = 0;
    int r = cold(boot_vb0, boot_vb1, 0, 0, 1, 1);
    if (r) relay_uncounted = 0;
    char m[40], *q = put_str(m, "cold start result "); q = put_uint(q, (unsigned)r); q = put_str(q, "\n"); *q = 0;
    long fd = os_open(os_ui_path(7), OS_WR_TRUNC, 0644);
    if (fd >= 0) { os_write(fd, m, (long)(q - m)); os_close(fd); }
    if (r) ui_set_card("ANALOG COLD START FAILED", "the front end is not initialised", "restart the scope", 3, 30);
    else ui_set_card("ANALOG COLD START DONE", "front end set by otd, no original program", "ranges and coupling: tools/afe.py", 1, 8);
}

/* op 10: [afe_armed][vb0][vb1][couple0][couple1][bw0][bw1][pos0 i16][pos1 i16][relay changes u16][log entries u16] */
int afe_state(unsigned char *o)
{
    unsigned char *p = o;
    *p++ = (unsigned char)afe_armed;
    for (int c = 0; c < 2; c++) *p++ = (unsigned char)st.vb[c];
    for (int c = 0; c < 2; c++) *p++ = (unsigned char)st.couple[c];
    for (int c = 0; c < 2; c++) *p++ = (unsigned char)st.bw[c];
    for (int c = 0; c < 2; c++) { *p++ = (unsigned char)st.pos[c]; *p++ = (unsigned char)(st.pos[c] >> 8); }
    unsigned ru = relay_used(os_now_ms());
    *p++ = (unsigned char)ru; *p++ = (unsigned char)(ru >> 8);
    *p++ = (unsigned char)wlog_n; *p++ = (unsigned char)(wlog_n >> 8);
    return (int)(p - o);
}

/* op 9: the last up to 64 writes, oldest first, [reg u8][value u16] each */
int afe_log(unsigned char *o)
{
    unsigned n = wlog_n > 64 ? 64 : wlog_n, first = wlog_n - n;
    unsigned char *p = o;
    for (unsigned i = 0; i < n; i++) {
        unsigned k = (first + i) % 96;
        *p++ = wlog[k].reg; *p++ = (unsigned char)wlog[k].val; *p++ = (unsigned char)(wlog[k].val >> 8);
    }
    return (int)(p - o);
}

/* the state for the vertical UI (vert.c) */
void afe_get(struct afe_info *o)
{
    o->armed = afe_armed; o->live = afe_live;
    for (int c = 0; c < 2; c++) { o->vb[c] = st.vb[c]; o->couple[c] = st.couple[c]; o->bw[c] = st.bw[c]; o->pos[c] = st.pos[c]; }
    unsigned now = os_now_ms();
    o->relay_used = relay_used(now);
    o->relay_wait_s = (relay_wait_ms(now) + 999) / 1000;
}

/* 0 if a change would be accepted at all (cold start, fault, armed), else the reason */
int afe_usable(void)
{
    int why = gate_ok();
    if (why) return why;
    return afe_armed ? 0 : 13;
}

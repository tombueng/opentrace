/* otd: the scope's own device service. One program: link (ownd commands + CONFIG/STATUS), acquisition,
 * display (ownui renderer) and sleep mode in a single non-blocking main loop.
 *
 *   otd [-a assetdir] [-t timebase 9..31] [-s sleep_after_s] [-n records, 0 = forever] [-S] [-L auto trigger level] [-l socket]
 *       [-1 src1] [-2 src2] [-d dump.png]                       (-l, -1, -2, -d: host simulation only)
 *   otd -P                                                      only check the device profile (profile.h) and exit: 0 supported, 7 read-only, 8 unknown (boot.sh)
 */
#include "otd.h"
#include "insight.h"
#include "busview.h"
#include "profile.h"

struct record rec;
int rec_new;
unsigned long long frames_total;
unsigned rec_seq;
int sleep_arg, tb_arg;
unsigned wfm_per_s;
unsigned long long perf_us[PF_N];
unsigned perf_cnt[PF_N], perf_max[PF_N];
int armed;
int single_done;
int quit_requested;
int asleep;
unsigned idle_ms;
struct deadtime dead;
const char *otd_socket_path;
const char *otd_src[2];
static const char *dump_path;
static unsigned last_act_ms;

int str_eq(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

unsigned parse_uint(const char *s)
{
    unsigned v = 0;
    for (; *s >= '0' && *s <= '9'; s++) v = v * 10 + (unsigned)(*s - '0');
    return v;
}

void otd_activity(void)
{
    last_act_ms = os_now_ms();
    if (asleep) { asleep = 0; os_backlight(bkl_level); }
}

void otd_beat(void)
{
    static unsigned last;
    unsigned now = os_now_ms();
    if (now - last >= 1000u) { last = now; os_heartbeat(1); }
}

static unsigned long long wait_from_us;                            /* waiting for the trigger since then (0: not waiting) */
void acq_restart(void) { armed = 0; wait_from_us = 0; }

void otd_set_mode(int mode)
{
    cfg.mode = mode;
    if (mode != MODE_STOP) hist_leave();                            /* running or single: live record is back */
    if (mode == MODE_RUN) { hist_live_rearm(); mask_rearm(); }      /* software trigger and mask test watch again after a stop */
    single_done = 0;
    acq_restart();
}

static void sleep_poll(void)
{
    unsigned now = os_now_ms();
    idle_ms = now - last_act_ms;
    if (!asleep && cfg.sleep_after_s && (unsigned long long)idle_ms >= (unsigned long long)cfg.sleep_after_s * 1000ULL) {
        asleep = 1;
        os_backlight(BKL_DIM);
        settings_flush();                                           /* standby: flush pending settings */
    }
}

/* Front panel input (docs/ui/input_latency.md).
 * Status bit 0x20 says a key code waits in register 0x0e. Reading 0x0e consumes the code, so read it only when the bit is set (never blind,
 * never through the link's register read); the acquisition FIFO is not touched. A key that wakes the sleeping display only wakes it.
 *
 * key_drain() moves every waiting code into a ring (with its arrival time) and runs NO handler, so it can be called from anywhere, including
 * the long drawing routines (a quick knob turn delivers hundreds of codes per second). key_pump() then works the ring off at once: the fine
 * knobs (position, level) only sum their steps (panel_key_q) and apply ONE net step per knob (panel_flush), so a reversing turn never overshoots.
 * key_legacy (link 0x6e op 23) selects the unbatched path: 8 codes per pass, only from acq_step, one action per code. */
unsigned key_st[KS_N];
int key_legacy;
#define KQ 512
static unsigned short kq_code[KQ];
static unsigned char kq_inj[KQ];                                     /* 1: injected over the link (key_src_inj) */
int key_src_inj;
static unsigned long long kq_t[KQ];
static unsigned kq_head, kq_n;
static unsigned short inj_code[KQ];
static unsigned long long inj_t[KQ];
static unsigned inj_n;
static unsigned long long last_poll_us;
static unsigned long long show_stamp;                                /* arrival time of the oldest applied code not yet on screen */
#ifdef HOST
extern unsigned long long sim_key_stamp;
#endif

static void ks_hist(unsigned *h, unsigned v, const unsigned *lim, int n) { int i = 0; while (i < n && v >= lim[i]) i++; h[i]++; }

static void key_poll_note(unsigned long long now)
{
    static const unsigned gl[7] = {2000, 5000, 10000, 20000, 50000, 100000, 200000};
    if (last_poll_us) {
        unsigned long long g = now - last_poll_us;
        unsigned g32 = g > 0xFFFFFFFFu ? 0xFFFFFFFFu : (unsigned)g;
        if (g32 > key_st[KS_GAP_MAX_US]) key_st[KS_GAP_MAX_US] = g32;
        ks_hist(&key_st[KS_GAP_H0], g32, gl, 7);
    }
    key_st[KS_POLLS]++;
}

/* one code: injected ones first (link op 22), then the register. Returns 0 when nothing waits. */
static int key_fetch(unsigned *code, unsigned long long *stamp, unsigned long long now, int *inj)
{
    *inj = 0;
    if (inj_n) {
        *inj = 1;
        *code = inj_code[0]; *stamp = inj_t[0];
        for (unsigned i = 1; i < inj_n; i++) { inj_code[i - 1] = inj_code[i]; inj_t[i - 1] = inj_t[i]; }
        inj_n--;
        return 1;
    }
    if (!hw_ok() || !(hw_rd(0x0d) & 0x20)) return 0;
    *code = hw_rd(0x0e);
#ifdef HOST
    *stamp = sim_key_stamp ? sim_key_stamp : now;
#else
    *stamp = last_poll_us ? last_poll_us : now;                      /* real code: arrived after the previous poll (upper bound of its age) */
#endif
    return 1;
}

int key_inject(const unsigned char *p, int n)
{
    int k = 0;
    unsigned long long now = os_now_us();
    for (int i = 0; i + 1 < n && inj_n < KQ; i += 2) { inj_code[inj_n] = (unsigned short)(p[i] | (p[i + 1] << 8)); inj_t[inj_n] = now; inj_n++; k++; }
    key_st[KS_INJ] += (unsigned)k;
    return k;
}

void key_drain(void)
{
    if (key_legacy) return;
    unsigned long long now = os_now_us();
    unsigned code, n = 0;
    unsigned long long st;
    int inj;
    key_poll_note(now);
    while (n < 256 && key_fetch(&code, &st, now, &inj)) {
        n++;
        if (kq_n >= KQ) { key_st[KS_QDROP]++; continue; }
        unsigned i = (kq_head + kq_n) % KQ;
        kq_code[i] = (unsigned short)code; kq_inj[i] = (unsigned char)inj; kq_t[i] = st; kq_n++;
    }
    if (n >= 256) key_st[KS_CAPHIT]++;
    key_st[KS_CODES] += n;
    if (n > key_st[KS_BURST_MAX]) key_st[KS_BURST_MAX] = n;
    if (kq_n > key_st[KS_QMAX]) key_st[KS_QMAX] = kq_n;
    last_poll_us = os_now_us();
}

static void key_apply_one(unsigned code)
{
    int was_asleep = asleep;
    otd_activity();
    key_st[KS_KEYS]++;
    if (!was_asleep) panel_key_q(code);
}

static void key_latency(unsigned long long stamp, unsigned long long now)
{
    static const unsigned ll[6] = {1000, 5000, 10000, 20000, 50000, 100000};
    unsigned d = now > stamp ? (unsigned)(now - stamp) : 0;
    key_st[KS_LAT_N]++; key_st[KS_LAT_SUM_US] += d;
    if (d > key_st[KS_LAT_MAX_US]) key_st[KS_LAT_MAX_US] = d;
    ks_hist(&key_st[KS_LAT_H0], d, ll, 6);
    if (!show_stamp || stamp < show_stamp) show_stamp = stamp;
}

void key_shown(void)
{
    if (!show_stamp) return;
    unsigned long long now = os_now_us();
    unsigned d = now > show_stamp ? (unsigned)(now - show_stamp) : 0;
    key_st[KS_SHOW_N]++; key_st[KS_SHOW_SUM_US] += d;
    if (d > key_st[KS_SHOW_MAX_US]) key_st[KS_SHOW_MAX_US] = d;
    show_stamp = 0;
}

void key_pump(void)
{
    if (key_legacy) return;
    static unsigned long long bst[KQ + 64];
    key_drain();
    if (!kq_n) return;
    unsigned long long t0 = os_now_us();
    unsigned n = kq_n, done = 0;
    while (kq_n && done < n + 64) {                                  /* codes arriving meanwhile are taken too (bounded) */
        unsigned i = kq_head;
        unsigned code = kq_code[i];
        bst[done++] = kq_t[i];
        key_src_inj = kq_inj[i];
        kq_head = (kq_head + 1) % KQ; kq_n--;
        key_apply_one(code);
        key_src_inj = 0;
    }
    panel_flush();
    unsigned long long now = os_now_us();
    for (unsigned i = 0; i < done; i++) key_latency(bst[i], now);   /* arrival -> effect applied */
    unsigned long long dt = now - t0;
    if (dt > key_st[KS_BATCH_MAX_US]) key_st[KS_BATCH_MAX_US] = (unsigned)dt;
    ui_kick();
}

/* key_legacy path: at most 8 codes per call, each acts at once */
static void key_service_legacy(void)
{
    unsigned long long now = os_now_us();
    key_poll_note(now);
    unsigned code; unsigned long long st;
    int n = 0, inj;
    if (inj_n > key_st[KS_QMAX]) key_st[KS_QMAX] = inj_n;            /* pending for this pass (injected codes stand in for the register FIFO) */
    while (n < 8 && key_fetch(&code, &st, now, &inj)) {
        n++;
        key_st[KS_CODES]++;
        int was_asleep = asleep;
        otd_activity();
        key_st[KS_KEYS]++;
        key_src_inj = inj;
        if (!was_asleep) panel_key(code);
        key_src_inj = 0;
        key_latency(st, os_now_us());
    }
    if (n >= 8) key_st[KS_CAPHIT]++;
    if (n > (int)key_st[KS_BURST_MAX]) key_st[KS_BURST_MAX] = (unsigned)n;
    last_poll_us = os_now_us();
}

/* Dead time per record: FIFO read, clear / re-arm, time between completed records (only while acquisition ran without a pause) and the
 * pre-trigger refill (CENTER samples at the sample period) after the re-arm. The FPGA takes no data during read + clear + refill.
 * Moving averages with weight 1/8, microseconds. */
static unsigned last_done_us;
static int chain;
unsigned long long link_last_us;                                   /* time of the last link command (no idle sleep while a host talks to us) */

static unsigned avg8(unsigned avg, unsigned x, int first) { return first ? x : (avg * 7 + x + 4) / 8; }

static void dead_note(unsigned t_done, unsigned t_read, unsigned t_clear)
{
    int first = dead.n == 0;
    unsigned rd = t_read - t_done, cl = t_clear - t_read;
    unsigned long long pre = (unsigned long long)CENTER * sample_period_ns(cfg.tb) / 1000;
    if (rd > 60000000u) rd = 60000000u;
    if (cl > 60000000u) cl = 60000000u;
    if (pre > 4000000000u) pre = 4000000000u;
    dead.pre_us = (unsigned)pre;
    dead.last_read_us = rd;
    dead.last_blind_us = rd + cl + dead.pre_us;
    dead.read_us = avg8(dead.read_us, rd, first);
    dead.clear_us = avg8(dead.clear_us, cl, first);
    dead.blind_us = dead.read_us + dead.clear_us + dead.pre_us;
    if (first || rd < dead.read_min_us) dead.read_min_us = rd;
    if (rd > dead.read_max_us) dead.read_max_us = rd;
    if (chain) {
        unsigned iv = t_done - last_done_us;
        if (iv > 60000000u) iv = 60000000u;
        dead.interval_us = avg8(dead.interval_us, iv, dead.interval_us == 0);
    }
    if (dead.interval_us) {
        dead.rate_x100 = (unsigned)(100000000ULL / dead.interval_us);
        unsigned long long dp = (unsigned long long)dead.blind_us * 1000ULL / dead.interval_us;
        dead.dead_permille = dp > 1000 ? 1000 : (unsigned)dp;
    }
    last_done_us = t_done;
    chain = 1;
    dead.n++;
}

/* One non-blocking step of the acquisition: arm, check the done bit, read a record. Returns 1 if a record arrived. */
static int acq_step(void)
{
    if (!hw_ok()) { os_sleep_us(2000); return 0; }            /* also while the profile check has locked the hardware */
    if (cfg.mode == MODE_STOP || single_done) { wait_from_us = 0; if (key_legacy) key_service_legacy(); os_sleep_us(2000); return 0; }
    if (!armed) { hw_clear_fifo(); armed = 1; chain = 0; }
    unsigned st = hw_rd(0x0d);
    if (key_legacy) key_service_legacy();
    if (!(st & 1)) {
#ifdef HOST
        os_sleep_us(100);
#else
        /* Nothing to read. A slow trigger (nothing for 8 ms) lets the CPU rest; the kernel timer tick is 5 ms, so a sleep costs up to
         * one tick of latency. With faster records, a busy link host or a pending picture, never sleep. */
        unsigned long long n = os_now_us();
        if (!wait_from_us) wait_from_us = n;
        unsigned long long wl = n - wait_from_us;
        unsigned long long limit = dead.interval_us > 45000 ? 8000 : 45000;     /* 12..45 ms trigger spacing: a sleep (up to 5 ms) would delay the re-arm */
        if (wl > limit && n - link_last_us > 200000 && !ui_draw_waiting()) { os_sleep_us(1000); perf_add(PF_IDLE, n); }
#endif
        return 0;
    }
    wait_from_us = 0;
    unsigned t_done = (unsigned)os_now_us();
    hw_read_record(&rec);
    unsigned t_read = (unsigned)os_now_us();
    perf_us[PF_RD] += t_read - t_done; perf_cnt[PF_RD]++;
    hw_clear_fifo();                                                /* also re-arms the FPGA */
    dead_note(t_done, t_read, (unsigned)os_now_us());
    perf_us[PF_CLR] += (unsigned)os_now_us() - t_read; perf_cnt[PF_CLR]++;
    frames_total++;
    rec_seq++;
    rec_new = 1;
    hist_on_record();
    if (cfg.mode == MODE_SINGLE) single_done = 1;
    return 1;
}

static void usage_exit(void) { os_exit(2); }

/* Unknown device: no frame buffer, no FPGA, only the link (STATUS and the profile report say what was found) and the watchdog heartbeat. */
static int link_only_loop(void)
{
    unsigned t_hb = 0;
    otd_activity();
    os_heartbeat(1);
    while (!quit_requested) {
        link_poll();
        unsigned now = os_now_ms();
        if (now - t_hb >= 1000) { t_hb = now; os_heartbeat(1); }
        os_sleep_us(2000);
    }
    os_heartbeat(0);
    return 0;
}

int otd_main(int argc, char **argv)
{
    const char *assets = os_getenv("OTD_ASSETS");
    if (!assets) assets = "/own/ui";
    otd_socket_path = os_getenv("OTD_SOCKET");
    otd_src[0] = os_getenv("OTD_SRC1");
    otd_src[1] = os_getenv("OTD_SRC2");
    dump_path = os_getenv("OTD_DUMP");
    int tb = 14, splash = 0, profile_only = 0, k_asked = 0;
    unsigned sleep_s = SLEEP_DEFAULT_S, max_frames = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] != '-' || !a[1]) usage_exit();
        char o = a[1];
        const char *v = i + 1 < argc ? argv[i + 1] : 0;
        if (o == 'S') { splash = 1; continue; }
        if (o == 'P') { profile_only = 1; hw_check_only = 1; continue; }
        if (o == 'L') { autolevel_on = 1; continue; }
        if (!v) usage_exit();
        i++;
        if (o == 'a') assets = v;
        else if (o == 't') { tb = (int)parse_uint(v); tb_arg = 1; }
        else if (o == 's') { sleep_s = parse_uint(v); sleep_arg = 1; }
        else if (o == 'n') max_frames = parse_uint(v);
        else if (o == 'l') otd_socket_path = v;
        else if (o == '1') otd_src[0] = v;
        else if (o == '2') otd_src[1] = v;
        else if (o == 'd') dump_path = v;
        else if (o == 'K') { int b0 = (int)parse_uint(v); const char *c = v; while (*c && *c != ',') c++; int b1 = *c ? (int)parse_uint(c + 1) : b0; k_asked = 1; afe_boot_request(b0, b1); led_enable(); }
        else usage_exit();
    }

    prof_detect();                                                  /* identify the scope (read-only); hardware stays locked until this passes (profile.h) */
#ifdef HOST
    if (hw_init() != 0) { os_log("otd: bad signal source (sine, square, pwm, uart, dc, noise, ringing, gauss, flicker, pwmramp, glitch, spiky, probe, can, i2c, i2cclk [:freq:amp:offset])\n"); os_exit(6); }
#else
    if (hw_init() != 0 && prof.state != PROF_UNKNOWN) os_log("otd: no FPGA, link and display only\n");
#endif
    {
        char m[240], *q = put_str(m, "otd: profile ");
        q = put_str(q, prof_state_name()); q = put_str(q, " ("); q = put_str(q, prof.id[0] ? prof.id : "none"); q = put_str(q, ")");
        if (prof.why[0]) { q = put_str(q, ": "); q = put_str(q, prof.why); }
        q = put_str(q, "\n"); *q = 0;
        os_log(m);
    }
    if (profile_only) os_exit(prof_exit_code());                   /* boot.sh: 0 take over, anything else leaves the original program running */
    if (k_asked && prof_locked()) { os_log("otd: -K refused: the unit does not match its profile (nothing is written)\n"); os_exit(9); }
    if (os_link_open() != 0) { os_log("otd: link not available\n"); os_exit(3); }
    link_init();
    if (hw_ok() && cfg_init(tb) != 0) { os_log("otd: bad timebase\n"); os_exit(4); }
    cfg.sleep_after_s = sleep_s;
    if (prof.state == PROF_UNKNOWN || (prof_locked() && !prof.fb_ok)) return link_only_loop();     /* unknown device or unverified display: only the link answers */
    if (ui_init(assets, splash && !prof_locked()) != 0) { os_log("otd: display assets missing\n"); os_exit(5); }
    ref_init();                                                     /* reference files */
    menu_init();                                                    /* settings.cfg, keys.cfg */
    snd_init();                                                     /* sound task (buzzer) */
    otd_activity();
    os_heartbeat(1);

    unsigned t_fps = os_now_ms(), nframes = 0, t_banner = 0;
    while (!quit_requested) {
        unsigned long long tl = os_now_us(), t1 = tl;
        link_poll();
        perf_add(PF_LINK, t1);
        if (quit_requested) break;
        key_pump();                                                 /* input first */
        t1 = os_now_us();
        sleep_poll();
        autodet_poll();
        hist_poll();
        busview_poll();
        log_poll();
        mask_poll();
        trend_poll();
        afe_boot_poll();
        led_poll();
        snd_poll();
        vert_poll();                                                /* vertical state follows the analog stage; knob targets move one range per step */
        perf_add(PF_POLLS, t1);
        t1 = os_now_us();
        int got = acq_step();
        if (got) perf_add(PF_ACQ, t1);
        key_pump();
        if (got) {
            t1 = os_now_us();
            nframes++;
            if (autoset_running) autoset_step();
            autodet_on_record();
            snd_record();
            ui_new_record(!asleep);
            rec_new = 0;
            perf_add(PF_POST, t1);
            if (max_frames && frames_total >= max_frames) { ui_draw_poll(1); break; }
        }
        if (rec_new) { ui_new_record(!asleep); rec_new = 0; }      /* record taken by the link (0x62) */
        key_pump();
        if (ui_kicked()) { t1 = os_now_us(); ui_tick(!asleep); perf_add(PF_TICK, t1); key_pump(); }       /* input first: a key's picture precedes the trace draw */
        ui_draw_poll(0);
        key_pump();
        unsigned now = os_now_ms();
        if (prof_locked() && now - t_banner >= 4000) { char b[200]; prof_banner(b, sizeof b); notice(b); t_banner = now; }      /* a locked otd says so on screen */
        if (now - t_fps >= 1000) { wfm_per_s = nframes * 1000 / (now - t_fps); nframes = 0; t_fps = now; os_heartbeat(1); }
        t1 = os_now_us();
        ui_tick(!asleep);
        perf_add(PF_TICK, t1);
        key_pump();
        perf_add(PF_LOOP, tl);
        { unsigned pl = (unsigned)(os_now_us() - tl); if (pl > key_st[KS_PASS_MAX_US]) key_st[KS_PASS_MAX_US] = pl; }
    }
    led_quit();
    settings_flush();
    log_flush();
    mask_flush();
    os_heartbeat(0);
    if (asleep) os_backlight(bkl_level);
    if (dump_path) os_fb_dump(dump_path);
    return 0;
}

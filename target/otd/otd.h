/* otd: internal interfaces between link, configuration, UI and the main loop. */
#ifndef OTD_H
#define OTD_H
#include "platform.h"
#include "hw.h"

#define BKL_NORMAL 56            /* default brightness */
#define BKL_DIM 1
#define SLEEP_DEFAULT_S 3600
#define OTD_VERSION "0.2"

/* ---- configuration (config.c) ---- */
enum { MODE_RUN = 0, MODE_STOP = 1, MODE_SINGLE = 2 };
struct cfg {
    int tb;                 /* timebase index 9..31 */
    int slope;              /* 0 rising, 1 falling */
    int level;              /* trigger level in ADC counts (25 per division) */
    unsigned sens;          /* sensitivity DAC 0x22 */
    int autotrig;           /* 1 auto, 0 normal */
    int mode;               /* MODE_* */
    unsigned sleep_after_s; /* 0 = never */
    int trig_type;          /* TRIG_EDGE, TRIG_PULSE or TRIG_OVERTIME (register code in reg 0x00 bits 2..0) */
    int pulse_neg;          /* pulse / overtime: 0 high pulse (positive), 1 low pulse (negative); reg 0x00 bit 4 */
    int pulse_when;         /* pulse: 0 '=', 1 '!=', 2 '>', 3 '<' (reg 0x00 bits 6..5) */
    unsigned pulse_time_ns; /* pulse / overtime time T, PULSE_MIN_NS .. PULSE_MAX_NS */
    unsigned holdoff;       /* trigger hold-off in 10 ns clocks, HOLDOFF_MIN .. HOLDOFF_MAX (registers 0x0a / 0x0b); default 50 = 500 ns */
};
#define HOLDOFF_MIN 10u            /* 100 ns */
#define HOLDOFF_MAX 1000000000u    /* 10 s */
#define HOLDOFF_DEFAULT 50u
int cfg_set_holdoff(unsigned ticks);                    /* 0 ok, 1 out of range (nothing changes), 2 no hardware; writes the hold-off registers only */
unsigned holdoff_step(unsigned ticks, int dir);          /* the next value of the 1-2-5 series (dir > 0 longer, < 0 shorter), clamped to the limits */
struct cfg_saved { unsigned have; int tb, slope, level, autot, type, pneg, pwhen; unsigned sens, ptime, hold; };   /* have: bit 0 tb, 1 slope, 2 level, 3 auto, 4 sens, 5 type, 6 pneg, 7 pwhen, 8 ptime, 9 hold */
void cfg_restore_saved(const struct cfg_saved *s);       /* settings.cfg: time base, trigger and hold-off from the last session (menu.c load_settings) */
enum { TRIG_EDGE = 0, TRIG_PULSE = 1, TRIG_OVERTIME = 4 };
#define PULSE_MIN_NS 20u
#define PULSE_MAX_NS 4000000000u
extern struct cfg cfg;
#define CFG_KEEP8 0xFF
#define CFG_KEEP16 0x7FFF
#define CFG_KEEP_SENS 0xFFFF
#define CFG_KEEP32 0xFFFFFFFFu

unsigned long long tb_ps(int idx);
unsigned sample_period_ns(int idx);
int level_to_dac(int level);
struct trigsel { int type, neg, when; unsigned time_ns; };      /* trigger type and its pulse / overtime parameters */
int cfg_configure(int tb, int slope, int level_valid, int level, int sens_valid, unsigned sens, int autotrig, const struct trigsel *ts);
int cfg_init(int tb);
int cfg_apply_payload(const unsigned char *p, int n);   /* 0x70; returns 0 ok, 1 bad parameter */
int cfg_sens_by_user(void);                             /* 1 when the sensitivity was chosen by hand (menu, CONFIG), 0 while the automatic sensitivity runs */
extern int autolevel_on;
void autolevel_step(void);                              /* move the trigger level to the signal middle when nothing triggers (-L) */
int cfg_status_payload(unsigned char *out);             /* 0x71; returns length */

/* ---- main loop services (main.c) ---- */
extern struct record rec;
extern int rec_new;              /* a new record was stored in rec and is not drawn yet */
extern unsigned long long frames_total;
extern unsigned wfm_per_s;
extern unsigned long long link_last_us;
/* Time accounting of the main loop (link 0x6e op 11): total us, calls and the longest call per section. */
enum { PF_LINK, PF_POLLS, PF_ACQ, PF_POST, PF_LAYERS, PF_SWEEP, PF_TICK, PF_MEAS, PF_INSIGHT, PF_ANN, PF_OVUPD, PF_IDLE, PF_LOOP, PF_T_PRE, PF_T_TOP, PF_T_RIGHT, PF_T_MID, PF_T_COPY, PF_T_SWEEP, PF_T_REAL, PF_RD, PF_CLR, PF_SW_ROWS, PF_SW_WORDS, PF_SW_PX, PF_SW_ER, PF_SW_OV, PF_PL_OCC, PF_PL_ITEMS, PF_PL_PLACE, PF_PL_LINES, PF_ITEMCHK, PF_N };
extern unsigned long long perf_us[PF_N];
extern unsigned perf_cnt[PF_N], perf_max[PF_N];
static inline void perf_add(int k, unsigned long long t0)
{
    unsigned dt = (unsigned)(os_now_us() - t0);
    perf_us[k] += dt; perf_cnt[k]++;
    if (dt > perf_max[k]) perf_max[k] = dt;
}
extern unsigned rec_seq;         /* counts the records (stored in rec) */
extern int armed;
extern int single_done;
extern int quit_requested;
extern int asleep;
extern unsigned idle_ms;
void otd_activity(void);
/* Input path (main.c, docs/ui/input_latency.md): the key register is drained into a ring at every pass of the main loop and from inside the long drawing
 * routines (key_drain: no handler runs there), the ring is worked off at once (key_pump) with one net step per fine knob. Counters: link 0x6e op 21. */
enum { KS_POLLS, KS_CODES, KS_BURST_MAX, KS_QMAX, KS_QDROP, KS_GAP_MAX_US, KS_GAP_H0, KS_GAP_H1, KS_GAP_H2, KS_GAP_H3, KS_GAP_H4, KS_GAP_H5, KS_GAP_H6, KS_GAP_H7,
       KS_LAT_N, KS_LAT_SUM_US, KS_LAT_MAX_US, KS_LAT_H0, KS_LAT_H1, KS_LAT_H2, KS_LAT_H3, KS_LAT_H4, KS_LAT_H5, KS_LAT_H6,
       KS_SHOW_N, KS_SHOW_SUM_US, KS_SHOW_MAX_US, KS_KNOB_CODES, KS_STEPS_IN, KS_STEPS_OUT, KS_FLUSHES, KS_KEYS, KS_INJ, KS_CAPHIT, KS_BATCH_MAX_US, KS_DRAINS_DRAW,
       KS_PASS_MAX_US, KS_N };
extern unsigned key_st[KS_N];
extern int key_legacy;                                  /* 1: unbatched input path (8 codes per pass, one action per code, no kick); for comparison measurements (0x6e op 23) */
void key_drain(void);                                   /* register -> ring; safe to call from anywhere (no handler runs) */
void key_pump(void);                                    /* drain + work off the ring */
void key_shown(void);                                   /* ui_tick: the picture of the applied keys is on the screen (latency count) */
int key_inject(const unsigned char *p, int n);          /* link 0x6e op 22: codes (u16) as if they came from register 0x0e, time stamped */
extern int key_src_inj;                                 /* 1 while the code in work came over the link (op 22), 0 for the register: the pairing question takes no key from the link (pairing.c) */
int ui_kicked(void);                                    /* a key was applied and its picture is not drawn yet (main.c: the tick goes before the trace draw) */
void ui_kick(void);                                     /* a key was applied: the next ui_tick may run at once and the gap stays short for a while */
void otd_beat(void);             /* heartbeat for the watchdog from inside long handlers (at most once per second) */
void acq_restart(void);          /* forget a running acquisition (registers were changed) */
void otd_set_mode(int mode);
extern int sleep_arg;            /* -s given: settings.cfg does not override it */
extern int tb_arg;               /* -t given: the time base of settings.cfg is not restored */

/* ---- dead time (main.c) ---- */
struct deadtime {
    unsigned n;                  /* records measured */
    unsigned read_us, clear_us;  /* FIFO read and FIFO clear / re-arm, moving average (1/8) */
    unsigned interval_us;        /* time between two completed records (done bit seen to done bit seen), moving average */
    unsigned pre_us;             /* refill of the pre-trigger data: CENTER samples x sample period (computed) */
    unsigned blind_us;           /* read + clear + pre-trigger refill: the FPGA takes no data in this time */
    unsigned read_min_us, read_max_us, last_read_us, last_blind_us;
    unsigned rate_x100;          /* records per second x 100 (from interval_us) */
    unsigned dead_permille;      /* blind_us / interval_us in 1/1000 */
};
extern struct deadtime dead;

/* ---- record history, scrubbing and search (history.c) ---- */
#define HIST_N 512               /* records kept in the ring */
struct hmeta {
    unsigned idx, rec_seq, t_ms;                         /* idx: running number of the storage (0-based), rec_seq of the record, device clock */
    unsigned status, count, void_groups, tdc, cnt;
    unsigned pulse_time_ns, period_ns, read_us, blind_us;
    unsigned short sens;
    short level;
    unsigned char tb, slope, autotrig, trig_type, pulse_neg, pulse_when;
    struct vstamp vs;                                    /* range, probe and position the record was taken with (vert.c) */
};
enum { SR_WIDER, SR_NARROWER, SR_GLITCH, SR_RUNT, SR_EDGES, SR_LEVEL, SR_DIFFER, SR_BUS, NSR };   /* SR_BUS: the search condition of the bus view (busview.c), both channels, score = matching events */
void hist_on_record(void);       /* main loop: a record of the acquisition arrived (stores it in run mode) */
void hist_poll(void);            /* main loop: advances a running search */
int hist_count(void);            /* records in the ring */
int hist_view(void);             /* 0 live, else the shown position 1..count (1 = oldest) */
int hist_goto(int pos);          /* 0 = back to the live record, 0xFFFF = newest; 0 ok, 1 bad index, 2 empty. Stops the acquisition. */
int hist_step(int delta);        /* relative move (enters the history at the newest record); same results */
void hist_leave(void);           /* leave the history view, the live record comes back (no change of the run mode) */
void hist_clear(void);
void hist_store_enable(int on);
int hist_store_on(void);
const struct hmeta *hist_meta(int pos);                  /* 0 for a bad position */
const signed char *hist_samples(int pos, int ch);
unsigned hist_age_ms(int pos);   /* age relative to the newest stored record */
unsigned hist_stored_total(void);
unsigned hist_skipped(void);
unsigned hist_stride(void);
unsigned hist_copy_us(void);
unsigned hist_newest_seq(void);
int hist_disp_tb(void);          /* timebase of the shown record (history view) or the configured one */
int hist_hit(int pos, unsigned *score);                  /* search hit flag of a position */
int hist_hits(void);
int hist_best(int *pos, unsigned *score);                /* hit with the largest score (smallest for 'narrower'); 0 if none */
int hist_search_start(int type, int chan, unsigned thr, int incl_cur, int *cur_hit, unsigned *cur_score);   /* 0 ok, 1 bad parameter */
int hist_search_step(unsigned nmax, unsigned budget_us);       /* returns the state: 0 idle, 1 running, 2 done */
int hist_search_state(void);
void hist_search_cancel(void);
void hist_search_progress(unsigned *done, unsigned *total);
int hist_search_type(void);
int hist_search_list(int first, int max, unsigned short *out);  /* 1-based positions of the hits from the first hit index; returns the number */
int hist_search_jump(int dir);   /* 0 next, 1 previous (from the shown position; live counts as behind the newest): shows the hit, returns its position or 0 */
void hist_srch_set_type(int t);  /* menu: type, channel, threshold */
void hist_srch_step_thr(int dir);
int hist_srch_type(void);
int hist_srch_chan(void);
void hist_srch_toggle_chan(void);
unsigned hist_srch_thr(void);
void hist_srch_thr_text(char *out);
const char *hist_srch_name(int type);
struct live_info { int mode, state, type, chan, nth, min_n, nlist; unsigned thr, checked, hits, skipped, elapsed_ms, rate_x100, last_score, cost_us; };
int hist_live_set(int mode, int type, int chan, unsigned thr, int min_n);   /* software trigger: mode 0 off, 1 stop on match, 2 count; 0 ok, 1 bad parameter */
void hist_live_rearm(void);      /* RUN after a stop on match: watch again (counters restart) */
void hist_live_info(struct live_info *o);                /* state 0 off, 1 watching, 2 matched (acquisition stopped) */
const struct hmeta *hist_live_meta(int k, unsigned *score);   /* hit list (last 32 hits, k = 1 oldest); 0 for a bad k */
const signed char *hist_live_samples(int k, int ch);
void hist_live_clear(void);      /* counters and hit list */
void hist_live_cycle(void);      /* menu: off -> stop -> count with the condition of the Search page */
int hist_live_mode(void);
int hist_live_min_n(void);
void hist_live_set_min_n(int n);
void hist_srch_run(void);        /* menu: start with the current settings */
void ui_persist_reset(void);     /* forget the older records of the persistence layers (history view changes the shown record) */
unsigned time_step(unsigned cur, int dir);               /* 1-2-5 series 20 ns .. 1 s */
void hist_mark_fail(int slot, unsigned score);           /* mask test: mark the stored fail record (slot or -1) and append it to the hit list */
const signed char *hist_live_rec(int ch);                /* the live record (also while the history is shown); 0 if there is none */
/* pinned records and the filter (history.c): a pinned record is not overwritten by the ring; positions as above (pinned records that left the ring come first) */
#define PIN_N 32                 /* pinned records in total (ring + pin pool) */
enum { PINR_HIT = 1, PINR_FAIL = 2, PINR_MANUAL = 4 };   /* why a record is pinned: software trigger hit, mask fail, by hand */
enum { HF_ALL, HF_PINNED, HF_HITS, HF_FAILS, HF_N };      /* history filter of the browse keys */
int hist_store_current(void);       /* the record in rec is the newest of the history: stores it now when the stride skipped it; 1 stored (or was), 0 not (store off, view) */
int hist_pin(int pos);           /* 0 = shown record (newest while live), 0xFFFF = newest; 0 ok, 1 bad position, 2 empty. A full quota evicts the oldest non-manual pin */
int hist_unpin(int pos);         /* same positions; 4 = was not pinned */
void hist_unpin_all(void);
int hist_pin_toggle(void);       /* menu / key: pin or unpin the shown (else newest) record; returns 1 if it is pinned now */
int hist_pin_state(int pos);     /* PINR_* bits, 0 = not pinned */
int hist_pin_count(void);
int hist_pool_count(void);       /* pinned records that already left the ring */
unsigned hist_pin_evicted(void);
int hist_pin_list(int first, int max, unsigned short *out);
int hist_auto_pin(void);         /* bit0 software trigger hits, bit1 mask fails (default 3) */
void hist_set_auto_pin(int flags);
int hist_filter(void);
int hist_set_filter(int mode);   /* 0 ok, 1 bad mode */
const char *hist_filter_name(int mode);
int hist_nav(int dir);           /* next (0) / previous (1) record that passes the filter; shows it, returns its position, 0 if none */

/* ---- reference curves (ref.c): R1..R4, each a channel pair of one record with its time base; /own/ref/r1.ref .. r4.ref ---- */
#define REF_N 4
struct ref_info { int used, shown, saved, tb; unsigned period_ns, t_ms; int level, slope; unsigned sens; };
void ref_init(void);                                     /* start: load the files */
int ref_store(int slot, int source);                     /* source 0xFFFF the shown record, 0 the live record, 1.. history position; 0 ok, 1 bad parameter, 2 no record, 5 file not written (RAM only) */
int ref_show(int slot, int on);                          /* 0 ok, 1 bad slot, 2 slot empty */
int ref_clear(int slot);                                 /* also deletes the file; 0 ok, 1 bad slot */
int ref_write(int slot, int flags, int tb, int ch, unsigned off, unsigned n, const unsigned char *data);   /* link: flags bit0 begin (tb), bit1 commit; 0 ok, 1 bad parameter, 2 no transfer, 5 file */
const struct ref_info *ref_get(int slot);                /* 0 for a bad slot */
const signed char *ref_samples(int slot, int ch);        /* 0 if the slot is empty */
int ref_matches(int slot, int tb);                       /* used and recorded at time base tb */
unsigned ref_gen(void);                                  /* changes with every change of a reference (the display rebuilds its layers) */
unsigned ref_used_bits(void);
unsigned ref_shown_bits(void);
void ref_set_shown_bits(unsigned bits);                  /* settings.cfg */
long ref_read(int slot, int ch, unsigned off, unsigned char *buf, unsigned n);   /* bytes copied, -1 bad parameter, -2 empty */
int ref_sel(void);                                       /* menu: selected slot */
void ref_sel_next(void);

/* ---- mask test (mask.c): pass / fail of every new record against the tolerance band around a reference ---- */
struct mask_info {
    int on, state, slot, chan, x, y, action, min_n, max_out, nth, tb_ok;     /* state 0 off, 1 testing, 2 stopped on a fail; chan bit 0 CH1, bit 1 CH2; x counts, y samples; action 0 count, 1 stop, 2 log */
    unsigned pass, fail, skipped, notb, cost_us, last_dev, last_ms, last_seq, rate_permille, last_viol, max_viol;
    unsigned log_rows, log_dropped, log_pending;
};
enum { MA_COUNT, MA_STOP, MA_LOG };
int mask_set(int slot, int chan, int x, int y, int action, int min_n, int max_out);   /* starts the test (counters restart); max_out: samples outside the band a record may have (0..255); 0 ok, 1 bad parameter, 2 slot empty */
void mask_clear(void);
void mask_reset_counters(void);
void mask_info_get(struct mask_info *o);
int mask_check(unsigned *score);                         /* main loop, per record of the run mode: 1 = the record fails */
void mask_fail(int slot, unsigned score);                /* after the store of the fail record: marks, stops, logs */
void mask_poll(void);                                    /* main loop: card, log flush */
void mask_flush(void);                                   /* quit */
void mask_rearm(void);                                   /* RUN after a stop on a fail */
void mask_ref_changed(int slot, int gone);               /* the reference of a slot changed or was cleared */
long mask_log_read(unsigned off, unsigned char *buf, long n, unsigned *total);
void mask_load_kv(const char *key, unsigned v);          /* settings.cfg */
void mask_load_done(void);
void mask_menu(int what);                                /* menu slots of the Mask page */

/* ---- recognition (autodet.c, detect.c) ---- */
extern int detect_hint_on;       /* passive hint on the current timebase (menu Display, AUTO HINT; settings.cfg "hint") */
int autodet_start(void);         /* 0 started, 1 busy, 2 no FPGA; the result comes later as a card (0x73 mechanism) */
void autodet_cancel(void);
void autodet_on_record(void);    /* after every new record of the acquisition */
void autodet_poll(void);         /* every pass of the main loop */
int autodet_state(void);         /* 0 idle, 1 running, 2 found, 3 nothing recognisable, 4 cancelled */
int autodet_step(void);          /* 1-based step of the running scan */
int autodet_steps(void);
int autodet_tb(void);            /* found timebase (state 2), running timebase (state 1) */
int autodet_kind(void);          /* det_kind of the found card */
int autodet_conf(void);          /* its confidence 0..100 */
int autodet_valid(void);
const char *autodet_title(void);
int autodet_hint_live(void);                             /* the hint card is showing (the hint arbiter of guide.c asks) */
const char *autodet_hint_title(void);   /* title of the last passive hint card (empty if none is showing) */

/* ---- link (link.c) ---- */
void link_init(void);
void link_poll(void);
void link_reply(unsigned head, unsigned cmd, const unsigned char *payload, int n);

/* ---- UI (ui.c) ---- */
/* the voltage scale is per channel and per record (vert.c): vert_uv(c) microvolts per ADC count, 25 counts per division. Default 40000 =
 * range 5 (100 mV/div at the input) with probe 10x (1 V/div) */
#define VERT_DEFAULT_UV 40000
struct meas { unsigned long long f_mhz; int pp_counts; unsigned rms_x100; int shape; int mid; };   /* shape 0 signal, 1 sine, 2 square; mid = centre of the signal in counts */
extern struct meas last_meas[3];     /* the stable values (stat.c), as shown on the cards; [2] = the math channel M */
int ui_init(const char *assetdir, int splash);
/* colour scheme, custom background and the channel of the right column (docs/ui/themes.md); settings.cfg: scheme, bg, rcards */
int ui_scheme_count(void);
const char *ui_scheme_name(int i);
int ui_scheme_get(void);
void ui_set_scheme(int i);
int ui_bg_count(void);                    /* 1 + custom files: index 0 is the default */
const char *ui_bg_name(void);             /* "Default" or the name of the file */
const char *ui_bg_saved(void);            /* "" for the default */
void ui_bg_set(const char *name);         /* "" or an unknown name: default */
void ui_bg_cycle(void);
void ui_set_rcards(int m);                /* 0 CH1 + CH2 (M), 1 CH1, 2 CH2, 3 M */
int ui_rcards_get(void);
void ui_new_record(int draw);   /* build the slots from rec and sweep (draw = 0 only records the sample period) */
void ui_draw_poll(int force);    /* the pending record: trace layers and sweep, at most every 30 ms while running (force: now) */
int ui_draw_waiting(void);       /* a record waits to be drawn */
void ui_tick(int draw);          /* every call: at most every 100 ms: measurements, cards, status */
void measure_rec(int c, struct meas *m);                /* raw measurement of channel c of the current record (the raw samples, no filter) */
int ui_hist_kind(int c);          /* 0 analog, 1 digital, 2 DC; 255 while the histogram popup is closed */
unsigned ui_spec_peak_hz(int c);  /* peak of the spectrum popup in Hz (0 = none or popup closed) */
unsigned ui_spec_cost_us(void);   /* measured time of the last spectrum update of the popup */
void ui_redraw_traces(void);     /* repaint the traces (overlay closed while stopped) */

/* ---- stable measurements (stat.c) ---- */
#define STAT_MAX 80
struct stat { long long v[STAT_MAX]; int n; unsigned miss, pushes; };
struct stat_sum { long long med, mean, spread; };       /* spread: standard-deviation-like, (p90 - p10) / 2.56 */
void stat_clear(struct stat *s);
int stat_push(struct stat *s, int win, int valid, long long v, long long floor_abs, int floor_permille);   /* 1 = jump */
void stat_summary(const long long *v, int n, struct stat_sum *r);
struct mres {                    /* the stable view of one channel */
    int n;                       /* values in the window */
    int f_ok, f_unst;            /* frequency usable / "+-" shown */
    unsigned long long f_mhz;
    unsigned f_ppm;              /* relative spread in ppm */
    int pp_unst;
    unsigned pp_uv, pp_sd_uv, rms_uv;       /* microvolts (clamped to 4e9); the link reports mV, rounded */
    int shape, shape_pct;
    unsigned jumps;              /* signal changes detected so far */
    unsigned have;               /* bit 0 frequency, 1 pk-pk, 2 rms, 3 shape: the value has been accepted (the calm copy: meas_calm; the plain statistics have all four) */
};
void meas_reset(void);
void meas_set_window(int win);
void meas_update(int c, const struct meas *raw);         /* c 0..2 */
const struct mres *meas_get(int c);
const struct mres *meas_calm(int c);                     /* what the screen shows: values only after a stable phase, held until the signal really changes (docs/ui/stable_display.md) */
void meas_set_static(int on);                            /* the shown record stands still (stop, single, history): one complete measurement, no phase of acceptance */
unsigned calm_now(void);                                 /* ms, the clock of the calm gate (the host can run it faster) */
unsigned calm_stable_ms(void);                           /* STABLE_MS */
const char *meas_fmt_freq(char *val, unsigned long long mhz, int sig);    /* value text, returns the unit */
const char *meas_fmt_uv(char *val, unsigned long long uv, unsigned step);   /* uV rounded to step (a power of ten, in uV), written as uV, mV or V; returns the unit */
unsigned meas_step_uv(unsigned long long uv, unsigned cnt_uv);            /* rounding step: three significant digits, never finer than a tenth of a count (cnt_uv, 0 = none) */
unsigned meas_pm_step(unsigned sd_uv);
int meas_sig_digits(unsigned ppm);
char *meas_fmt_pm_freq(char *p, unsigned ppm);          /* "x.x %" (the caller adds the plus-minus sign) */

/* ---- more measurements (measure.c raw, stat.c statistics), cursors and the measurement log (measure.c) ---- */
enum { M_FREQ, M_PKPK, M_SHAPE, M_PERIOD, M_DUTY, M_PWPOS, M_PWNEG, M_RISE, M_FALL, M_OVER, M_MEAN, M_RMS, M_MIN, M_MAX, NMEAS };
#define NMEAS_EXTRA (NMEAS - M_PERIOD)
struct xraw {                    /* the extra measurements of one record of one channel; v: ps (PERIOD, PWPOS, PWNEG, RISE, FALL), permille (DUTY, OVER), uV (MEAN, RMS, MIN, MAX) */
    unsigned valid;              /* bit m: v[m] is valid */
    long long v[NMEAS];
};
struct xres {                    /* the stable view of one measurement (same rules as struct mres) */
    int n, ok, unst, unres;      /* values in the window; usable; "+-" shown; edge faster than 3 sample periods (RISE, FALL) */
    long long v;                 /* median, or the trimmed mean when unst */
    unsigned sd;                 /* spread in the unit of v */
    unsigned ppm;                /* relative spread (time measurements) */
    int have;                    /* the value has been accepted (calm copy); 0 = placeholder "measuring" */
};
extern unsigned char meas_sel[3][3];    /* which measurement each right-column card shows (menu Measure); [2] = the cards of M (menu Math) */
void measure_extra(int c, unsigned period_ns, struct xraw *x);   /* c = 0, 1, 2 (M); the samples come from proc_samples(c) */
int meas_value_uv(int c, int m, long long *v, unsigned *flags, unsigned *spread, unsigned *n);   /* voltages (PK-PK, MEAN, RMS, MIN, MAX) in uV */
int meas_value(int c, int m, long long *v, unsigned *flags, unsigned *spread, unsigned *n);   /* the stable value m of channel c as in the 0x77 table (flags: bit0 usable, bit1 "+-", bit2 unresolved); returns usable */
void xmeas_reset(void);
void xmeas_update(int c, const struct xraw *raw, unsigned period_ns);
const struct xres *xmeas_get(int c, int m);
const struct xres *xmeas_calm(int c, int m);              /* m: M_PERIOD .. M_MAX */
const char *meas_name(int m);                            /* "FREQ", "PK-PK", ... */
const char *meas_fmt_time(char *val, long long ps, int sig);              /* value text, returns the unit */
const char *meas_fmt_signed_uv(char *val, long long uv, unsigned step);   /* with a minus sign */
char *meas_put_signed_uv(char *p, long long uv, unsigned cnt_uv);        /* "+1.00 V", "-20.0 mV" (cnt_uv: scale of the channel, limits the digits) */
int meas_is_volt(int m);                                  /* the measurement is a voltage (PK-PK, MEAN, RMS, MIN, MAX): its values are in uV inside, mV on the link */
long long uv_to_mv(long long uv);                         /* rounded to the nearest mV (halves away from zero) */
char *put_ull(char *p, unsigned long long v);
char *put_ll(char *p, long long v);
/* ---- horizontal position and zoom window of the display (horiz.c): display only, nothing is written to the FPGA ---- */
#define HZ_NZOOM 6               /* zoom x1, x2, x4, x8, x16, x32: window of 3200 / zoom samples */
#define HZ_KEEP_POS 0x7FFF
#define HZ_KEEP_ZOOM 0xFF
int horiz_pos(void);             /* samples the trigger point sits right of the screen centre (positive: the waveform moves right) */
int horiz_zoom(void);            /* 0 .. HZ_NZOOM - 1 */
int horiz_span(void);            /* samples over the grid width */
int horiz_start(void);           /* first visible sample */
void horiz_limits(int *lo, int *hi);   /* range of the position at the present zoom */
int horiz_set(int pos, int zoom);      /* 0 ok, 1 out of range (nothing changes); HZ_KEEP_POS / HZ_KEEP_ZOOM keep a value */
void horiz_step(int dir);        /* one detent of the knob */
void horiz_reset(void);          /* position 0 (the knob press); the zoom stays */
void horiz_zoom_step(int dir);
void horiz_apply(void);          /* every tick: follows the time base, hands the window to the overlay */
unsigned horiz_gen(void);
long long horiz_pos_ns(void);    /* position in ns at the time base of the shown record */
char *horiz_put_time(char *p, long long ns);
char *horiz_put_pos(char *p);
void horiz_load_kv(const char *key, unsigned v);
void horiz_load_done(void);
#define CUR_TMIN (-1600)         /* time cursors: samples from the trigger point, the visible window is 3200 samples (640 columns of 5) */
#define CUR_TMAX 1599
#define CUR_VMIN (-99)           /* voltage cursors: ADC counts, 25 per division */
#define CUR_VMAX 99
struct cur_vals {
    long long dt_ns, t0_ns, t1_ns;
    unsigned long long f_mhz;    /* 1 / dt (0 if dt = 0) */
    long long dv_uv, v0_uv, v1_uv;   /* microvolts at the scale of the shown record, CH1 (the cursors have no channel) */
    int dv_mv, v0_mv, v1_mv;         /* the same rounded to mV (link) */
};
int cursor_on(void);
int cursor_sel(void);            /* 0 T1, 1 T2, 2 V1, 3 V2 */
int cursor_step(void);           /* 0 fine, 1 normal, 2 coarse */
int cursor_t(int k);             /* k = 0, 1: samples from the trigger point */
int cursor_v(int k);             /* counts */
unsigned cursor_gen(void);       /* changes with every change of the cursors (the display repaints) */
void cursor_toggle(void);
void cursor_select_next(void);
void cursor_step_next(void);
void cursor_move(int dir);       /* the selected cursor, one step */
void cursor_reset(void);
int cursor_set(int on, int sel, int t0, int t1, int v0, int v1);          /* on / sel < 0 and t / v = 0x7FFF keep; 0 ok, 1 out of range */
void cursor_values(struct cur_vals *o, unsigned period_ns);
void cursor_text(char *out, int k);                      /* position of cursor k as text: "-1.25 ms" or "+1.00 V" */
void cursor_sample_period(unsigned period_ns);           /* the display tells the sample period of the shown record */
void meas_sel_cycle(int c, int slot);
void meas_sel_step(int c, int slot, int dir);                     /* V0 in the value mode: next / previous measurement */
void meas_sel_default(void);
void meas_sel_fix(void);                                 /* after loading: unique values per channel */
int meas_sel_set(int c, int slot, int m);                /* 0 ok, 1 bad (c 0..2) */

/* measurement log (measure.c): rows of the stable values, written to /own/log/measure.csv in bursts */
struct log_info {
    int running;
    unsigned interval_ms, flush_ms, max_bytes, size, old_size, rows, flushes, rotations, pending, dropped, now_ms;
};
void log_start(void);
void log_stop(void);
void log_clear(void);
void log_poll(void);             /* main loop: samples once per interval, writes every flush interval */
void log_flush(void);            /* writes the pending rows (stop, quit) */
int log_running(void);
void log_info_get(struct log_info *o);
long log_read(int which, unsigned off, unsigned char *buf, long n, unsigned *total);   /* which 0 current file (+ rows not yet written), 1 the rotated one */
void log_set_running_saved(int on);                      /* settings.cfg "log" at start */

/* ---- histogram and spectrum (dsp.c) ---- */
#define HBINS 64
#define NFFT 512
struct hist_res {
    unsigned bin[2][HBINS], maxbin[2];
    int kind[2];                 /* 0 analog, 1 digital (two peaks), 2 DC (one peak) */
    int pk[2][2];                /* bin of the peaks (-1 none): [0] = high / main, [1] = low */
    long long hi_uv[2], lo_uv[2];    /* levels in microvolts at the scale of the shown record (hi = lo for DC) */
};
void hist_compute(struct hist_res *h);
#define SPEC_NPEAKS 5
struct spec_res {
    unsigned char lg[3][NFFT / 2];       /* 16 units per octave (6 dB) of the magnitude, 0..255 (for the plot) */
    unsigned short mag[3][NFFT / 2];     /* linear magnitude of every bin (Hann and rectangle have the same coherent gain: 1 count of a sine = 128 / 2) */
    int top;                             /* largest lg value of all channels */
    int have[3], window;                 /* channel computed; 0 rectangular, 1 Hann */
    unsigned period_ns;
    unsigned long long peak_mhz[3];      /* interpolated frequency of the largest peak (0 = none) */
};
struct spec_peak { unsigned long long f_mhz; int db10, bin, lg; unsigned mag; };   /* db10: 1/10 dB relative to the largest peak (0 or negative) */
struct spec_peaks {
    int n;                               /* 0 .. 5 */
    struct spec_peak p[SPEC_NPEAKS];     /* largest first */
    int thd_ok, harmonics;               /* THD of the 2nd .. 5th harmonic (harmonics = how many were below the Nyquist frequency) */
    unsigned thd_x100;                   /* percent x 100 */
    unsigned long long bin_mhz;          /* width of a bin in mHz */
};
extern int spec_window;                  /* menu Spectrum: 0 rectangular, 1 Hann */
void spec_compute(struct spec_res *s, unsigned period_ns, int window, int chmask);   /* channels of chmask (bit 0 CH1, 1 CH2, 2 M) from proc_samples() */
void spec_peaks(const struct spec_res *s, int c, struct spec_peaks *o);

/* ---- math channel and digital filters (proc.c) ---- */
enum { MO_SUB, MO_ADD, MO_MUL, MO_DIV, MO_DIFF1, MO_DIFF2, MO_INT1, MO_INT2, NMO };
enum { FT_OFF, FT_LP, FT_HP, FT_MED, NFT };
extern int math_on, math_cards, math_detect;     /* M shown; the CH2 cards show M; the recognition analyses M */
const signed char *proc_samples(int c);          /* the view of the shown record: c 0, 1 filtered, 2 = M (0 while M is off) */
unsigned proc_gen(void);                         /* changes with every change of a math or filter setting */
int proc_set_math(int on, int op, int scale, int cards, int det);   /* -1 keeps; scale 0 auto, 1..9 = shift -4..+4; 0 ok, 1 bad parameter */
int proc_set_filter(int c, int type, int n);     /* -1 keeps; n = 2..256 sample periods; 0 ok, 1 bad parameter */
void proc_filter_n_step(int c, int dir);
int math_get_op(void);
int math_get_scale(void);
int proc_math_shift(void);                       /* the shift of the last result: M = intermediate value x 2^shift */
int filter_get_type(int c);
int filter_get_n(int c);
const char *math_op_name(int op);
const char *filter_name(int type);
void proc_detect_pair(const signed char **a, const signed char **b);   /* what the recognition analyses */
int proc_detect_on_math(void);

/* ---- trend of one measurement (trend.c): the last 600 values, one per second ---- */
#define TREND_N 600
struct trend_info { int chan, meas, n, valid_n; long long min, max, mean; unsigned interval_ms, seq, last_ms; };
void trend_poll(void);                           /* main loop: samples once per interval */
int trend_select(int chan, int meas);            /* restarts the ring; 0 ok, 1 bad */
void trend_clear(void);
int trend_chan(void);
int trend_meas(void);
int trend_count(void);                           /* values in the ring (0 .. 600) */
int trend_at(int i, long long *v);               /* i = 0 oldest .. count-1; returns 1 if the value is valid */
void trend_info_get(struct trend_info *o);
unsigned trend_gen(void);                        /* changes with every new value / selection (the popup repaints) */
extern int pop_trend;
void trend_load_kv(const char *key, unsigned v);
int trend_fmt(char *buf, int m, long long v);    /* value text of measurement m; returns the length of the number, the unit follows after a space */


/* ---- menu, keys, settings, autoset (menu.c) ---- */
#define MENU_VAL 28            /* bytes of the value text of a menu slot */
#define NKEYS 49
#define PAGES 25
enum { PG_HORIZ, PG_TRIG, PG_ACQ, PG_DISP, PG_SYS, PG_PULSE, PG_HIST, PG_SEARCH, PG_SWTRIG, PG_CURSOR, PG_MEASURE, PG_LOG, PG_REF, PG_MASK, PG_MATH, PG_FILTER, PG_SPEC, PG_TREND, PG_CH1, PG_CH2, PG_PIN, PG_CTX, PG_CAR, PG_BUS, PG_INTEG };
                                /* PG_PULSE: second trigger page (type), reached by TG-MENU on the trigger page;
                                 * VT-MATH-MENU: PG_MATH -> PG_FILTER -> PG_SPEC -> PG_TREND -> closed;
                                 * MENU-CURSOR: PG_CURSOR -> PG_HIST -> PG_SEARCH -> PG_SWTRIG -> closed; MENU-MEASURE: PG_MEASURE -> PG_LOG -> closed */
extern int menu_page;            /* -1 closed */
extern int menu_rows;            /* rows per menu column = the F keys next to the screen (F1..F5 on the DSO5072P), settings 'menurows' */
extern int menu_cur;             /* V0 cursor: entry number in the open menu, -1 none */
extern int menu_mode;            /* 0 walking through the entries, 1 changing the value of the entry under the cursor */
/* knob menu (carousel, menu.c): all entries of all pages in one list, grouped by page, pinned entries first */
int car_n(void);                                    /* items of the list (section headers and entries) */
int car_focus(void);                                /* the focused item (always an entry) */
int car_info(int k, int *pg, int *e, int *sec, char *label, char *value, int *state, const char **help);   /* item k: 0 gone, 1 header (pg = page, label = its title), 2 entry */
int car_marks(int *start, int *sec, int max);        /* runs of one section in the list (for the strip at the edge of the carousel) */
const char *car_section_help(int pg);
int car_is_pinned(int pg, int e);                   /* the entry is in the pinned list */
int menu_count(void);            /* entries of the open page (highest non-empty entry + 1) */
void menu_key_for(int pg, int e, char *out);   /* "F0", "F3" ...: the key that presses entry e of page pg now (pointer of a tip) */
int menu_page_fill(int pg, int *cap);  /* entries of a page and its capacity */
int menu_rows_eff(void);         /* rows per column: menu_rows, more if the columns would not fit into the picture */
int menu_maxcols(void);          /* columns that fit (UI zoom) */
int menu_per(void);              /* entries per column (balanced over the columns, at most menu_rows) */
int menu_ncols(void);            /* columns of the open page: menu_rows entries each */
extern int menu_focus;           /* slot pressed last, -1 none */
extern unsigned menu_focus_ms;
extern int pop_peaks, spec_src;        /* peak table popup next to the spectrum; its source (0 CH1, 1 CH2, 2 M) */
extern int fkey_panel;                                  /* UTILITY > F KEYS: 1 = F0 is MENU ON/OFF and F1..F7 the rows, 0 = F0..F7 are the rows */
extern int pop_hist, pop_spec, show_cards, persist_k, avg_win, bkl_level;
extern int autoset_running;
/* AUTO mode (auto.c, docs/ui/auto_mode.md); auto_level itself is declared in insight.h */
extern int auto_presses;                                /* AUTOSET presses inside the last 3 s */
extern unsigned auto_touches;                           /* manual changes that ended AUTO */
void auto_touch(void);                                  /* every manual change of position, range, time base, trigger or cursor: AUTO off at once, LED off, one notice */
void auto_key(void);                                    /* the AUTOSET key: off -> 1 LAYOUT -> 2 SETUP -> 3 DETECT -> off */
void auto_set_level(int lv);                            /* link / tests */
void auto_poll(void);                                   /* every pass: DETECT after the autoset, keeping the frame at level 2+ */
int auto_led(unsigned now_ms);                          /* the AUTO LED is lit now (level pattern in steps of 250 ms) */
const char *auto_name(int lv);
char *auto_status(char *p);                             /* "AUTO 2/3 SETUP" for the status bar (nothing while off) */
extern int compare_mode;                                /* ACQUIRE > COMPARE: 0 Off, 1 Faint (25 %), 2 Strong (50 %) */
int ui_toast_info(char *out);                             /* link 0x6e op 25: [channels shown] title 0 line 1 0 line 2 0 */
int ui_card_text(int k, char *out);                       /* the text of card k as drawn: "value|unit|sub" */
unsigned ui_card_changes(void);                           /* card texts that changed while the same measurement stood in the slot */
extern int toast_chan;                                  /* MEASURE > TOAST CH: 0 Auto, 1 CH1, 2 CH2 */
const char *key_name(int idx);
void menu_init(void);                                   /* settings.cfg, keys.cfg */
int led_usable(void);                                   /* the key LEDs can be driven (-K, FPGA, not off, boot animation over) */
int led_pulse_on(void);                                 /* the pulse of the tip pointer is on now: level 2, usable, a pointer is live */
void led_enable(void);                                  /* led.c: key LEDs with PWM dimming and boot animation (only with -K) */
void led_poll(void);
void led_quit(void);
int led_state(int i);                                   /* faded brightness 0..255 of LED i (CH1 CH2 MATH ON STOP RUN V0 order of led.c) */
int led_task(void);                                     /* 1 while the PWM task runs */
extern unsigned led_hz;                                 /* measured PWM slots per second */
extern int led_level;                                   /* 0..4 */
/* snap.c: named setup snapshots A / B (docs/setups.md) */
#define SNAP_E0 6                                       /* Acquire page: SETUP A, SETUP B, SWAP A/B = 6, 7, 8 */
int snap_used(int s);
const char *snap_name(int s);
int snap_current(void);                                 /* the slot last saved or loaded, -1 none */
int snap_differs(int s);                                /* saved, and not the present setup */
void snap_save(int s);
int snap_load(int s);
int snap_swap(void);
int snap_menu_item(int i, const char **label, char *value, int *state);
void snap_menu_press(int i);
void snap_menu_commit(int i);                           /* the click that ends the value mode of SETUP A / B: saves if armed by a right turn */
void snap_menu_step(int i, int dir);
int snap_link(const unsigned char *p, int n, unsigned char *out);       /* link 0x6e op 13 */
char *snap_settings(char *p);
int snap_load_kv(const char *k, unsigned v);
/* sound.c: buzzer (docs/sound.md) */
#define SND_E0 9                                        /* first UTILITY entry of sound.c (SOUND, KEY CLICK, GEIGER = 9..11) */
#define SND_E1 14                                       /* then JINGLE, DIRECT PWM = 14, 15 (12, 13 are scheme and background) */
#define SND_IDX(i) ((i) >= SND_E1 ? (i) - SND_E1 + 3 : (i) - SND_E0)    /* UTILITY entry -> snd_menu_item / snd_menu_step number */
extern int snd_level, snd_click_on, snd_geiger;         /* settings 'sound' 0..3, 'click' 0/1, 'geiger' 0..2 (off, events, every record) */
extern int snd_bus_on;                                  /* settings 'bussound' 0/1: a tone when the bus view locks on a bus ("bus sure") */
extern int v0div;                                       /* settings 'v0div' 4 / 8 / 12 / 16: quadrature codes per V0 step (DISPLAY > V0 SPEED); only the quadrature path of panel_key uses it */
enum { VK_UNK, VK_STEP, VK_CYC, VK_ACT, VK_RO, VK_NO, VK_SNAP };   /* what V0 does with an entry in the value mode: steps both ways, cycles (N-1 forward steps back), action, read only, refused backwards (relay), setup slot */
int menu_probe(int cmd, int pg, int e, unsigned char *out);          /* link 0x6e op 16: test access to the entries and the value mode */
extern int ui_zoom;                                     /* settings 'uizoom' 100 / 125 / 150 (UTILITY > UI ZOOM) */
#define V0SPEED_E 14                                    /* DISPLAY page: V0 SPEED */
#define CMP_E 9                                         /* ACQUIRE page: COMPARE (a page holds at most 16 entries) */
#define TOASTCH_E 7                                     /* MEASURE page: TOAST CH (the toast shows measurements) */
#define UIZOOM_E 12                                     /* DISPLAY page: UI ZOOM, BUS SOUND = 12, 13 */
#define BUSSND_E 13
extern int snd_jingle, snd_direct;                      /* settings 'jingle' 0..2 (off, tones, sample), 'sound_direct' 0/1 */
enum { SND_SEQ_START, SND_SEQ_PIN, SND_SEQ_UNPIN, SND_SEQ_AUTOSET, SND_SEQ_TOUR_ON, SND_SEQ_TOUR_OFF, SND_SEQ_BUS_SURE, SND_SEQ_HIT, SND_SEQ_DEV, SND_NSEQ };
int snd_seq(int id);                                    /* short tone sequence (acknowledgement, jingle); 0 queued */
void snd_bus_sure(void);                                /* "bus sure" tone (setting bussound) */
enum { SND_ST_SURE, SND_ST_HIT, SND_ST_DEV, SND_ST_FAULT, SND_ST_N };
int snd_status(int code);                               /* status tone: bus sure / search hit / golden deviation (setting bussound), bus fault = the double tick (setting geiger); docs/sound.md; 0 queued */
void snd_error(void);                                   /* bus error: double tick */
void snd_jingle_play(void);                             /* the start jingle (per setting) */
void snd_init(void);                                    /* after menu_init: starts the sound task */
void snd_poll(void);
void snd_click(void);                                   /* key click (rate limited, never blocks) */
void snd_glitch(void);                                   /* geiger tick for a glitch (lasting: at most 1 per second after 5) */
void snd_tick(void);                                    /* geiger tick */
void snd_hit_tick(void);                                /* tick of a bus search hit, limited like a lasting event (5 in a row, then 1 per second) */
void snd_alarm(void);
void snd_record(void);                                  /* one acquired record: a tick when 'geiger' = every record */
int snd_play(const signed char *samples, unsigned n, unsigned rate);   /* 8-bit signed samples in the background; 0 started */
int snd_menu_item(int e, const char **label, char *value, int *state);
void snd_menu_step(int e, int dir);
void menu_poll(void);                                   /* menu timeout, notice timeout, autoset watchdog */
void ui_set_card(const char *title, const char *l1, const char *l2, int accent, unsigned ttl_s);   /* 0x73 */
int ui_key(int idx, int remote);                        /* one logic for the front panel and 0x72; 0 ok, 1 unknown */
int lab_active(void);                                   /* knob lab (keys.learn starting with 'l'): bars instead of key actions */
int lab_count(void);
const char *lab_name(int v);
int lab_value(int v);
unsigned lab_age_ms(int v);
const char *lab_knob_name(void);
int afe_write_pos(int ch, unsigned code);               /* gated position DAC write: 0 ok, else the refusal reason */
int afe_write_pos_delta(int ch, int delta);         /* relative to the position code of the cold start */
int afe_status(unsigned char *o);
int afe_raw_write(unsigned reg, unsigned val);          /* bring-up: any analog register through fixed rules, 0 ok, else the reason */
int afe_raw_shadow(unsigned char *o);
int afe_set_vb(int ch, int vb, int allow);
int afe_set_couple(int ch, int mode);
int afe_set_bw(int ch, int on);
int afe_set_pos(int ch, int p);
int afe_cold_start(int vb0, int vb1, int couple0, int couple1, int force);   /* whole front end from nothing, safe order */
void afe_boot_request(int vb0, int vb1);                /* -K: cold start of the front end after start-up */
void afe_boot_poll(void);
int afe_state(unsigned char *o);
int afe_log(unsigned char *o);
void afe_warn_poll(void);                               /* on-screen security warning while a gate file exists */
struct afe_info { int armed, live; int vb[2], couple[2], bw[2], pos[2]; unsigned relay_used, relay_wait_s; };
void afe_get(struct afe_info *o);                       /* what the analog stage holds (valid when armed); live: started with -K and cold start done */
int afe_usable(void);                                   /* 0 or the refusal reason a change would get (locked without -K, fault, not armed) */
unsigned afe_relay_wait_s(void);                        /* seconds until the relay rate limit allows the next relay change (0 = allowed) */

/* ---- vertical operation (vert.c): range, coupling, bandwidth, position, probe, invert, channel on / off; voltage scale ---- */
#define VB_N 11
unsigned vert_uv_of(int ch, int vb, int probe);         /* microvolts per RAW ADC count: V/div x probe / 25 x zoomFactorM1k / 1024 */
unsigned vert_uv_nom(int c);                            /* the same without the zoom (per calibrated count) of the live state: trigger level, position text */
unsigned afe_zoom_q10(int ch, int vb);                  /* analog.c: calibration zoom factor in 1/1024 (1024 without a plausible file) */
unsigned vert_uv(int c);                                /* the scale of the shown record, channel c (0, 1; M = 2 uses CH1) */
int vert_pos(int c);                                    /* zero-volt line of the shown record in the view, RAW counts (position x 1024 / zoom; negated while inverted, 0 for M) */
int vert_vb(int c);                                     /* the live state (what the next record is taken with) */
int vert_probe(int c);                                  /* 0 1x, 1 10x, 2 100x */
int vert_probe_x(int c);
int vert_couple(int c);                                 /* 0 DC, 1 AC, 2 GND */
int vert_bw(int c);                                     /* 1 = bandwidth limit on */
int vert_invert(int c);
int vert_on(int c);
int vert_live_pos(int c);
int vert_live_view_pos(int c);                         /* live position as seen in the view (negated while inverted) */
unsigned vert_div_uv(int c);                            /* volts per division as shown (range x probe), in uV */
unsigned vert_gen(void);                                /* changes with every change of the vertical state (the display repaints) */
void vert_poll(void);                                   /* main loop: follows the analog stage, walks a knob target one range per step */
int vert_skip_record(void);                             /* the record just after a change: do not measure it (1) */
void vert_vb_step(int c, int dir);
void vert_pos_step(int c, int dir);
void trig_follow_position(int c, int dpos);              /* menu.c: the trigger level follows a position change of the trigger channel */
void vert_pos_zero(int c);
const char *vert_fmt_div(char *val, int c);             /* volts per division, value text; returns the unit */
char *vert_fmt_level(char *p, int counts);              /* signed level text "+1.00 V" of CH1 */
const char *vert_couple_name(int c);
const char *vert_probe_name(int c);
int vert_menu_item(int c, int i, const char **label, char *value, int *state);
void vert_menu_press(int c, int i);
char *vert_settings(char *p);                           /* settings.cfg lines */
void vert_load_kv(const char *key, unsigned v);
void proc_invalidate(void);                             /* proc.c: the view must be rebuilt (a vertical setting changed) */
void panel_key(unsigned code);                          /* raw code of register 0x0e (keys.cfg map, log of unknown codes); = panel_key_q + panel_flush */
void panel_key_q(unsigned code);                        /* the same, but the steps of the fine knobs (position, level) are only summed up ... */
void panel_flush(void);                                 /* ... and applied here as ONE net step per knob (docs/ui/input_latency.md) */
int ui_key_n(int idx, int n);                           /* n steps of a fine knob key (PADD / PSUB) at once; the vertical position writes the DAC once */
void vert_batch(int on);                                /* 1: vert_pos_step only sums up, 0: writes the net move of each channel once */
void vert_pos_move(int c, int n);                       /* position of channel c += n counts (clamped at the limit), one write of the front end */
const char *menu_title(void);
int menu_item(int i, const char **label, char *value, int *state);   /* 0 = empty slot; state 0 plain, 1 on, 2 off, 3 info */
void settings_save(void);                               /* marks the settings as changed; the file is written by settings_poll() at most every 5 s */
void settings_poll(void);                               /* main loop: writes settings.cfg if something changed and 5 s have passed since the last write */
void settings_flush(void);                              /* writes at once if something changed (quit, standby) */
unsigned settings_writes(void);                         /* number of file writes since start */
void autoset_start(void);
void autoset_step(void);                                /* after every new record while autoset runs */
void notice(const char *text);                          /* short message at the bottom of the grid */
const char *notice_text(void);
void remote_log(const char *text);                      /* command ticker (remote overlay) */
int ticker_lines(int n, char *text, unsigned *age_ms);  /* newest first; text has 48 bytes per line; returns the number of lines */
int remote_active(void);

/* ---- extra keys (extras.c): HELP, DEFAULT SETUP, SAVE TO USB, FORCE TRIG, PROBE CHECK, HZ-PZERO ---- */
int extras_key(int idx);                                /* 1 = the key was handled here (ui_key returns), 0 = go on with the normal logic */
void extras_poll(void);                                 /* every 100 ms: USB save steps, forced record, probe check analysis */
int extras_phys_fkey(int k);                            /* physical F key k (0..7) while the help is open: 1 = used */
int help_page(void);                                    /* -1 closed, else the page 0 .. help_pages() - 1 */
int help_pages(void);
const char *help_tab_name(int pg);
int help_line(int pg, int i, char *out);                /* text of a line (96 bytes); returns the colour class 0 text, 2 live value, -1 no such line */
int probe_open(void);                                   /* the probe check popup is open */
int probe_state(int *over_pm, int *slope_pm, int *swing, unsigned long long *f_mhz);   /* 0 no 1 kHz signal, 1 flat, 2 over-, 3 undercompensated, 4 overshoot, 5 no complete plateau */
int default_armed(void);                                /* DEFAULT SETUP waits for its confirmation */
int usb_busy(void);
void ui_snapshot_begin(void);                           /* ui.c: the screen as the user sees it, composed from the back buffer (never /dev/fb0) */
int ui_tw_query(int x, int y, int w, int h, int reset);   /* host: pixels written twice with different values in one tick inside the rectangle (docs/ui/paint_order.md); the device: 0 */
void ui_force_redraw(void);                                 /* the next tick composes the whole screen from scratch (reference picture of the paint tests) */
void ui_snapshot_row(int y, unsigned short *row);       /* RGB565 row of 800 pixels */

/* small helpers without libc */
char *put_uint(char *p, unsigned v);
char *put_fixed(char *p, unsigned long long v, int dec);
char *put_str(char *p, const char *s);
char *put_time_ns(char *p, unsigned long long ns);     /* "20 ns", "1.5 us", "40 us", "2 ms", "1 s" */
unsigned parse_uint(const char *s);
int str_eq(const char *a, const char *b);

#endif

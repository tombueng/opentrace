/* Signal integrity of the shown record, per channel, measured automatically and explained (docs/manual/22-signal-integrity.md).
 *   integrity.c       analysis, grades good / ok / poor against a threshold table, the calm gate (3 s, as insight.c), findings, explanation texts, toast, edge stack of the tour
 *   integrity_ui.inc  (included by ui.c) the popup, the card and the tour lens
 * No libc, no floating point, static memory. */
#ifndef OTD_INTEGRITY_H
#define OTD_INTEGRITY_H

/* quantities of one channel. Units: times ps, voltages uV (relative to the zero-volt line for levels), ratios per mille (of the swing unless noted) */
enum intg_qid {
    IQ_RISE,        /* 10-90 % rise time, ps; INTG_UNRES: value is an upper bound */
    IQ_FALL,        /* 90-10 % fall time, ps */
    IQ_SLEW,        /* steepest mean slope of 10-90 %, uV per ns (= mV per us); v2: the slower edge */
    IQ_OVER,        /* overshoot above the final high level, permille of swing; v2 uV; aux: undershoot below the final low level (permille) */
    IQ_UNDER,       /* undershoot below the final low level, permille; v2 uV */
    IQ_RING,        /* ringing: first reversal after the overshoot peak, permille of swing; v2 ring frequency mHz (0 unresolved); aux swings seen; aux2 damping ratio x1000 */
    IQ_SETTLE,      /* settling into +-2 % of the swing, ps; v2 the pulse time it has to fit into (ps) */
    IQ_NOISE,       /* noise rms, uV; v2 pk-pk uV; aux sigma in 1/100 count */
    IQ_SNR,         /* signal to noise ratio, 1/10 dB */
    IQ_JITTER,      /* edge time scatter about the best-fit clock, ps rms; v2 pk-pk ps; aux number of edges; aux2 rms in permille of the period */
    IQ_DUTY,        /* duty cycle, permille; v2 high time ps */
    IQ_HIGH,        /* high level, uV */
    IQ_LOW,         /* low level, uV */
    IQ_DROOP,       /* level change over the pulse, permille of swing (positive = towards the middle); v2 uV; aux 0 high plateau, 1 low plateau */
    IQ_GLITCH,      /* glitches + runts in the record; v2 width of the narrowest glitch ps; aux glitches; aux2 runts; y: worst runt peak permille */
    IQ_CLIP,        /* samples at the rails, permille of the record; aux number of samples */
    IQ_XTALK,       /* pick-up from the other channel, permille of its swing; v2 uV; aux delay of the peak in samples */
    IQ_HUM,         /* mains hum (50 / 60 Hz and the second harmonic), uV peak; v2 frequency mHz; aux permille of max(swing, 1 div) */
    IQ_DC,          /* mean level, uV re zero line */
    IQ_NQ
};
enum { IG_NA, IG_GOOD, IG_OK, IG_BAD };                 /* grades; IG_NA = measured but not graded (or nothing measured) */
enum { INTG_UNRES = 1, INTG_EST = 2, INTG_SINGLE = 4, INTG_UNDER = 8, INTG_NS = 16, INTG_NEVER = 32 };   /* unresolved (upper bound), rough estimate, single event, ring under-sampled, not significant, does not settle */
enum { SC_AUTO, SC_L33, SC_L5, SC_ANALOG, SC_N };       /* signal class: Auto picks from the levels; 3.3 V logic, 5 V logic, analog */
enum { SCI_DIGITAL = 4 };                                /* detected class of a digital signal with other levels (relative thresholds only) */

struct intg_q {
    unsigned char have, grade, flags, pad;
    long long v, v2;
    unsigned unc;                                        /* one sigma in the unit of v */
    int aux, aux2;
    int x0, x1;                                          /* place in 1/16 sample of the record (0 if none) */
    short y, y2;                                         /* place in counts */
};
/* edge profile: the edges of one polarity of several records laid on top of each other at their 50 % crossing (1/4 sample bins). Edges of different records sit at
 * different phases of the sample clock, so the average resolves what one record cannot (an edge of 2 samples, the true height of an overshoot). */
#define IP_PRE 48
#define IP_POST 160
#define IP_B (4 * (IP_PRE + IP_POST))
struct intg_prof { int n, recs; int cnt[IP_B]; long long sum[IP_B]; };
void intg_prof_reset(struct intg_prof *p);

/* what the profile says (the markers of the tour lens) */
struct intg_pm { int tr16, unres, multi, occ, over, over_t16, ring_a, nsw, half16, zeta, ring0_t16, ring1_t16, settle16, never, F, sig_eff, x10_16, x90_16, x50_16, L0, b10, b50, b90, bpk; };
int intg_prof_measure(const struct intg_prof *pr, int d, int pre100, int sw, int sigma100, struct intg_pm *o);

/* plateau glitches of one record (not at an edge): delay after the preceding edge, width, height */
#define IG_MAXGL 6
struct intg_gl { long long delay_ps, width_ps; int amp_c, dir, x16; };

struct intg_chan {
    int valid, cls, digital, flat, grade;                /* cls: SC_L33 / SC_L5 / SC_ANALOG / SCI_DIGITAL (detected); grade: worst of the graded quantities, IG_NA if nothing */
    int lo, hi, pp, mean, pos;                           /* counts */
    int nedges, period_samples16;                        /* edges found; period in 1/16 sample (0 if none) */
    unsigned uvc, period_ns;
    int near_e16[2];                                     /* the rising / falling edge nearest to the trigger point (1/16 sample, 0 = none) */
    int clipped, prof_n[2];                              /* edges in the profile that the edge values come from */
    int ngl; struct intg_gl gl[IG_MAXGL];                /* plateau glitches of this record */
    struct intg_q q[IQ_NQ];
};

/* findings: what the popup explains (one block per type) */
enum { FD_RING, FD_OVER, FD_SLOW, FD_NOISE, FD_JITTER, FD_CLIP, FD_DROOP, FD_GLITCH, FD_XTALK, FD_HUM, FD_DUTY, FD_N };
struct intg_find { unsigned char type, ch, grade, q; };      /* q: the main quantity */
#define INTG_MAXF 24

/* the pure analysis of one record of one channel (no calm gate): used by the calm layer, the link and the unit harness. s: the record, a0 / a1: the window, center: the
 * trigger point, other: the other channel (0 if none) for crosstalk. */
struct intg_in {
    const signed char *s, *other;
    int a0, a1, center;
    unsigned period_ns, uvc, uvc_other;
    int pos;
    int cls_override;                                    /* SC_AUTO .. SC_ANALOG */
    int other_pp;                                        /* counts: swing of the other channel (0 = measure it) */
    struct intg_prof *prof[2];                           /* accumulators of the rising and the falling edge (0: a private one, used for this record only) */
    int want_hum;                                        /* 1: also look for mains hum (costs a few ms; the live layer asks once per 2 s) */
};
void intg_analyze(const struct intg_in *in, struct intg_chan *out);

/* the live layer (calm gate over analyses of the shown records) */
void intg_reset(void);
void intg_on_record(int still);
const struct intg_chan *intg_get(int ch);                /* what the screen may show (calm) */
unsigned intg_gen(void);                                 /* changes whenever the calm result changed */
int intg_findings(struct intg_find *out, int max);       /* the calm findings, worst first (poor, then ok, then good), then channel, then type */
const char *intg_grade_name(int g);
const char *intg_find_name(int type);
extern int intg_on;                                      /* settings "intg": measure at all (default 1) */
extern int intg_toast;                                   /* settings "intgtoast": 0 off, 1 only poor, 2 all (default 1) */
extern int intg_class;                                   /* settings "intgcls": SC_AUTO .. SC_ANALOG */
extern int tour_text;                                    /* settings "tourtext": 0 off, 1 short, 2 full (default 2) */
extern int tour_speed;                                   /* settings "tourspd": 0 slow, 1 normal, 2 fast (default 1) */
int intg_load_kv(const char *key, unsigned v);
char *intg_settings(char *p);
unsigned intg_cost_us(void);
unsigned intg_cost_max_us(void);

/* explanation: four blocks of text for one finding */
struct intg_text {
    char title[40], what[160], values[200], rating[200], todo[3][120];
    int grade, ntodo, type, ch;
};
int intg_explain(const struct intg_chan *c, const struct intg_find *f, struct intg_text *t);
/* the popup state (opened by the menu, F1 or the tour) */
int intg_popup_open(int index);                          /* index into intg_findings() (0 = worst); -1 = the worst one; returns 1 when opened */
int intg_popup_open_kind(int ch, int type);              /* the tour: the finding of this channel and type (also a good one); 1 if there is one */
void intg_popup_close(void);
int intg_popup_active(void);
int intg_popup_step(int dir);                            /* V0 turn: previous / next finding */
int intg_popup_index(int *n);
int intg_popup_ch(void);
int intg_popup_type(void);
unsigned intg_popup_gen(void);
void intg_popup_set_tour(int on);                        /* 1: the popup is part of the tour (the tour owns it) */
int intg_popup_in_tour(void);

/* the toast, e.g. "SIGNAL QUALITY: CH1 poor - ringing 38 %", when poor (or ok) and calm; rate limited. Returns 1 when a toast text was produced. */
int intg_toast_poll(unsigned now_ms, char *title, char *l1, char *l2, int *accent);

/* the measurement lens of the tour: the last edges of a channel, their average and the markers of the measurement on it */
#define ES_N 24                                          /* single edges kept */
#define ES_PRE 24                                        /* samples before the crossing */
#define ES_W 96                                          /* samples kept around the crossing (ES_PRE before, the rest after) */
struct intg_lens {
    int ch, dir, n, nsnip, have, sigma100;               /* n: edges in the average; nsnip: single edges in snip[] */
    int frac[ES_N];                                      /* crossing inside the sample ES_PRE of snip[i], 1/16 sample */
    signed char snip[ES_N][ES_W];
    int avg[4 * ES_W];                                   /* the average, counts x 100, 1/4 sample steps, index 0 = ES_PRE samples before the crossing */
    struct intg_pm pm;                                   /* markers: b10 / b50 / b90 / bpk are profile bins (1/4 sample, bin 4 * IP_PRE = the crossing) */
    int jit[16], jit_n, jit_lo16, jit_step16;            /* histogram of the crossing position (jitter) */
    int lo100, hi100;                                    /* the plateau levels of the record, counts x 100 */
};
const struct intg_lens *intg_lens(int ch, int dir);      /* dir 0 rising, 1 falling; 0 if there is nothing */
int intg_summary(const struct intg_chan *c, const struct intg_find *f, char *out);  /* e.g. "ringing 38 %" */
int intg_card_rows(const struct intg_chan *c, int row, char *label, char *value, int *grade);   /* the rows of the integrity card: 1 while there is a row */
int intg_chan_grade(const struct intg_chan *c);
int intg_lens_text(int kind, int ch, int dir, char *out);
void intg_glitch_stats(int ch, unsigned *recs, unsigned *with);   /* plateau glitches: records looked at and records that had one */

/* menu glue: the page INTEGRITY (PG_INTEG) and the entries TOUR TEXT / TOUR SPEED that sit as entries 16 and 17 of the Display page */
int intg_menu_item(int pg, int i, const char **label, char *value, int *state);
int intg_menu_press(int pg, int i);                      /* 1: the menu should close (the popup opens) */
const char *intg_entry_help(int pg, int e);
int tour_lens_info(int *kind, int *ch, int *dir, int *stage, unsigned *ms, unsigned *dur);   /* tour.c: the lens is shown now */

/* link command 0x6e op 40: dump of the calm result for PC tools; layout in docs/host_api.md */
int intg_link(const unsigned char *p, int n, unsigned char *out);

#endif

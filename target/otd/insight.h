/* insight.h: the "what is in this signal" layer of otd (docs/insight_overlay.md).
 *   insight.c  feature finder: per record a list of features {kind, channel, place, value, uncertainty, confidence, stable_ms}
 *   overlay.c  features -> drawing primitives, placement without overlap, lock-in, display-space channel separation, view (zoom)
 *   tour.c     zoom round trip: full -> feature -> full, cyclic through the most important measurements (F1)
 *   tips.c     tips and guidance: context -> one short friendly hint, once per function, badges, settings
 * Geometry never comes from literals here: ui.c fills struct ov_env (screen / grid size, scale, view) and gives text metrics as callbacks. */
#ifndef OTD_INSIGHT_H
#define OTD_INSIGHT_H

/* insight.c */
enum ins_kind {
    IK_PERIOD, IK_FREQ, IK_PKPK, IK_HIGH, IK_LOW, IK_RISE, IK_FALL, IK_OVERSHOOT, IK_DUTY, IK_PULSE_HI, IK_PULSE_LO,
    IK_BURST, IK_GLITCH, IK_BLOCK_START, IK_BLOCK_END, IK_DC, IK_NOISE, IK_CLIP, IK_NKIND
};
/* units of value / unc: IK_PERIOD, RISE, FALL, PULSE_*, GLITCH, BURST: picoseconds; IK_FREQ: millihertz; IK_PKPK, HIGH, LOW, DC, NOISE: microvolts
 * (HIGH / LOW / DC relative to the zero-volt line); IK_OVERSHOOT, DUTY, CLIP: per mille; BLOCK_START / END: no value (x only) */
enum { INF_UNSTABLE = 1, INF_UNRES = 2, INF_ESTIMATE = 4, INF_CLIPPED = 8, INF_SINGLE = 16 };
#define INS_FX 16                /* x0 / x1 are samples of the record in 1/16 sample */
#define INS_MAX 40
struct ins_feat {
    unsigned char kind, ch, conf, flags;     /* conf 0..100 */
    short y, y2;                             /* record counts: where the feature sits vertically (y2: second end, e.g. low level of a pk-pk) */
    int x0, x1;                              /* 1/16 sample of the record */
    long long value;
    unsigned unc;                            /* uncertainty (one sigma) in the unit of value */
    unsigned stable_ms;                      /* how long the value did not change by more than its tolerance */
    unsigned aux;                            /* burst: number of edges; glitch: number of glitches; noise: sigma in 1/10 count */
};
struct ins_chan {
    int valid, flat, digital, clipped, shape;
    int lo, hi, mid, pp;                     /* counts (record units): 0.5 % / 99.5 % percentiles; digital: the plateaus are in lvl_lo / lvl_hi */
    int lvl_lo, lvl_hi;
    int noise_x10;                           /* sigma of the noise in 1/10 count (0 = below 1 count) */
    int mean;                                /* counts */
    int pos;                                 /* zero-volt line of the record (counts) */
    unsigned uvc;                            /* microvolts per count */
    unsigned period_ns;
    int nedges;
};
struct ins_set {
    int n;
    struct ins_feat f[INS_MAX];
    struct ins_chan ch[2];
    unsigned seq;                            /* counts the analyses */
    unsigned t_ms;
};
void insight_reset(void);                    /* forget stability memory (signal change, time base change, ...) */
int insight_all_stable(unsigned ms);         /* at least one feature and all of them unchanged for ms */
void insight_on_record(int still);           /* analyse the shown record (proc_samples); still = record is static: stable at once */
unsigned insight_gen(void);                  /* changes whenever the calm set changed */
const struct ins_set *insight_get(void);
const struct ins_feat *insight_find(int kind, int ch);        /* 0 if there is none */
const char *insight_name(int kind);
unsigned insight_cost_us(void);              /* last analysis */
unsigned insight_cost_max_us(void);
unsigned insight_cost_avg_us(void);          /* moving average */

/* overlay.c */
enum { ANN_OFF, ANN_AUTO, ANN_FULL, ANN_N };
#define ANN_E0 8                     /* first entry of this module on the Display page (menu.c): ANNOTATE, TOUR BADGE, TIPS */
extern int annotate_mode;                    /* menu Display > ANNOTATE (settings.cfg "annot"), default Auto */
extern int auto_level;                       /* AUTO mode (auto.c, docs/ui/auto_mode.md): 0 off, 1 LAYOUT, 2 SETUP, 3 DETECT; CH1 / CH2 display separation needs >= 1 */
#define OV_MAXRES 24
#define OV_MAXPRIM 64
#define OV_TXT 72
struct ov_rect { int x, y, w, h; };
struct ov_env {
    int gx, gy, gw, gh;                      /* the grid on the screen (origin) and its size in pixels */
    int blk;                                 /* placement block (8) */
    int ppc;                                 /* pixels per count (2) */
    int zero_y;                              /* row (grid coordinates) of count 0 at calibration zoom 1 */
    int zq10[3];                             /* calibration zoom per channel in 1/1024 */
    int nsamp, center;                       /* samples of a record, index of the trigger point */
    int ch_on[2];
    const signed char *smp[2];               /* the samples of the shown record */
    int nres;                                /* reserved rectangles (grid coordinates): windows, popups, ticker */
    struct ov_rect res[OV_MAXRES];
    unsigned sig;                            /* changes whenever a setting that moves the picture changes */
    int cursors, hist_view, running;
    unsigned now_ms;
    int (*text_w)(int font, const char *s);  /* text metrics of the renderer */
    int font_s, font_xs, font_l;             /* font numbers of the renderer for labels, small labels and captions */
    int h_s, h_xs, h_l;                      /* text heights in pixels */
    unsigned idle_ms;
    int menu_open;
};
enum { OVP_BUBBLE, OVP_LINE, OVP_ARROW, OVP_BADGE, OVP_CAPTION };
struct ov_prim {
    unsigned char type, col, font, key, prio, dashed;   /* col: 0 CH1, 1 CH2, 2 neutral, 3 accent (info), 4 warn */
    short x, y, w, h;                                   /* bubble / badge / caption: rectangle; line / arrow: from (x, y) to (x + w, y + h), w and h signed */
    char text[OV_TXT];
};
struct ov_state {
    int nprim; struct ov_prim p[OV_MAXPRIM];
    unsigned gen;                            /* changes whenever the primitives changed (the renderer repaints) */
    unsigned plan_ms, plans;                 /* last plan time, number of plans */
    unsigned cost_us, cost_max_us;
    int dropped;                             /* items that found no place in the last plan */
    int overlap_px;                          /* debug: rectangle overlap found by the self check (must be 0) */
    int sep_active;                          /* CH1 and CH2 are separated in the display */
};
struct ov_xl { short ax, ay; unsigned char col, placed; short x, y, w, h; char text[16]; };      /* label with a leader: anchor in, rectangle out (screen pixels) */
int overlay_place_xlabels(struct ov_xl *l, int n, int x0, int y0, int w, int h, const struct ov_rect *taken, int nt, int (*tw)(int, const char *), int font, int th);
void overlay_init(void);
void overlay_update(const struct ov_env *env);                 /* every tick: evaluates, plans (lock-in), rasterises the lines */
void overlay_event(void);                                      /* a knob was turned: plan again at once */
void overlay_knob(int ch);                                     /* vertical position / range of channel ch changed by the user: the separation steps aside for a while */
const struct ov_state *overlay_get(void);
int overlay_row_used(int y);                                    /* the row has line pixels */
const unsigned *overlay_row(int plane, int y);                 /* line layer: bit x of word x / 32; planes 0 CH1, 1 CH2, 2 neutral; 0 if the layer is empty */
int overlay_lines_active(void);
int overlay_line_rows(int *y0, int *y1);                       /* first and last row of the line layer (1 if there are lines) */
unsigned overlay_gen(void);
int overlay_ymap(int c, int y);                                /* display space: row of the raw trace -> row shown (separation / scaling); identity when off */
void overlay_disp_shift(int c, int dy);                        /* display shift in rows of a static record (stop, single, history), set by the position knob (vert.c); no hardware change */
int overlay_disp_dy(int c);
void overlay_disp_clear(void);                                 /* running again: the live trace carries its own position */
unsigned overlay_xform_gen(void);                              /* changes with every change of the display transform */
void overlay_set_full(int start, int span);                    /* the full view: first sample and samples over the grid width (ui.c at start) */
void overlay_view(int *start, int *span);                      /* the visible window of the record (samples); the full view unless the tour zooms */
void overlay_set_view(int start, int span);                    /* tour: zoom window; span <= 0 = full */
unsigned overlay_view_gen(void);
void overlay_badge(int id, const char *text, int col, unsigned ttl_ms);   /* a badge at the right edge (id 1..8); ttl 0 = until overlay_badge_off */
void overlay_badge_off(int id);
int overlay_badge_on(int id);
void overlay_caption(const char *text);                        /* one caption line at the top of the grid (tour); 0 or "" clears */
int overlay_fmt_value(char *out, int kind, long long v, unsigned unc, int with_unc);   /* text of a feature value: "100 us", "10.00 kHz", "1.50 V" */
int overlay_fmt_feature(char *out, const struct ins_feat *f);  /* tour caption of a feature */

/* tour.c */
int tour_available(void);                    /* at least one step can be built from the current features */
int tour_start(void);                        /* 1 started */
void tour_stop(void);
int tour_active(void);
void tour_poll(unsigned now_ms, unsigned idle_ms, int menu_open);   /* every tick: animation, the "F1 > TOUR" badge in idle */
int tour_v0_turn(int dir);                   /* V0 turn during the tour: previous / next feature (1 = used) */
int tour_v0_click(void);                     /* V0 click during the tour: keep the measurement of this step on a card and in the Auto overlay (1 = used) */
int tour_v0_hold(void);                      /* V0 hold during the tour: forget every kept measurement (1 = used) */
int tour_step_index(void);
int tour_steps(void);
int tour_step_kind(int *ch);                 /* the feature kind and channel of the current step (255 when no tour runs) */
int tour_f1(void);                           /* F1 with the menu closed: starts (1) or ends the tour; 0 if the key is not for the tour */
extern int tour_badge_on;                    /* settings.cfg "tourbadge", default 1 */

/* tips.c */
enum { TIP_TOUR, TIP_ANNOTATE, TIP_SEPARATED, TIP_NOISY, TIP_CLIPPED, TIP_SMALL, TIP_BURST, TIP_GLITCH, TIP_TOURDONE, TIP_ZOOM, TIP_MENU, TIP_BUS, TIP_SOUND, TIP_SCHEME, TIP_PINS, TIP_WELCOME, TIP_N };
extern int tips_on;                          /* settings.cfg "tipson", default 1 */
void tips_poll(unsigned now_ms, int idle_ms, int menu_open);   /* every tick: evaluates the context, shows at most one new tip */
void tips_event(int tip);                    /* an event that is a context in itself (tour finished) */
unsigned tips_seen_bits(void);
void tips_reset_seen(void);
int tips_load_kv(const char *key, unsigned v);   /* settings.cfg; 1 = the key was ours */
char *tips_settings(char *p);                /* settings.cfg lines of this module */
const char *tips_text(int tip);
int tips_help_line(int i, char *out);        /* help page "TIPS": line i, returns the colour class (0 text, 1 dim, 2 value) or -1 */
int tips_help_lines(void);
const char *tips_entry_help(int pg, int e);  /* explanation for the menu entries of this module (knob menu), "" if not ours */
void tips_toggle_on(void);
void tips_used(int tip);                     /* the user used the function before the tip came: mark it as seen without showing it */

/* guide.c:
 * Suggestions of the knob menu, "press here ->" targets, the hint arbiter and the measurements kept from the tour. */
#define CAR_SEC_SUG 100                      /* section number of the knob menu section "Suggested" */
#define SUG_MAX 9
enum { SG_CLIP, SG_SMALL, SG_BURST, SG_GLITCH, SG_BUS, SG_NOISE, SG_SETUP, SG_HIT, SG_GOLD, SG_N };
struct sug { signed char pg, e, rule, ch; char why[56]; };
extern int suggest_on;                       /* settings.cfg "suggest": Display > SUGGEST, device default On */
void sug_refresh(unsigned now_ms);           /* recompute the list from the insight features (1 s rate limit) */
void sug_force(void);                        /* recompute now (knob menu opens) */
int sug_n(void);
const struct sug *sug_get(int i);
const char *sug_why(int pg, int e);          /* the reason of a suggested entry, "" if it is none */
int sug_rule_target(int rule, int *pg, int *e);   /* the entry of a rule, 0 if the rule does not hold now */
/* a target is an entry the user is pointed to ("press here ->"): the F tag of its tile blinks, F0 opens its page */
void guide_target_set(int pg, int e, unsigned now_ms, unsigned ttl_ms);
int guide_target(int *pg, int *e);           /* 1 while a target is live */
void guide_target_clear(void);
void guide_target_pressed(int pg, int e);    /* the user pressed this entry: the pointer has done its job */
int guide_blink_page(int pg);                /* blink phase 0 / 1 / 2 while the pointer points into page pg (redraw signature) */
int guide_blink(int pg, int e);              /* 0 not the target, 1 target (dim phase), 2 target (bright phase); changes every 400 ms */
/* hint arbiter: one hint at a time at the right edge; higher priority wins */
enum { HINT_NONE, HINT_TOURBADGE, HINT_TIP, HINT_AUTO, HINT_OFFER };
int hint_winner(void);                       /* the highest live hint system */
int hint_blocked(int owner);                 /* 1 if a hint system of higher priority is live (or the bus view is open) */
/* measurements kept from the tour */
int sub_has(int kind, int ch);
int sub_add(int kind, int ch);               /* 0 new, 1 already kept, -1 not possible; puts the measurement on a card when it has one */
void sub_clear(void);
unsigned sub_mask(int ch);
int guide_load_kv(const char *key, unsigned v);   /* settings.cfg: suggest, sub0, sub1; 1 = ours */
char *guide_settings(char *p);
void guide_dump(unsigned char *out, int *n);      /* link command 0x6e op 7 */

/* glue */
void insight_dump(unsigned char *out, int *n, int max);        /* link command 0x6e: state for tests and telemetry */

#endif

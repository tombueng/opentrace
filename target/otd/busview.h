/* busview.h: bus view of otd (docs/bus_view.md).
 *
 * busdec.c  decoders: a record + the recognition card -> events (no libc, no UI, host testable: busview_host.c)
 * busview.c mode logic (candidate -> sure -> active), cursor, configuration, menu page "Bus"
 * busview_ui.inc  drawing (included by ui.c: it uses the text / fill primitives of ui.c)
 * Times are samples of the shown record (0 .. DET_N - 1), levels are counts. */
#ifndef OTD_BUSVIEW_H
#define OTD_BUSVIEW_H
#include "detect.h"

#define BV_MAXEV 400
#define BV_MAXBIT 1600
#define BV_MAXMSG 128

/* event kinds (bv_ev.kind) */
enum {
    EK_NONE = 0,
    EK_BYTE,                                         /* UART frame: v = byte */
    EK_START, EK_RSTART, EK_ADDR, EK_DATA, EK_STOP,  /* I2C: ADDR v = 7 bit address, FL_READ, FL_NACK; DATA v = byte */
    EK_SPI,                                          /* SPI byte, msg = clock burst */
    EK_CAN_ID, EK_CAN_CTRL, EK_CAN_DATA, EK_CAN_CRC, EK_CAN_ACK, EK_CAN_EOF, EK_CAN_ERR,   /* CAN field events of one frame (msg) */
    EK_OW_RESET, EK_OW_ROM, EK_OW_BYTE,              /* 1-Wire: RESET v = presence length in us (0 none) */
    EK_DMX_BREAK, EK_DMX_SLOT,                       /* DMX: BREAK v = length in us; SLOT idx = slot number (0 = start code), v = value */
    EK_WS_PIX,                                       /* WS2812 / SK6812: v = 0xRRGGBB, bits 24..31 = white of a 4 byte LED, idx = pixel number (WS_FLOAT: not numbered yet) */
    EK_GAP,                                          /* only in the stream: unseen time between two records (v = length in us, 0 = unknown) */
    EK_LIN_BREAK, EK_LIN_SYNC, EK_LIN_PID, EK_LIN_DATA, EK_LIN_CHK,  /* LIN: BREAK v = bits, PID v = protected id byte (FL_ERR: parity), CHK FL_ERR = checksum bad, FL_READ = enhanced */
    EK_MB_ADDR, EK_MB_FUNC, EK_MB_DATA, EK_MB_CRC    /* Modbus RTU: ADDR v = address, FUNC v = function code (bit 7 = exception), DATA bytes, CRC v = lo | hi << 8 (FL_ERR = wrong) */
};
/* CAN FD frames use the CAN events (EK_CAN_*); EK_CAN_CTRL v = data bytes | CTRL_FD | CTRL_BRS | CTRL_ESI, EK_CAN_CRC covers stuff count, CRC and the fixed stuff bits */
#define CTRL_FD 0x100u
#define CTRL_BRS 0x200u
#define CTRL_ESI 0x400u
#define DMX_FLOAT 0xFFFF                                 /* bv_ev.idx of a DMX slot that is not numbered yet (busstream.c numbers it) */
#define WS_FLOAT 0xFFFF                                  /* bv_ev.idx of a WS2812 pixel that is not numbered yet (the tail of a frame in front of the first reset of a record) */
#define WS_MAX 1024                                      /* LEDs of the persistent frame (busstream.c, matrix views) */
/* event flags */
enum { FL_ERR = 1, FL_PAR = 2, FL_FRM = 4, FL_NACK = 8, FL_READ = 16, FL_EXT = 32, FL_RTR = 64, FL_PART = 128 };
/* bit kinds (bv_bit.kind) */
enum { BB_START, BB_DATA, BB_PAR, BB_STOP, BB_ACK, BB_STUFF, BB_SOF, BB_ID, BB_CTRL, BB_CRC, BB_DELIM, BB_EOF, BB_ADDR, BB_RW, BB_PRES, BB_RST };

struct bv_bit {
    int s, e;                    /* cell of the bit; I2C: from the previous SCL fall to this SCL fall */
    int c0;                      /* sampling instant (I2C / SPI: clock edge, 1-Wire / WS2812: end of the low / high part) */
    unsigned char v, kind, idx, fl;
};

struct bv_ev {
    int s, e;                    /* first and last sample (e > s) */
    unsigned v;
    unsigned short msg;          /* message (transaction, frame, burst) this event belongs to */
    unsigned short idx;          /* byte number in the message, slot, pixel */
    unsigned short b0;           /* first bit of this event in bv_model.bit */
    unsigned char kind, flags, lane, nb;
};

struct bv_msg { int s, e, first, n; };     /* span and first event / number of events of a message */

struct bv_model {
    int bus;                     /* det_kind of the bus, 0 = nothing decoded */
    int n_ev, n_bit, n_msg;
    int period_ns;
    unsigned bit_ns;
    int lanes;                   /* 1 or 2 */
    int lane_ch[2];              /* 0 CH1, 1 CH2, 2 difference CH1 - CH2 (raw channel the lane was taken from) */
    int lane_lo[2], lane_hi[2];  /* counts */
    int idle_hi;                 /* UART / CAN / DMX / 1-Wire: the idle (recessive) level is the high one */
    int nbits, par, stop;        /* UART frame format */
    int spi_mode, i2c_swap;
    int nerr;                    /* events with an error flag */
    int trunc;                   /* events or bits were dropped: no room */
    int ok;                      /* the record holds at least one complete, consistent message */
    int dmx_break_us, dmx_mab_us, dmx_n, dmx_have_n;
    int dmx_frame_n;             /* DMX: data slots of a frame that is complete in this record (a break or idle follows), 0 = not seen */
    int dmx_tail_n, dmx_float_n; /* DMX: slots before the first break (numbered backwards from the frame end) / a run in a record without any break (placed by content) */
    struct bv_msg msg[BV_MAXMSG];
    struct bv_ev ev[BV_MAXEV];
    struct bv_bit bit[BV_MAXBIT];
    unsigned char dmx[513], dmx_have[513];    /* last value of every slot seen (live view over many records) */
    int ws_frame_n;              /* WS2812: LEDs of a frame that is complete in this record (a reset in front and behind), 0 = not seen */
    int ws_tail_n, ws_float_n;   /* LEDs in front of the first reset (numbered backwards from the frame end) / a run in a record without any reset */
    int ws_known;                /* LEDs of ws[] that are known */
    unsigned ws[WS_MAX];         /* colour of every LED seen (0xWWRRGGBB): the record itself (decoder) or the persistent frame over many records (stream) */
    unsigned char ws_have[WS_MAX];
};

#define BV_IS_CAN(b) ((b) == DK_CAN || (b) == DK_CANFD)
struct bv_opts { unsigned char spi_lsb, ws_rgb; unsigned short ws_len; };    /* ws_rgb: 0..5 byte order GRB RGB BRG GBR RBG BGR, +6 = 4 bytes per LED (white last); ws_len: LEDs of a frame (0 = learn) */
#define WS_ORDERS 12

int bvd_decode(struct bv_model *m, const signed char *a, const signed char *b, unsigned period_ns, const struct det_card *c, const struct bv_opts *o);
void bvd_recon(const struct bv_model *m, signed char *out0, signed char *out1);   /* ideal curve of both lanes from the events (DET_N samples each) */
int bvd_supported(int kind);
void bvd_diff(const signed char *a, const signed char *b, signed char *out);   /* CH1 - CH2 as one line (lane_ch 2) */
void bvd_recon_error(const struct bv_model *m, const signed char *a, const signed char *b, int *mism, int *tot);   /* host tests */

/* value formatting: radix 0 hex, 1 decimal, 2 ASCII (printable or '.'), 3 binary; digits = number of bits of the value */
char *bv_fmt(char *p, unsigned v, int radix, int nbits);
const char *bv_ow_name(unsigned b);
const char *bv_mb_name(unsigned f);                    /* Modbus function name (READ HOLDING ...), 0 if none */

/* ------- stream over records (busstream.c)
 * Live captures are not gapless (dead time): the events of every decoded record are joined to a stream with absolute times. A new record is aligned
 * with the stream tail only when its head repeats the last events AND its time stamp agrees; otherwise its events are appended behind a gap marker. */
#define BS_MAX 1536
struct bs_item {
    unsigned long long t;        /* start on the stream clock (ns, the wall clock of the device) */
    unsigned dur, v, gmsg;       /* length ns, value, message number in the stream */
    unsigned gap_us;             /* gap > 0: unseen time in front of this item (us), 0 with gap set = unknown */
    unsigned short idx, rec, ev; /* index in the message, record serial (low 16 bits), event number in that record's decode */
    unsigned char kind, flags, gap, open;
    unsigned char dev, hit;      /* DV_* deviation from the golden bus (busgold.c), 1 = the item matches the search condition */
};
struct bs_stream {
    int bus; unsigned period_ns;
    int n, open_n;               /* items, trailing items of a message that the record cut */
    struct bs_item it[BS_MAX];
    unsigned gmsg, recs, dups, gaps, joins, dropped, serial;
    unsigned long long gap_ns, last_org, last_wall_org;   /* origin (sample 0) of the last record on the stream clock / on the wall clock */
    unsigned last_hash;
    int dmx_len;                 /* DMX: data slots of a frame (learned from a complete frame) */
    int dmx_known, dmx_placed;   /* slots seen, slots placed by the break tail / by content */
    int dmx_break_us, dmx_mab_us;   /* the newest break and mark after break */
    unsigned char dmx[513], dmx_have[513];
    unsigned short dmx_rec[513];
    int ws_len;                  /* WS2812: LEDs of a frame (learned from a complete frame, or the configured count) */
    int ws_known, ws_placed;     /* LEDs seen, runs placed by the reset tail */
    unsigned ws[WS_MAX];
    unsigned char ws_have[WS_MAX];
};
extern struct bs_stream bst;
void bst_reset(int bus, unsigned period_ns);
int bst_feed(const struct bv_model *m, unsigned long long end_ns, unsigned raw_hash, unsigned serial, int len_cfg, unsigned tol_ns);   /* len_cfg: DMX slots / WS2812 LEDs of a frame (0 = learn); 1 = the stream changed */
unsigned bst_hash(const signed char *a, const signed char *b);                  /* of the raw samples: a record that comes twice is dropped */
int bst_fill_view(struct bv_model *dm, int first, short *map, unsigned long long *msg_t);   /* display model: stream items [first ..) as events (+ gap markers, EK_GAP); first < 0: the newest ones that fit;
                                                                                             map[event] = stream index, msg_t[msg] = start time; returns the first item used */

/* search and golden bus (busgold.c) */
enum { BQ_OFF = 0, BQ_ADDR, BQ_BYTE, BQ_ID, BQ_ERR, BQ_TEXT, BQ_N };    /* I2C address, data byte, CAN identifier, error (flag / error frame), text (data bytes in a row) */
#define BQ_TEXT_MAX 8
struct bus_query { unsigned char kind, tn; unsigned v; char text[BQ_TEXT_MAX]; };
extern struct bus_query bq;
struct bq_ev { unsigned v, msg; unsigned char kind, flags; };
int bq_ready(void);                                                     /* a condition is set */
int bq_scan(const struct bq_ev *e, int n, int from, unsigned char *hit);   /* marks hit[i] = 1 of the matching events; a text marks all its bytes; counts the matches ending at or after `from` */
int bq_model(const struct bv_model *m, unsigned char *hit);             /* the events of a record (hit[BV_MAXEV]); returns the matches */
int bq_count_model(const struct bv_model *m);
int bq_context(int lo);                                                 /* first stream item of the message of item lo (context of a text) */
int bq_stream(int lo, int from, unsigned long long *last_t);            /* stream items [lo ..): marks bst.it[].hit, returns the new matches (ending at or after from), last_t = the newest one's time */

enum { DV_DIFF = 1, DV_EXTRA = 2, DV_TIME = 4, DV_MISS = 8 };           /* bs_item.dev: other value or flag / not in the reference / start outside the tolerance / events missing behind (last event of the message) */
#define GD_MAX 768
struct gd_item { unsigned t_us, v; unsigned short msg; unsigned char kind, flags; };
struct gd_ref { int bus; unsigned period_ns; int n, nmsg; struct gd_item it[GD_MAX]; unsigned short mfirst[GD_MAX + 1]; };
struct gd_stat { unsigned msgs, okmsgs, devmsgs, diff, extra, miss, time, last_kind, last_v; unsigned char last_what; };
extern struct gd_ref gold;
extern struct gd_stat gds;
extern unsigned char gd_on, gd_tol;
int gd_have(void);
unsigned gd_total(void);                                                /* deviations counted: different + extra + missing + timing */
void gd_reset_counts(int from_start);                                   /* from_start: the whole stream is compared again, else only what comes next */
void gd_clear(void);
int gd_capture(void);                                                   /* the longest gap-free run of complete messages of the stream becomes the reference: events, -1 nothing usable, -2 DMX */
int gd_more(void);                                                      /* gd_compare stopped at its work budget: call it again (busview_poll) */
unsigned gd_compare(void);                                              /* new complete messages of the stream against the reference: the new deviations */
int gd_pack(unsigned char *out, int max);
int gd_unpack(const unsigned char *in, int n);
#define GD_FILE_MAX (12 + GD_MAX * 12 + 4)

/* ------------------------------------------------------------------------------------------------- decoded views (busnode.c)
 * CAN node table (one row per identifier, built from the stream), the layouts of the DMX grid and of the WS2812 matrix, the UART text. No UI, no libc, host testable. */
#define BN_MAX 48
#define BN_DATA 64
struct bn_node {
    unsigned id; unsigned cnt, errs, npair;            /* identifier, frames seen, frames with a bad CRC, intervals measured */
    unsigned long long first_t, last_t, pmin, pmax;    /* stream clock (ns) of the first / newest frame, shortest / longest interval between two frames inside one stretch */
    unsigned long long ever, chg;                      /* bit k: byte k differed from the frame before at least once / in the newest frame */
    unsigned epoch;                                    /* the stretch (no gap marker in between) of the newest frame */
    unsigned char ext, fd, rtr, n, cross, lenchg;      /* frame format, bytes of the newest frame, counted over a gap, the length changed once */
    unsigned char data[BN_DATA];
};
struct bn_tab {
    struct bn_node n[BN_MAX];                          /* sorted by identifier */
    int count;                                         /* rows in use */
    unsigned frames, bad, lost_ids, epoch;             /* complete frames, frames that are no frame (stuff / format error, cut), identifiers that did not fit, gaps passed */
    unsigned next_g;                                   /* first message number of the stream not counted yet */
};
extern struct bn_tab bnt;
void bn_reset(void);
void bn_update(void);                                  /* counts the new complete frames of the stream (bst) */
int bn_irregular(const struct bn_node *x);             /* intervals vary by more than a quarter */
extern const unsigned char bn_ws_grid_w[], bn_ws_grid_h[];   /* WS2812 matrix presets: columns and rows, index 0 = strip */
#define BN_WS_GRIDS 10
int bn_ws_cell(int i, int cols, int rows, int opt, int *cx, int *cy);   /* position of LED i (0 based) in the matrix, 0 = outside */
int bn_ws_color(unsigned v, int *r, int *g, int *b);   /* 0xWWRRGGBB to display colour: the white channel is added */
void bn_dmx_grid(int grid, int *cols, int *rows);
unsigned bn_ramp(int v);                               /* colour of a DMX value 0..255 as 0xRRGGBB */

/* the UART text: tokens of the stream (character, marker of a control character, gap) laid out in lines by a width function (UI) or by columns */
#define BN_TOK_MAX 480
struct bn_tok { short ev; unsigned char kind; short x, w; short line; };       /* kind: 0 character, 1 control marker, 2 gap, 3 error character; ev = event of the display model */
int bn_text_layout(const struct bv_model *dm, const unsigned char *vis, int maxw, int (*cw)(int kind, unsigned v), struct bn_tok *out, int max, int *lines);
const char *bn_ctl_name(unsigned v);                   /* "CR", "LF", "TAB", "NUL" ... of a control character */

/* runtime (busview.c) */
struct bv_geo { int x, y, w, h; };            /* screen rectangle of the view: the renderer takes every size from it */

enum { BVS_OFF = 0, BVS_CAND, BVS_OFFER, BVS_ACTIVE };      /* no bus / seen once / sure, waiting for the user / bus view shown */
#define BV_ZMAX 27
enum { BVK_LEFT = 0, BVK_RIGHT, BVK_CLICK, BVK_HOLD };      /* V0 events while the menu is closed */
enum { BVM_OFF = 0, BVM_OFFER, BVM_AUTO };

struct bv_cfg {                                /* configuration (menu page Bus, settings.cfg "bv*") */
    unsigned char mode;                        /* BVM_*: when a sure bus is found */
    unsigned char radix;                       /* 0 hex, 1 decimal, 2 ASCII, 3 binary */
    unsigned char group;                       /* 0..3: bytes per group 1, 2, 4, 8 */
    unsigned char curve;                       /* 0 real, 1 reconstructed, 2 both */
    unsigned char filter;                      /* 0 all, 1 errors only */
    unsigned char hilite;                      /* 0 none, 1 address / ID, 2 data, 3 errors */
    unsigned char spi_miso;                    /* label of the SPI data line: 0 MOSI, 1 MISO */
    unsigned char sure;                        /* 0..4: 0.5, 1, 1.5, 3, 5 s of consistent records */
    unsigned char ws_rgb, spi_lsb;
    unsigned char layout;                      /* 0 Timeline (the data over the dimmed curve, time true), 1 Table (the stream as rows), 2 the view of the bus: CAN / CAN FD node table, DMX grid, WS2812 matrix, UART text */
    unsigned char dmx_len;                     /* 0 learn the frame length, else 1..5: 512, 256, 128, 64, 32 slots */
    unsigned char join;                        /* 0..2: how exactly the time stamps of two records must agree to join them (0.2, 0.5, 2 ms + 1 % of the record) */
    unsigned char stop_hit;                    /* a hit of the search condition in the stream stops the acquisition (software trigger on the event list) */
    unsigned char dmx_grid;                    /* DMX grid: 0 32 x 16, 1 16 x 16, 2 16 x 32, 3 8 x 64 (columns x rows) */
    unsigned char dmx_num;                     /* DMX grid: 1 = the value in every cell */
    unsigned char ws_grid;                     /* WS2812 matrix: index into bn_ws_grids (0 = strip) */
    unsigned char ws_opt;                      /* WS2812 matrix: bit 0 zigzag, bits 1..2 start corner (0 top left, 1 top right, 2 bottom left, 3 bottom right) */
};
struct bv_ui {
    int state;                                 /* BVS_* */
    int cur;                                   /* selected event of the shown record (Timeline cursor), -1 none */
    int scur;                                  /* selected item of the stream (Table cursor; DMX: slot), -1 none = follow the newest */
    int zoom;                                  /* 0 the decoded span of the record, 1..BV_ZMAX: steps of 1/3 octave towards the cursor event; the last step shows ~24 samples = the bits */
    int frozen;                                /* the model is held (no new records) */
    int stale;                                 /* the last record held no message: the shown data is older */
    int idf_on, idf_val;                       /* identifier / address filter */
    unsigned gen;                              /* changes with everything that changes the picture */
    unsigned cost_us, cost_max_us, nrec, age_ms;
    unsigned feed_us, draw_us, draw_max_us, draws;     /* stream alignment of the last record, last / worst redraw of the view */
    int hist;                                  /* the shown record is a stored one: the view shows that record only */
    int env;                                   /* the selected stream item belongs to a record that left the ring of raw records: 1 + the slot of its min / max envelope, else 0 */
    int bub;                                   /* bubbles (labels with a leader, placed by overlay_place_xlabels) of the last Timeline drawing */
    int env_s;                                 /* sample of that record where the item starts (marker), may lie outside 0 .. DET_N */
    unsigned hits;                             /* hits of the search condition counted in the stream */
    int ncur;                                  /* node table: identifier of the selected row, -1 none */
};
#define ENV_COLS 128                           /* columns of the envelope of a record: DET_N / 128 = about 32 samples each */
struct bv_env {                                /* compressed curve of one record: min and max of every column per lane (counts) */
    unsigned short serial; unsigned char lanes; unsigned period;
    unsigned long long org;                    /* origin (sample 0) of the record on the stream clock */
    signed char mn[2][ENV_COLS], mx[2][ENV_COLS];
};
const struct bv_env *busview_env_get(void);    /* envelope of the selected item (bvu.env), 0 if none */
extern struct bv_cfg bvc;
extern struct bv_ui bvu;
extern struct det_card bv_card;                /* the card the view was opened for */

void busview_card(const struct det_card *top, int tb);      /* autodet: the top card of every passive analysis (0 = none) */
void busview_record(void);                                  /* every record that is shown (live, history, link) */
int busview_wants_scan(void);                               /* the passive analysis is needed */
int busview_active(void);
int busview_hook(int what);                                 /* BVK_*: 1 = V0 event used by the bus view */
void busview_leave(int remember);
const struct bv_model *busview_model(void);                 /* the decoded shown record (curve strip, Timeline) */
const struct bv_model *busview_dmodel(void);                /* what the Table layout shows: the stream as events (EK_GAP markers), or the record while a stored one is shown */
int busview_dcur(void);                                     /* index of the Table cursor in the display model, -1 none */
unsigned long long busview_dmsg_ns(int msg);                /* start time of a message of the display model on the stream clock (ns) */
int busview_dev_visible(int ev);                            /* filters, for the display model */
int busview_dmsg_id(int msg);
char *busview_dev_text(char *p, int ev);                    /* one line about an event of the display model */
int busview_hint_area(struct bv_geo *g);                    /* 1 + the free band of the view for one line of hints / tips / badges of other modules; 0 = no bus view */
void busview_geo_set(const struct bv_geo *g);               /* ui.c: where the view is drawn this frame */
int busview_stats(unsigned char *o);                        /* fills the tail of the STATUS reply (config.c), returns the number of bytes */
const signed char *busview_lane_samples(int lane);          /* the record behind a lane (CH1, CH2 or CH1 - CH2) */
const signed char *busview_lane_recon(int lane);            /* ideal curve of a lane from the events */
int busview_ev_visible(int ev);                             /* passes the filters */
int busview_msg_id(int msg);                                /* CAN identifier / I2C address of a message, -1 none */
int busview_layout(void);                                   /* the layout in use: bvc.layout, 2 only for a bus that has a view of its own */
int busview_ws_len(void);                                   /* LEDs of the configured WS2812 matrix, 0 = strip (learn the length) */
int busview_node_visible(int i);                            /* row i of the node table passes the filters */
void busview_grid_geo(int x, int y, int cw, int ch, int cols, int rows);   /* the renderer reports its grid (host: file for the pixel tests) */
void busview_window(int *w0, int *w1);                      /* samples shown in the curve strip */
char *busview_ev_text(char *p, int ev);
char *busview_ev_text_x(char *p, const struct bv_ev *x);
int busview_step_kind(int i);                                    /* VK_* of an entry of the page Bus */
void busview_menu_step(int i, int dir);                     /* V0 in the value mode of an entry of the page Bus */
int busview_menu_item(int i, const char **label, char *value, int *state);
void busview_menu_press(int i);
char *busview_query_text(char *p);                          /* the search condition as text ("addr 0x48") */
int busview_search_ready(void);                             /* the history search of type Bus can run: a condition is set and the view has found a bus */
int busview_search_rec(const signed char *a, const signed char *b, unsigned period_ns, unsigned *score);   /* a stored record: decoded, events tested; 1 = hit, score = matches */
int busview_find(int dir);                                  /* FIND NEXT (0) / PREVIOUS (1): 0 shown, 1 history search started, 2 nothing */
int busview_query_set(int kind, unsigned v, const char *text, int tn);   /* 0 ok, 1 bad */
void busview_query_step(int dir);                           /* the value of the condition one step (history search page) */
int busview_link(const unsigned char *p, int n, unsigned char *out);     /* link command 0x6e ops 14 (golden bus) and 15 (search): fills out, returns the length (out[0] = result) */
int busview_mark(int ev);                                   /* marks of an event of the shown record (Timeline): bit 0 search hit, bits 1.. = DV_* << 1 (golden bus) */
int busview_dmark(int ev);                                  /* the same for an event of the display model */
const char *busview_mark_text(int mk);
char *busview_status(char *p);                              /* header text: hits of the search, deviations from the golden bus */
char *busview_settings(char *p);                            /* "bvm=1\n" lines */
void busview_load_done(void);                               /* after the last line of settings.cfg: the text of the condition ends at the first unusable character */
void busview_poll(void);                                    /* main loop: the rest of a sliced golden comparison */
int busview_load_kv(const char *key, unsigned v);           /* 1 = the key belonged to the bus view */

#endif

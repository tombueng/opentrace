/* The display of otd: row-sweep renderer straight into the frame buffer (phosphor traces, K records of history), record mini-map, measurement
 * cards with sparklines, key-fact toast, dynamic status, timebase, sample rate and trigger cards.
 * Memory on the device costs ~35 ns per access and vertical scatter 150 ns, and /dev/fb0 must NEVER be read: everything is composed in `back` (RAM)
 * from `bg` and written to the frame buffer in bursts. Assets (tools/ui_assets.py): <assetdir>/bg.raw, font.bin. The splash is the vector renderer
 * target/splash.c (no image files). */
#include "otd.h"
#include "splash.h"
#include "insight.h"
#include "busview.h"

#define W FB_W
#define H FB_H
#define GX 14
#define GY 36
#define GW 640
#define GH 400
#define NHIST 40

static volatile unsigned short *fb;                 /* frame buffer */
static unsigned short bg[W * H] __attribute__((aligned(4)));
static unsigned short back[W * H] __attribute__((aligned(4)));
static unsigned char fontblob[196608] __attribute__((aligned(4)));
static unsigned period_ns_cur = 400;
struct meas last_meas[3];

static long read_all(const char *path, void *buf, long max)
{
    long fd = os_open(path, OS_RDONLY, 0);
    if (fd < 0) return -1;
    long got = 0;
    while (got < max) {
        long r = os_read(fd, (char *)buf + got, max - got);
        if (r <= 0) break;
        got += r;
    }
    os_close(fd);
    return got;
}

#define RGB(r, g, b) ((((unsigned)(r) >> 3) << 11) | (((unsigned)(g) >> 2) << 5) | ((unsigned)(b) >> 3))
/* The colours are a runtime table (docs/ui/themes.md): ui_set_scheme() copies one row of schemes[] into pal[]. COL_PANEL, COL_BG and COL_TOPBAR are the
 * same in every scheme because the baked background (tools/ui_assets.py) and the custom backgrounds are made of them. */
enum { P_TEXT, P_TEXT2, P_TEXT3, P_CH1, P_CH2, P_TRIG, P_RUN, P_WAIT, P_INFO, P_STOP, P_PANEL, P_BG, P_TOPBAR, P_MATH, P_ACC, NPAL };
static unsigned pal[NPAL];
#define COL_TEXT pal[P_TEXT]
#define COL_TEXT2 pal[P_TEXT2]
#define COL_TEXT3 pal[P_TEXT3]
#define COL_CH1 pal[P_CH1]
#define COL_CH2 pal[P_CH2]
#define COL_TRIG pal[P_TRIG]
#define COL_RUN pal[P_RUN]
#define COL_WAIT pal[P_WAIT]
#define COL_INFO pal[P_INFO]
#define COL_STOP pal[P_STOP]
#define COL_PANEL pal[P_PANEL]
#define COL_BG pal[P_BG]
#define COL_TOPBAR pal[P_TOPBAR]
#define COL_MATH pal[P_MATH]
#define COL_ACC pal[P_ACC]
#define NSCHEME 4
static const char *const scheme_names[NSCHEME] = {"Classic", "Panel", "High contrast", "Colour-blind safe"};
#define SCH(t, t2, t3, c1, c2, tr, run, wait, info, stop, math, acc) \
    {RGB t, RGB t2, RGB t3, RGB c1, RGB c2, RGB tr, RGB run, RGB wait, RGB info, RGB stop, RGB(0x12, 0x18, 0x22), RGB(0x0A, 0x0D, 0x13), RGB(0x16, 0x1D, 0x29), RGB math, RGB acc}
static const unsigned schemes[NSCHEME][NPAL] = {
    /* Classic: yellow / cyan */
    SCH((0xE6, 0xEC, 0xF5), (0x9A, 0xA6, 0xB8), (0x5E, 0x6A, 0x7D), (0xFF, 0xD4, 0x3B), (0x22, 0xD3, 0xEE), (0xFF, 0x8A, 0x3D), (0x22, 0xC5, 0x5E),
        (0xF5, 0x9E, 0x0B), (0x60, 0xA5, 0xFA), (0xEF, 0x44, 0x44), (0xF4, 0x72, 0xB6), (0xA7, 0x8B, 0xFA)),
    /* Panel: CH1 green, CH2 blue like the LEDs of the front panel; RUN moves to lime and INFO to cyan so that no accent doubles a channel */
    SCH((0xE6, 0xEC, 0xF5), (0x9A, 0xA6, 0xB8), (0x5E, 0x6A, 0x7D), (0x3D, 0xDC, 0x5C), (0x3B, 0x8C, 0xFF), (0xFF, 0x8A, 0x3D), (0xA3, 0xE6, 0x35),
        (0xF5, 0x9E, 0x0B), (0x22, 0xD3, 0xEE), (0xEF, 0x44, 0x44), (0xF4, 0x72, 0xB6), (0xA7, 0x8B, 0xFA)),
    /* High contrast: white text, fully saturated accents */
    SCH((0xFF, 0xFF, 0xFF), (0xE2, 0xE8, 0xF2), (0xAE, 0xB8, 0xC8), (0xFF, 0xFF, 0x00), (0x00, 0xFF, 0xFF), (0xFF, 0x80, 0x00), (0x00, 0xFF, 0x40),
        (0xFF, 0xC0, 0x00), (0x66, 0xB2, 0xFF), (0xFF, 0x40, 0x40), (0xFF, 0x40, 0xFF), (0xC8, 0xA8, 0xFF)),
    /* Colour-blind safe: Okabe-Ito based, no red / green pairs, status told apart by lightness and hue */
    SCH((0xE6, 0xEC, 0xF5), (0x9A, 0xA6, 0xB8), (0x6A, 0x76, 0x89), (0xE6, 0x9F, 0x00), (0x56, 0xB4, 0xE9), (0xF0, 0xE4, 0x42), (0x00, 0xC0, 0x8B),
        (0xFF, 0x8F, 0x66), (0xB8, 0xC4, 0xD6), (0xFF, 0x6A, 0x1F), (0xE0, 0x8C, 0xC0), (0xA7, 0x8B, 0xFA)),
};
static int scheme_cur = -1;
static unsigned col_of[3];                         /* trace colour of CH1, CH2, M (index = channel) */
#define CHR_RC_X 670                              /* the six cards of the right column: colour bar at the left */
#define CHR_RC_Y0 34
#define CHR_RC_H 74
static int rcards_mode;                          /* right column: 0 CH1 + CH2 (or M), 1 CH1, 2 CH2, 3 M */
static void bg_patch_scheme(void);
int ui_scheme_count(void) { return NSCHEME; }
const char *ui_scheme_name(int i) { return i >= 0 && i < NSCHEME ? scheme_names[i] : ""; }
int ui_scheme_get(void) { return scheme_cur < 0 ? 0 : scheme_cur; }
void ui_set_scheme(int i)
{
    if (i < 0 || i >= NSCHEME) i = 0;
    if (i == scheme_cur) return;
    scheme_cur = i;
    for (int k = 0; k < NPAL; k++) pal[k] = schemes[i][k];
    col_of[0] = COL_CH1; col_of[1] = COL_CH2; col_of[2] = COL_MATH;
    bg_patch_scheme();
}

/* blend 565 colour c over pixel d with alpha a (0..255): no division, five alpha bits */
static inline unsigned short blend(unsigned short d, unsigned c, unsigned a)
{
    unsigned a5 = (a + 4) >> 3;
    if (a5 > 32) a5 = 32;
    unsigned dd = (d | ((unsigned)d << 16)) & 0x07E0F81Fu, cc = (c | (c << 16)) & 0x07E0F81Fu;
    unsigned r = (dd + (((cc - dd) * a5) >> 5)) & 0x07E0F81Fu;
    return (unsigned short)(r | (r >> 16));
}

/* Clip list (docs/ui/paint_order.md): while a layer is drawn, the rectangles of all active HIGHER layers are in clipr[]. fill(), text(), restore() and dmark()
 * leave those pixels alone, so a lower layer (notice, toast, popup, ticker, ...) never writes into the area of a higher one (menu columns, knob menu, bubbles). */
#define MAXCLIP 32
static int clipn, clipr[MAXCLIP][4];
static inline int in_clip(int x, int y)
{
    for (int k = 0; k < clipn; k++)
        if (x >= clipr[k][0] && x < clipr[k][0] + clipr[k][2] && y >= clipr[k][1] && y < clipr[k][1] + clipr[k][3]) return 1;
    return 0;
}

static void fill(int x, int y, int w, int h, unsigned c, unsigned a)
{
    for (int j = y; j < y + h; j++) {
        if (j < 0 || j >= H) continue;
        for (int i = x; i < x + w; i++)
            if (i >= 0 && i < W && !(clipn && in_clip(i, j))) back[j * W + i] = blend(back[j * W + i], c, a);
    }
}

struct glyph { unsigned short cp; unsigned char w, h; signed char xo, yo; unsigned char adv, pad; unsigned off; };
struct font { unsigned n; unsigned cap; const struct glyph *g; };
#define NFONTS 7
static struct font fonts[NFONTS];
enum { F_XS, F_S, F_SB, F_L, F_M, F_XL, F_XXL };  /* 10, 12, 12 bold, 19, 15, 24, 30 px; with an old 4-font font.bin the larger ones fall back to F_L */

static int font_init(const char *dir)
{
    static char path[200];
    char *q = put_str(path, dir); put_str(q, "/font.bin");
    long len = read_all(path, fontblob, sizeof fontblob);
    if (len < 8) return -1;
    unsigned nf = *(unsigned short *)fontblob;
    const unsigned char *p = fontblob + 4, *end = fontblob + len;
    for (unsigned i = 0; i < nf && i < NFONTS; i++) {
        /* a damaged or truncated font.bin must not make text() read beyond the blob: every table and every glyph bitmap is checked */
        if (end - p < 4) return -1;
        unsigned n = *(const unsigned short *)p;
        if ((unsigned long)(end - p) < 4 + 12ul * n) return -1;
        const struct glyph *g = (const struct glyph *)(p + 4);
        for (unsigned k = 0; k < n; k++)
            if (g[k].off && (g[k].off > (unsigned)len || (unsigned long)g[k].w * g[k].h > (unsigned)len - g[k].off)) return -1;
        fonts[i].n = n;
        fonts[i].cap = p[2];
        fonts[i].g = g;
        p += 4 + 12 * n;
    }
    for (unsigned i = nf; i < NFONTS; i++) fonts[i] = fonts[nf ? 3 : 0];
    return 0;
}

static const struct glyph *find(const struct font *f, unsigned cp)
{
    for (unsigned i = 0; i < f->n; i++) if (f->g[i].cp == cp) return &f->g[i];
    return 0;
}

static unsigned next_cp(const char **s)
{
    unsigned c = (unsigned char)**s;
    (*s)++;
    if (c >= 0xC0 && **s) { c = ((c & 0x1f) << 6) | ((unsigned char)**s & 0x3f); (*s)++; }
    return c;
}

static int text_w(int fi, const char *s)
{
    int w = 0;
    while (*s) { const struct glyph *g = find(&fonts[fi], next_cp(&s)); if (g) w += g->adv; }
    return w;
}

/* anchor: 'l','r' horizontal; baseline y */
static int text(int fi, int x, int y, const char *s, unsigned c, char ha)
{
    if (ha == 'r') x -= text_w(fi, s);
    else if (ha == 'c') x -= text_w(fi, s) / 2;
    while (*s) {
        const struct glyph *g = find(&fonts[fi], next_cp(&s));
        if (!g) continue;
        const unsigned char *bits = fontblob + g->off;
        for (int j = 0; j < g->h && g->off; j++) {
            int py = y + g->yo + j;
            if (py < 0 || py >= H) continue;
            for (int i = 0; i < g->w; i++) {
                unsigned a = bits[j * g->w + i];
                int px = x + g->xo + i;
                if (a && px >= 0 && px < W && !(clipn && in_clip(px, py))) back[py * W + px] = blend(back[py * W + px], c, a);
            }
        }
        x += g->adv;
    }
    return x;
}

/* value in a big font with a smaller dimmed unit on the same baseline */
static void value_unit_f(int vfont, int x, int y, const char *v, const char *u, int ufont)
{
    int e = text(vfont, x, y, v, COL_TEXT, 'l');
    if (*u) text(ufont, e + 3, y, u, COL_TEXT2, 'l');
}
static void value_unit(int x, int y, const char *v, const char *u, int ufont) { value_unit_f(F_L, x, y, v, u, ufont); }

char *put_uint(char *p, unsigned v)
{
    char t[12]; int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = t[--n];
    return p;
}

/* v / 10^dec with dec decimals */
char *put_fixed(char *p, unsigned long long v, int dec)
{
    unsigned long long div = 1;
    for (int i = 0; i < dec; i++) div *= 10;
    p = put_uint(p, (unsigned)(v / div));
    if (dec) {
        *p++ = '.';
        unsigned long long rem = v % div;
        for (unsigned long long d = div / 10; d; d /= 10) { *p++ = (char)('0' + (rem / d) % 10); }
    }
    return p;
}

char *put_str(char *p, const char *s) { while (*s) *p++ = *s++; return p; }
static unsigned isqrt(unsigned long long v)
{
    unsigned long long r = 0, bit = 1ULL << 62;
    while (bit > v) bit >>= 2;
    while (bit) { if (v >= r + bit) { v -= r + bit; r = (r >> 1) + bit; } else r >>= 1; bit >>= 2; }
    return (unsigned)r;
}

/* row sweep renderer: the traces are kept as one vertical span [lo, hi] per pixel column and per record (K records of history). Instead of painting
 * column by column the frame is swept row by row: bucket lists hold start / end events per row, a 640-bit mask per record tells which columns are lit,
 * and every changed pixel is written exactly once straight into the frame buffer: no flicker, no copy of the whole screen. */
#define K 3
#define NCH 3                             /* CH1, CH2 and the math channel M */
#define NP (NCH * K)
struct slot { short headS[GH + 1], headE[GH + 1]; short nextS[GW], nextE[GW]; int mn, mx; };
static struct slot slots[NCH][K];
static int head[NCH], count[NCH];
static unsigned A[NP][GW / 32];
static unsigned prevbits[GH][GW / 32];
unsigned sweep_dbg, sweep_dbg_ms;                             /* debug (link 0x6e op 12): 1 no line pixels, 2 no trace pixels, 4 no erase */
static unsigned char rowany[GH];                /* the row had pixels in the last sweep */

static int prev_mn = 0, prev_mx = -1;
static unsigned curT[GW / 32];                  /* columns of the time cursors */
static int curY[2], cur_act, prev_cur, prev_ovl, prev_oa = GH, prev_ob = -1;          /* rows of the voltage cursors; cursors drawn in this / the previous sweep */
#define TOAST_X (346 - GX)
#define TOAST_Y (372 - GY)
#define TOAST_W 300
#define TOAST_H 56
/* rectangles on the grid that the sweep must leave alone (toast, popups, ticker, notice); grid coordinates, set by ui_tick */
#define MAXOVL 48
static struct { int x, y, w, h; } ovl[MAXOVL];
static int novl;
#define SPP 5                           /* samples per pixel column: 3200 samples over 640 columns */

/* screen writes and the transient-write meter (host only): every store into the frame buffer goes through wr32() / FBST(). On the host a pixel written
 * twice with different values within one tick has shown an intermediate state: tw_cnt counts those (link 0x6e op 17, tools/tests/test_otd_paint.py).
 * On the device both are plain stores. */
#ifdef HOST
static unsigned tw_epoch = 1, tw_ep[W * H];
static unsigned short tw_val[W * H], tw_cnt[W * H];
static int tw_in_tick;
static inline void tw_note(const volatile unsigned short *p, unsigned short v)
{
    long i = p - fb;
    if (i < 0 || i >= W * H) return;
    if (tw_ep[i] == tw_epoch) { if (tw_val[i] != v && tw_cnt[i] < 65535) tw_cnt[i]++; }
    else tw_ep[i] = tw_epoch;
    tw_val[i] = v;
}
static inline void wr32(volatile unsigned *d, unsigned v)
{
    tw_note((volatile unsigned short *)d, (unsigned short)v); tw_note((volatile unsigned short *)d + 1, (unsigned short)(v >> 16));
    *d = v;
}
#define FBST(p, v) do { unsigned short v_ = (unsigned short)(v); tw_note((p), v_); *(p) = v_; } while (0)
int ui_tw_query(int x, int y, int w, int h, int reset)
{
    int n = 0;
    for (int j = y < 0 ? 0 : y; j < y + h && j < H; j++)
        for (int i = x < 0 ? 0 : x; i < x + w && i < W; i++) { n += tw_cnt[j * W + i]; if (reset) tw_cnt[j * W + i] = 0; }
    return n;
}
#else
static inline void wr32(volatile unsigned *d, unsigned v) { *d = v; }
#define FBST(p, v) (*(p) = (v))
int ui_tw_query(int x, int y, int w, int h, int reset) { (void)x; (void)y; (void)w; (void)h; (void)reset; return 0; }
#endif

/* rectangles (grid coordinates) that the next sweep must paint completely from bg + traces: places a layer left (copying from back there would show the background for one frame) */
#define MAXFIX 16
static int fixr[MAXFIX][4], nfix;

/* The traces are drawn in calibrated counts: raw ADC counts times the calibration zoom (zoomFactorM1k / 1024, per channel and range, 6 to 7 % on this unit),
 * so that A volts on a range of V volts per division is exactly A / V divisions tall (25 calibrated counts = 50 px per division). */
static unsigned zq10[3] = {1024, 1024, 1024};                    /* zoom of the shown record per channel (M uses CH1) */
#define CAL_PX(c, v) (((int)(v) * 2 * (int)zq10[c] + 512) >> 10)   /* raw counts -> pixels, 2 px per calibrated count */

static void zoom_update(void)
{
    for (int c = 0; c < 3; c++) {
        int ch = c > 1 ? 0 : c;
        unsigned div = vert_div_uv(ch), uv = vert_uv(ch);
        unsigned z = div ? (unsigned)((unsigned long long)uv * 25 * 1024 / div) : 1024;
        zq10[c] = z >= 700 && z <= 1400 ? z : 1024;  /* the scale has the zoom in it (vert.c); an implausible quotient is not trusted */
    }
}

#define CAL_PX8(c, v8) (((int)(v8) * 2 * (int)zq10[c] + (1 << 17)) >> 18)         /* the same for counts in 1/256 (zoomed view: interpolated samples) */

/* live: the trace layers of the channels (display transform of overlay.c applies: CH1 / CH2 separated in display space only);
 * the visible window comes from overlay_view() (the full view, or the zoom of the tour) */
__attribute__((optimize("O2", "no-tree-loop-distribute-patterns"))) static void build_slot(struct slot *s, const signed char *smp, int ch, int live)
{
    const int zc = ch > 2 ? 0 : ch;
    int vs, vn;
    overlay_view(&vs, &vn);
    const int full = !live || vn == GW * SPP;  /* full width (any window position, horiz.c); references are never zoomed */
    int start = vn == GW * SPP ? vs : CENTER - (GW * SPP) / 2;
    for (int y = 0; y <= GH; y++) { s->headS[y] = -1; s->headE[y] = -1; }
    int prev = 0, have = 0, mn = GH, mx = -1;
    for (int x = 0; x < GW; x++) {
        int y0, y1;
        if (full) {
            const signed char *p = &smp[start + x * SPP];
            int lo = 127, hi = -128;
            for (int k = 0; k < SPP; k++) { int v = p[k]; if (v < lo) lo = v; if (v > hi) hi = v; }
            y0 = GH / 2 - CAL_PX(zc, hi); y1 = GH / 2 - CAL_PX(zc, lo) + 1;   /* 25 calibrated counts per division = 2 px per count */
            { y0 = overlay_ymap(zc, y0); y1 = overlay_ymap(zc, y1 - 1) + 1; }       /* references too: the same display mapping as the live trace */
            if (have) { if (prev < y0) y0 = prev; if (prev > y1) y1 = prev; }
            prev = GH / 2 - CAL_PX(zc, p[SPP - 1]);
            prev = overlay_ymap(zc, prev);
        } else {
            long long q0 = (long long)vs * 256 + (long long)x * vn * 256 / GW, q1 = (long long)vs * 256 + (long long)(x + 1) * vn * 256 / GW;
            int a = (int)(q0 >> 8), b = (int)(q1 >> 8);
            if (a < 0) a = 0;
            if (a > NSAMP - 2) a = NSAMP - 2;
            int top, bot;
            if (vn >= GW) {                                             /* a column covers one or more samples */
                if (b <= a) b = a + 1;
                if (b > NSAMP) b = NSAMP;
                int lo = 127, hi = -128;
                for (int k = a; k < b; k++) { int v = smp[k]; if (v < lo) lo = v; if (v > hi) hi = v; }
                top = GH / 2 - CAL_PX(zc, hi); bot = GH / 2 - CAL_PX(zc, lo) + 1;
                prev = GH / 2 - CAL_PX(zc, smp[b - 1]);
                { top = overlay_ymap(zc, top); bot = overlay_ymap(zc, bot - 1) + 1; prev = overlay_ymap(zc, prev); }
                y0 = top; y1 = bot;
            } else {                                                    /* zoom in: straight lines between the samples */
                int f0 = (int)(q0 & 255), f1 = (int)(q1 - ((long long)a << 8));
                int v0 = smp[a] * 256 + (smp[a + 1] - smp[a]) * f0;
                int a1 = a + (f1 >> 8) > NSAMP - 2 ? NSAMP - 2 : a + (f1 >> 8);
                int v1 = smp[a1] * 256 + (smp[a1 + 1] - smp[a1]) * (f1 & 255);
                int ya = GH / 2 - CAL_PX8(zc, v0), yb = GH / 2 - CAL_PX8(zc, v1);
                { ya = overlay_ymap(zc, ya); yb = overlay_ymap(zc, yb); }
                y0 = ya < yb ? ya : yb; y1 = (ya < yb ? yb : ya) + 1;
            }
            if (vn >= GW && have) { if (prev < y0) y0 = prev; if (prev > y1) y1 = prev; }
        }
        have = 1;
        if (y0 < 0) y0 = 0;
        if (y0 > GH - 1) y0 = GH - 1;
        if (y1 > GH - 1) y1 = GH - 1;
        if (y1 < y0) y1 = y0;
        s->nextS[x] = s->headS[y0]; s->headS[y0] = (short)x;
        if (y1 + 1 < GH) { s->nextE[x] = s->headE[y1 + 1]; s->headE[y1 + 1] = (short)x; }
        if (y0 < mn) mn = y0;
        if (y1 > mx) mx = y1;
    }
    s->mn = mn; s->mx = mx;
}

static const unsigned char alpha_of[K] = {255, 110, 55};

/* Reference curves (ref.c): up to 4 x 2 more layers behind the live traces, thin (one pixel column per sample group) and dim. Built into slots of their own
 * when a reference or the time base of the shown record changes (ref_key), drawn only while the reference time base equals the shown one. They take part
 * in the row sweep like the traces. */
#define NG0 (2 * REF_N)                          /* the two compare layers (COMPARE): NG0 + c = the trace of channel c drawn at the baseline of the other one */
#define NR (2 * REF_N + 2)
#define REF_ALPHA 90
int compare_mode, toast_chan;                    /* DISPLAY > COMPARE: 0 Off, 1 Faint, 2 Strong; DISPLAY > TOAST CH: 0 Auto, 1 CH1, 2 CH2 (settings.cfg compare, toastch) */
static unsigned cmp_alpha(void) { return compare_mode >= 2 ? 128u : 64u; }  /* Faint = 25 %, Strong = 50 % */
static struct slot rslots[NR];
static unsigned rA[NR][GW / 32];
static unsigned char rvis[NR];
static unsigned rkey_built = ~0u;
static unsigned ref_key(void) { return ((ref_gen() << 8) | (unsigned)hist_disp_tb()) ^ (overlay_xform_gen() * 2654435761u) ^ (overlay_view_gen() * 40503u); }      /* the display mapping (overlay.c) is part of the layers */

static void ref_layers(void)
{
    if (rkey_built == ref_key()) return;
    rkey_built = ref_key();
    int tb = hist_disp_tb();
    for (int r = 0; r < REF_N; r++) {
        const struct ref_info *ri = ref_get(r);
        for (int c = 0; c < 2; c++) {
            int k = r * 2 + c;
            rvis[k] = 0;
            if (ri->used && ri->shown && ri->tb == tb) { build_slot(&rslots[k], ref_samples(r, c), c, 0); rvis[k] = 1; }
        }
    }
}

static unsigned layer_key(int c);

/* COMPARE: the other channel drawn faintly at the baseline of this one, and the reverse (docs/ui/auto_mode.md). Display only. The trace of the source channel
 * keeps its own zero-volt line mapped onto the zero-volt line of the destination channel and is shrunk (never enlarged) to fit a band of a quarter (Strong: a third)
 * of the grid height. The destination's display mapping (overlay.c) applies. It is a layer like the references: part of the row sweep under the live traces,
 * clipped by the same overlay rectangles, rebuilt with every new record and every change of position, range, time base or mapping. */
__attribute__((optimize("O2", "no-tree-loop-distribute-patterns"))) static void build_ghost(struct slot *s, const signed char *smp, int src, int dst)
{
    int vs, vn;
    overlay_view(&vs, &vn);
    int start = vn == GW * SPP ? vs : CENTER - (GW * SPP) / 2;
    int zero_dst = GH / 2 - CAL_PX(dst, vert_pos(dst)), pos_src = vert_pos(src);
    int lo = 127, hi = -128;
    for (int i = 0; i < GW * SPP; i++) { int v = smp[start + i]; if (v < lo) lo = v; if (v > hi) hi = v; }
    int pp = CAL_PX(src, hi - lo), band = compare_mode >= 2 ? GH / 3 : GH / 4;
    int sc = pp > band && pp > 0 ? band * 256 / pp : 256;
    for (int y = 0; y <= GH; y++) { s->headS[y] = -1; s->headE[y] = -1; }
    int prev = 0, have = 0, mn = GH, mx = -1;
    for (int x = 0; x < GW; x++) {
        const signed char *p = &smp[start + x * SPP];
        int l = 127, h = -128;
        for (int k = 0; k < SPP; k++) { int v = p[k]; if (v < l) l = v; if (v > h) h = v; }
        int y0 = zero_dst - ((CAL_PX(src, h - pos_src) * sc) >> 8), y1 = zero_dst - ((CAL_PX(src, l - pos_src) * sc) >> 8) + 1;
        y0 = overlay_ymap(dst, y0); y1 = overlay_ymap(dst, y1 - 1) + 1;
        if (have) { if (prev < y0) y0 = prev; if (prev > y1) y1 = prev; }
        prev = overlay_ymap(dst, zero_dst - ((CAL_PX(src, p[SPP - 1] - pos_src) * sc) >> 8));
        have = 1;
        if (y0 < 0) y0 = 0;
        if (y0 > GH - 1) y0 = GH - 1;
        if (y1 > GH - 1) y1 = GH - 1;
        if (y1 < y0) y1 = y0;
        s->nextS[x] = s->headS[y0]; s->headS[y0] = (short)x;
        if (y1 + 1 < GH) { s->nextE[x] = s->headE[y1 + 1]; s->headE[y1 + 1] = (short)x; }
        if (y0 < mn) mn = y0;
        if (y1 > mx) mx = y1;
    }
    s->mn = mn; s->mx = mx;
}

static unsigned gkey_built = ~0u;
static unsigned ghost_key(void)
{
    unsigned k = (unsigned)compare_mode * 0x9E3779B1u;
    k = k * 31u + rec_seq * 2246822519u;
    k = k * 31u + layer_key(0);
    k = k * 31u + layer_key(1) * 3u;
    k = k * 31u + vert_gen();
    k = k * 31u + overlay_view_gen();
    k = k * 31u + (unsigned)vert_on(0) + 2u * (unsigned)vert_on(1) + 4u * (unsigned)rec.valid;
    return k;
}
static void ghost_layers(void)
{
    unsigned gk = ghost_key();
    if (gk == gkey_built) return;
    gkey_built = gk;
    for (int c = 0; c < 2; c++) {
        rvis[NG0 + c] = 0;
        const signed char *sm = proc_samples(c);
        int gvs, gvn;
        overlay_view(&gvs, &gvn);
        if (compare_mode && rec.valid && vert_on(0) && vert_on(1) && sm && gvn == GW * SPP) { build_ghost(&rslots[NG0 + c], sm, c, c ^ 1); rvis[NG0 + c] = 1; }
    }
}

__attribute__((optimize("O2", "no-tree-loop-distribute-patterns"))) static void sweep(void)
{
    const struct slot *sl[NP], *rl[NR];
    int mn = GH, mx = -1;
#ifdef HOST
    if (!tw_in_tick) tw_epoch++;
#endif
    int ov_zoomed, ovs, ovn;
    overlay_view(&ovs, &ovn);
    ov_zoomed = ovn != GW * SPP;
    ref_layers();
    ghost_layers();
    cur_act = cursor_on();
    if (cur_act) {                              /* cursors are part of the sweep: dotted lines under the traces, written like trace pixels, no flicker */
        for (int w = 0; w < GW / 32; w++) curT[w] = 0;
        for (int k = 0; k < 2; k++) {
            int x = (int)((long long)(CENTER + cursor_t(k) - ovs) * GW / ovn), y = GH / 2 - CAL_PX(0, cursor_v(k));
            if (x < 0) x = 0;                                       /* a cursor outside the window sticks to its edge */
            if (x > GW - 1) x = GW - 1;
            curT[x >> 5] |= 1u << (x & 31);
            curY[k] = y < 0 ? 0 : y > GH - 1 ? GH - 1 : y;
        }
    }
    for (int p = 0; p < NP; p++) {
        int c = p / K, l = p % K;
        sl[p] = l < count[c] && l < (hist_view() ? 1 : persist_k) && (c > 1 || vert_on(c)) ? &slots[c][(head[c] - l + K) % K] : 0;     /* a channel that is off draws no trace */
        if (sl[p]) { if (sl[p]->mn < mn) mn = sl[p]->mn; if (sl[p]->mx > mx) mx = sl[p]->mx; }
        for (int w = 0; w < GW / 32; w++) A[p][w] = 0;
    }
    for (int k = 0; k < NR; k++) {
        rl[k] = rvis[k] && !ov_zoomed ? &rslots[k] : 0;
        if (rl[k]) { if (rl[k]->mn < mn) mn = rl[k]->mn; if (rl[k]->mx > mx) mx = rl[k]->mx; }
        for (int w = 0; w < GW / 32; w++) rA[k][w] = 0;
    }
    int act[NP], nact = 0, any_ref = 0;
    int lmn[NP], lmx[NP];
    for (int p = 0; p < NP; p++) if (sl[p]) { act[nact++] = p; lmn[p] = sl[p]->mn; lmx[p] = sl[p]->mx + 1; }
    for (int k = 0; k < NR; k++) if (rl[k]) any_ref = 1;
    int npa = count[2] ? NP : 2 * K;  /* the layers of M take part only while M is on */
    int y_from = mn < prev_mn || prev_mx < 0 ? mn : prev_mn;
    int y_to = mx > prev_mx ? mx : prev_mx;
    int ov_act = overlay_lines_active() || prev_ovl;                /* the line layer of overlay.c (dimension lines, level lines): drawn under the traces */
    int oa = GH, ob = -1;
    if (ov_act && !overlay_line_rows(&oa, &ob)) { oa = GH; ob = -1; }
    if (cur_act || prev_cur) { y_from = 0; y_to = GH - 1; }       /* the vertical cursor lines reach over the whole grid */
    else if (ov_act) {                                             /* the rows of the line layer, now and at the previous sweep (what was drawn there has to go) */
        if (oa < y_from) y_from = oa;
        if (ob > y_to) y_to = ob;
        if (prev_oa < y_from) y_from = prev_oa;
        if (prev_ob > y_to) y_to = prev_ob;
    }
    for (int f = 0; f < nfix; f++) { if (fixr[f][1] < y_from) y_from = fixr[f][1]; if (fixr[f][1] + fixr[f][3] - 1 > y_to) y_to = fixr[f][1] + fixr[f][3] - 1; }
    if (y_from < 0) y_from = 0;
    if (y_to > GH - 1) y_to = GH - 1;
    unsigned n_rows = 0, n_words = 0, n_px = 0, n_er = 0, n_ov = 0;
    for (int y = y_from; y <= y_to; y++) {
        if (!(y & 15)) key_drain();                                    /* the key register is read while the picture is drawn */
        int rowl[NP], nrow = 0;  /* layers that have anything in this row */
        for (int i = 0; i < nact; i++) { int p = act[i]; if (y >= lmn[p] && y <= lmx[p]) rowl[nrow++] = p; }
        int fxrow = 0;
        for (int f = 0; f < nfix; f++) if (y >= fixr[f][1] && y < fixr[f][1] + fixr[f][3]) fxrow = 1;
        if (!nrow && !any_ref && !cur_act && !prev_cur && !rowany[y] && !fxrow && !(ov_act && overlay_row_used(y))) continue;      /* an empty row: nothing there, nothing to take away */
        n_rows++;
        for (int i = 0; i < nrow; i++) {
            int p = rowl[i];
            for (int e = sl[p]->headS[y]; e >= 0; e = sl[p]->nextS[e]) A[p][e >> 5] |= 1u << (e & 31);
            for (int e = sl[p]->headE[y]; e >= 0; e = sl[p]->nextE[e]) A[p][e >> 5] &= ~(1u << (e & 31));
        }
        for (int k = 0; k < NR; k++) {
            if (!rl[k]) continue;
            for (int i = rl[k]->headS[y]; i >= 0; i = rl[k]->nextS[i]) rA[k][i >> 5] |= 1u << (i & 31);
            for (int i = rl[k]->headE[y]; i >= 0; i = rl[k]->nextE[i]) rA[k][i >> 5] &= ~(1u << (i & 31));
        }
        int in_ovl = 0;
        for (int o = 0; o < novl; o++) if (y >= ovl[o].y && y < ovl[o].y + ovl[o].h) in_ovl = 1;
        volatile unsigned short *frow = fb + (GY + y) * W + GX;
        const unsigned short *brow = bg + (GY + y) * W + GX;
        unsigned *pb = prevbits[y];
        unsigned any_bits = 0;
        const unsigned *ovr0 = ov_act ? overlay_row(0, y) : 0, *ovr1 = ov_act ? overlay_row(1, y) : 0, *ovr2 = ov_act ? overlay_row(2, y) : 0;
        for (int w = 0; w < GW / 32; w++) {
            unsigned live = 0, rs = 0;
            for (int i = 0; i < nrow; i++) live |= A[rowl[i]][w];
            if (any_ref) for (int k = 0; k < NR; k++) if (rl[k]) rs |= rA[k][w];
            unsigned seen = live | rs;
            unsigned old = pb[w];
            unsigned cT = 0, cV = 0;
            if (cur_act) {
                if ((y & 3) < 2) cT = curT[w];
                if (y == curY[0] || y == curY[1]) cV = 0x33333333u;
            }
            unsigned o0 = ovr0 ? ovr0[w] : 0, o1 = ovr1 ? ovr1[w] : 0, o2 = ovr2 ? ovr2[w] : 0, oB = o0 | o1 | o2;
            unsigned fm = 0;
            if (fxrow) for (int f = 0; f < nfix; f++) {
                if (y < fixr[f][1] || y >= fixr[f][1] + fixr[f][3]) continue;
                int lo = fixr[f][0] - w * 32, hi = fixr[f][0] + fixr[f][2] - w * 32;
                if (hi > 0 && lo < 32) {
                    unsigned m = ~0u;
                    if (lo > 0) m &= ~((1u << lo) - 1);
                    if (hi < 32) m &= (1u << hi) - 1;
                    fm |= m;
                }
            }
            if (!seen && !old && !cT && !cV && !oB && !fm) continue;
            n_words++;
            unsigned clip = ~0u;
            if (in_ovl) for (int o = 0; o < novl; o++) {
                if (y < ovl[o].y || y >= ovl[o].y + ovl[o].h) continue;
                int lo = ovl[o].x - w * 32, hi = ovl[o].x + ovl[o].w - w * 32;     /* overlay columns inside this word */
                if (hi > 0 && lo < 32) {
                    unsigned m = ~0u;
                    if (lo > 0) m &= ~((1u << lo) - 1);
                    if (hi < 32) m &= (1u << hi) - 1;
                    clip &= ~m;
                }
            }
            seen &= clip;
            cT &= clip & ~seen; cV &= clip & ~seen;                  /* traces cover the cursors */
            oB &= clip & ~seen & ~cT & ~cV; o0 &= oB; o1 &= oB; o2 &= oB;
            pb[w] = seen | cT | cV | oB;
            any_bits |= pb[w];
            unsigned erase = (old | fm) & ~(seen | cT | cV | oB) & clip;
            n_px += (unsigned)__builtin_popcount(seen) + (unsigned)__builtin_popcount(cT | cV); n_ov += (unsigned)__builtin_popcount(oB); n_er += (unsigned)__builtin_popcount(erase);
            unsigned done = 0;
            for (int p = 0; p < npa; p++) {
                unsigned m = A[p][w] & ~done & clip;
                if (!m) continue;
                done |= m;
                unsigned col = col_of[p / K], al = alpha_of[p % K];
                while (m) {
                    int b = 31 - __builtin_clz(m);
                    m &= ~(1u << b);
                    int x = w * 32 + b;
                    if (!(sweep_dbg & 2)) FBST(&frow[x], al == 255 ? (unsigned short)col : blend(brow[x], col, al));
                }
            }
            if (rs) {                                               /* references: behind the live traces, dim, in the colour of their channel */
                unsigned rd = done;
                for (int k = 0; k < NR; k++) {
                    unsigned m = rl[k] ? rA[k][w] & ~rd & clip : 0;
                    if (!m) continue;
                    rd |= m;
                    unsigned col = col_of[k & 1];
                    while (m) {
                        int b = 31 - __builtin_clz(m);
                        m &= ~(1u << b);
                        int x = w * 32 + b;
                        FBST(&frow[x], blend(brow[x], col, k >= NG0 ? cmp_alpha() : REF_ALPHA));
                    }
                }
            }
            for (unsigned m = cT | cV; m;) {
                int b = 31 - __builtin_clz(m);
                m &= ~(1u << b);
                int x = w * 32 + b;
                FBST(&frow[x], blend(brow[x], (cV >> b) & 1 ? COL_WAIT : COL_INFO, 255));
            }
            for (unsigned m = oB; m;) {
                int b = 31 - __builtin_clz(m);
                m &= ~(1u << b);
                int x = w * 32 + b;
                if (!(sweep_dbg & 1)) FBST(&frow[x], blend(brow[x], (o0 >> b) & 1 ? col_of[0] : (o1 >> b) & 1 ? col_of[1] : COL_TEXT2, 235));
            }
            while (erase) {
                int b = 31 - __builtin_clz(erase);
                erase &= ~(1u << b);
                int x = w * 32 + b;
                if (!(sweep_dbg & 4)) FBST(&frow[x], brow[x]);
            }
        }
        rowany[y] = any_bits != 0;
    }
    perf_cnt[PF_SW_ROWS] += n_rows; perf_cnt[PF_SW_WORDS] += n_words; perf_cnt[PF_SW_PX] += n_px; perf_cnt[PF_SW_ER] += n_er; perf_cnt[PF_SW_OV] += n_ov;
    prev_mn = mn; prev_mx = mx;
    prev_cur = cur_act;
    prev_ovl = overlay_lines_active();
    prev_oa = oa; prev_ob = ob;
    nfix = 0;
}

/* ldm/stm bursts: much faster than single accesses on this device */
#ifdef HOST
static inline void burst8(volatile unsigned *d, const unsigned *s) { for (int i = 0; i < 8; i++) wr32(d + i, s[i]); }
#else
static inline void burst8(volatile unsigned *d, const unsigned *s)
{
    __asm__ volatile("ldmia %1, {r2-r9}\n\tstmia %0, {r2-r9}" : : "r"(d), "r"(s) : "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "memory");
}
#endif
static void copy_words(volatile unsigned *d, const unsigned *s, int n)
{
    int i = 0;
    for (; i + 8 <= n; i += 8) burst8(d + i, s + i);
    for (; i < n; i++) wr32(d + i, s[i]);
}

/* layer compositor (docs/ui/paint_order.md): back = what the screen should show (all layers composed), bg = the background below every layer, bus_img = the bus view,
 * which is part of the base for the layers above it. Layers restore their rectangle from the base, draw into back and only mark the rectangle dirty;
 * ui_tick writes the union of the dirty rectangles to the frame buffer ONCE at the end (dflush), so no pixel is written twice per tick. */
static unsigned short bus_img[GW * GH] __attribute__((aligned(4)));
static int bus_base_on, bus_bx, bus_by, bus_bw, bus_bh;

/* base -> back for the pixels x0 .. x1 of row j (x0, x1 even) */
static void base_row(int j, int x0, int x1)
{
    int a = x0, b = x1;
    if (bus_base_on && j >= bus_by && j < bus_by + bus_bh) {
        int ba = bus_bx > x0 ? bus_bx : x0, bb = bus_bx + bus_bw < x1 ? bus_bx + bus_bw : x1;
        if (ba < bb) {
            if (ba > x0) copy_words((volatile unsigned *)&back[j * W + x0], (const unsigned *)&bg[j * W + x0], (ba - x0) / 2);
            copy_words((volatile unsigned *)&back[j * W + ba], (const unsigned *)&bus_img[(j - bus_by) * GW + (ba - bus_bx)], (bb - ba) / 2);
            a = bb;
        }
    }
    if (a < b) copy_words((volatile unsigned *)&back[j * W + a], (const unsigned *)&bg[j * W + a], (b - a) / 2);
}

/* base -> back for a row segment minus the clip rectangles ci .. clipn-1 */
static void restore_seg(int j, int a, int b, int ci)
{
    for (; ci < clipn; ci++) {
        const int *c = clipr[ci];
        if (j < c[1] || j >= c[1] + c[3] || a >= c[0] + c[2] || b <= c[0]) continue;
        if (a < c[0]) restore_seg(j, a, c[0], ci + 1);
        if (b > c[0] + c[2]) restore_seg(j, c[0] + c[2], b, ci + 1);
        return;
    }
    if (a < b) base_row(j, a, b);
}

/* base -> back, x and w must be even; the clip rectangles are left alone */
static void restore(int x, int y, int w, int h)
{
    for (int j = y; j < y + h; j++) restore_seg(j, x, x + w, 0);
}

/* dirty rectangles (back -> frame buffer at the end of the tick) */
#define MAXDIRTY 160
static int dr[MAXDIRTY][4], ndr, dfull;
/* annotation bubbles on the screen (draw_annotations): a copy over one of them means it has to be drawn again */
static unsigned ann_hash, ann_content;
static int ann_n, ann_rect[OV_MAXPRIM + 4][4], ann_dirty;

/* rectangle a minus rectangle b: up to four pieces */
static int rect_sub(const int *a, const int *b, int out[4][4])
{
    int ax1 = a[0] + a[2], ay1 = a[1] + a[3], bx1 = b[0] + b[2], by1 = b[1] + b[3], n = 0;
    if (b[0] >= ax1 || bx1 <= a[0] || b[1] >= ay1 || by1 <= a[1]) { for (int k = 0; k < 4; k++) out[0][k] = a[k]; return 1; }
    int y0 = a[1], y1 = ay1;
    if (b[1] > y0) { out[n][0] = a[0]; out[n][1] = y0; out[n][2] = a[2]; out[n][3] = b[1] - y0; n++; y0 = b[1]; }
    if (by1 < y1) { out[n][0] = a[0]; out[n][1] = by1; out[n][2] = a[2]; out[n][3] = y1 - by1; n++; y1 = by1; }
    if (b[0] > a[0]) { out[n][0] = a[0]; out[n][1] = y0; out[n][2] = b[0] - a[0]; out[n][3] = y1 - y0; n++; }
    if (bx1 < ax1) { out[n][0] = bx1; out[n][1] = y0; out[n][2] = ax1 - bx1; out[n][3] = y1 - y0; n++; }
    return n;
}

static void dadd(const int *r)
{
    if (r[2] <= 0 || r[3] <= 0) return;
    for (int i = 0; i < ann_n; i++)
        if (r[0] < ann_rect[i][0] + ann_rect[i][2] && r[0] + r[2] > ann_rect[i][0] && r[1] < ann_rect[i][1] + ann_rect[i][3] && r[1] + r[3] > ann_rect[i][1]) { ann_dirty = 1; break; }
    if (ndr >= MAXDIRTY) { dfull = 1; return; }
    for (int k = 0; k < 4; k++) dr[ndr][k] = r[k];
    ndr++;
}

/* mark a rectangle (even x and w) as changed: the parts under the clip rectangles are not (they belong to a higher layer) */
static void dmark(int x, int y, int w, int h)
{
    int pieces[16][4], np = 1;
    pieces[0][0] = x; pieces[0][1] = y; pieces[0][2] = w; pieces[0][3] = h;
    for (int c = 0; c < clipn && np; c++) {
        int out[16][4], no = 0;
        for (int i = 0; i < np; i++) {
            int sub[4][4], n = rect_sub(pieces[i], clipr[c], sub);
            for (int k = 0; k < n && no < 16; k++) { for (int m = 0; m < 4; m++) out[no][m] = sub[k][m]; no++; }
        }
        np = no;
        for (int i = 0; i < np; i++) for (int m = 0; m < 4; m++) pieces[i][m] = out[i][m];
    }
    for (int i = 0; i < np; i++) dadd(pieces[i]);
}

/* write the union of the dirty rectangles to the frame buffer: every pixel at most once */
static void dflush(void)
{
    if (dfull) { copy_words((volatile unsigned *)fb, (const unsigned *)back, W * H / 2); ndr = 0; dfull = 0; return; }
    if (!ndr) return;
    int y0 = H, y1 = 0;
    for (int i = 0; i < ndr; i++) { if (dr[i][1] < y0) y0 = dr[i][1]; if (dr[i][1] + dr[i][3] > y1) y1 = dr[i][1] + dr[i][3]; }
    if (y0 < 0) y0 = 0;
    if (y1 > H) y1 = H;
    for (int j = y0; j < y1; j++) {
        int sa[MAXDIRTY], sb[MAXDIRTY], n = 0;
        for (int i = 0; i < ndr; i++) {
            if (j < dr[i][1] || j >= dr[i][1] + dr[i][3]) continue;
            int a = dr[i][0], b = dr[i][0] + dr[i][2], k = n++;
            while (k > 0 && sa[k - 1] > a) { sa[k] = sa[k - 1]; sb[k] = sb[k - 1]; k--; }
            sa[k] = a; sb[k] = b;
        }
        int a = 0, b = 0, have = 0;
        for (int i = 0; i < n; i++) {
            if (have && sa[i] <= b) { if (sb[i] > b) b = sb[i]; continue; }
            if (have) copy_words((volatile unsigned *)&fb[j * W + a], (const unsigned *)&back[j * W + a], (b - a) / 2);
            a = sa[i]; b = sb[i]; have = 1;
        }
        if (have) copy_words((volatile unsigned *)&fb[j * W + a], (const unsigned *)&back[j * W + a], (b - a) / 2);
    }
    ndr = 0;
}

/* back -> frame buffer at once (outside the tick: splash); x and w must be even */
static void copy_rect(int x, int y, int w, int h)
{
    for (int j = y; j < y + h; j++)
        copy_words((volatile unsigned *)&fb[j * W + x], (const unsigned *)&back[j * W + x], w / 2);
}


static void measure_s(const signed char *s, unsigned period_ns, struct meas *m)
{
    int lo = 127, hi = -128;
    long long sum = 0;
    static unsigned hist[256];
    for (int i = 0; i < 256; i++) hist[i] = 0;
    for (int i = 0; i < NSAMP; i++) { int v = s[i]; hist[v + 128]++; sum += v; if (v < lo) lo = v; if (v > hi) hi = v; }
    int mean = (int)(sum / NSAMP);
    /* 0.5 % / 99.5 % percentiles */
    unsigned acc = 0, p_lo = 0, p_hi = 255, lim = NSAMP / 200;
    for (unsigned i = 0; i < 256; i++) { acc += hist[i]; if (acc > lim) { p_lo = i; break; } }
    acc = 0;
    for (int i = 255; i >= 0; i--) { acc += hist[i]; if (acc > lim) { p_hi = (unsigned)i; break; } }
    m->pp_counts = (int)p_hi - (int)p_lo;
    m->mid = ((int)p_lo + (int)p_hi) / 2 - 128;
    unsigned long long sq = 0;
    for (int i = 0; i < NSAMP; i++) { long long d = s[i] - mean; sq += (unsigned long long)(d * d); }
    unsigned rms100 = isqrt(sq * 10000ULL / NSAMP);
    m->rms_x100 = rms100;
    /* frequency: rising crossings of the mid level with hysteresis, interpolated in 1/256 sample */
    int mid = ((int)p_lo + (int)p_hi) / 2 - 128, hyst = m->pp_counts / 8 + 1;
    int armed = s[0] < mid - hyst;
    long long first = 0, lastc = 0;
    static long long crs[1024];                                          /* the crossings, to judge how regular they are */
    int ncross = 0;
    for (int i = 1; i < NSAMP; i++) {
        if (s[i] < mid - hyst) armed = 1;
        else if (armed && s[i] >= mid) {
            int j = i;
            while (j > 0 && s[j - 1] >= mid) j--;                            /* first sample at or above mid */
            int a = s[j - 1], b = s[j];
            long long pos = (long long)j * 256 - (b > a ? (long long)(b - mid) * 256 / (b - a) : 0);
            if (!ncross) first = pos;
            lastc = pos;
            if (ncross < 1024) crs[ncross] = pos;
            ncross++;
            armed = 0;
        }
    }
    int regular = 1;
    if (ncross >= 3) {  /* noise crosses the middle all the time but has no period; the intervals of a repeating signal agree */
        int n = ncross < 1024 ? ncross : 1024;
        long long mean = (crs[n - 1] - crs[0]) / (n - 1), dev = 0;
        for (int i = 1; i < n; i++) { long long d = crs[i] - crs[i - 1] - mean; dev += d < 0 ? -d : d; }
        regular = mean > 0 && dev / (n - 1) * 100 <= mean * 35;           /* mean absolute deviation of the intervals within 35 % of the interval */
    }
    if (ncross >= 3 && m->pp_counts > 6 && regular) {
        unsigned long long per256 = (unsigned long long)(lastc - first) / (unsigned)(ncross - 1);
        m->f_mhz = per256 && period_ns ? 256000000000000ULL / (per256 * period_ns) : 0;
    } else m->f_mhz = 0;
    /* shape */
    unsigned lowcnt = 0, highcnt = 0, midcnt = 0;
    int span = (int)p_hi - (int)p_lo;
    int t_lo = (int)p_lo - 128 + span / 4, t_hi = (int)p_lo - 128 + span * 3 / 4;
    for (int i = 0; i < NSAMP; i++) {
        int v = s[i];
        if (v < t_lo) lowcnt++; else if (v > t_hi) highcnt++; else midcnt++;
    }
    int peak = (hi - mean) > (mean - lo) ? hi - mean : mean - lo;
    unsigned crest100 = rms100 ? (unsigned)(peak * 10000) / rms100 : 0;
    if (span > 6 && lowcnt + highcnt > NSAMP * 9 / 10 && midcnt < NSAMP / 10) m->shape = 2;
    else if (span > 6 && crest100 > 130 && crest100 < 155) m->shape = 1;
    else m->shape = 0;
}

static void measure(int c, unsigned period_ns, struct meas *m)
{
    const signed char *s = proc_samples(c);
    if (!s) { for (unsigned i = 0; i < sizeof *m; i++) ((char *)m)[i] = 0; return; }
    measure_s(s, period_ns, m);
}

void measure_rec(int c, struct meas *m) { measure_s(rec.ch[c], sample_period_ns(cfg.tb), m); }

static void minimap(void)
{
    const int x = 178, y = 6, w = 220, h = 20;
    for (int c = 0; c < 2; c++) {
        if (!vert_on(c)) continue;
        const signed char *sm = proc_samples(c);
        for (int col = 0; col < w - 4; col++) {
            int a0 = col * NSAMP / (w - 4), a1 = (col + 1) * NSAMP / (w - 4);
            if (a1 <= a0) a1 = a0 + 1;
            int lo = 127, hi = -128;
            for (int i = a0; i < a1; i++) { int v = sm[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
            int y0 = y + 2 + (h - 4) * (127 - hi) / 255, y1 = y + 2 + (h - 4) * (127 - lo) / 255;
            fill(x + 2 + col, y0, 1, y1 - y0 + 1, c ? COL_CH2 : COL_CH1, 217);
        }
    }
    int vx0 = x + 2 + horiz_start() * (w - 4) / NSAMP, vx1 = x + 2 + (horiz_start() + horiz_span()) * (w - 4) / NSAMP;       /* the window that the screen shows (horiz.c) */
    if (vx1 < vx0 + 2) vx1 = vx0 + 2;
    fill(x + 2, y + 1, vx0 - x - 2, h - 2, COL_BG, 140);
    fill(vx1, y + 1, x + w - 2 - vx1, h - 2, COL_BG, 140);
    fill(vx0, y, vx1 - vx0, 1, COL_TEXT2, 230);
    fill(vx0, y + h - 1, vx1 - vx0, 1, COL_TEXT2, 230);
    fill(vx0, y, 1, h, COL_TEXT2, 230);
    fill(vx1 - 1, y, 1, h, COL_TEXT2, 230);
    int tx = x + 2 + CENTER * (w - 4) / NSAMP;
    for (int r = 0; r < 5; r++) fill(tx - (4 - r), y - 1 + r, 2 * (4 - r) + 1, 1, COL_TRIG, 255);
}

static void line(int x0, int y0, int x1, int y1, unsigned c, unsigned a)
{
    int dx = x1 > x0 ? x1 - x0 : x0 - x1, sx = x0 < x1 ? 1 : -1;
    int dy = y1 > y0 ? y0 - y1 : y1 - y0, sy = y0 < y1 ? 1 : -1;
    int err = dx + dy;
    for (;;) {
        fill(x0, y0, 1, 1, c, a);
        if (x0 == x1 && y0 == y1) break;
        int e2 = 2 * err;
        if (e2 >= dy) { err += dy; x0 += sx; }
        if (e2 <= dx) { err += dx; y0 += sy; }
    }
}

static long long hist_v[6][NHIST];
static int hist_n[6];

static int spark_push = 1;                      /* 0 while stopped: do not fill the sparklines with the same record */

static void sparkline(int card, long long v, int x, int y, unsigned col)
{
    long long *h = hist_v[card];
    if (spark_push) {
        if (hist_n[card] == NHIST) { for (int i = 1; i < NHIST; i++) h[i - 1] = h[i]; hist_n[card]--; }
        h[hist_n[card]++] = v;
    }
    if (!hist_n[card]) return;
    long long lo = h[0], hi = h[0];
    for (int i = 1; i < hist_n[card]; i++) { if (h[i] < lo) lo = h[i]; if (h[i] > hi) hi = h[i]; }
    int px = 0, py = 0;
    for (int i = 0; i < hist_n[card]; i++) {
        int yy = y + 64 - (hi > lo ? (int)((h[i] - lo) * 9 / (hi - lo)) : 4);
        int xx = x + 10 + i * 6 / 5;
        if (i) line(px, py, xx, yy, col, 140);
        px = xx; py = yy;
    }
}

/* one card of the right column: main value, unit, sub line (right, grey or amber for a plus-minus), sparkline of the raw values */
static void card(int k, int chan, const char *val, const char *unit, const char *sub, unsigned subcol, long long histv)
{
    int x = 670, y = 34 + k * 74;
    unsigned col = chan == 1 ? COL_CH1 : chan == 3 ? COL_MATH : COL_CH2;
    value_unit(x + 10, y + 42, val, unit, F_S);
    sparkline(k, histv, x, y, col);
    if (*sub) text(F_XS, x + 130 - 10, y + 62, sub, subcol, 'r');
}

static void panel(int x, int y, int w, int h, unsigned c, unsigned a)
{
    fill(x + 2, y, w - 4, 1, c, a);
    fill(x + 1, y + 1, w - 2, 1, c, a);
    fill(x, y + 2, w, h - 4, c, a);
    fill(x + 1, y + h - 2, w - 2, 1, c, a);
    fill(x + 2, y + h - 1, w - 4, 1, c, a);
}

/* external card (link command 0x73): title, two lines, accent colour, time to live */
static char ext_title[40], ext_l1[64], ext_l2[64];
static unsigned ext_accent, ext_expires;

static void copy_clip(char *dst, const char *src, int max_chars)
{
    int n = 0;
    while (*src && n < max_chars - 1) {                       /* count characters, not bytes: skip UTF-8 continuation bytes */
        unsigned char c = (unsigned char)*src;
        if (c >= 0x80 && c < 0xC0) { dst[n++] = *src++; continue; }
        if (n >= max_chars - 2 && c >= 0xC0) break;
        dst[n++] = *src++;
    }
    dst[n] = 0;
}

void ui_set_card(const char *title, const char *l1, const char *l2, int accent, unsigned ttl_s)
{
    copy_clip(ext_title, title, 34);
    copy_clip(ext_l1, l1, 46);
    copy_clip(ext_l2, l2, 46);
    const unsigned acc[4] = {COL_INFO, COL_RUN, COL_WAIT, COL_STOP};
    ext_accent = acc[accent & 3];
    ext_expires = ttl_s ? os_now_ms() + ttl_s * 1000u : 0;
    if (ttl_s && !ext_expires) ext_expires = 1;
#ifdef HOST
    {  /* host tests: every card that is set is logged as "title|line 1|line 2" in $OTD_TMP/card.log */
        const char *d = os_getenv("OTD_TMP");
        char path[300], *q = path;
        q = put_str(q, d ? d : "."); q = put_str(q, "/card.log"); *q = 0;
        long fd = os_open(path, OS_WR_APPEND, 0644);
        if (fd >= 0) {
            char b[200], *p2 = put_str(b, ext_title);
            *p2++ = '|'; p2 = put_str(p2, ext_l1); *p2++ = '|'; p2 = put_str(p2, ext_l2); *p2++ = '\n';
            os_write(fd, b, p2 - b); os_close(fd);
        }
    }
#endif
}

static int ext_card_active(void)
{
    if (!ext_expires) return 0;
    if ((int)(os_now_ms() - ext_expires) >= 0) { ext_expires = 0; return 0; }
    return 1;
}

/* KEY FACT toast: the stable values of one channel or of both. DISPLAY > MEASURE > TOAST CH: Auto = the channel(s) with a stable signal, CH1, CH2 = that one.
 * The title names the channel(s): "KEY FACT · CH1", "KEY FACT · CH2", "KEY FACT · CH1 + CH2". */
static char tst_title[40], tst_l1[48], tst_l2[48];
static int tst_n;                                                    /* channels in the toast now: 0 none, 1, 2 */
static int tst_valid(int c)
{
    const struct mres *r = meas_calm(c);
    return rec.valid && vert_on(c) && (r->have & 15) == 15 && r->f_ok && r->n >= 8;  /* only what the calm gate has accepted */
}
static char *tst_fact(char *p, int c)                                /* "714 Hz sine, 37 mVpp" */
{
    const struct mres *r = meas_calm(c);
    char fv[24], pv[24];
    const char *fu = meas_fmt_freq(fv, r->f_mhz, r->f_unst ? meas_sig_digits(r->f_ppm) : 5);
    unsigned step = r->pp_unst ? meas_pm_step(r->pp_sd_uv) : meas_step_uv(r->pp_uv, vert_uv(c));
    const char *pu = meas_fmt_uv(pv, r->pp_uv, step);
    p = put_str(p, fv); p = put_str(p, " "); p = put_str(p, fu);
    p = put_str(p, r->shape == 1 ? " sine, " : r->shape == 2 ? " square, " : " signal, ");
    p = put_str(p, pv); p = put_str(p, " "); p = put_str(p, pu); p = put_str(p, "pp");
    return p;
}
static void tst_build(int trigd)
{
    int v[2] = {tst_valid(0), tst_valid(1)}, sel[2];
    sel[0] = toast_chan == 2 ? 0 : v[0];                           /* CH2 only: CH1 is left out; CH1 only: CH2 is left out; Auto: every channel that has a stable signal */
    sel[1] = toast_chan == 1 ? 0 : v[1];
    tst_n = sel[0] + sel[1];
    tst_title[0] = tst_l1[0] = tst_l2[0] = 0;
    if (!tst_n) return;
    char *p = put_str(tst_title, "KEY FACT · ");
    if (tst_n == 2) {
        p = put_str(p, "CH1 + CH2"); *p = 0;
        for (int c = 0; c < 2; c++) {
            char *q = put_str(c ? tst_l2 : tst_l1, c ? "CH2 " : "CH1 ");
            q = tst_fact(q, c);
            const struct mres *r = meas_calm(c);
            if (r->f_unst || r->pp_unst) q = put_str(q, " ~");           /* an unsteady value */
            *q = 0;
        }
        return;
    }
    int c = sel[0] ? 0 : 1;
    p = put_str(p, c ? "CH2" : "CH1"); *p = 0;
    char *q = tst_fact(tst_l1, c); *q = 0;
    const struct mres *r = meas_calm(c);
    char pm[24];
    q = tst_l2;
    if (r->f_unst || r->pp_unst) {
        unsigned step = r->pp_unst ? meas_pm_step(r->pp_sd_uv) : meas_step_uv(r->pp_uv, vert_uv(c));
        q = put_str(q, "noisy:");
        if (r->f_unst) { q = put_str(q, " ±"); q = meas_fmt_pm_freq(q, r->f_ppm); q = put_str(q, " %"); }
        if (r->pp_unst) { const char *u2 = meas_fmt_uv(pm, r->pp_sd_uv, step); q = put_str(q, " ±"); q = put_str(q, pm); q = put_str(q, " "); q = put_str(q, u2); }
    } else q = put_str(q, c == 0 ? (trigd ? "edge trigger locked" : "free running (auto trigger)") : "stable signal");
    *q = 0;
}
int ui_toast_info(char *out)                                         /* link 0x6e op 25: [n channels] title 0 line1 0 line2 0 */
{
    char *p = out;
    *p++ = (char)tst_n;
    p = put_str(p, tst_title); *p++ = 0; p = put_str(p, tst_l1); *p++ = 0; p = put_str(p, tst_l2); *p++ = 0;
    return (int)(p - out);
}

static void toast(int x, int y, const char *title, unsigned accent, const char *l1, const char *l2)
{
    int w = TOAST_W, h = TOAST_H;
    panel(x, y, w, h, COL_PANEL, 240);
    fill(x, y + 8, 4, h - 16, accent, 255);
    text(F_XS, x + 14, y + 16, title, accent, 'l');
    text(F_S, x + 14, y + 34, l1, COL_TEXT, 'l');
    text(F_S, x + 14, y + 51, l2, COL_TEXT2, 'l');
}

static void add_ovl(int x, int y, int w, int h)
{
    if (novl < MAXOVL) { ovl[novl].x = x - GX; ovl[novl].y = y - GY; ovl[novl].w = w; ovl[novl].h = h; novl++; }
}

#define POP_W 200
#define POP_H 120
#define POP_Y (GY + 8)
#define POP_HX (GX + GW - POP_W - 8)
#define POP_SX (POP_HX - POP_W - 8)
#define POP_PX (GX + 8)                                  /* the peak table: second row at the left, below the remote ticker */
#define PK_Y (POP_Y + POP_H + 8)
#define TR_W 300                                         /* trend popup under the two popups */
#define TR_H 100
#define TR_X (GX + GW - TR_W - 8)
#define TR_Y (POP_Y + POP_H + 8)
#define PLOT_X 4
#define PLOT_Y 22
#define PLOT_W 192
#define PLOT_H 56

static struct hist_res hres;
static struct spec_res sres;

static void pop_frame(int x, int y, const char *title, unsigned col)
{
    panel(x, y, POP_W, POP_H, COL_PANEL, 238);
    fill(x, y + 6, 3, POP_H - 12, col, 255);
    text(F_XS, x + 10, y + 14, title, col, 'l');
}

static char *put_signed_v(char *p, long long uv, unsigned cnt)    /* microvolts as +1.23 V / -20.0 mV (cnt: uV per count of the channel) */
{
    return meas_put_signed_uv(p, uv, cnt);
}

static void draw_hist(int x, int y)
{
    pop_frame(x, y, "LEVELS", COL_TEXT);
    text(F_XS, x + POP_W - 6, y + 14, "counts per level", COL_TEXT3, 'r');
    fill(x + PLOT_X, y + PLOT_Y + PLOT_H, PLOT_W, 1, COL_TEXT3, 255);
    unsigned mx = hres.maxbin[0] > hres.maxbin[1] ? hres.maxbin[0] : hres.maxbin[1];
    if (!mx) mx = 1;
    for (int c = 0; c < 2; c++) {
        unsigned col = col_of[c];
        for (int b = 0; b < HBINS; b++) {
            int h = (int)((unsigned long long)hres.bin[c][b] * (PLOT_H - 6) / mx);
            if (!h && hres.bin[c][b]) h = 1;
            fill(x + PLOT_X + b * 3, y + PLOT_Y + PLOT_H - h, 3 - c, h, col, 170);
        }
        for (int k = 0; k < 2; k++) {                              /* markers on the peaks */
            int pb = hres.pk[c][k];
            if (pb < 0 || (hres.kind[c] == 0)) continue;
            int px = x + PLOT_X + pb * 3 + 1;
            int h = (int)((unsigned long long)hres.bin[c][pb] * (PLOT_H - 6) / mx);
            for (int r = 0; r < 4; r++) fill(px - (3 - r), y + PLOT_Y + PLOT_H - h - 7 + r, 2 * (3 - r) + 1, 1, col, 255);
        }
    }
    for (int c = 0; c < 2; c++) {
        char b[48], *p = put_str(b, c ? "CH2 " : "CH1 ");
        if (hres.kind[c] == 1) {
            p = put_str(p, "digital ");
            p = put_signed_v(p, hres.hi_uv[c], vert_uv(c)); p = put_str(p, " / "); p = put_signed_v(p, hres.lo_uv[c], vert_uv(c));
        } else if (hres.kind[c] == 2) {
            p = put_str(p, "DC "); p = put_signed_v(p, hres.hi_uv[c], vert_uv(c));
        } else p = put_str(p, "analog (no levels)");
        *p = 0;
        text(F_XS, x + 10, y + PLOT_Y + PLOT_H + 17 + c * 13, b, col_of[c], 'l');
    }
}


/* knob lab: one big bar per decoding variant (see menu.c); the bar grows with the steps counted, right = positive */
#define LAB_X (GX + 20)
#define LAB_Y (GY + 12)
#define LAB_W 600
#define LAB_H 376
static void draw_lab(void)
{
    panel(LAB_X, LAB_Y, LAB_W, LAB_H, COL_PANEL, 244);
    int e = text(F_SB, LAB_X + 14, LAB_Y + 24, "KNOB LAB", COL_TEXT, 'l');
    char b[64], *p = put_str(b, "turn a knob: ");
    p = put_str(p, lab_knob_name()[0] ? lab_knob_name() : "(none yet)");
    *p = 0;
    text(F_XS, e + 14, LAB_Y + 24, b, COL_INFO, 'l');
    text(F_XS, LAB_X + LAB_W - 14, LAB_Y + 24, "say which bar feels best", COL_TEXT3, 'r');
    int cx = LAB_X + LAB_W / 2, bw = LAB_W / 2 - 70;
    for (int v = 0; v < lab_count(); v++) {
        int y = LAB_Y + 46 + v * 54;
        text(F_XS, LAB_X + 14, y + 10, lab_name(v), COL_TEXT2, 'l');
        fill(LAB_X + 14, y + 16, LAB_W - 28, 26, COL_BG, 255);
        int val = lab_value(v), n = val < 0 ? -val : val;
        int w = n * bw / 24;
        if (w > bw) w = bw;
        unsigned age = lab_age_ms(v);
        unsigned col = age < 150 ? COL_RUN : COL_INFO;               /* green flash while a step has just happened */
        if (val >= 0) fill(cx, y + 18, w, 22, col, 255); else fill(cx - w, y + 18, w, 22, col, 255);
        fill(cx - 1, y + 14, 2, 30, COL_TEXT, 255);
        char t[16], *q = t;
        if (val < 0) *q++ = '-';
        q = put_uint(q, (unsigned)n);
        *q = 0;
        text(F_SB, LAB_X + LAB_W - 22, y + 36, t, COL_TEXT, 'r');
    }
}

static const char *const chan_n[3] = {"CH1", "CH2", "M"};

static void draw_spec(int x, int y)
{
    pop_frame(x, y, "SPECTRUM", COL_TEXT);
    char b[48], v[16];
    unsigned rate = 1000000000u / (period_ns_cur ? period_ns_cur : 1);
    char *p = put_str(b, spec_window ? "Hann 0.." : "Rect 0..");
    const char *u = meas_fmt_freq(v, (unsigned long long)rate * 500, 3);
    p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u); *p = 0;
    text(F_XS, x + POP_W - 6, y + 14, b, COL_TEXT3, 'r');
    fill(x + PLOT_X, y + PLOT_Y + PLOT_H, PLOT_W, 1, COL_TEXT3, 255);
    int floor_lg = sres.top - 160;                                   /* 60 dB of range */
    int nrow = 0;
    for (int c = 0; c < 3; c++) {
        if (!sres.have[c]) continue;
        int prev = -1;
        for (int col = 0; col < PLOT_W; col++) {
            int k0 = 1 + col * (NFFT / 2 - 1) / PLOT_W, k1 = 1 + (col + 1) * (NFFT / 2 - 1) / PLOT_W, lg = 0;
            if (k1 <= k0) k1 = k0 + 1;
            for (int k = k0; k < k1 && k < NFFT / 2; k++) if (sres.lg[c][k] > lg) lg = sres.lg[c][k];
            int h = (lg - floor_lg) * (PLOT_H - 4) / 160;
            if (h < 0) h = 0;
            if (h > PLOT_H - 4) h = PLOT_H - 4;
            if (prev >= 0 && prev < h - 1) fill(x + PLOT_X + col, y + PLOT_Y + PLOT_H - h, 1, h - prev, col_of[c], 200);
            else fill(x + PLOT_X + col, y + PLOT_Y + PLOT_H - h, 1, h, col_of[c], c ? 150 : 190);
            prev = h;
        }
    }
    int rows3 = sres.have[2];                                        /* with M three lines: tighter */
    for (int c = 0; c < 3; c++) {
        if (!sres.have[c] && c == 2) continue;
        char *q = put_str(b, chan_n[c]);
        q = put_str(q, " peak ");
        if (sres.peak_mhz[c]) { u = meas_fmt_freq(v, sres.peak_mhz[c], 3); q = put_str(q, v); q = put_str(q, " "); q = put_str(q, u); }
        else q = put_str(q, "-");
        *q = 0;
        text(F_XS, x + 10, y + PLOT_Y + PLOT_H + (rows3 ? 14 + nrow * 12 : 17 + nrow * 13), b, col_of[c], 'l');
        nrow++;
    }
}

/* the peak table of one channel: the 5 largest peaks (frequency, level against the largest) and the THD of the 2nd .. 5th harmonic */
static void draw_peaks(int x, int y)
{
    int c = spec_src < 0 || spec_src > 2 ? 0 : spec_src;
    pop_frame(x, y, "PEAKS", col_of[c]);
    char b[48], v[16];
    char *p = put_str(b, chan_n[c]); p = put_str(p, spec_window ? " Hann" : " Rect"); *p = 0;
    text(F_XS, x + POP_W - 6, y + 14, b, COL_TEXT3, 'r');
    struct spec_peaks pk;
    spec_peaks(&sres, c, &pk);
    if (!pk.n) text(F_XS, x + 10, y + 40, sres.have[c] ? "no peak" : (c == 2 ? "M is off" : "no data"), COL_TEXT2, 'l');
    for (int i = 0; i < pk.n; i++) {
        const char *u = meas_fmt_freq(v, pk.p[i].f_mhz, 4);
        p = put_uint(b, (unsigned)i + 1); p = put_str(p, "  "); p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u); *p = 0;
        int yy = y + 30 + i * 14;
        text(F_XS, x + 10, yy, b, i ? COL_TEXT2 : COL_TEXT, 'l');
        int d = pk.p[i].db10;
        p = b;
        if (i) { p = put_str(p, "-"); p = put_fixed(p, (unsigned long long)(d < 0 ? -d : d), 1); p = put_str(p, " dB"); }
        else p = put_str(p, "0 dB");
        *p = 0;
        text(F_XS, x + POP_W - 8, yy, b, i ? COL_TEXT3 : COL_TEXT2, 'r');
    }
    fill(x + 8, y + POP_H - 24, POP_W - 16, 1, COL_TEXT3, 120);
    if (pk.thd_ok) {
        p = put_str(b, "THD 2..5  "); p = put_fixed(p, pk.thd_x100, 2); p = put_str(p, " %"); *p = 0;
    } else put_str(b, "THD -");
    text(F_XS, x + 10, y + POP_H - 9, b, COL_WAIT, 'l');
}

/* the trend: the last 10 minutes of the chosen measurement, newest at the right edge, with the mean as a dotted line */
static void draw_trend(int x, int y)
{
    panel(x, y, TR_W, TR_H, COL_PANEL, 238);
    int c = trend_chan(), m = trend_meas();
    unsigned col = col_of[c < 0 || c > 2 ? 0 : c];
    fill(x, y + 6, 3, TR_H - 12, col, 255);
    char b[64], *p = put_str(b, "TREND "); p = put_str(p, chan_n[c < 0 || c > 2 ? 0 : c]); p = put_str(p, " "); p = put_str(p, meas_name(m)); *p = 0;
    text(F_XS, x + 10, y + 14, b, col, 'l');
    struct trend_info ti;
    trend_info_get(&ti);
    text(F_XS, x + TR_W - 6, y + 14, "last 10 min", COL_TEXT3, 'r');
    const int px = x + 8, py = y + 20, pw = 284, ph = 44;
    fill(px, py + ph, pw, 1, COL_TEXT3, 255);
    if (ti.valid_n) {
        long long lo = ti.min, hi = ti.max;
        if (hi == lo) { lo -= 1; hi += 1; }
        int mean_y = py + ph - 2 - (int)((ti.mean - lo) * (ph - 4) / (hi - lo));
        for (int xx = 0; xx < pw; xx += 4) fill(px + xx, mean_y, 2, 1, COL_TEXT3, 200);
        int lx = 0, ly = 0, have = 0;
        for (int i = 0; i < ti.n; i++) {
            long long v;
            int ok = trend_at(i, &v);
            if (!ok) { have = 0; continue; }
            int xx = px + (TREND_N - ti.n + i) * (pw - 1) / (TREND_N - 1);
            int yy = py + ph - 2 - (int)((v - lo) * (ph - 4) / (hi - lo));
            if (have) line(lx, ly, xx, yy, col, 230); else fill(xx, yy, 1, 1, col, 230);
            lx = xx; ly = yy; have = 1;
        }
    } else text(F_XS, px + pw / 2, py + ph / 2 + 4, "collecting (1 value per second)", COL_TEXT3, 'c');
    text(F_XS, px, y + 77, "-10 min", COL_TEXT3, 'l');
    text(F_XS, px + pw, y + 77, "now", COL_TEXT3, 'r');
    if (ti.valid_n) {
        char a[24], d[24], e[24];
        trend_fmt(a, m, ti.min); trend_fmt(d, m, ti.max); trend_fmt(e, m, ti.mean);
        p = put_str(b, "min "); p = put_str(p, a); p = put_str(p, "  max "); p = put_str(p, d); p = put_str(p, "  avg "); p = put_str(p, e); *p = 0;
        text(F_XS, x + 10, y + 94, b, COL_TEXT, 'l');
    } else text(F_XS, x + 10, y + 94, "min -  max -  avg -", COL_TEXT3, 'l');
}

static void fmt_pm_uv(char *out, unsigned sd_uv, unsigned step)
{
    char t[24];
    const char *u = meas_fmt_uv(t, sd_uv, step);
    char *p = put_str(out, "±"); p = put_str(p, t); p = put_str(p, " "); p = put_str(p, u); *p = 0;
}

/* the i-th measurement (enum order) that is not one of the three chosen for channel c: the lower half of the right column when it shows one channel only */
static int extra_meas(int c, int i)
{
    for (int m = 0; m < NMEAS; m++) {
        if (m == meas_sel[c][0] || m == meas_sel[c][1] || m == meas_sel[c][2]) continue;
        if (i-- == 0) return m;
    }
    return M_FREQ;
}

static char card_txt[6][3][48];
static unsigned card_changes;  /* how often a card text changed while the same measurement stood in the slot (0 for a steady signal) */
unsigned ui_card_changes(void) { return card_changes; }                           /* the texts of the six cards as drawn: value, unit, sub line (link 0x6e op 27, tests) */
int ui_card_text(int k, char *out)                        /* "value|unit|sub" */
{
    if (k < 0 || k > 5) return 0;
    char *p = put_str(out, card_txt[k][0]); *p++ = '|'; p = put_str(p, card_txt[k][1]); *p++ = '|'; p = put_str(p, card_txt[k][2]); *p = 0;
    return (int)(p - out);
}

/* The cards show the calm values (stat.c meas_calm / xmeas_calm): a quantity that has not been accepted yet, or that never settles, is the quiet placeholder "-" /
 * "measuring"; an accepted value stays as it is until the signal really changes (docs/ui/stable_display.md). */
static void measure_card(int k, int c, int m)             /* card k (0..5) shows measurement m of channel c (2 = M) */
{
    char buf[40], buf2[48], buf3[40], *p;
    const struct mres *r = meas_calm(c);
    const char *unit = "", *sub = "";
    unsigned subcol = COL_TEXT3;
    long long histv = 0;
    unsigned cnt = vert_uv(c);                                          /* uV per count of the channel (M: of CH1) */
    buf[0] = buf2[0] = 0;
    if (m == M_FREQ) {
        if (!(r->have & 1)) { buf[0] = '-'; buf[1] = 0; sub = "measuring"; }
        else if (r->f_ok) {
            unit = meas_fmt_freq(buf, r->f_mhz, r->f_unst ? meas_sig_digits(r->f_ppm) : 5);
            if (r->f_unst) { p = put_str(buf2, "±"); p = meas_fmt_pm_freq(p, r->f_ppm); p = put_str(p, " %"); *p = 0; sub = buf2; subcol = COL_WAIT; }
            else sub = "stable";
        } else {
            unit = meas_fmt_freq(buf, 0, 5);
            sub = "no period";
        }
        histv = (long long)r->f_mhz;
    } else if (m == M_PKPK) {
        if (!(r->have & 2) || !(r->have & 4)) { buf[0] = '-'; buf[1] = 0; sub = "measuring"; }
        else if (r->pp_unst) {
            unsigned step = meas_pm_step(r->pp_sd_uv);
            unit = meas_fmt_uv(buf, r->pp_uv, step);
            const char *u2 = meas_fmt_uv(buf3, r->pp_sd_uv, step);
            p = put_str(buf2, "±"); p = put_str(p, buf3); p = put_str(p, " "); p = put_str(p, u2); *p = 0;
            subcol = COL_WAIT;
            sub = buf2;
        } else {
            unit = meas_fmt_uv(buf, r->pp_uv, meas_step_uv(r->pp_uv, cnt));
            const char *u2 = meas_fmt_uv(buf3, r->rms_uv, meas_step_uv(r->rms_uv, cnt));
            p = put_str(buf2, "ac "); p = put_str(p, buf3); p = put_str(p, " "); p = put_str(p, u2); *p = 0;
            sub = buf2;
        }
        histv = (long long)r->pp_uv;
    } else if (m == M_SHAPE) {
        if (!(r->have & 8)) { buf[0] = '-'; buf[1] = 0; sub = "measuring"; }
        else { p = put_str(buf, r->shape == 1 ? "SINE" : r->shape == 2 ? "SQUARE" : "SIGNAL"); *p = 0; sub = r->shape_pct < 75 ? "mixed" : ""; }
        histv = r->shape;
    } else {
        const struct xres *x = xmeas_calm(c, m);
        int time = m == M_PERIOD || m == M_PWPOS || m == M_PWNEG || m == M_RISE || m == M_FALL;
        histv = x->v;
        if (!x->have) {
            buf[0] = '-'; buf[1] = 0;
            sub = "measuring";
        } else if (!x->ok) {
            buf[0] = '-'; buf[1] = 0;
            sub = time || m == M_DUTY || m == M_OVER ? "no edge" : "measuring";
        } else if (time) {
            long long ts_ps = (long long)period_ns_cur * 1000;
            if (x->unres) {                                            /* an edge of fewer than three samples: only a bound, never a number */
                buf[0] = '<';
                unit = meas_fmt_time(buf + 1, 3 * ts_ps, 3);
                sub = "unresolved"; subcol = COL_WAIT;
            } else {
                unit = meas_fmt_time(buf, x->v, x->unst ? meas_sig_digits(x->ppm) : 4);
                if (x->unst) { p = put_str(buf2, "±"); p = meas_fmt_pm_freq(p, x->ppm); p = put_str(p, " %"); *p = 0; sub = buf2; subcol = COL_WAIT; }
                else sub = "stable";
            }
        } else if (m == M_DUTY || m == M_OVER) {
            p = put_fixed(buf, (unsigned long long)(x->v < 0 ? 0 : x->v), 1); *p = 0;
            unit = "%";
            if (x->unst) { p = put_str(buf2, "±"); p = put_fixed(p, x->sd, 1); p = put_str(p, " %"); *p = 0; sub = buf2; subcol = COL_WAIT; }
            else sub = m == M_OVER ? "of amplitude" : "stable";
        } else {
            unsigned step = x->unst ? meas_pm_step(x->sd) : meas_step_uv((unsigned long long)(x->v < 0 ? -x->v : x->v), cnt);
            unit = meas_fmt_signed_uv(buf, x->v, step);
            if (x->unst) { fmt_pm_uv(buf2, x->sd, step); sub = buf2; subcol = COL_WAIT; }
            else sub = m == M_RMS ? "ac + dc" : "stable";
        }
    }
    {
        char nt[3][48];
        char *q = put_str(nt[0], buf); *q = 0; q = put_str(nt[1], unit); *q = 0; q = put_str(nt[2], sub); *q = 0;
        static unsigned char map_prev[6];
        unsigned char mp = (unsigned char)(c * 32 + m + 1);
        int same = 1;
        for (int i = 0; i < 3 && same; i++) { const char *a = nt[i], *b = card_txt[k][i]; while (*a && *a == *b) { a++; b++; } same = *a == *b; }
        if (!same) { if (map_prev[k] == mp && card_txt[k][0][0]) card_changes++; for (int i = 0; i < 3; i++) { char *d = card_txt[k][i]; const char *a = nt[i]; while ((*d++ = *a++)) {} } }
        map_prev[k] = mp;
    }
    int s = k % 3, x0 = CHR_RC_X, y0 = CHR_RC_Y0 + k * CHR_RC_H;
    static const unsigned char dflt[3] = {M_FREQ, M_PKPK, M_SHAPE};
    int ft = c < 2 ? filter_get_type(c) : 0;
    fill(x0, y0 + 8, 3, CHR_RC_H - 19, c == 2 ? COL_MATH : c ? COL_CH2 : COL_CH1, 255);                 /* the colour bar of the channel shown (baked: CH1 above, CH2 below) */
    if (m != dflt[s] || c == 2 || c != k / 3 || ft) {                                  /* the baked label says the default: cover it, write the real one */
        unsigned cov = bg[(y0 + 12) * W + x0 + 124];
        fill(x0 + 6, y0 + 5, 122, 16, cov, 255);
        char lb[24];
        p = put_str(lb, c == 2 ? "M " : c ? "CH2 " : "CH1 "); p = put_str(p, meas_name(m));
        if (ft) p = put_str(p, ft == FT_LP ? " (LP)" : ft == FT_HP ? " (HP)" : " (MED)");        /* a filter is on: the numbers are of the filtered signal */
        *p = 0;
        text(F_XS, x0 + 10, y0 + 17, lb, c == 2 ? COL_MATH : COL_TEXT2, 'l');
    }
    card(k, c == 2 ? 3 : c + 1, buf, unit, sub, subcol, histv);
}


/* knob menu carousel: the focused entry in the middle, large, with its explanation; the neighbours get smaller and dimmer with every step, headers
 * (colour and title of a page) separate the groups. It is an overlay over the right half of the screen. */
#define CAR_W 408
#define CAR_X (W - CAR_W)                                          /* the right half of the screen */
#define CAR_Y 34
#define CAR_H (H - 36)
#define UZ(v) ((v) * ui_zoom / 100)                                /* UI zoom (UTILITY > UI ZOOM) applied to a length */
#define CAR_FH0 150                                                /* height of the focused card at 100 % */
static unsigned sec_color(int sec)
{
    const unsigned col[8] = {COL_ACC, COL_CH1, COL_CH2, COL_TRIG, COL_RUN, COL_INFO, COL_MATH, COL_WAIT};
    return sec == 0 ? col[0] : col[1 + (sec - 1) % 7];
}
static unsigned dim_col(int d) { return d <= 1 ? COL_TEXT : d == 2 ? COL_TEXT2 : COL_TEXT3; }

static void draw_car_item(int k, int d, int y, int h)
{
    int pg, e, sec, st;
    char lb[MENU_VAL], vl[MENU_VAL];
    const char *help;
    int kind = car_info(k, &pg, &e, &sec, lb, vl, &st, &help);
    if (!kind) return;
    unsigned col = sec_color(sec);
    int big = ui_zoom >= 125;
    int x = CAR_X + 6 + 7 * d, w = CAR_W - 12 - 14 * d;
    if (kind == 1) {                                                   /* header */
        fill(x, y, w, h, col, 36);
        fill(x, y, 3, h, col, 255);
        text(big ? F_L : F_SB, x + 12, y + h - (big ? 7 : 5), lb, col, 'l');
        return;
    }
    panel(x, y, w, h, COL_PANEL, d == 0 ? 255 : 255 - 22 * d);
    fill(x, y + 4, 3, h - 8, col, d == 0 ? 255 : 160);
    if (d != 0) {
        int f = d == 1 ? (big ? F_L : F_M) : (big ? F_M : F_S);
        int base = y + h / 2 + (d == 1 ? 6 : 4) + (big ? 2 : 0);
        text(f, x + 14, base, lb, dim_col(d), 'l');
        text(f, x + w - 12 - 6, base, vl, st == 1 ? COL_RUN : dim_col(d + 1), 'r');
        return;
    }
    /* the focused card: the lines keep their distance relative to the card height */
    int pinned = car_is_pinned(pg, e);
    if (menu_mode) { fill(x, y, w, h, col, 40); fill(x, y, w, 3, col, 255); fill(x, y + h - 3, w, 3, col, 255); fill(x + w - 3, y, 3, h, col, 255); }
    else { fill(x, y, w, 2, col, 255); }
    char sect[MENU_VAL + 12];
    { int sv = menu_page; menu_page = pg; char *q = put_str(sect, menu_title()); menu_page = sv; if (pinned) q = put_str(q, "  \xe2\x98\x85"); *q = 0; }
    text(F_SB, x + w - 12 - 6, y + UZ(20), sect, col, 'r');
    text(F_XL, x + 16, y + UZ(48), lb, COL_TEXT, 'l');
    int vf = text_w(F_XXL, vl) <= w - 44 ? F_XXL : text_w(F_XL, vl) <= w - 44 ? F_XL : F_L;
    text(vf, x + 16, y + UZ(88), vl, st == 1 ? COL_RUN : st == 2 ? COL_TEXT3 : col, 'l');
    int ly = y + UZ(110), step = big ? 20 : 16, hf = big ? F_M : F_S;
    for (const char *s = help; *s && ly < y + h - 20;) {
        char ln[64]; int n = 0;
        while (*s && *s != '|' && n < 62) ln[n++] = *s++;
        ln[n] = 0;
        if (*s == '|') s++;
        text(hf, x + 16, ly, ln, COL_TEXT2, 'l');
        ly += step;
    }
    text(F_XS, x + 16, y + h - 8, menu_mode ? "TURN: CHANGE THE VALUE   CLICK: DONE" : "TURN: BROWSE   CLICK: SELECT   HOLD: PIN", COL_TEXT3, 'l');
}

/* The strip of section marks at the right edge: one segment per section in proportion to its length, the colour of the section, the section of the focus
 * bright and a short bar at the focus itself. Quick turning jumps from mark to mark; a half turn leaps along the strip. */
#define CAR_MARKS 40
static void draw_car_strip(int f, int n, int fsec)
{
    int st[CAR_MARKS], sc[CAR_MARKS];
    int nm = car_marks(st, sc, CAR_MARKS);
    if (nm < 2 || n < 2) return;
    int sx = CAR_X + CAR_W - 5, y0 = CAR_Y + 4, len = CAR_H - 8;
    for (int i = 0; i < nm; i++) {
        int a = y0 + (int)((long)st[i] * len / n), z = y0 + (int)((long)(i + 1 < nm ? st[i + 1] : n) * len / n) - 1;
        if (z < a + 2) z = a + 2;
        fill(sx, a, 4, z - a, sec_color(sc[i]), sc[i] == fsec ? 255 : 110);
    }
    int fy = y0 + (int)((long)f * len / n);
    fill(sx - 2, fy - 1, 6, 3, COL_TEXT, 255);
}

static char car_note[48];                                           /* the notice that has no room left of the menu: shown in the carousel (set by ui_tick) */

static void draw_car(void)
{
    fill(CAR_X, CAR_Y, CAR_W, CAR_H, COL_BG, 245);
    fill(CAR_X, CAR_Y, 2, CAR_H, COL_PANEL, 255);
    int f = car_focus(), n = car_n();
    int fh = UZ(CAR_FH0), c = CAR_Y + CAR_H / 2, top = c - fh / 2;
    const int hh[6] = {fh, UZ(50), UZ(38), UZ(28), UZ(22), UZ(18)};
    draw_car_item(f, 0, top, fh);
    for (int dir = -1; dir <= 1; dir += 2) {
        int y = dir < 0 ? top : top + fh;
        for (int d = 1; d <= 5; d++) {
            int k = f + dir * d;
            if (k < 0 || k >= n) break;
            int pg, e, sec, st; char lb[MENU_VAL], vl[MENU_VAL]; const char *help;
            int hdr = car_info(k, &pg, &e, &sec, lb, vl, &st, &help) == 1;
            int h = hdr ? (hh[d] > UZ(24) ? UZ(24) : hh[d]) : hh[d];
            int yy = dir < 0 ? y - 3 - h : y + 3;
            if (yy < CAR_Y + 2 || yy + h > CAR_Y + CAR_H - 2) break;
            draw_car_item(k, d, yy, h);
            y = dir < 0 ? yy : yy + h;
        }
    }
    if (car_note[0]) {                                              /* the notice: a line under the focus card, over the nearest neighbour */
        int ny = top + fh + 3, nh = UZ(22);
        if (ny + nh > CAR_Y + CAR_H - 2) ny = CAR_Y + CAR_H - 2 - nh;
        panel(CAR_X + 6, ny, CAR_W - 24, nh, COL_PANEL, 255);
        fill(CAR_X + 6, ny + 3, 3, nh - 6, COL_INFO, 255);
        text(F_XS, CAR_X + 18, ny + nh / 2 + 4, car_note, COL_TEXT, 'l');
    }
    { int pg, e, sec = -1, st; char lb[MENU_VAL], vl[MENU_VAL]; const char *help; car_info(f, &pg, &e, &sec, lb, vl, &st, &help); draw_car_strip(f, n, sec); }
}

/* soft-key menu: columns of menu_rows entries; column 0 is the right column (it replaces the cards), further columns are drawn to its left as an overlay over
 * the grid. Everything is derived from menu_rows, the tile width and the column gap. */
#define MENU_TW0 130
#define MENU_GAP 4
#define MENU_Y CAR_Y
#define MENU_H CAR_H
#define MENU_RX (W - 2)                                            /* right edge of the column nearest to the keys */
#define MENU_TW (UZ(MENU_TW0) & ~1)                                /* tile width: grows with the UI zoom */
int menu_maxcols(void) { return (MENU_RX - MENU_TW) / (MENU_TW + MENU_GAP) + 1; }   /* columns that lie wholly in the picture (x >= 0) */
static int menu_colx(int c) { return MENU_RX - MENU_TW - c * (MENU_TW + MENU_GAP); }
static int menu_wide(void) { return ui_zoom > 100; }               /* wider than the baked right column: column 0 is an overlay over the grid as well */
static int fit_font_from(int f0, const char *s, int maxw)         /* the largest of F_XL .. F_S (from f0 down) that fits */
{
    static const unsigned char order[5] = {F_XL, F_L, F_M, F_S, F_XS};
    int i = 0;
    while (order[i] != f0) i++;
    for (; i < 4; i++) if (text_w(order[i], s) <= maxw) return order[i];
    return F_S;
}

static void draw_menu_col(int c)
{
    unsigned mcol = (menu_page == PG_TRIG || menu_page == PG_PULSE) ? COL_TRIG : COL_TEXT;
    int R = menu_rows_eff(), rowh = MENU_H / R, th = rowh - 3, cx = menu_colx(c), tw = MENU_TW, per = menu_per();
    int act = menu_cur < 0 ? 0 : menu_cur / per;
    int roomy = th >= 70;                                                    /* few rows: room for larger text */
    for (int r = 0; r < R; r++) {
        const char *label;
        char value[MENU_VAL];
        int st, e = c * per + r, y = MENU_Y + r * rowh;
        if (r >= per || !menu_item(e, &label, value, &st)) { fill(cx, y, tw, th, COL_PANEL, 90); continue; }     /* an empty slot: a faint tile */
        panel(cx, y, tw, th, COL_PANEL, 255);
        fill(cx, y + 8, 3, th - 16, st == 2 ? COL_TEXT3 : mcol, 255);
        int lf = roomy && text_w(ui_zoom >= 125 ? F_L : F_M, label) <= tw - 44 ? (ui_zoom >= 125 ? F_L : F_M) : roomy && text_w(F_M, label) <= tw - 44 ? F_M : F_S;
        text(lf, cx + 12, y + (lf == F_L ? 25 : lf == F_M ? 23 : 21), label, COL_TEXT2, 'l');
        int bl = guide_blink(menu_page, e);  /* a tip points here: the tile blinks and names the key to press */
        if (bl) { char key[4]; menu_key_for(menu_page, e, key); text(F_SB, cx + tw - 8, y + 12, key, bl == 2 ? COL_ACC : COL_TEXT, 'r'); }
        else if (c == act && r < menu_rows) {                                                /* the F keys act on the column of the cursor */
            char key[4] = {'F', (char)((fkey_panel ? '1' : '0') + r), 0, 0};
            text(F_XS, cx + tw - 8, y + 11, key, COL_TEXT3, 'r');
        }
        int vf = fit_font_from(roomy && ui_zoom >= 125 ? F_XL : F_L, value, tw - 22);
        text(vf, cx + 12, y + th - (vf == F_XL ? 12 : 14), value, st == 1 ? COL_RUN : st == 2 ? COL_TEXT3 : st == 3 ? COL_TEXT2 : COL_TEXT, 'l');
        if (bl == 2) { fill(cx, y, tw, 3, COL_ACC, 255); fill(cx, y + th - 3, tw, 3, COL_ACC, 255); fill(cx, y, 3, th, COL_ACC, 255); fill(cx + tw - 3, y, 3, th, COL_ACC, 255); }
        if (e == menu_cur || e == menu_focus) {
            int b = e == menu_cur && menu_mode ? 4 : 2;                    /* value mode: tinted tile and a thick border */
            if (e == menu_cur && menu_mode) fill(cx, y, tw, th, mcol, 60);
            fill(cx, y, tw, b, mcol, 255); fill(cx, y + th - b, tw, b, mcol, 255);
            fill(cx, y, b, th, mcol, 255); fill(cx + tw - b, y, b, th, mcol, 255);
        }
    }
}

static void draw_menu(void)
{
    fill(MENU_RX - 130, MENU_Y, 132, MENU_H, COL_BG, 255);
    if (!menu_wide()) draw_menu_col(0);                                     /* with a zoom column 0 is drawn with the others (overlay region) */
}

static void draw_menu_title(void)
{
    fill(666, 2, 134, 28, COL_PANEL, 255);
    text(F_SB, 678, 20, menu_title(), COL_TEXT, 'l');
    if (menu_ncols() > 1) {
        char cc[12], *q = put_uint(cc, (unsigned)((menu_cur < 0 ? 0 : menu_cur / menu_per()) + 1)); *q++ = '/'; q = put_uint(q, (unsigned)menu_ncols()); *q = 0;
        text(F_XS, 792, 19, cc, COL_TEXT3, 'r');
    } else text(F_XS, 792, 19, "MENU", COL_TEXT3, 'r');
    fill(666, 29, 134, 2, (menu_page == PG_TRIG || menu_page == PG_PULSE) ? COL_TRIG : COL_TEXT, 255);
}

#define TICK_X (GX + 8)
#define TICK_Y (GY + 8)
#define TICK_W 440                       /* width without popups; with the spectrum / histogram / peak popups open: TICK_W_POP, they start at x = 238 */
#define TICK_W_POP 210
static int tick_w = TICK_W;
#define TICK_ROW 28
static int ticker_rows;

static void draw_ticker(void)
{
    char t[4 * 48];
    unsigned age[4];
    int n = ticker_lines(4, t, age);
    ticker_rows = n;
    if (!n) return;
    int h = 8 + TICK_ROW * n;
    panel(TICK_X, TICK_Y, tick_w, h, COL_PANEL, 225);
    fill(TICK_X, TICK_Y + 4, 3, h - 8, COL_TRIG, 255);
    for (int i = 0; i < n; i++) {
        unsigned a = age[i] < 2000 ? 255 : age[i] < 4000 ? 200 : age[i] < 6000 ? 150 : 100;       /* ageing in steps */
        unsigned c = blend(COL_PANEL, i == 0 ? COL_TEXT : COL_TEXT2, a);
        char ln[48]; int k = 0;
        for (const char *s = t + 48 * i; *s && k < 47; s++) ln[k++] = *s;
        ln[k] = 0;
        while (k > 1 && text_w(F_L, ln) > tick_w - 22) ln[--k] = 0;      /* cut at the panel edge */
        text(F_L, TICK_X + 12, TICK_Y + 22 + i * TICK_ROW, ln, c, 'l');
    }
}

static void draw_badge(void)
{
    panel(594, 7, 62, 18, COL_TRIG, 255);
    text(F_XS, 625, 19, "REMOTE", COL_BG, 'c');
}

static void blit(void) { copy_words((volatile unsigned *)fb, (const unsigned *)back, W * H / 2); }

/* start-up animation: vector renderer, time-controlled; only the logo rectangle is rendered and copied */
#define SPL_X 256       /* logo content rectangle (x, w even); splash.c's own limit is x 264..567, y 60..421 at 800x480 */
#define SPL_Y 52
#define SPL_W 320
#define SPL_H 376
#define SPL_HOLD_MS 600
#define SPL_MIN_MS 8    /* shortest frame time (the host would otherwise spin) */

static void run_splash(void)
{
    unsigned short *b = back;
    for (int i = 0; i < W * H; i++) b[i] = SPLASH_BG565;
    blit();
    unsigned t0 = os_now_ms(), t = 0;
    for (;;) {
        unsigned f0 = os_now_ms();
        t = f0 - t0;
        if (t > SPLASH_T_END) t = SPLASH_T_END;
        splash_render_content(b, W, W, H, t);
        copy_rect(SPL_X, SPL_Y, SPL_W, SPL_H);
        link_poll();                                  /* the link stays serviced */
        if (quit_requested || t >= SPLASH_T_END) break;
        unsigned used = os_now_ms() - f0;
        if (used < SPL_MIN_MS) os_sleep_us((SPL_MIN_MS - used) * 1000);
    }
    unsigned h0 = os_now_ms();
    while (!quit_requested && os_now_ms() - h0 < SPL_HOLD_MS) { link_poll(); os_sleep_us(2000); }
}

static void edge_icon(int x, int y, unsigned c, int rising, int s)
{
    if (rising) {
        fill(x, y + s, s / 2, 1, c, 255); fill(x + s / 2, y, 1, s + 1, c, 255); fill(x + s / 2, y, s / 2 + 1, 1, c, 255);
        for (int r = 0; r < 5; r++) fill(x + s / 2 - r, y + s / 2 - 4 + r, 2 * r + 1, 1, c, 255);
    } else {
        fill(x, y, s / 2, 1, c, 255); fill(x + s / 2, y, 1, s + 1, c, 255); fill(x + s / 2, y + s, s / 2 + 1, 1, c, 255);
        for (int r = 0; r < 5; r++) fill(x + s / 2 - r, y + s / 2 + 4 - r, 2 * r + 1, 1, c, 255);
    }
}

/* "+1.00 V" -> v = "+1.00", u = "V" */
static void split_unit(char *v, char *u)
{
    char *q = v;
    while (*q && *q != ' ') q++;
    if (*q) { *q++ = 0; while (*q) *u++ = *q++; }
    *u = 0;
}

/* the CH1 / CH2 cards of the bottom strip (baked: "1.00 V  DC 10x  BW FULL"): volts per division with the probe, coupling, probe, bandwidth limit; an overbar on the
 * badge = inverted, a dimmed badge and "off" = the channel is off */
static void draw_vcards(void)
{
    for (int c = 0; c < 2; c++) {
        int x = 2 + c * 156, y = 441, on = vert_on(c);
        unsigned col = c ? COL_CH2 : COL_CH1;
        fill(x + 30, y + 4, 118, 29, COL_PANEL, 255);
        if (!on) {
            fill(x + 6, 449, 22, 22, COL_PANEL, 255);
            fill(x + 6, 449, 22, 1, col, 140); fill(x + 6, 470, 22, 1, col, 140); fill(x + 6, 449, 1, 22, col, 140); fill(x + 27, 449, 1, 22, col, 140);
            text(F_SB, x + 17, 466, c ? "2" : "1", col, 'c');
        }
        if (vert_invert(c)) fill(x + 8, 445, 18, 2, col, 255);
        char val[24], l1[24], l2[16];
        const char *unit = vert_fmt_div(val, c);
        if (!on) { val[0] = 'o'; val[1] = 'f'; val[2] = 'f'; val[3] = 0; unit = ""; }
        char *p = put_str(l1, vert_couple_name(c)); p = put_str(p, " "); p = put_uint(p, (unsigned)vert_probe_x(c)); p = put_str(p, "x"); *p = 0;
        p = put_str(l2, "BW "); *put_str(p, vert_bw(c) ? "20M" : "FULL") = 0;
        int w1 = text_w(F_XS, l1), w2 = text_w(F_XS, l2), room = 146 - (w1 > w2 ? w1 : w2) - 36 + 1;      /* the small lines are right-aligned: what is left for the value */
        static const unsigned char vf[3] = {F_L, F_S, F_XS}, uf[3] = {F_SB, F_XS, F_XS};
        int k = 0;
        while (k < 2 && text_w(vf[k], val) + (*unit ? 3 + text_w(uf[k], unit) : 0) > room) k++;
        int e = text(vf[k], x + 36, y + 26, val, on ? COL_TEXT : COL_TEXT3, 'l');
        if (*unit) text(uf[k], e + 3, y + 26, unit, COL_TEXT2, 'l');
        text(F_XS, x + 146, y + 19, l1, COL_TEXT2, 'r');
        text(F_XS, x + 146, y + 32, l2, COL_TEXT2, 'r');
    }
}

/* position markers at the left edge of the grid: a triangle at the zero-volt line of each channel (CH1 at x 1, CH2 at x 7); beyond the grid it sticks to the edge */
static void draw_pmarks(void)
{
    for (int c = 0; c < 2; c++) {
        if (!vert_on(c)) continue;
        int still_ = cfg.mode == MODE_STOP || single_done || hist_view();  /* a record that stands still: its own zero-volt line, shifted by the position knob */
        int p = still_ && rec.valid ? vert_pos(c) : vert_live_view_pos(c), y = GY + GH / 2 - CAL_PX(c, p) + (still_ && rec.valid ? overlay_disp_dy(c) : 0);
        if (y < GY + 5) y = GY + 5;
        if (y > GY + GH - 6) y = GY + GH - 6;
        for (int r = -5; r <= 5; r++) fill(1 + c * 6, y + r, 6 - (r < 0 ? -r : r), 1, c ? COL_CH2 : COL_CH1, 255);
    }
}

static void draw_footer(void)
{
    char buf[40];
    char *p;
    /* horizontal card */
    int x = 354, y = 441;
    fill(x + 30, y + 4, 113, 29, COL_PANEL, 255);
    unsigned long long ps = tb_ps(hist_disp_tb());
    const char *unit = "ns";
    unsigned long long div = 1000;
    if (ps >= 1000000000000ULL) { unit = "s"; div = 1000000000000ULL; }
    else if (ps >= 1000000000ULL) { unit = "ms"; div = 1000000000ULL; }
    else if (ps >= 1000000ULL) { unit = "µs"; div = 1000000ULL; }
    p = put_uint(buf, (unsigned)(ps / div)); *p = 0;
    value_unit_f(ps / div >= 100 ? F_M : F_L, x + 36, y + 26, buf, unit, F_SB);  /* three digits in the smaller size so the unit does not run into the rate text above it */
    unsigned rate = 1000000000u / (period_ns_cur ? period_ns_cur : 1);
    p = buf;
    if (rate >= 1000000) { if (rate >= 100000000) p = put_uint(p, rate / 1000000); else p = put_fixed(p, rate / 100000, 1); p = put_str(p, " MS/s"); }
    else if (rate >= 1000) { if (rate >= 100000) p = put_uint(p, rate / 1000); else p = put_fixed(p, rate / 100, 1); p = put_str(p, " kS/s"); }
    else { p = put_uint(p, rate); p = put_str(p, " S/s"); }
    *p = 0;
    text(F_XS, x + 142, y + 19, buf, COL_TEXT2, 'r');
    p = buf;
    if (horiz_zoom()) { *p++ = 'x'; p = put_uint(p, 1u << horiz_zoom()); *p++ = ' '; *p++ = ' '; }
    p = horiz_put_pos(p);                                           /* the position of the trigger point from the screen centre (HORIZONTAL POSITION) */
    *p = 0;
    text(F_XS, x + 142, y + 32, buf, horiz_pos() || horiz_zoom() ? COL_TRIG : COL_TEXT2, 'r');
    /* trigger card */
    x = 508;
    fill(x + 30, y + 4, 120, 29, COL_PANEL, 255);
    edge_icon(x + 35, y + 13, COL_CH1, (cfg.trig_type == TRIG_EDGE ? cfg.slope : cfg.pulse_neg) == 0, 11);
    int lv = cfg.level;
    char vbuf[24], vunit[8];
    p = vert_fmt_level(vbuf, lv); *p = 0;                         /* "+1.00 V", "-20.0 mV": the scale of CH1 */
    split_unit(vbuf, vunit);
    if (cfg.trig_type == TRIG_EDGE) {
        value_unit(x + 52, y + 26, vbuf, vunit, F_SB);
        text(F_XS, x + 150, y + 19, "EDGE", COL_TEXT2, 'r');
    } else {                                      /* pulse / overtime: type and time on the upper line, the level below */
        p = buf;
        p = put_str(p, cfg.trig_type == TRIG_PULSE ? "PULSE " : "OVERTIME ");
        if (cfg.trig_type == TRIG_PULSE) p = put_str(p, cfg.pulse_when == 0 ? "=" : cfg.pulse_when == 1 ? "!=" : cfg.pulse_when == 2 ? ">" : "<");
        char tb_[24];
        *put_time_ns(tb_, cfg.pulse_time_ns) = 0;
        for (char *c = tb_; *c; c++) if (*c != ' ') *p++ = *c;     /* "40us", "1ms" */
        *p = 0;
        text(F_XS, x + 52, y + 19, buf, COL_TEXT, 'l');
        char lb[28];
        p = put_str(lb, vbuf);
        p = put_str(p, " ");
        p = put_str(p, vunit);
        *p = 0;
        text(F_XS, x + 52, y + 32, lb, COL_TEXT2, 'l');
    }
    text(F_XS, x + 150, y + 32, "DC", COL_TEXT2, 'r');
}

/* backgrounds and the scheme colours inside them (docs/ui/themes.md): the baked background (tools/ui_assets.py) carries the Classic colours in a few small places only:
 * the badges of the channel cards, the trigger badge and position marker, the RUN pill and the colour bars of the right cards. After loading a background
 * (the default <assets>/bg.raw or a custom <assets>/bg/<name>.raw) the scheme paints exactly these elements again into `bg` (bg_patch_scheme); for Classic
 * nothing is painted. All other colours are drawn at run time. Switching scheme or background reloads the file, repaints, and ui_tick redraws the screen once (bg_dirty). */
#define BGMAX 12
#define BGNAME 24
#define CHR_VBADGE_X(c) (2 + (c) * 156 + 6)       /* badge of the channel cards of the bottom strip */
#define CHR_BADGE_Y 449
#define CHR_BADGE_S 22
#define CHR_TBADGE_X (508 + 6)                    /* trigger card of the bottom strip */
#define CHR_PILL_X 8                              /* RUN pill of the top bar */
#define CHR_PILL_Y 6
#define CHR_PILL_W 56
#define CHR_PILL_H 20
static char asset_dir[200];
static char bg_name[BGNAME];                      /* "" = the default background */
static char bg_list[BGMAX][BGNAME];               /* custom backgrounds found (names without .raw), sorted */
static int bg_n, bg_dirty, bg_epoch, bg_ready;
void ui_set_rcards(int m) { if (m < 0 || m > 3) m = 0; if (m != rcards_mode) { rcards_mode = m; for (int k = 0; k < 6; k++) hist_n[k] = 0; } }
int ui_rcards_get(void) { return rcards_mode; }

static void rrect_fill(int x, int y, int w, int h, int r, unsigned c)
{
    for (int j = 0; j < h; j++) {
        int dj = j < r ? r - 1 - j : j >= h - r ? j - (h - r) : -1, inset = 0;
        if (dj >= 0) while ((2 * inset + 1 - 2 * r) * (2 * inset + 1 - 2 * r) + (2 * dj + 1) * (2 * dj + 1) > 4 * r * r) inset++;
        fill(x + inset, y + j, w - 2 * inset, 1, c, 255);
    }
}

static void chrome_badge(int x, int y, const char *t, unsigned col)
{
    fill(x - 1, y - 1, CHR_BADGE_S + 2, CHR_BADGE_S + 2, COL_PANEL, 255);
    rrect_fill(x, y, CHR_BADGE_S, CHR_BADGE_S, 5, col);
    text(F_SB, x + CHR_BADGE_S / 2, y + 17, t, COL_BG, 'c');
}

/* the pill at the left end of the top bar names the run state in its own colour (RUN green, STOP red, SINGLE amber). It sits on a vertical gradient: the pixel left of it is the backdrop of the row. */
static void draw_run_pill(const char *label, unsigned col)
{
    for (int j = 0; j < CHR_PILL_H; j++) {
        unsigned short d = bg[(CHR_PILL_Y + j) * W + CHR_PILL_X - 4];
        for (int i = -2; i < CHR_PILL_W + 2; i++) back[(CHR_PILL_Y + j) * W + CHR_PILL_X + i] = d;
    }
    rrect_fill(CHR_PILL_X, CHR_PILL_Y, CHR_PILL_W, CHR_PILL_H, 5, col);
    text(F_SB, CHR_PILL_X + CHR_PILL_W / 2, CHR_PILL_Y + 14, label, COL_BG, 'c');
    for (int j = 0; j < CHR_PILL_H; j++)  /* chrome of the base picture: keep it there too, or a later restore brings the old word back */
        for (int i = -2; i < CHR_PILL_W + 2; i++) bg[(CHR_PILL_Y + j) * W + CHR_PILL_X + i] = back[(CHR_PILL_Y + j) * W + CHR_PILL_X + i];
    static const char *last_label;
    static unsigned last_col;
    if (label != last_label || col != last_col) {  /* only a changed word goes to the frame buffer */
        last_label = label; last_col = col;
        dmark(CHR_PILL_X - 2, CHR_PILL_Y, CHR_PILL_W + 4, CHR_PILL_H);
    }
}

static void bg_paint_scheme(void)
{
    for (int c = 0; c < 2; c++) chrome_badge(CHR_VBADGE_X(c), CHR_BADGE_Y, c ? "2" : "1", c ? COL_CH2 : COL_CH1);
    chrome_badge(CHR_TBADGE_X, CHR_BADGE_Y, "T", COL_TRIG);
    draw_run_pill("RUN", COL_RUN);
    {                                                               /* trigger position marker: a small triangle at the top of the grid, the same shape as baked */
        int cx = GX + GW / 2;
        for (int r = 0; r < 8; r++) fill(cx - 6 + (r * 6 + 3) / 7, GY + r, 13 - 2 * ((r * 6 + 3) / 7), 1, COL_TRIG, 255);
    }
    for (int k = 0; k < 6; k++) fill(CHR_RC_X, CHR_RC_Y0 + k * CHR_RC_H + 8, 3, CHR_RC_H - 19, k < 3 ? COL_CH1 : COL_CH2, 255);
}

static int cmp_str(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return (unsigned char)*a - (unsigned char)*b; }

static void bg_scan(void)
{
    static char names[BGMAX * 2][BGNAME + 8];
    static char path[260];
    bg_n = 0;
    char *q = put_str(path, asset_dir); q = put_str(q, "/bg"); *q = 0;
    int n = os_listdir(path, &names[0][0], BGNAME + 8, BGMAX * 2);
    for (int i = 0; i < n && bg_n < BGMAX; i++) {
        const char *nm = names[i];
        int l = 0;
        while (nm[l]) l++;
        if (l < 5 || l - 4 >= BGNAME || nm[l - 4] != '.' || nm[l - 3] != 'r' || nm[l - 2] != 'a' || nm[l - 1] != 'w') continue;
        char full[270];
        char *f = put_str(full, path); f = put_str(f, "/"); f = put_str(f, nm); *f = 0;
        if (os_file_size(full) != (long)sizeof bg) continue;       /* only complete 800x480 RGB565 files */
        int k = bg_n++;
        for (int j = 0; j < l - 4; j++) bg_list[k][j] = nm[j];
        bg_list[k][l - 4] = 0;
        while (k > 0 && cmp_str(bg_list[k - 1], bg_list[k]) > 0) {  /* insertion sort */
            char t[BGNAME];
            for (int j = 0; j < BGNAME; j++) { t[j] = bg_list[k][j]; bg_list[k][j] = bg_list[k - 1][j]; bg_list[k - 1][j] = t[j]; }
            k--;
        }
    }
}

/* load the chosen background into bg (default when the name is empty or the file is bad), then paint the scheme into it */
static void bg_reload(void)
{
    static char path[270];
    int ok = 0;
    if (bg_name[0]) {
        char *q = put_str(path, asset_dir); q = put_str(q, "/bg/"); q = put_str(q, bg_name); q = put_str(q, ".raw"); *q = 0;
        ok = os_file_size(path) == (long)sizeof bg && read_all(path, bg, sizeof bg) == (long)sizeof bg;
        if (!ok) bg_name[0] = 0;
    }
    if (!ok) {
        char *q = put_str(path, asset_dir); q = put_str(q, "/bg.raw"); *q = 0;
        read_all(path, bg, sizeof bg);
    }
    if (scheme_cur > 0) {
        for (int i = 0; i < W * H; i++) back[i] = bg[i];
        bg_paint_scheme();
        for (int i = 0; i < W * H; i++) bg[i] = back[i];
    }
    bg_dirty = 1; bg_epoch++;
}

static void bg_patch_scheme(void) { if (bg_ready) bg_reload(); }

int ui_bg_count(void) { return bg_n + 1; }                         /* 0 = default */
const char *ui_bg_name(void) { return bg_name[0] ? bg_name : "Default"; }
const char *ui_bg_saved(void) { return bg_name; }
void ui_bg_set(const char *name_in)
{
    char nbuf[BGNAME], *name = nbuf;
    { int i = 0; while (name_in[i] && i < BGNAME - 1) { nbuf[i] = name_in[i]; i++; } nbuf[i] = 0; }
    if (!bg_ready) { int i = 0; while (name[i] && i < BGNAME - 1) { bg_name[i] = name[i]; i++; } bg_name[i] = 0; return; }
    bg_scan();
    int found = 0;
    for (int i = 0; i < bg_n && name[0]; i++) if (str_eq(bg_list[i], name)) found = 1;
    int i = 0;
    while (found && name[i] && i < BGNAME - 1) { bg_name[i] = name[i]; i++; }
    bg_name[found ? i : 0] = 0;
    bg_reload();
}
void ui_bg_cycle(void)
{
    bg_scan();
    int cur = 0;
    for (int i = 0; i < bg_n; i++) if (str_eq(bg_list[i], bg_name)) cur = i + 1;
    int nx = (cur + 1) % (bg_n + 1);
    ui_bg_set(nx ? bg_list[nx - 1] : "");
}

int ui_init(const char *dir, int splash)
{
    static char path[220];
    fb = os_mmap_fb();
    if (!fb) return 2;
    { int l = 0; while (dir[l]) l++; if (l > 190) return 3; }       /* path buffers hold 200 / 220 bytes */
    { int l = 0; while (dir[l]) { asset_dir[l] = dir[l]; l++; } asset_dir[l] = 0; }
    char *q = put_str(path, dir);
    q = put_str(q, "/bg.raw"); *q = 0;
    if (read_all(path, bg, sizeof bg) != (long)sizeof bg) return 3;
    if (font_init(dir)) return 4;
    ui_set_scheme(0);
    bg_scan();
    bg_ready = 1;
    period_ns_cur = sample_period_ns(cfg.tb);
    overlay_init();
    overlay_set_full(CENTER - (GW * SPP) / 2, GW * SPP);
    if (splash) run_splash();
    for (int i = 0; i < W * H / 2; i += 8) burst8((volatile unsigned *)&back[2 * i], (const unsigned *)&bg[2 * i]);
    blit();                                       /* clean screen: static chrome */
    return 0;
}

void ui_persist_reset(void) { count[0] = count[1] = count[2] = 0; }

/* The persistence layers are earlier pictures of a trace at the place THEY were taken. They are valid only while everything that decides where a trace stands stays the
 * same: position and range / probe of the shown record (its own stamp), the display mapping (calibration zoom, CH1 / CH2 separation of overlay.c), the time base and
 * the processing (invert, filter, math). When the key changes the layers are dropped, never redrawn from the old pictures. */
static unsigned layer_key(int c)
{
    int cc = c > 1 ? 0 : c;
    unsigned k = (unsigned)vert_pos(cc) * 2654435761u;
    if (c > 1) k = k * 31u + (unsigned)vert_pos(1);
    k = k * 31u + vert_uv(cc);
    if (c > 1) k = k * 31u + vert_uv(1);
    k = k * 31u + (unsigned)hist_disp_tb();
    k = k * 31u + zq10[c];
    k = k * 31u + overlay_xform_gen();
    k = k * 31u + proc_gen();
    return k;
}
static unsigned lay_key[NCH];

static void build_layers(void)
{
    zoom_update();
    for (int c = 0; c < NCH; c++) {
        const signed char *sm = proc_samples(c);
        if (!sm) { count[c] = 0; continue; }                     /* M while it is off: no layers */
        unsigned lk = layer_key(c);
        if (lk != lay_key[c]) { count[c] = 0; lay_key[c] = lk; } /* position, range, mapping or time base changed: the older pictures are gone */
        head[c] = (head[c] + 1) % K; build_slot(&slots[c][head[c]], sm, c, 1); if (count[c] < K) count[c]++;
    }
}

static int draw_pending;
static unsigned last_draw_ms, draw_cost_ms;

void ui_new_record(int draw)
{
    if (!hist_view()) autolevel_step();
    period_ns_cur = sample_period_ns(hist_disp_tb());
    busview_record();
    if (!draw) return;
    draw_pending = 1;                                               /* the trace layers and the sweep follow in ui_draw_poll (at most DRAW_MIN_MS apart) */
}

/* The screen takes the newest record at most every DRAW_MIN_MS (and at most every 5 draw times: the draw must not eat the acquisition); the acquisition itself
 * goes on at full speed. A pending record is drawn at once when the acquisition is not running (stop, single, history). */
#define DRAW_MIN_MS 40u
int ui_draw_waiting(void) { return draw_pending; }
void ui_draw_poll(int force)
{
    if (!draw_pending) return;
    unsigned now = os_now_ms();
    if (!force && cfg.mode == MODE_RUN && !single_done && now - last_draw_ms < (draw_cost_ms * 5 > DRAW_MIN_MS ? draw_cost_ms * 5 : DRAW_MIN_MS)) return;
    draw_pending = 0;
    unsigned long long t0 = os_now_us(), tp = t0;
    build_layers();
    perf_add(PF_LAYERS, tp);
    tp = os_now_us();
    sweep();
    perf_add(PF_SWEEP, tp);
    last_draw_ms = now;
    draw_cost_ms = (unsigned)(os_now_us() - t0) / 1000;
}

#define BAR_X 408
#define BAR_W 180
#define HINT_X (GX + 8)
#define HINT_Y (GY + GH - 58)
#define HINT_W 178
#define HINT_H 20

/* pin symbol (push pin: head, bar, needle), 7 x 11 px */
static void draw_pin(int x, int y, unsigned col)
{
    fill(x, y, 7, 3, col, 255);
    fill(x + 1, y + 3, 5, 2, col, 255);
    fill(x + 2, y + 5, 3, 2, col, 255);
    fill(x + 3, y + 7, 1, 4, col, 255);
}

static void draw_history_bar(void)
{
    int n = hist_count(), v = hist_view();
    char b[48], *p = put_uint(b, (unsigned)v);
    *p++ = '/'; p = put_uint(p, (unsigned)n);
    p = put_str(p, "  -");
    p = put_fixed(p, hist_age_ms(v) / 100, 1);
    p = put_str(p, " s");
    *p = 0;
    panel(BAR_X - 6, 4, BAR_W + 12, 24, COL_PANEL, 255);      /* covers the baked badges of this part of the top bar */
    int e = text(F_XS, BAR_X, 16, b, COL_TEXT, 'l');
    if (hist_pin_state(v)) draw_pin(e + 6, 7, COL_INFO);
    if (hist_filter()) {                                        /* the browse keys only visit the records of the filter */
        char f[12], *q = put_str(f, "F:");
        q = put_str(q, hist_filter_name(hist_filter()));
        *q = 0;
        text(F_XS, BAR_X + BAR_W, 16, f, COL_INFO, 'r');
    }
    fill(BAR_X, 21, BAR_W, 6, COL_BG, 255);
    int hits = hist_hits(), last = n > 1 ? n - 1 : 1;
    if (hits) for (int q = 1; q <= n; q++) if (hist_hit(q, 0)) fill(BAR_X + (q - 1) * (BAR_W - 1) / last, 21, 1, 6, COL_WAIT, 255);
    if (hist_pin_count()) for (int q = 1; q <= n; q++) if (hist_pin_state(q)) fill(BAR_X + (q - 1) * (BAR_W - 1) / last, 21, 2, 2, COL_INFO, 255);
    int cx = BAR_X + (v - 1) * (BAR_W - 3) / last;
    fill(cx, 19, 3, 10, COL_TRIG, 255);
}

static void draw_history_hint(void)
{
    int v = hist_view();
    char b[40], *p = put_str(b, "HISTORY ");
    p = put_uint(p, (unsigned)v); *p++ = '/'; p = put_uint(p, (unsigned)hist_count());
    if (hist_hit(v, 0)) p = put_str(p, "  MATCH");
    int pinned = hist_pin_state(v) != 0;
    if (pinned) p = put_str(p, "  PIN");
    if (hist_filter()) { p = put_str(p, " F:"); p = put_str(p, hist_filter_name(hist_filter())); }
    *p = 0;
    panel(HINT_X, HINT_Y, HINT_W, HINT_H, COL_PANEL, 235);
    fill(HINT_X, HINT_Y + 4, 3, HINT_H - 8, hist_hit(v, 0) ? COL_WAIT : pinned ? COL_INFO : COL_TRIG, 255);
    text(F_XS, HINT_X + 10, HINT_Y + 14, b, COL_TEXT, 'l');
}


#define CURC_X (GX + 8)                       /* cursor values card: above the history hint, left */
#define CURC_Y (GY + GH - 128)
#define CURC_W 214
#define CURC_H 64
static unsigned seen_cgen;

static void draw_cursor_card(void)
{
    struct cur_vals cv;
    char b[56], v[24], w[24], *p;
    cursor_values(&cv, period_ns_cur);
    panel(CURC_X, CURC_Y, CURC_W, CURC_H, COL_PANEL, 235);
    fill(CURC_X, CURC_Y + 4, 3, CURC_H - 8, COL_INFO, 255);
    const char *u = meas_fmt_time(v, cv.dt_ns * 1000, 4), *fu = meas_fmt_freq(w, cv.f_mhz, 4);
    p = put_str(b, "dt "); p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u);
    p = put_str(p, "   1/dt "); p = put_str(p, w); p = put_str(p, " "); p = put_str(p, fu); *p = 0;
    text(F_XS, CURC_X + 10, CURC_Y + 15, b, COL_TEXT, 'l');
    u = meas_fmt_uv(v, (unsigned long long)cv.dv_uv, meas_step_uv((unsigned long long)cv.dv_uv, vert_uv(0)));
    p = put_str(b, "dV "); p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u); *p = 0;
    text(F_XS, CURC_X + 10, CURC_Y + 29, b, COL_TEXT, 'l');
    p = put_str(b, "V1 "); p = put_signed_v(p, cv.v0_uv, vert_uv(0)); p = put_str(p, "   V2 "); p = put_signed_v(p, cv.v1_uv, vert_uv(0)); *p = 0;
    text(F_XS, CURC_X + 10, CURC_Y + 43, b, COL_WAIT, 'l');
    char t0[24], t1[24];
    cursor_text(t0, 0); cursor_text(t1, 1);
    p = put_str(b, "T1 "); p = put_str(p, t0); p = put_str(p, "   T2 "); p = put_str(p, t1); *p = 0;
    text(F_XS, CURC_X + 10, CURC_Y + 57, b, COL_INFO, 'l');
}

#include "ui_extra.inc"                  /* help page, probe check popup, screen snapshot */
#include "busview_ui.inc"               /* bus view (busview.c): drawing */
#include "integrity_ui.inc"             /* signal integrity (integrity.c): explanation popup, card, tour lens */
#include "pairing_ui.inc"               /* pairing (pairing.c): the question, the list, the confirmation */

/* ui_tick: the layers (docs/ui/paint_order.md). The order of this enum IS the z-order (bottom to top) and the order in which the layers are drawn. */
enum { R_PMARK, R_BUS, R_HMARK, R_TMARK, R_TICK, R_TOAST, R_HIST, R_SPEC, R_PEAKS, R_TREND, R_ICARD, R_LAB, R_PROBE, R_HELP, R_LENS, R_EXPL, R_MBADGE, R_HINT, R_CURS, R_NOTE, R_MENUX, R_CAR, R_PAIR, NREG };
struct rgn { int on, x, y, w, h; };
static struct rgn rg[NREG], rgo[NREG];                   /* planned for this tick / drawn in the tick before */
static int car_stat[3];
int ui_car_stat(int i) { return i >= 0 && i < 3 ? car_stat[i] : 0; }
static int resweep, hist_have, spec_have, spec_dirty;
static unsigned seen_pgen, spec_ms, spec_cost_us;
static int seen_sgen;
static unsigned seen_seq;
static int force_all, menu_drawn;
#define NOTE_X (GX + 8)
#define NOTE_Y (GY + GH - 30)
#define NOTE_W 320
#define NOTE_H 22

void ui_force_redraw(void) { force_all = 1; }  /* link 0x6e op 18: the next tick composes everything from scratch (reference picture of the paint tests) */

static void rg_set(int r, int on, int x, int y, int w, int h) { rg[r].on = on; rg[r].x = x; rg[r].y = y; rg[r].w = w; rg[r].h = h; }
static void clip_add(int x, int y, int w, int h) { if (clipn < MAXCLIP && w > 0 && h > 0) { clipr[clipn][0] = x; clipr[clipn][1] = y; clipr[clipn][2] = w; clipr[clipn][3] = h; clipn++; } }

/* Clip list of layer r for a rectangle: the areas of all active layers ABOVE r (and the bubbles, which are above everything) that touch the rectangle.
 * With r = R_NOTE the menu layers only, with r = -1 every layer. A lower layer that draws, restores or marks with this list never writes into a higher layer. */
static void clip_for(int r, int x, int y, int w, int h, int with_ann)
{
    clipn = 0;
    for (int k = r + 1; k < NREG; k++)
        if (rg[k].on && rg[k].x < x + w && rg[k].x + rg[k].w > x && rg[k].y < y + h && rg[k].y + rg[k].h > y) clip_add(rg[k].x, rg[k].y, rg[k].w, rg[k].h);
    if (with_ann)
        for (int i = 0; i < ann_n; i++)
            if (ann_rect[i][0] < x + w && ann_rect[i][0] + ann_rect[i][2] > x && ann_rect[i][1] < y + h && ann_rect[i][1] + ann_rect[i][3] > y) clip_add(ann_rect[i][0], ann_rect[i][1], ann_rect[i][2], ann_rect[i][3]);
}

/* A layer starts: its rectangle is given back to the base image (minus the higher layers), the clip list is set for its drawing. Returns 0 when the layer is off. */
static int layer_begin(int r)
{
    if (!rg[r].on) return 0;
    clip_for(r, rg[r].x, rg[r].y, rg[r].w, rg[r].h, 1);
    restore(rg[r].x, rg[r].y, rg[r].w, rg[r].h);
    return 1;
}
/* A layer is drawn: its rectangle (minus the higher layers) goes on the dirty list; nothing reaches the frame buffer before dflush() */
static void layer_end(int r)
{
    dmark(rg[r].x, rg[r].y, rg[r].w, rg[r].h);
    clipn = 0;
}

/* A layer left a rectangle (it went away, shrank or moved): the base shows through there (the higher layers stay). Inside the grid the sweep paints the
 * rectangle from bg and traces (fixr), so no frame shows the plain background where a trace is; only what the sweep must not touch (other layers) is copied. */
static void vacate_mark(int x, int y, int w, int h)
{
    const int G[4] = {GX, GY, GW, GH}, V[4] = {x, y, w, h};
    int out[4][4];
    int n = rect_sub(V, G, out);
    if (n == 1 && out[0][0] == x && out[0][1] == y && out[0][2] == w && out[0][3] == h && !(x < GX + GW && x + w > GX && y < GY + GH && y + h > GY)) { dmark(x, y, w, h); return; }
    for (int i = 0; i < n; i++) dmark(out[i][0], out[i][1], out[i][2], out[i][3]);
    int ix0 = x > GX ? x : GX, iy0 = y > GY ? y : GY, ix1 = x + w < GX + GW ? x + w : GX + GW, iy1 = y + h < GY + GH ? y + h : GY + GH;
    if (ix0 >= ix1 || iy0 >= iy1) return;
    if (nfix < MAXFIX) { fixr[nfix][0] = ix0 - GX; fixr[nfix][1] = iy0 - GY; fixr[nfix][2] = ix1 - ix0; fixr[nfix][3] = iy1 - iy0; nfix++; }
    else { dmark(ix0, iy0, ix1 - ix0, iy1 - iy0); return; }
    for (int o = 0; o < novl; o++) {                                   /* what lies under the layers that the sweep leaves alone is copied */
        int ox0 = ovl[o].x + GX, oy0 = ovl[o].y + GY, ox1 = ox0 + ovl[o].w, oy1 = oy0 + ovl[o].h;
        int cx0 = ox0 > ix0 ? ox0 : ix0, cy0 = oy0 > iy0 ? oy0 : iy0, cx1 = ox1 < ix1 ? ox1 : ix1, cy1 = oy1 < iy1 ? oy1 : iy1;
        if (cx0 < cx1 && cy0 < cy1) dmark(cx0 & ~1, cy0, ((cx1 + 1) & ~1) - (cx0 & ~1), cy1 - cy0);
    }
}

void ui_redraw_traces(void) { sweep(); }
int ui_hist_kind(int c) { return hist_have ? hres.kind[c] : 255; }
unsigned ui_spec_peak_hz(int c) { return spec_have && c >= 0 && c < 2 ? (unsigned)(sres.peak_mhz[c] / 1000) : 0; }
unsigned ui_spec_cost_us(void) { return spec_cost_us; }


/* trigger level marker at the right edge of the grid: the level is in ADC counts, 25 per division, 2 px per count.
 * Layer R_TMARK, rectangle x 652 .. 668: the rectangle is restored and marked by the layer, this only draws. */
/* trigger point marker at the top edge of the grid: it sits where the trigger point of the record is on the screen (horiz.c moves the window), an arrow
 * at the edge says on which side it left the window. Layer R_HMARK, 16 x 8 pixels. */
static int hm_x, hm_dir;
static void draw_hmark(void)
{
    if (hm_dir == 0) {
        for (int r = 0; r < 8; r++) { int hw = 6 - (6 * r + 3) / 7; fill(hm_x - hw, GY + r, 2 * hw + 1, 1, COL_TRIG, 255); }
        return;
    }
    for (int dy = 0; dy < 8; dy++) {
        int off = (2 * dy - 7 < 0 ? 7 - 2 * dy : 2 * dy - 7) / 2;
        if (hm_dir < 0) fill(GX + off + 1, GY + dy, 8 - off, 1, COL_TRIG, 255);              /* points left */
        else fill(GX + GW - 9, GY + dy, 8 - off, 1, COL_TRIG, 255);                          /* points right */
    }
}

static void draw_trig_marker(void)
{
    const int x = GX + GW;
    int y = GY + GH / 2 - CAL_PX(0, cfg.level);
    if (y < GY + 7) y = GY + 7;
    if (y > GY + GH - 8) y = GY + GH - 8;
    unsigned col = COL_CH1;
    for (int dy = -7; dy <= 7; dy++) {                              /* the pointer towards the grid */
        int a = dy < 0 ? -dy : dy;
        int w = 5 - (a * 5 + 3) / 7;
        fill(x + 4 - w, y + dy, w + 1, 1, col, 255);
    }
    panel(x + 3, y - 7, 10, 14, col, 255);
    text(F_XS, x + 8, y + 4, "T", COL_BG, 'c');
}

/* annotations (insight.c / overlay.c): bubbles, badges and the caption over the grid; the lines are drawn by the sweep. The top layer. Two steps: ann_plan()
 * before any layer is drawn (layout, the places bubbles left are given back, rectangles for clip lists and sweep), ann_draw() as the last step of the tick. */
static int a_nr, a_nw[OV_MAXPRIM + 4][4], a_changed;
static const struct ov_state *a_ov;

static void ann_prep(unsigned now)
{
    static unsigned seen_vgen;
    if (vert_gen() != seen_vgen) { seen_vgen = vert_gen(); overlay_knob(0); }
    tour_poll(now, idle_ms, menu_page >= 0);
    tips_poll(now, (int)idle_ms, menu_page >= 0);
    if (menu_page < 0 && !tour_active() && !intg_popup_active() && !ext_card_active()) {              /* SIGNAL QUALITY toast: calm, poor (or ok), at most one per 20 s */
        char ti[40], l1[56], l2[56]; int ac = 2;
        if (intg_toast_poll(now, ti, l1, l2, &ac)) ui_set_card(ti, l1, l2, ac, 8);
    }
}

static void ann_plan(unsigned now)
{
    static unsigned seen_xg, seen_vg, seen_og;
    struct ov_env env;
    unsigned char *z = (unsigned char *)&env;
    for (unsigned i = 0; i < sizeof env; i++) z[i] = 0;
    env.gx = GX; env.gy = GY; env.gw = GW; env.gh = GH; env.blk = 8; env.ppc = 2; env.zero_y = GH / 2;
    for (int c = 0; c < 3; c++) env.zq10[c] = (int)zq10[c];
    env.nsamp = NSAMP; env.center = CENTER;
    for (int c = 0; c < 2; c++) { env.smp[c] = proc_samples(c); env.ch_on[c] = vert_on(c) && env.smp[c] && rec.valid; }
    for (int i = 0; i < novl && env.nres < OV_MAXRES; i++) {
        int x = ovl[i].x, y = ovl[i].y, w = ovl[i].w, h = ovl[i].h;
        if (x >= GW || y >= GH || x + w <= 0 || y + h <= 0) continue;
        env.res[env.nres].x = x; env.res[env.nres].y = y; env.res[env.nres].w = w; env.res[env.nres].h = h; env.nres++;
    }
    env.sig = (unsigned)cfg.tb * 7919u + (unsigned)(cfg.level + 200) * 104729u + (unsigned)cfg.slope * 131u + (unsigned)cfg.trig_type * 31u + (unsigned)cfg.mode * 17u
              + (unsigned)hist_view() * 3571u + (unsigned)math_on * 9u + proc_gen() * 977u + (unsigned)persist_k * 5u;
    env.cursors = cursor_on(); env.hist_view = hist_view(); env.running = cfg.mode == MODE_RUN;
    env.now_ms = now; env.idle_ms = idle_ms; env.menu_open = menu_page >= 0;
    env.text_w = text_w; env.font_s = F_S; env.font_xs = F_XS; env.font_l = F_L; env.h_s = 12; env.h_xs = 10; env.h_l = 19;
    { unsigned long long tp_o = os_now_us(); overlay_update(&env); perf_add(PF_OVUPD, tp_o); }
    if (overlay_xform_gen() != seen_xg || overlay_view_gen() != seen_vg) {            /* the display transform or the zoom window changed: new trace layers */
        seen_xg = overlay_xform_gen(); seen_vg = overlay_view_gen();
        if (rec.valid) { for (int c = 0; c < NCH; c++) count[c] = 0; build_layers(); }
        resweep = 1;
    }
    if (overlay_gen() != seen_og) { seen_og = overlay_gen(); resweep = 1; }
    a_ov = overlay_get();
    const struct ov_state *ov = a_ov;
    int nr = 0;
    unsigned h = 2166136261u;
    for (int i = 0; i < ov->nprim; i++) {
        const struct ov_prim *p = &ov->p[i];
        if (p->type != OVP_BUBBLE && p->type != OVP_BADGE && p->type != OVP_CAPTION) continue;
        int x0 = (GX + p->x - 1) & ~1, x1 = (GX + p->x + p->w + 2) & ~1;
        a_nw[nr][0] = x0; a_nw[nr][1] = GY + p->y; a_nw[nr][2] = x1 - x0; a_nw[nr][3] = p->h; nr++;
        h = (h ^ (unsigned)x0) * 16777619u; h = (h ^ (unsigned)p->y) * 16777619u; h = (h ^ (unsigned)p->w) * 16777619u; h = (h ^ (unsigned)p->h) * 16777619u;
    }
    a_nr = nr;
    a_changed = h != ann_hash || nr != ann_n;
    if (a_changed) {                                                                  /* the set of rectangles changed: give the old places back (the menu layers stay) */
        for (int i = 0; i < ann_n; i++) {
            int *r = ann_rect[i];
            clip_for(R_NOTE, r[0], r[1], r[2], r[3], 0);
            restore(r[0], r[1], r[2], r[3]);
            vacate_mark(r[0], r[1], r[2], r[3]);
            clipn = 0;
        }
        if (ann_n) resweep = 1;
        ann_hash = h; ann_n = nr;
        for (int i = 0; i < nr; i++) for (int k = 0; k < 4; k++) ann_rect[i][k] = a_nw[i][k];
    }
    for (int i = 0; i < nr; i++) add_ovl(a_nw[i][0], a_nw[i][1], a_nw[i][2], a_nw[i][3]);
}

static void ann_draw(void)
{
    const struct ov_state *ov = a_ov;
    int ri = 0;
    unsigned ch = 2166136261u;                                                          /* what is drawn: texts, colours, fonts (a plain change of a text needs a new draw too) */
    for (int i = 0; i < ov->nprim; i++) {
        const struct ov_prim *p = &ov->p[i];
        if (p->type != OVP_BUBBLE && p->type != OVP_BADGE && p->type != OVP_CAPTION) continue;
        ch = (ch ^ (unsigned)(p->type * 16 + p->col + p->font * 256)) * 16777619u;
        for (const char *s = p->text; *s; s++) ch = (ch ^ (unsigned char)*s) * 16777619u;
    }
    int same = ch == ann_content && !ann_dirty && !a_changed;
    ann_content = ch;
    clipn = 0;
    for (int i = 0; i < ov->nprim; i++) {
        const struct ov_prim *p = &ov->p[i];
        if (p->type != OVP_BUBBLE && p->type != OVP_BADGE && p->type != OVP_CAPTION) continue;
        int rx = a_nw[ri][0], ry = a_nw[ri][1], rw = a_nw[ri][2], rh = a_nw[ri][3]; ri++;
        int x = GX + p->x, y = GY + p->y;
        unsigned col = p->col == 0 ? col_of[0] : p->col == 1 ? col_of[1] : p->col == 2 ? COL_TEXT2 : p->col == 3 ? COL_INFO : COL_WAIT;
        if (same) continue;
        restore(rx, ry, rw, rh);
        if (p->type == OVP_BADGE) {
            panel(x, y, p->w, p->h, col, 245);
            text(p->font, x + p->w / 2, y + p->h - 6, p->text, COL_BG, 'c');
        } else if (p->type == OVP_CAPTION) {
            panel(x, y, p->w, p->h, COL_PANEL, 238);
            fill(x, y + 4, 3, p->h - 8, COL_TRIG, 255);
            text(p->font, x + p->w / 2, y + p->h - 7, p->text, COL_TEXT, 'c');
        } else {
            panel(x, y, p->w, p->h, COL_PANEL, 224);
            fill(x, y + 2, 2, p->h - 4, col, 255);
            text(p->font, x + 6, y + p->h - 5, p->text, COL_TEXT, 'l');
        }
        dmark(rx, ry, rw, rh);
    }
    ann_dirty = 0;
}

static unsigned tick_cost_ms;
static int tick_kick;                                                /* a key was applied: the next tick may come at once */
static unsigned input_ms;                                            /* time of the last applied key (0 = none): while it is recent the tick gap stays short */
void ui_kick(void) { tick_kick = 1; input_ms = os_now_ms() | 1u; }
int ui_kicked(void) { return tick_kick; }

/* the left edge of the menu (column or knob menu), W when no menu is open: the messages (toast, notice) stay left of it */
static int menu_left(void)
{
    if (menu_page == PG_CAR) return CAR_X;
    if (menu_page >= 0) return menu_colx(menu_ncols() - 1) & ~1;
    return W;
}

#ifdef HOST
static unsigned slow_tick_us(void)                                   /* test hook OTD_SLOW_TICK_US: the time a tick takes on the device (about 30 ms), spent in slices between the sections (tools/input_latency.py) */
{
    static int done; static unsigned v;
    if (!done) { done = 1; const char *e = os_getenv("OTD_SLOW_TICK_US"); if (e) v = parse_uint(e); }
    return v;
}
#define SLOW() do { unsigned w_ = slow_tick_us(); if (w_) os_sleep_us(w_ / 8); } while (0)
#else
#define SLOW() do { } while (0)
#endif
void ui_tick(int draw)
{
    horiz_apply();
    static unsigned last_ui;
    static int was_draw = 1;
    unsigned now = os_now_ms();
    if (draw && !was_draw) { draw_pending = 1; resweep = 1; }        /* the screen wakes up: the picture of the sleeping time is stale (stop / single: no record will come to draw it) */
    was_draw = draw;
    if (sweep_dbg && now - sweep_dbg_ms > 10000u) sweep_dbg = 0;      /* a debugging probe that was not reset must not leave the picture without lines */
    unsigned gap = menu_page == PG_CAR || tour_active() ? 40u : 100u;                                  /* the knob menu follows the knob quickly */
    int inp = input_ms && now - input_ms < 1500u;                    /* input has priority over saving time: no stretching, a short gap, the first tick after a key at once */
    if (inp && gap > 40u) gap = 40u;
    if (tick_kick && now - last_ui >= 16u) gap = 0;
#ifndef HOST                                                                                        /* (the host build runs under test load: keep its tick fixed) */
    if (tick_cost_ms * 4 > gap && !inp && menu_page < 0 && !tour_active() && !pop_spec && !pop_hist && !pop_peaks && !pop_trend && !hist_view() && idle_ms >= 1000u)
        gap = tick_cost_ms * 4 > 200u ? 200u : tick_cost_ms * 4;  /* a tick takes at most a quarter of the time, gap below 200 ms; stays short with menu, popup or a key just pressed */
#endif
    if (now - last_ui < gap) return;
    last_ui = now; tick_kick = 0;
#ifdef HOST
    tw_epoch++; tw_in_tick = 1;
#endif
    unsigned long long tseg = os_now_us(), tseg0 = tseg;
#define SEG(k) do { key_drain(); SLOW(); unsigned long long n_ = os_now_us(); perf_us[k] += n_ - tseg; perf_cnt[k]++; if ((unsigned)(n_ - tseg) > perf_max[k]) perf_max[k] = (unsigned)(n_ - tseg); tseg = n_; } while (0)
    char buf[96], *p;
    zoom_update();
    menu_poll();
    if (bg_dirty || force_all) {  /* scheme or background changed (or a test asks for the reference picture): everything is composed again */
        bg_dirty = 0; force_all = 0;
        for (int i = 0; i < W * H / 2; i += 8) burst8((volatile unsigned *)&back[2 * i], (const unsigned *)&bg[2 * i]);
        blit();
        resweep = 1;
        for (int r = 0; r < NREG; r++) rgo[r].on = 0;
        bus_base_on = 0; ann_n = 0; ann_hash = 0; ann_content = 0; ann_dirty = 1; menu_drawn = 0; nfix = 0; ndr = 0; dfull = 0;
    }
    int fresh = 0;
    if (proc_gen() != seen_pgen) {                                   /* math or filter setting changed: new view, new layers, new statistics */
        seen_pgen = proc_gen();
        meas_reset();
        for (int k = 0; k < 6; k++) hist_n[k] = 0;
        if (rec.valid) {
            for (int c = 0; c < NCH; c++) count[c] = 0;
            if (draw) { build_layers(); resweep = 1; }
            seen_seq = rec_seq - 1;                                  /* measure the record again */
        }
        spec_dirty = 1;
    }
    const int still = cfg.mode == MODE_STOP || single_done || hist_view();  /* the record on screen stands still: measured once, completely (docs/ui/stable_display.md) */
    {
        static int was_still;
        if (still != was_still) {
            was_still = still;
            meas_set_static(still);
            if (still && rec.valid) { meas_reset(); seen_seq = rec_seq - 1; }     /* the record that is on the screen now is measured from scratch */
        }
    }
    if (rec.valid && rec_seq != seen_seq) {
        seen_seq = rec_seq;
        fresh = 1;
        int reps = still ? 8 : 1;                                    /* a record that stands still: its own values at once (the window has no history) */
        unsigned long long tp_m = os_now_us();
        int skip = still ? 0 : vert_skip_record();                               /* the first records after a change of range, coupling, ... are not measured (vert.c) */
        for (int c = 0; c < (math_on ? 3 : 2) && !skip; c++) {
            struct meas raw;
            static struct xraw xraw;
            measure(c, period_ns_cur, &raw);
            for (int k = 0; k < reps; k++) meas_update(c, &raw);
            measure_extra(c, period_ns_cur, &xraw);
            for (int k = 0; k < reps; k++) xmeas_update(c, &xraw, period_ns_cur);
        }
        perf_add(PF_MEAS, tp_m);
        tp_m = os_now_us();
        if (!skip) {  /* what is in the signal (insight.c); a stable picture is looked at every third tick only */
            static unsigned ins_sig, ins_n;
            unsigned isg = (unsigned)cfg.tb * 7919u + vert_gen() * 31u + proc_gen() * 977u + (unsigned)hist_view() * 3571u + (unsigned)cfg.mode * 17u + (unsigned)cfg.level * 13u + (unsigned)cfg.slope;
            int live = cfg.mode == MODE_RUN && !single_done && !hist_view();  /* stop, single and history: every new record is looked at */
            if (isg != ins_sig || !live || !insight_all_stable(1500) || ++ins_n >= 3) {
                if (isg != ins_sig && !still) insight_reset();       /* the user changed something: what was accepted belongs to the old picture */
                if (isg != ins_sig && !still) intg_reset();
                ins_sig = isg; ins_n = 0; insight_on_record(still); intg_on_record(still);
            } else if (fresh && tour_active() && intg_on) intg_on_record(still);        /* the tour collects edges: every new record */
        }
        perf_add(PF_INSIGHT, tp_m);
    }
    for (int c = 0; c < (math_on ? 3 : 2); c++) {                    /* the stable values are what STATUS reports */
        const struct mres *r = meas_get(c);
        last_meas[c].f_mhz = r->f_ok ? r->f_mhz : 0;
        unsigned uvc = vert_uv(c);
        last_meas[c].pp_counts = (int)((r->pp_uv + uvc / 2) / uvc);
        last_meas[c].rms_x100 = (unsigned)((unsigned long long)r->rms_uv * 100 / uvc);
        last_meas[c].shape = r->shape;
    }
    if (!math_on) { for (unsigned i = 0; i < sizeof last_meas[2]; i++) ((char *)&last_meas[2])[i] = 0; }
    SEG(PF_T_PRE);
    if (!draw) {
#ifdef HOST
        tw_in_tick = 0;
#endif
        return;
    }
    spark_push = fresh;
    novl = 0;

    /* ===== 1. plan: which layers are on, and where (rg[]); nothing is drawn yet ===== */
    ann_prep(now);
    const int trigd = rec.valid && (rec.status & 0x40) != 0;
    const int mleft = menu_left();
    /* popups: the spectrum and the peak table share one FFT; at most every 500 ms (or later when it is slow: 5 % of the time at most) */
    if (!pop_hist) hist_have = 0;
    int need_spec = (pop_spec || pop_peaks) && rec.valid;
    if (!need_spec) spec_have = 0;
    else {
        if (fresh || spec_window != seen_sgen) spec_dirty = 1;
        seen_sgen = spec_window;
        unsigned iv = spec_cost_us / 50;                              /* us / 0.05 = ms x 20 */
        if (iv < 500) iv = 500;
        if (iv > 5000) iv = 5000;
        if (!spec_have || (spec_dirty && now - spec_ms >= iv)) {
            unsigned long long t0 = os_now_us();
            spec_compute(&sres, period_ns_cur, spec_window, 3 | (math_on ? 4 : 0));
            unsigned long long dt = os_now_us() - t0;
            spec_cost_us = dt > 1000000 ? 1000000 : (unsigned)dt;
            spec_have = 1; spec_dirty = 0; spec_ms = now;
        }
    }
    struct bv_geo bg_;
    int bus_on = busview_active() && rec.valid;
    bg_.x = GX; bg_.y = GY; bg_.h = GH; bg_.w = GW;
    if (menu_page == PG_CAR) bg_.w = CAR_X - GX;
    else if (menu_page >= 0 && (menu_ncols() > 1 || menu_wide())) bg_.w = (menu_colx(menu_ncols() - 1) & ~1) - GX;
    if (bg_.w < CAR_X - GX) bg_.w = CAR_X - GX;                 /* never narrower than with the knob menu: further soft key columns lie over the right part */
    char tk[4 * 48];
    unsigned tage[4];
    int tn = ticker_lines(4, tk, tage);
    const char *nt = notice_text();
    int ext = ext_card_active();
    {                                                                /* "edge trigger locked" / "free running" changes only after the other state has held for the phase of acceptance */
        static int sh = -1, cd; static unsigned ct;
        unsigned tn = calm_now();
        if (sh < 0 || still) { sh = trigd; cd = trigd; ct = tn; }
        else if (trigd == sh) cd = sh;
        else { if (cd != trigd) { cd = trigd; ct = tn; } if (tn - ct >= calm_stable_ms()) sh = trigd; }
        tst_build(sh);
    }
    int toast_show = (ext || (!busview_active() && tst_n > 0)) && !(intg_popup_active() && ex_ok);      /* the big explanation covers most of it: the rest would peek out below it */
    int nc = menu_page >= 0 && menu_page != PG_CAR ? menu_ncols() : 0;
    int c0 = menu_wide() ? 0 : 1;                                   /* the first column that is an overlay */
    nc = nc > c0 ? nc : 0;
    int xr = menu_wide() ? W : MENU_RX - MENU_TW - 2;               /* right edge of the overlay region */
    int mx_ax = nc > 0 ? menu_colx(nc - 1) & ~1 : 0;
    rg_set(R_PMARK, 1, 0, GY - 6, 14, GH + 12);
    rg_set(R_BUS, bus_on, bg_.x, bg_.y, bg_.w, bg_.h);
    {
        int hvs, hvn;
        overlay_view(&hvs, &hvn);
        int rel = CENTER - hvs, hx = GX + (int)((long long)rel * GW / hvn), rx;
        hm_dir = rel < 0 ? -1 : rel >= hvn ? 1 : 0;
        if (hm_dir == 0) { hm_x = hx < GX + 6 ? GX + 6 : hx > GX + GW - 7 ? GX + GW - 7 : hx; rx = (hm_x - 8) & ~1; }
        else rx = hm_dir < 0 ? GX : (GX + GW - 16);
        rg_set(R_HMARK, 1, rx, GY, 16, 8);
    }
    rg_set(R_TMARK, menu_page < 0, ((GX + GW) - 2) & ~1, GY, 16, GH);
    tick_w = (pop_spec || pop_hist) ? TICK_W_POP : TICK_W;
    rg_set(R_TICK, tn > 0, TICK_X, TICK_Y, tick_w, 8 + TICK_ROW * tn);
    {   /* toast: where it fits left of the menu; the notice below it */
        int tx = TOAST_X + GX, ty = TOAST_Y + GY, ok = toast_show;
        if (tx + TOAST_W + 4 > mleft) { tx = (mleft - TOAST_W - 6) & ~1; ty = NOTE_Y - TOAST_H - 6; if (tx < GX + 8) ok = 0; }
        rg_set(R_TOAST, ok, tx, ty, TOAST_W, TOAST_H);
    }
    rg_set(R_HIST, pop_hist && rec.valid, POP_HX, POP_Y, POP_W, POP_H);
    rg_set(R_SPEC, pop_spec && spec_have, POP_SX, POP_Y, POP_W, POP_H);
    rg_set(R_PEAKS, pop_peaks && spec_have, POP_PX, PK_Y, POP_W, POP_H);
    rg_set(R_TREND, pop_trend, TR_X, TR_Y, TR_W, TR_H);
    ex_prepare();
    int lens_kind = 0, lens_ch = 0, lens_dir = 0, lens_stage = 0; unsigned lens_ms = 0, lens_dur = 0;
    int lens_on = tour_lens_info(&lens_kind, &lens_ch, &lens_dir, &lens_stage, &lens_ms, &lens_dur) && intg_on;
    rg_set(R_ICARD, intg_on && menu_page == PG_INTEG, IC_X, IC_Y, IC_W, IC_H);
    rg_set(R_LENS, lens_on, LN_X, LN_Y, LN_W, LN_H);
    rg_set(R_EXPL, intg_popup_active() && ex_ok, EX_X, ex_y(), EX_W, ex_height());
    rg_set(R_LAB, lab_active(), LAB_X, LAB_Y, LAB_W, LAB_H);
    rg_set(R_PROBE, probe_open(), PRB_X, PRB_Y, PRB_W, PRB_H);
    rg_set(R_HELP, help_page() >= 0, HELP_X, HELP_Y, HELP_W, HELP_H);
    rg_set(R_MBADGE, math_on, 312, 441, 42, 37);                    /* the M card of the bottom strip, lit while the math channel is on */
    rg_set(R_HINT, hist_view() > 0, HINT_X, HINT_Y, HINT_W, HINT_H);
    rg_set(R_CURS, cursor_on(), CURC_X, CURC_Y, CURC_W, CURC_H);
    char note_cut[48];
    const char *ndraw = nt;                                          /* the text the notice layer draws (cut to the room when the menu leaves little) */
    car_note[0] = 0;
    {
        int w = *nt ? text_w(F_XS, nt) + 20 : 0;
        if (w > NOTE_W) w = NOTE_W;
        w = (w + 1) & ~1;
        int nx = NOTE_X, ok = w > 0;
        int room = mleft - 8;                                        /* the widest notice that fits left of the menu (it may start at x = 2) */
#ifdef HOST
        if (menu_page == PG_CAR) { static int hook = -2; if (hook == -2) { const char *e_ = os_getenv("OTD_NOTE_ROOM"); hook = e_ ? (int)parse_uint(e_) : -1; } if (hook >= 0) room = hook; }       /* test hook: pretend the knob menu leaves this little room */
#endif
        if (ok && w > room) {
            if (menu_page == PG_CAR) { ok = 0; char *q = put_str(car_note, nt); *q = 0; }  /* no room left of the knob menu: the carousel shows it under the focus card */
            else if (room >= 100) {                                  /* a menu with several columns: show as much of it as fits, never nothing */
                int n = 0;
                while (nt[n] && n < 44) n++;
                for (;;) {
                    for (int i = 0; i < n; i++) note_cut[i] = nt[i];
                    char *q = note_cut + n; q = put_str(q, "..."); *q = 0;
                    if (text_w(F_XS, note_cut) + 20 <= room || n <= 4) break;
                    n--;
                    while (n > 4 && ((unsigned char)nt[n] & 0xC0) == 0x80) n--;      /* never inside a multi-byte character */
                }
                ndraw = note_cut; w = (text_w(F_XS, note_cut) + 21) & ~1; if (w > room) w = room & ~1;
            } else ok = 0;
        }
        if (ok && nx + w + 4 > mleft) { nx = (mleft - w - 6) & ~1; if (nx < 2) ok = 0; }
        rg_set(R_NOTE, ok, nx, NOTE_Y, w, NOTE_H);
    }
    rg_set(R_MENUX, nc > 0, mx_ax, MENU_Y, xr - mx_ax, MENU_H);
    rg_set(R_CAR, menu_page == PG_CAR, CAR_X, CAR_Y, CAR_W, CAR_H);
    rg_set(R_PAIR, pair_ui_mode() != PU_NONE, PQ_X, PQ_Y, PQ_W, PQ_H);      /* the top layer: the pairing question lies over everything, the menus included */
    for (int r = 0; r < NREG; r++) {                                 /* the rectangles that the sweep leaves alone */
        if (!rg[r].on || r == R_PMARK || r == R_MBADGE) continue;
        if (r == R_TMARK) add_ovl(rg[r].x, rg[r].y, GX + GW - rg[r].x, rg[r].h);       /* only its two columns inside the grid */
        else add_ovl(rg[r].x, rg[r].y, rg[r].w, rg[r].h);
    }
    ann_plan(now);                                                    /* bubbles: layout, the places they left, their rectangles */

    /* ===== 2. vacate: what a layer left is given back to the base image, once, before anything is drawn ===== */
    int bus_force = 0;
    for (int r = 0; r < NREG; r++) {
        if (!rgo[r].on) continue;
        if (rg[r].on && rg[r].x == rgo[r].x && rg[r].y == rgo[r].y && rg[r].w == rgo[r].w && rg[r].h == rgo[r].h) continue;
        if (r == R_BUS) bus_base_on = 0;
        clip_for(r, rgo[r].x, rgo[r].y, rgo[r].w, rgo[r].h, 1);
        restore(rgo[r].x, rgo[r].y, rgo[r].w, rgo[r].h);
        vacate_mark(rgo[r].x, rgo[r].y, rgo[r].w, rgo[r].h);
        clipn = 0;
        resweep = 1;
        if (r != R_BUS && bus_base_on && (r == R_MENUX || r == R_CAR || r == R_PAIR) && rgo[r].x < bus_bx + bus_bw && rgo[r].x + rgo[r].w > bus_bx) bus_force = 1;   /* the bus view was drawn around it: it has to fill the place */
    }

    /* the open menu is repainted only when its content changed: restore + redraw every frame showed the bars and boxes flickering */
    static unsigned menu_sig;
    unsigned sig = 0;
    if (menu_page >= 0) {
        sig = (unsigned)menu_page * 131u + (unsigned)(menu_focus + 2) * 7919u + (unsigned)fkey_panel + (unsigned)(menu_cur + 2) * 104729u + (unsigned)menu_mode * 13u + (unsigned)menu_rows * 977u + (unsigned)ui_zoom * 31u + (unsigned)guide_blink_page(menu_page) * 17u + (unsigned)bg_epoch * 40503u + pair_ui_gen() * 69069u;
        for (int i = 0; i < 16; i++) {
            const char *lb; char vv[MENU_VAL]; int st = 0;
            if (!menu_item(i, &lb, vv, &st)) { sig = sig * 31u + 1u; continue; }
            for (const char *s = lb; *s; s++) sig = sig * 31u + (unsigned char)*s;
            for (const char *s = vv; *s; s++) sig = sig * 31u + (unsigned char)*s;
            sig = sig * 31u + (unsigned)st;
        }
    }
    int menu_keep = menu_page >= 0 && menu_drawn && sig == menu_sig;

    /* ===== 3. base layers: top bar, status cards, footer, right column; never over a higher layer ===== */
    clipn = 0;                                                       /* the chrome lies under the menu layers only (the other layers do not reach it) */
    for (int k = R_MENUX; k < NREG; k++) if (rg[k].on) clip_add(rg[k].x, rg[k].y, rg[k].w, rg[k].h);
    restore(66, 2, 600, 28);
    if (!menu_keep) { restore(666, 2, 134, 28); restore(668, 34, 132, 444); }
    restore(354, 441, 312, 37); restore(2, 441, 308, 37);

    SEG(PF_T_TOP);
    /* top bar: status, mode and wfm/s */
    const char *label;
    unsigned dotc = COL_WAIT;
    if (cfg.mode == MODE_STOP || single_done) { label = "STOP"; dotc = COL_TEXT3; }
    else if (cfg.mode == MODE_SINGLE) { label = trigd ? "TRIG'D" : "SINGLE"; dotc = trigd ? COL_RUN : COL_WAIT; }
    else if (trigd) { label = "TRIG'D"; dotc = COL_RUN; }
    else label = cfg.autotrig && rec.valid ? "AUTO" : "WAIT";
    for (int j = -3; j <= 3; j++) for (int i = -3; i <= 3; i++) if (i * i + j * j <= 10) fill(76 + i, 16 + j, 1, 1, dotc, 255);
    if (cfg.mode == MODE_STOP || single_done) draw_run_pill("STOP", COL_STOP);
    else if (cfg.mode == MODE_SINGLE) draw_run_pill("SINGLE", COL_WAIT);
    else draw_run_pill("RUN", COL_RUN);
    int e = text(F_SB, 84, 20, label, COL_TEXT, 'l');
    text(F_XS, e + 6, 20, cfg.autotrig ? "AUTO" : "NORMAL", COL_TEXT3, 'l');
    if (hist_view()) draw_history_bar();
    else {
        p = put_uint(buf, wfm_per_s); p = put_str(p, " wfm/s"); *p = 0;
        text(F_XS, 492, 19, buf, COL_TEXT3, 'l');
        if (auto_level) {                                            /* the AUTO level in the status bar: "AUTO 2/3" (docs/ui/auto_mode.md) */
            char ab[24], *q = put_str(ab, "AUTO "); q = put_uint(q, (unsigned)auto_level); q = put_str(q, "/3"); *q = 0;
            text(F_XS, 492 + text_w(F_XS, buf) + 12, 19, ab, COL_WAIT, 'l');
        }
    }
    if (rec.valid) minimap();
    draw_footer();
    draw_vcards();
    if (remote_active()) draw_badge();

    SEG(PF_T_TOP);
    /* right column: menu (replaces the cards), cards, or nothing */
    int right_drawn = !menu_keep;
    if (menu_page == PG_CAR) { if (!menu_keep) { draw_menu_title(); fill(668, 34, 132, 444, COL_BG, 255); menu_sig = sig; } menu_drawn = 1; }
    else if (menu_page >= 0) { if (!menu_keep) { draw_menu_title(); draw_menu(); menu_sig = sig; } menu_drawn = 1; }
    else if (menu_drawn = 0, !show_cards) fill(668, 34, 132, 444, COL_BG, 255);
    else if (rec.valid) {
        for (int k = 0; k < 6; k++) {
            int dc, m;
            if (rcards_mode == 0) { int c = k / 3; dc = c == 1 && math_on && math_cards ? 2 : c; m = meas_sel[dc][k % 3]; for (int j = 0; j < k % 3; j++) if (meas_sel[dc][j] == m) { m = extra_meas(dc, k % 3); break; } }      /* a doubled slot shows another measurement; CH1 above, CH2 (or M) below */
            else { dc = rcards_mode - 1; m = k < 3 ? meas_sel[dc][k] : extra_meas(dc, k - 3); }                              /* one channel: the chosen three, then three more */
            measure_card(k, dc, m);
        }
    }
    dmark(66, 2, 600, 28);
    if (right_drawn) { dmark(666, 2, 134, 28); dmark(668, 34, 132, 444); }
    dmark(354, 441, 312, 37); dmark(2, 441, 308, 37);
    clipn = 0;
    SEG(PF_T_RIGHT);

    /* ===== 4. the layers, bottom to top ===== */
    if (layer_begin(R_PMARK)) { draw_pmarks(); layer_end(R_PMARK); }

    /* bus view (busview.c): over the plot while a sure bus is shown; drawn only when it changed. It is part of the base image of the layers above it (bus_img);
     * where a cached higher layer (menu columns, knob menu) lies over it, it is drawn around them */
    {
        static unsigned seen_bgen;
        int redraw = rg[R_BUS].on && (!rgo[R_BUS].on || rgo[R_BUS].x != rg[R_BUS].x || rgo[R_BUS].w != rg[R_BUS].w || rgo[R_BUS].h != rg[R_BUS].h || bvu.gen != seen_bgen || bus_force);
        if (redraw) {
            clipn = 0;
            for (int k = R_MENUX; k < NREG; k++) if (rg[k].on) clip_add(rg[k].x, rg[k].y, rg[k].w, rg[k].h);
            restore(bg_.x, bg_.y, bg_.w, bg_.h);
            unsigned long long t0_ = os_now_us();
            draw_busview(&bg_);
            unsigned long long dt_ = os_now_us() - t0_;
            bvu.draw_us = dt_ > 1000000 ? 1000000 : (unsigned)dt_; bvu.draws++;
            if (bvu.draw_us > bvu.draw_max_us || bvu.draws % 64 == 1) bvu.draw_max_us = bvu.draw_us;
            for (int j = 0; j < bg_.h; j++)
                copy_words((volatile unsigned *)&bus_img[j * GW], (const unsigned *)&back[(bg_.y + j) * W + bg_.x], bg_.w / 2);
            for (int k = 0; k < clipn; k++) {
                int cx0 = clipr[k][0] > bg_.x ? clipr[k][0] : bg_.x, cx1 = clipr[k][0] + clipr[k][2] < bg_.x + bg_.w ? clipr[k][0] + clipr[k][2] : bg_.x + bg_.w;
                for (int j = clipr[k][1]; j < clipr[k][1] + clipr[k][3]; j++)
                    if (j >= bg_.y && j < bg_.y + bg_.h && cx0 < cx1) copy_words((volatile unsigned *)&bus_img[(j - bg_.y) * GW + (cx0 - bg_.x)], (const unsigned *)&bg[j * W + cx0], (cx1 - cx0) / 2);
            }
            bus_base_on = 1; bus_bx = bg_.x; bus_by = bg_.y; bus_bw = bg_.w; bus_bh = bg_.h;
            dmark(bg_.x, bg_.y, bg_.w, bg_.h);
            clipn = 0;
        }
        if (!rg[R_BUS].on) bus_base_on = 0;
        else busview_geo_set(&bg_);
        seen_bgen = bvu.gen;
    }
    if (layer_begin(R_HMARK)) { draw_hmark(); layer_end(R_HMARK); }
    if (layer_begin(R_TMARK)) { draw_trig_marker(); layer_end(R_TMARK); }
    if (layer_begin(R_TICK)) { draw_ticker(); layer_end(R_TICK); }
    if (layer_begin(R_TOAST)) {                                      /* toast: key fact from the stable values of CH1 / CH2 (or the external card, link 0x73) */
        if (ext) toast(rg[R_TOAST].x, rg[R_TOAST].y, ext_title, ext_accent, ext_l1, ext_l2);
        else toast(rg[R_TOAST].x, rg[R_TOAST].y, tst_title, COL_INFO, tst_l1, tst_l2);
        layer_end(R_TOAST);
    }
    if (layer_begin(R_HIST)) { if (fresh || !hist_have) { hist_compute(&hres); hist_have = 1; } draw_hist(POP_HX, POP_Y); layer_end(R_HIST); }
    if (layer_begin(R_SPEC)) { draw_spec(POP_SX, POP_Y); layer_end(R_SPEC); }
    if (layer_begin(R_PEAKS)) { draw_peaks(POP_PX, PK_Y); layer_end(R_PEAKS); }
    if (layer_begin(R_TREND)) { draw_trend(TR_X, TR_Y); layer_end(R_TREND); }
    if (layer_begin(R_ICARD)) { draw_icard(); layer_end(R_ICARD); }
    if (layer_begin(R_LAB)) { draw_lab(); layer_end(R_LAB); }
    if (layer_begin(R_PROBE)) { draw_probe(); layer_end(R_PROBE); }
    if (layer_begin(R_HELP)) { draw_help(); layer_end(R_HELP); }
    if (layer_begin(R_LENS)) { draw_lens(lens_kind, lens_ch, lens_dir, lens_stage, lens_ms, lens_dur); layer_end(R_LENS); }
    if (layer_begin(R_EXPL)) { draw_explain(); layer_end(R_EXPL); }
    if (layer_begin(R_MBADGE)) {
        fill(314, 445, 36, 29, COL_PANEL, 255);
        fill(320, 449, 22, 22, COL_MATH, 255);
        text(F_SB, 331, 466, "M", COL_BG, 'c');
        layer_end(R_MBADGE);
    }
    if (layer_begin(R_HINT)) { draw_history_hint(); layer_end(R_HINT); }
    { static int seen_cmp; if (compare_mode != seen_cmp) { seen_cmp = compare_mode; resweep = 1; } }       /* COMPARE switched */
    if (ref_key() != rkey_built) resweep = 1;                    /* a reference or the time base of the shown record changed: new layers, new sweep */
    { static unsigned seen_vgen; if (vert_gen() != seen_vgen) { seen_vgen = vert_gen(); resweep = 1; } }          /* channel on / off, range, position: a new sweep */
    if (cursor_gen() != seen_cgen) { seen_cgen = cursor_gen(); resweep = 1; }          /* a moved cursor needs a new sweep even when the traces stand still */
    if (layer_begin(R_CURS)) { draw_cursor_card(); layer_end(R_CURS); }
    if (layer_begin(R_NOTE)) {                                       /* the notice: below the menu layers, left of them (or hidden when there is no room) */
        fill(rg[R_NOTE].x, NOTE_Y, rg[R_NOTE].w, NOTE_H, COL_PANEL, 235);
        fill(rg[R_NOTE].x, NOTE_Y + 4, 3, NOTE_H - 8, autoset_running ? COL_WAIT : COL_INFO, 255);
        text(F_XS, rg[R_NOTE].x + 10, NOTE_Y + 15, ndraw, COL_TEXT, 'l');
        layer_end(R_NOTE);
    }
    /* further menu columns: an overlay to the left of the right column; cached like the right column (nothing below it may write into it) */
    if (rg[R_MENUX].on) {
        int same_rect = rgo[R_MENUX].on && rgo[R_MENUX].x == rg[R_MENUX].x && rgo[R_MENUX].w == rg[R_MENUX].w;
        if (!menu_keep || !same_rect) {
            layer_begin(R_MENUX);
            fill(mx_ax, MENU_Y, xr - mx_ax, MENU_H, COL_BG, 255);
            for (int c = c0; c < nc; c++) draw_menu_col(c);
            layer_end(R_MENUX);
        }
    }
    {                                                                                /* the knob menu over the right half: redrawn only when its content changed (two big alpha fills cost 10-20 ms on the ARM) */
        static unsigned car_sig; static int car_cost_us, car_draws, car_skips;
        unsigned sg = (unsigned)(car_focus() + 2) * 7919u + (unsigned)car_n() * 131u + (unsigned)menu_mode * 13u + (unsigned)bg_epoch * 40503u + (unsigned)ui_scheme_get() * 977u + (unsigned)ui_zoom * 31u + pair_ui_gen() * 69069u;
        if (menu_page == PG_CAR) {
            int f = car_focus();
            for (int k = f - 5; k <= f + 5; k++) {
                int pg, e2, sec, st; char lb[MENU_VAL], vl[MENU_VAL]; const char *help;
                if (!car_info(k, &pg, &e2, &sec, lb, vl, &st, &help)) continue;
                for (const char *q = lb; *q; q++) sg = sg * 31u + (unsigned char)*q;
                for (const char *q = vl; *q; q++) sg = sg * 31u + (unsigned char)*q;
                for (const char *q = help; *q; q++) sg = sg * 31u + (unsigned char)*q;
                sg = sg * 31u + (unsigned)st + (unsigned)car_is_pinned(pg, e2) * 7u;
            }
        }
        for (const char *q = car_note; *q; q++) sg = sg * 31u + (unsigned char)*q;                  /* the notice line is part of the card */
        if (rg[R_CAR].on) {
            if (rgo[R_CAR].on && sg == car_sig) { car_skips++; }
            else {
                unsigned t0 = os_now_us();
                layer_begin(R_CAR);
                draw_car();
                layer_end(R_CAR);
                car_sig = sg; car_cost_us = (int)(os_now_us() - t0); car_draws++;
            }
        }
        car_stat[0] = car_cost_us; car_stat[1] = car_draws; car_stat[2] = car_skips;
    }
    if (layer_begin(R_PAIR)) { draw_pair(); layer_end(R_PAIR); }  /* above the menu layers, which are clipped by its rectangle */
    SEG(PF_T_MID);
    { unsigned long long tp_a = os_now_us(); ann_draw(); perf_add(PF_ANN, tp_a); }
    for (int r = 0; r < NREG; r++) rgo[r] = rg[r];
    tseg = os_now_us();
    dflush();                                                        /* the one and only write of the tick to the frame buffer */
    SEG(PF_T_COPY);
    if (resweep) { resweep = 0; sweep(); }
    SEG(PF_T_SWEEP);
    perf_add(PF_T_REAL, tseg0);
    tick_cost_ms = (unsigned)(os_now_us() - tseg0) / 1000;
    key_shown();
#ifdef HOST
    tw_in_tick = 0;
#endif
}

/* OpenTrace start-up animation renderer.  Integer only, no libc, no heap, ~11 KB of static RAM.
 * Scanline rasteriser: 4 sub-scanlines per pixel row, exact horizontal coverage in 1/16 px,
 * non-zero winding, all shapes composited straight into the RGB565 destination.
 * Data format: see tools/splash_build.py. */
#pragma GCC optimize("no-tree-loop-distribute-patterns")
#include "splash.h"
#include "splash_data.h"

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;
typedef unsigned int __attribute__((may_alias)) u32a;

#ifdef SPLASH_COUNT
unsigned long splash_cnt[SC_N];
#define CNT(k, n) (splash_cnt[k] += (unsigned long)(n))
#else
#define CNT(k, n) ((void)0)
#endif

#define MAXE 320   /* edges per shape */
#define MAXP 320   /* points per shape */
#define MAXACT 160 /* simultaneously active edges */
#define MAXCR 64   /* crossings per sub-scanline */
#define MAXROWS 512
#define MAXW 1024
#define NGRAD (sizeof(sd_gx) / sizeof(sd_gx[0]) / 2)
#define LUTN 128

enum { A_NONE, A_FADE, A_FADE_OPAQUE, A_SLIDE, A_MOVE, A_TRACE };

typedef struct {
    s32 x0;   /* x at first sample, 1/16 px in Q16 */
    s32 dx;   /* x step per sub-scanline, Q16 */
    u32 meta; /* s0 | s1 << 11 | (dir > 0) << 22 ; sample indices relative to the shape's first row */
} Edge;

static Edge E[MAXE];
static u16 nxt[MAXE];
static u16 head[MAXROWS];
static u16 act[MAXACT];
static short P[2 * MAXP];
static short D[MAXW + 2];
static s32 kx[4][MAXCR];
static int ncr[4];
static u16 lut[NGRAD][LUTN];
static int lut_ready;

static u16 *g_dst;
static int g_stride, g_w, g_h;
static int g_S, g_X0, g_Y0;
static int g_gx0, g_ginv; /* gradient: px16 origin and index scale */

static u32 sp_udiv(u32 a, u32 b)
{
    u32 q = 0;
    int sh;
    if (b == 0)
        return 0xFFFFFFFFu;
    if (a < b)
        return 0;
    sh = __builtin_clz(b) - __builtin_clz(a);
    b <<= sh;
    for (; sh >= 0; sh--) {
        q <<= 1;
        if (a >= b) {
            a -= b;
            q |= 1;
        }
        b >>= 1;
    }
    return q;
}

static s32 sp_sdiv(s32 a, s32 b)
{
    int neg = 0;
    u32 q;
    if (a < 0) {
        a = -a;
        neg = 1;
    }
    if (b < 0) {
        b = -b;
        neg ^= 1;
    }
    q = sp_udiv((u32)a, (u32)b);
    return neg ? -(s32)q : (s32)q;
}

static u32 sp_isqrt(u32 v)
{
    u32 r = 0, bit = 1u << 30;
    while (bit > v)
        bit >>= 2;
    while (bit) {
        if (v >= r + bit) {
            v -= r + bit;
            r = (r >> 1) + bit;
        } else
            r >>= 1;
        bit >>= 2;
    }
    return r;
}

static inline u16 blend565(u16 d, u16 s, u32 a) /* a = 0..32 */
{
    u32 dd = (d | ((u32)d << 16)) & 0x07E0F81Fu;
    u32 ss = (s | ((u32)s << 16)) & 0x07E0F81Fu;
    u32 r = ((((ss - dd) * a) >> 5) + dd) & 0x07E0F81Fu;
    return (u16)(r | (r >> 16));
}

/* fill n pixels with v; 32-bit stores when aligned (two pixels per bus access) */
static void fill_row(u16 *p, int n, u16 v)
{
    u32 v2 = v | ((u32)v << 16);
    if (n <= 0)
        return;
    CNT(SC_DST_W, (n + 1) / 2 + 1);
    if ((unsigned long)p & 2) {
        *p++ = v;
        n--;
    }
    {
        u32a *q = (u32a *)p;
        int m = n >> 1;
        while (m >= 4) {
            q[0] = v2;
            q[1] = v2;
            q[2] = v2;
            q[3] = v2;
            q += 4;
            m -= 4;
        }
        while (m-- > 0)
            *q++ = v2;
        if (n & 1)
            *(u16 *)q = v;
    }
}

static u32 ease_q16(unsigned ez, unsigned t, unsigned t0, unsigned tl)
{
    u32 x, i, f;
    s32 a, b, v;
    if (t <= t0)
        return 0;
    if (t >= t0 + tl)
        return 65536;
    x = sp_udiv((t - t0) << 16, tl);
    i = x >> 10;
    f = x & 1023;
    a = sd_ease[ez][i];
    b = sd_ease[ez][i + 1];
    CNT(SC_ROM_R, 2);
    v = a + (((b - a) * (s32)f) >> 10);
    return (u32)(v + (v >> 15));
}

static void build_lut(void)
{
    unsigned g, i, k;
    for (g = 0; g < NGRAD; g++) {
        const u8 *st = sd_gs + g * SD_NSTOPS * 4;
        for (i = 0; i < LUTN; i++) {
            s32 t = (s32)(i * 2 + (i >> 6)); /* 0..255 */
            s32 c[3];
            if (t > 255)
                t = 255;
            for (k = 0; k + 1 < SD_NSTOPS && t > st[(k + 1) * 4]; k++)
                ;
            if (k + 1 >= SD_NSTOPS)
                k = SD_NSTOPS - 2;
            {
                s32 o0 = st[k * 4], o1 = st[(k + 1) * 4];
                s32 f = o1 > o0 ? sp_sdiv((t - o0) << 8, o1 - o0) : 0;
                int j;
                if (f < 0)
                    f = 0;
                if (f > 256)
                    f = 256;
                for (j = 0; j < 3; j++) {
                    s32 a = st[k * 4 + 1 + j], b = st[(k + 1) * 4 + 1 + j];
                    c[j] = a + (((b - a) * f) >> 8);
                }
            }
            lut[g][i] = (u16)(((c[0] >> 3) << 11) | ((c[1] >> 2) << 5) | (c[2] >> 3));
        }
    }
    lut_ready = 1;
}

/* ---- scanline rasteriser ----
 * P holds the polygons (px16), cn[] the point count of each contour.
 * Coverage of each pixel = sum over 4 sub-scanlines of the exact horizontal overlap (0..64). */
static void raster(const u8 *cn, int nc, u16 col, const u16 *gl, u32 alpha)
{
    int np = 0, c, k, i;
    int ymin = 1 << 30, ymax = -(1 << 30);
    int r0, r1, nrows, base, ne = 0, na = 0, r;
    int wmax16 = (g_w < MAXW ? g_w : MAXW) << 4;
    int wlim = g_w < MAXW ? g_w : MAXW;

    for (c = 0; c < nc; c++)
        np += cn[c];
    CNT(SC_ROM_R, nc);
    for (i = 0; i < np; i++) {
        int y = P[2 * i + 1];
        if (y < ymin)
            ymin = y;
        if (y > ymax)
            ymax = y;
    }
    CNT(SC_RAM_R, np);
    r0 = ymin >> 4;
    r1 = (ymax - 1) >> 4;
    if (r0 < 0)
        r0 = 0;
    if (r1 > g_h - 1)
        r1 = g_h - 1;
    if (r1 - r0 + 1 > MAXROWS)
        r1 = r0 + MAXROWS - 1;
    if (r1 < r0)
        return;
    nrows = r1 - r0 + 1;
    base = r0 << 4;
    for (r = 0; r < nrows; r++)
        head[r] = 0;
    CNT(SC_RAM_W, nrows);

    /* edge table */
    {
        const short *p = P;
        for (c = 0; c < nc; c++) {
            int n = cn[c];
            int px = p[2 * (n - 1)], py = p[2 * (n - 1) + 1];
            for (i = 0; i < n; i++) {
                int x1 = p[2 * i], y1 = p[2 * i + 1];
                int xa, ya, xb, yb, dir, s0, s1, sy0, sq;
                if (y1 > py) {
                    xa = px; ya = py; xb = x1; yb = y1; dir = 1;
                } else if (y1 < py) {
                    xa = x1; ya = y1; xb = px; yb = py; dir = 0;
                } else {
                    px = x1; py = y1;
                    continue;
                }
                px = x1; py = y1;
                ya -= base;
                yb -= base;
                s0 = (ya + 1) >> 2;
                s1 = ((yb + 1) >> 2) - 1;
                if (s0 < 0)
                    s0 = 0;
                if (s1 > nrows * 4 - 1)
                    s1 = nrows * 4 - 1;
                if (s0 > s1 || ne >= MAXE)
                    continue;
                sy0 = s0 * 4 + 2;
                sq = sp_sdiv((xb - xa) << 14, yb - ya); /* Q14 per 1/16 px of y */
                E[ne].x0 = (xa << 16) + (sy0 - ya) * sq * 4;
                E[ne].dx = s1 > s0 ? sq * 16 : 0;
                E[ne].meta = (u32)s0 | ((u32)s1 << 11) | ((u32)dir << 22);
                nxt[ne] = head[s0 >> 2];
                head[s0 >> 2] = (u16)(ne + 1);
                ne++;
            }
            p += 2 * n;
        }
        CNT(SC_RAM_R, np * 2 + ne);
        CNT(SC_RAM_W, ne * 5);
    }

    for (r = 0; r < nrows; r++) {
        int pmin = wlim + 1, pmax = -1;
        u16 *row = g_dst + (r0 + r) * g_stride;
        int e, nspan = 0;

        for (e = head[r]; e; e = nxt[e - 1])
            if (na < MAXACT)
                act[na++] = (u16)(e - 1);
        CNT(SC_RAM_R, 1);

        /* keep the active list ordered by x at the row's first sub-scanline: it is almost sorted
         * already, and it makes the per-sub-scanline sorting below nearly free */
        {
            int j, ash = 0;
            s32 xk[MAXACT];
            for (j = 0; j < na; j++) {
                const Edge *ed = &E[act[j]];
                s32 key = ed->x0 + (r * 4 - (int)(ed->meta & 2047)) * ed->dx;
                u16 id = act[j];
                int q = j;
                while (q > 0 && xk[q - 1] > key) {
                    xk[q] = xk[q - 1];
                    act[q] = act[q - 1];
                    q--;
                    ash++;
                }
                xk[q] = key;
                act[q] = id;
            }
            CNT(SC_RAM_R, na * 3 + ash * 2);
            CNT(SC_RAM_W, na * 2 + ash * 2);
        }

        /* crossings of the 4 sub-scanlines: every active edge is read once per row */
        {
            int j, m = 0, ncross = 0, shifts = 0;
            for (k = 0; k < 4; k++)
                ncr[k] = 0;
            for (j = 0; j < na; j++) {
                u16 id = act[j];
                const Edge *ed = &E[id];
                u32 mt = ed->meta;
                int s0 = (int)(mt & 2047), s1 = (int)((mt >> 11) & 2047);
                int dirbit = (int)((mt >> 22) & 1);
                s32 xr = ed->x0, dxr = ed->dx;
                for (k = 0; k < 4; k++) {
                    int s = r * 4 + k;
                    if (s >= s0 && s <= s1 && ncr[k] < MAXCR) {
                        s32 x = (xr + (s - s0) * dxr) >> 16;
                        s32 key = (x << 1) | dirbit;
                        int q = ncr[k]++;
                        while (q > 0 && kx[k][q - 1] > key) {
                            kx[k][q] = kx[k][q - 1];
                            q--;
                            shifts++;
                        }
                        kx[k][q] = key;
                        ncross++;
                    }
                }
                if ((s1 >> 2) > r)
                    act[m++] = id;
            }
            CNT(SC_EROWS, na);
            CNT(SC_CROSS, ncross);
            CNT(SC_SHIFT, shifts);
            CNT(SC_RAM_R, na * 4 + ncross + shifts);
            CNT(SC_RAM_W, m + ncross + shifts);
            na = m;
        }
        for (k = 0; k < 4; k++) {
            int n = ncr[k], j;
            {
                int wind = 0, xs = 0;
                for (j = 0; j < n; j++) {
                    int x = kx[k][j] >> 1, was = wind;
                    wind += (kx[k][j] & 1) ? 1 : -1;
                    if (was == 0 && wind != 0)
                        xs = x;
                    else if (was != 0 && wind == 0) {
                        int xa = xs, xb = x, ia, ib, fa, fb;
                        if (xa < 0)
                            xa = 0;
                        if (xb > wmax16)
                            xb = wmax16;
                        if (xb <= xa)
                            continue;
                        ia = xa >> 4;
                        ib = xb >> 4;
                        fa = xa & 15;
                        fb = xb & 15;
                        if (ia == ib) {
                            D[ia] += (short)(xb - xa);
                            D[ia + 1] -= (short)(xb - xa);
                        } else {
                            D[ia] += (short)(16 - fa);
                            D[ia + 1] += (short)fa;
                            D[ib] += (short)(fb - 16);
                            D[ib + 1] -= (short)fb;
                        }
                        if (ia < pmin)
                            pmin = ia;
                        if (ib > pmax)
                            pmax = ib;
                        nspan++;
                    }
                }
            }
        }
        CNT(SC_RAM_R, nspan * 4);
        CNT(SC_RAM_W, nspan * 4);

        /* resolve the row: prefix sum of D -> coverage */
        if (pmax >= 0) {
            int cov = 0, x, last = pmax + 1;
            if (last > wlim)
                last = wlim;
            CNT(SC_RAM_R, last - pmin + 1);
            CNT(SC_DPASS, last - pmin + 1);
            for (x = pmin; x <= last; x++) {
                int dv = D[x];
                u32 a8;
                if (dv) {
                    D[x] = 0;
                    cov += dv;
                    CNT(SC_RAM_W, 1);
                }
                if (cov <= 0 || x >= g_w)
                    continue;
                a8 = ((u32)cov * alpha) >> 6;
                if (a8 > 255)
                    a8 = 255;
                if (a8 < 4)
                    continue;
                {
                    u16 s = col;
                    if (gl) {
                        int gi = (int)(((s32)(x * 16 + 8 - g_gx0) * g_ginv) >> 16);
                        if (gi < 0)
                            gi = 0;
                        if (gi > LUTN - 1)
                            gi = LUTN - 1;
                        s = gl[gi];
                        CNT(SC_RAM_R, 1);
                    }
                    if (a8 >= 252) {
                        row[x] = s;
                        CNT(SC_DST_W, 1);
                    } else {
                        row[x] = blend565(row[x], s, (a8 + 4) >> 3);
                        CNT(SC_DST_R, 1);
                        CNT(SC_DST_W, 1);
                    }
                }
            }
            if (pmax >= wlim) /* the trailing delta of a span ending at the right edge */
                D[wlim + 1] = 0;
        }
    }
}

static int xf(int v, int o) { return (((v + o) * g_S) >> 16); }

/* unit circle, 12 points, Q14, clockwise on screen -> same orientation as the segment rectangles */
static const short circ[12][2] = {
    {16384, 0}, {14189, -8192}, {8192, -14189}, {0, -16384}, {-8192, -14189}, {-14189, -8192},
    {-16384, 0}, {-14189, 8192}, {-8192, 14189}, {0, 16384}, {8192, 14189}, {14189, 8192}};

static void add_circle(int *np, int cx, int cy, int r, u8 *cn, int *nc)
{
    int k;
    for (k = 0; k < 12; k++) {
        P[2 * *np] = (short)(cx + ((circ[k][0] * r) >> 14));
        P[2 * *np + 1] = (short)(cy + ((circ[k][1] * r) >> 14));
        (*np)++;
    }
    cn[(*nc)++] = 12;
}

/* Poly-line stroke with round caps/joins, drawn up to arc length Lq4 (1/16 units).
 * Every segment is a rectangle and every vertex a 12-gon; non-zero winding merges them. */
static int build_trace(const short *pts, int n, int Lq4, int radq4, u8 *cn)
{
    int vx[12], vy[12], i, np = 0, nc = 0;
    int r = (radq4 * g_S) >> 16;
    int L = (Lq4 * g_S) >> 16, cum = 0;
    if (n > 12)
        n = 12;
    for (i = 0; i < n; i++) {
        vx[i] = g_X0 + xf(pts[2 * i], 0);
        vy[i] = g_Y0 + xf(pts[2 * i + 1], 0);
    }
    CNT(SC_ROM_R, 2 * n);
    if (L <= 0)
        return 0;
    for (i = 0; i + 1 < n; i++) {
        int dx = vx[i + 1] - vx[i], dy = vy[i + 1] - vy[i];
        int len = (int)sp_isqrt((u32)(dx * dx + dy * dy));
        int rem = L - cum, ex, ey, ux, uy, nx, ny;
        if (len == 0)
            continue;
        if (rem <= 0)
            break;
        ux = sp_sdiv(dx << 14, len);
        uy = sp_sdiv(dy << 14, len);
        if (rem < len) {
            ex = vx[i] + ((ux * rem) >> 14);
            ey = vy[i] + ((uy * rem) >> 14);
        } else {
            ex = vx[i + 1];
            ey = vy[i + 1];
        }
        nx = (-uy * r) >> 14;
        ny = (ux * r) >> 14;
        P[2 * np] = (short)(vx[i] + nx); P[2 * np + 1] = (short)(vy[i] + ny); np++;
        P[2 * np] = (short)(ex + nx); P[2 * np + 1] = (short)(ey + ny); np++;
        P[2 * np] = (short)(ex - nx); P[2 * np + 1] = (short)(ey - ny); np++;
        P[2 * np] = (short)(vx[i] - nx); P[2 * np + 1] = (short)(vy[i] - ny); np++;
        cn[nc++] = 4;
        if (i == 0)
            add_circle(&np, vx[0], vy[0], r, cn, &nc);
        add_circle(&np, ex, ey, r, cn, &nc);
        cum += len;
    }
    CNT(SC_RAM_W, np * 2);
    return nc;
}

static void render_core(u16 *dst, int stride, int w, int h, unsigned t, int full)
{
    int m = w < h ? w : h, i;
    int cx0, cy0, cx1, cy1;
    if (w <= 0 || h <= 0)
        return;
    if (t > SD_T_END)
        t = SD_T_END;
    if (!lut_ready)
        build_lut();
    g_dst = dst;
    g_stride = stride;
    g_w = w;
    g_h = h;
    g_S = m * 128; /* Q16 scale: m / 512 */
    g_X0 = (w - m) * 8;
    g_Y0 = (h - m) * 8;

    /* logo content rectangle in px (conservative) */
    cx0 = ((g_X0 + ((SD_CX0 * g_S) >> 16)) >> 4) - 1;
    cy0 = ((g_Y0 + ((SD_CY0 * g_S) >> 16)) >> 4) - 1;
    cx1 = ((g_X0 + ((SD_CX1 * g_S) >> 16)) >> 4) + 2;
    cy1 = ((g_Y0 + ((SD_CY1 * g_S) >> 16)) >> 4) + 2;
    if (cx0 < 0) cx0 = 0;
    if (cy0 < 0) cy0 = 0;
    if (cx1 > w) cx1 = w;
    if (cy1 > h) cy1 = h;
    if (full) {
        int y;
        for (y = 0; y < h; y++)
            fill_row(dst + y * stride, w, SPLASH_BG565);
    } else {
        int y;
        for (y = cy0; y < cy1; y++)
            fill_row(dst + y * stride + cx0, cx1 - cx0, SPLASH_BG565);
    }

    for (i = 0; i < SD_NSHAPES; i++) {
        const unsigned short *sh = sd_shape[i];
        unsigned an = sh[6] & 15, ez = sh[6] >> 4;
        u32 e = 65536, alpha = 255;
        int ox = 0, oy = 0, nc, kind = sh[1] >> 8;
        u8 cnl[40];
        const u8 *cn;
        const u16 *gl = 0;
        CNT(SC_ROM_R, 6);
        if (an != A_NONE) {
            e = ease_q16(ez, t, sh[4], sh[5]);
            if (e == 0)
                continue;
            alpha = (e * 255) >> 16;
            if (an == A_FADE_OPAQUE)
                alpha = 255;
            else if (an == A_SLIDE)
                oy = (int)((sh[7] * (65536 - e)) >> 16);
            else if (an == A_MOVE) {
                const short *mv = sd_move + 4 * sh[7];
                ox = mv[0] + (int)(((mv[2] - mv[0]) * (s32)e) >> 16);
                oy = mv[1] + (int)(((mv[3] - mv[1]) * (s32)e) >> 16);
                CNT(SC_ROM_R, 4);
            }
            if (alpha == 0)
                continue;
        }
        if (kind == 1) { /* gradient stroke polyline */
            int g = sh[9] - 1;
            int gx0 = sd_gx[2 * g], gx1 = sd_gx[2 * g + 1];
            int gw = ((gx1 - gx0) * g_S) >> 16;
            int len = (int)((sh[7] * e) >> 16);
            nc = build_trace(sd_pts + 2 * sh[0], sd_cnt[sh[2]], len, sh[8], cnl);
            if (nc == 0)
                continue;
            g_gx0 = g_X0 + ((gx0 * g_S) >> 16);
            g_ginv = gw > 0 ? (int)sp_udiv((LUTN - 1) << 16, (u32)gw) : 0;
            gl = lut[g];
            cn = cnl;
        } else {
            int k, np = 0;
            const short *sp = sd_pts + 2 * sh[0];
            nc = sh[1] & 255;
            cn = sd_cnt + sh[2];
            for (k = 0; k < nc; k++)
                np += cn[k];
            for (k = 0; k < np; k++) {
                P[2 * k] = (short)(g_X0 + xf(sp[2 * k], ox));
                P[2 * k + 1] = (short)(g_Y0 + xf(sp[2 * k + 1], oy));
            }
            CNT(SC_ROM_R, 2 * np);
            CNT(SC_RAM_W, 2 * np);
        }
        raster(cn, nc, (u16)sh[3], gl, alpha);
    }
}

void splash_render(unsigned short *dst, int stride_px, int w, int h, unsigned t_ms)
{
    render_core(dst, stride_px, w, h, t_ms, 1);
}

void splash_render_content(unsigned short *dst, int stride_px, int w, int h, unsigned t_ms)
{
    render_core(dst, stride_px, w, h, t_ms, 0);
}

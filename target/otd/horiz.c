/* Horizontal position and zoom window of the display (HORIZONTAL POSITION knob, menu page Time base).
 *
 * The record holds 4064 samples per channel with the trigger point at sample CENTER (2022); the screen shows 3200 of them (16 divisions of 200
 * samples), the window 422 .. 3621. This module moves and narrows that window:
 *   position  samples the trigger point sits right of the screen centre (positive: shows more of the time before the trigger).
 *             Range with the full window -442 .. +422 samples = -2.2 .. +2.1 divisions.
 *   zoom      index 0 .. 5 = x1 .. x32 (window 3200, 1600, 800, 400, 200, 100 samples around the sample at the screen centre).
 * Display only: nothing is written to the FPGA and the measurements read the whole record. The window goes to the overlay (overlay_set_full).
 * The position is kept in time when the time base changes (samples are rescaled) and saved in settings.cfg (hz).
 * A true trigger delay (FPGA pre / post-trigger depth, registers 0x0d .. 0x15) is not part of this: see docs/manual/03-main-view.md. */
#include "otd.h"
#include "insight.h"

static const unsigned short span_of[HZ_NZOOM] = {3200, 1600, 800, 400, 200, 100};
static int h_pos, h_zoom, h_tb = -1;
static unsigned h_gen = 1;

static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

int horiz_span(void) { return span_of[h_zoom]; }
int horiz_zoom(void) { return h_zoom; }
int horiz_pos(void) { return h_pos; }
unsigned horiz_gen(void) { return h_gen; }

void horiz_limits(int *lo, int *hi)
{
    int span = span_of[h_zoom];
    *hi = CENTER - span / 2;                               /* the window starts at sample 0 */
    *lo = CENTER - span / 2 - (NSAMP - span);              /* the window ends at the last sample */
}

int horiz_start(void)
{
    int span = span_of[h_zoom];
    return clampi(CENTER - h_pos - span / 2, 0, NSAMP - span);
}

/* 0 ok, 1 out of range (nothing changes). pos == HZ_KEEP_POS / zoom == HZ_KEEP_ZOOM leave a value as it is; a kept position is clamped to the new zoom */
int horiz_set(int pos, int zoom)
{
    int z = zoom == HZ_KEEP_ZOOM ? h_zoom : zoom;
    if (z < 0 || z >= HZ_NZOOM) return 1;
    int lo, hi, oz = h_zoom;
    h_zoom = z;
    horiz_limits(&lo, &hi);
    h_zoom = oz;
    int p = pos == HZ_KEEP_POS ? h_pos : pos;
    if (pos != HZ_KEEP_POS && (p < lo || p > hi)) return 1;
    p = clampi(p, lo, hi);
    if (p == h_pos && z == h_zoom) return 0;
    h_pos = p; h_zoom = z; h_gen++;
    settings_save();
    return 0;
}

/* one code of the knob (four per detent): 1/640 of the window = one pixel, at least one sample; a detent is 4 pixels = 20 samples at x1 */
void horiz_step(int dir)
{
    int step = span_of[h_zoom] / 640;
    if (step < 1) step = 1;
    int lo, hi;
    horiz_limits(&lo, &hi);
    int p = clampi(h_pos + dir * step, lo, hi);
    if (p != h_pos) { h_pos = p; h_gen++; settings_save(); }
}

void horiz_reset(void) { horiz_set(0, HZ_KEEP_ZOOM); }
void horiz_zoom_step(int dir) { horiz_set(HZ_KEEP_POS, clampi(h_zoom + dir, 0, HZ_NZOOM - 1)); }

/* settings.cfg: hz = position + 4096 (bits 0..12, no negative numbers in the file) and zoom (bits 13..15) */
void horiz_load_kv(const char *key, unsigned v)
{
    if (key[0] == 'h' && key[1] == 'z' && !key[2] && (v >> 13) < HZ_NZOOM && v < (1u << 16)) { h_pos = (int)(v & 0x1FFF) - 4096; h_zoom = (int)(v >> 13); }
}
void horiz_load_done(void)
{
    int lo, hi;
    horiz_limits(&lo, &hi);
    h_pos = clampi(h_pos, lo, hi);
    h_gen++;
}

/* every tick (and before a STATUS reply): follows a change of the time base (the position stays the same in time) and hands the window to the overlay */
void horiz_apply(void)
{
    if (h_tb != cfg.tb) {
        if (h_tb >= 0 && h_pos) {
            int before = h_pos;
            unsigned long long po = sample_period_ns(h_tb), pn = sample_period_ns(cfg.tb);
            long long v = (long long)h_pos * (long long)po / (long long)(pn ? pn : 1);
            int lo, hi;
            horiz_limits(&lo, &hi);
            h_pos = clampi((int)v, lo, hi);
            if (h_pos != before) settings_save();           /* the position in samples changed with the time base */
        }
        h_tb = cfg.tb; h_gen++;
    }
    overlay_set_full(horiz_start(), span_of[h_zoom]);
}

long long horiz_pos_ns(void) { return (long long)h_pos * (long long)sample_period_ns(hist_disp_tb()); }

/* "+12.4 us", "-1.25 ms", "0 ns": three significant digits, always with a sign */
char *horiz_put_time(char *p, long long ns)
{
    if (ns == 0) { *p++ = '0'; *p++ = ' '; return put_str(p, "ns"); }
    if (ns < 0) { *p++ = '-'; ns = -ns; } else *p++ = '+';
    const char *unit = "ns";
    unsigned long long div = 1, v = (unsigned long long)ns;
    if (v >= 1000000000ULL) { unit = "s"; div = 1000000000ULL; }
    else if (v >= 1000000ULL) { unit = "ms"; div = 1000000ULL; }
    else if (v >= 1000ULL) { unit = "µs"; div = 1000ULL; }
    unsigned long long h = (v * 100 + div / 2) / div;           /* hundredths of the unit */
    if (div == 1 || h >= 10000) p = put_uint(p, (unsigned)((h + 50) / 100));
    else if (h >= 1000) p = put_fixed(p, (h + 5) / 10, 1);
    else p = put_fixed(p, h, 2);
    *p++ = ' ';
    return put_str(p, unit);
}

/* the readout for the screen and the menu: "+12.4 us" (position of the trigger point from the screen centre) */
char *horiz_put_pos(char *p) { return horiz_put_time(p, horiz_pos_ns()); }

/* the sample index of the screen centre and the visible times, for the status line of the footer */
int horiz_x_of_sample(int s, int gw)
{
    int span = span_of[h_zoom];
    return (int)((long long)(s - horiz_start()) * gw / span);
}

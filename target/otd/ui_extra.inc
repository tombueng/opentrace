/* Included by ui.c (before ui_tick): the pages of extras.c (help page, probe check popup) and the screen snapshot of SAVE TO USB.
 * Uses the drawing helpers of ui.c (panel, fill, text), so it is not a file of its own. */

/* help page: over the grid, one page per F key */
#define HELP_X (GX + 20)
#define HELP_Y (GY + 12)
#define HELP_W 600
#define HELP_H 376
static void draw_help(void)
{
    int pg = help_page();
    panel(HELP_X, HELP_Y, HELP_W, HELP_H, COL_PANEL, 246);
    fill(HELP_X, HELP_Y + 8, 3, HELP_H - 16, COL_INFO, 255);
    int e = text(F_SB, HELP_X + 14, HELP_Y + 24, "HELP", COL_TEXT, 'l');
    text(F_XS, e + 12, HELP_Y + 24, help_tab_name(pg), COL_INFO, 'l');
    text(F_XS, HELP_X + HELP_W - 14, HELP_Y + 24, fkey_panel ? "F1 .. F7 page, F0 or HELP closes" : "F0 .. F6 page, HELP closes", COL_TEXT3, 'r');
    fill(HELP_X + 12, HELP_Y + 34, HELP_W - 24, 1, COL_TEXT3, 120);
    char b[96];
    for (int i = 0; i < 18; i++) {
        int cl = help_line(pg, i, b);
        if (cl < 0) break;
        text(F_XS, HELP_X + 16, HELP_Y + 54 + i * 16, b, cl == 2 ? COL_TEXT : COL_TEXT2, 'l');
    }
    int n = help_pages(), tw = (HELP_W - 24) / n;
    for (int k = 0; k < n; k++) {
        int x = HELP_X + 12 + k * tw;
        fill(x + 2, HELP_Y + HELP_H - 30, tw - 4, 22, k == pg ? COL_INFO : COL_BG, 255);
        char t[24], *p = t;
        *p++ = 'F'; *p++ = (char)((fkey_panel ? '1' : '0') + k); *p++ = ' '; p = put_str(p, help_tab_name(k)); *p = 0;
        text(F_XS, x + tw / 2, HELP_Y + HELP_H - 14, t, k == pg ? COL_BG : COL_TEXT2, 'c');
    }
}

/* probe check popup */
#define PRB_W 340
#define PRB_H 126
#define PRB_X (GX + (GW - PRB_W) / 2)
#define PRB_Y (GY + 8)
static void draw_probe(void)
{
    panel(PRB_X, PRB_Y, PRB_W, PRB_H, COL_PANEL, 240);
    fill(PRB_X, PRB_Y + 6, 3, PRB_H - 12, COL_CH1, 255);
    text(F_XS, PRB_X + 12, PRB_Y + 15, "PROBE CHECK", COL_CH1, 'l');
    text(F_XS, PRB_X + PRB_W - 10, PRB_Y + 15, "PROBE CHECK or FN-MZERO closes", COL_TEXT3, 'r');
    text(F_XS, PRB_X + 12, PRB_Y + 34, "Probe compensation: connect the probe to", COL_TEXT2, 'l');
    text(F_XS, PRB_X + 12, PRB_Y + 48, "the 1 kHz output, adjust the trimmer until", COL_TEXT2, 'l');
    text(F_XS, PRB_X + 12, PRB_Y + 62, "the square wave has flat tops.", COL_TEXT2, 'l');
    fill(PRB_X + 10, PRB_Y + 70, PRB_W - 20, 1, COL_TEXT3, 120);
    int over, slope, swing;
    unsigned long long f;
    int st = probe_state(&over, &slope, &swing, &f);
    char b[64], v[16], *p;
    if (st == 0) {
        text(F_XS, PRB_X + 12, PRB_Y + 90, "waiting for a 1 kHz square wave on CH1 ...", COL_WAIT, 'l');
        if (f) {
            const char *u = meas_fmt_freq(v, f, 4);
            p = put_str(b, "CH1 now: "); p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u); *p = 0;
            text(F_XS, PRB_X + 12, PRB_Y + 108, b, COL_TEXT3, 'l');
        }
        return;
    }
    const char *u = meas_fmt_freq(v, f, 4);
    p = put_str(b, "CH1  "); p = put_str(p, v); p = put_str(p, " "); p = put_str(p, u); p = put_str(p, "  square"); *p = 0;
    text(F_XS, PRB_X + 12, PRB_Y + 86, b, COL_TEXT, 'l');
    if (st == 5) { text(F_XS, PRB_X + 12, PRB_Y + 106, "set the time base to 200 us/div .. 1 ms/div", COL_WAIT, 'l'); return; }
    p = put_str(b, "overshoot "); p = put_fixed(p, (unsigned long long)over, 1); p = put_str(p, " %");
    p = put_str(p, "   top ");
    *p++ = slope < 0 ? '-' : '+';
    p = put_fixed(p, (unsigned long long)(slope < 0 ? -slope : slope), 1); p = put_str(p, " %"); *p = 0;
    text(F_XS, PRB_X + 12, PRB_Y + 104, b, COL_TEXT2, 'l');
    const char *r = st == 1 ? "FLAT" : st == 2 ? "OVER" : st == 3 ? "UNDER" : "RINGING";
    unsigned col = st == 1 ? COL_RUN : COL_WAIT;
    text(F_SB, PRB_X + PRB_W - 12, PRB_Y + 102, r, col, 'r');
}

/* screen snapshot (SAVE TO USB): back buffer + the traces of the shown record, one pixel column per 5 samples, newest layer only.
 * Cursors, references and the persistence layers are not part of it. Never reads the frame buffer. ---------- */
static short snap_y0[NCH][GW], snap_y1[NCH][GW];
static unsigned char snap_on[NCH];

void ui_snapshot_begin(void)
{
    for (int c = 0; c < NCH; c++) {
        const signed char *sm = proc_samples(c);
        snap_on[c] = sm && rec.valid && (c > 1 || vert_on(c));       /* a channel that is off has no trace */
        if (!snap_on[c]) continue;
        int vs, vn, prev = 0, have = 0;
        overlay_view(&vs, &vn);                                           /* window shown on screen (horiz.c); a column covers vn / GW samples, at least one */
        for (int x = 0; x < GW; x++) {
            int a = vs + (int)((long long)x * vn / GW), b = vs + (int)((long long)(x + 1) * vn / GW);
            if (a < 0) a = 0;
            if (a > NSAMP - 1) a = NSAMP - 1;
            if (b <= a) b = a + 1;
            if (b > NSAMP) b = NSAMP;
            const signed char *p = &sm[a];
            int lo = 127, hi = -128;
            for (int k = 0; k < b - a; k++) { int v = p[k]; if (v < lo) lo = v; if (v > hi) hi = v; }
            int y0 = overlay_ymap(c, GH / 2 - hi * 2), y1 = overlay_ymap(c, GH / 2 - lo * 2) + 1;      /* display transform of overlay.c */
            if (have) { if (prev < y0) y0 = prev; if (prev > y1) y1 = prev; }
            prev = overlay_ymap(c, GH / 2 - p[b - a - 1] * 2);
            have = 1;
            if (y0 < 0) y0 = 0;
            if (y0 > GH - 1) y0 = GH - 1;
            if (y1 > GH - 1) y1 = GH - 1;
            if (y1 < y0) y1 = y0;
            snap_y0[c][x] = (short)y0; snap_y1[c][x] = (short)y1;
        }
    }
}

void ui_snapshot_row(int y, unsigned short *row)
{
    if (y < 0 || y >= H) return;
    for (int x = 0; x < W; x++) row[x] = back[y * W + x];
    int gy = y - GY;
    if (gy < 0 || gy >= GH) return;
    if (overlay_lines_active()) {                            /* line layer of overlay.c, under the traces */
        const unsigned *r0 = overlay_row(0, gy), *r1 = overlay_row(1, gy), *r2 = overlay_row(2, gy);
        for (int x = 0; x < GW; x++) {
            unsigned bit = 1u << (x & 31);
            int pl = r0 && (r0[x >> 5] & bit) ? 0 : r1 && (r1[x >> 5] & bit) ? 1 : r2 && (r2[x >> 5] & bit) ? 2 : -1;
            if (pl < 0) continue;
            int hid = 0;
            for (int o = 0; o < novl; o++) if (gy >= ovl[o].y && gy < ovl[o].y + ovl[o].h && x >= ovl[o].x && x < ovl[o].x + ovl[o].w) hid = 1;
            if (!hid) row[GX + x] = (unsigned short)(pl < 2 ? col_of[pl] : COL_TEXT2);
        }
    }
    for (int c = NCH - 1; c >= 0; c--) {                     /* M first, CH1 on top, like the sweep */
        if (!snap_on[c]) continue;
        for (int x = 0; x < GW; x++) {
            if (gy < snap_y0[c][x] || gy > snap_y1[c][x]) continue;
            int hid = 0;
            for (int o = 0; o < novl; o++) if (gy >= ovl[o].y && gy < ovl[o].y + ovl[o].h && x >= ovl[o].x && x < ovl[o].x + ovl[o].w) hid = 1;
            if (!hid) row[GX + x] = (unsigned short)col_of[c];
        }
    }
}

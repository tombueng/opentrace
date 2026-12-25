/* The link ("USB" service): framing and all commands (compatible with target/ownd.c).
 *   frame: [head 0x53 'S' | 0x43 'C'] [len lo] [len hi] [cmd] [payload ...] [sum8]
 *          len = 1 (cmd) + payload + 1 (sum); the frame is len + 3 bytes; sum8 = sum of all bytes before it
 *          (a received sum byte 0x66 is accepted as well, for compatibility with existing PC tools). Replies use cmd | 0x80.
 * Commands: see docs/manual/reference.md. The link is polled without blocking from the main loop. */
#include "otd.h"
#include "profile.h"
#include "busview.h"
#include "insight.h"
#include "integrity.h"
#include "pairing.h"

#define BUF_SIZE 65600

static unsigned char in[BUF_SIZE], out[BUF_SIZE], cmdline[4096];
static int have;
static long wfd = -1;
static unsigned wsum;
static unsigned bad_sum, recv_ms;           /* last time bytes arrived or a frame was served (stall detection of a half frame) */

#define LINK_STALL_MS 3000u        /* a half frame that does not grow for this long is dead (host gone, reconnect): dropped */
#define FILE_MAX 0x20000000L       /* 0x10 stops after 512 MiB (a device like /dev/zero never ends) */
#define SHELL_KILL_MS 6000u
#define WSLEEP_MAX_US 200000u      /* 0x60 op 1: one pause at most 200 ms, all pauses of a frame together 3 s (the watchdog bites after 30 s) */
#define WSLEEP_TOTAL_US 3000000u
#define ACQ_TIMEOUT_MAX_MS 10000u  /* 0x62: longest wait for a record */
#define ACQ_DELAY_MAX_US 2000000u
#define BENCH_MAX_US 20000000u     /* 0x63: a run ends after 20 s whatever n says */

void link_reply(unsigned head, unsigned cmd, const unsigned char *payload, int n)
{
    int len = n + 2;
    out[0] = (unsigned char)head;
    out[1] = (unsigned char)(len & 255);
    out[2] = (unsigned char)(len >> 8);
    out[3] = (unsigned char)(cmd | 0x80);
    for (int i = 0; i < n; i++) out[4 + i] = payload[i];
    unsigned char s = 0;
    for (int i = 0; i < 4 + n; i++) s = (unsigned char)(s + out[i]);
    out[4 + n] = s;
    os_link_write(out, 5 + n);
}

static void reply_c(unsigned cmd, const unsigned char *p, int n) { link_reply(0x43, cmd, p, n); }

void link_init(void) { have = 0; }

/* 0x10: payload 00 <path>; replies S 0x90 [01 data (10208 B chunks)]..., then S 0x90 [02 sum8] */
static void do_read_file(const unsigned char *payload, int n)
{
    static unsigned char path[1024], chunk[1 + 10208];
    int pl = n > 1 ? n - 1 : 0;
    unsigned char sum = 0;
    long fd = -1, total = 0;
    if (pl <= 1023) {                                   /* a longer path would be cut and name another file: refused */
        for (int i = 0; i < pl; i++) path[i] = payload[1 + i];
        path[pl] = 0;
        fd = os_open((const char *)path, OS_RDONLY_NB, 0);   /* non blocking: a FIFO without writer must not hang the device */
    }
    if (fd >= 0) {
        while (total < FILE_MAX) {
            long r = os_read(fd, chunk + 1, 10208);
            if (r <= 0) break;
            chunk[0] = 1;
            for (long i = 0; i < r; i++) sum = (unsigned char)(sum + chunk[1 + i]);
            link_reply(0x53, 0x10, chunk, (int)r + 1);
            total += r;
            otd_beat();                                 /* a long transfer is not a hang */
        }
        os_close(fd);
    }
    unsigned char end[2] = {2, sum};
    link_reply(0x53, 0x10, end, 2);
}

/* 0x11: shell command; never blocks on the child: poll, kill after 6 s, give up after 1 s more */
static void do_shell(const unsigned char *payload, int n)
{
    static unsigned char res[60000];
    if (n > 4095) n = 4095;
    for (int i = 0; i < n; i++) cmdline[i] = payload[i];
    cmdline[n] = 0;
    const char *outpath = os_shell_outpath();
    long pid = os_shell_start((const char *)cmdline, outpath);
    int timed_out = 0;
    if (pid > 0) {
        unsigned t0 = os_now_ms();
        for (;;) {
            if (os_shell_done(pid)) break;
            unsigned dt = os_now_ms() - t0;
            if (dt > SHELL_KILL_MS && !timed_out) { os_shell_kill(pid); timed_out = 1; }
            if (dt > SHELL_KILL_MS + 1000u) { os_shell_done(pid); break; }      /* last try to reap the killed child (no zombie) */
            os_sleep_us(2000);
        }
    }
    long fd = os_open(outpath, OS_RDONLY, 0), got = 0;
    if (fd >= 0) {
        for (;;) {
            long r = os_read(fd, res + got, 60000 - got);
            if (r <= 0) break;
            got += r;
        }
        os_close(fd);
    }
    if (timed_out && got < 59900) { const char *m = "\n[otd: command killed after timeout]\n"; while (*m) res[got++] = (unsigned char)*m++; }
    reply_c(0x11, res, (int)got);
}

/* 0x50: payload 00 <path> | 01 <data> | 02 <sum8>; reply C 0xD0 (empty = ok, [1] = error) */
static void do_write_file(const unsigned char *payload, int n)
{
    static unsigned char path[1024];
    unsigned sub = n > 0 ? payload[0] : 9;
    int ok = 1;
    if (sub == 0) {
        if (wfd >= 0) os_close(wfd);
        wfd = -1;
        int pl = n - 1;
        if (pl > 1023) ok = 0;                          /* a path that does not fit is refused, not cut */
        else {
            for (int i = 0; i < pl; i++) path[i] = payload[1 + i];
            path[pl] = 0;
            wfd = os_open((const char *)path, OS_WR_TRUNC, 0755);
            wsum = 0;
            ok = wfd >= 0;
        }
    } else if (sub == 1 && wfd >= 0) {
        for (int i = 1; i < n; i++) wsum += payload[i];
        if (os_write(wfd, payload + 1, n - 1) != n - 1) { os_close(wfd); wfd = -1; ok = 0; }     /* disk full: the transfer fails */
    } else if (sub == 2 && wfd >= 0) {
        os_close(wfd);
        wfd = -1;
        ok = n > 1 && payload[1] == (wsum & 255);
    } else ok = 0;
    unsigned char err = 1;
    reply_c(0x50, &err, ok ? 0 : 1);
}

/* 0x60: records of 4 bytes [op, reg, lo, hi]; op 0 write, op 1 sleep (units of 10 us). reply [0] | [1, index] | [3] no FPGA */
static void do_write_regs(const unsigned char *p, int n)
{
    unsigned char res[2] = {0, 0};
    unsigned slept = 0;                              /* sleep budget of one frame, see below */
    if (prof_locked()) { res[0] = PROFILE_LOCKED; reply_c(0x60, res, 1); return; }      /* the scope is not the one its profile describes: nothing is written */
    if (!hw_ok()) { res[0] = 3; reply_c(0x60, res, 1); return; }
    for (int i = 0; i + 4 <= n; i += 4) {
        unsigned op = p[i], reg = p[i + 1], val = (unsigned)(p[i + 2] | (p[i + 3] << 8));
        if (op == 0 && hw_reg_allowed(reg)) hw_wr(reg, val);
        else if (op == 1 && val * 10u <= WSLEEP_MAX_US && slept + val * 10u <= WSLEEP_TOTAL_US) {   /* a sleep that is too long: error record */
            os_sleep_us(val * 10u);
            slept += val * 10u;
            otd_beat();
        } else { res[0] = 1; res[1] = (unsigned char)(i / 4); reply_c(0x60, res, 2); return; }
    }
    acq_restart();                                   /* registers changed behind the UI's back */
    reply_c(0x60, res, 1);
}

/* 0x61: [first, count]; reply count 16 bit values. FIFO (0..3) and key register (0x0e) read as 0: reading consumes data. */
static void do_read_regs(const unsigned char *p, int n)
{
    static unsigned char res[256];
    unsigned first = n > 0 ? p[0] : 0, count = n > 1 ? p[1] : 0;
    if (!hw_rd_ok() || count > 100 || first + count > 0x50) { reply_c(0x61, res, 0); return; }          /* reads work while locked (read-only mapping) */
    for (unsigned i = 0; i < count; i++) {
        unsigned reg = first + i, v = 0;
        if (reg > 3 && reg != 0x0e) v = hw_rd(reg);
        res[2 * i] = (unsigned char)(v & 255);
        res[2 * i + 1] = (unsigned char)(v >> 8);
    }
    reply_c(0x61, res, (int)count * 2);
}

/* 0x62: [delay_us u32, timeout_ms u16]; reply [status 0 ok|1 timeout|3 no FPGA][status reg u16][count u16][void u16][tdc u8][cnt u32] + 2 x 4064 samples.
 * Takes a fresh record (clear, wait for the done bit, read). The record also goes to the display. */
static void do_acquire(const unsigned char *p, int n)
{
    static unsigned char res[16 + 2 * NSAMP];
    unsigned delay_us = n >= 4 ? (unsigned)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24)) : 0;
    unsigned timeout_ms = n >= 6 ? (unsigned)(p[4] | (p[5] << 8)) : 3000;
    if (prof_locked()) { res[0] = PROFILE_LOCKED; reply_c(0x62, res, 1); return; }
    if (!hw_ok()) { res[0] = 3; reply_c(0x62, res, 1); return; }
    if (timeout_ms > ACQ_TIMEOUT_MAX_MS) timeout_ms = ACQ_TIMEOUT_MAX_MS;
    if (delay_us > ACQ_DELAY_MAX_US) delay_us = ACQ_DELAY_MAX_US;
    hist_leave();                                                   /* a record taken here replaces the shown one */
    hw_clear_fifo();
    unsigned t0 = os_now_ms();
    while (!hw_done()) {
        otd_beat();
        if (os_now_ms() - t0 > timeout_ms) {
            unsigned st = hw_rd(0x0d);
            res[0] = 1; res[1] = (unsigned char)(st & 255); res[2] = (unsigned char)(st >> 8);
            acq_restart();
            reply_c(0x62, res, 3);
            return;
        }
        os_sleep_us(50);
    }
    if (delay_us) os_sleep_us(delay_us);
    hw_read_record(&rec);
    hw_clear_fifo();
    acq_restart();
    rec_new = 1;
    rec_seq++;
    res[0] = 0; res[1] = (unsigned char)(rec.status & 255); res[2] = (unsigned char)(rec.status >> 8);
    res[3] = (unsigned char)(rec.count & 255); res[4] = (unsigned char)(rec.count >> 8);
    res[5] = (unsigned char)(rec.void_groups & 255); res[6] = (unsigned char)(rec.void_groups >> 8);
    res[7] = (unsigned char)rec.tdc;
    for (int i = 0; i < 4; i++) res[8 + i] = (unsigned char)(rec.cnt >> (8 * i));
    for (int i = 0; i < NSAMP; i++) { res[12 + i] = (unsigned char)rec.ch[0][i]; res[12 + NSAMP + i] = (unsigned char)rec.ch[1][i]; }
    reply_c(0x62, res, 12 + 2 * NSAMP);
}

/* 0x63 bench: [n u16] records back to back; reply: ok u16, timeouts u16, total_us, wait_us, read_us (u32 each) */
static void do_bench(const unsigned char *p, int n)
{
    unsigned char res[16];
    static struct record tmp;
    unsigned cnt = n >= 2 ? (unsigned)(p[0] | (p[1] << 8)) : 100, ok = 0, to = 0, wait = 0, rd = 0;
    unsigned t_all = (unsigned)os_now_us();
    for (unsigned k = 0; hw_ok() && k < cnt; k++) {
        unsigned t0 = (unsigned)os_now_us();
        if (t0 - t_all > BENCH_MAX_US) break;
        otd_beat();
        hw_clear_fifo();
        int done = 0;
        while ((unsigned)os_now_us() - t0 < 1000000u) {
            if (hw_done()) { done = 1; break; }
#ifdef HOST
            os_sleep_us(20);
#endif
        }
        unsigned t1 = (unsigned)os_now_us();
        wait += t1 - t0;
        if (!done) { to++; continue; }
        hw_read_record(&tmp);
        rd += (unsigned)os_now_us() - t1;
        ok++;
    }
    unsigned tot = (unsigned)os_now_us() - t_all;
    res[0] = (unsigned char)ok; res[1] = (unsigned char)(ok >> 8); res[2] = (unsigned char)to; res[3] = (unsigned char)(to >> 8);
    for (int i = 0; i < 4; i++) { res[4 + i] = (unsigned char)(tot >> (8 * i)); res[8 + i] = (unsigned char)(wait >> (8 * i)); res[12 + i] = (unsigned char)(rd >> (8 * i)); }
    acq_restart();
    reply_c(0x63, res, 16);
}

/* 0x64 stream: [n u16][size u16] n frames of size payload bytes back to back (pure link test) */
static void do_stream(const unsigned char *p, int n)
{
    unsigned cnt = n >= 2 ? (unsigned)(p[0] | (p[1] << 8)) : 100;
    unsigned size = n >= 4 ? (unsigned)(p[2] | (p[3] << 8)) : 8128;
    if (size > 2 * NSAMP) size = 2 * NSAMP;
    for (unsigned k = 0; k < cnt; k++) { reply_c(0x64, (const unsigned char *)rec.ch, (int)size); otd_beat(); }
}

/* 0x65 blit: [offset u32][bytes...] copied into the frame buffer; reply [0] ok, [1] out of range / no frame buffer */
static void do_blit(const unsigned char *p, int n)
{
    static volatile unsigned char *fbm;
    unsigned char res[1] = {0};
    if (!fbm) fbm = (volatile unsigned char *)os_mmap_fb();
    unsigned off = n >= 4 ? (unsigned)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24)) : 0;
    if (!fbm || n < 4 || off > FB_BYTES || (unsigned)(n - 4) > FB_BYTES - off) {       /* no sum: off + n would wrap around */ res[0] = 1; reply_c(0x65, res, 1); return; }
    for (int i = 0; i < n - 4; i++) fbm[off + i] = p[4 + i];
    reply_c(0x65, res, 1);
}

/* 0x66 screenshot: [offset u32][count u16 <= 60000][flags u8, optional]; reply [0][total u32][bytes] or [code].
 *   The picture is the screen as SAVE TO USB composes it (ui_snapshot_begin / ui_snapshot_row: the back buffer of ui.c with menus, cards and overlays, plus the
 *   traces of the shown record; cursors, references and persistence layers are not in it). /dev/fb0 is NEVER read on the device (os_fb_readable() is 0 there);
 *   the host build reads its virtual frame buffer only for the old request without flags (the paint tests compare it).
 *   offset 0 freezes a new snapshot (one pass over the back buffer, the same cost as the capture of SAVE TO USB), the following requests read pieces of that frozen
 *   picture, so a picture is always consistent even though it needs several replies. flags bit 0: RLE of the RGB565 pixels (PackBits style over 16 bit pixels:
 *   control c < 128: c + 1 literal pixels follow; c >= 128: (c - 127) copies of the one pixel that follows; the stream runs over the whole picture, 800 x 480
 *   pixels, never longer than 1.01 times the raw size); `offset` and `total` then count bytes of the compressed stream. bit 1: the snapshot also on the host build.
 *   Codes: 0 ok, 1 not available (no screen), 2 offset beyond the picture, 3 no frozen snapshot of this kind (start again at offset 0; also after 20 s). */
#define SNAP_MAX_AGE_MS 20000u
static unsigned char snap_buf[FB_BYTES + 6144];
static unsigned snap_len, snap_flags, snap_t;
static int snap_valid;
static int snap_n, snap_lit_n, snap_run_n;                 /* RLE encoder state */
static unsigned short snap_lit[128], snap_run_px;

static void snap_emit_lit(void)
{
    if (!snap_lit_n) return;
    snap_buf[snap_n++] = (unsigned char)(snap_lit_n - 1);
    for (int i = 0; i < snap_lit_n; i++) { snap_buf[snap_n++] = (unsigned char)(snap_lit[i] & 255); snap_buf[snap_n++] = (unsigned char)(snap_lit[i] >> 8); }
    snap_lit_n = 0;
}

static void snap_flush_run(void)
{
    if (snap_run_n >= 2) {
        snap_emit_lit();
        snap_buf[snap_n++] = (unsigned char)(127 + snap_run_n);
        snap_buf[snap_n++] = (unsigned char)(snap_run_px & 255); snap_buf[snap_n++] = (unsigned char)(snap_run_px >> 8);
    } else if (snap_run_n == 1) {
        snap_lit[snap_lit_n++] = snap_run_px;
        if (snap_lit_n == 128) snap_emit_lit();
    }
    snap_run_n = 0;
}

static void snap_px(unsigned short px)
{
    if (snap_run_n && px == snap_run_px && snap_run_n < 128) { snap_run_n++; return; }
    snap_flush_run();
    snap_run_px = px; snap_run_n = 1;
}

static void snap_take(unsigned flags)
{
    static unsigned short row[FB_W];
    snap_n = 0; snap_lit_n = 0; snap_run_n = 0;
    ui_snapshot_begin();
    for (int y = 0; y < FB_H; y++) {
        ui_snapshot_row(y, row);
        if (flags & 1) { for (int x = 0; x < FB_W; x++) snap_px(row[x]); }
        else for (int x = 0; x < FB_W; x++) { snap_buf[snap_n++] = (unsigned char)(row[x] & 255); snap_buf[snap_n++] = (unsigned char)(row[x] >> 8); }
    }
    if (flags & 1) { snap_flush_run(); snap_emit_lit(); }
    snap_len = (unsigned)snap_n; snap_flags = flags & 1; snap_t = os_now_ms(); snap_valid = 1;
}

static void do_screenshot(const unsigned char *p, int n)
{
    static unsigned char res[5 + 60000];
    unsigned off = n >= 4 ? (unsigned)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24)) : 0;
    unsigned cnt = n >= 6 ? (unsigned)(p[4] | (p[5] << 8)) : 60000;
    unsigned flags = n >= 7 ? p[6] : 0;
    if (cnt > 60000) cnt = 60000;
    if (os_fb_readable() && !(flags & 2)) {                      /* host, old request: the virtual frame buffer itself (never on the device) */
        if (off > FB_BYTES) { res[0] = 2; reply_c(0x66, res, 1); return; }
        if (off + cnt > FB_BYTES) cnt = FB_BYTES - off;
        const volatile unsigned char *fbm = (const volatile unsigned char *)os_mmap_fb();
        res[0] = 0; res[1] = FB_BYTES & 255; res[2] = (FB_BYTES >> 8) & 255; res[3] = (FB_BYTES >> 16) & 255; res[4] = 0;
        for (unsigned i = 0; i < cnt; i++) res[5 + i] = fbm[off + i];
        reply_c(0x66, res, (int)(5 + cnt));
        return;
    }
    if (off == 0) snap_take(flags);                              /* a new picture starts: freeze it once */
    else if (!snap_valid || snap_flags != (flags & 1) || os_now_ms() - snap_t > SNAP_MAX_AGE_MS) { res[0] = 3; reply_c(0x66, res, 1); return; }
    if (off > snap_len) { res[0] = 2; reply_c(0x66, res, 1); return; }
    if (cnt > snap_len - off) cnt = snap_len - off;
    res[0] = 0; res[1] = (unsigned char)(snap_len & 255); res[2] = (unsigned char)((snap_len >> 8) & 255); res[3] = (unsigned char)((snap_len >> 16) & 255); res[4] = (unsigned char)(snap_len >> 24);
    for (unsigned i = 0; i < cnt; i++) res[5 + i] = snap_buf[off + i];
    reply_c(0x66, res, (int)(5 + cnt));
}

#ifdef HOST
void sim_key(unsigned code);
int sim_set_src(int ch, const char *spec);
unsigned sim_shadow(unsigned reg);
/* 0x68 (host simulation only): reply = the last value written to each register 0..0x4f (16 bit each) */
static void do_shadow(void)
{
    static unsigned char res[0x50 * 2];
    for (unsigned r = 0; r < 0x50; r++) { unsigned v = sim_shadow(r); res[2 * r] = (unsigned char)v; res[2 * r + 1] = (unsigned char)(v >> 8); }
    reply_c(0x68, res, sizeof res);
}
/* 0x67 (host simulation only): [key code u16] puts a key press into the simulated key register */
static void do_key(const unsigned char *p, int n)
{
    unsigned char res[1] = {0};
    if (n < 2) sim_key(1u);
    for (int i = 0; i + 1 < n; i += 2) sim_key((unsigned)(p[i] | (p[i + 1] << 8)));          /* several codes in one command: a quick turn of a knob */
    reply_c(0x67, res, 1);
}
/* 0x69 (host simulation only): [channel u8][source spec text, e.g. "sine:1000:50"] replaces the signal source at run time */
static void do_src(const unsigned char *p, int n)
{
    char spec[96];
    unsigned char res[1] = {1};
    int k = n > 1 ? n - 1 : 0;
    if (k > 95) k = 95;
    for (int i = 0; i < k; i++) spec[i] = (char)p[1 + i];
    spec[k] = 0;
    if (n >= 1 && sim_set_src(p[0], spec) == 0) res[0] = 0;
    reply_c(0x69, res, 1);
}
#endif

/* 0x70 CONFIG, 0x71 STATUS: see config.c. The change is shown in the remote ticker. */
/* the tail of 0x70 CONFIG (docs/manual/reference.md): math channel, filters, spectrum and trend settings; every field 0xFF / 0xFFFF = keep.
 *  19 math on, 20 operation (0..7), 21 scale (0 auto, 1..9 = shift -4..+4), 22 the CH2 cards show M, 23 recognition on M,
 *  24 CH1 filter type (0 off, 1 low-pass, 2 high-pass, 3 median), 25 CH1 n u16 (2..256), 27 CH2 filter type, 28 CH2 n u16,
 *  30 spectrum window (0 rectangular, 1 Hann), 31 source of the peak table (0 CH1, 1 CH2, 2 M), 32 peak table popup, 33 trend popup,
 *  34 trend channel, 35 trend measurement, 36 spectrum popup. Returns 0 ok, 1 a value is out of range (nothing changed). */
static int config_tail(const unsigned char *p, int n)
{
    unsigned char f[18];
    static const unsigned char idx[18] = {19, 20, 21, 22, 23, 24, 25, 27, 28, 30, 31, 32, 33, 34, 35, 36, 26, 29};
    for (int i = 0; i < 18; i++) f[i] = idx[i] < n ? p[idx[i]] : 0xFF;
    unsigned n1 = f[6] == 0xFF && f[16] == 0xFF ? 0xFFFFu : (unsigned)(f[6] | (f[16] << 8)), n2 = f[8] == 0xFF && f[17] == 0xFF ? 0xFFFFu : (unsigned)(f[8] | (f[17] << 8));
    if ((f[0] != 0xFF && f[0] > 1) || (f[1] != 0xFF && f[1] >= NMO) || (f[2] != 0xFF && f[2] > 9) || (f[3] != 0xFF && f[3] > 1) || (f[4] != 0xFF && f[4] > 1)) return 1;
    if ((f[5] != 0xFF && f[5] >= NFT) || (f[7] != 0xFF && f[7] >= NFT) || (n1 != 0xFFFF && (n1 < 2 || n1 > 256)) || (n2 != 0xFFFF && (n2 < 2 || n2 > 256))) return 1;
    if ((f[9] != 0xFF && f[9] > 1) || (f[10] != 0xFF && f[10] > 2) || (f[11] != 0xFF && f[11] > 1) || (f[12] != 0xFF && f[12] > 1)) return 1;
    if ((f[13] != 0xFF && f[13] > 2) || (f[14] != 0xFF && f[14] >= NMEAS) || (f[15] != 0xFF && f[15] > 1)) return 1;
    proc_set_math(f[0] == 0xFF ? -1 : f[0], f[1] == 0xFF ? -1 : f[1], f[2] == 0xFF ? -1 : f[2], f[3] == 0xFF ? -1 : f[3], f[4] == 0xFF ? -1 : f[4]);
    proc_set_filter(0, f[5] == 0xFF ? -1 : f[5], n1 == 0xFFFF ? -1 : (int)n1);
    proc_set_filter(1, f[7] == 0xFF ? -1 : f[7], n2 == 0xFFFF ? -1 : (int)n2);
    if (f[9] != 0xFF) spec_window = f[9];
    if (f[10] != 0xFF) spec_src = f[10];
    if (f[11] != 0xFF) pop_peaks = f[11];
    if (f[12] != 0xFF) pop_trend = f[12];
    trend_select(f[13] == 0xFF ? -1 : f[13], f[14] == 0xFF ? -1 : f[14]);
    if (f[15] != 0xFF) pop_spec = f[15];
    settings_save();
    return 0;
}

/* the hold-off of the CONFIG tail: offset 37, u32 in 10 ns clocks (10 .. 10^9 = 100 ns .. 10 s), 0xFFFFFFFF = keep; payloads up to 36 bytes have none */
static unsigned config_holdoff(const unsigned char *p, int n)
{
    return n >= 41 ? (unsigned)(p[37] | (p[38] << 8) | (p[39] << 16) | ((unsigned)p[40] << 24)) : CFG_KEEP32;
}

static void do_config(const unsigned char *p, int n)
{
    if (prof_locked()) { unsigned char lk = PROFILE_LOCKED; reply_c(0x70, &lk, 1); return; }     /* the setup is the FPGA's: not changed from outside while the unit does not match its profile */
    unsigned ho = config_holdoff(p, n);
    int bad_ho = ho != CFG_KEEP32 && (ho < HOLDOFF_MIN || ho > HOLDOFF_MAX);
    int tail = !bad_ho && n > 19 ? config_tail(p, n) : 0;
    unsigned char r = bad_ho ? 1 : (unsigned char)cfg_apply_payload(p, n > 19 ? 19 : n);   /* a hold-off out of range: nothing changes */
    if (!r && ho != CFG_KEEP32) r = (unsigned char)cfg_set_holdoff(ho);
    if (tail && !r) r = 1;
    char t[48], *q = put_str(t, "CONFIG");
    if (n >= 8) {
        if (p[0] != CFG_KEEP8) { q = put_str(q, " tb="); q = put_uint(q, p[0]); }
        if (p[1] != CFG_KEEP8) q = put_str(q, p[1] ? " fall" : " rise");
        int lv = (short)(p[2] | (p[3] << 8));
        if (lv != CFG_KEEP16) { q = put_str(q, " lv="); if (lv < 0) { *q++ = '-'; lv = -lv; } q = put_uint(q, (unsigned)lv); }
        if (p[6] != CFG_KEEP8) q = put_str(q, p[6] ? " auto" : " normal");
        if (p[7] != CFG_KEEP8) q = put_str(q, p[7] == 0 ? " run" : p[7] == 1 ? " stop" : " single");
    }
    if (r) q = put_str(q, " ERR");
    *q = 0;
    remote_log(t);
    reply_c(0x70, &r, 1);
}

/* 0x72 UI_KEY [key u16]: the same key logic as the front panel (menu.c, ui_key), key = index in hantek.KEYS.
 * Reply C 0xF2 [0] ok, [1] unknown key. */
static void do_ui_key(const unsigned char *p, int n)
{
    unsigned char r = (unsigned char)ui_key(n >= 2 ? (int)(p[0] | (p[1] << 8)) : -1, 1);
    reply_c(0x72, &r, 1);
}

/* 0x73 CARD: [ttl_s u8][accent u8: 0 info 1 green 2 amber 3 red][title\0][line1\0][line2\0]; ttl 0 removes the card */
static void do_card(const unsigned char *p, int n)
{
    char s[3][80];
    int k = 0, o = 0;
    for (int i = 0; i < 3; i++) s[i][0] = 0;
    for (int i = 2; i < n && k < 3; i++) {
        if (p[i] == 0) { s[k][o] = 0; k++; o = 0; continue; }
        if (o < 79) s[k][o++] = (char)p[i];
    }
    if (k < 3 && o) s[k][o] = 0;
    unsigned char r = 0;
    if (n < 2) r = 1; else ui_set_card(s[0], s[1], s[2], p[1], p[0]);
    reply_c(0x73, &r, 1);
}

/* 0x74 DETECT: [op u8] 0 start (also an empty payload), 1 status, 2 cancel, 3 passive hint on, 4 passive hint off.
 * Reply C 0xF4: [result u8][state u8][step u8][steps u8][tb u8][conf u8][kind u8][valid u8][title\0][hint title\0]
 *   result 0 ok, 1 busy, 2 no FPGA, 3 bad op; state 0 idle, 1 running, 2 found, 3 nothing recognisable, 4 cancelled.
 * The answer to the start comes at once, the result later as a card (and in the status). */
static void do_detect(const unsigned char *p, int n)
{
    static unsigned char res[8 + 56 + 56];
    int op = n >= 1 ? p[0] : 0, r = 0;
    if (op == 0) { char t[24], *q = put_str(t, "DETECT start"); *q = 0; remote_log(t); r = autodet_start(); }
    else if (op == 2) { remote_log("DETECT cancel"); autodet_cancel(); }
    else if (op == 3) detect_hint_on = 1;
    else if (op == 4) detect_hint_on = 0;
    else if (op != 1) r = 3;
    int k = 0;
    res[k++] = (unsigned char)r; res[k++] = (unsigned char)autodet_state(); res[k++] = (unsigned char)(autodet_state() == 1 ? autodet_step() : 0);
    res[k++] = (unsigned char)autodet_steps(); res[k++] = (unsigned char)autodet_tb(); res[k++] = (unsigned char)autodet_conf();
    res[k++] = (unsigned char)autodet_kind(); res[k++] = (unsigned char)autodet_valid();
    for (const char *t = autodet_title(); *t && k < 8 + 52; t++) res[k++] = (unsigned char)*t;
    res[k++] = 0;
    for (const char *t = autodet_hint_title(); *t && k < (int)sizeof res - 1; t++) res[k++] = (unsigned char)*t;
    res[k++] = 0;
    reply_c(0x74, res, k);
}

/* 0x75 HISTORY, reply C 0xF5, little endian. Positions are 1-based from the oldest record (1 .. count); result 0 ok, 1 bad index / parameter,
 * 2 history empty, 3 bad operation or short payload, 4 no match.
 *  op 0 info:      reply [0][count u16][capacity u16][newest rec_seq u32][stored since start u32][shown position u16 (0 live)]
 *                  [flags u8: bit0 storing on, bit1 history shown, bit2 stride > 1, bit3 search running, bit4 search done][stride u8]
 *                  [search state u8][search type u8][hits u16][skipped by stride u32][copy time us u32]            (29 bytes)
 *  op 1 goto:      [1][pos u16] (0 = live record again, 0xFFFF = newest) -> [result][shown position u16][count u16]; stops the acquisition
 *  op 2 header:    [2][pos u16] -> [0][pos u16][idx u32][rec_seq u32][t_ms u32][age_ms u32][status u16][count u16][void u16][tdc u8][cnt u32]
 *                  [tb u8][slope u8][level i16][sens u16][autotrig u8][trig_type u8][pulse_neg u8][pulse_when u8][pulse_time_ns u32]
 *                  [period_ns u32][read_us u32][blind_us u32][hit u8][score u32]                                    (61 bytes)
 *  op 3 samples:   [3][pos u16][channel u8 0/1][offset u16][n u16] -> [0][pos u16][channel u8][offset u16][n u16][n int8]   (offset + n <= 4064)
 *  op 4 search:    [4][sub u8]  sub 0 start [type u8][channel u8][threshold u32][flags u8: bit0 also test the shown record] -> [result][state u8][cur_hit u8][cur_score u32]
 *                  sub 1 step [n u16 records now, 0 = none] -> [0][state u8][done u16][total u16][hits u16][best pos u16][best score u32]
 *                  sub 2 list [first u16][max u16 <= 200] -> [0][hits u16][first u16][n u16][pos u16 x n]
 *                  sub 3 jump [dir u8: 0 next, 1 previous] -> [0 or 4][pos u16] (shows the hit, stops the acquisition)
 *                  sub 4 cancel (forget the hits) -> [0]
 *  op 5 store:     [5][mode u8: 0 off, 1 on, 2 clear the history] -> [0][count u16]
 *  op 6 live:      software trigger [6][mode u8: 0 off, 1 stop on match, 2 count][type u8][channel u8][threshold u32][min_n u8, optional: test at least
 *                  every n-th record, 0..64] -> [result][mode][state: 0 off, 1 watching, 2 matched][n: every n-th record is tested]; counters and hit list restart
 *  op 7 live data: [7][sub u8] sub 0 info -> [0][mode][state][type][channel][n][min_n][hits listed u8][list capacity u8][threshold u32][checked u32][hits u32]
 *                  [skipped u32][elapsed_ms u32][rate x100 u32][last score u32][test cost us u32]; sub 1 header [k u16, 1 = oldest] -> [0][k u16] + the header of op 2
 *                  (without position, age 0); sub 2 samples [k u16][channel u8][offset u16][n u16] -> as op 3; sub 3 clear counters and list
 *  op 8 pins:      [8][sub u8] sub 0 info -> [0][pins u8][quota u8][pinned records already out of the ring u8][auto flags u8][filter u8][evicted u32][pin bits of the shown record u8]
 *                  sub 1 pin [pos u16; 0 = shown (newest while live), 0xFFFF = newest] / sub 2 unpin (4 = was not pinned) -> [result][pins u8][shown u16][count u16]
 *                  sub 3 unpin all -> as sub 1; sub 4 auto pin [flags u8, optional: bit0 software trigger hit, bit1 mask fail; default 3] -> [result][flags]
 *                  sub 5 filter [mode u8, optional: 0 all, 1 pinned, 2 hits, 3 fails] -> [result][mode]; sub 6 navigate [dir u8: 0 next, 1 previous] -> [0, 4 or 2][pos u16]
 *                  (through the filter, shows the record, stops the acquisition); sub 7 list [first u16][max u16 <= 32] -> [0][pins u16][first u16][n u16][pos u16 x n];
 *                  sub 8 state [pos u16] -> [0][pos u16][pin bits: 1 trigger hit, 2 mask fail, 4 by hand; 0 = not pinned][1 = already out of the ring]
 * Search state: 0 idle, 1 running, 2 done. The device advances a running search by itself; "step" only speeds it up. */
static void do_history(const unsigned char *p, int n)
{
    static unsigned char res[16 + 2 * NSAMP + 8];
    int k = 0, op = n >= 1 ? p[0] : 255;
#define W16(v) do { unsigned v_ = (unsigned)(v); res[k++] = (unsigned char)v_; res[k++] = (unsigned char)(v_ >> 8); } while (0)
#define W32(v) do { unsigned w_ = (unsigned)(v); W16(w_ & 0xFFFF); W16(w_ >> 16); } while (0)
#define WHDR(m, age, hit, score) do { \
        W32((m)->idx); W32((m)->rec_seq); W32((m)->t_ms); W32(age); \
        W16((m)->status); W16((m)->count); W16((m)->void_groups); res[k++] = (unsigned char)(m)->tdc; W32((m)->cnt); \
        res[k++] = (m)->tb; res[k++] = (m)->slope; W16((unsigned short)(m)->level); W16((m)->sens); \
        res[k++] = (m)->autotrig; res[k++] = (m)->trig_type; res[k++] = (m)->pulse_neg; res[k++] = (m)->pulse_when; W32((m)->pulse_time_ns); \
        W32((m)->period_ns); W32((m)->read_us); W32((m)->blind_us); res[k++] = (unsigned char)(hit); W32(score); } while (0)
    unsigned arg = n >= 3 ? (unsigned)(p[1] | (p[2] << 8)) : 0;
    if (op == 0) {
        int st = hist_search_state();
        res[k++] = 0; W16(hist_count()); W16(HIST_N); W32(hist_newest_seq()); W32(hist_stored_total()); W16(hist_view());
        res[k++] = (unsigned char)((hist_store_on() ? 1 : 0) | (hist_view() ? 2 : 0) | (hist_stride() > 1 ? 4 : 0) | (st == 1 ? 8 : 0) | (st == 2 ? 16 : 0));
        res[k++] = (unsigned char)hist_stride(); res[k++] = (unsigned char)st; res[k++] = (unsigned char)hist_search_type();
        W16(hist_hits()); W32(hist_skipped()); W32(hist_copy_us());
    } else if (op == 1 && n >= 3) {
        int r = hist_goto((int)arg);
        res[k++] = (unsigned char)r; W16(hist_view()); W16(hist_count());
    } else if (op == 2 && n >= 3) {
        const struct hmeta *m = hist_meta((int)arg);
        unsigned score = 0;
        if (!m) { res[k++] = hist_count() ? 1 : 2; }
        else {
            int hit = hist_hit((int)arg, &score);
            res[k++] = 0; W16(arg);
            WHDR(m, hist_age_ms((int)arg), hit, score);
        }
    } else if (op == 3 && n >= 8) {
        unsigned ch = p[3], off = (unsigned)(p[4] | (p[5] << 8)), cnt = (unsigned)(p[6] | (p[7] << 8));
        arg = (unsigned)(p[1] | (p[2] << 8));
        const signed char *s = hist_samples((int)arg, (int)ch);
        if (!s) res[k++] = hist_count() ? 1 : 2;
        else if (off > (unsigned)NSAMP || cnt > (unsigned)NSAMP - off) res[k++] = 1;
        else {
            res[k++] = 0; W16(arg); res[k++] = (unsigned char)ch; W16(off); W16(cnt);
            for (unsigned i = 0; i < cnt; i++) res[k++] = (unsigned char)s[off + i];
        }
    } else if (op == 4 && n >= 2) {
        unsigned sub = p[1];
        if (sub == 0 && n >= 9) {
            int hit = 0;
            unsigned sc = 0, thr = (unsigned)(p[4] | (p[5] << 8) | (p[6] << 16) | ((unsigned)p[7] << 24));
            int r = hist_search_start(p[2], p[3], thr, n >= 9 && (p[8] & 1), &hit, &sc);
            res[k++] = (unsigned char)r; res[k++] = (unsigned char)hist_search_state(); res[k++] = (unsigned char)hit; W32(sc);
            if (!r) remote_log("HISTORY search");
        } else if (sub == 1) {
            unsigned nn = n >= 4 ? (unsigned)(p[2] | (p[3] << 8)) : 0, done, total, bs = 0;
            int bp = 0;
            if (nn > HIST_N) nn = HIST_N;
            if (nn) hist_search_step(nn, 200000u);
            hist_search_progress(&done, &total);
            hist_best(&bp, &bs);
            res[k++] = 0; res[k++] = (unsigned char)hist_search_state(); W16(done); W16(total); W16(hist_hits()); W16(bp); W32(bs);
        } else if (sub == 2 && n >= 6) {
            static unsigned short list[200];
            unsigned first = (unsigned)(p[2] | (p[3] << 8)), mx = (unsigned)(p[4] | (p[5] << 8));
            if (mx > 200) mx = 200;
            int got = hist_search_list((int)first, (int)mx, list);
            res[k++] = 0; W16(hist_hits()); W16(first); W16(got);
            for (int i = 0; i < got; i++) W16(list[i]);
        } else if (sub == 3 && n >= 3) {
            int pos = hist_search_jump(p[2] ? 1 : 0);
            res[k++] = pos ? 0 : 4; W16(pos);
        } else if (sub == 4) {
            hist_search_cancel();
            res[k++] = 0;
        } else res[k++] = 3;
    } else if (op == 5 && n >= 2) {
        if (p[1] == 2) hist_clear();
        else if (p[1] <= 1) hist_store_enable(p[1]);
        res[k++] = p[1] <= 2 ? 0 : 1; W16(hist_count());
    } else if (op == 6 && n >= 2) {
        /* live mode set */
        int r = 1;
        if (p[1] == 0) r = hist_live_set(0, 0, 0, 0, 0);
        else if (n >= 8) r = hist_live_set(p[1], p[2], p[3], (unsigned)(p[4] | (p[5] << 8) | (p[6] << 16) | ((unsigned)p[7] << 24)), n >= 9 ? p[8] : 0);
        struct live_info lv;
        hist_live_info(&lv);
        res[k++] = (unsigned char)r; res[k++] = (unsigned char)lv.mode; res[k++] = (unsigned char)lv.state; res[k++] = (unsigned char)lv.nth;
        if (!r && p[1]) remote_log("HISTORY live");
    } else if (op == 7 && n >= 2) {
        /* live info and hit list */
        struct live_info lv;
        hist_live_info(&lv);
        if (p[1] == 0) {
            res[k++] = 0; res[k++] = (unsigned char)lv.mode; res[k++] = (unsigned char)lv.state; res[k++] = (unsigned char)lv.type; res[k++] = (unsigned char)lv.chan;
            res[k++] = (unsigned char)lv.nth; res[k++] = (unsigned char)lv.min_n; res[k++] = (unsigned char)lv.nlist; res[k++] = 32;
            W32(lv.thr); W32(lv.checked); W32(lv.hits); W32(lv.skipped); W32(lv.elapsed_ms); W32(lv.rate_x100); W32(lv.last_score); W32(lv.cost_us);
        } else if (p[1] == 1 && n >= 4) {
            unsigned score = 0, kk = (unsigned)(p[2] | (p[3] << 8));
            const struct hmeta *m = hist_live_meta((int)kk, &score);
            arg = kk;
            if (!m) res[k++] = lv.nlist ? 1 : 2;
            else { res[k++] = 0; W16(kk); WHDR(m, 0, 1, score); }
        } else if (p[1] == 2 && n >= 9) {
            unsigned kk = (unsigned)(p[2] | (p[3] << 8)), ch = p[4], off = (unsigned)(p[5] | (p[6] << 8)), cnt = (unsigned)(p[7] | (p[8] << 8));
            const signed char *s = hist_live_samples((int)kk, (int)ch);
            if (!s) res[k++] = lv.nlist ? 1 : 2;
            else if (off > (unsigned)NSAMP || cnt > (unsigned)NSAMP - off) res[k++] = 1;
            else {
                res[k++] = 0; W16(kk); res[k++] = (unsigned char)ch; W16(off); W16(cnt);
                for (unsigned i = 0; i < cnt; i++) res[k++] = (unsigned char)s[off + i];
            }
        } else if (p[1] == 3) {
            hist_live_clear();
            res[k++] = 0;
        } else res[k++] = 3;
    } else if (op == 8 && n >= 2) {
        /* pins and filter */
        unsigned sub = p[1];
        int pos = n >= 4 ? (int)(p[2] | (p[3] << 8)) : -1;
        if (sub == 0) {
            res[k++] = 0; res[k++] = (unsigned char)hist_pin_count(); res[k++] = PIN_N; res[k++] = (unsigned char)hist_pool_count();
            res[k++] = (unsigned char)hist_auto_pin(); res[k++] = (unsigned char)hist_filter(); W32(hist_pin_evicted());
            res[k++] = (unsigned char)hist_pin_state(hist_view());
        } else if ((sub == 1 || sub == 2) && n >= 4) {
            int r = sub == 1 ? hist_pin(pos) : hist_unpin(pos);
            res[k++] = (unsigned char)r; res[k++] = (unsigned char)hist_pin_count(); W16(hist_view()); W16(hist_count());
        } else if (sub == 3) {
            hist_unpin_all();
            res[k++] = 0; res[k++] = 0; W16(hist_view()); W16(hist_count());
        } else if (sub == 4) {
            if (n >= 3) hist_set_auto_pin(p[2]);
            res[k++] = (unsigned char)(n >= 3 && p[2] > 3 ? 1 : 0); res[k++] = (unsigned char)hist_auto_pin();
        } else if (sub == 5) {
            int r = n >= 3 ? hist_set_filter(p[2]) : 0;
            res[k++] = (unsigned char)r; res[k++] = (unsigned char)hist_filter();
        } else if (sub == 6 && n >= 3) {
            int q = hist_nav(p[2] ? 1 : 0);
            res[k++] = q ? 0 : hist_count() ? 4 : 2; W16(q);
        } else if (sub == 7 && n >= 6) {
            static unsigned short list[PIN_N];
            unsigned first = (unsigned)(p[2] | (p[3] << 8)), mx = (unsigned)(p[4] | (p[5] << 8));
            if (mx > PIN_N) mx = PIN_N;
            int got = hist_pin_list((int)first, (int)mx, list);
            res[k++] = 0; W16(hist_pin_count()); W16(first); W16(got);
            for (int i = 0; i < got; i++) W16(list[i]);
        } else if (sub == 8 && n >= 4) {
            int st = hist_pin_state(pos);
            if (pos < 1 || pos > hist_count()) res[k++] = hist_count() ? 1 : 2;
            else { res[k++] = 0; W16(pos); res[k++] = (unsigned char)st; res[k++] = (unsigned char)(pos <= hist_pool_count()); }
        } else res[k++] = 3;
    } else res[k++] = 3;
#undef WHDR
#undef W16
#undef W32
    reply_c(0x75, res, k);
}

/* 0x76 LOG, reply C 0xF6, little endian: the measurement log (measure.c): a row of the stable values per interval in RAM, appended to
 * /own/log/measure.csv every flush interval, rotated at 1 MB to measure.1.csv. Result first: 0 ok, 1 bad parameter, 3 bad operation, 5 read error.
 *  op 0 info, 1 start, 2 stop, 3 clear (the last three answer like info after the action):
 *      reply [0][running u8][interval_ms u32][flush_ms u32][max_bytes u32][size u32 (file + rows not yet written)][old_size u32]
 *            [rows u32 (taken since start / clear)][file writes u32][rotations u32][rows dropped u32][pending bytes u16][device clock ms u32]
 *  op 4 read:  payload [4][which u8: 0 current file with the pending rows, 1 rotated file][offset u32][length u16, at most 2000]
 *      reply [0][total size u32][offset u32][data ...]  (fewer bytes than asked at the end; 0 bytes when offset >= total) */
static void do_log(const unsigned char *p, int n)
{
    static unsigned char res[2048];
    int op = n >= 1 ? p[0] : 0xFF, k = 0;
    res[k++] = 0;
#define W32(v) do { unsigned vv_ = (v); res[k++] = (unsigned char)vv_; res[k++] = (unsigned char)(vv_ >> 8); res[k++] = (unsigned char)(vv_ >> 16); res[k++] = (unsigned char)(vv_ >> 24); } while (0)
    if (op <= 3) {
        if (op == 1) { remote_log("LOG start"); log_start(); }
        else if (op == 2) { remote_log("LOG stop"); log_stop(); }
        else if (op == 3) { remote_log("LOG clear"); log_clear(); }
        struct log_info li;
        log_info_get(&li);
        res[k++] = (unsigned char)li.running;
        W32(li.interval_ms); W32(li.flush_ms); W32(li.max_bytes); W32(li.size); W32(li.old_size);
        W32(li.rows); W32(li.flushes); W32(li.rotations); W32(li.dropped);
        res[k++] = (unsigned char)li.pending; res[k++] = (unsigned char)(li.pending >> 8);
        W32(li.now_ms);
    } else if (op == 4) {
        unsigned off = n >= 8 ? (unsigned)(p[2] | (p[3] << 8) | (p[4] << 16) | ((unsigned)p[5] << 24)) : 0, len = n >= 8 ? (unsigned)(p[6] | (p[7] << 8)) : 0;
        if (n < 8 || p[1] > 1 || len > 2000) res[0] = 1;
        else {
            unsigned total = 0;
            long r = log_read(p[1], off, res + 9, (long)len, &total);
            if (r < 0) res[0] = 5;
            else { W32(total); W32(off); k += (int)r; }
        }
    } else res[0] = 3;
#undef W32
    reply_c(0x76, res, res[0] ? 1 : k);
}

/* 0x77 CURSOR, reply C 0xF7, little endian: cursors and the table of measurements. Result first: 0 ok, 1 bad parameter or short payload, 3 bad operation.
 *  op 0 get, op 1 set [1][on u8][selected u8][T1 i16][T2 i16][V1 i16][V2 i16] (0xFF / 0x7FFF = keep; T in samples from the trigger point
 *      -1600..1599, V in counts -99..99; nothing changes unless everything is in range). Both reply:
 *      [0][on][selected][step][T1 i16][T2 i16][V1 i16][V2 i16][dt_ns u64][1/dt in mHz u64][dV mV u32][V1 mV i32][V2 mV i32][sample period ns u32]
 *      [T1 ns i64][T2 ns i64]   (60 bytes; dt = |T2 - T1| x period, dV = |V1 - V2| x scale of CH1 (vert.c; 40 mV per count at the default 100 mV/div, probe 10x),
 *      the time of the displayed record; dV, V1, V2 in mV rounded to the nearest, V1 and V2 relative to the zero-volt line of CH1), then (appended)
 *      [dV uV i64][V1 uV i64][V2 uV i64][uV per count of CH1 u32]  (96 bytes)
 *  op 2 measurements: reply [0][sample period ns u32][card measurement u8 x6 (CH1 slots 1..3, CH2 slots 1..3)] then for CH1 and CH2, M_FREQ .. M_MAX
 *      (14 each): [flags u8: bit0 usable, bit1 "+-" shown, bit2 unresolved (edge shorter than 3 sample periods), bit3 shown on a card][n u8 window]
 *      [value i64][spread u32]. Units: FREQ mHz (spread: ppm), PK-PK / MEAN / RMS / MIN / MAX mV (value and spread rounded to the nearest mV: the exact
 *      values are appended below), SHAPE 0 signal 1 sine 2 square (spread: % of the
 *      window), PERIOD / PULSE + / PULSE - / RISE / FALL ps (spread of PERIOD, PULSE, RISE, FALL in ps), DUTY / OVERSHOOT permille  (403 bytes), then (appended)
 *      [uV per count CH1 u32][uV per count CH2 u32] and for CH1, then CH2, the stable value in uV (i64) of PK-PK, MEAN, RMS, MIN, MAX (80 bytes, 491 in all)
 *  op 3 card [3][channel 0..2 (2 = M)][slot 0..2][measurement 0..13]: reply [0]
 *  op 5 horizontal position get, op 6 set [6][position i16 (0x7FFF keep)][zoom u8 (0xFF keep)], op 7 position 0 (the knob press): a display setting only, nothing is
 *      written to the FPGA. Position = samples the trigger point sits right of the screen centre (positive: the waveform moves right), limits -442 .. +422 at x1.
 *      Zoom 0 .. 5 = x1, x2, x4, x8, x16, x32 (window 3200 / zoom samples). A value out of range changes nothing: result 1. All three reply
 *      [0][position i16][zoom u8][window samples u16][first visible sample u16][position min i16][position max i16][sample period ns u32][position ns i64][hold-off u32 clocks]  (28 bytes)
 *  op 4 the table of M: reply [0][sample period ns u32][math on u8][shift i8] then M_FREQ .. M_MAX (14 x 14 bytes) like op 2 (zero while M is off)  (205 bytes),
 *      then (appended) [uV per count u32 (the scale of CH1)] and the uV values of PK-PK, MEAN, RMS, MIN, MAX (i64 each, 44 bytes, 249 in all) */
static void do_cursor(const unsigned char *p, int n)
{
    static unsigned char res[640];
    int op = n >= 1 ? p[0] : 0xFF, k = 0;
    res[k++] = 0;
#define W16(v) do { unsigned vv_ = (unsigned)(v); res[k++] = (unsigned char)vv_; res[k++] = (unsigned char)(vv_ >> 8); } while (0)
#define W32(v) do { unsigned vv_ = (unsigned)(v); res[k++] = (unsigned char)vv_; res[k++] = (unsigned char)(vv_ >> 8); res[k++] = (unsigned char)(vv_ >> 16); res[k++] = (unsigned char)(vv_ >> 24); } while (0)
#define W64(v) do { unsigned long long v64_ = (unsigned long long)(v); W32((unsigned)v64_); W32((unsigned)(v64_ >> 32)); } while (0)
    if (op == 0 || op == 1) {
        if (op == 1) {
            if (n < 11) res[0] = 1;
            else {
                int on = p[1] == 0xFF ? -1 : p[1], sel = p[2] == 0xFF ? -1 : p[2];
                res[0] = (unsigned char)cursor_set(on, sel, (short)(p[3] | (p[4] << 8)), (short)(p[5] | (p[6] << 8)), (short)(p[7] | (p[8] << 8)), (short)(p[9] | (p[10] << 8)));
                if (!res[0]) remote_log("CURSOR set");
            }
        }
        if (res[0]) k = 1;
        else {
            struct cur_vals cv;
            unsigned per = sample_period_ns(hist_disp_tb());
            cursor_values(&cv, per);
            res[k++] = (unsigned char)cursor_on(); res[k++] = (unsigned char)cursor_sel(); res[k++] = (unsigned char)cursor_step();
            W16(cursor_t(0)); W16(cursor_t(1)); W16(cursor_v(0)); W16(cursor_v(1));
            W64(cv.dt_ns); W64(cv.f_mhz); W32(cv.dv_mv); W32(cv.v0_mv); W32(cv.v1_mv); W32(per); W64(cv.t0_ns); W64(cv.t1_ns);
            W64(cv.dv_uv); W64(cv.v0_uv); W64(cv.v1_uv); W32(vert_uv(0));
        }
    } else if (op == 2) {
        W32(sample_period_ns(hist_disp_tb()));
        for (int i = 0; i < 6; i++) res[k++] = meas_sel[i / 3][i % 3];
        long long uvv[2][5];                                         /* exact uV of PK-PK, MEAN, RMS, MIN, MAX (appended after the table) */
        for (int c = 0; c < 2; c++) {
            const struct mres *r = meas_get(c);
            for (int m = 0; m < NMEAS; m++) {
                unsigned flags = 0, nn = (unsigned)r->n;
                long long v = 0;
                unsigned sd = 0;
                if (m == M_FREQ) { flags = (r->f_ok ? 1u : 0) | (r->f_unst ? 2u : 0); v = (long long)r->f_mhz; sd = r->f_ppm; }
                else if (m == M_PKPK) { flags = 1u | (r->pp_unst ? 2u : 0); v = r->pp_uv; sd = r->pp_sd_uv; }
                else if (m == M_SHAPE) { flags = r->n ? 1u : 0; v = r->shape; sd = (unsigned)r->shape_pct; }
                else {
                    const struct xres *x = xmeas_get(c, m);
                    flags = (x->ok ? 1u : 0) | (x->unst ? 2u : 0) | (x->unres ? 4u : 0); v = x->v; sd = x->sd; nn = (unsigned)x->n;
                }
                for (int s = 0; s < 3; s++) if (meas_sel[c][s] == m) flags |= 8u;
                if (meas_is_volt(m)) { uvv[c][m == M_PKPK ? 0 : m == M_MEAN ? 1 : m == M_RMS ? 2 : m == M_MIN ? 3 : 4] = v; v = uv_to_mv(v); sd = (unsigned)uv_to_mv(sd); }
                res[k++] = (unsigned char)flags; res[k++] = (unsigned char)(nn > 255 ? 255 : nn);
                W64(v); W32(sd);
            }
        }
        W32(vert_uv(0)); W32(vert_uv(1));
        for (int c = 0; c < 2; c++) for (int i = 0; i < 5; i++) W64(uvv[c][i]);
    } else if (op == 3) {
        if (n < 4 || meas_sel_set(p[1], p[2], p[3])) res[0] = 1;
    } else if (op == 4) {                                            /* the table of M: [0][sample period u32][math on u8][shift i8] then NMEAS x 14 bytes like op 2 */
        W32(sample_period_ns(hist_disp_tb()));
        res[k++] = (unsigned char)math_on; res[k++] = (unsigned char)(signed char)proc_math_shift();
        long long uvm[5] = {0, 0, 0, 0, 0};
        for (int m = 0; m < NMEAS; m++) {
            long long v = 0;
            unsigned flags = 0, sd = 0, nn = 0;
            if (math_on) meas_value_uv(2, m, &v, &flags, &sd, &nn);
            for (int s = 0; s < 3; s++) if (meas_sel[2][s] == m) flags |= 8u;
            if (meas_is_volt(m)) { uvm[m == M_PKPK ? 0 : m == M_MEAN ? 1 : m == M_RMS ? 2 : m == M_MIN ? 3 : 4] = v; v = uv_to_mv(v); sd = (unsigned)uv_to_mv(sd); }
            res[k++] = (unsigned char)flags; res[k++] = (unsigned char)(nn > 255 ? 255 : nn);
            W64(v); W32(sd);
        }
        W32(vert_uv(0));
        for (int i = 0; i < 5; i++) W64(uvm[i]);
    } else if (op == 5 || op == 6 || op == 7) {
        if (op == 6) {
            if (n < 4) res[0] = 1;
            else {
                int pos = (short)(p[1] | (p[2] << 8));
                res[0] = (unsigned char)horiz_set(pos, p[3]);
                if (!res[0]) remote_log("HORIZ set");
            }
        } else if (op == 7) { horiz_reset(); remote_log("HORIZ reset"); }
        if (res[0]) k = 1;
        else {
            int lo, hi;
            horiz_apply();
            horiz_limits(&lo, &hi);
            W16(horiz_pos()); res[k++] = (unsigned char)horiz_zoom(); W16(horiz_span()); W16(horiz_start()); W16(lo); W16(hi);
            W32(sample_period_ns(hist_disp_tb())); W64(horiz_pos_ns()); W32(cfg.holdoff);
        }
    } else res[0] = 3;
#undef W16
#undef W32
#undef W64
    reply_c(0x77, res, res[0] ? 1 : k);
}

/* 0x78 REF, reply C 0xF8, little endian: reference curves R1..R4 (ref.c). Slots are 0-based on the link (R1 = 0). Result first: 0 ok, 1 bad parameter
 * or short payload, 2 slot empty / no record, 3 bad operation, 5 file not written (the curve is stored in RAM).
 *  op 0 info:  reply [0][slots u8 = 4][time base of the shown record u8] then per slot (15 bytes): [flags u8: bit0 stored, bit1 shown, bit2 time base equals the shown
 *              record's, bit3 saved in /own/ref, bit4 transfer open][tb u8][slope u8][level i16][sens u16][period_ns u32][t_ms u32]
 *  op 1 store: [1][slot][source u16, optional: 0xFFFF the shown record (default), 0 the live record, 1.. history position] -> [result][saved u8]
 *  op 2 show, op 3 hide, op 4 clear: [op][slot] -> [result]
 *  op 5 read:  [5][slot][channel 0/1][offset u16][n u16] -> [0][slot][channel][offset u16][n u16][n int8]   (offset + n <= 4064)
 *  op 6 write: [6][slot][flags u8: bit0 begin (empties the slot, takes tb), bit1 commit (usable, shown, file written)][tb u8][channel][offset u16][n u16][n int8]
 *              -> [result]; chunks need an open transfer (begin); the time base index is 9..31 */
static void do_ref(const unsigned char *p, int n)
{
    static unsigned char res[16 + NSAMP];
    int op = n >= 1 ? p[0] : 255, k = 0, slot = n >= 2 ? p[1] : -1;
#define W16(v) do { unsigned v_ = (unsigned)(v); res[k++] = (unsigned char)v_; res[k++] = (unsigned char)(v_ >> 8); } while (0)
#define W32(v) do { unsigned w_ = (unsigned)(v); W16(w_ & 0xFFFF); W16(w_ >> 16); } while (0)
    if (op == 0) {
        res[k++] = 0; res[k++] = REF_N; res[k++] = (unsigned char)hist_disp_tb();
        for (int i = 0; i < REF_N; i++) {
            const struct ref_info *r = ref_get(i);
            res[k++] = (unsigned char)((r->used ? 1 : 0) | (r->shown ? 2 : 0) | (ref_matches(i, hist_disp_tb()) ? 4 : 0) | (r->saved ? 8 : 0));
            res[k++] = (unsigned char)r->tb; res[k++] = (unsigned char)r->slope; W16(r->level & 0xFFFF); W16(r->sens); W32(r->period_ns); W32(r->t_ms);
        }
    } else if (op == 1 && n >= 2) {
        int r = ref_store(slot, n >= 4 ? (int)(p[2] | (p[3] << 8)) : 0xFFFF);
        res[k++] = (unsigned char)r; res[k++] = (unsigned char)(r == 0);
        if (!r) remote_log("REF store");
    } else if ((op == 2 || op == 3) && n >= 2) {
        res[k++] = (unsigned char)ref_show(slot, op == 2);
        remote_log(op == 2 ? "REF show" : "REF hide");
    } else if (op == 4 && n >= 2) {
        res[k++] = (unsigned char)ref_clear(slot);
        remote_log("REF clear");
    } else if (op == 5 && n >= 7) {
        unsigned off = (unsigned)(p[3] | (p[4] << 8)), cnt = (unsigned)(p[5] | (p[6] << 8));
        long r = ref_read(slot, p[2], off, res + 7, cnt);
        if (r == -2) res[k++] = 2;
        else if (r < 0) res[k++] = 1;
        else { res[k++] = 0; res[k++] = (unsigned char)slot; res[k++] = p[2]; W16(off); W16(cnt); k += (int)cnt; }
    } else if (op == 6 && n >= 9) {
        unsigned off = (unsigned)(p[5] | (p[6] << 8)), cnt = (unsigned)(p[7] | (p[8] << 8));
        if (n != 9 + (int)cnt) res[k++] = 1;
        else {
            res[k++] = (unsigned char)ref_write(slot, p[2], p[3], p[4], off, cnt, p + 9);
            if (p[2] & 1) remote_log("REF write");
        }
    } else res[k++] = (unsigned char)(op <= 6 ? 1 : 3);
#undef W16
#undef W32
    reply_c(0x78, res, k);
}

/* 0x79 MASK, reply C 0xF9, little endian: mask test against the tolerance band around a reference (mask.c). Result first: 0 ok, 1 bad parameter or short
 * payload, 2 the reference slot is empty, 3 bad operation, 5 read error.
 *  op 0 set:    [0][slot][channels u8: 1 CH1, 2 CH2, 3 both][x u8 counts 0..127][y u16 samples 0..200][action u8: 0 count, 1 stop, 2 log][min_n u8, optional 0..64][max_out u8, optional 0..255, default 4: samples outside the band that a record may have]
 *               starts the test, counters restart; reply like info
 *  op 1 clear:  mask off; reply like info
 *  op 2 info:   reply [0][on u8][state u8: 0 off, 1 testing, 2 stopped on a fail][slot][channels][x][y u16][action][min_n][nth: every n-th record is tested]
 *               [reference matches the time base u8][cost per test us u32][max_out u8]
 *  op 3 status: [3][reset u8, optional: 1 clears the counters first] -> [0][state][pass u32][fail u32][skipped u32][records of another time base u32]
 *               [fail rate permille u32][last fail: worst deviation outside the band in counts u32][device ms u32][rec_seq u32][log rows u32][rows dropped u32][pending bytes u16][violations of the last tested record u32][most violations of a record since the reset u32]
 *  op 4 read:   the file /own/log/mask.csv (action log; with the rows not yet written): [4][offset u32][length u16, at most 2000] -> [0][total u32][offset u32][data] */
static void do_mask(const unsigned char *p, int n)
{
    static unsigned char res[2048];
    int op = n >= 1 ? p[0] : 255, k = 0;
    res[k++] = 0;
#define W16(v) do { unsigned v_ = (unsigned)(v); res[k++] = (unsigned char)v_; res[k++] = (unsigned char)(v_ >> 8); } while (0)
#define W32(v) do { unsigned w_ = (unsigned)(v); W16(w_ & 0xFFFF); W16(w_ >> 16); } while (0)
    struct mask_info mi;
    if (op == 0) {
        if (n < 7) res[0] = 1;
        else {
            res[0] = (unsigned char)mask_set(p[1], p[2], p[3], (int)(p[4] | (p[5] << 8)), p[6], n >= 8 ? p[7] : 0, n >= 9 ? p[8] : 4);
            if (!res[0]) remote_log("MASK set");
        }
    } else if (op == 1) { mask_clear(); remote_log("MASK clear"); }
    else if (op == 3 && n >= 2 && p[1]) mask_reset_counters();
    else if (op != 2 && op != 3 && op != 4) res[0] = 3;
    mask_info_get(&mi);
    if (res[0] || op > 4) { reply_c(0x79, res, 1); return; }
    if (op <= 2) {
        res[k++] = (unsigned char)mi.on; res[k++] = (unsigned char)mi.state; res[k++] = (unsigned char)mi.slot; res[k++] = (unsigned char)mi.chan;
        res[k++] = (unsigned char)mi.x; W16(mi.y); res[k++] = (unsigned char)mi.action; res[k++] = (unsigned char)mi.min_n; res[k++] = (unsigned char)mi.nth;
        res[k++] = (unsigned char)mi.tb_ok; W32(mi.cost_us); res[k++] = (unsigned char)mi.max_out;
    } else if (op == 3) {
        res[k++] = (unsigned char)(mi.on ? mi.state : 0); W32(mi.pass); W32(mi.fail); W32(mi.skipped); W32(mi.notb); W32(mi.rate_permille);
        W32(mi.last_dev); W32(mi.last_ms); W32(mi.last_seq); W32(mi.log_rows); W32(mi.log_dropped); W16(mi.log_pending); W32(mi.last_viol); W32(mi.max_viol);
    } else {
        unsigned off = n >= 7 ? (unsigned)(p[1] | (p[2] << 8) | (p[3] << 16) | ((unsigned)p[4] << 24)) : 0, len = n >= 7 ? (unsigned)(p[5] | (p[6] << 8)) : 0, total = 0;
        if (n < 7 || len > 2000) res[0] = 1;
        else {
            long r = mask_log_read(off, res + 9, (long)len, &total);
            if (r < 0) res[0] = 5;
            else { W32(total); W32(off); k += (int)r; }
        }
        if (res[0]) k = 1;
    }
#undef W16
#undef W32
    reply_c(0x79, res, k);
}

/* 0x7a SPEC, reply C 0xFA, little endian: the 512 point spectrum of the shown record (view: filters and the math channel M, dsp.c). Result first: 0 ok,
 * 1 bad parameter or short payload, 2 the source is not available (M is off, no record), 3 bad operation. Source 0 CH1, 1 CH2, 2 M; window 0 rectangular,
 * 1 Hann, 0xFF the setting of the menu (the same coherent gain, so the levels of both windows compare). Costs about 3.4 ms on the device.
 *  op 0 peaks: [0][src][window] -> [0][src][window][n u8 0..5][thd valid u8][THD in 1/100 % u16][harmonics used u8][sample period ns u32][bin width mHz u64]
 *              then n x [f mHz u64][level in 1/10 dB relative to the largest i16][magnitude u16][bin u16]  (largest first; 20 + 14 n bytes)
 *  op 1 raw bins: [1][src][window][first u16][count u16, at most 256 bins in all] -> [0][src][window][first u16][count u16][sample period ns u32][bin width mHz u64] then count x [magnitude u16] */
static void do_spec(const unsigned char *p, int n)
{
    static unsigned char res[600];
    static struct spec_res lres;
    int op = n >= 1 ? p[0] : 0xFF, k = 0;
    res[k++] = 0;
#define W16(v) do { unsigned vv_ = (unsigned)(v); res[k++] = (unsigned char)vv_; res[k++] = (unsigned char)(vv_ >> 8); } while (0)
#define W32(v) do { unsigned w32_ = (unsigned)(v); W16(w32_ & 0xFFFF); W16(w32_ >> 16); } while (0)
#define W64(v) do { unsigned long long v64_ = (unsigned long long)(v); W32((unsigned)v64_); W32((unsigned)(v64_ >> 32)); } while (0)
    if (op > 1) res[0] = 3;
    else if (n < 3 || p[1] > 2 || (p[2] > 1 && p[2] != 0xFF) || (op == 1 && (n < 7 || (p[3] | (p[4] << 8)) + (p[5] | (p[6] << 8)) > NFFT / 2))) res[0] = 1;
    else if (!rec.valid || (p[1] == 2 && !math_on)) res[0] = 2;
    if (res[0]) { reply_c(0x7a, res, 1); return; }
    int src = p[1], win = p[2] == 0xFF ? spec_window : p[2];
    unsigned per = sample_period_ns(hist_disp_tb());
    spec_compute(&lres, per, win, 1 << src);
    res[k++] = (unsigned char)src; res[k++] = (unsigned char)win;
    if (op == 0) {
        struct spec_peaks pk;
        spec_peaks(&lres, src, &pk);
        res[k++] = (unsigned char)pk.n; res[k++] = (unsigned char)pk.thd_ok; W16(pk.thd_x100); res[k++] = (unsigned char)pk.harmonics;
        W32(per); W64(pk.bin_mhz);
        for (int i = 0; i < pk.n; i++) { W64(pk.p[i].f_mhz); W16((unsigned)pk.p[i].db10 & 0xFFFF); W16(pk.p[i].mag); W16(pk.p[i].bin); }
        remote_log("SPEC peaks");
    } else {
        unsigned first = (unsigned)(p[3] | (p[4] << 8)), cnt = (unsigned)(p[5] | (p[6] << 8));
        W16(first); W16(cnt); W32(per); W64(1000000000000ULL / (per ? per : 1) / NFFT);
        for (unsigned i = 0; i < cnt; i++) W16(lres.mag[src][first + i]);
        remote_log("SPEC bins");
    }
#undef W16
#undef W32
#undef W64
    reply_c(0x7a, res, k);
}

/* 0x7c AFE (analog front end, gated, see analog.c; open only on a scope started with -K): [0] = status; [1, ch u8, code u16] = write the position DAC of ch
 * (0 CH1, 1 CH2) with an absolute code; [2, ch u8, delta i16] = write the cold-start value + delta; ops 3 and 4 are unused (reply 0xff).
 * Reply C 0xFC: status -> payload of afe_status; write -> [reason] (0 = done). */
static void do_afe(const unsigned char *p, int n)
{
    unsigned char res[32];
    if (n < 1) { res[0] = 0xff; reply_c(0x7c, res, 1); return; }
    if (p[0] == 0) { reply_c(0x7c, res, afe_status(res)); return; }
    if ((p[0] == 1 || p[0] == 2) && n >= 4) {
        int ch = p[1];
        unsigned v = (unsigned)(p[2] | (p[3] << 8));
        char t[40], *q = put_str(t, "AFE pos CH"); q = put_uint(q, (unsigned)ch + 1); q = put_str(q, " "); q = put_uint(q, v); *q = 0;
        remote_log(t);
        res[0] = (unsigned char)(p[0] == 1 ? afe_write_pos(ch, v) : afe_write_pos_delta(ch, (short)v));
        reply_c(0x7c, res, 1);
        return;
    }
    if (p[0] >= 5 && p[0] <= 11) {
        unsigned char big[3 * 64 + 4];
        int a1 = n > 1 ? p[1] : 0, a2 = n > 2 ? p[2] : 0, a3 = n > 3 ? p[3] : 0;
        int sv = n > 3 ? (short)(p[2] | (p[3] << 8)) : 0;
        char t[48], *q = put_str(t, "AFE op "); q = put_uint(q, p[0]); q = put_str(q, " "); q = put_uint(q, (unsigned)a1); q = put_str(q, " "); q = put_uint(q, (unsigned)a2); *q = 0;
        if (p[0] != 9 && p[0] != 10) remote_log(t);
        switch (p[0]) {
        case 5: res[0] = (unsigned char)afe_set_vb(a1, a2, a3); break;
        case 6: res[0] = (unsigned char)afe_set_couple(a1, a2); break;
        case 7: res[0] = (unsigned char)afe_set_bw(a1, a2); break;
        case 8: res[0] = (unsigned char)afe_set_pos(a1, sv); break;
        case 11: res[0] = (unsigned char)afe_cold_start(a1, a2, a3, n > 4 ? p[4] : 0, n > 5 ? p[5] : 0); break;
        case 9: reply_c(0x7c, big, afe_log(big)); return;
        default: reply_c(0x7c, big, afe_state(big)); return;
        }
        reply_c(0x7c, res, 1);
        return;
    }
    res[0] = 0xff;
    reply_c(0x7c, res, 1);
}

static char *put_hex(char *p, unsigned v, int digits)
{
    static const char hx[] = "0123456789abcdef";
    for (int s = (digits - 1) * 4; s >= 0; s -= 4) *p++ = hx[(v >> s) & 15];
    return p;
}

/* 0x7d RAW (bring-up, gated, see analog.c): records of 4 bytes [op, reg, lo, hi] as 0x60; op 0 write (any register 0x00..0x4f through the rules of afe_raw_write),
 * op 1 sleep in units of 10 us (at most 50 ms in one frame). Reply C 0xFD: [0] done | [reason, index of the refused record]. With an empty payload the reply is the
 * shadow of the analog stage (afe_raw_shadow). Every write is shown in the remote ticker. */
static void do_raw(const unsigned char *p, int n)
{
    unsigned char res[0x50 * 2 + 8];
    if (n < 4) { reply_c(0x7d, res, afe_raw_shadow(res)); return; }
    unsigned slept = 0;
    for (int i = 0; i + 4 <= n; i += 4) {
        unsigned op = p[i], reg = p[i + 1], val = (unsigned)(p[i + 2] | (p[i + 3] << 8));
        if (op == 0) {
            char t[40], *q = put_str(t, "RAW 0x"); q = put_hex(q, reg, 2); q = put_str(q, "=0x"); q = put_hex(q, val, 4); *q = 0;
            remote_log(t);
            int why = afe_raw_write(reg, val);
            if (why) { res[0] = (unsigned char)why; res[1] = (unsigned char)(i / 4); reply_c(0x7d, res, 2); return; }
        } else if (op == 1 && val * 10u <= 50000 && slept + val * 10u <= 50000) {
            os_sleep_us(val * 10u);
            slept += val * 10u;
            otd_beat();
        } else { res[0] = 10; res[1] = (unsigned char)(i / 4); reply_c(0x7d, res, 2); return; }
    }
    res[0] = 0;
    reply_c(0x7d, res, 1);
}

/* 0x7b TREND, reply C 0xFB, little endian: the trend ring of trend.c (the last 600 values of one measurement of one channel, one per second; a restart on every
 * change of the selection). Result first: 0 ok, 1 bad parameter or short payload, 3 bad operation. Values like the table of 0x77 (FREQ mHz, voltages mV, times ps,
 * DUTY / OVERSHOOT permille, SHAPE 0 signal 1 sine 2 square).
 *  op 0 info: [0] -> [0][channel u8 0 CH1, 1 CH2, 2 M][measurement u8 (M_*)][values in the ring u16][capacity u16 = 600][usable values u16][interval ms u32]
 *             [values taken since start u32][device ms of the last value u32][device ms now u32][min i64][max i64][mean i64] (over the usable values)
 *  op 1 read points: [1][first u16][count u16, at most 200] -> [0][first u16][count u16 returned] then count x [usable u8][value i64]; point 0 is the oldest
 *  op 2 select: [2][channel u8, 0xFF keep][measurement u8, 0xFF keep] -> like info (a changed selection empties the ring)
 *  op 3 clear: [3] -> like info */
static void do_trend(const unsigned char *p, int n)
{
    static unsigned char res[2048];
    int op = n >= 1 ? p[0] : 0xFF, k = 0;
    res[k++] = 0;
#define W16(v) do { unsigned vv_ = (unsigned)(v); res[k++] = (unsigned char)vv_; res[k++] = (unsigned char)(vv_ >> 8); } while (0)
#define W32(v) do { unsigned w32_ = (unsigned)(v); W16(w32_ & 0xFFFF); W16(w32_ >> 16); } while (0)
#define W64(v) do { unsigned long long v64_ = (unsigned long long)(v); W32((unsigned)v64_); W32((unsigned)(v64_ >> 32)); } while (0)
    if (op > 3) res[0] = 3;
    else if (op == 1 && (n < 5 || (p[3] | (p[4] << 8)) > 200)) res[0] = 1;
    else if (op == 2 && (n < 3 || trend_select(p[1] == 0xFF ? -1 : p[1], p[2] == 0xFF ? -1 : p[2]))) res[0] = 1;
    if (res[0]) { reply_c(0x7b, res, 1); return; }
    if (op == 3) { trend_clear(); remote_log("TREND clear"); }
    if (op == 2) remote_log("TREND select");
    if (op == 1) {
        unsigned first = (unsigned)(p[1] | (p[2] << 8)), want = (unsigned)(p[3] | (p[4] << 8));
        int have = trend_count();
        unsigned got = first >= (unsigned)have ? 0 : (unsigned)have - first;
        if (got > want) got = want;
        W16(first); W16(got);
        for (unsigned i = 0; i < got; i++) { long long v; res[k++] = (unsigned char)trend_at((int)(first + i), &v); W64(meas_is_volt(trend_meas()) ? uv_to_mv(v) : v); }       /* voltages: mV rounded (uV inside) */
    } else {
        struct trend_info ti;
        trend_info_get(&ti);
        res[k++] = (unsigned char)ti.chan; res[k++] = (unsigned char)ti.meas; W16(ti.n); W16(TREND_N); W16(ti.valid_n);
        W32(ti.interval_ms); W32(ti.seq); W32(ti.last_ms); W32(os_now_ms());
        int vt = meas_is_volt(ti.meas);
        W64(vt ? uv_to_mv(ti.min) : ti.min); W64(vt ? uv_to_mv(ti.max) : ti.max); W64(vt ? uv_to_mv(ti.mean) : ti.mean);
    }
#undef W16
#undef W32
#undef W64
    reply_c(0x7b, res, k);
}

static void do_status(void)
{
    static unsigned char res[320];
    reply_c(0x71, res, cfg_status_payload(res));
}

/* 0x6e INSIGHT, reply C 0xEE: the state of the insight engine, the overlay, the tour and the tips (insight.c, overlay.c, tour.c, tips.c; docs/insight_overlay.md).
 * Payload: op [arg]. op 0 dump (layout in overlay.c insight_dump), op 1 annotate mode = arg (0 off, 1 auto, 2 full), op 2 forget the seen tips, op 3 tips on / off = arg,
 * op 4 tour badge on / off = arg, op 5 start the tour, op 6 stop it, op 7 guide dump (guide.c: flags, suggestions), op 8 suggestions on / off = arg, op 9 queue tip arg, op 10 bus view cost and stream (busview_stats), op 17 transient-write count in a rectangle (host), op 18 full redraw of the screen, op 19 show a notice (text from byte 1), op 20 columns of the menu page, op 21 input path counters [21, reset] / op 22 inject key codes [22, u16 ...] / op 23 legacy input path [23, 0|1] (main.c, docs/ui/input_latency.md), op 24 AUTO mode [24, level | 0xFF] (auto.c, docs/ui/auto_mode.md), op 25 the KEY FACT toast text, op 26 the notice text, op 13 setup snapshots [13, cmd 0 save / 1 load / 2 swap / 3 query, slot 0 / 1] (snap.c), op 14 golden bus [14, cmd 0 save from the stream / 1 clear / 2 query / 3 check on-off / 4 tolerance / 5 reset counters / 6 reload the file / 7 marks of the newest items / 8 the newest items with marks] and op 15 bus search [15, cmd 0 set (kind, value u32, length, text) / 1 query / 2 find next-previous / 3 stop at hit / 4 play status tone / 5 clear the hit counter] (busview.c, docs/bus_view.md sections 12 and 13). Result byte first for ops 1..6: 0 ok, 1 bad parameter, 2 not possible. */
extern unsigned sweep_dbg, sweep_dbg_ms;
static void do_insight(const unsigned char *p, int n)
{
    static unsigned char out[8192];
    int op = n > 0 ? p[0] : 0, arg = n > 1 ? p[1] : 0, len = 0;
    if (op == 0) { insight_dump(out, &len, (int)sizeof out); reply_c(0x6e, out, len); return; }
    out[0] = 0;
    switch (op) {
    case 1: if (arg < ANN_N) { annotate_mode = arg; overlay_event(); settings_save(); } else out[0] = 1; break;
    case 2: tips_reset_seen(); break;
    case 3: if (arg > 1) out[0] = 1; else { tips_on = arg; settings_save(); } break;
    case 4: if (arg > 1) out[0] = 1; else { tour_badge_on = arg; settings_save(); } break;
    case 5: if (!tour_start()) out[0] = 2; break;
    case 6: tour_stop(); break;
    case 41: { int n41 = prof_info(out); reply_c(0x6e, out, n41); return; }                            /* profile.c: [0][state][reason][fingerprint u32][analog_ok][fb_ok] id 0 name 0 why 0 what was read 0 */
    case 40: { int n40 = intg_link(p, n, out); reply_c(0x6e, out, n40); return; }                                    /* integrity.c: signal integrity of CH1 and CH2 (docs/host_api.md) */
    case 7: { int n7; out[0] = 0; guide_dump(out + 1, &n7); reply_c(0x6e, out, 1 + n7); return; }                 /* guide.c: suggestions, pointer, arbiter, kept measurements */
    case 8: suggest_on = arg != 0; sug_force(); settings_save(); break;
    case 9: if (arg < TIP_N) { tips_event(arg); } else out[0] = 1; break;                                  /* test: show this tip next */
    case 10: { int n10 = busview_stats(out + 1); out[0] = 0; reply_c(0x6e, out, 1 + n10); return; }          /* busview.c: state, decode / redraw cost, stream (docs/bus_view.md section 5) */
    case 13: { int n13 = snap_link(p, n, out + 1); out[0] = 0; reply_c(0x6e, out, 1 + n13); return; }          /* snap.c: save / load / swap / query the setup snapshots A and B */
    case 14: case 15: { int n14 = busview_link(p, n, out); reply_c(0x6e, out, n14); return; }      /* busview.c: golden bus (14), search of the bus view (15) */
    case 16: { int n16 = menu_probe(arg, n > 2 ? p[2] : 0, n > 3 ? p[3] : 0, out + 1); out[0] = 0; reply_c(0x6e, out, 1 + n16); return; }     /* menu.c: entry text and kind, value mode (test access) */
    case 17: {                                                                                         /* [17, reset, x u16, y u16, w u16, h u16]: transient writes in the rectangle (docs/ui/paint_order.md) */
        int v[4] = {0, 0, 800, 480};
        if (n >= 10) for (int k = 0; k < 4; k++) v[k] = p[2 + 2 * k] | (p[3 + 2 * k] << 8);
        unsigned t = (unsigned)ui_tw_query(v[0], v[1], v[2], v[3], arg);
        for (int k = 0; k < 4; k++) out[1 + k] = (unsigned char)(t >> (8 * k));
        reply_c(0x6e, out, 5);
        return;
    }
    case 18: ui_force_redraw(); break;
    case 21: {                                                                                         /* input path counters (main.c, docs/ui/input_latency.md): [21, reset] -> [0][KS_N u8][KS_N x u32][queue depth u16, legacy u8] */
        out[1] = KS_N;
        for (int i = 0; i < KS_N; i++) for (int k = 0; k < 4; k++) out[2 + 4 * i + k] = (unsigned char)(key_st[i] >> (8 * k));
        out[2 + 4 * KS_N] = (unsigned char)key_legacy;
        reply_c(0x6e, out, 3 + 4 * KS_N);
        if (arg == 1) for (int i = 0; i < KS_N; i++) key_st[i] = 0;
        return;
    }
    case 22: { int k22 = key_inject(p + 1, n - 1); out[1] = (unsigned char)k22; reply_c(0x6e, out, 2); return; }          /* [22, code u16 ...]: codes as if register 0x0e delivered them (also on the device) */
    case 23: key_legacy = arg != 0; break;  /* [23, 0 / 1]: 1 = legacy input path (before / after measurements) */
    case 24: {                                                                                         /* AUTO mode (auto.c): [24, 0..3] sets the level (as presses would), [24, 0xFF] only asks. Reply [0][level][presses in 3 s][touches u32][led lit][autoset running][detect state] */
        if (arg <= 3) auto_set_level(arg);
        out[1] = (unsigned char)auto_level; out[2] = (unsigned char)auto_presses;
        for (int k = 0; k < 4; k++) out[3 + k] = (unsigned char)(auto_touches >> (8 * k));
        out[7] = (unsigned char)auto_led(os_now_ms()); out[8] = (unsigned char)autoset_running; out[9] = (unsigned char)autodet_state();
        reply_c(0x6e, out, 10);
        return;
    }
    case 25: { int n25 = ui_toast_info((char *)out + 1); reply_c(0x6e, out, 1 + n25); return; }       /* the KEY FACT toast now: [0][channels shown] title 0 line 1 0 line 2 0 */
    case 27: { int k27 = arg < 6 ? arg : 0; unsigned ch27 = ui_card_changes(); for (int k = 0; k < 4; k++) out[1 + k] = (unsigned char)(ch27 >> (8 * k)); int n27 = ui_card_text(k27, (char *)out + 5); out[5 + n27] = 0; reply_c(0x6e, out, 6 + n27); return; }       /* [27, card 0..5]: [0][changes of card texts u32] "value|unit|sub" 0 */
    case 26: { const char *t26 = notice_text(); int k = 0; while (t26[k] && k < 60) { out[1 + k] = (unsigned char)t26[k]; k++; } out[1 + k] = 0; reply_c(0x6e, out, 2 + k); return; }       /* the notice line now (empty when none) */
    case 20: out[1] = (unsigned char)menu_ncols(); reply_c(0x6e, out, 2); return;                 /* test: columns of the open menu page */
    case 19: { char tx[80]; int k = 0; while (k < 79 && k + 1 < n && p[1 + k]) { tx[k] = (char)p[1 + k]; k++; } tx[k] = 0; notice(tx); break; }      /* test: show this notice (3.5 s) */
    case 12: sweep_dbg = (unsigned)arg; sweep_dbg_ms = os_now_ms(); break;      /* dropped after 10 s (ui_tick) or by op 11 with arg 1 */
    case 11: {                                                                                         /* main loop time accounting since the last reset (arg 1 resets): [0][PF_N] then per section u64 us, u32 calls, u32 max */
        unsigned char *o = out + 2;
        out[1] = PF_N;
        for (int i = 0; i < PF_N; i++) {
            unsigned long long v = perf_us[i];
            for (int k = 0; k < 8; k++) *o++ = (unsigned char)(v >> (8 * k));
            for (int k = 0; k < 4; k++) *o++ = (unsigned char)(perf_cnt[i] >> (8 * k));
            for (int k = 0; k < 4; k++) *o++ = (unsigned char)(perf_max[i] >> (8 * k));
        }
        if (arg == 1) { for (int i = 0; i < PF_N; i++) { perf_us[i] = 0; perf_cnt[i] = 0; perf_max[i] = 0; } sweep_dbg = 0; }
        reply_c(0x6e, out, (int)(o - out));
        return;
    }
    default: out[0] = 1; break;
    }
    reply_c(0x6e, out, 1);
}

static void handle(unsigned head, unsigned cmd, const unsigned char *pl, int n)
{
    pair_frame_done();                                                                          /* pairing.c: no token is current yet */
    if ((head == 0x43 || head == 0x53) && cmd == 0x52 && !pair_unwrap(&cmd, &pl, &n)) return;                       /* AUTH [token 16][command][payload]: the request inside is served below, bad frames are answered there */
    if (!pair_gate(head, cmd, pl, n)) return;                                                   /* 0x10 (read file, head S), 0x11 (shell), 0x50 (write file), 0x7d (RAW), 0x7e (quit) and PAIR_LIST / PAIR_REVOKE need a valid token: "not authorized (pair first)" */
    /* every command counts as activity (wakes the screen) except the passive ones: STATUS and the host-only
     * debugging commands, so that a monitor polling STATUS does not keep the device awake */
    if (!(head == 0x43 && (cmd == 0x71 || cmd == 0x66 || cmd == 0x67 || cmd == 0x68 || cmd == 0x69 || cmd == 0x6e))) { link_last_us = os_now_us(); otd_activity(); }
    if (head == 0x53 && cmd == 0x00) link_reply(0x53, 0x00, pl, n);
    else if (head == 0x53 && cmd == 0x10) do_read_file(pl, n);
    else if (head == 0x43 && cmd == 0x11) { char t[48], *q = put_str(t, "SHELL "); for (int i = 0; i < n && i < 32 && pl[i] >= 32; i++) *q++ = (char)pl[i]; *q = 0; remote_log(t); do_shell(pl, n); }
    else if (head == 0x43 && cmd == 0x51) { remote_log("PAIR"); pair_link(pl, n); }
    else if (head == 0x43 && cmd == 0x50) do_write_file(pl, n);
    else if (head == 0x43 && cmd == 0x60) { remote_log("REGS write"); do_write_regs(pl, n); }
    else if (head == 0x43 && cmd == 0x61) do_read_regs(pl, n);
    else if (head == 0x43 && cmd == 0x62) { remote_log("ACQUIRE"); do_acquire(pl, n); }
    else if (head == 0x43 && cmd == 0x63) do_bench(pl, n);
    else if (head == 0x43 && cmd == 0x64) do_stream(pl, n);
    else if (head == 0x43 && cmd == 0x65) do_blit(pl, n);
    else if (head == 0x43 && cmd == 0x66) do_screenshot(pl, n);
#ifdef HOST
    else if (head == 0x43 && cmd == 0x67) do_key(pl, n);
    else if (head == 0x43 && cmd == 0x68) do_shadow();
    else if (head == 0x43 && cmd == 0x69) do_src(pl, n);
#endif
    else if (head == 0x43 && cmd == 0x70) do_config(pl, n);
    else if (head == 0x43 && cmd == 0x71) do_status();
    else if (head == 0x43 && cmd == 0x72) do_ui_key(pl, n);
    else if (head == 0x43 && cmd == 0x73) do_card(pl, n);
    else if (head == 0x43 && cmd == 0x74) do_detect(pl, n);
    else if (head == 0x43 && cmd == 0x75) do_history(pl, n);
    else if (head == 0x43 && cmd == 0x76) do_log(pl, n);
    else if (head == 0x43 && cmd == 0x77) do_cursor(pl, n);
    else if (head == 0x43 && cmd == 0x78) do_ref(pl, n);
    else if (head == 0x43 && cmd == 0x79) do_mask(pl, n);
    else if (head == 0x43 && cmd == 0x6e) do_insight(pl, n);
    else if (head == 0x43 && cmd == 0x7a) do_spec(pl, n);
    else if (head == 0x43 && cmd == 0x7b) do_trend(pl, n);
    else if (head == 0x43 && cmd == 0x7c) do_afe(pl, n);
    else if (head == 0x43 && cmd == 0x7d) do_raw(pl, n);
    else if (head == 0x43 && cmd == 0x7e) { reply_c(0x7e, pl, 0); quit_requested = 1; }
    else link_reply(head, cmd, pl, 0);                              /* unknown: empty answer */
}

/* Read what is there, serve every complete frame; returns after at most one read so the main loop keeps going.
 * The buffer is parsed with an offset and compacted once at the end: shifting it per skipped garbage byte would be O(n^2) (64 KB of noise = seconds on the ARM, no heartbeat). */
void link_poll(void)
{
    unsigned now = os_now_ms();
    pair_poll();                                                    /* pairing.c: time limit of the question, wiping of a delivered token */
    if (have > 0 && now - recv_ms > LINK_STALL_MS) have = 0;       /* a half frame that stopped growing: the sender is gone */
    long r = os_link_read(in + have, BUF_SIZE - have);
    if (r > 0) { have += (int)r; recv_ms = now; }
    int pos = 0, served = 0;
    while (have - pos >= 4) {
        const unsigned char *f = in + pos;
        if (f[0] != 0x53 && f[0] != 0x43) { pos++; continue; }     /* resync */
        int len = f[1] | (f[2] << 8), total = len + 3;
        if (len < 2) { pos++; continue; }
        if (have - pos < total) break;
        unsigned char s = 0;
        for (int i = 0; i < total - 1; i++) s = (unsigned char)(s + f[i]);
        if (s == f[total - 1] || f[total - 1] == 0x66) {
            handle(f[0], f[3], f + 4, len - 2);                     /* the handlers answer from their own buffers; `in` stays untouched */
            served = 1;
        } else if (bad_sum++ < 16) os_log("otd: bad checksum\n");      /* the log must not fill /tmp (RAM) under a flood of bad frames */
        pos += total;
        if (quit_requested) break;
    }
    if (pos) {
        for (int i = pos; i < have; i++) in[i - pos] = in[i];
        have -= pos;
    }
    if (have > 0) link_last_us = os_now_us();                       /* a frame is arriving piece by piece: the host is busy on the link, no idle sleep now */
    if (served) recv_ms = os_now_ms();                              /* time spent in a handler does not count as silence */
}

/* Host only: simulated FPGA. Models the digital acquisition and trigger registers that otd uses
 * (simulation): sample period from regs 0x02/0x03, pre-fill (0x0d..0x0f) and post-trigger count
 * (0x13..0x15), trigger edge reg 0 bit 3, level DAC 0x18, sensitivity DAC 0x22, auto trigger 0x2e bit 0,
 * FIFO clear/arm 0x2d bit 1, status 0x0d, FIFO 0..3 in the interleaving that hw_read_record() decodes.
 * Signals are analytic functions of absolute time, so the same record is what a real input would give. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hw.h"

enum { S_SINE, S_SQUARE, S_PWM, S_UART, S_DC, S_NOISE, S_RINGING, S_GAUSS, S_FLICKER, S_PWMRAMP, S_CAN, S_I2C, S_I2CCLK, S_GLITCH, S_SPIKY, S_PROBE, S_FILE, S_LIN, S_MODBUS, S_CANFD, S_CANNODES, S_CANFDNODES, S_SPICLK, S_SPI, S_OW, S_DMX, S_WS, S_UARTTEXT, S_RARE };
struct src { int type; double f, amp, off, duty; };
static struct src srcs[2];

static const char *names[] = {"sine", "square", "pwm", "uart", "dc", "noise", "ringing", "gauss", "flicker", "pwmramp", "can", "i2c", "i2cclk", "glitch", "spiky", "probe", "file", "lin", "modbus", "canfd", "cannodes", "canfdnodes", "spiclk", "spi", "onewire", "dmx", "ws2812", "uarttext", "rare"};

/* source "file:<path>:<period_ns>": a record of 4064 raw int8 samples taken at that sample period, repeated forever (tools/tests/test_otd_busview.py) */
static signed char file_buf[2][4064];
static int file_ok[2];

static void tog_prepare(int t, const struct src *s);

static int parse_src(struct src *s, const char *spec, const struct src *def)
{
    *s = *def;
    if (!spec || !*spec) return 0;
    char buf[96];
    strncpy(buf, spec, sizeof buf - 1);
    buf[sizeof buf - 1] = 0;
    char *save = 0, *tok = strtok_r(buf, ":", &save);
    int t = -1;
    for (unsigned i = 0; i < sizeof names / sizeof *names; i++) if (tok && !strcmp(tok, names[i])) t = (int)i;
    if (t < 0) return -1;
    s->type = t;
    if (t == S_FILE) {                                                    /* file:<path>:<period_ns> */
        int ch = s == &srcs[1] ? 1 : 0;
        char *path = strtok_r(0, ":", &save), *per = strtok_r(0, ":", &save);
        FILE *f = path ? fopen(path, "rb") : 0;
        if (!f || !per) { if (f) fclose(f); return -1; }
        size_t n = fread(file_buf[ch], 1, 4064, f);
        fclose(f);
        if (n != 4064 || atof(per) < 1) return -1;
        file_ok[ch] = 1; s->f = atof(per); s->amp = 0; s->off = 0; s->duty = 0;
        return 0;
    }
    /* defaults per type */
    switch (t) {
    case S_SINE: s->f = 10000; s->amp = 75; s->off = 0; break;
    case S_SQUARE: s->f = 1000; s->amp = 60; s->off = 0; s->duty = 0.5; break;
    case S_SPIKY: s->f = 10000; s->amp = 60; s->off = 0; break;      /* sine with single-sample +40 count spikes (1 in 1500): ADC / read-out spikes */
    case S_GLITCH: s->f = 1000; s->amp = 60; s->off = 0; s->duty = 0.5; break;     /* square wave; 6th period of 16: narrow high pulse (1/40 period) in the low half; 12th: half-height runt */
    case S_RARE: s->f = 1000; s->amp = 60; s->off = 0; s->duty = 100; break;      /* rare:f:amp:kind:N square clock; every N-th period carries one event: kind 0 glitch (1/50 period, full height, low half), 1 runt (half height), 2 wide high pulse (0.8 period), 3 narrow high pulse (0.1 period), 4 missing pulse (low 1.5 periods) */
    case S_PWMRAMP: s->f = 20000; s->amp = 60; s->off = 0; break;      /* duty 1..99 % in 100 periods, pulse 0.5..49.5 us at 20 kHz */
    case S_PWM: s->f = 5000; s->amp = 60; s->off = 0; s->duty = 0.25; break;
    case S_UART: s->f = 9600; s->amp = 50; s->off = 0; break;
    case S_CAN: s->f = 500000; s->amp = 30; s->off = 0; break;           /* CAN RX line: recessive high, frame ID 0x2B0, 8 data bytes, CRC and ACK */
    case S_LIN: s->f = 19200; s->amp = 30; s->off = 0; break;            /* LIN bus (idle recessive high): frames ID 0x23 (4 data bytes, enhanced checksum), ID 0x30 (2 bytes), header only ID 0x10 */
    case S_MODBUS: s->f = 9600; s->amp = 30; s->off = 0; break;         /* Modbus RTU 8E1: request 01 03 00 00 00 02 and response with 4 data bytes, CRC16, 4 character gaps */
    case S_CANFD: s->f = 500000; s->amp = 30; s->off = 0; s->duty = 4; break;   /* CAN FD: ID 0x123, 12 data bytes, bit rate switch, data phase = duty x nominal rate (default 4: 2 Mbit/s), CRC 17, ACK */
    case S_I2C: case S_I2CCLK: s->f = 100000; s->amp = 30; s->off = 30; break;   /* SDA (CH1) and SCL (CH2): write 0x48: 5A 3C, acknowledged */
    case S_CANNODES: s->f = 500000; s->amp = 30; s->off = 0; break;      /* CAN bus with 7 identifiers of different periods and changing data: f = bit rate */
    case S_CANFDNODES: s->f = 1000000; s->amp = 30; s->off = 0; s->duty = 2; break;   /* as CANNODES with CAN FD frames: f = nominal rate, 4th parameter = data phase factor */
    case S_SPICLK: case S_SPI: s->f = 1000000; s->amp = 30; s->off = 30; break;         /* SPI mode 0, 8 words: 03 00 10 00 DE AD BE EF, f = clock; CH1 = spiclk, CH2 = spi */
    case S_OW: s->f = 0; s->amp = 30; s->off = 30; break;                              /* 1-Wire: temperature sensor: reset, skip ROM, convert, reset, skip ROM, read scratchpad */
    case S_DMX: s->f = 0; s->amp = 30; s->off = 0; break;                              /* DMX512: a universe of 512 slots with ramps, a sine, blocks and scattered values */
    case S_WS: s->f = 30; s->amp = 30; s->off = 30; s->duty = 0; break;               /* WS2812: f = LEDs, 4th parameter = 0 rainbow strip or the number of columns of a zigzag matrix */
    case S_UARTTEXT: s->f = 9600; s->amp = 30; s->off = 0; break;                      /* a text log with line ends and a bell */
    case S_DC: s->f = 0; s->amp = 0; s->off = 30; break;
    case S_NOISE: s->f = 0; s->amp = 20; s->off = 0; break;
    case S_RINGING: s->f = 1000; s->amp = 50; s->off = 0; break;
    case S_PROBE: s->f = 1000; s->amp = 50; s->off = 0; s->duty = 0; break;      /* 1 kHz square of a probe: 4th parameter = compensation -1 (under) .. 0 (flat) .. +1 (over) */
    case S_GAUSS: s->f = 0; s->amp = 6; s->off = 0; break;
    case S_FLICKER: s->f = 0; s->amp = 6; s->off = 0; break;
    }
    /* parameters after the name: freq:amp:offset; dc takes only the value, noise amp:offset */
    double *fields[4] = {&s->f, &s->amp, &s->off, &s->duty};
    if (t == S_DC) { fields[0] = &s->off; fields[1] = &s->amp; fields[2] = &s->f; }
    if (t == S_NOISE || t == S_GAUSS || t == S_FLICKER) { fields[0] = &s->amp; fields[1] = &s->off; fields[2] = &s->f; }
    for (int k = 0; k < (t == S_PROBE || t == S_CANFDNODES || t == S_WS || t == S_RARE ? 4 : 3) && (tok = strtok_r(0, ":", &save)); k++) *fields[k] = atof(tok);
    if (t == S_WS && (s->f < 1 || s->f > 1024 || s->duty < 0 || s->duty > 1024)) return -1;
    if (t == S_OW || t == S_SPICLK || t == S_SPI || t == S_DMX || t == S_WS) tog_prepare(t, s);
    /* refuse sources that cannot be evaluated (NaN, negative frequency) */
    if (!isfinite(s->f) || !isfinite(s->amp) || !isfinite(s->off) || s->f < 0 || s->f > 1e9 || fabs(s->amp) > 1e4 || fabs(s->off) > 1e4) return -1;
    return 0;
}

static unsigned hash32(unsigned long long x)
{
    x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL; x ^= x >> 33;
    return (unsigned)x;
}

static const char uart_msg[] = "OK\n";

/* CAN frame (bit sequence with stuffing, CRC-15 and ACK; same as tools/tests/analysis_synth.can_frame_bits) */
static unsigned char can_bits[320];
static int can_n;

static void can_build(void)
{
    static const unsigned char data[8] = {0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77};
    unsigned char raw[128];
    int n = 0, ident = 0x2B0;
    raw[n++] = 0;
    for (int i = 0; i < 11; i++) raw[n++] = (unsigned char)((ident >> (10 - i)) & 1);
    raw[n++] = 0; raw[n++] = 0; raw[n++] = 0;                              /* RTR, IDE, r0 */
    for (int i = 0; i < 4; i++) raw[n++] = (unsigned char)((8 >> (3 - i)) & 1);
    for (int b = 0; b < 8; b++) for (int i = 0; i < 8; i++) raw[n++] = (unsigned char)((data[b] >> (7 - i)) & 1);
    int crc = 0;
    for (int i = 0; i < n; i++) {
        int nxt = raw[i] ^ ((crc >> 14) & 1);
        crc = (crc << 1) & 0x7FFF;
        if (nxt) crc ^= 0x4599;
    }
    for (int i = 0; i < 15; i++) raw[n++] = (unsigned char)((crc >> (14 - i)) & 1);
    can_n = 0;
    for (int i = 0; i < 12; i++) can_bits[can_n++] = 1;                    /* idle */
    int run = 0, last = -1;
    for (int i = 0; i < n; i++) {
        can_bits[can_n++] = raw[i];
        if (raw[i] == last) run++; else { run = 1; last = raw[i]; }
        if (run == 5) { can_bits[can_n++] = (unsigned char)(1 - raw[i]); last = 1 - raw[i]; run = 1; }
    }
    can_bits[can_n++] = 1; can_bits[can_n++] = 0; can_bits[can_n++] = 1;   /* CRC delimiter, ACK (dominant), ACK delimiter */
    for (int i = 0; i < 7 + 3 + 12; i++) can_bits[can_n++] = 1;            /* EOF, intermission, idle */
}


/* LIN / Modbus RTU / CAN FD: same frames as tools/tests/bus2_synth.py. Give both channels the same source (same rate). */
static unsigned char lin_bits[900], mb_bits[900];
static int lin_n, mb_n;

static void put_uart(unsigned char *b, int *n, int byte, int parity)             /* 8N1 (parity 0) or 8E1 (1) */
{
    b[(*n)++] = 0;
    int ones = 0;
    for (int i = 0; i < 8; i++) { int v = (byte >> i) & 1; b[(*n)++] = (unsigned char)v; ones += v; }
    if (parity) b[(*n)++] = (unsigned char)(ones & 1);
    b[(*n)++] = 1;
}

static int lin_pid_c(int id) { int p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1, p1 = !(((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5)) & 1); return (id & 63) | (p0 << 6) | (p1 << 7); }

static void lin_build(void)
{
    static const struct { int id, n; unsigned char d[4]; } fr[3] = {{0x23, 4, {0x11, 0x22, 0x33, 0x44}}, {0x10, -1, {0}}, {0x30, 2, {1, 2}}};
    lin_n = 0;
    for (int i = 0; i < 14; i++) lin_bits[lin_n++] = 1;
    for (int f = 0; f < 3; f++) {
        for (int i = 0; i < 13; i++) lin_bits[lin_n++] = 0;
        lin_bits[lin_n++] = 1;
        put_uart(lin_bits, &lin_n, 0x55, 0);
        int pid = lin_pid_c(fr[f].id);
        put_uart(lin_bits, &lin_n, pid, 0);
        if (fr[f].n >= 0) {
            int sum = pid;
            for (int i = 0; i < fr[f].n; i++) { put_uart(lin_bits, &lin_n, fr[f].d[i], 0); sum += fr[f].d[i]; if (sum > 255) sum -= 255; }
            put_uart(lin_bits, &lin_n, ~sum & 255, 0);
        }
        for (int i = 0; i < 16; i++) lin_bits[lin_n++] = 1;
    }
}

static unsigned crc16_c(const unsigned char *p, int n)
{
    unsigned c = 0xFFFF;
    for (int i = 0; i < n; i++) { c ^= p[i]; for (int k = 0; k < 8; k++) c = (c & 1) ? (c >> 1) ^ 0xA001u : c >> 1; }
    return c;
}

static void mb_build(void)
{
    static const unsigned char req[] = {0x01, 0x03, 0x00, 0x00, 0x00, 0x02}, rsp[] = {0x01, 0x03, 0x04, 0x00, 0x0A, 0x00, 0x14};
    mb_n = 0;
    for (int i = 0; i < 30; i++) mb_bits[mb_n++] = 1;
    for (int f = 0; f < 2; f++) {
        unsigned char b[16];
        int n = f ? (int)sizeof rsp : (int)sizeof req;
        for (int i = 0; i < n; i++) b[i] = f ? rsp[i] : req[i];
        unsigned c = crc16_c(b, n);
        b[n++] = (unsigned char)(c & 255); b[n++] = (unsigned char)(c >> 8);
        for (int i = 0; i < n; i++) put_uart(mb_bits, &mb_n, b[i], 1);
        for (int i = 0; i < 44; i++) mb_bits[mb_n++] = 1;               /* 4 characters of silence */
    }
}

/* CAN FD: toggle times in nominal bit times, total length fd_len (bit times) */
static double fd_tg[420];
static int fd_ntg;
static double fd_len;

static unsigned crc_fd_c(const unsigned char *bits, int n, int len)
{
    unsigned poly = len == 17 ? 0x1685Bu : 0x102899u, top = 1u << (len - 1), mask = (1u << len) - 1, crc = top;
    for (int i = 0; i < n; i++) { unsigned fb = ((crc & top) ? 1u : 0u) ^ bits[i]; crc = (crc << 1) & mask; if (fb) crc ^= poly; }
    return crc;
}

static void fd_build(double ratio)
{
    static const unsigned char data[12] = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C};
    unsigned char raw[200], out[320], ph[320];
    int nr = 0, no = 0, ident = 0x123, ibrs;
    raw[nr++] = 0;
    for (int i = 0; i < 11; i++) raw[nr++] = (unsigned char)((ident >> (10 - i)) & 1);
    raw[nr++] = 0; raw[nr++] = 0; raw[nr++] = 1; raw[nr++] = 0;           /* RRS, IDE, FDF, r0 */
    ibrs = nr;
    raw[nr++] = 1; raw[nr++] = 0;                                         /* BRS, ESI */
    for (int i = 0; i < 4; i++) raw[nr++] = (unsigned char)((9 >> (3 - i)) & 1);   /* DLC 9 = 12 bytes */
    for (int k = 0; k < 12; k++) for (int i = 0; i < 8; i++) raw[nr++] = (unsigned char)((data[k] >> (7 - i)) & 1);
    int run = 0, last = -1, nst = 0;
    for (int i = 0; i < nr; i++) {
        if (run == 5) { out[no] = (unsigned char)(1 - last); ph[no++] = i > ibrs ? 1 : 0; last = 1 - last; run = 1; nst++; }
        out[no] = raw[i]; ph[no++] = i < ibrs ? 0 : i == ibrs ? 2 : 1;
        run = raw[i] == last ? run + 1 : 1; last = raw[i];
    }
    unsigned crc = crc_fd_c(out, no, 17);
    int cnt = nst & 7, gray = cnt ^ (cnt >> 1), sc = (gray << 1) | (((gray >> 2) ^ (gray >> 1) ^ gray) & 1), prev = out[no - 1];
    int field[21];
    for (int i = 0; i < 4; i++) field[i] = (sc >> (3 - i)) & 1;
    for (int i = 0; i < 17; i++) field[4 + i] = (int)((crc >> (16 - i)) & 1);
    for (int i = 0; i < 21; i++) {
        if (i % 4 == 0) { out[no] = (unsigned char)(1 - prev); ph[no++] = 1; }
        out[no] = (unsigned char)field[i]; ph[no++] = 1; prev = field[i];
    }
    out[no] = 1; ph[no++] = 3;                                           /* CRC delimiter */
    out[no] = 0; ph[no++] = 0; out[no] = 1; ph[no++] = 0;                /* ACK, ACK delimiter */
    for (int i = 0; i < 7 + 3 + 40; i++) { out[no] = 1; ph[no++] = 0; }
    double t = 0, sp = 0.8, td = 1.0 / ratio;
    int cur = 1;
    fd_ntg = 0;
    for (int i = 0; i < 20; i++) t += 1.0;                               /* idle */
    for (int i = 0; i < no; i++) {
        if (out[i] != cur) { fd_tg[fd_ntg++] = t; cur = out[i]; }
        t += ph[i] == 0 ? 1.0 : ph[i] == 1 ? td : ph[i] == 2 ? sp + (1 - sp) * td : sp * td + (1 - sp);
    }
    fd_len = t;
}

static double bits_level(const unsigned char *b, int n, double u)
{
    int k = (int)u;
    return b[k < 0 ? 0 : k >= n ? n - 1 : k];
}

/* I2C: write to 0x48, data 5A 3C, all acknowledged; toggle times in quarter SCL periods (analysis_synth.i2c_toggles) */
static int i2c_sda[160], i2c_scl[160], i2c_nsda, i2c_nscl, i2c_len;

static void i2c_build(void)
{
    static const int bytes[3] = {0x48 << 1, 0x5A, 0x3C};
    int t = 4, sda_v = 1, scl_v = 1;
    i2c_nsda = i2c_nscl = 0;
#define SETV(arr, n, v, var) do { if ((v) != (var)) { arr[n++] = t; var = (v); } } while (0)
    SETV(i2c_sda, i2c_nsda, 0, sda_v);                                      /* START */
    t += 1;
    SETV(i2c_scl, i2c_nscl, 0, scl_v);
    for (int b = 0; b < 3; b++)
        for (int i = 0; i < 9; i++) {
            int bit = i < 8 ? (bytes[b] >> (7 - i)) & 1 : 0;                /* ACK = low */
            t += 1; SETV(i2c_sda, i2c_nsda, bit, sda_v);
            t += 1; SETV(i2c_scl, i2c_nscl, 1, scl_v);
            t += 2; SETV(i2c_scl, i2c_nscl, 0, scl_v);
        }
    t += 1; SETV(i2c_sda, i2c_nsda, 0, sda_v);                              /* STOP */
    t += 1; SETV(i2c_scl, i2c_nscl, 1, scl_v);
    t += 1; SETV(i2c_sda, i2c_nsda, 1, sda_v);
    t += 40;
    i2c_len = t;
#undef SETV
}

/* repeating sources for the bus view (docs/hero screenshots, tools/hero_shots.py); toggle tables in microseconds */
struct tog { double *tg; int n, cap, start; double len; };
static struct tog tgs[S_UARTTEXT + 1];

static void tg_add(struct tog *g, double t)
{
    if (g->n == g->cap) { g->cap = g->cap ? g->cap * 2 : 1024; g->tg = realloc(g->tg, (size_t)g->cap * sizeof *g->tg); }
    if (g->tg) g->tg[g->n++] = t;
}

static int tg_level(const struct tog *g, double u)                          /* level at the time u (us) into the cycle */
{
    int a = 0, b = g->n;
    while (a < b) { int c = (a + b) >> 1; if (g->tg[c] <= u) a = c + 1; else b = c; }
    return g->start ^ (a & 1);
}

static double tg_bits(struct tog *g, const unsigned char *bits, int n, double t, double bt, int *lvl)     /* NRZ bits (1 = high) of bit time bt from t */
{
    for (int i = 0; i < n; i++) { if (bits[i] != *lvl) { tg_add(g, t); *lvl = bits[i]; } t += bt; }
    return t;
}

static void build_ow(struct tog *g)
{
    static const unsigned char first[] = {0xCC, 0x44}, second[] = {0xCC, 0xBE, 0x91, 0x01, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10, 0xE5};     /* skip ROM + convert; skip ROM + read: 25.0625 C */
    double t = 300;
    g->start = 1;
    for (int q = 0; q < 2; q++) {
        tg_add(g, t); tg_add(g, t + 480);                                   /* reset */
        tg_add(g, t + 480 + 30); tg_add(g, t + 480 + 30 + 120);             /* presence */
        t += 960;
        const unsigned char *d = q ? second : first;
        int n = q ? (int)sizeof second : (int)sizeof first;
        for (int k = 0; k < n; k++) for (int i = 0; i < 8; i++) { tg_add(g, t); tg_add(g, t + (((d[k] >> i) & 1) ? 8 : 80)); t += 100; }
        t += 400;
    }
    g->len = t + 300;
}

static void build_spi(struct tog *g, int data, double clk_hz)
{
    static const unsigned char words[8] = {0x03, 0x00, 0x10, 0x00, 0xDE, 0xAD, 0xBE, 0xEF};
    double half = 0.5e6 / clk_hz, t = 40 * half;
    int cur = 0;
    g->start = 0;
    for (int w = 0; w < 8; w++) {
        int bits[8];
        for (int i = 0; i < 8; i++) bits[i] = (words[w] >> (7 - i)) & 1;
        if (data && bits[0] != cur) { tg_add(g, t - half / 2); cur = bits[0]; }
        for (int i = 0; i < 8; i++) {
            double lead = t + i * 2 * half, trail = lead + half;
            if (!data) { tg_add(g, lead); tg_add(g, trail); }
            else if (i + 1 < 8 && bits[i + 1] != cur) { tg_add(g, trail + 0.05 * half); cur = bits[i + 1]; }
        }
        t += 8 * 2 * half;                                                  /* the words follow each other: one transaction (chip select low) */
    }
    g->len = t + 160 * half;
}

static void build_dmx(struct tog *g)
{
    static unsigned char bits[513 * 11 + 8];
    int n = 0, lvl = 1;
    for (int k = 0; k <= 512; k++) {
        int v;
        if (k == 0) v = 0;
        else if (k <= 128) v = (k * 2 - 1) & 255;                                                          /* a ramp */
        else if (k <= 256) v = (int)(128 + 127 * sin((k - 129) * 6.2831853 * 3 / 128.0));                  /* a sine */
        else if (k <= 384) v = (((k - 257) / 8) & 1) * 255;                                                /* blocks */
        else v = (hash32((unsigned long long)k * 977) & 1) ? (int)(hash32((unsigned long long)k) & 255) : 0;   /* scattered values */
        bits[n++] = 0;
        for (int i = 0; i < 8; i++) bits[n++] = (unsigned char)((v >> i) & 1);
        bits[n++] = 1; bits[n++] = 1;
    }
    g->start = 1;
    double t = 60;
    tg_add(g, t); t += 100; tg_add(g, t);                                   /* break, mark after break */
    t += 12;
    t = tg_bits(g, bits, n, t, 4.0, &lvl);
    g->len = t + 200;
}

static void hsv(double h, double v, int *r, int *g, int *b)
{
    h = h - floor(h);
    double x = h * 6, f = x - floor(x), q = v * (1 - f), tt = v * f;
    int k = (int)x % 6;
    double rr[6] = {v, q, 0, 0, tt, v}, gg[6] = {tt, v, v, q, 0, 0}, bb[6] = {0, 0, tt, v, v, q};
    *r = (int)(rr[k] * 255); *g = (int)(gg[k] * 255); *b = (int)(bb[k] * 255);
}

static void ws_led(int i, int n, int cols, int *r, int *g, int *b)         /* colour of the LED at wire position i */
{
    if (!cols) { hsv((double)i / n, 0.5, r, g, b); return; }                /* rainbow strip */
    int rows = (n + cols - 1) / cols, row = i / cols, c = i % cols;
    if (row & 1) c = cols - 1 - c;                                          /* zigzag wiring, first LED top left */
    if (c == 0 && row == 0) { *r = *g = *b = 160; return; }                 /* corner colours mark the orientation: top left white, top right blue, bottom left green, bottom right yellow */
    if (c == cols - 1 && row == 0) { *r = 0; *g = 0; *b = 200; return; }
    if (c == 0 && row == rows - 1) { *r = 0; *g = 200; *b = 0; return; }
    if (c == cols - 1 && row == rows - 1) { *r = 200; *g = 200; *b = 0; return; }
    hsv((double)c / cols, 1.0, r, g, b);
    double lum = 0.2 + 0.6 * row / (rows > 1 ? rows - 1 : 1);
    *r = (int)(*r * lum); *g = (int)(*g * lum); *b = (int)(*b * lum);
}

static void build_ws(struct tog *g, int n, int cols)
{
    double t = 80;
    g->start = 0;
    for (int i = 0; i < n; i++) {
        int r, gg, b;
        ws_led(i, n, cols, &r, &gg, &b);
        unsigned v = (unsigned)gg << 16 | (unsigned)r << 8 | (unsigned)b;                      /* wire order GRB */
        for (int k = 23; k >= 0; k--) { int one = (v >> k) & 1; tg_add(g, t); tg_add(g, t + (one ? 0.8 : 0.4)); t += 1.25; }
    }
    g->len = t + 300;
}

/* CAN nodes: seven identifiers with their own period, offset and data (bit times) */
struct canfr { long n; double tg[420]; int ntg; double len; };
static const struct { unsigned id; int n; double period, off; } can_nodes[7] = {
    {0x0C0, 8, 400, 0}, {0x1A0, 2, 400, 200}, {0x3E8, 6, 1600, 275}, {0x2B0, 4, 1600, 675}, {0x5D0, 2, 6400, 1500}, {0x7E0, 2, 25600, 1100}, {0x6F0, 1, 12800, 135}};
static struct canfr can_fr[2][7];

static void can_node_data(int j, long n, unsigned char *d)
{
    memset(d, 0, 16);
    switch (j) {
    case 0: d[0] = (unsigned char)(n & 255); d[1] = (unsigned char)(((n >> 3) & 15) << 4); d[2] = (n & 1) ? 0x40 : 0; d[3] = 0x7F; d[4] = 0xA0; d[7] = 0xFF; d[8] = 0x11; d[9] = (unsigned char)(n & 3); d[11] = 0x5A; break;
    case 1: d[0] = (unsigned char)(0x10 + (n & 15)); break;
    case 2: d[0] = 0x0B; d[1] = (unsigned char)(0xB8 + (n % 7)); d[3] = 0x64; d[5] = (unsigned char)(n & 3); break;
    case 3: d[0] = 1; d[1] = 2; d[2] = 3; d[3] = 4; break;
    case 4: d[0] = (n & 1) ? 0x80 : 0; break;
    case 5: d[0] = 0x7F; break;
    default: d[0] = (unsigned char)(n & 1); break;
    }
}

static void canx_classic(struct canfr *f, unsigned id, const unsigned char *d, int n)
{
    unsigned char raw[200], out[300];
    int nr = 0, no = 0;
    raw[nr++] = 0;
    for (int i = 0; i < 11; i++) raw[nr++] = (unsigned char)((id >> (10 - i)) & 1);
    raw[nr++] = 0; raw[nr++] = 0; raw[nr++] = 0;
    for (int i = 0; i < 4; i++) raw[nr++] = (unsigned char)((n >> (3 - i)) & 1);
    for (int b = 0; b < n; b++) for (int i = 0; i < 8; i++) raw[nr++] = (unsigned char)((d[b] >> (7 - i)) & 1);
    int crc = 0;
    for (int i = 0; i < nr; i++) { int nxt = raw[i] ^ ((crc >> 14) & 1); crc = (crc << 1) & 0x7FFF; if (nxt) crc ^= 0x4599; }
    for (int i = 0; i < 15; i++) raw[nr++] = (unsigned char)((crc >> (14 - i)) & 1);
    int run = 0, last = -1;
    for (int i = 0; i < nr; i++) {
        out[no++] = raw[i];
        if (raw[i] == last) run++; else { run = 1; last = raw[i]; }
        if (run == 5) { out[no++] = (unsigned char)(1 - raw[i]); last = 1 - raw[i]; run = 1; }
    }
    out[no++] = 1; out[no++] = 0; out[no++] = 1;
    for (int i = 0; i < 7 + 3; i++) out[no++] = 1;
    int cur = 1;
    f->ntg = 0;
    for (int i = 0; i < no; i++) if (out[i] != cur) { f->tg[f->ntg++] = i; cur = out[i]; }
    f->len = no;
}

static void canx_fd(struct canfr *f, unsigned id, const unsigned char *data, int n, double ratio)
{
    unsigned char raw[260], out[420], ph[420];
    int nr = 0, no = 0, ibrs, dlc = n <= 8 ? n : 9;                        /* 0 .. 8 bytes or 12 */
    raw[nr++] = 0;
    for (int i = 0; i < 11; i++) raw[nr++] = (unsigned char)((id >> (10 - i)) & 1);
    raw[nr++] = 0; raw[nr++] = 0; raw[nr++] = 1; raw[nr++] = 0;
    ibrs = nr;
    raw[nr++] = 1; raw[nr++] = 0;
    for (int i = 0; i < 4; i++) raw[nr++] = (unsigned char)((dlc >> (3 - i)) & 1);
    int nbytes = dlc <= 8 ? dlc : 12;
    for (int k = 0; k < nbytes; k++) for (int i = 0; i < 8; i++) raw[nr++] = (unsigned char)((data[k] >> (7 - i)) & 1);
    int run = 0, last = -1, nst = 0;
    for (int i = 0; i < nr; i++) {
        if (run == 5) { out[no] = (unsigned char)(1 - last); ph[no++] = i > ibrs ? 1 : 0; last = 1 - last; run = 1; nst++; }
        out[no] = raw[i]; ph[no++] = i < ibrs ? 0 : i == ibrs ? 2 : 1;
        run = raw[i] == last ? run + 1 : 1; last = raw[i];
    }
    unsigned crc = crc_fd_c(out, no, 17);
    int cnt = nst & 7, gray = cnt ^ (cnt >> 1), sc = (gray << 1) | (((gray >> 2) ^ (gray >> 1) ^ gray) & 1), prev = out[no - 1];
    int field[21];
    for (int i = 0; i < 4; i++) field[i] = (sc >> (3 - i)) & 1;
    for (int i = 0; i < 17; i++) field[4 + i] = (int)((crc >> (16 - i)) & 1);
    for (int i = 0; i < 21; i++) {
        if (i % 4 == 0) { out[no] = (unsigned char)(1 - prev); ph[no++] = 1; }
        out[no] = (unsigned char)field[i]; ph[no++] = 1; prev = field[i];
    }
    out[no] = 1; ph[no++] = 3;
    out[no] = 0; ph[no++] = 0; out[no] = 1; ph[no++] = 0;
    for (int i = 0; i < 7 + 3; i++) { out[no] = 1; ph[no++] = 0; }
    double t = 0, sp = 0.8, td = 1.0 / ratio;
    int cur = 1;
    f->ntg = 0;
    for (int i = 0; i < no; i++) {
        if (out[i] != cur) { f->tg[f->ntg++] = t; cur = out[i]; }
        t += ph[i] == 0 ? 1.0 : ph[i] == 1 ? td : ph[i] == 2 ? sp + (1 - sp) * td : sp * td + (1 - sp);
    }
    f->len = t;
}

static int can_nodes_level(const struct src *s, double t, int fd)       /* 1 = recessive */
{
    double u = t * s->f;                                              /* bit times */
    int lvl = 1;
    for (int j = 0; j < 7; j++) {
        double x = u - can_nodes[j].off, per = can_nodes[j].period;
        long n = (long)floor(x / per);
        if (n < 0) continue;
        double lu = x - n * per;
        struct canfr *f = &can_fr[fd][j];
        if (f->n != n + 1) {
            unsigned char d[16];
            can_node_data(j, n, d);
            if (fd) canx_fd(f, can_nodes[j].id, d, can_nodes[j].n >= 8 ? 12 : can_nodes[j].n, s->duty >= 1 && s->duty <= 20 ? s->duty : 2.0);
            else canx_classic(f, can_nodes[j].id, d, can_nodes[j].n);
            f->n = n + 1;
        }
        if (lu < 0 || lu >= f->len) continue;
        int k = 0;
        while (k < f->ntg && f->tg[k] <= lu) k++;
        if (k & 1) lvl = 0;
    }
    return lvl;
}

/* a text log, 8N1: the cycle number changes the values */
static unsigned char ut_bits[2200];
static int ut_n;
static long ut_cycle = -1;
static void uarttext_build(long cycle)
{
    char msg[96];
    int l = snprintf(msg, sizeof msg, "T=23.%d C  RH=41 %%\r\nVBAT=3.9%dV\tOK\r\n#%04ld\a\r\n", (int)(cycle % 10), (int)(cycle % 7), cycle % 10000);
    ut_n = 0;
    for (int i = 0; i < l && ut_n < 2100; i++) put_uart(ut_bits, &ut_n, (unsigned char)msg[i], 0);
    for (int i = 0; i < 24; i++) ut_bits[ut_n++] = 1;
    ut_cycle = cycle;
}

static void tog_prepare(int t, const struct src *s)
{
    struct tog *g = &tgs[t];
    g->n = 0; g->len = 1000;
    switch (t) {
    case S_OW: build_ow(g); break;
    case S_SPICLK: build_spi(g, 0, s->f > 0 ? s->f : 1e6); break;
    case S_SPI: build_spi(g, 1, s->f > 0 ? s->f : 1e6); break;
    case S_DMX: build_dmx(g); break;
    case S_WS: build_ws(g, (int)s->f, (int)s->duty); break;
    default: break;
    }
}

/* modulo that is never negative: a record can start before simulated time zero */
static double pmod(double x, double m)
{
    double r = fmod(x, m);
    if (r < 0) r += m;
    return r < m ? r : 0;                          /* r + m can round up to m; m = inf (frequency 0) means no period */
}

static double eval(const struct src *s, double t)
{
    double ph;
    switch (s->type) {
    case S_SINE: return s->off + s->amp * sin(6.283185307179586 * s->f * t);
    case S_SQUARE:
    case S_PWM:
        ph = pmod(t * s->f, 1.0);
        return s->off + (ph < s->duty ? s->amp : -s->amp);
    case S_SPIKY: {
        double sp = hash32((unsigned long long)(t * 1e8) ^ 0x5a5a5a5aULL) % 1500u == 0 ? 40.0 : 0.0;
        return s->off + s->amp * sin(6.283185307179586 * s->f * t) + sp;
    }
    case S_GLITCH: {
        double x = t * s->f, n = floor(x), ph = x - n;
        int spike = pmod(n, 16.0) == 5.0 && ph >= 0.7 && ph < 0.725;
        int runt = pmod(n, 16.0) == 11.0 && ph >= 0.7 && ph < 0.725;           /* half height: never reaches the high level */
        return s->off + ((ph < 0.5 || spike) ? s->amp : runt ? 0.0 : -s->amp);
    }
    case S_RARE: {
        double x = t * s->f, n = floor(x), ph = x - n, width = 0.5;
        int N = s->duty >= 1 ? (int)s->duty : 100, kind = (int)s->off;
        int ev = pmod(n, (double)N) == (double)(N / 2);
        if (ev && kind == 2) width = 0.8;
        if (ev && kind == 3) width = 0.1;
        int high = ph < width && !(ev && kind == 4);
        int spike = ev && kind == 0 && ph >= 0.7 && ph < 0.72, runt = ev && kind == 1 && ph >= 0.7 && ph < 0.72;
        return high || spike ? s->amp : runt ? 0.0 : -s->amp;
    }
    case S_PWMRAMP: {
        double x = t * s->f, n = floor(x);
        double duty = 0.01 + 0.98 * pmod(n, 100.0) / 99.0;
        return s->off + (x - n < duty ? s->amp : -s->amp);
    }
    case S_DC: return s->off;
    case S_NOISE: return s->off + s->amp * (((double)(hash32((unsigned long long)(t * 1e8)) & 0xffff) / 65535.0) - 0.5) * 2.0;
    case S_GAUSS:
    case S_FLICKER: {                        /* gaussian noise, sigma = amp (sum of 4 uniform values), unclipped like a real input */
        unsigned long long k = (unsigned long long)(t * 1e8);
        double a = 0;
        for (int i = 0; i < 4; i++) a += (double)(hash32(k * 4 + (unsigned)i) & 0xffff) / 65535.0;
        double kf = s->type == S_FLICKER ? 1.0 + 0.6 * sin(6.283185307179586 * 0.37 * t) : 1.0;     /* flicker: the noise breathes (+-60 %, 0.37 Hz) */
        return s->off + s->amp * kf * (a - 2.0) * 1.7320508;
    }
    case S_RINGING: {                      /* damped ringing after each edge of a square wave */
        double T = 1.0 / s->f, tt = pmod(t, T), half = T / 2;
        int hi = tt < half;
        double te = hi ? tt : tt - half;
        double step = 1.0 - exp(-te / 20e-6) * cos(6.283185307179586 * 200e3 * te);
        return s->off + s->amp * ((hi ? step : 1.0 - step) - 0.5);
    }
    case S_PROBE: {                        /* square wave; after every edge the level is (1 + 0.5 c exp(-t / 150 us)) x the final one: c > 0 overshoot and falling top, c < 0 rounded edge and rising top */
        double T = 1.0 / s->f, tt = pmod(t, T), half = T / 2;
        int hi = tt < half;
        double te = hi ? tt : tt - half;
        return s->off + (hi ? s->amp : -s->amp) * (1.0 + 0.5 * s->duty * exp(-te / 150e-6));
    }
    case S_CAN: {
        if (!can_n) can_build();
        int k = (int)pmod(t * s->f, (double)can_n);
        return s->off + (can_bits[k] ? s->amp : -s->amp);
    }
    case S_LIN: {
        if (!lin_n) lin_build();
        return s->off + (bits_level(lin_bits, lin_n, pmod(t * s->f, (double)lin_n)) ? s->amp : -s->amp);
    }
    case S_MODBUS: {
        if (!mb_n) mb_build();
        return s->off + (bits_level(mb_bits, mb_n, pmod(t * s->f, (double)mb_n)) ? s->amp : -s->amp);
    }
    case S_CANFD: {
        if (!fd_ntg) fd_build(s->duty >= 1 && s->duty <= 20 ? s->duty : 4.0);
        double u = pmod(t * s->f, fd_len);
        int k = 0;
        while (k < fd_ntg && fd_tg[k] <= u) k++;
        return s->off + ((1 ^ (k & 1)) ? s->amp : -s->amp);
    }
    case S_I2C: case S_I2CCLK: {
        if (!i2c_len) i2c_build();
        double u = pmod(t * s->f * 4.0, (double)i2c_len);
        const int *tg = s->type == S_I2C ? i2c_sda : i2c_scl;
        int n = s->type == S_I2C ? i2c_nsda : i2c_nscl, k = 0;
        while (k < n && tg[k] <= u) k++;
        return s->off + ((1 ^ (k & 1)) ? s->amp : -s->amp);
    }
    case S_CANNODES: case S_CANFDNODES: return s->off + (can_nodes_level(s, t, s->type == S_CANFDNODES) ? s->amp : -s->amp);
    case S_OW: case S_SPICLK: case S_SPI: case S_DMX: case S_WS: {
        const struct tog *g = &tgs[s->type];
        return s->off + (g->n ? tg_level(g, pmod(t * 1e6, g->len)) ? s->amp : -s->amp : s->amp);
    }
    case S_UARTTEXT: {
        double bit = 1.0 / s->f;
        if (ut_cycle < 0) uarttext_build(0);
        double ct = ut_n * bit;
        long cyc = (long)floor(t / ct);
        if (cyc != ut_cycle) uarttext_build(cyc < 0 ? 0 : cyc);
        int k = (int)(pmod(t, ct) / bit);
        return s->off + (ut_bits[k < ut_n ? k : ut_n - 1] ? s->amp : -s->amp);
    }
    case S_FILE: {
        int ch = s == &srcs[1] ? 1 : 0;
        long k = (long)(t * 1e9 / s->f + 0.5);
        return file_ok[ch] ? file_buf[ch][((k % 4064) + 4064) % 4064] : 0;
    }
    case S_UART: {
        double bit = 1.0 / s->f;
        int nb = (int)(sizeof uart_msg - 1) * 10;
        double frame = (nb + 16) * bit, tt = pmod(t, frame);
        int k = (int)(tt / bit);
        if (k >= nb) return s->off + s->amp;                          /* idle high */
        int byte = k / 10, bi = k % 10;
        int bitval = bi == 0 ? 0 : bi == 9 ? 1 : (uart_msg[byte] >> (bi - 1)) & 1;
        return s->off + (bitval ? s->amp : -s->amp);
    }
    }
    return 0;
}

/* Vertical stage: the samples follow the analog registers like the real stage.
 * gain: VGA code (reg 0x41, target 0x200 CH1 / 0x400 CH2) over the divider (reg 0x40 bit 0x20 / 0x1000: 1:27.4, section 2.4), relative to the
 *   default state (code 12, no divider = range 5, gain 1): a source is the signal at the default range, so range 4 (code 24) doubles its
 *   counts, range 7 (code 65 + divider) gives 0.198 of them. Codes with bit 7 set carry an extra factor 7.1 (range-select MSB of codes 213 and 162).
 * coupling: reg 0x40 DC bit and bit B per channel: DC = signal, AC = signal without its offset parameter, GND = zero.
 * position: DAC pair (reg 0x24 CH1, 0x20 CH2): counts = (code - zero) / (K x factor), with zero and factor from the calibration file chk1kb
 *   (os_ui_path(6)) for the range of the gain code; 29300 and 1.0 without the file. Before any write the stage is in the default state. */
static const unsigned char vga_codes[11] = {213, 162, 121, 60, 24, 12, 6, 65, 33, 16, 7};
static const int vmove_k[11] = {1, 2, 4, 8, 20, 40, 80, 8, 16, 32, 80};
static unsigned vga_code[2] = {12, 12};
static int div25[2], couple_mode[2], dac_known[2];
static unsigned dac_code[2];
static double v_gain[2] = {1.0, 1.0}, v_shift[2];

static int vb_of_code(unsigned code) { for (int i = 0; i < 11; i++) if (vga_codes[i] == code) return i; return 5; }

static void vert_recalc(int ch)
{
    unsigned c = vga_code[ch];
    double geff = (double)(c & 0x7f) * ((c & 0x80) ? 7.1 : 1.0);
    /* raw counts = calibrated counts x 1024 / zoomFactorM1k (calibration file at 0x899c, 1024 without a plausible table) */
    double zoom = 1024.0;
    {
        unsigned char zb[88];
        int ok = os_read_at(os_ui_path(6), 0x899c, zb, sizeof zb) == (long)sizeof zb;
        unsigned z[22];
        for (int i = 0; ok && i < 22; i++) { z[i] = (unsigned)zb[4 * i] | (unsigned)zb[4 * i + 1] << 8 | (unsigned)zb[4 * i + 2] << 16 | (unsigned)zb[4 * i + 3] << 24; if (z[i] < 900 || z[i] > 1200) ok = 0; }
        if (ok) zoom = z[ch * 11 + vb_of_code(c)];
    }
    v_gain[ch] = geff / (div25[ch] ? 27.4 : 1.0) / 12.0 * 1024.0 / zoom;
    v_shift[ch] = 0;
    if (dac_known[ch]) {
        int vb = vb_of_code(c);
        double zero = 29300.0, fact = 1.0;
        unsigned char b[8];
        if (os_read_at(os_ui_path(6), 0x8894 + (unsigned)(ch * 11 + vb) * 8, b, 8) == 8) {
            int z = (int)((unsigned)b[0] | (unsigned)b[1] << 8 | (unsigned)b[2] << 16 | (unsigned)b[3] << 24);
            unsigned fb = (unsigned)b[4] | (unsigned)b[5] << 8 | (unsigned)b[6] << 16 | (unsigned)b[7] << 24;
            float f;
            memcpy(&f, &fb, 4);
            if (z > 20000 && z < 40000 && f > 0.1f && f < 10.0f) { zero = z; fact = f; }
        }
        v_shift[ch] = ((double)dac_code[ch] - zero) / ((double)vmove_k[vb] * fact) * 1024.0 / zoom;
    }
}

static int sample_at(const struct src *s, long long t_ns)
{
    int ch = s == &srcs[1] ? 1 : 0;
    double v = eval(s, (double)t_ns * 1e-9);
    if (couple_mode[ch] == 2) v = 0;
    else if (couple_mode[ch] == 1) v -= s->off;
    v = v * v_gain[ch] + v_shift[ch];
    long r = lround(v);
    if (r < -127) r = -127;
    if (r > 126) r = 126;
    return (int)r;
}

/* state */
static unsigned short wr_shadow[0x50];            /* last written value of each register */
static volatile unsigned short *shadow_map;
static unsigned long long t_base_us;

enum { A_IDLE, A_ARMED, A_DONE };
static struct {
    int state;
    unsigned long long arm_ns, scan_ns, trig_ns, done_ns;
    int have_trig, sig_trig, sstate;
    unsigned long long period_ns, pre_ns, acq_ns, step_ns;
    int slope, autotrig;
    int ttype, tneg, twhen;                           /* trigger unit: reg 0x00 bits 2..0, 4, 6..5 (0 edge, 1 pulse, 4 overtime) */
    unsigned long long tt, tlo, thi;                  /* time registers in ticks: T (0x04/05), 0.95 T (0x08/09), 1.05 T (0x06/07) */
    int pst, pvalid;                                  /* pulse / overtime scan: level state of CH1 (-1 unknown), start time valid */
    unsigned long long pt0;                           /* start of the current state */
    double level;
    int hyst;
    int data_ok;
    unsigned short word[4][GROUPS];
    unsigned rp[4];
    unsigned key_q[512], key_n;
    unsigned long long key_t[512];                    /* time stamps (os_now_us) of the codes in the queue */
} A;

unsigned long long sim_key_stamp;            /* host: arrival time of the code last returned by register 0x0e (latency statistics of main.c) */

#define AUTO_NS 100000000ULL                 /* auto trigger forces a record 100 ms after arming (assumption) */

static unsigned long long now_ns(void) { return (os_now_us() - t_base_us) * 1000ULL; }
static unsigned rd_shadow(unsigned r) { return shadow_map ? shadow_map[r] : wr_shadow[r]; }

unsigned sim_fpga_version = 0x8103;

int sim_init(const char *s1, const char *s2)
{
    const char *fv = getenv("OTD_FPGA_VERSION");
    if (fv && *fv) sim_fpga_version = (unsigned)strtoul(fv, 0, 16) & 0xffffu;
    static const struct src d1 = {S_SINE, 10000, 75, 0, 0.5}, d2 = {S_SQUARE, 1000, 60, 0, 0.5};
    int bad = parse_src(&srcs[0], s1, &d1);
    if (s2 && (!strcmp(s2, "same") || !strcmp(s2, "="))) srcs[1] = srcs[0];     /* CH2 carries the same signal (same rate) as CH1 */
    else bad |= parse_src(&srcs[1], s2, &d2);
    shadow_map = os_mmap_fpga();
    t_base_us = os_now_us();
    memset(&A, 0, sizeof A);
    return bad;
}

/* host command 0x69: change the signal source of a channel at run time */
int sim_set_src(int ch, const char *spec)
{
    struct src n;
    static const struct src d = {S_SINE, 10000, 75, 0, 0.5};
    if (ch < 0 || ch > 1) return -1;
    if (spec && (!strcmp(spec, "same") || !strcmp(spec, "="))) { srcs[ch] = srcs[1 - ch]; return 0; }
    if (parse_src(&n, spec, &d)) return -1;
    srcs[ch] = n;
    return 0;
}

unsigned sim_shadow(unsigned reg) { return reg < 0x50 ? wr_shadow[reg] : 0; }

void sim_key(unsigned code)
{
    if (A.key_n < 512) { A.key_t[A.key_n] = os_now_us(); A.key_q[A.key_n++] = code; }
}

static void arm(void)
{
    unsigned long long n = (rd_shadow(0x02) | ((unsigned long long)rd_shadow(0x03) << 16)) + 1;
    A.period_ns = n * 10;
    A.pre_ns = (rd_shadow(0x0d) | ((unsigned long long)rd_shadow(0x0e) << 16) | ((unsigned long long)rd_shadow(0x0f) << 32)) * 10;
    A.acq_ns = (rd_shadow(0x13) | ((unsigned long long)rd_shadow(0x14) << 16) | ((unsigned long long)rd_shadow(0x15) << 32)) * 10;
    A.slope = (rd_shadow(0x00) >> 3) & 1;
    A.ttype = rd_shadow(0x00) & 7;
    if (A.ttype != 1 && A.ttype != 4) A.ttype = 0;     /* video, slope, force: not simulated, treated as edge */
    A.tneg = (rd_shadow(0x00) >> 4) & 1;
    A.twhen = (rd_shadow(0x00) >> 5) & 3;
    A.tt = rd_shadow(0x04) | ((unsigned long long)rd_shadow(0x05) << 16);
    A.thi = rd_shadow(0x06) | ((unsigned long long)rd_shadow(0x07) << 16);
    A.tlo = rd_shadow(0x08) | ((unsigned long long)rd_shadow(0x09) << 16);
    A.pst = -1; A.pvalid = 0; A.pt0 = 0;
    A.autotrig = rd_shadow(0x2e) & 1;
    A.level = -5.0 - ((double)rd_shadow(0x18) - 19347.0) / 70.0;
    A.hyst = rd_shadow(0x22) < 0x4000 ? 14 : 2;       /* weak sensitivity DAC: wide hysteresis (value 0x39c0) */
    unsigned long long min_step = A.ttype ? 100 : 500;   /* pulses are narrow: scan finer */
    A.step_ns = A.period_ns >= min_step ? A.period_ns : A.period_ns * ((min_step + A.period_ns - 1) / A.period_ns);
    A.arm_ns = now_ns();
    unsigned long long armed_ns = A.arm_ns + A.pre_ns;
    A.scan_ns = (armed_ns + A.period_ns - 1) / A.period_ns * A.period_ns;
    A.sstate = -1; A.have_trig = 0; A.sig_trig = 0; A.data_ok = 0;
    for (int i = 0; i < 4; i++) A.rp[i] = 0;
    A.state = A_ARMED;
}

/* Schmitt trigger on CH1: returns 1 when the selected edge fires with this sample */
static int schmitt(int *st, int v)
{
    double hi = A.level + A.hyst / 2.0, lo = A.level - A.hyst / 2.0;
    int fire = 0;
    if (v >= hi) { if (*st == 0 && A.slope == 0) fire = 1; *st = 1; }
    else if (v <= lo) { if (*st == 1 && A.slope == 1) fire = 1; *st = 0; }
    return fire;
}

/* hysteresis state of CH1 (1 above the level, 0 below), st = previous state or -1 */
static int hyst_state(int st, int v)
{
    double hi = A.level + A.hyst / 2.0, lo = A.level - A.hyst / 2.0;
    if (v >= hi) return 1;
    if (v <= lo) return 0;
    return st >= 0 ? st : (v >= A.level);
}

static int pulse_match(unsigned long long w_ns)
{
    unsigned long long w = w_ns / 10;                  /* ticks of 10 ns */
    switch (A.twhen) {
    case 0: return w >= A.tlo && w <= A.thi;
    case 1: return w < A.tlo || w > A.thi;
    case 2: return w > A.tt;
    default: return w < A.tt;
    }
}

static void fire(unsigned long long t)
{
    A.trig_ns = t; A.have_trig = 1; A.sig_trig = 1; A.done_ns = t + A.acq_ns;
}

/* Pulse trigger: fires at the end of a pulse (of the selected polarity) whose width meets the condition; the
 * qualifying pulse ends at the trigger point. Overtime: fires T after the signal went to the selected level
 * (neg 0: high) and stayed there. t = sample time (on the period grid); returns 1 when it fired. */
static int scan_pulse(unsigned long long t, int v)
{
    int ns = hyst_state(A.pst, v);
    unsigned long long te = t;
    if (A.pst < 0) { A.pst = ns; A.pt0 = t; A.pvalid = A.ttype == 4; return 0; }
    int changed = ns != A.pst;
    if (changed) {                                     /* first sample of the new level, searched on the period grid */
        int st = A.pst;
        unsigned long long from = t >= A.step_ns ? t - A.step_ns + A.period_ns : A.period_ns;
        for (unsigned long long tt = from; tt <= t; tt += A.period_ns) {
            int s2 = hyst_state(st, sample_at(&srcs[0], (long long)tt));
            if (s2 != st) { te = tt; break; }
        }
    }
    int target = A.tneg ? 0 : 1;                       /* level that is measured */
    if (A.ttype == 4) {
        if (A.pst == target) {
            unsigned long long end = changed ? te : t, T = A.tt * 10;
            if (A.pvalid && end - A.pt0 >= T) {
                unsigned long long tf = (A.pt0 + T + A.period_ns - 1) / A.period_ns * A.period_ns;
                fire(tf);
                return 1;
            }
        }
    } else if (changed && A.pvalid && A.pst == target && pulse_match(te - A.pt0)) {
        fire(te);
        return 1;
    }
    if (changed) { A.pst = ns; A.pt0 = te; A.pvalid = 1; }
    return 0;
}

static void update(void)
{
    if (A.state != A_ARMED) return;
    unsigned long long now = now_ns();
    unsigned long long armed_ns = A.arm_ns + A.pre_ns;
    if (now < armed_ns) return;
    if (!A.have_trig) {
        unsigned long long grid_now = now / A.period_ns * A.period_ns;
        const unsigned long long cap = 40000;
        if (grid_now > A.scan_ns && (grid_now - A.scan_ns) / A.step_ns > cap) { A.scan_ns = grid_now - cap * A.step_ns; A.sstate = -1; A.pst = -1; A.pvalid = 0; }
        while (A.scan_ns <= grid_now) {
            int st0 = A.sstate;
            int v = sample_at(&srcs[0], (long long)A.scan_ns);
            if (A.ttype) {
                if (scan_pulse(A.scan_ns, v)) break;
                A.scan_ns += A.step_ns;
                continue;
            }
            if (schmitt(&A.sstate, v)) {
                unsigned long long t0 = A.scan_ns >= A.step_ns ? A.scan_ns - A.step_ns : 0;
                int st = st0;
                for (unsigned long long t = t0 + A.period_ns; t <= A.scan_ns; t += A.period_ns) {
                    if (schmitt(&st, sample_at(&srcs[0], (long long)t))) { A.trig_ns = t; break; }
                }
                A.have_trig = 1; A.sig_trig = 1;
                A.done_ns = A.trig_ns + A.acq_ns;
                break;
            }
            A.scan_ns += A.step_ns;
        }
        if (!A.have_trig && A.autotrig && now >= armed_ns + AUTO_NS) {
            A.trig_ns = (armed_ns + AUTO_NS) / A.period_ns * A.period_ns;
            A.have_trig = 1; A.sig_trig = 0;
            A.done_ns = A.trig_ns + A.acq_ns;
        }
    }
    if (A.have_trig && now >= A.done_ns) A.state = A_DONE;
}

static void build_data(void)
{
    if (A.data_ok) return;
    for (int g = 0; g < GROUPS; g++) {
        int v[2][4];
        for (int c = 0; c < 2; c++)
            for (int j = 0; j < 4; j++) {
                long long k = 4 * g + j;
                long long t = (long long)A.trig_ns + (k - CENTER) * (long long)A.period_ns;
                v[c][j] = sample_at(&srcs[c], t);
            }
        /* inverse of the decoding in hw_read_record: ch0 bytes = v + 128 + 1, ch1 bytes = v + 128 - 1 */
        #define B0(x) ((unsigned)((x) + 129) & 0xff)
        #define B1(x) ((unsigned)((x) + 127) & 0xff)
        A.word[0][g] = (unsigned short)(B0(v[0][3]) | (B0(v[0][0]) << 8));
        A.word[2][g] = (unsigned short)(B0(v[0][1]) | (B0(v[0][2]) << 8));
        A.word[1][g] = (unsigned short)(B1(v[1][3]) | (B1(v[1][0]) << 8));
        A.word[3][g] = (unsigned short)(B1(v[1][1]) | (B1(v[1][2]) << 8));
    }
    A.data_ok = 1;
}

unsigned sim_rd(unsigned reg)
{
    update();
    switch (reg) {
    case 0: case 1: case 2: case 3:
        if (A.state != A_DONE) return 0;
        build_data();
        return A.rp[reg] < GROUPS ? A.word[reg][A.rp[reg]++] : 0;
    case 0x06: return A.state == A_DONE ? GROUPS : 0;
    case 0x0a: return 0;                                    /* TDC */
    case 0x0d: {
        unsigned s = 0;
        if (A.state == A_DONE) s = 0x01 | 0x04 | (A.sig_trig ? 0x40 : 0);
        else if (A.state == A_ARMED) s = now_ns() >= A.arm_ns + A.pre_ns ? 0x10 : 0x08;
        if (A.key_n) s |= 0x20;
        return s;
    }
    case 0x0e: {
        if (!A.key_n) return 0;
        unsigned k = A.key_q[0];
        sim_key_stamp = A.key_t[0];
        memmove(A.key_t, A.key_t + 1, (A.key_n - 1) * sizeof *A.key_t);
        memmove(A.key_q, A.key_q + 1, (A.key_n - 1) * sizeof *A.key_q);
        A.key_n--;
        return k;
    }
    case 0x13: return sim_fpga_version;                     /* FPGA version (tests: $OTD_FPGA_VERSION, hex) */
    case 0x14: return rd_shadow(0x13);                      /* samples after the trigger: the programmed count (d = 0) */
    case 0x15: return rd_shadow(0x14);
    default: return 0;
    }
}

void sim_wr(unsigned reg, unsigned val)
{
    if (reg >= 0x50) return;
    if (reg == 0x2d) {
        if (val & 2) arm();
        return;
    }
    wr_shadow[reg] = (unsigned short)val;
    if (shadow_map) shadow_map[reg] = (unsigned short)val;
    if (reg == 0x41) {                                 /* VGA code: target bits 8..10 (0x200 CH1, 0x400 CH2) */
        unsigned t = (val >> 8) & 7;
        if (t == 2 || t == 4) { int ch = t == 4; vga_code[ch] = val & 0xff; vert_recalc(ch); A.data_ok = 0; }
        else if (t == 1) {                             /* key LEDs (led.c): logged in $OTD_TMP/led.log as "ms mask" when the mask changes */
            static int last = -1;
            if ((int)(val & 0xff) != last) {
                last = (int)(val & 0xff);
                const char *d = getenv("OTD_TMP");
                char path[300];
                snprintf(path, sizeof path, "%s/led.log", d ? d : ".");
                FILE *f = fopen(path, "a");
                if (f) { fprintf(f, "%u %u\n", os_now_ms(), val & 0xff); fclose(f); }
            }
        }
    } else if (reg == 0x40) {                          /* relays: divider and coupling bits per channel */
        static const unsigned dv[2] = {0x0020, 0x1000}, cb[2] = {0x0004, 0x0400}, cdc[2] = {0x0080, 0x4000};
        for (int ch = 0; ch < 2; ch++) {
            div25[ch] = (val & dv[ch]) != 0;
            couple_mode[ch] = (val & cdc[ch]) ? 0 : (val & cb[ch]) ? 1 : 2;
            vert_recalc(ch);
        }
        A.data_ok = 0;
    } else if (reg == 0x24 || reg == 0x20) {           /* position DAC data word (the command word follows) */
        int ch = reg == 0x20;
        dac_code[ch] = val; dac_known[ch] = 1; vert_recalc(ch); A.data_ok = 0;
    }
}

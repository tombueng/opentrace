/* ownd: our own service on the scope's USB gadget port (/dev/ttyGS0).
 *
 * It speaks the same framing as the original program, so the existing host tools keep working, and it adds
 * a fast file upload:
 *
 *   frame:  [head 0x53 'S' | 0x43 'C'] [len lo] [len hi] [cmd] [payload ...] [sum8]
 *           len = 1 (cmd) + payload bytes + 1 (sum); the frame is len + 3 bytes; sum8 = sum of all bytes before it.
 *           replies use cmd | 0x80 and the same head.
 *   S 0x00  echo: payload is sent back unchanged
 *   S 0x10  read file: payload 00 <path>; replies S 0x90 [01 data (10208 B chunks)]... then S 0x90 [02 sum8 of the file]
 *   C 0x11  shell: payload is a command line; reply C 0x91 with its output (stdout and stderr, at most 60000 B)
 *   C 0x50  write file: payload 00 <path> | 01 <data> | 02 <sum8 of all data>; reply C 0xD0 (empty = ok, [1] = error)
 *   C 0x7e  quit (after the reply)
 *   C 0x60  write FPGA registers: payload = records of 4 bytes [op, reg, lo, hi]; op 0 = write 16 bit value,
 *           op 1 = sleep (value in units of 10 us). Only digital acquisition / trigger registers are allowed
 *           (see allowed_write); the relays, gains and position DACs (0x16..0x17, 0x1c..0x21, 0x24, 0x25,
 *           0x40..0x44) cannot be reached from outside. Reply C 0xE0: [0] ok | [1, index of the refused record]
 *   C 0x61  read FPGA registers: payload [first, count]; reply C 0xE1 with count 16-bit values (little endian).
 *           The FIFO (0..3) and the key register (0x0e) are refused because reading them consumes data.
 *   C 0x62  acquire one record: payload [delay_us u32, timeout_ms u16]; reply C 0xE2:
 *           [status 0 ok | 1 timeout][status reg u16][count u16][void u16][tdc u8][cnt after trigger u32] then
 *           4064 signed samples of channel 1 and 4064 of channel 2 (both channels on, 4k record)
 *
 * No C library. Build with `make -C target`. Run it only after the original program has been stopped. */
#define SYS_exit 1
#define SYS_fork 2
#define SYS_read 3
#define SYS_write 4
#define SYS_open 5
#define SYS_close 6
#define SYS_execve 11
#define SYS_dup2 63
#define SYS_ioctl 54
#define SYS_wait4 114

#define BUF_SIZE 65600
#define OUT_PATH "/tmp/ownd.out"

static long sys(long n, long a, long b, long c, long d)
{
    register long r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c, r3 __asm__("r3") = d;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r7) : "memory");
    return r0;
}

int raise(int sig) { (void)sig; return 0; }

static unsigned char in[BUF_SIZE], out[BUF_SIZE], cmdline[4096];
static volatile unsigned short *fr;
static volatile unsigned char *fbm;  /* frame buffer /dev/fb0 (800x480 RGB565), 0 if not mapped */
#define FB_BYTES (800 * 480 * 2)
#define GROUPS 1016
#define NSAMP (GROUPS * 4)
static signed char samples[2][NSAMP];
static long tty;
static char **envp;
static long wfd = -1;
static unsigned wsum;

static void logline(const char *tag, int a, int b, int c)
{
    static unsigned char l[64];
    int n = 0;
    while (*tag) l[n++] = (unsigned char)*tag++;
    int v[3] = {a, b, c};
    for (int k = 0; k < 3; k++) {
        l[n++] = ' ';
        for (int sft = 12; sft >= 0; sft -= 4) l[n++] = (unsigned char)"0123456789abcdef"[(v[k] >> sft) & 15];
    }
    l[n++] = '\n';
    long fd = sys(SYS_open, (long)"/tmp/ownd.log", 0x441 /* O_WRONLY|O_CREAT|O_APPEND */, 0644, 0);
    if (fd >= 0) { sys(SYS_write, fd, (long)l, n, 0); sys(SYS_close, fd, 0, 0, 0); }
}

static void write_all(long fd, const unsigned char *p, long n)
{
    while (n > 0) {
        long w = sys(SYS_write, fd, (long)p, n, 0);
        if (w <= 0) { if (w == -4) continue; return; }   /* -EINTR: retry */
        p += w; n -= w;
    }
}

static void reply(unsigned head, unsigned cmd, const unsigned char *payload, int n)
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
    write_all(tty, out, 5 + n);
}

static long open_tty(void)
{
    long fd = sys(SYS_open, (long)"/dev/ttyGS0", 2 /* O_RDWR */, 0, 0);
    if (fd < 0) return fd;
    /* The kernel has a private ioctl on the gadget tty, called right after open; without it every answer is held back until the next request. */
    sys(SYS_ioctl, fd, 0x8e03, 0, 0);
    static unsigned char t[36];
    sys(SYS_ioctl, fd, 0x5401 /* TCGETS */, (long)t, 0);
    for (int i = 0; i < 4; i++) { t[i] = 0; t[4 + i] = 0; t[12 + i] = 0; }
    t[8] = 0x30 | 0x80; t[9] = 0x08; t[10] = 0; t[11] = 0;   /* cflag: CS8 (0x30) | CREAD (0x80) | CLOCAL (0x800) */
    t[17 + 5] = 0;
    t[17 + 6] = 0;                                           /* VMIN 0 + VTIME 0: read() returns at once, we poll */
    sys(SYS_ioctl, fd, 0x5402 /* TCSETS */, (long)t, 0);
    return fd;
}

static void do_read_file(const unsigned char *payload, int n)
{
    static unsigned char path[1024], chunk[1 + 10208];
    int pl = n > 1 ? n - 1 : 0;
    if (pl > 1023) pl = 1023;
    for (int i = 0; i < pl; i++) path[i] = payload[1 + i];
    path[pl] = 0;
    long fd = sys(SYS_open, (long)path, 0, 0, 0);
    unsigned char sum = 0;
    if (fd >= 0) {
        for (;;) {
            long r = sys(SYS_read, fd, (long)(chunk + 1), 10208, 0);
            if (r <= 0) break;
            chunk[0] = 1;
            for (long i = 0; i < r; i++) sum = (unsigned char)(sum + chunk[1 + i]);
            reply(0x53, 0x10, chunk, (int)r + 1);
        }
        sys(SYS_close, fd, 0, 0, 0);
    }
    unsigned char end[2] = {2, sum};
    reply(0x53, 0x10, end, 2);
}

static void usleep_(unsigned us);
static unsigned now_ms(void);

static void do_shell(const unsigned char *payload, int n)
{
    if (n > 4095) n = 4095;
    for (int i = 0; i < n; i++) cmdline[i] = payload[i];
    cmdline[n] = 0;
    long pid = sys(SYS_fork, 0, 0, 0, 0);
    if (pid == 0) {
        long fd = sys(SYS_open, (long)OUT_PATH, 0x241 /* O_WRONLY|O_CREAT|O_TRUNC */, 0644, 0);
        if (fd >= 0) { sys(SYS_dup2, fd, 1, 0, 0); sys(SYS_dup2, fd, 2, 0, 0); }
        char *argv[4] = {(char *)"sh", (char *)"-c", (char *)cmdline, 0};
        sys(SYS_execve, (long)"/bin/sh", (long)argv, (long)envp, 0);
        sys(SYS_exit, 127, 0, 0, 0);
    }
    int status = 0, timed_out = 0;
    if (pid > 0) {
        /* never block on the child: poll with WNOHANG, kill it after 6 s, give up on it after 1 s more */
        unsigned t0 = now_ms();
        for (;;) {
            long r = sys(SYS_wait4, pid, (long)&status, 1 /* WNOHANG */, 0);
            if (r == pid || r < 0) break;
            unsigned dt = now_ms() - t0;
            if (dt > 6000 && !timed_out) { sys(37 /* kill */, pid, 9, 0, 0); timed_out = 1; }
            if (dt > 7000) break;
            usleep_(2000);
        }
    }
    static unsigned char res[60000];
    long fd = sys(SYS_open, (long)OUT_PATH, 0, 0, 0);
    long got = 0;
    if (fd >= 0) {
        for (;;) {
            long r = sys(SYS_read, fd, (long)(res + got), 60000 - got, 0);
            if (r <= 0) break;
            got += r;
        }
        sys(SYS_close, fd, 0, 0, 0);
    }
    if (timed_out && got < 59900) { const char *m = "\n[ownd: command killed after timeout]\n"; while (*m) res[got++] = (unsigned char)*m++; }
    reply(0x43, 0x11, res, (int)got);
}

static void do_write_file(const unsigned char *payload, int n)
{
    static unsigned char path[1024];
    unsigned sub = n > 0 ? payload[0] : 9;
    int ok = 1;
    if (sub == 0) {
        if (wfd >= 0) sys(SYS_close, wfd, 0, 0, 0);
        int pl = n - 1 > 1023 ? 1023 : n - 1;
        for (int i = 0; i < pl; i++) path[i] = payload[1 + i];
        path[pl < 0 ? 0 : pl] = 0;
        wfd = sys(SYS_open, (long)path, 0x241, 0755, 0);
        wsum = 0;
        ok = wfd >= 0;
    } else if (sub == 1 && wfd >= 0) {
        for (int i = 1; i < n; i++) wsum += payload[i];
        write_all(wfd, payload + 1, n - 1);
    } else if (sub == 2 && wfd >= 0) {
        sys(SYS_close, wfd, 0, 0, 0);
        wfd = -1;
        ok = n > 1 && payload[1] == (wsum & 255);
    } else ok = 0;
    unsigned char err = 1;
    reply(0x43, 0x50, &err, ok ? 0 : 1);
}

static long sys6(long n, long a, long b, long c, long d, long e, long f)
{
    register long r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c;
    register long r3 __asm__("r3") = d, r4 __asm__("r4") = e, r5 __asm__("r5") = f;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7) : "memory");
    return r0;
}

static void usleep_(unsigned us)
{
    long ts[2] = {(long)(us / 1000000), (long)(us % 1000000) * 1000};
    sys(162 /* nanosleep */, (long)ts, 0, 0, 0);
}

static unsigned now_ms(void)
{
    long t[2];
    sys(263 /* clock_gettime */, 1, (long)t, 0, 0);
    return (unsigned)t[0] * 1000u + (unsigned)t[1] / 1000000u;
}

static int allowed_write(unsigned reg)
{
    if (reg <= 0x15) return 1;
    if (reg == 0x18 || reg == 0x19) return 1;
    if (reg == 0x1a || reg == 0x1b) return 1;
    if (reg == 0x22 || reg == 0x23) return 1;
    if (reg >= 0x2b && reg <= 0x2e) return 1;
    return 0;                                                /* analogue front end: not from outside */
}

static void do_write_regs(const unsigned char *p, int n)
{
    unsigned char res[2] = {0, 0};
    if (!fr) { res[0] = 3; reply(0x43, 0x60, res, 1); return; }
    for (int i = 0; i + 4 <= n; i += 4) {
        unsigned op = p[i], reg = p[i + 1], val = p[i + 2] | (p[i + 3] << 8);
        if (op == 0 && allowed_write(reg)) fr[reg] = (unsigned short)val;
        else if (op == 1) usleep_(val * 10u);
        else { res[0] = 1; res[1] = (unsigned char)(i / 4); reply(0x43, 0x60, res, 2); return; }
    }
    reply(0x43, 0x60, res, 1);
}

static void do_read_regs(const unsigned char *p, int n)
{
    static unsigned char res[256];
    unsigned first = n > 0 ? p[0] : 0, count = n > 1 ? p[1] : 0;
    if (!fr || count > 100 || first + count > 0x50) { reply(0x43, 0x61, res, 0); return; }
    for (unsigned i = 0; i < count; i++) {
        unsigned reg = first + i, v = 0;
        if (reg > 3 && reg != 0x0e) v = fr[reg];             /* FIFO and key register are never read here */
        res[2 * i] = (unsigned char)(v & 255);
        res[2 * i + 1] = (unsigned char)(v >> 8);
    }
    reply(0x43, 0x61, res, (int)count * 2);
}

static void clear_fifo(void) { fr[0x2d] = 2; fr[0x2d] = 0; }

static void read_fifo(unsigned *pcount, unsigned *pvoid)
{
    static const signed char adc[8] = {-1, 1, -1, 1, -1, 1, -1, 1};
    unsigned count = fr[0x06] & 0x7fff;
    unsigned void_groups = count > GROUPS ? count - GROUPS : 0;
    for (unsigned g = 0; g < void_groups; g++) { (void)fr[0]; (void)fr[1]; (void)fr[2]; (void)fr[3]; }
    for (int i = 0; i < GROUPS; i++) {
        unsigned w0 = fr[0], w2 = fr[2], w1 = fr[1], w3 = fr[3];
        samples[0][4 * i + 3] = (signed char)((w0 & 0xff) + adc[0] - 128);
        samples[0][4 * i + 0] = (signed char)((w0 >> 8) + adc[2] - 128);
        samples[0][4 * i + 1] = (signed char)((w2 & 0xff) + adc[4] - 128);
        samples[0][4 * i + 2] = (signed char)((w2 >> 8) + adc[6] - 128);
        samples[1][4 * i + 3] = (signed char)((w1 & 0xff) + adc[1] - 128);
        samples[1][4 * i + 0] = (signed char)((w1 >> 8) + adc[3] - 128);
        samples[1][4 * i + 1] = (signed char)((w3 & 0xff) + adc[5] - 128);
        samples[1][4 * i + 2] = (signed char)((w3 >> 8) + adc[7] - 128);
    }
    *pcount = count; *pvoid = void_groups;
}

static void do_acquire(const unsigned char *p, int n)
{
    static unsigned char res[16 + 2 * NSAMP];
    unsigned delay_us = n >= 4 ? (unsigned)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24)) : 0;
    unsigned timeout_ms = n >= 6 ? (unsigned)(p[4] | (p[5] << 8)) : 3000;
    if (!fr) { res[0] = 3; reply(0x43, 0x62, res, 1); return; }
    clear_fifo();
    unsigned t0 = now_ms();
    while (!(fr[0x0d] & 1)) {
        if (now_ms() - t0 > timeout_ms) {
            res[0] = 1; res[1] = (unsigned char)(fr[0x0d] & 255); res[2] = (unsigned char)(fr[0x0d] >> 8);
            reply(0x43, 0x62, res, 3);
            return;
        }
    }
    if (delay_us) usleep_(delay_us);
    unsigned count, void_groups;
    read_fifo(&count, &void_groups);
    unsigned tdc = fr[0x0a] & 0x3f;
    unsigned cnt = fr[0x14] | ((unsigned)fr[0x15] << 16);
    unsigned status = fr[0x0d];
    clear_fifo();
    res[0] = 0; res[1] = (unsigned char)(status & 255); res[2] = (unsigned char)(status >> 8);
    res[3] = (unsigned char)(count & 255); res[4] = (unsigned char)(count >> 8);
    res[5] = (unsigned char)(void_groups & 255); res[6] = (unsigned char)(void_groups >> 8);
    res[7] = (unsigned char)tdc;
    res[8] = (unsigned char)cnt; res[9] = (unsigned char)(cnt >> 8); res[10] = (unsigned char)(cnt >> 16); res[11] = (unsigned char)(cnt >> 24);
    for (int i = 0; i < NSAMP; i++) { res[12 + i] = (unsigned char)samples[0][i]; res[12 + NSAMP + i] = (unsigned char)samples[1][i]; }
    reply(0x43, 0x62, res, 12 + 2 * NSAMP);
}

static unsigned now_us(void)
{
    long t[2];
    sys(263 /* clock_gettime */, 1, (long)t, 0, 0);
    return (unsigned)t[0] * 1000000u + (unsigned)t[1] / 1000u;
}

/* 0x63 bench: [n u16] n records back to back without sending anything; reply: ok u16, timeouts u16, total_us, wait_us, read_us */
static void do_bench(const unsigned char *p, int n)
{
    unsigned char res[16];
    unsigned cnt = n >= 2 ? (unsigned)(p[0] | (p[1] << 8)) : 100, ok = 0, to = 0, wait = 0, rd = 0;
    unsigned t_all = now_us();
    for (unsigned k = 0; fr && k < cnt; k++) {
        unsigned t0 = now_us();
        clear_fifo();
        int done = 0;
        while (now_us() - t0 < 1000000u) if (fr[0x0d] & 1) { done = 1; break; }
        unsigned t1 = now_us();
        wait += t1 - t0;
        if (!done) { to++; continue; }
        unsigned c, v;
        read_fifo(&c, &v);
        rd += now_us() - t1;
        ok++;
    }
    unsigned tot = now_us() - t_all;
    res[0] = (unsigned char)ok; res[1] = (unsigned char)(ok >> 8); res[2] = (unsigned char)to; res[3] = (unsigned char)(to >> 8);
    for (int i = 0; i < 4; i++) { res[4 + i] = (unsigned char)(tot >> (8 * i)); res[8 + i] = (unsigned char)(wait >> (8 * i)); res[12 + i] = (unsigned char)(rd >> (8 * i)); }
    reply(0x43, 0x63, res, 16);
}

/* 0x64 stream: [n u16][size u16] n frames of size payload bytes, sent back to back (pure USB test) */
static void do_stream(const unsigned char *p, int n)
{
    unsigned cnt = n >= 2 ? (unsigned)(p[0] | (p[1] << 8)) : 100;
    unsigned size = n >= 4 ? (unsigned)(p[2] | (p[3] << 8)) : 8128;
    if (size > 2 * NSAMP) size = 2 * NSAMP;
    for (unsigned k = 0; k < cnt; k++) reply(0x43, 0x64, (const unsigned char *)samples, (int)size);
}

/* 0x65 blit: [offset u32][bytes...] copied into the frame buffer; reply [0] ok, [1] out of range / no frame buffer */
static void do_blit(const unsigned char *p, int n)
{
    unsigned char res[1] = {0};
    unsigned off = n >= 4 ? (unsigned)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24)) : 0;
    if (!fbm || n < 4 || off + (unsigned)(n - 4) > FB_BYTES) { res[0] = 1; reply(0x43, 0x65, res, 1); return; }
    for (int i = 0; i < n - 4; i++) fbm[off + i] = p[4 + i];
    reply(0x43, 0x65, res, 1);
}

/* heartbeat for the watchdog supervisor (otdog): a changing number in /tmp/otd.hb, at most once a second */
static unsigned last_hb;
static void heartbeat(void)
{
    unsigned t = now_ms();
    if (t - last_hb < 1000 && last_hb) return;
    last_hb = t;
    char b[12]; int n = 0;
    do { b[n++] = (char)('0' + t % 10); t /= 10; } while (t);
    char o[12];
    for (int i = 0; i < n; i++) o[i] = b[n - 1 - i];
    long fd = sys(SYS_open, (long)"/tmp/otd.hb", 0x241, 0644, 0);
    if (fd >= 0) { sys(SYS_write, fd, (long)o, n, 0); sys(SYS_close, fd, 0, 0, 0); }
}

void c_start(long *sp)
{
    int argc = (int)sp[0];
    envp = (char **)(sp + 1 + argc + 1);
    tty = open_tty();
    {
        long ffd = sys(SYS_open, (long)"/dev/dso-fpga", 2, 0, 0);
        long fm = ffd < 0 ? -1 : sys6(192 /* mmap2 */, 0, 4096, 3, 1, ffd, 0);
        if (fm >= 0 || fm <= -4096) fr = (volatile unsigned short *)fm;
        long bfd = sys(SYS_open, (long)"/dev/fb0", 2, 0, 0);
        long bm = bfd < 0 ? -1 : sys6(192, 0, FB_BYTES, 3, 1, bfd, 0);
        if (bm >= 0 || bm <= -4096) fbm = (volatile unsigned char *)bm;
    }
    if (tty < 0) sys(SYS_exit, 1, 0, 0, 0);

    int have = 0;
    heartbeat();
    for (;;) {
        heartbeat();
        long r = sys(SYS_read, tty, (long)(in + have), BUF_SIZE - have, 0);
        if (r <= 0) {                                    /* nothing yet: poll again after a millisecond */
            long ts[2] = {0, 1000000};
            sys(162 /* nanosleep */, (long)ts, 0, 0, 0);
            continue;
        }
        logline("read", (int)r, have, in[have < 0 ? 0 : have]);
        have += (int)r;
        for (;;) {
            if (have < 4) break;
            if (in[0] != 0x53 && in[0] != 0x43) {                       /* resync */
                for (int i = 1; i < have; i++) in[i - 1] = in[i];
                have--;
                continue;
            }
            int len = in[1] | (in[2] << 8), total = len + 3;
            if (len < 2 || total > BUF_SIZE) { in[0] = 0; continue; }
            if (have < total) break;
            unsigned char s = 0;
            for (int i = 0; i < total - 1; i++) s = (unsigned char)(s + in[i]);
            if (!(s == in[total - 1] || in[total - 1] == 0x66)) logline("badsum", s, in[total - 1], total);
            if (s == in[total - 1] || in[total - 1] == 0x66) {
                unsigned head = in[0], cmd = in[3];
                logline("frame", (int)head, (int)cmd, len);
                const unsigned char *pl = in + 4;
                int n = len - 2;
                if (head == 0x53 && cmd == 0x00) reply(0x53, 0x00, pl, n);
                else if (head == 0x53 && cmd == 0x10) do_read_file(pl, n);
                else if (head == 0x43 && cmd == 0x11) do_shell(pl, n);
                else if (head == 0x43 && cmd == 0x50) do_write_file(pl, n);
                else if (head == 0x43 && cmd == 0x60) do_write_regs(pl, n);
                else if (head == 0x43 && cmd == 0x61) do_read_regs(pl, n);
                else if (head == 0x43 && cmd == 0x62) do_acquire(pl, n);
                else if (head == 0x43 && cmd == 0x63) do_bench(pl, n);
                else if (head == 0x43 && cmd == 0x64) do_stream(pl, n);
                else if (head == 0x43 && cmd == 0x65) do_blit(pl, n);
                else if (head == 0x43 && cmd == 0x7e) { reply(0x43, 0x7e, pl, 0); sys(10 /* unlink */, (long)"/tmp/otd.hb", 0, 0, 0); sys(SYS_exit, 0, 0, 0, 0); }
                else reply(head, cmd, pl, 0);
            }
            for (int i = total; i < have; i++) in[i - total] = in[i];
            have -= total;
        }
    }
}

__asm__(".global _start\n_start:\n mov r0, sp\n b c_start\n");

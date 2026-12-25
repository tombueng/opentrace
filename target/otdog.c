/* otdog: hardware watchdog feeder for OpenTrace. It replaces the original feeder wdg (which feeds the watchdog in an
 * endless loop, whatever else hangs). The watchdog is fed every second as long as
 *   - /tmp/otd.hb does not exist (original program running, or our service not started yet), or
 *   - the number in /tmp/otd.hb keeps changing (our service writes a millisecond counter every second).
 * If the heartbeat file exists but stops changing for STALE_S seconds, feeding stops and the SoC resets after the
 * hardware timeout (HW_TIMEOUT_S). The service removes the file when it quits on purpose.
 * Start (as root, original wdg must be stopped first because /dev/watchdog opens only once):
 *     kill $(pidof wdg); /own/otdog &
 */
#define SYS_exit 1
#define SYS_read 3
#define SYS_write 4
#define SYS_open 5
#define SYS_close 6
#define SYS_ioctl 54
#define SYS_nanosleep 162
#define SYS_clock_gettime 263
#define STALE_S 30
#define HW_TIMEOUT_S 15

static long sys(long n, long a, long b, long c)
{
    register long r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

int raise(int sig) { (void)sig; return 0; }

static unsigned now_s(void)
{
    long t[2];
    sys(SYS_clock_gettime, 1, (long)t, 0);
    return (unsigned)t[0];
}

static void sleep_ms(unsigned ms)
{
    long ts[2] = {(long)(ms / 1000), (long)(ms % 1000) * 1000000};
    sys(SYS_nanosleep, (long)ts, 0, 0);
}

/* returns -1 if the file does not exist, else the first decimal number in it */
static long long read_hb(void)
{
    char b[24];
    long fd = sys(SYS_open, (long)"/tmp/otd.hb", 0, 0);
    if (fd < 0) return -1;
    long n = sys(SYS_read, fd, (long)b, sizeof b - 1);
    sys(SYS_close, fd, 0, 0);
    long long v = 0;
    for (long i = 0; i < n && b[i] >= '0' && b[i] <= '9'; i++) v = v * 10 + (b[i] - '0');
    return n > 0 ? v : 0;
}

static void log_line(const char *s)
{
    long n = 0;
    while (s[n]) n++;
    long fd = sys(SYS_open, (long)"/tmp/otdog.log", 0x441, 0644);
    if (fd >= 0) { sys(SYS_write, fd, (long)s, n); sys(SYS_close, fd, 0, 0); }
}

void c_start(long *sp)
{
    (void)sp;
    long fd = -1;
    for (int i = 0; i < 25 && fd < 0; i++) {
        fd = sys(SYS_open, (long)"/dev/watchdog", 1 /* O_WRONLY */, 0);
        if (fd < 0) sleep_ms(200);
    }
    if (fd < 0) { log_line("cannot open /dev/watchdog\n"); sys(SYS_exit, 1, 0, 0); }
    int t = HW_TIMEOUT_S;
    long r = sys(SYS_ioctl, fd, 0xC0045706 /* WDIOC_SETTIMEOUT */, (long)&t);
    log_line(r < 0 ? "started, timeout not settable (driver default)\n" : "started\n");
    long long last = -2;
    unsigned changed = now_s();
    int stale_logged = 0;
    for (;;) {
        long long v = read_hb();
        unsigned now = now_s();
        int feed = 1;
        if (v < 0) { last = -1; changed = now; stale_logged = 0; }
        else if (v != last) { last = v; changed = now; stale_logged = 0; }
        else if (now - changed >= STALE_S) {
            feed = 0;
            if (!stale_logged) { log_line("heartbeat stale: stop feeding, reset follows\n"); stale_logged = 1; }
        }
        if (feed) sys(SYS_write, fd, (long)"w", 1);
        sleep_ms(1000);
    }
}

__asm__(".global _start\n_start:\n mov r0, sp\n b c_start\n");

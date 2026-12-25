/* ARM platform of otd: raw syscalls, no C library (Linux 3.2, ARM926, soft float). */
#include "platform.h"

#define SYS_exit 1
#define SYS_fork 2
#define SYS_getpid 20
#define SYS_getppid 64
#define SYS_read 3
#define SYS_write 4
#define SYS_open 5
#define SYS_close 6
#define SYS_execve 11
#define SYS_unlink 10
#define SYS_lseek 19
#define SYS_rename 38
#define SYS_mkdir 39
#define SYS_kill 37
#define SYS_dup2 63
#define SYS_ioctl 54
#define SYS_wait4 114
#define SYS_nanosleep 162
#define SYS_mmap2 192
#define SYS_clock_gettime 263
#define SYS_setpriority 97
#define SYS_getdents64 217

extern int otd_main(int argc, char **argv);

static long sys(long n, long a, long b, long c, long d, long e, long f)
{
    register long r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c;
    register long r3 __asm__("r3") = d, r4 __asm__("r4") = e, r5 __asm__("r5") = f;
    register long r7 __asm__("r7") = n;
    __asm__ volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7) : "memory");
    return r0;
}

void *memcpy(void *d, const void *s, unsigned long n) __attribute__((optimize("no-tree-loop-distribute-patterns")));
void *memcpy(void *d, const void *s, unsigned long n)
{
    unsigned char *dd = d; const unsigned char *ss = s;
    while (n--) *dd++ = *ss++;
    return d;
}
void *memmove(void *d, const void *s, unsigned long n) __attribute__((optimize("no-tree-loop-distribute-patterns")));
void *memmove(void *d, const void *s, unsigned long n)
{
    unsigned char *dd = d; const unsigned char *ss = s;
    if (dd < ss) while (n--) *dd++ = *ss++;
    else { dd += n; ss += n; while (n--) *--dd = *--ss; }
    return d;
}
void *memset(void *d, int c, unsigned long n) __attribute__((optimize("no-tree-loop-distribute-patterns")));
void *memset(void *d, int c, unsigned long n)
{
    unsigned char *dd = d;
    while (n--) *dd++ = (unsigned char)c;
    return d;
}
int memcmp(const void *a, const void *b, unsigned long n)
{
    const unsigned char *x = a, *y = b;
    for (; n; n--, x++, y++) if (*x != *y) return *x - *y;
    return 0;
}
void __aeabi_memcpy(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memcpy4(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memcpy8(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memmove(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memmove4(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memmove8(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memset(void *d, unsigned long n, int c) { memset(d, c, n); }
void __aeabi_memset4(void *d, unsigned long n, int c) { memset(d, c, n); }
void __aeabi_memset8(void *d, unsigned long n, int c) { memset(d, c, n); }
void __aeabi_memclr(void *d, unsigned long n) { memset(d, 0, n); }
void __aeabi_memclr4(void *d, unsigned long n) { memset(d, 0, n); }
void __aeabi_memclr8(void *d, unsigned long n) { memset(d, 0, n); }
int raise(int sig) { (void)sig; return 0; }  /* libgcc's division by zero handler */

static char **g_envp;
static long link_fd = -1;
static int bkl_level = 56;

void os_init(int argc, char **argv, char **envp) { (void)argc; (void)argv; g_envp = envp; }
long os_open(const char *path, int flags, int mode) { return sys(SYS_open, (long)path, flags, mode, 0, 0, 0); }
long os_read(long fd, void *buf, long n) { return sys(SYS_read, fd, (long)buf, n, 0, 0, 0); }
long os_write(long fd, const void *buf, long n)
{
    const unsigned char *p = buf;
    long done = 0;
    while (n > 0) {
        long w = sys(SYS_write, fd, (long)p, n, 0, 0, 0);
        if (w <= 0) { if (w == -4) continue; return done ? done : w; }
        p += w; n -= w; done += w;
    }
    return done;
}
void os_close(long fd) { sys(SYS_close, fd, 0, 0, 0, 0, 0); }
void os_exit(int code) { for (;;) sys(SYS_exit, code, 0, 0, 0, 0, 0); }

unsigned long long os_now_us(void)
{
    long t[2];
    sys(SYS_clock_gettime, 1, (long)t, 0, 0, 0, 0);
    return (unsigned long long)(unsigned)t[0] * 1000000u + (unsigned)t[1] / 1000u;
}
unsigned os_now_ms(void)
{
    long t[2];
    sys(SYS_clock_gettime, 1, (long)t, 0, 0, 0, 0);
    return (unsigned)t[0] * 1000u + (unsigned)t[1] / 1000000u;
}
unsigned os_wall_s(void)
{
    long t[2];
    if (sys(SYS_clock_gettime, 0 /* CLOCK_REALTIME */, (long)t, 0, 0, 0, 0) < 0 || (unsigned)t[0] < 1577836800u) return 0;      /* before 2020-01-01: the clock was never set */
    return (unsigned)t[0];
}
void os_sleep_us(unsigned us)
{
    long ts[2] = {(long)(us / 1000000), (long)(us % 1000000) * 1000};
    sys(SYS_nanosleep, (long)ts, 0, 0, 0, 0, 0);
}

static volatile unsigned short *map_dev(const char *path, long bytes, int writable)
{
    long fd = sys(SYS_open, (long)path, writable ? 2 : 0 /* O_RDWR : O_RDONLY */, 0, 0, 0, 0);
    if (fd < 0) return 0;
    long m = sys(SYS_mmap2, 0, bytes, writable ? 3 : 1 /* PROT_READ | PROT_WRITE : PROT_READ */, 1, fd, 0);
    if (m < 0 && m > -4096) return 0;
    return (volatile unsigned short *)m;
}
volatile unsigned short *os_mmap_fpga(void) { return map_dev("/dev/dso-fpga", 4096, 1); }
volatile unsigned short *os_mmap_fpga_ro(void) { return map_dev("/dev/dso-fpga", 4096, 0); }
volatile unsigned short *os_mmap_fb(void) { return map_dev("/dev/fb0", FB_BYTES, 1); }
int os_fb_readable(void) { return 0; }
int os_fb_dump(const char *path) { (void)path; return -1; }

int os_link_open(void)
{
    long fd = sys(SYS_open, (long)"/dev/ttyGS0", 2, 0, 0, 0, 0);
    if (fd < 0) return -1;
    /* the kernel has a private ioctl on the gadget tty, called right after open; without it every answer is held back until the next request */
    sys(SYS_ioctl, fd, 0x8e03, 0, 0, 0, 0);
    static unsigned char t[36];                          /* kernel struct termios on ARM */
    sys(SYS_ioctl, fd, 0x5401 /* TCGETS */, (long)t, 0, 0, 0);
    for (int i = 0; i < 4; i++) { t[i] = 0; t[4 + i] = 0; t[12 + i] = 0; }   /* iflag, oflag, lflag: raw */
    t[8] = 0x30 | 0x80; t[9] = 0x08; t[10] = 0; t[11] = 0;   /* cflag: CS8 | CREAD | CLOCAL */
    t[17 + 5] = 0;
    t[17 + 6] = 0;                                       /* VMIN 0 + VTIME 0: read() returns at once, we poll */
    sys(SYS_ioctl, fd, 0x5402 /* TCSETS */, (long)t, 0, 0, 0);
    link_fd = fd;
    return 0;
}
long os_link_read(void *buf, long n)
{
    long r = sys(SYS_read, link_fd, (long)buf, n, 0, 0, 0);
    return r > 0 ? r : 0;
}
void os_link_write(const void *buf, long n) { os_write(link_fd, buf, n); }

const char *os_shell_outpath(void) { return "/tmp/ownd.out"; }
long os_shell_start(const char *cmdline, const char *outpath)
{
    long pid = sys(SYS_fork, 0, 0, 0, 0, 0, 0);
    if (pid == 0) {
        long fd = sys(SYS_open, (long)outpath, OS_WR_TRUNC, 0644, 0, 0, 0);
        if (fd >= 0) { sys(SYS_dup2, fd, 1, 0, 0, 0, 0); sys(SYS_dup2, fd, 2, 0, 0, 0, 0); }
        char *argv[4] = {(char *)"sh", (char *)"-c", (char *)cmdline, 0};
        sys(SYS_execve, (long)"/bin/sh", (long)argv, (long)g_envp, 0, 0, 0);
        sys(SYS_exit, 127, 0, 0, 0, 0, 0);
    }
    return pid;
}
int os_shell_done(long pid)
{
    int status = 0;
    long r = sys(SYS_wait4, pid, (long)&status, 1 /* WNOHANG */, 0, 0, 0);
    return r == pid || r < 0;
}
void *os_shared_alloc(unsigned bytes)
{
    long m = sys(SYS_mmap2, 0, (long)bytes, 3, 0x21 /* MAP_SHARED | MAP_ANONYMOUS */, -1, 0);
    return (m < 0 && m > -4096) ? 0 : (void *)m;
}
static long parent_pid;
long os_spawn_task(void (*fn)(void))
{
    parent_pid = sys(SYS_getpid, 0, 0, 0, 0, 0, 0);
    long pid = sys(SYS_fork, 0, 0, 0, 0, 0, 0);
    if (pid == 0) { fn(); sys(SYS_exit, 0, 0, 0, 0, 0, 0); }
    return pid;
}
int os_parent_alive(void) { return sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == parent_pid; }
void os_shell_kill(long pid) { sys(SYS_kill, pid, 9, 0, 0, 0, 0); }

extern unsigned char hw_locked;  /* hw.c: set until the profile check has passed (profile.h) */
void os_backlight(int level)
{
    if (hw_locked) return;  /* no matching profile: the backlight stays as the original program left it */
    if (level < 1) level = 1;
    if (level > 109) level = 109;
    long fd = sys(SYS_open, (long)"/dev/bkl", 1 /* O_WRONLY */, 0, 0, 0, 0);
    if (fd < 0) return;
    int v = level;
    sys(SYS_write, fd, (long)&v, 4, 0, 0, 0);
    sys(SYS_close, fd, 0, 0, 0, 0, 0);
    bkl_level = level;
}
int os_backlight_get(void) { return bkl_level; }

const char *os_ui_path(int which)
{
    return which == 0 ? "/own/ui/settings.cfg" : which == 1 ? "/own/ui/keys.cfg" : which == 3 ? "/own/ui/keys.learn" : which == 4 ? "/own/ui/analog.enable" : which == 5 ? "/own/ui/raw.enable" : which == 6 ? "/param/sav/chk1kb_091023" : which == 7 ? "/tmp/otd.cold" : which == 8 ? "/own/ui/busgold.bin" : "/tmp/otd.keys";
}

const char *os_data_path(int which)
{
    return which == 0 ? "/own/log/measure.csv" : which == 1 ? "/own/log/measure.1.csv" : which == 3 ? "/own/ref" : which == 4 ? "/own/log/mask.csv" : "/own/log";
}
long os_mkdir(const char *path) { long r = sys(SYS_mkdir, (long)path, 0755, 0, 0, 0, 0); return r == -17 /* EEXIST */ ? 0 : r; }
int os_rename(const char *from, const char *to) { return (int)sys(SYS_rename, (long)from, (long)to, 0, 0, 0, 0); }
void os_unlink(const char *path) { sys(SYS_unlink, (long)path, 0, 0, 0, 0, 0); }
int os_listdir(const char *dir, char *names, int namelen, int max)
{
    long fd = sys(SYS_open, (long)dir, 0x4000 /* O_DIRECTORY */, 0, 0, 0, 0);
    if (fd < 0) return 0;
    static char buf[1024] __attribute__((aligned(8)));
    int n = 0;
    for (;;) {
        long got = sys(SYS_getdents64, fd, (long)buf, sizeof buf, 0, 0, 0);
        if (got <= 0) break;
        for (long o = 0; o < got;) {
            unsigned short reclen = *(unsigned short *)(buf + o + 16);
            unsigned char type = (unsigned char)buf[o + 18];
            const char *nm = buf + o + 19;
            if (reclen < 20) { o = got; break; }
            int l = 0;
            while (nm[l]) l++;
            if (nm[0] != '.' && (type == 8 || type == 0) && l < namelen && n < max) {
                for (int k = 0; k <= l; k++) names[n * namelen + k] = nm[k];
                n++;
            }
            o += reclen;
        }
    }
    sys(SYS_close, fd, 0, 0, 0, 0, 0);
    return n;
}
long os_file_size(const char *path)
{
    long fd = sys(SYS_open, (long)path, 0, 0, 0, 0, 0);
    if (fd < 0) return -1;
    long n = sys(SYS_lseek, fd, 0, 2 /* SEEK_END */, 0, 0, 0);
    sys(SYS_close, fd, 0, 0, 0, 0, 0);
    return n;
}
long os_read_at(const char *path, unsigned off, void *buf, long n)
{
    long fd = sys(SYS_open, (long)path, 0, 0, 0, 0, 0);
    if (fd < 0) return -1;
    long r = sys(SYS_lseek, fd, (long)off, 0, 0, 0, 0);
    if (r >= 0) r = sys(SYS_read, fd, (long)buf, n, 0, 0, 0);
    sys(SYS_close, fd, 0, 0, 0, 0, 0);
    return r;
}

const char *os_usb_dir(void) { return "/mnt/usb"; }
const char *os_usb_marker(void) { return "/tmp/otd.usb.ok"; }
const char *os_usb_cmd(int which)
{
    if (which) return "sync; umount /mnt/usb 2>/dev/null || umount -l /mnt/usb 2>/dev/null; rm -f /tmp/otd.usb.ok";
    return "rm -f /tmp/otd.usb.ok; mkdir -p /mnt/usb; umount /mnt/usb 2>/dev/null; "
           "for d in /dev/sda1 /dev/sdb1 /dev/sda /dev/sdb; do [ -b $d ] || continue; "
           "if mount -t vfat -o rw,noatime $d /mnt/usb 2>/dev/null || mount $d /mnt/usb 2>/dev/null; then touch /tmp/otd.usb.ok; exit 0; fi; done; exit 1";
}

void os_heartbeat(int alive)
{
    if (!alive) { sys(10 /* unlink */, (long)"/tmp/otd.hb", 0, 0, 0, 0, 0); return; }
    unsigned t = os_now_ms();
    char b[12], o[12]; int n = 0;
    do { b[n++] = (char)('0' + t % 10); t /= 10; } while (t);
    for (int i = 0; i < n; i++) o[i] = b[n - 1 - i];
    long fd = sys(SYS_open, (long)"/tmp/otd.hb", 0x241 /* O_WRONLY|O_CREAT|O_TRUNC */, 0644, 0, 0, 0);
    if (fd >= 0) { sys(SYS_write, fd, (long)o, n, 0, 0, 0); sys(SYS_close, fd, 0, 0, 0, 0, 0); }
}

void os_log(const char *msg)
{
    long fd = sys(SYS_open, (long)"/tmp/otd.log", OS_WR_APPEND, 0644, 0, 0, 0);
    if (fd < 0) return;
    long n = 0;
    while (msg[n]) n++;
    sys(SYS_write, fd, (long)msg, n, 0, 0, 0);
    sys(SYS_close, fd, 0, 0, 0, 0, 0);
}

const char *os_getenv(const char *name)
{
    if (!g_envp) return 0;
    for (char **e = g_envp; *e; e++) {
        const char *a = *e, *b = name;
        while (*b && *a == *b) { a++; b++; }
        if (!*b && *a == '=') return a + 1;
    }
    return 0;
}

void c_start(long *sp)
{
    int argc = (int)sp[0];
    char **argv = (char **)(sp + 1);
    os_init(argc, argv, (char **)(sp + 1 + argc + 1));
    os_exit(otd_main(argc, argv));
}

__asm__(".global _start\n_start:\n mov r0, sp\n b c_start\n");

/* ---- buzzer: the driver's ioctl starts / stops the tone (ioctl code = duty in %, argument = length in 0.1 s; code 0 = stop). The PWM timer 1 registers
 * (TCNTB1 0x18, TCMPB1 0x1c) are mapped through /dev/mem to change pitch and duty while a tone runs (the driver itself programs them with the same values). */
static long buzz_fd = -1;
static volatile unsigned *buzz_pwm, *buzz_gpio;
static unsigned gpbcon_saved;
static int direct_on;
int os_buzz_open(void)
{
    buzz_fd = sys(SYS_open, (long)"/dev/dso-buzzer", 2, 0, 0, 0, 0);
    if (buzz_fd < 0) return -1;
    sys(SYS_setpriority, 0, 0, 19, 0, 0, 0);
    long fd = sys(SYS_open, (long)"/dev/mem", 2 | 0x101000 /* O_RDWR | O_SYNC */, 0, 0, 0, 0);
    if (fd >= 0) {
        long m = sys(SYS_mmap2, 0, 4096, 3, 1, fd, 0x51000000 >> 12);
        if (!(m < 0 && m > -4096)) buzz_pwm = (volatile unsigned *)m;
        long g = sys(SYS_mmap2, 0, 4096, 3, 1, fd, 0x56000000 >> 12);                /* GPIO: GPBCON +0x10 */
        if (!(g < 0 && g > -4096)) buzz_gpio = (volatile unsigned *)g;
    }
    return 0;
}
void os_buzz_start(int duty_pct, int tenth_s) { if (buzz_fd >= 0) sys(SYS_ioctl, buzz_fd, duty_pct, tenth_s, 0, 0, 0); }
void os_buzz_stop(void) { if (buzz_fd >= 0) sys(SYS_ioctl, buzz_fd, 0, 0, 0, 0, 0); }
int os_buzz_pwm(unsigned count, unsigned cmp)
{
    if (!buzz_pwm) return -1;
    buzz_pwm[0x18 / 4] = count;
    buzz_pwm[0x1c / 4] = cmp;
    return 0;
}

/* tone without the driver (setting sound_direct): GPB1 as TOUT1 (GPBCON bits 3:2 = 10), timer 1 in auto reload (TCON bits 8..11 only: timer 0 = fan / backlight and the
 * prescalers are never touched; the clock setup is the one the driver leaves behind). count 0 = stop and give the pin back as it was. */
int os_buzz_direct(unsigned count, unsigned cmp)
{
    if (!buzz_pwm || !buzz_gpio) return -1;
    unsigned tcon = buzz_pwm[0x08 / 4];
    if (!count) {
        buzz_pwm[0x08 / 4] = tcon & ~0x100u;
        if (direct_on) { buzz_gpio[0x10 / 4] = gpbcon_saved; direct_on = 0; }
        return 0;
    }
    if (!direct_on) { gpbcon_saved = buzz_gpio[0x10 / 4]; buzz_gpio[0x10 / 4] = (gpbcon_saved & ~0xCu) | 0x8u; direct_on = 1; }
    buzz_pwm[0x18 / 4] = count;
    buzz_pwm[0x1c / 4] = cmp;
    if (!(tcon & 0x100u)) {
        buzz_pwm[0x08 / 4] = (tcon & ~0xF00u) | 0xA00u;                          /* manual update + auto reload */
        buzz_pwm[0x08 / 4] = (tcon & ~0xF00u) | 0x900u;                          /* start + auto reload */
    }
    return 0;
}

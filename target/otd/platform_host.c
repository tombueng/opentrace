/* Host platform of otd (x86, libc): virtual frame buffer, simulated FPGA (hw_sim.c), Unix socket as USB link.
 *
 * The link is a listening Unix socket (OTD_SOCKET or -l path); one client at a time, frames as on USB. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "platform.h"

static char **g_envp;
static int listen_fd = -1, client_fd = -1;
static int bkl = 56;
static unsigned short fb_host[FB_W * FB_H];
static unsigned short fpga_host[2048];
static char sock_path[200];

extern const char *otd_socket_path;

void os_init(int argc, char **argv, char **envp) { (void)argc; (void)argv; g_envp = envp; }

static int map_flags(int f)
{
    switch (f) {
    case OS_RDONLY: return O_RDONLY;
    case OS_RDWR: return O_RDWR;
    case OS_WR_TRUNC: return O_WRONLY | O_CREAT | O_TRUNC;
    case OS_WR_APPEND: return O_WRONLY | O_CREAT | O_APPEND;
    }
    return f;
}
long os_open(const char *path, int flags, int mode) { int fd = open(path, map_flags(flags), mode); return fd < 0 ? -errno : fd; }
long os_read(long fd, void *buf, long n) { long r = read((int)fd, buf, (size_t)n); return r < 0 ? -errno : r; }
long os_write(long fd, const void *buf, long n)
{
    const unsigned char *p = buf;
    long done = 0;
    while (n > 0) {
        long w = write((int)fd, p, (size_t)n);
        if (w <= 0) { if (w < 0 && errno == EINTR) continue; return done ? done : -errno; }
        p += w; n -= w; done += w;
    }
    return done;
}
void os_close(long fd) { close((int)fd); }
void os_exit(int code) { exit(code); }

unsigned long long os_now_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (unsigned long long)t.tv_sec * 1000000ULL + (unsigned long long)t.tv_nsec / 1000;
}
unsigned os_now_ms(void) { return (unsigned)(os_now_us() / 1000); }
unsigned os_wall_s(void)
{
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    return (unsigned)t.tv_sec < 1577836800u ? 0u : (unsigned)t.tv_sec;
}
void os_sleep_us(unsigned us)
{
    struct timespec ts = {us / 1000000, (long)(us % 1000000) * 1000};
    nanosleep(&ts, 0);
}

volatile unsigned short *os_mmap_fpga(void) { return fpga_host; }
volatile unsigned short *os_mmap_fpga_ro(void) { return fpga_host; }
volatile unsigned short *os_mmap_fb(void) { return fb_host; }
int os_fb_readable(void) { return 1; }

static unsigned crc_table[256];
static unsigned crc32_update(unsigned crc, const unsigned char *p, size_t n)
{
    if (!crc_table[1])
        for (unsigned i = 0; i < 256; i++) { unsigned c = i; for (int k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1; crc_table[i] = c; }
    crc = ~crc;
    while (n--) crc = crc_table[(crc ^ *p++) & 255] ^ (crc >> 8);
    return ~crc;
}
static void be32(unsigned char *p, unsigned v) { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
static void chunk(FILE *f, const char *type, const unsigned char *d, unsigned n)
{
    unsigned char h[8];
    be32(h, n); memcpy(h + 4, type, 4);
    fwrite(h, 1, 8, f);
    if (n) fwrite(d, 1, n, f);
    unsigned crc = crc32_update(0, (const unsigned char *)type, 4);
    if (n) crc = crc32_update(crc, d, n);
    unsigned char t[4];
    be32(t, crc);
    fwrite(t, 1, 4, f);
}

int os_fb_dump(const char *path)
{
    size_t row = 1 + FB_W * 3, raw_n = row * FB_H;
    unsigned char *raw = malloc(raw_n);
    if (!raw) return -1;
    for (int y = 0; y < FB_H; y++) {
        unsigned char *q = raw + y * row;
        *q++ = 0;
        for (int x = 0; x < FB_W; x++) {
            unsigned p = fb_host[y * FB_W + x];
            *q++ = (unsigned char)(((p >> 11) & 31) * 255 / 31);
            *q++ = (unsigned char)(((p >> 5) & 63) * 255 / 63);
            *q++ = (unsigned char)((p & 31) * 255 / 31);
        }
    }
    FILE *f = fopen(path, "wb");
    if (!f) { free(raw); return -1; }
    size_t pl = strlen(path);
    if (pl > 4 && !strcmp(path + pl - 4, ".png")) {
        static const unsigned char sig[8] = {0x89, 'P', 'N', 'G', 13, 10, 26, 10};
        fwrite(sig, 1, 8, f);
        unsigned char ihdr[13];
        be32(ihdr, FB_W); be32(ihdr + 4, FB_H);
        ihdr[8] = 8; ihdr[9] = 2; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
        chunk(f, "IHDR", ihdr, 13);
        /* zlib stream of stored blocks */
        size_t nblk = (raw_n + 65534) / 65535;
        unsigned char *z = malloc(2 + raw_n + 5 * nblk + 4), *q = z;
        *q++ = 0x78; *q++ = 0x01;
        unsigned a = 1, b = 0;
        for (size_t i = 0; i < raw_n; i++) { a = (a + raw[i]) % 65521; b = (b + a) % 65521; }
        for (size_t off = 0; off < raw_n; off += 65535) {
            size_t n = raw_n - off > 65535 ? 65535 : raw_n - off;
            *q++ = off + n >= raw_n;
            *q++ = n & 255; *q++ = n >> 8; *q++ = ~n & 255; *q++ = (~n >> 8) & 255;
            memcpy(q, raw + off, n); q += n;
        }
        be32(q, (b << 16) | a); q += 4;
        chunk(f, "IDAT", z, (unsigned)(q - z));
        free(z);
        chunk(f, "IEND", 0, 0);
    } else {
        fprintf(f, "P6\n%d %d\n255\n", FB_W, FB_H);
        for (int y = 0; y < FB_H; y++) {
            for (int x = 0; x < FB_W; x++) fwrite(raw + y * row + 1 + x * 3, 1, 3, f);
        }
    }
    fclose(f);
    free(raw);
    return 0;
}

int os_link_open(void)
{
    const char *p = otd_socket_path ? otd_socket_path : os_getenv("OTD_SOCKET");
    if (!p) p = "otd.sock";
    strncpy(sock_path, p, sizeof sock_path - 1);
    struct sockaddr_un a;
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    if (strlen(sock_path) >= sizeof a.sun_path) return -1;
    strcpy(a.sun_path, sock_path);
    unlink(sock_path);
    listen_fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (listen_fd < 0 || bind(listen_fd, (struct sockaddr *)&a, sizeof a) < 0 || listen(listen_fd, 1) < 0) return -1;
    fcntl(listen_fd, F_SETFL, O_NONBLOCK);
    return 0;
}

long os_link_read(void *buf, long n)
{
    if (client_fd < 0) {
        int c = accept(listen_fd, 0, 0);
        if (c < 0) return 0;
        client_fd = c;
        fcntl(c, F_SETFL, O_NONBLOCK);
    }
    long r = recv(client_fd, buf, (size_t)n, 0);
    if (r > 0) return r;
    if (r == 0 || (errno != EAGAIN && errno != EINTR)) { close(client_fd); client_fd = -1; }
    return 0;
}

void os_link_write(const void *buf, long n)
{
    const unsigned char *p = buf;
    while (n > 0 && client_fd >= 0) {
        long w = send(client_fd, p, (size_t)n, MSG_NOSIGNAL);
        if (w < 0) {
            if (errno == EAGAIN || errno == EINTR) { struct pollfd pf = {client_fd, POLLOUT, 0}; poll(&pf, 1, 100); continue; }
            close(client_fd); client_fd = -1; return;
        }
        p += w; n -= w;
    }
}

const char *os_shell_outpath(void)
{
    static char path[300];
    const char *d = os_getenv("OTD_TMP");
    snprintf(path, sizeof path, "%s/otd_host_shell.out", d ? d : ".");
    return path;
}
long os_shell_start(const char *cmdline, const char *outpath)
{
    pid_t pid = fork();
    if (pid == 0) {
        int fd = open(outpath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); }
        if (client_fd >= 0) close(client_fd);
        if (listen_fd >= 0) close(listen_fd);
        execle("/bin/sh", "sh", "-c", cmdline, (char *)0, g_envp);
        _exit(127);
    }
    return pid;
}
int os_shell_done(long pid)
{
    int st;
    pid_t r = waitpid((pid_t)pid, &st, WNOHANG);
    return r == pid || r < 0;
}
void os_shell_kill(long pid) { kill((pid_t)pid, 9); }

/* USB stick of the simulation: the directory $OTD_TMP/usb; the "mount" only checks that it exists (remove it = pull the stick) */
static char usb_dir[300], usb_mk[300], usb_c0[1200], usb_c1[400];
const char *os_usb_dir(void)
{
    const char *d = os_getenv("OTD_TMP");
    snprintf(usb_dir, sizeof usb_dir, "%s/usb", d ? d : ".");
    return usb_dir;
}
const char *os_usb_marker(void)
{
    const char *d = os_getenv("OTD_TMP");
    snprintf(usb_mk, sizeof usb_mk, "%s/otd.usb.ok", d ? d : ".");
    return usb_mk;
}
const char *os_usb_cmd(int which)
{
    if (which) { snprintf(usb_c1, sizeof usb_c1, "rm -f '%s'", os_usb_marker()); return usb_c1; }
    const char *slow = os_getenv("OTD_USB_SLOW");                   /* tests: the mount takes this many seconds */
    snprintf(usb_c0, sizeof usb_c0, "rm -f '%s'; sleep %s; test -d '%s' && touch '%s'", os_usb_marker(), slow ? slow : "0", os_usb_dir(), os_usb_marker());
    return usb_c0;
}

void os_backlight(int level)
{
    if (level < 1) level = 1;
    if (level > 109) level = 109;
    bkl = level;
}
int os_backlight_get(void) { return bkl; }

const char *os_ui_path(int which)
{
    static char path[9][300];
    static const char *names[9] = {"settings.cfg", "keys.cfg", "otd.keys", "keys.learn", "analog.enable", "raw.enable", "chk1kb", "otd.cold", "busgold.bin"};
    const char *d = os_getenv("OTD_TMP");
    snprintf(path[which], sizeof path[which], "%s/%s", d ? d : ".", names[which]);
    return path[which];
}

const char *os_data_path(int which)
{
    static char path[5][300];
    static const char *names[5] = {"measure.csv", "measure.1.csv", "", "ref", "mask.csv"};
    if (which < 0 || which > 4) which = 2;
    const char *d = os_getenv("OTD_TMP");
    snprintf(path[which], sizeof path[which], "%s%s%s", d ? d : ".", which == 2 ? "" : "/", names[which]);
    return path[which];
}
long os_mkdir(const char *path) { return mkdir(path, 0755) == 0 || errno == EEXIST ? 0 : -1; }
int os_rename(const char *from, const char *to) { return rename(from, to); }
void os_unlink(const char *path) { unlink(path); }
int os_listdir(const char *dir, char *names, int namelen, int max)
{
    DIR *d = opendir(dir);
    if (!d) return 0;
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) && n < max) {
        size_t l = strlen(e->d_name);
        if (e->d_name[0] == '.' || l >= (size_t)namelen || (e->d_type != DT_REG && e->d_type != DT_UNKNOWN)) continue;
        memcpy(names + n * namelen, e->d_name, l + 1);
        n++;
    }
    closedir(d);
    return n;
}
long os_file_size(const char *path)
{
    struct stat st;
    return stat(path, &st) == 0 ? (long)st.st_size : -1;
}
long os_read_at(const char *path, unsigned off, void *buf, long n)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    long r = fseek(f, (long)off, SEEK_SET) == 0 ? (long)fread(buf, 1, (size_t)n, f) : -1;
    fclose(f);
    return r;
}

void os_log(const char *msg) { fputs(msg, stderr); }
const char *os_getenv(const char *name) { return getenv(name); }

extern int otd_main(int argc, char **argv);
int main(int argc, char **argv, char **envp)
{
    os_init(argc, argv, envp);
    int r = otd_main(argc, argv);
    if (listen_fd >= 0) unlink(sock_path);
    return r;
}

void os_heartbeat(int alive) { (void)alive; }
void *os_shared_alloc(unsigned bytes) { return calloc(1, bytes); }
long os_spawn_task(void (*fn)(void)) { (void)fn; return -1; }
int os_parent_alive(void) { return 1; }

/* buzzer: nothing to drive on the host; sound.c writes its log */
int os_buzz_open(void) { return 0; }
void os_buzz_start(int duty_pct, int tenth_s) { (void)duty_pct; (void)tenth_s; }
void os_buzz_stop(void) {}
int os_buzz_pwm(unsigned count, unsigned cmp) { (void)count; (void)cmp; return -1; }
int os_buzz_direct(unsigned count, unsigned cmp) { (void)count; (void)cmp; return -1; }

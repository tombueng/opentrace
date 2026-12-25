/* Platform layer of otd. Everything the portable code needs from the operating system or the board goes
 * through these functions. ARM: raw Linux syscalls, no C library (platform_arm.c).
 * Host (-DHOST): libc, simulated FPGA, virtual frame buffer, Unix socket as the "USB" link (platform_host.c). */
#ifndef OTD_PLATFORM_H
#define OTD_PLATFORM_H

/* open() flags (translated by the platform) */
#define OS_RDONLY 0
#define OS_RDWR 2
#define OS_RDONLY_NB 0x800         /* O_RDONLY|O_NONBLOCK: opening a FIFO or device must never block */
#define OS_WR_TRUNC 0x241          /* O_WRONLY|O_CREAT|O_TRUNC */
#define OS_WR_APPEND 0x441         /* O_WRONLY|O_CREAT|O_APPEND */

#define FB_W 800
#define FB_H 480
#define FB_BYTES (FB_W * FB_H * 2)

void os_init(int argc, char **argv, char **envp);
long os_open(const char *path, int flags, int mode);
long os_read(long fd, void *buf, long n);
long os_write(long fd, const void *buf, long n);
void os_close(long fd);
void os_exit(int code) __attribute__((noreturn));
unsigned long long os_now_us(void);
unsigned os_now_ms(void);                   /* wraps after 49 days: use differences only */
void os_sleep_us(unsigned us);
unsigned os_wall_s(void);                  /* wall clock, seconds since 1970; 0 while the clock is not set (before 2020): ages and dates are then unknown, never guessed */

volatile unsigned short *os_mmap_fpga(void);        /* 0 if not available. Host: plain array (shadow of written regs) */
volatile unsigned short *os_mmap_fpga_ro(void);     /* the same device mapped for reading only (a write ends the program): used until the profile check has passed, and for ever when it has not. Host: the same array */
volatile unsigned short *os_mmap_fb(void);          /* 800x480 RGB565; host: virtual frame buffer */
int os_fb_readable(void);                           /* 1 only for the virtual frame buffer: /dev/fb0 must never be read */
int os_fb_dump(const char *path);                   /* host: write PNG (name ends in .png) or PPM; ARM: -1 */

/* the "USB link" */
int os_link_open(void);                             /* 0 ok */
long os_link_read(void *buf, long n);               /* bytes available now (0 = nothing), never blocks */
void os_link_write(const void *buf, long n);        /* writes everything (blocks) */

/* shell children */
long os_shell_start(const char *cmdline, const char *outpath);    /* pid or <0 */
int os_shell_done(long pid);                        /* 1 once the child is gone (reaped) */
void os_shell_kill(long pid);
const char *os_shell_outpath(void);

/* backlight: level 1..109 (56 = normal). Never negative values: a negative write once blocked the device. */
void os_backlight(int level);
int os_backlight_get(void);

/* files of the UI: 0 settings.cfg, 1 keys.cfg (both persistent), 2 key log (unknown key codes).
 * 9 = busgold.bin, the golden bus reference of the bus view (ARM /own/ui/busgold.bin).
 * ARM: /own/ui/settings.cfg, /own/ui/keys.cfg, /tmp/otd.keys. Host: in $OTD_TMP (default: current directory). */
const char *os_ui_path(int which);

/* data files: 0 measure.csv, 1 the rotated measure.1.csv, 2 the log directory, 3 the directory of the references (/own/ref), 4 mask.csv.
 * ARM: /own/log/..., /own/ref, host: in $OTD_TMP (default: current directory) */
const char *os_data_path(int which);
int os_listdir(const char *dir, char *names, int namelen, int max);   /* regular entries not starting with '.', names[i*namelen..]; count (0 if dir missing); unsorted */
long os_mkdir(const char *path);                    /* 0 ok or already there */
int os_rename(const char *from, const char *to);    /* 0 ok */
void os_unlink(const char *path);
long os_file_size(const char *path);                /* -1 if the file does not exist */
long os_read_at(const char *path, unsigned off, void *buf, long n);   /* bytes read (0 at the end), <0 on error */

/* USB stick at the front port (SAVE TO USB): the directory the files go to, the shell commands (0 mount, 1 unmount; the mount command
 * creates the marker file only when it succeeded) and the marker file. ARM: /mnt/usb, vfat from /dev/sda1 ... Host: the directory $OTD_TMP/usb is the stick. */
const char *os_usb_dir(void);
const char *os_usb_cmd(int which);
const char *os_usb_marker(void);

void *os_shared_alloc(unsigned bytes);   /* zeroed memory shared with a task started by os_spawn_task (host: plain heap) */
long os_spawn_task(void (*fn)(void));     /* separate process running fn (never returns there); pid or <0 (host: -1, no task) */
int os_parent_alive(void);                /* task: 0 once the starting process is gone */

/* buzzer (/dev/dso-buzzer, docs/sound.md). ARM: ioctl of the driver; host: stubs (sound.c logs what it would play). */
int os_buzz_open(void);                              /* 0 ok, <0 no buzzer; the calling process also drops to the lowest priority (it is the sound task) */
void os_buzz_start(int duty_pct, int tenth_s);       /* tone of the driver (about 2.7 kHz) with this duty cycle 1..99, stops by itself after tenth_s * 0.1 s */
void os_buzz_stop(void);
int os_buzz_direct(unsigned count, unsigned cmp);    /* tone without the driver: GPB1 = TOUT1, timer 1 started with these values (count 0 = stop, pin restored); <0 not available */
int os_buzz_pwm(unsigned count, unsigned cmp);       /* timer 1 reload values while a tone runs: pitch = 3.3 MHz / count, duty = cmp / count; 0 ok, <0 not available */

void os_log(const char *msg);
void os_heartbeat(int alive);           /* /tmp/otd.hb for the watchdog supervisor otdog; alive = 0 removes it (ARM only) */
const char *os_getenv(const char *name);            /* 0 if unset */

#endif

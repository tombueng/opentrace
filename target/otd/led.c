/* Key LEDs. Register 0x41 with bit 8 set addresses the key LEDs, the low byte is one bit per LED (1 = on):
 * CH1 0x10, CH2 0x40, MATH 0x20, 0x02 always on, STOP 0x08, RUN 0x04, multi-purpose knob 0x01.
 * The LEDs can only be on or off: the kernel timer of the scope has a resolution of 5 ms (HZ=200, no high resolution timers), a software PWM
 * would flicker at 50 Hz or less, and a spin loop that is fast enough would take the CPU from the display. Only active with -K (otd owns the front
 * panel); with the original program running that program drives the LEDs. */
#include "otd.h"
#include "hw.h"
#include "insight.h"
#include "pairing.h"

enum { LED_CH1, LED_CH2, LED_MATH, LED_ON, LED_STOP, LED_RUN, LED_V0, LED_N };
static const unsigned char led_bit[LED_N] = {0x10, 0x40, 0x20, 0x02, 0x08, 0x04, 0x01};

static int active, wanted, lab_seen;
static unsigned t_start, t_last, t_lab;
static unsigned short last_mask = 0xffff;
static int cur[LED_N];
int led_level = 2;                              /* setting 'ledlevel': 0 off, 1 on, 2 on + knob LED pulses while a tip points at the menu */

#define ANIM_MS 1800u
#define PULSE_MS 300u                           /* half period of the tip pulse */

void led_enable(void) { wanted = 1; }           /* option -K */
#ifdef HOST
static int host_led_on(void) { const char *e = os_getenv("OTD_LED"); return e && *e == '1'; }     /* host tests: run the LED module without -K */
#endif
void led_quit(void) { if (active && hw_ok()) hw_wr(0x41, 0x100); }

/* the LED can be driven: -K (otd owns the panel), the FPGA is mapped, the LEDs are not switched off and the boot animation is over */
int led_usable(void) { return active && hw_ok() && led_level > 0 && os_now_ms() - t_start >= ANIM_MS; }
int led_pulse_on(void)
{
    int pg, e;
    return led_level >= 2 && led_usable() && guide_target(&pg, &e);
}

static unsigned led_p0;                          /* start of the running pulse */
static int led_pulsing;

static int target(int i)
{
    switch (i) {
    case LED_CH1: return vert_on(0);
    case LED_CH2: return vert_on(1);
    case LED_MATH: { int pb = pair_led(os_now_ms()); return pb >= 0 ? pb : math_on; }      /* the pairing question blinks this key (pairing.c) */
    case LED_ON: return auto_led(os_now_ms());                                 /* the unidentified "always on" LED (0x02) is the AUTOSET LED: shows the AUTO level (auto.c) */
    case LED_STOP: return cfg.mode == MODE_STOP;
    case LED_RUN: return cfg.mode != MODE_STOP;
    default:
        if (led_pulse_on()) {                                                      /* tip pointer live: knob LED pulses, starting with 300 ms on */
            unsigned now = os_now_ms();
            if (!led_pulsing) { led_pulsing = 1; led_p0 = now; }
            return (int)(((now - led_p0) / PULSE_MS) & 1u) == 0;
        }
        led_pulsing = 0;
        return menu_page >= 0 && menu_page != PG_CAR ? menu_focus >= 0 || menu_cur >= 0 : menu_page == PG_CAR;       /* V0 is in use while a menu is open */
    }
}

/* boot animation: a spot runs over the seven LEDs and back, three times */
static int anim(int i, unsigned t)
{
    int pos = (int)(t * 6u * 3u * 16u / ANIM_MS) % (12 * 16);
    int p = pos < 6 * 16 ? pos : 12 * 16 - pos;                   /* 0..96 in 1/16 LED */
    int d = p - i * 16;
    return (d < 0 ? -d : d) < 24;
}

void led_poll(void)
{
    unsigned now = os_now_ms();
#ifdef HOST
    if (!wanted && host_led_on()) wanted = 1;
#endif
    if (wanted && !active && hw_ok()) { active = 1; t_start = now; }
    if (!active || now - t_last < 20) return;
    t_last = now;
    unsigned short m = 0;
    int lab = -1;
    if (now - t_lab >= (lab_seen ? 200u : 1000u) || t_lab == 0) {  /* lab test file (tools/led_lab.py): one char, '0'..'7' = that bit alone, 'a' = all */
        t_lab = now ? now : 1;
        long fd = os_open("/tmp/otd.ledlab", OS_RDONLY, 0);
        char ch = 0;
        if (fd >= 0) { lab_seen = 1; if (os_read(fd, &ch, 1) != 1) ch = 0; os_close(fd); }
        else lab_seen = 0;
        lab = ch >= '0' && ch <= '7' ? (1 << (ch - '0')) : ch == 'a' ? 0xff : 0;
    }
    static int lab_mask;
    if (lab >= 0) lab_mask = lab;
    unsigned t = now - t_start;
    for (int i = 0; i < LED_N; i++) {
        cur[i] = t < ANIM_MS ? anim(i, t) : target(i);
        if (cur[i]) m |= led_bit[i];
    }
    if (lab_mask) m = (unsigned short)lab_mask;
    if (!led_level && t >= ANIM_MS) m = 0;
    if (m != last_mask) { hw_wr(0x41, 0x100u | m); last_mask = m; }
}

int led_state(int i) { return i >= 0 && i < LED_N ? cur[i] * 255 : 0; }
int led_task(void) { return 0; }
unsigned led_hz;

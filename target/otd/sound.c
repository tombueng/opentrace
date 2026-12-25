/* Sound: key clicks, geiger ticks, alarm and sampled sound on the buzzer (docs/sound.md).
 * The buzzer is a PWM output (timer 1) that /dev/dso-buzzer starts with ioctl(duty, length in 0.1 s) and stops with ioctl(0). A driver call takes
 * about 0.15 ms but the kernel only sleeps in 5 ms steps (HZ=200), so the main loop never touches the buzzer: callers put an event into a small
 * ring in shared memory (rate limited here) and a lowest-priority child (os_spawn_task) plays it; short bursts are timed by a spin in that child.
 * Tone sequences are tables of (Hz, ms): the pitch is set through the timer registers while one driver tone runs; without the registers every note
 * is a 2.7 kHz ioctl tone of the same length. Setting sound_direct (default off) drives GPB1, TCON and TCNTB1 / TCMPB1 directly (falls back to the
 * ioctl if the registers cannot be mapped).
 * Host: no child and no buzzer; every call is written to sound.log in $OTD_TMP (time in ms, kind, ok or drop) for tools/tests/test_otd_sound.py. */
#include "otd.h"
#include "platform.h"

int snd_level = 0;                              /* settings 'sound': 0 off (default), 1 quiet, 2 normal, 3 loud */
int snd_click_on = 1;                           /* settings 'click': key click */
int snd_geiger = 1;                             /* settings 'geiger': 0 off, 1 events (triggered records, software trigger hits, mask / bus errors), 2 every acquired record */
int snd_jingle = 1;                             /* settings 'jingle': 0 off, 1 tones, 2 sample (start jingle) */
int snd_bus_on = 1;                             /* settings 'bussound': a tone once when the bus view locks on a bus */
int snd_direct = 0;                             /* settings 'sound_direct': 1 = timer registers instead of the driver ioctl */

#define CLICK_GAP_MS 40u                        /* at most 25 clicks per second: a fast knob gives a rattle, not a drone */
#define TICK_GAP_MS 33u                         /* at most 30 ticks per second: above that the density is capped, a pile of drops makes a rattle */
#define SEQ_GAP_MS 120u
#define ERR_GAP_MS 200u
#define ALARM_GAP_MS 1500u
#define CLICK_US 4000u                          /* length of the bursts (about 11 periods of the 2.7 kHz tone) */
#define TICK_US 2500u
#define PCM_MAX 16384
#define PLAY_RATE_MAX 16000u
#define PLAY_COUNT 166u                         /* PWM carrier of the sample playback: 3.3 MHz / 166 = 20 kHz */
#define NQ 8
#define TONE_HZ_BASE 3330000u                  /* timer 1 clock: count = base / Hz (the driver tone: 1233 = 2.7 kHz) */
#define BUZZ_COUNT 1233u

enum { SE_CLICK = 1, SE_TICK, SE_ALARM, SE_PLAY, SE_TICK2, SE_RATTLE, SE_SEQ };
struct snd_shm {
    volatile unsigned head, tail;               /* ring: producer head, task tail */
    volatile unsigned busy;                     /* the task plays an alarm or a sample: clicks and ticks are dropped meanwhile */
    volatile unsigned hw;                       /* 0 not yet known, 1 buzzer opened, 2 no buzzer */
    volatile unsigned pcm_n, pcm_rate;
    volatile unsigned direct, direct_bad;       /* sound_direct wanted / the registers are not available */
    unsigned char q[NQ][3];                     /* kind, volume, sequence */
    signed char pcm[PCM_MAX];
};
static struct snd_shm *sh;
static unsigned last_click, last_tick, last_alarm, last_seq, last_err, tick_drop;
/* tone sequences: Hz (0 = pause), ms; the list ends with ms 0 */
struct note { unsigned short hz, ms; };
static const struct note sq_start[] = {{1800, 70}, {2200, 70}, {2700, 150}, {0, 0}};
static const struct note sq_pin[] = {{2700, 45}, {0, 25}, {3400, 70}, {0, 0}};
static const struct note sq_unpin[] = {{3400, 45}, {0, 25}, {2200, 70}, {0, 0}};
static const struct note sq_autoset[] = {{2200, 55}, {2700, 55}, {3300, 55}, {0, 40}, {3300, 120}, {0, 0}};
static const struct note sq_tour_on[] = {{2400, 50}, {3000, 80}, {0, 0}};
static const struct note sq_tour_off[] = {{3000, 50}, {2400, 80}, {0, 0}};
static const struct note sq_bus_sure[] = {{2000, 60}, {0, 30}, {2600, 60}, {0, 30}, {3200, 110}, {0, 0}};      /* three rising steps: "found it" */
static const struct note sq_hit[] = {{3400, 45}, {0, 45}, {3400, 45}, {0, 0}};                        /* two equal high beeps: "found" */
static const struct note sq_dev[] = {{3000, 70}, {0, 25}, {1900, 110}, {0, 0}};                        /* two falling steps: "off the reference" */
static const struct { const struct note *n; const char *name; } seq_tab[SND_NSEQ] = {
    {sq_start, "seq_start"}, {sq_pin, "seq_pin"}, {sq_unpin, "seq_unpin"}, {sq_autoset, "seq_autoset"}, {sq_tour_on, "seq_tour_on"}, {sq_tour_off, "seq_tour_off"}, {sq_bus_sure, "seq_bus_sure"}, {sq_hit, "seq_hit"}, {sq_dev, "seq_dev"},
};

#ifndef HOST
static long task_pid = -1;
static unsigned t_check;
static int respawns;
#endif

#ifndef HOST
static const unsigned char duty_of[4] = {0, 6, 20, 50};       /* % per volume step; a passive piezo: less on-time = less sound (to be tuned by ear) */
#endif

#ifdef HOST
static void hlog(const char *kind, int ok)
{
    const char *d = os_getenv("OTD_TMP");
    char path[300], *p = path;
    p = put_str(p, d ? d : "."); p = put_str(p, "/sound.log"); *p = 0;
    char b[64], *q = b;
    q = put_uint(q, os_now_ms()); *q++ = ' '; q = put_str(q, kind); *q++ = ' '; q = put_str(q, ok ? "ok" : "drop"); *q++ = '\n';
    long fd = os_open(path, OS_WR_APPEND, 0644);
    if (fd >= 0) { os_write(fd, b, q - b); os_close(fd); }
}
#else
#define hlog(k, ok) ((void)(k), (void)(ok))
#endif

/* the sound task (child process) */
#ifndef HOST
static void spin_until(unsigned t0, unsigned us) { while ((unsigned)os_now_us() - t0 < us) { } }

static int use_direct(void) { return sh->direct && !sh->direct_bad; }

/* start the tone: direct registers (count / cmp) or the driver (ioctl); the register path falls back to the ioctl for good if it is not available */
static void tone_on(int duty, unsigned count, unsigned tenth)
{
    if (use_direct()) {
        if (os_buzz_direct(count, count * (unsigned)duty / 100u) == 0) return;
        sh->direct_bad = 1;
    }
    os_buzz_start(duty, (int)tenth);
}
static void tone_off(void) { if (use_direct()) os_buzz_direct(0, 0); else os_buzz_stop(); }

static void burst(int duty, unsigned us)
{
    unsigned t0 = (unsigned)os_now_us();
    tone_on(duty, BUZZ_COUNT, 1);
    spin_until(t0, us);
    tone_off();
}

static void burst_n(int duty, int n, unsigned us, unsigned gap_us)
{
    for (int i = 0; i < n; i++) { burst(duty, us); if (i + 1 < n) spin_until((unsigned)os_now_us(), gap_us); }
}

static void play_seq(int id, int duty)
{
    if (id < 0 || id >= SND_NSEQ) return;
    const struct note *s = seq_tab[id].n;
    unsigned total = 0;
    for (const struct note *p = s; p->ms; p++) total += p->ms;
    int regs = 0;                                                       /* 1: the pitch follows the timer registers inside one driver tone / direct tone */
    if (use_direct()) regs = 1;
    else if (os_buzz_pwm(BUZZ_COUNT, BUZZ_COUNT * (unsigned)duty / 100u) == 0) { regs = 1; os_buzz_start(duty, (int)(total / 100u + 2u)); }
    for (const struct note *p = s; p->ms && os_parent_alive(); p++) {
        unsigned count = p->hz ? TONE_HZ_BASE / p->hz : BUZZ_COUNT;
        unsigned cmp = p->hz ? count * (unsigned)duty / 100u : 0;
        if (regs && use_direct()) { if (os_buzz_direct(count, cmp) < 0) { sh->direct_bad = 1; regs = 0; } }
        else if (regs) os_buzz_pwm(count, cmp);
        else if (p->hz) os_buzz_start(duty, (int)(p->ms / 100u + 1u));      /* no registers: every note is a 2.7 kHz tone of its length */
        os_sleep_us(p->ms * 1000u);
        if (!regs && p->hz) os_buzz_stop();
    }
    if (regs) tone_off();
}

static void play_pcm(int vol)
{
    unsigned n = sh->pcm_n, rate = sh->pcm_rate;
    if (n > PCM_MAX) n = PCM_MAX;
    if (rate < 1 || rate > PLAY_RATE_MAX) return;
    if (os_buzz_pwm(PLAY_COUNT, PLAY_COUNT / 2) < 0) return;
    tone_on(50, PLAY_COUNT, n * 10u / rate + 2u);
    os_buzz_pwm(PLAY_COUNT, PLAY_COUNT / 2);
    unsigned t0 = (unsigned)os_now_us(), due = 0, frac = 0;
    for (unsigned i = 0; i < n; i++) {
        spin_until(t0, due);
        int a = sh->pcm[i] * vol / 3;
        os_buzz_pwm(PLAY_COUNT, (unsigned)((int)PLAY_COUNT / 2 + a * (int)PLAY_COUNT / 256));
        due += 1000000u / rate; frac += 1000000u % rate;                  /* exact: the remainder is carried */
        if (frac >= rate) { frac -= rate; due++; }
    }
    tone_off();
}

static void task_main(void)
{
    if (os_buzz_open() < 0) { sh->hw = 2; return; }
    sh->hw = 1;
    for (;;) {
        if (!os_parent_alive()) return;
        if (sh->head == sh->tail) { os_sleep_us(2000); continue; }
        unsigned kind = sh->q[sh->tail % NQ][0], vol = sh->q[sh->tail % NQ][1];
        int duty = duty_of[vol & 3];
        if (kind == SE_CLICK) burst(duty, CLICK_US);
        else if (kind == SE_TICK) burst(duty, TICK_US);
        else if (kind == SE_TICK2) burst_n(duty, 2, TICK_US, 22000u);
        else if (kind == SE_RATTLE) burst_n(duty, 3, 1500u, 5000u);
        else if (kind == SE_SEQ) { sh->busy = 1; play_seq(sh->q[sh->tail % NQ][2], duty); sh->busy = 0; }
        else if (kind == SE_ALARM) {
            sh->busy = 1;
            for (int i = 0; i < 4 && os_parent_alive(); i++) { tone_on(duty, BUZZ_COUNT, 1); os_sleep_us(80000); tone_off(); os_sleep_us(60000); }
            sh->busy = 0;
        } else if (kind == SE_PLAY) { sh->busy = 1; play_pcm((int)(vol & 3)); sh->busy = 0; }
        sh->tail++;
    }
}

#endif

void snd_init(void)
{
#ifdef HOST
    sh = os_shared_alloc(sizeof *sh);
    if (sh) sh->hw = 1;
#else
    sh = os_shared_alloc(sizeof *sh);
    if (!sh) return;
    sh->direct = (unsigned)snd_direct;
    task_pid = os_spawn_task(task_main);
#endif
    if (sh) sh->direct = (unsigned)snd_direct;
    snd_jingle_play();
}

/* respawns the task if it died (never when the buzzer is missing) */
void snd_poll(void)
{
#ifndef HOST
    unsigned now = os_now_ms();
    if (!sh || now - t_check < 2000) return;
    t_check = now;
    if (sh->hw == 2) return;
    if (respawns >= 3) { if (task_pid > 0 && os_shell_done(task_pid)) sh->busy = 0; return; }       /* the task is gone for good: do not leave the busy flag set (all clicks would be dropped) */
    if (task_pid <= 0 || os_shell_done(task_pid)) { respawns++; sh->head = sh->tail = sh->busy = 0; task_pid = os_spawn_task(task_main); }
#endif
}

static int enqueue(int kind, int arg)
{
    if (!sh || sh->hw == 2 || asleep || !snd_level) return 0;
    if (sh->head - sh->tail >= NQ) return 0;
    sh->q[sh->head % NQ][0] = (unsigned char)kind; sh->q[sh->head % NQ][1] = (unsigned char)snd_level; sh->q[sh->head % NQ][2] = (unsigned char)arg;
    sh->head++;
#ifdef HOST
    sh->tail = sh->head;
#endif
    return 1;
}

static int gate(unsigned *last, unsigned gap, int kind, int arg, const char *name)
{
    unsigned now = os_now_ms();
    int ok = snd_level && !asleep && (!*last || now - *last >= gap) && (!sh || !sh->busy);
    if (ok) { *last = now ? now : 1; ok = enqueue(kind, arg); }
    hlog(name, ok);
    return ok;
}

void snd_click(void) { if (snd_click_on && snd_level) gate(&last_click, CLICK_GAP_MS, SE_CLICK, 0, "click"); }
void snd_alarm(void) { if (snd_level) gate(&last_alarm, ALARM_GAP_MS, SE_ALARM, 0, "alarm"); }

/* geiger ticks: at most 30 per second; events that come faster are counted, and the next tick after a pile of them is a rattle (density still follows the rate) */
static void tick_kind(int kind, const char *name)
{
    if (!snd_geiger || !snd_level) return;
    unsigned now = os_now_ms();
    if (last_tick && now - last_tick > 250u) tick_drop = 0;
    if (last_tick && now - last_tick < TICK_GAP_MS) { tick_drop++; hlog(name, 0); return; }
    if (kind == SE_TICK && tick_drop >= 3) { kind = SE_RATTLE; name = "rattle"; }
    if (gate(&last_tick, 0, kind, 0, name)) tick_drop = 0;
}
void snd_tick(void) { tick_kind(SE_TICK, "tick"); }
/* a lasting condition (a bus that is wrong all the time, a glitch in every record) must not rattle for ever: the first 5 events in a row sound as they come, then at most one per second;
 * a pause of 1.5 s starts the count again */
struct sus { unsigned last_ev, last_play; int run; };
static int sus_ok(struct sus *s)
{
    unsigned now = os_now_ms();
    if (!s->last_ev || now - s->last_ev > 1500u) s->run = 0;
    s->last_ev = now ? now : 1; if (s->run < 1000) s->run++;
    if (s->run > 5 && s->last_play && now - s->last_play < 1000u) return 0;
    s->last_play = now ? now : 1;
    return 1;
}
static struct sus sus_err, sus_glitch, sus_hitick;
void snd_error(void)
{
    if (!snd_geiger || !snd_level) return;
    if (!sus_ok(&sus_err)) { hlog("tick2", 0); return; }
    gate(&last_err, ERR_GAP_MS, SE_TICK2, 0, "tick2");
}
void snd_glitch(void)
{
    if (!snd_geiger || !snd_level) return;
    if (!sus_ok(&sus_glitch)) { hlog("tick", 0); return; }
    snd_tick();
}
void snd_hit_tick(void)
{
    if (!snd_geiger || !snd_level) return;
    int ok = sus_ok(&sus_hitick);
    hlog("hittick", ok);
    if (ok) snd_tick();
}
void snd_record(void)
{
    if (snd_geiger >= 2 || (snd_geiger == 1 && rec.valid && (rec.status & 0x40))) snd_tick();   /* 0x40: the record was triggered (not a forced one) */
}

/* a tone sequence of the table (acknowledgement); 0 queued */
int snd_seq(int id)
{
    if (id < 0 || id >= SND_NSEQ || !snd_level) return -1;
    return gate(&last_seq, SEQ_GAP_MS, SE_SEQ, id, seq_tab[id].name) ? 0 : -1;
}

void snd_bus_sure(void) { if (snd_bus_on) snd_seq(SND_SEQ_BUS_SURE); }
/* the status tones of the bus view: sure = three rising steps, hit = two equal high beeps, deviation from the golden bus = two falling steps, fault (an error flag in
 * a decoded record) = the double geiger tick (snd_error, setting GEIGER, no pitch). A hit or a deviation that lasts (every record) is limited like the other lasting events:
 * five in a row sound, then one per second. */
static struct sus sus_hit, sus_dev;
int snd_status(int code)
{
    static const unsigned char seq[SND_ST_N] = {SND_SEQ_BUS_SURE, SND_SEQ_HIT, SND_SEQ_DEV, 0};
    if (code == SND_ST_FAULT) { if (!snd_geiger || !snd_level) return -1; snd_error(); return 0; }
    if (code < 0 || code >= SND_ST_N || !snd_bus_on || !snd_level) return -1;
    if (code == SND_ST_HIT && !sus_ok(&sus_hit)) { hlog("seq_hit", 0); return -1; }
    if (code == SND_ST_DEV && !sus_ok(&sus_dev)) { hlog("seq_dev", 0); return -1; }
    static unsigned last_st[SND_ST_N];                                  /* every code has its own gap: a hit and a deviation of the same record both sound, one after the other */
    return gate(&last_st[code], SEQ_GAP_MS, SE_SEQ, seq[code], seq_tab[seq[code]].name) ? 0 : -1;
}

/* signed 8-bit samples (a 1-bit sound is -127 / +127), n <= 16384, rate <= 16000 Hz; plays in the background. 0 started, <0 refused */
int snd_play(const signed char *samples, unsigned n, unsigned rate)
{
    if (!samples || !n || !rate || rate > PLAY_RATE_MAX || n > PCM_MAX || !sh || sh->hw == 2 || !snd_level || asleep) { hlog("play", 0); return -1; }
    if (sh->busy || sh->head != sh->tail) { hlog("play", 0); return -1; }
    for (unsigned i = 0; i < n; i++) sh->pcm[i] = samples[i];
    sh->pcm_n = n; sh->pcm_rate = rate;
    sh->busy = 1;
    if (!enqueue(SE_PLAY, 0)) { sh->busy = 0; hlog("play", 0); return -1; }
#ifdef HOST
    sh->busy = 0;
#endif
    hlog("play", 1);
    return 0;
}

/* the start jingle as a 1-bit sample (square wave, three rising tones) to judge snd_play by ear */
static signed char jingle_pcm[3600];
void snd_jingle_play(void)
{
    if (!snd_level || snd_jingle == 0) return;
    if (snd_jingle == 1) { snd_seq(SND_SEQ_START); return; }
    static const unsigned hz[3] = {1800, 2200, 2700};
    unsigned n = 0, rate = 12000;
    for (int k = 0; k < 3; k++) {
        unsigned per = rate / hz[k] ? rate / hz[k] : 1, len = k == 2 ? 1800u : 900u;
        for (unsigned i = 0; i < len; i++) jingle_pcm[n++] = (i % per) * 2 < per ? 127 : -127;
    }
    snd_play(jingle_pcm, n, rate);
}

/* menu (UTILITY page: entries SND_E0 .. +2, SND_E1 .. +1) */
static void demo(int e)
{
    if (!snd_level || !sh) return;
    if (e == 3) { snd_jingle_play(); return; }
    if (e == 5) { if (snd_bus_on) snd_seq(SND_SEQ_BUS_SURE); return; }
    last_click = 0; enqueue(SE_CLICK, 0); hlog("demo", 1);
}

int snd_menu_item(int e, const char **label, char *value, int *state)
{
    static const char *const lvl[4] = {"Off", "Quiet", "Normal", "Loud"};
    static const char *const gei[3] = {"Off", "Events", "Every record"};
    static const char *const jin[3] = {"Off", "Tones", "Sample"};
    switch (e) {
    case 0:
        *label = "SOUND";
        if (sh && sh->hw == 2) { put_str(value, "no buzzer"); *state = 3; return 1; }
        put_str(value, lvl[snd_level & 3]); *state = snd_level ? 1 : 2; return 1;
    case 1: *label = "KEY CLICK"; put_str(value, snd_click_on ? "On" : "Off"); *state = snd_click_on ? 1 : 2; return 1;
    case 2: *label = "GEIGER"; put_str(value, gei[snd_geiger % 3]); *state = snd_geiger ? 1 : 2; return 1;
    case 3: *label = "JINGLE"; put_str(value, jin[snd_jingle % 3]); *state = snd_jingle ? 1 : 2; return 1;
    case 5: *label = "BUS SOUND"; put_str(value, snd_bus_on ? "On" : "Off"); *state = snd_bus_on ? 1 : 2; return 1;
    case 4:
        *label = "DIRECT PWM"; put_str(value, !snd_direct ? "Off" : sh && sh->direct_bad ? "On, no regs" : "On"); *state = snd_direct ? 1 : 2; return 1;
    }
    return 0;
}

/* dir > 0 next value, dir < 0 previous, 0 = next with wrap (a click) */
void snd_menu_step(int e, int dir)
{
    static const unsigned char nv[6] = {4, 2, 3, 3, 2, 2};
    int *vp[6] = {&snd_level, &snd_click_on, &snd_geiger, &snd_jingle, &snd_direct, &snd_bus_on};
    if (e < 0 || e > 5) return;
    int n = nv[e], *v = vp[e];
    *v = dir == 0 ? (*v + 1) % n : dir > 0 ? (*v + 1 < n ? *v + 1 : *v) : (*v > 0 ? *v - 1 : 0);
    if (sh) { sh->direct = (unsigned)snd_direct; if (e == 4) sh->direct_bad = 0; }
    demo(e);
}

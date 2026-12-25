# Sound (buzzer)

Code: `target/otd/sound.c`, hooks in `menu.c` (`panel_key`, settings, UTILITY entries 9..11 and 14..15), `tour.c`, `busview.c`, `main.c`, `history.c`, `mask.c`; help texts `target/otd/sound_help.inc`; host test `tools/tests/test_otd_sound.py`.

## The buzzer hardware

* Device `/dev/dso-buzzer` (misc 10,59), driver module `tq2416_beep` (5 kB, loaded at boot, the kernel log says `dso-buzzer s3c2416-beep initialized`). The buzzer is driven by **PWM timer 1** of the SoC (pin GPB1); it is a passive transducer, so it can play any pitch.
* Interface: only `ioctl(fd, code, arg)`; `read` / `write` are not used.
  * `code` 1..99 start the tone with this **duty cycle in percent**; `arg` is the **length in tenths of a second** (the driver stops itself; `arg` 1 gives about 0.1 s).
  * `code` 0: stop at once.
  * The pitch is **fixed by the driver**: reload value 1233 at about 3.3 MHz, so about **2.7 kHz**.
  * A new start while a tone runs restarts the tone and its timer.
* Every call writes a line (`start beep`, `close beep now`) to the kernel log; the log fills with them after a few hundred clicks (reading `dmesg` for other things then shows less history).
* Not possible with the ioctl: other pitches, volume other than the duty cycle, sample playback (every call restarts the timer).
* The PWM registers (TCNTB1 = period, TCMPB1 = duty) can be written directly while a tone runs. The timer 1 clock is the PCLK divided by 20 (about 3.3 MHz); the prescaler belongs to timer 0 as well (fan / backlight) and is never touched.
* The kernel timer resolution is **5 ms** (HZ = 200, no high resolution timers): `nanosleep` sleeps in steps of 5 ms. Anything shorter has to be a spin loop.

## What sound.c does

The main loop never touches the buzzer. A caller puts an event into a ring of 8 in shared memory (the rate limits are applied there), and a **child process at the lowest priority** (`os_spawn_task`, nice 19) plays it:

| API | Sound | Limit |
|---|---|---|
| `snd_click()` | burst of 4 ms (about 11 periods of 2.7 kHz) | at most one per 40 ms, only with `click` on |
| `snd_tick()` | burst of 2.5 ms (geiger tick) | at most 30 per second (33 ms); events dropped by the limit are counted and the next tick after 3 or more drops is a **rattle** (3 bursts of 1.5 ms), so a high trigger rate sounds denser, not faster |
| `snd_error()` | double tick (bus error) | own limit 200 ms, so it is heard between the ticks |
| `snd_alarm()` | four beeps of 80 ms, 60 ms apart | at most one per 1.5 s |
| `snd_record()` | tick for every triggered record (`geiger` = events) or for every record (`geiger` = every record) | the tick limit |
| `snd_seq(id)` | tone sequence from the table (below) | one per 120 ms; clicks / ticks are dropped while it plays |
| `snd_play(samples, n, rate)` | 8-bit signed samples (a 1-bit sound is -127 / +127), n <= 16384, rate <= 16 kHz | one at a time (-1 while busy); clicks and ticks are dropped while it plays |

* Bursts of a few ms are timed by a spin loop in the child (the child is nice 19, the main loop is not slowed measurably).
* **Tone sequences** (`seq_tab` in `sound.c`, entries Hz / ms, Hz 0 = pause): START (1.8, 2.2, 2.7 kHz rising, the jingle), PIN (2.7 then 3.4 kHz), UNPIN (3.4 then 2.2 kHz), AUTOSET (three rising notes, a pause, one long 3.3 kHz), TOUR_ON (rising two notes), TOUR_OFF (falling). The pitch is set through TCNTB1 / TCMPB1 while **one** driver tone runs (one ioctl start and stop per sequence, not per note: much less kernel log). If the registers cannot be mapped, every note is a 2.7 kHz ioctl tone of the same length (rhythm only, the pitch is lost).
* **Sample playback** is PWM audio: the child starts a tone, sets the carrier with TCNTB1 = 166 (20 kHz, about 7 bits) and writes TCMPB1 for every sample at the sample rate (spin loop, exact timing with a carried remainder). If `/dev/mem` cannot be mapped, `snd_play` plays nothing. The first caller is the start jingle in the setting `jingle` = Sample (a three-tone 1-bit square wave at 12 kHz), so the user can judge it by ear. The transducer is resonant near 2.7 kHz, so speech will sound thin; the sample path is **not verified by ear**.
* Volume: the duty cycle, 6 % (Quiet), 20 % (Normal), 50 % (Loud). A first guess, to be tuned by ear (`duty_of` in `sound.c`).
* The task is started by `snd_init()` (after `menu_init`), watched by `snd_poll()` (restarted at most 3 times) and ends when otd ends. If `/dev/dso-buzzer` cannot be opened the menu shows "no buzzer" and everything is silent. The display sleep silences everything.

### Direct PWM (setting `sound_direct`, default off)

`os_buzz_direct(count, cmp)` (platform_arm.c) maps the GPIO registers next to the timer page: GPBCON bits 3:2 of GPB1 are set to `10` (TOUT1), TCNTB1 / TCMPB1 are written, TCON bits 8..11 of timer 1 are set to manual update + auto reload, then start + auto reload. Stop clears bit 8 and writes the saved GPBCON back. Only TCON bits 8..11 and GPB1 are touched; timer 0 (fan / backlight) and the prescalers never. No ioctl means **no kernel log line per click / tick / note**. If the registers cannot be mapped the code falls back to the ioctl for good (the menu then shows "On, no regs"). Listening checks on the scope are **[open]** (last section); the setting is off by default.

## Settings and menu (UTILITY page)

`settings.cfg`: `sound` 0 off, 1 quiet, 2 normal, 3 loud; **default 0 = off, the buzzer stays silent until switched on** (SOUND in the Utility menu); `click` 0 / 1 (default 1); `geiger` 0 off, **1 events (default)**, 2 every record; `jingle` 0 off, 1 tones (default), 2 sample; `sound_direct` 0 / 1 (default 0). Menu entries SOUND, KEY CLICK, GEIGER (9..11), JINGLE, DIRECT PWM (14, 15; 12 and 13 are scheme and background). `bussound` 0 / 1 (default 1), entry **BUS SOUND** on the Display page (entry 13; the System page is full: entries are `page * 16 + entry`). A press steps on and sounds one demo (click, or the jingle for JINGLE); the V0 knob in value mode steps both ways. The explanations are in `sound_help.inc`.

## Events

* Key click: every key press and every knob step (`panel_key`); fast turning gives a rattle (40 ms limit) instead of a drone.
* Geiger tick (`geiger` = events): every **triggered** record (`rec.status` bit 0x40, not the forced records of the auto trigger), a hit of the software trigger (`live_hit`, history.c: glitch, runt, width, edges, level, differs), a mask fail (`mask_fail`). The density follows the trigger rate up to 30 ticks per second, above that it is capped and the rattle shows that more events arrive. **Bus sure:** the tone sequence `seq_bus_sure` (three rising steps) once when the bus view locks on a bus (`sure()` in busview.c: once per lock, not per record; BUS SOUND off = silent). **Glitch:** every live record in which the insight engine sees a glitch feature gives one Geiger tick (`insight_on_record`, only with GEIGER on, same 30 per second limit). A bus error flag in the decoded record (`busview.c do_decode`, `nerr > 0`) gives a **double tick** (`snd_error`).
* Alarm: a mask fail with the action STOP.
* Tone sequences: start jingle (after `menu_init`), pin / unpin of a history record (`act_pin`) and of a menu entry (`toggle_pin`), autoset finished with a result (not for "no signal"), tour start / end (`tour_start`, `tour_stop`).

## Status tones of the bus view

Short codes that can be told apart without looking. The first three are tone sequences of the buzzer (one driver tone, the pitch through the timer registers, see above), switched by **BUS SOUND** (setting `bussound`, Display page entry 13) and by SOUND (volume); the double tick (and the geiger ticks) stay under GEIGER. Lasting events are limited like the others: the first 5 in a row sound, then one per second, a pause of 1.5 s starts again.

| Meaning | Name in `sound.log` | Pattern | Length | Where it comes from |
|---|---|---|---|---|
| Bus sure | `seq_bus_sure` | three **rising** steps 2.0 / 2.6 / 3.2 kHz | 330 ms | the bus view locks on a bus (`sure()`) |
| Hit | `seq_hit` | **two equal high beeps** 3.4 kHz, pause between | 135 ms | a new hit of the search condition in the stream (also a geiger tick when GEIGER is on) |
| Deviation | `seq_dev` | two **falling** steps 3.0 / 1.9 kHz | 205 ms | a new deviation from the golden bus |
| Bus fault | `tick2` | a **double tick** (two 2.5 ms bursts 22 ms apart), no pitch | 25 ms | an error flag in a decoded record (parity, framing, CRC, NACK): `snd_status(SND_ST_FAULT)`, follows GEIGER (not BUS SOUND) |
| Trigger / hit | `tick` / `rattle` | one tick / a short rattle | 3 ms | geiger |

Rising = good news, falling = off the reference, two high beeps = something found, a double tick without pitch = an error in the data, single ticks = events. Which one sounded can be read from `sound.log` on the host (`tools/tests/test_otd_ui_details.py` plays all four through the link and checks that the patterns differ in pitch course and length). Tuning by ear (pitch, length, volume) is open: nothing was heard on the device.

## Host

No buzzer and no child: every call is written to `sound.log` in `$OTD_TMP` as `<ms> <kind> ok|drop` (kinds click, tick, rattle, tick2, alarm, play, demo, seq_start / seq_pin / seq_unpin / seq_autoset / seq_tour_on / seq_tour_off / seq_bus_sure / seq_hit / seq_dev). `tools/tests/test_otd_sound.py` (11 tests) checks the click limit, the settings (sound off, click off, geiger off, jingle off), the menu entries writing `settings.cfg`, the density cap (no two played ticks closer than 33 ms, drops, rattle, at most about 30 per second), the event sources (triggered record yes / no trigger no, every record in mode 2, software trigger hits, mask fail, bus parity error = `tick2`), the sequences (start, autoset, pin, unpin), the sample jingle calling `snd_play`, and the `sound_direct` setting round trip. Tour sequences and the register paths are only compiled (ARM objects), not run.

## Limits: what only a listener can check

1. Click / tick audible and pleasant at Quiet, Normal, Loud (duty 6 / 20 / 50 %)? `CLICK_US` / `TICK_US` may need to change.
2. Geiger with a fast trigger (e.g. 1 kHz signal on auto): does it sound like a counter (about 30 ticks/s) and does the rattle sound sensible, or is it a drone? `TICK_GAP_MS` (33) and the rattle threshold (3 drops) are guesses.
3. Does the double tick for a bus error stand out from the ticks?
4. Start jingle, pin (up), unpin (down), autoset (rising then long), tour on / off: recognisable and not annoying? Do the frequencies change the pitch at all (registers path), or is it only rhythm (fallback)?
5. JINGLE = Sample: does the sample playback sound like anything (thin square wave)? If not, snd_play stays unusable and only tones are used.
6. Do key clicks come late (they wait for the child, up to about 5 ms)?
7. DIRECT PWM = On: same loudness and pitch as the driver tone? Silent? Does the kernel log stay quiet (`dmesg | tail`) and does the fan / backlight stay unaffected? If anything is odd, set it off again.

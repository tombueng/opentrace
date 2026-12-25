# 16. Sound

## Purpose

The scope has a buzzer. OpenTrace uses it for **key clicks**, **Geiger ticks** on trigger events, and a few **tone sequences** that you can tell apart without looking (start, pin, autoset, bus found, hit, deviation). **The buzzer is off by default**: nothing is audible until you switch SOUND on.
Background: [sound.md](../sound.md).

**Status.** The buzzer driver was tested on the device (2.7 kHz fixed pitch, duty cycle as volume, **[device]**). Everything else (the patterns, the Geiger rate, the tone sequences through the timer registers, the sample playback, the direct PWM path) was tested in the PC simulation only (**[host]**, sound tests, every call logged to `sound.log`).
**Nobody has listened to it on the device: pitch, length, volume and whether it is pleasant are [open].** The direct PWM path has not been run on the device at all.

## Steps: switch it on

1. `MENU-UTILITY`: the System page. **SOUND**: `Off` (default), `Quiet` (duty 6 %), `Normal` (20 %), `Loud` (50 %). A press steps on and sounds one demo click; in value mode V0 steps both ways. The volume is the duty cycle of the PWM (a first guess, to be tuned by ear).
2. Choose what you want to hear (entries on the System page):
   * **KEY CLICK** On / Off (default **On**): every key press and every knob step; fast turning gives a rattle (at most one click per 40 ms) instead of a drone.
   * **GEIGER** Off / **Events** (default) / Every record: a tick for every **triggered** record (not for forced records of the auto trigger), every software-trigger hit, every mask fail; above 30 ticks per second the rate is capped and a short **rattle** shows that more events arrive. "Every record" ticks for every acquired record.
   * **JINGLE** Off / **Tones** (default) / Sample: the start melody (three rising tones; Sample plays a 1-bit square wave through the PWM so you can judge the sample path by ear).
   * **DIRECT PWM** Off (default) / On: drive the timer registers directly instead of the driver ioctl (no kernel-log line per click). Not verified on the device; leave it off until you have listened.
3. Display page > **BUS SOUND** On / Off (default **On**): the tones of the bus view.
4. The display sleep silences everything.

## What you hear

| Sound | When | Pattern | Limit |
|---|---|---|---|
| click | key press, knob step (KEY CLICK) | burst of 4 ms (about 11 periods of 2.7 kHz) | one per 40 ms |
| tick | triggered record, software trigger hit, mask fail (GEIGER) | burst of 2.5 ms | at most 30 per second; dropped events are counted and the next tick after 3 or more drops is a **rattle** (3 bursts of 1.5 ms) |
| double tick | an error flag in a decoded bus record (parity, framing, CRC, NACK) | two 2.5 ms bursts 22 ms apart, no pitch (follows GEIGER, not BUS SOUND) | own limit 200 ms |
| alarm | a mask fail with the action STOP | four beeps of 80 ms, 60 ms apart | one per 1.5 s |
| start jingle | after the menu is up | 1.8, 2.2, 2.7 kHz rising | once |
| pin / unpin | pinning or unpinning a history record or a menu entry | 2.7 then 3.4 kHz (pin), 3.4 then 2.2 kHz (unpin) | |
| autoset | autoset finished with a result (not for "no signal") | three rising notes, a pause, one long 3.3 kHz | |
| tour on / off | the zoom tour starts / ends | rising two notes / falling | |
| **bus sure** | the bus view locks on a bus | three rising steps 2.0 / 2.6 / 3.2 kHz, 330 ms | once per lock |
| **hit** | a new hit of the bus search condition | two equal high beeps 3.4 kHz, 135 ms | the first 5 in a row sound, then one per second |
| **deviation** | a new deviation from the golden bus | two falling steps 3.0 / 1.9 kHz, 205 ms | same |
| glitch | the insight engine sees a glitch feature in a live record (GEIGER on) | one tick | 30 per second |

**Reading the codes:** rising = good news, falling = off the reference, two high beeps = something found, a double tick without pitch = an error in the data, single ticks = events.

## How it works (so you know what to expect)

* The buzzer is driven by the SoC's PWM timer 1; it is a passive transducer, so it can play any pitch, but the kernel driver fixes the pitch at **about 2.7 kHz** and only takes a duty cycle and a length. The tone sequences change the pitch through the timer registers while **one** driver tone runs (one start and stop per sequence); if the registers cannot be mapped, every note is a 2.7 kHz tone of the right length (rhythm only).
* The main loop never touches the buzzer: events go into a ring of 8 in shared memory and a **child process at the lowest priority** plays them, restarted at most three times if it dies. If `/dev/dso-buzzer` cannot be opened the menu shows `no buzzer` and everything is silent.
* The kernel timer resolution is 5 ms, so bursts of a few milliseconds are timed with a spin loop in the child; key clicks may come up to about 5 ms late.
* Every driver call writes a line to the kernel log (`start beep`, `close beep now`); after a few hundred clicks the log is full of them and `dmesg` shows less history. Direct PWM avoids this once it is verified.

## Tips

* Try `Quiet` first. With GEIGER = Events on a fast trigger (say a 1 kHz signal on auto) the ticks should sound like a counter at about 30 per second; if it sounds like a drone, tell the maintainer: the tick gap (33 ms) and the rattle threshold are guesses.
* To find out what sounded, on the host read `sound.log`; on the scope there is no log, only your ears.
* Silence one thing at a time: BUS SOUND off keeps clicks and ticks; GEIGER off keeps clicks and tones.

## Limits

* One pitch family only (about 2.7 kHz driver tone; the other pitches only through the timer registers). A sample played through PWM audio will sound **thin**: the transducer is resonant near 2.7 kHz. The sample path is not verified by ear.
* One sound at a time; a second code is dropped while the first plays; clicks and ticks are dropped while a sequence plays.
* What only a listener can check ([sound.md](../sound.md), "What only a listener can check"): audibility at the three volumes, the Geiger density and rattle, whether the double tick stands out, the jingles and whether the pitch really changes (register path) or only the rhythm (fallback), the sample jingle, late key clicks, and Direct PWM (same loudness? silent? kernel log quiet? fan and backlight unaffected?).

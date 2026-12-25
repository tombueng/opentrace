# 23. Audio, demodulation and video (web app)

## Purpose

Three widgets of the [web workbench](../../web/README.md) look at a captured signal in a way the scope's own screen cannot:

* **Audio** lets you *hear* a record (or a chain of records, or the output of the demodulator, or bus data as tones) through the sound card of the PC.
* **Demodulator** takes a record of an AM, FM or PM signal and shows the message: the envelope, the frequency curve or the phase, with carrier, modulation depth, deviation and signal to noise.
* **Video** reads analog composite video (PAL or NTSC, grey scale only): sync, levels in IRE / percent, line frequency and norm, field sync and line numbers, one line as a curve, and a **slow-scan picture** put together from lines of many records.

![Audio widget with the demodulator output of the speech-like AM source](../hero/web_audio.png)

*Simulation: the speech-like AM source on a 25 kHz carrier, demodulated (AM) and played in the Audio widget; the playhead runs over the buffer that is played, the dashed lines are the limiter.*

**What this is not.** The scope hands over a *record* of 4064 samples and then needs about 2 ms to read it out (130 to 200 records a second at best, one record per few hundred ms in the web app's live view). There is **no gapless stream**. Therefore:

* **no live radio**: a real AM station can be made audible only as chopped-up sound, FM not at all;
* **no real-time video**: of a video signal about 3 % of the lines are seen live; the slow scan is assembled from many records taken at different moments;
* a loop or a chain of records is played in sequence and the seams are **hidden by a crossfade, not repaired**.

Gapless audio, radio and video need a streaming acquisition (a later FPGA design, see the [web app roadmap](../webapp_roadmap.md)). Until then everything works on recorded or simulated signals, or on the records that arrive, and shows its gaps.

| Feature | Status |
|---|---|
| Audio processing (resampling, limiter, crossfade, loop, bat mode, WAV) with unit tests | **[host]** |
| Demodulator against synthetic AM, FM, PM signals (tolerances below), the simulator's carriers | **[host]** |
| Video: sync, norm, line frequency, field sync, line numbers, burst, slow scan on the simulator's PAL and NTSC test pictures | **[host]** |
| The three widgets in the browser with the simulator (layout, no console errors, sound context after a click in headless Chrome and in the browser pane) | **[host]** |
| Sound with real signals on a real sound card, how it sounds, how loud | **[open]** |
| Real RF signals, a real video source (levels, clamp, vertical scale of the front end), the record rate in live use | **[open]** |
| The video line trigger (or a stepped trigger delay) that the slow scan needs for the middle of the picture: not part of the link commands the page sends | **[open]** |

## Steps

### Hear a signal (Audio)

1. Open the preset **Media** (key **9**) or **Add widget > Media > Audio**. Take a record: the simulator source *Audible chord 440 / 550 / 660 Hz* is sampled at 50 kHz and sounds at its real pitch.
2. Click **Start audio**. The sound starts only after your click and fades in. The volume starts at **12 %** of the slider (-37 dB): raise it slowly. A big rise is slowed down (about a second), a fall is quick.
3. Choose the **source**: *Last record, looped*, *Recorded records, chained* (the latest 5 to 50 stored or replayed records; use *Record / replay* to play a session through it), *Live: each record once* (every record when it arrives, silence in between: this is what the dead time sounds like), *Demodulator output*, *Bus data as tones* (UART bytes, CAN ID and data, pitch by value).
4. Choose the **mode**: *Direct* plays the samples at the record rate (true pitch, for signals in the audio range) or at a rate you pick; *Bat: time expansion* plays N times slower (a 40 kHz tone at ÷10 is heard at 4 kHz and lasts ten times longer); *Bat: heterodyne* mixes with a local oscillator and low-passes, so a tone at f is heard at |f - LO| (41 kHz with a 40 kHz oscillator: 1 kHz) and the duration stays. *Speed* works like a tape.
5. Choose which scope channel goes to which ear (or mixed). **Mute** fades out and keeps playing silently, **Stop audio** fades out and suspends the sound card. **Save WAV** writes the buffer that is played (without the volume).
6. The waveform shows the buffer after normalisation and limiter (the dashed lines are the limit, 0.9), the bar the level at the output in dBFS, the text line the length of the sound and how much of the time the records cover at the current spacing.

### Demodulate (Demodulator)

1. Simulator source *AM 100 kHz carrier, 1 kHz, 50 %* (or FM, PM) on a time base of 1 us per sample (100 us/div ... set by the source). Add **Demodulator**.
2. Choose the channel and the curve: **AM** (envelope), **FM** (instantaneous frequency), **PM** (phase minus the carrier). *Whole record* or *Between the time cursors* (set the cursors in the scope view).
3. Read carrier, modulation frequency, AM depth or FM deviation (index) or PM deviation, signal to noise, the kind of modulation found, and the cycles of modulation in the record (below 2.5 the values are marked unsure).
4. *pre LP* is a low pass on the RF signal before the demodulation (for example 300k), *post LP* one on the demodulated curve (*auto* = 8 times the modulation frequency, *off* = none, or a value such as 3k). Both are zero-phase Butterworth filters.
5. Switch on **To Audio** and choose *Demodulator output* in the Audio widget to hear the message; **CSV** saves the curve.
6. With the simulator the widget shows controls for the depth, deviation, phase deviation and modulation frequency of the simulated carrier.

![Demodulator: an FM carrier with the demodulated frequency curve](../hero/web_demod.png)

*Simulation: FM, carrier 100 kHz, 1 kHz modulation, 5 kHz deviation. The widget reads 99.94 kHz, 999.8 Hz, 4.997 kHz (index 5.00), 34.5 dB signal to noise.*

### Read video (Video)

1. Simulator source *PAL test picture* or *NTSC test picture* (time base 100 ns per sample), or the *simulated line trigger* variant for the slow scan. Add **Video**.
2. **Line view**: shows the n-th line of the record (*Line of the record*) or a numbered line of the field (*Line N of the field*, from the record or, if it is not in this record, the stored copy of the slow scan). The curve is in IRE (NTSC) or percent of white (PAL), calibrated by the measured sync amplitude. Read the norm, line frequency, whether the record holds a field sync, the sync amplitude, the blanking level, sync tip, white level and whether the colour burst (4.43 / 3.58 MHz) is **present** (presence only, no colour decoding).
3. **Slow scan**: the lines of many records become a grey picture. Under *Numbers* choose where the line numbers come from: *field sync* (found in the same record: only the lines near the field sync), *sim line trigger* (the simulator starts every record on another line like a scope with a stepped video line trigger: the whole picture fills in a few dozen records) or *manual* (you say on which line the trigger point of the records lies).
4. The status line reads **"Lines captured x of 625 (PAL)"** (525 for NTSC), the picture lines found of 576 (480), the **coverage** in percent, the number of records with numbered lines, and the age of the newest and oldest line. Older lines are paler (*fade 10 s ... 10 min*); a moving part of the picture smears because its lines come from different moments. *Clear* starts again, *PNG* saves the picture.

![Video line view: one PAL line of the staircase with sync, burst and picture marked](../hero/web_video_line.png)

*Simulation: PAL, field A line 60, the grey staircase. Sync 42.9 % of white, burst present, white 99 %.*

![Video slow scan: the PAL test picture put together from 80 records with the simulated line trigger](../hero/web_video_scan.png)

*Simulation: 80 records, 576 of 576 picture lines, coverage 100 %. The moving block is smeared, because its lines come from different moments.*

## Tips

* Audio **Direct, record rate** is for signals that are already in the audio range and sampled at some tens of kHz (time base 4 ms/div and slower). For ultrasound (bats, 40 kHz) use the bat modes with a record rate of 200 kHz or more.
* A loop of a 4 ms record is a 4 ms loop: it buzzes at about 250 Hz on top of what is in it. That is what one record is. Chain records (*Recorded records, chained*) for longer sounds; at every seam the signal jumps to another moment, hidden by the crossfade.
* For AM, the record should hold several periods of the modulation (at least three) and five or more samples per carrier period. 100 kHz carrier and 1 kHz modulation fit at 1 us per sample (4 ms per record).
* The video analysis needs a sample period of 1 us or less (time base 100 us/div or faster), the burst needs 0.4 us or less.
* Free-running records number only the lines near the field sync: "only 3 of 80 records contained a field sync" is the honest message. For the whole picture the trigger point has to sit on known lines.

## Limits

* **Records, not a stream** (see Purpose): dead time of about 2 ms between records, 130 to 200 records a second at best. No live radio, no real-time video.
* **Tolerances** (against synthetic signals, 4064 samples, 30 dB signal to noise; `web/tests/media_tests.js`): carrier frequency **1 %**, modulation frequency **1 %**, AM depth **2 percentage points** (an envelope that touches zero is reported as 100 % or more), FM deviation **5 %**, PM deviation **5 %**, signal to noise estimate **2 dB**, line frequency **0.5 %** (the simulator gives better than 0.01 %). The same limits hold down to 25 dB signal to noise; at 15 dB the AM depth is within 5 points. Video sync detection recognised 20 of 20 records of both norms with noise of 3 counts on a 37 count sync (8 %), 17 or more with 5 counts, and gives up with a reason below that.
* A phase modulated carrier cannot be told from a frequency modulated one with one record: both numbers are shown.
* The demodulator uses one record; the ends of the record (5 % each) are cut because the analytic signal is not reliable there. A modulation with fewer than 2.5 periods in the record is marked unsure.
* **8 bit** samples (about 25 counts per division): the signal to noise of the quantisation alone is about 40 to 50 dB for a full-scale signal; small signals are noisier.
* **Video**: luma only (a colour picture is shown as grey; the burst is only detected), no teletext, no sync separation of weak or distorted signals, field order by the half-line phase (which field is "odd" is a convention). The 15 lines of the field sync are not picture lines: "captured x of 625" can reach 610 at most (PAL).
* **Audio** safety: sound only after a click, quiet default volume, every change faded, hard limit 0.9 on every sample, compressor as the second line. The WAV file is normalised to 0.8 and not scaled by the volume slider.
* **[open]** everything with real signals and a real sound card; the line trigger for the slow scan on the real scope.

## What needs the FPGA streaming design

A design that streams the samples without gaps would make these possible (none of it exists yet): continuous audio of a signal in the audio range, real AM and FM reception (a gapless record of a carrier, demodulated while it arrives), and real-time video (every line, 15625 per second, every field). The web widgets are written to receive records, so a gapless source would need only a feeder, not new widgets; the dead-time notes in the widgets would then disappear.

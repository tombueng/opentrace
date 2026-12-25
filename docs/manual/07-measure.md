# 7. Measurements, cards, cursors, log

## Purpose

Get numbers you can trust from the picture: the **14 measurements** on the cards with a visible spread, **cursors** for dt, 1/dt and dV, the **measurement log** to a file, and the **probe check** for compensating a probe.
All arithmetic on the device is integer (no floating point on the ARM).

| Feature | Status |
|---|---|
| Cards: stable values with `±` spread, sparklines | **[device]** (screenshot below) |
| 14 selectable measurements | **[host]** tests; the three default ones are device-checked |
| Measurement log | **[device]**: 36 rows in 35 s, 3 flash writes, 0 rows dropped, file read back over the link |
| Cursors | **[host]** (unit tests); not tested on the scope |
| Probe check | **[host]** |
| CSV to a USB stick | **[host]** |

![Measurement cards with the `±` spread (simulation)](../img/otd_ui_measure_cards.png)

*Simulation. On the scope the cards were checked with a 10 kHz test square on both channels.*

## The 14 measurements

Choose with the Measure page (`MENU-MEASURE`): F-rows CH1 CARD 1 .. 3 and CH2 CARD 1 .. 3; **each press steps to the next** in this order: **FREQ, PK-PK, SHAPE, PERIOD, DUTY, PULSE +, PULSE -, RISE, FALL, OVERSHOOT, MEAN, RMS, MIN, MAX**. DEFAULT restores FREQ, PK-PK, SHAPE. The choice is saved (`m10` .. `m22`).

| Measurement | Definition |
|---|---|
| FREQ | from the period; 5 digits when stable; digits follow the spread (2 to 5) |
| PK-PK | peak to peak (the card shows the AC RMS in the sub line while stable) |
| SHAPE | signal / sine / square, by majority vote of the window (`mixed` below 75 %) |
| PERIOD | (last - first rising crossing) / (n - 1), at least 3 rising crossings |
| DUTY | high / (high + low) of the mean pulse widths |
| PULSE + / PULSE - | mean distance rising to next falling / falling to next rising crossing; complete pulses only |
| RISE / FALL | 10 % to 90 % of the amplitude, both crossings interpolated, mean over at most 32 edges that lie completely in the record |
| OVERSHOOT | the larger of the excess above the high and below the low level, in permille of the amplitude. **Warning:** a single record samples the peak at one phase of the sample clock, so the value depends on the time base (a probe session showed 5.9 % at one time base and 15.8 % at the next for the same edge). The averaged overshoot with its uncertainty is in the signal integrity measurement ([chapter 22](22-signal-integrity.md)) |
| MEAN, RMS | over whole periods when a period was found, else the whole record; RMS = sqrt(mean of squares), AC + DC |
| MIN, MAX | extreme samples of the record |

Levels are the modes of the upper and lower half of a histogram, so a ringing edge does not move them; edges are crossings of the middle level with a hysteresis of amplitude / 8, interpolated to 1/256 sample.

### Honest resolution: `unresolved`

An edge faster than **3 sample periods** is not a measurement: two samples do not show an edge. The card then shows `<` and the value of three sample periods (for example `<600 ns`) with the amber text `unresolved`. The number is never presented as a measurement. A simulated ideal square wave is therefore always `unresolved`; a real signal with a 0.8 us edge becomes measurable from 100 ns per sample (index 12) on.

![An unresolved rise time (simulation)](../img/otd_ui_measure_unresolved.png)

*Simulation.*

### Stable values and `±`

Every quantity has a sliding window of 40 values (Acquire > AVERAGING: off = 1 value, 2 s, 4 s = 40 values (default), 8 s = 80 values; the statistics are per UI tick, about 10 per second, not while stopped). Rules:

| | Rule |
|---|---|
| spread | `(p90 - p10) / 2.56` of the window: one standard deviation for Gaussian noise, robust against outliers |
| value | median when stable, trimmed mean (middle 60 %) when the values spread |
| `±` shown | frequency, period, pulse widths, rise, fall: spread above 0.1 %; voltages: above half an ADC count; duty, overshoot: above 0.5 percentage points. Two significant digits in the `±` value when its first digit is 1 or 2, else one; the main value is rounded to the same place (`13.02 V ±0.21 V`, `2.4 V ±1.0 V`) |
| unusable | frequency above 25 % spread, or too many failed measurements: `unsteady` / `no period` |
| jump | three consecutive values far from the older window empty the window: a new signal is followed within about 0.3 s |
| time base change | starts new statistics |

Note: AVERAGING is a **statistics window** for the numbers, not averaging of the waveform (that does not exist, [chapter 10](10-curves.md)).

### Calm display: values appear after a stable phase

The statistics above follow the signal as fast as the window allows. What the **screen shows** is slower on purpose and does not move by itself ([ui/stable_display.md](../ui/stable_display.md)):

| | Rule |
|---|---|
| first value | a card, the key fact and an annotation show a number only after the signal stood still for **3 s** (at least 8 agreeing records). Until then the card says `-` and `measuring`; the toast and the annotations stay away |
| robust | the value is the median of the last 40 records; a record further than 3 median absolute deviations away (a glitch, one hop of CH2) is not counted |
| hold | an accepted value, its `±`, the labels and the texts of the cards and annotations do **not** change while the signal stays inside a dead band of **2 %** (at least one ADC count, one sample period, one point of a per cent) |
| change | a new value replaces the old one only when it stood still for the same 3 s beyond the dead band: a new frequency is shown about 3 s after it appeared, never as a flicker in between |
| restless | a frequency or time that never settles (CH2 hopping between periods: its median keeps leaving the dead band, or its spread is above a quarter of it) stays `-` / `measuring`; a shown value whose signal then stays restless for three phases (9 s) goes back to `measuring` |
| you | turning a knob (range, time base, trigger, position) starts the phase again: what was shown belongs to the old picture |
| STOP / SINGLE / FORCE | the record on the screen is measured **once, completely, at once** (no phase, no moving window, no measuring per tick); the result stays until the next run. History records likewise |

The link tables (`0x77`, STATUS) and the AUTO logic still read the plain statistics, so a PC tool sees the values as before; only the screen is calm. A test hook of the simulation: `OTD_STABLE_MS` (the phase in ms) and `OTD_CALM_SCALE` (runs the calm clock faster).

![Noisy signal: `±5.4 %` and `±1.0 V` (simulation)](../img/otd_ui_noisy.png)

*Simulation: CH1 a clean sine (`10.000 kHz`, `stable`), CH2 noise (`163 kHz`, `±5.4 %`).*

## Steps: cursors

1. `MENU-CURSOR`: the Cursor page. **CURSORS** switches them on: two dotted **time cursors** (blue, T1 / T2) and two **voltage cursors** (amber, V1 / V2). Defaults when switched on: T1 -800, T2 +800 samples, V1 +25, V2 -25 counts (not saved).
2. **SELECT** picks T1, T2, V1 or V2; **MOVE - / MOVE +** moves it (or turn the horizontal position knob `HZ-PSUB` / `HZ-PADD` on this page); **STEP** fine (1 sample / 1 count), normal (5 samples = 1 pixel / 2 counts), coarse (40 samples / 10 counts).
3. The card at the bottom left shows `dt`, `1/dt`, `dV`, `V1`, `V2`, `T1`, `T2` (times relative to the trigger point, voltages relative to the zero-volt line of CH1).
4. Time cursors range -1600 .. +1599 samples from the trigger point (the visible window at position 0), voltage cursors -99 .. +99 counts. A time cursor stays at its place in the record when the display window moves (horizontal position, [chapter 3](03-main-view.md)); one outside the window waits at its edge.

![Cursors and the value card (simulation)](../img/otd_ui_cursor.png)

*Simulation.*

While the cursors are on, nothing is moved by the channel separation, and the zoom tour refuses to start: the cursors stay true.

## Steps: the measurement log

1. `MENU-MEASURE` twice: the **Log** page. **LOG** starts and stops. A row of the **stable** values per second goes to a RAM buffer (about 40 rows) and every 10 s the buffer is appended to `/own/log/measure.csv` (6 flash writes per minute, not 60).
2. Columns: `t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv` (frequency in mHz, 0 = none found; rms and mean are AC + DC). The file rotates at 1 MB to `measure.1.csv` (at most 2 MB used).
3. ROWS, SIZE and FILE WRITES show the state; CLEAR deletes both files. The setting is saved: after a restart the log goes on.
4. Read it from the PC: `Scope.log_read()` / `log_rows()` ([chapter 17](17-remote.md)); the MCP tool `read_log` with `device`.

![The Log page (simulation)](../img/otd_ui_log.png)

*Simulation.*

## Steps: probe check (`TG-PROBECHECK`)

1. Connect the probe to the probe-compensation output (1 kHz square) and set the time base to **200 us/div to 1 ms/div**.
2. Press `TG-PROBECHECK`. A popup at the top centre shows the instruction until CH1 shows a 0.85 to 1.15 kHz signal with more than 6 counts peak to peak; then it shows the frequency, the **overshoot** (highest sample in the first quarter of a high phase above the plateau, in % of the swing) and the **top slope** (first half minus second half of the middle of the plateau, smoothed over about four records) and a verdict:

   | Verdict | Meaning |
   |---|---|
   | green **FLAT** | slope within 2.5 % and overshoot at most 5 %: compensated |
   | amber **OVER** | the top falls (slope above 2.5 %): overcompensated |
   | amber **UNDER** | the top rises: undercompensated |
   | amber **RINGING** | overshoot only |

3. Turn the trimmer of the probe until FLAT shows. Close with the key again or `FN-MZERO`. If the time base does not show complete high and low phases the popup asks for 200 us/div to 1 ms/div.

## Steps: save the numbers (`CT-STU`)

SAVE TO USB also writes `opentrace_NNNN.csv` with `channel,measurement,value,unit,usable,noisy,spread,n`, `SETUP` rows (time per div, sample period, trigger level, falling, auto) and one row per measurement of CH1, CH2 (and M while on); the units are the raw ones of the table (`mHz`, `ps`, `permille`, `uV`; `code` for SHAPE: 0 signal, 1 sine, 2 square). See [chapter 5](05-menus.md). **[host]**.

## Tips

* The sparkline shows the raw flicker that the stable value hides. A `±` together with a flat sparkline means a slowly drifting value.
* A signal with fewer than three periods in the record gives `no period`: slow the time base (autoset does this for you, [chapter 8](08-insight.md)). Frequencies above about a quarter of the sample rate cannot be measured; measuring a 10 kHz sine was checked within 0.01 % for time base indices 12 .. 20 ([device]).
* Fastest edges: switch to the time base where the edge covers at least 3 samples; below that the card says `unresolved`.
* The measurements work on the **view** of the channel: with a filter on they measure the filtered signal (the card says `(LP)`), the history and references stay raw ([chapter 12](12-math-filter.md)).

## Limits

* Voltages depend on the probe setting and the unit's calibration table; absolute accuracy is not tied to a reference voltage ([chapter 4](04-channels.md)).
* The log has no M columns (it would change the file format); the trend ring is the RAM replacement for M and for the other 12 measurements ([chapter 11](11-spectrum-trend.md)).
* A voltage at 2 mV/div with a 10x probe: one count is 0.8 mV, so the link's mV values are good to about 1 mV (the exact microvolt values are appended).
* Cursors, probe check and the CSV were not run on the real scope.

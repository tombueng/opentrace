# 12. Math and filters

## Purpose

A **third trace M** computed from CH1 and CH2 (difference, sum, product, quotient, derivative, integral) with its own cards and recognition, and per-channel **filters** (low-pass, high-pass, median of three) in front of the display and the measurements.

**Status: [host].** Math channel, filters, trend and their menus run in the PC simulation, in unit tests and the fuzzer; **there is no device measurement of M or the filters.** The ARM time of the view (about 1.5 ms) is an estimate from 35 ns per memory access.

![The Math page (simulation)](../img/otd_ui_math_menu.png)

![The math channel M in magenta (simulation)](../img/otd_ui_math.png)

*Simulation: the Math page, and M drawn in magenta as the third trace of the same sweep (also with the persistence layers, without flicker); the `M` badge in the bottom strip lights up.*

## What is raw and what is filtered

The display, the measurements (cards, STATUS, trend), the histogram and the spectrum read the **view**: CH1 / CH2 after their filters, and M computed from the *filtered* CH1 and CH2. **The raw data stay raw:** the record history, the references, the mask test, the software trigger and the search, the autoset and level helpers, the link commands for acquisition, history and references.
A filter therefore never destroys a record and a reference stays comparable. A change of a math or filter setting empties the statistics, the sparklines and the persistence layers (the numbers must not mix two signals). A stored record shown in the history view goes through the same filters.

## Steps: math channel M

1. `VT-MATH-MENU`: the **Math** page. **MATH M** switches M on (magenta trace, `M` badge lit).
2. **OPERATION** steps through: `CH1 - CH2` (differential measurement: CAN, RS-485, probes with a common level), `CH1 + CH2`, `CH1 x CH2` (power: V x I with a shunt on CH2), `CH1 / CH2` (a ratio of 1 = 32 counts), `d/dt CH1`, `d/dt CH2` (four times the slope in counts per sample), `int CH1`, `int CH2` (the *AC* integral: running sum of the signal minus its mean, with the linear drift removed; counts x samples / 16).
3. **SCALE:** `Auto` (default) or a manual shift x1/16 .. x16. Auto shrinks `-`, `+`, `x`, `/` only when the result would not fit and magnifies / shrinks `d/dt` and `int` so the peak lies in 48 .. 127; it keeps the last shift while the peak stays in 24 .. 127, so the trace does not jump. The shift in use is shown (`Auto x1/2`); the true value is M / gain.
4. **CARDS** `CH1 + M` replaces the CH2 cards by the cards of M (M CARD 1 .. 3 choose their measurements; label `M ...` in magenta). The same entry exists as Display > RIGHT CARDS = M.
5. M has the same statistics as a channel: FREQ, PK-PK, SHAPE, PERIOD, DUTY, rise, fall, MEAN, RMS, MIN, MAX are available for M and for the trend.
6. **Units:** the cards of M show the plotted value with the scale of CH1. For `CH1 - CH2` and `CH1 + CH2` with shift 0 this is the real differential voltage; for the other operations it is the display value (derivative, integral, product, ratio have other units: use the gain and the operation).

## Steps: filters

1. `VT-MATH-MENU` twice: the **Filter** page. **CH1 FILTER** / **CH2 FILTER** step off -> low-pass -> high-pass -> median.
2. **CH1 CUTOFF** / **CH2 CUTOFF** (n, in sample periods): 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 128, 256 (not for the median).
   * **low-pass:** first-order IIR `y += (x - y) / n` with 8 fractional bits, starting at the first sample (no transient from zero); 3 dB corner about `fs / (2 pi n)`; the output lags the input by about n samples (documented, not compensated; the trigger point moves by that much, measurements are not affected).
   * **high-pass:** the signal minus its low-pass, limited to 8 bits: removes offsets and drift.
   * **median of three:** removes single-sample spikes (ADC or read-out outliers) and keeps edges.
3. A card with a filter says `(LP)`, `(HP)` or `(MED)` in its label. **RAW DATA** (information) is the reminder that history and references stay raw.
4. **DETECT ON M** makes the recognition analyse M alone (a differential bus is then recognised like a single-ended signal; the found card says CH1 and the level of the found setting is kept: M has no hardware trigger).

## Tips

* Differential bus on two probes: `CH1 - CH2` plus DETECT ON M; with two identical sines `CH1 - CH2` is flat, so DETECT finds the sine normally and "nothing recognisable" on M.
* Spikes in the record (single-sample ADC outliers occur about once per two records) can be removed with the median filter; a real one-sample glitch looks the same, so switch it off when hunting glitches.
* Remember the lag of the low-pass when you read a delay off the cursors.

## Limits

* M uses 8 bit samples: a sum of two large signals saturates (auto scale shrinks it, so read M / gain). The integral needs a record of several periods and is the AC integral, not an absolute one.
* The file log of the measurements has no M columns; the trend works on M.
* THD assumes the largest peak is the fundamental; the Rect window shows sidelobes in the peak list.
* M is not annotated by the insight overlay and not separated or shrunk ([chapter 8](08-insight.md)).
* Everything here is simulation only; the link / Python API (`math_set`, `filter_set`, [chapter 17](17-remote.md)) controls it from a script, and the first run on the scope is still to be done.

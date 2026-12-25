# 22. Signal integrity

## Purpose

The scope measures how *good* a signal is, not only how big: how fast the edges are, how far they overshoot and ring, how much noise and jitter there is, whether the levels sag, whether there are glitches, whether the signal clips, whether one channel disturbs the other and whether mains hum rides on it. It does this by itself, per channel, on calm signals only, grades every value **good / ok / poor** against a table of limits, and explains each finding in large type: what you see, the exact values, the rating and what to do about it.

![Ringing: the big explanation popup (simulation)](../hero/integrity_ringing.png)

*Simulation: CH1 a square wave with ringing. The popup has four blocks: what you see, the values, the rating (red = poor, with the reason) and up to three things to do.*

| Feature | Status |
|---|---|
| Measurements and grades on synthetic signals with known values (tolerances below) | **[host]** |
| The same measurements on real records of a probe session (10 kHz square wave with asymmetric edges, 30 % overshoot with ringing, sporadic plateau glitches, 300 records at 20 ns) | **[host]** offline, with the C analysis; the records come from the scope |
| Popup, card, toast, tour with measurement lens, menu page, link command | **[host]** |
| Look on the real panel, the time cost on the ARM, the physical knobs | **[open]** |

## Steps

1. **Look**: with a calm signal on the screen (about 3 s) press **F1** (menu closed). If the scope found something to zoom to, the tour starts; if not, the explanation of the worst finding opens.
2. **Browse**: **V0 turn** goes to the next / previous finding (worst first), **V0 click** or any key closes the popup. **F1** closes it as well.
3. **Tour**: for every step the scope zooms in, shows the measurement (for edges: the last edges laid over each other, `averaging 24 edges`, then the average thick and bright, then the 10 % / 90 % lines with markers and the time arrow, then the number), then the popup. **V0 turn** steps, **any other key** ends it. Display > **TOUR TEXT** (Off / Short / Full, default Full) says how much text each step shows; Display > **TOUR SPEED** (Slow / Normal / Fast, default Normal = twice the time of Fast).
4. **The page**: the **MEASURE** key pages through MEASURE, LOG and **INTEGRITY**. The page lists INTEGRITY On / Off, the grade of CH1 and CH2, EXPLAIN (opens the popup), TOAST, SIGNAL TYPE, TOUR TEXT, TOUR SPEED and RESET; while it is open the **integrity card** shows every value of both channels with a traffic-light square (green good, amber ok, red poor).
5. **Toast**: when a channel is poor (TOAST: Only poor, default) or ok (All) and the value is calm, a card `SIGNAL QUALITY  CH1 poor: ringing 38 %` appears for 8 s. At most one per 20 s, the same finding once in two minutes; off with TOAST Off.

![The integrity card](../hero/integrity_card.png)

*Simulation: the page INTEGRITY and the card. CH1 rings (red), CH2 is a clean clock (amber only for its level of 2.4 V against 3.3 V logic).*

### The tour shows the measurement

For an edge the tour first lays the last edges over each other (`averaging 24 edges`), then draws their average thick and bright, then the 10 % and 90 % lines with markers and the time arrow, and last the number (`tr 12 ns ±3 %`). Overshoot gets the peak with a line to the final level and `+34 % / 821 mV`; ringing the period of the swing, the settling time and the swing frequency; jitter the scatter of the edge positions as bars. Then the popup.

![The tour: edges laid over each other](../hero/tour_rise_averaging.png)

*Simulation: stage 1, the edges of the last records on top of each other.*

![The tour: average with 10 / 90 % lines](../hero/tour_rise_average.png)

*Simulation: stages 2 and 3, the average with the markers, the time arrow and the number.*

![The tour: overshoot](../hero/tour_overshoot.png)
![The tour: ringing](../hero/tour_ringing.png)

*Simulation: overshoot (peak, line to the final level, `+34 % / 821 mV`) and ringing (period of the swing, settling time).*

![The tour: the popup of a step](../hero/tour_popup.png)

*Simulation: the popup of a tour step; the footer names the step.*

## What is measured

Every value is measured on the record that is shown (the 3200 samples around the trigger point), only while the signal is calm (the 3 s gate of [chapter 8](08-insight.md): the shown value changes only when the new one stood still for 3 s and 8 records) and carries its uncertainty. A value below what the 8 bit and the sampling can resolve is marked as a limit (`<`, "unresolved") and never shown as a precise number.

**The edge profile.** The edges of one polarity of many records are laid on top of each other at their 50 % crossing in steps of 1/4 sample (up to 64 edges, older ones fade). Edges of different records sit at different phases of the sample clock, so the average resolves what one record cannot: an edge of 2 samples, the true height of an overshoot that falls between two samples. Rise / fall time, overshoot, ringing and settling come from this profile. The number of edges (`aux`) is part of the result; below 6 edges or with few phases the value is flagged `estimate` or `single`.

### The quantities

| Quantity | Definition and method | Good / ok / poor | Typical causes and remedies |
|---|---|---|---|
| **Rise / fall time** | 10 % to 90 % of the swing, rise and fall **separately**, from the profile. Resolved from 1 sample (many phases) or 3 samples (one phase); below that the value is an **upper bound** ("unresolved") | share of the shorter pulse: <= 5 % / 20 % / above. An upper bound is graded only when it is already <= 5 % | load capacitance, weak driver, series resistor, probe; shorter wire, stronger driver, faster TIME/DIV |
| **Edge asymmetry** | slower edge / faster edge | <= 2 / 4 / above | current-limited or one-sided driver (a linear slow edge), pull-up / pull-down values |
| **Slew rate** | 0.8 x swing / rise time, V/ns, the faster and the slower edge | not graded | |
| **Overshoot / undershoot** | peak beyond the final level after the rising (falling) edge, % of the swing and volts, from the profile; the final level is the settled end of the pulse | digital: <= 5 % / 15 %; analog: 3 % / 10 % | probe compensation, long ground lead, driver without damping; series resistor 22 .. 47 ohm, spring ground |
| **Ringing** | first reversal after the overshoot peak, % of the swing; frequency from the spacing of the extremes (1/4 sample grid), swings seen, damping ratio from the first two peaks | digital: <= 3 % / 10 %; analog: 2 % / 6 % | line reflections, inductance of the ground lead (> 50 MHz: probe), unterminated line; series resistor, termination, shorter loop |
| **Settling** | time from the 50 % crossing to the last exit from +-2 % of the swing (not tighter than 4 sigma of the average) | share of the shorter pulse: <= 10 % / 30 %; never settling = poor | as ringing and slow edge |
| **Noise** | rms and pk-pk on the settled ends of the pulses (residual about a moving average, minus the 1/12 count^2 of the 8 bit rounding); analog: median of the 4th difference. Below 0.3 count: a limit | rms share of the swing <= 2 % / 5 %; a flat line: <= 1 / 2 counts | supply ripple, ground lead, pick-up; AVERAGING, bandwidth limit, shorter ground |
| **SNR** | (swing / 2 or pk-pk / 2.83) / noise rms, dB | >= 34 / 26 dB | |
| **Jitter** | rms of the edge times about a straight line through them (edges of one polarity on the grid of the period, extra edges of glitches left out), pk-pk, number of edges; minus the floor from noise / slope and the sampling of the edge. At least 8 edges. Within the floor: an upper bound | rms share of the period <= 1 % / 3 % | trigger noise, noise on slow edges, supply of the oscillator |
| **Duty and distortion** | high time / period (median); only graded between 30 % and 70 % (anything else may be PWM) | distance from 50 %: <= 3 / 8 points | threshold, unequal edges, divider |
| **Levels** | high and low plateau in volts (mean of the plateau) | 3.3 V logic: high 2.9 .. 3.6 V good, 2.0 .. 4.0 ok; low <= 0.4 V good, <= 0.8 V ok. 5 V logic: high 4.5 .. 5.5 V / 3.5 .. 6.0 V; low <= 0.5 V / <= 1.0 V. Analog: not graded | wrong supply, load, divider |
| **Droop** | straight line through the settled second half of each pulse, change over the pulse in % of the swing (positive = towards the middle) | <= 2 % / 5 % | AC coupling, weak supply, probe under-compensation |
| **Glitches and runts** | **plateau glitches**: a pulse narrower than a fifth of both neighbours (the short run after an edge that belongs to ringing is left out; so is the overshoot of the trigger edge). Reported with the delay after the preceding edge, width, height, and **in how many of how many records** they were seen. **Runts**: an excursion beyond 35 % of the swing that falls back without reaching the other level | none good, one ok, more poor | supply dips, crosstalk, switching loads, contact bounce |
| **Clipping** | samples at the rails (<= -126 or >= 125 counts) | < 0.2 % / < 1 % | VOLTS/DIV too small, position |
| **Crosstalk** | the other channel's edges stacked on this one (coherent average, +-sign by edge direction); % of the other channel's swing. Only when this channel is quiet (swing below a quarter of the other) and at least 4 edges. Not significant: "none visible", with the limit | <= 3 % / 10 % | coupled traces, shared ground, long parallel runs |
| **Mains hum** | Hann-windowed Fourier sum at 50 / 60 Hz and 100 / 120 Hz; only with a record of at least 40 ms (TIME/DIV slow enough), on a flat line or on a signal above 600 Hz (below that the signal's own harmonics fall on 50 Hz); 50 and 60 Hz are told apart from 100 ms | share of max(swing, 1 div) <= 2 % / 5 % | ground loop, probe pick-up, transformers |
| **DC level** | mean, volts | not graded | |

The class of the signal sets the column of the table: **Auto** (default) takes **3.3 V logic** for two-level signals with a high level of 2.2 .. 4.2 V, **5 V logic** for 4.2 .. 6.5 V, **digital other** for other two-level signals (relative limits only) and **analog** otherwise. The page entry SIGNAL TYPE forces 3.3 V logic, 5 V logic or analog.

**Overall grade of a channel:** the worst graded quantity.

## The popup

Four blocks, in this order: **WHAT YOU SEE** (one plain sentence), **THE VALUES** (exact numbers with unit and uncertainty), **RATING** (good / ok / poor in colour with the reason, the limit and what it does to a receiver) and **WHAT TO DO** (up to three concrete measures, depending on the finding: ring frequency, symmetry, class). The body text is 19 or 24 pixels high (1.9 or 2.4 times the text of the cards); the popup picks the larger size when the text fits on 800 x 480. It is a layer behind the menu and the notice ([paint_order.md](../ui/paint_order.md)) and never writes into them. Findings: ringing, overshoot, edge speed, noise, jitter, clipping, droop, glitch, crosstalk, hum, duty.

![Edge speed with asymmetric edges](../hero/integrity_slow_edge.png)

*Simulation: a slow RC edge on the rising side and a fast fall. The popup names the slow edge, the factor and the shorter pulse.*

## Limits of the measurement

* **8 bit, 25 counts per division**: one count is 4 % of a division. Noise below 0.3 count, overshoot below about 1 % of the swing and jitter below 0.3 sample cannot be told from the rounding; they are shown as limits.
* **4064 samples**, 3200 of them analysed: at slow time bases an edge is one sample, at fast ones only a few periods fit. Jitter needs 8 edges, hum 40 ms.
* **Sampling**: an edge of less than 3 samples is resolved only from many records at different phases (`estimate`); a ring above a quarter of the sample rate is flagged `undersampled` and has no frequency.
* **The front end** (bandwidth, probe) is part of the value: a 20 MHz scope cannot show a 45 ns edge exactly; the 20 MHz limit of the channel page shows whether a ring is signal or front end.
* **Harmonic distortion** (THD) of a sine is not measured here; see the FFT popup ([chapter 11](11-spectrum-trend.md)). "Distortion" here means the duty distortion.
* A signal that is its own 50 Hz (a slow sine) is not reported as hum.
* **Crosstalk and glitches** need a quiet victim and regular edges; with a bus or a burst the result may be missing.
* The values come from the calm gate: after a change they follow after about 3 s. The profile restarts when the time base, the trigger or the range changes.
* **[open]** the time cost per analysis on the ARM and the look on the real panel; the PC build needs about 0.04 ms per record and channel (without the hum analysis, which runs once per 2 s and is the dearest part).

## Tips for use

* Probe on the 1 kHz output first (PROBE CHECK): overshoot, droop and a slow edge there say more about the probe than about the circuit.
* Switch the 20 MHz bandwidth limit on and off: a ring that stays is in the signal.
* Several records matter: let the scope run 5 to 10 s before you trust an overshoot.
* The tour is the quickest way to see what was measured; V0 turn steps back and forth, the popup stays until you step or 12 s (Normal) have passed.

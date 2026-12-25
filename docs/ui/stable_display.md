# Calm display: show facts only when the signal stands still

Code: `target/otd/stat.c` (calm gate), `insight.c` (calm feature set), `ui.c` (cards, toast, still-record measurement), `overlay.c` / `vert.c` (display shift of a stopped record). Tests: `tools/tests/test_otd_calm.py`. User view: [chapter 7](../manual/07-measure.md).

## Behaviour

1. **No forced display.** When the signal is not stable, the scope shows no number, key fact, bubble or card value just because it has one. Cards show a quiet placeholder ("measuring") instead of values that jump.
2. **Outliers out.** Single records that differ from the rest (glitches, a hopping CH2) are sorted out before a value is accepted (median over a window, minimum number of agreeing records).
3. **Hold what is shown.** While the same signal is displayed, values, annotations, labels and card contents do not change unless the signal really changes (a change beyond a dead band that holds for a few seconds, or a user action).
4. **STOP / SINGLE / FORCE.** The record on the screen is measured once, calmly, and the result stays until the user runs again.
5. **Position knobs in STOP.** The stopped record is shifted in display space with the knob, the same way the live trace follows.

Values appear after about 3 s of stable signal (3.5 s with the records of the window); a signal change shows after about 3 s plus the jump detection.

## How it works

**One rule, two layers.** The statistics of `stat.c` (window of 40, jump rule, `±`) are unchanged and are still what the link (`0x77`, STATUS) and the AUTO logic read (`meas_get` / `xmeas_get`). The **screen** reads a calm copy of them (`meas_calm` / `xmeas_calm`), and the features of `insight.c` go through a calm feature set of their own. Everything shown is therefore one of the two: cards (`ui.c measure_card`), the KEY FACT toast (`tst_*`, plus its `edge trigger locked / free running` line, which flips only after the other state held for the phase), and annotations, tips, suggestions, the tour and the guide (all read `insight_get()`, which returns the calm set).

**The gate** (`stat.c`, `cq_gate`), per quantity (frequency, pk-pk, rms, shape of each channel; each of the 11 extra measurements of each channel):

| step | rule |
|---|---|
| window | `robust_med`: the last 40 values (the statistics window), outliers beyond 3 median absolute deviations (floor: two units of the quantity) dropped, median of the rest; `sig` = 1.4826 x MAD of the window |
| restless | frequency and times (period, pulse widths, rise, fall): `sig` above a quarter of the value, or fewer than 8 records, or a frequency / period spread above 25 % (`unsteady`): the quantity is not a fact, the candidate is dropped, the card stays `-` / `measuring`. Amplitudes (pk-pk, rms, mean ...) are not judged by their spread: the noise is what the `±` says |
| hold | the robust median lies within the dead band of the shown value (2 % of it, at least one unit: one ADC count, one sample period, one point of a per cent; 1 mHz; at least half the spread of a jittering value) and the usable / not usable flag is the same: **nothing changes** (value, `±`, label, text) |
| candidate | otherwise the median becomes a candidate; it is kept while it stays inside the dead band of the candidate |
| accept | candidate older than `STABLE_MS` (3000 ms) **and** at least 8 records: the shown copy is replaced by the current statistics |
| lost | a shown value whose signal stays restless for 3 x `STABLE_MS` goes back to the placeholder |
| reset | `meas_reset()` (time base, filter / math, history record, range, coupling, probe, invert) clears the shown values: a changed picture starts the phase again |

"No period" and "no edge" are facts too (a DC line): they are accepted after the same phase; "unsteady" is not, it is the placeholder.

**Features** (`insight.c`, `calm_set`): the analysis of every record (raw, kept for the sound and the scheduling) feeds one slot per kind and channel. A shown feature is kept while the new one has the same value within its tolerance (3 sigma or 2 %), the places (`x0`, `x1`) within 10 samples (2 px) and the levels (`y`, `y2`) within 2 counts; a different one must stay the same for `STABLE_MS` and 8 records; a feature that is gone leaves after `STABLE_MS`. The channel summaries (levels, flat, digital, clipped, noise; the mean of a square wave wanders by a fraction of the swing and gets a wide tolerance) are held the same way. `insight_gen()` counts accepted changes; `overlay.c` plans again when it changes (so the separation of AUTO LAYOUT and the first annotations need no other event). `stable_ms` of a shown feature counts from the start of its phase, so the overlay rules ("0.7 s") are met at once. A change by the user (`isg` in `ui_tick`: time base, range, trigger, mode, processing) drops the whole set (`insight_reset`). The overlay's `items_changed` finds nothing to refresh, so the primitives, their texts and their places stand still (the periodic re-plan keeps the same result).

**STOP / SINGLE / FORCE / history** (`ui_tick`): `still = STOP || single_done || hist_view()`. When it turns true the statistics are reset and the record on the screen is measured once (`seen_seq = rec_seq - 1`, eight identical updates so that nothing says `measuring`), `meas_set_static(1)` lets the gate accept at once, and `insight_on_record(1)` takes the features as they are. After that nothing is measured while the record stands (`PF_MEAS` does not count; test). A new record (SINGLE arrives, FORCE while stopped, history step) is measured the same way. RUN: the shown values stay and the live values go through the gate again. The sparklines draw the accepted values.

**Position knob while stopped** (`vert.c shift_view`): the hardware offset moves as for the live trace (`afe_set_pos` behind the gate; `trig_follow_position` moves the trigger level with it); the record on the screen is shifted by the same number of counts in display space: `overlay.c` keeps one shift per channel (`overlay_disp_shift`) and adds it in `overlay_ymap`, the single place all trace, reference, ghost and annotation rows go through (so persistence layers, COMPARE and annotations follow). The stored samples stay as captured. RUN, SINGLE and FORCE (or a change of time base / trigger type) clear the shift: the new record carries the position it was taken at. A change of only the trigger level (made with every position step) does not re-arm a finished SINGLE and does not drop the shift.

**Test hooks.** Link `0x6e` op 27 `[27, k]`: the text of card k as drawn and `card_changes`. `OTD_STABLE_MS` (any build) and `OTD_CALM_SCALE` (host) shorten the phase for tests.

## Limits

* **[open]** The feel of the 3 s phase on the scope's own display is still to be judged.

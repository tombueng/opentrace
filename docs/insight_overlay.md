# Insight engine, overlay, zoom tour and tips

Code: `target/otd/insight.c`, `overlay.c`, `tour.c`, `tips.c`, `guide.c`, header `insight.h`; glue in `ui.c`, `menu.c`, `link.c`, `extras.c`. Tests: `tools/tests/test_otd_insight.py`, `test_otd_guidance.py`, C harness `tools/tests/otd_insight_unit.c`. Related: [`ui/auto_mode.md`](ui/auto_mode.md) (channel separation and AUTO levels), [`ui/stable_display.md`](ui/stable_display.md) (the calm gate), manual chapter [08 Autoset, DETECT and the insight overlay](manual/08-insight.md).

![annotated](img/otd_insight_annotated.png)
![tour](img/otd_insight_tour.png)

## 1. What the user sees

* **Annotations** (menu Display > `ANNOTATE`: Off / **Auto** / Full, saved as `annot`): the scope writes onto the picture what the user would turn knobs for: a period arrow with `T` and `f`, the pk-pk arrow, dashed high / low (or max / min) lines with their values, pulse widths with the duty, burst brackets with `START` / `END`, glitches, the DC level of a flat line, clipping warnings; Full adds rise / fall time, overshoot, noise and the `±` uncertainty. Auto shows only calm values (confidence >= 50 on top of the 3 s calm gate; warnings such as clipping and glitch from 0.25 s); Full from 0.25 s and confidence 25.
* **Smart positioning** (with AUTO on): CH1 and CH2 are moved, and shrunk if needed to 70 % of a band, in **display space only** so that they never overlap: CH1 in the upper half, CH2 in the lower half. A single trace that fills the whole grid is shrunk to 80 % so that labels have room. Turning a vertical knob switches AUTO off. With the cursors on, nothing is moved (the cursors stay true). Nothing is written to the analog stage.
* **Zoom tour:** with the menu closed **F1** starts it. The scope zooms (350 ms) from the full view to a window of the record around a feature, holds 2.2 s with a caption (`TOUR 2/5  Rise time 12 ns ±3 % (10-90 %)`), zooms back (350 ms), pauses 0.8 s, next feature; two passes through up to six features (period, rise, fall, overshoot, high / low pulse, glitch, burst, block start, clipping). V0 steers it (section 4); any other key ends it at once, F1 again too; the full view is back exactly. The badge `F1 > TOUR` at the right edge shows when the scope is idle (3 s without a key) and something was found (Display > `TOUR BADGE`, saved as `tourbadge`).
* **Tips** (Display > `TIPS`, saved as `tipson`): one short line as a badge at the right edge, each function once (the seen bits are saved as `tips`), at most one at a time, 9 s apart, never while the menu is open or a key was pressed in the last 1.5 s. The same texts are the HELP page `TIPS`.

## 2. Insight engine (`insight.c`)

Runs from `ui_tick` after the stable measurements of a new record were updated (at most 10 times per second) on the view of the shown record, for CH1 and CH2. Features: `{kind, ch, conf, flags, y, y2, x0, x1, value, unc, stable_ms, aux}`.

| kind | value (unit) | place | source |
|---|---|---|---|
| period, frequency | ps, mHz | x0..x1 = the period nearest to the trigger point | stable measurement (with spread); else own edge list |
| pk-pk | uV | y..y2 | stable pk-pk |
| high / low level | uV re zero-volt line | y | plateaus of a 256-bin histogram (digital: two-peak test) or the 0.5 / 99.5 % peaks |
| rise / fall | ps | x0 = 10 %, x1 = 90 % crossing (1/16 sample) | stable rise / fall, own crossing for the place; unresolved below 3 samples |
| overshoot | permille | the peak | stable overshoot |
| duty, high / low pulse | permille, ps | the pulse nearest to the centre | stable duty and pulse widths |
| burst, block start / end | ps (length), aux = edges | first / last edge of the block nearest to the centre | edge list: gaps > 5 x median gap and > 24 samples |
| glitch | ps | the narrow pulse | pulse far narrower (< 1/4 or <= 2 samples) than regular ones, only where >= 60 % of the pulses are regular |
| DC level | uV | the middle | stable mean for a flat line |
| noise | uV rms | - | analog: median of the second difference; digital: spread around the plateaus; flat: standard deviation |
| clipping | permille at the rails | - | histogram |

`unc` is one sigma in the unit of the value, `conf` 0..100 (window fill, minus 30 when unstable, minus 25 when unresolved), `stable_ms` the time the value did not change by more than max(3 x unc, 2 %); records of a stopped scope or of the history are stable at once. A sine gets no pulse / edge features. The edge list is limited to 200 edges; a full list makes no statement about gaps. x is in 1/16 sample of the record, y in record counts, so the overlay maps them with whatever view and calibration the display uses.

**Calm feature set.** The features go through a calm gate: a shown feature is kept while the new one has the same value within its tolerance and the same places (within 2 px); a different one must stay for 3 s and 8 records; a feature that is gone leaves after the same time.

**Cost:** reported by link command `0x6e` (insight cost, average and maximum). Host build: 25-40 us average, 80-115 us worst case. On the ARM the instruction count is about 170 000 per record for the insight engine (two channels) and about 100 000 more per tick for the overlay without a re-plan, an estimated 1.1 to 1.7 ms for the engine and 1.6 to 2.7 ms with the overlay tick at 200 MHz (budget 4 ms). A re-plan (only on events, at most every 0.3 s) costs 50-300 us on the host.

## 3. Overlay (`overlay.c`)

* **Input** `struct ov_env`: grid origin and size, block size (8), pixels per count, zero row, calibration zoom per channel, record size, the two sample pointers, reserved rectangles (the overlay regions that `ui.c` has added for the popups, ticker, toast, menu columns, history hint, cursor card, knob menu), a signature of everything that moves the picture (time base, trigger, range / position generation, ...), the clock, and the text metrics of the renderer as callbacks. No 800 x 480 literal is in the code; the harness runs it on a 640 x 400 and a 320 x 200 grid.
* **Placement:** occupancy grid of 8 x 8 pixel blocks (trace columns with 3 px margin, reserved windows, everything placed before), items in priority order, longest text variant first, the nearest free rectangle to the wish, leader lines when the label sits away from its anchor, items without room are dropped (the level line is still drawn). Kinds: label with leader, horizontal dimension (arrow with text), vertical dimension (arrow in a free column between the levels, text beside it; falls back to a label when a sine fills every column), badge, caption. The labels of lines stay within 2 block rows of their line. Bus view bubbles use the same placement (`overlay_place_xlabels`).
* **Lock-in:** each placement is remembered per item and tried first on every re-plan, so it does not jump. A plan is made at once when a knob was turned, the signature changed (time base, trigger, range, position, mode), a reserved window appeared or went, the zoom window or the mode changed; after a "big change" (an item appeared or vanished) after at least 0.3 s; after 1.5 s when a text no longer fits its bubble; and every 6 s. Between plans only the texts are refreshed in place.
* **Line layer:** dimension lines, level lines, markers and leaders are rasterised into three bit planes (CH1 colour, CH2 colour, neutral). The sweep of `ui.c` draws them under the traces exactly like the cursor lines (no flicker), clipped by the overlay rectangles. Bubbles, badges and the caption are rectangles drawn by `draw_annotations()` into the back buffer, copied to the screen and registered as overlay regions. The snapshot of SAVE TO USB draws the line layer and the display transform too (not the zoom).
* **Display transform:** `overlay_ymap(c, row)` is the only place where rows are moved: `row' = anchor + (row - anchor) x scale / 256 + dy`. `ui.c` applies it to every layer the row sweep draws (live traces, persistence layers and reference curves), and a change of the transform rebuilds the layers once, so no dim copy of a trace stays at an old position.
* **Zoom:** `overlay_set_view(start, span)`; the window `[start, start + span)` is drawn over the grid width: more than one sample per column as min / max, less as straight lines between the samples. The footer and the grid labels keep the time base of the full view (the caption names the zoomed feature).
* **Self check:** after every plan the pairwise overlap of all rectangles and with the reserved windows is summed (`overlap_px`, must be 0; in the dump).

## 4. Tour (`tour.c`)

State machine ZIN, HOLD, ZOUT, PAUSE per step. Times by Display > `TOUR SPEED` (`tourspd`): Fast 350 / 2200 / 350 / 800 ms, Normal 600 / 4400 / 600 / 1600 ms (the default), Slow 900 / 6600 / 900 / 2400 ms. The hold grows by the measurement lens (stack of edges, average, lines, numbers: 4 stages of 1.2 / 0.8 / 1.2 / 0.8 s at Fast, twice at Normal) and by the explanation popup (6 s x the factor, Short 2.5 s x the factor), which stays until V0 steps on. `tourtext` (Off / Short / Full) selects the popup; the steps from the integrity findings (kinds 100 + finding: ringing, noise, jitter, droop, crosstalk, hum, duty) follow the insight steps, at most 14 steps; with text on the tour makes one pass. See [manual chapter 22](manual/22-signal-integrity.md) and `tour.c` / `integrity_ui.inc`; the steps are built from the current features (conf >= 40, stable >= 0.3 s; priority period, rise, fall, overshoot, pulse, glitch, burst, block start; CH1 before CH2; at most 6), rebuilt after the first pass. It is refused (F1 opens the menu as usual) while there is nothing to show, while the cursors are on and while the bus view is active. The first thing every key handler does is `tour_stop()` (F1 is consumed, every other key goes on with its function). During the tour `ui_tick` runs every 40 ms.

**V0 steers the tour.** Turn steps to the previous / next feature (350 ms zoom from where the picture is); the tour then waits and ends after 30 s without a key. Click keeps the measurement of the step: it goes on the next card of its channel and into the Auto overlay (settings `sub0` / `sub1` as a bit mask of feature kinds); the caption shows `[kept]`. Hold forgets everything kept and restores the cards that were replaced. Features without a card (burst, glitch, clipping, block, noise) are kept in the overlay only.

## 5. Guidance (`guide.c`, `tips.c`)

**Suggested (knob menu).** The insight features become at most 5 rules: channel clipped -> `CHn V/DIV` (up), small signal (pk-pk < 18 counts) -> `CHn V/DIV` (down), recognised bus -> Bus page `NOW` (BUS VIEW), burst -> Pulse page `TYPE`, glitch -> Acquire `HISTORY`, noisy signal -> Acquire `AVERAGING`; with the bus view also `N deviations from the golden bus` and `N hits of ...`. The list is rebuilt once per second and when the knob menu opens. The section "Suggested" (green header) sits above "Pinned"; every item is a real entry `(page, entry)`, so click and value mode work as for any entry, and the help area of the focused card starts with the reason ("CH1 clipped: turn V/DIV up"). When suggestions exist the focus starts on the first one. Switch: Display page `SUGGEST` (setting `suggest`).

**Pointer `F0 ->`.** A tip that belongs to a menu entry (the rules above, ANNOTATE, SOUND, COLOUR SCHEME) appends `F0 ->` to its badge and sets a pointer for 25 s. While it is live: F0 (or F1 when F1 is not the tour) opens the page of the entry with the cursor on it, the tile blinks (accent frame, 400 ms) and names the key to press in its corner (`F3`, or `F6` when the entry is in another column). The knob LED pulses (300 ms on / off) while a pointer is live when the LED module drives the LEDs (setting KEY LEDS: On, pulse tips). Pressing the entry clears the pointer.

**Hint arbiter.** Four systems compete for the right edge: the bus view offer card (priority 4), the auto-detect hint card (3), a tip (2), the `F1 > TOUR` badge (1). The highest live one wins; a weaker badge is withdrawn, and tips and the tour badge never show over the bus view.

**Tips** (once each, seen bits in `settings.cfg` `tips=`): contexts in priority order clipping, separated, annotate, tour, burst, glitch, noisy, small signal, zoom, knob menu, bus found, SOUND, COLOUR SCHEME, hold V0 to pin, and a welcome text 2.5 s after the very first start (12 s: `Welcome! V0: turn = browse, click = select, hold = pin`). The HELP page TIPS lists all 16.

## 6. Interfaces

* `Makefile`: `insight.c overlay.c tour.c tips.c guide.c` in CORE. `ui.c`: `build_slot` with view and display transform, line layer in `sweep`, `draw_annotations()` at the end of `ui_tick`, insight update after the measurements. `menu.c`: Display page entries `ANNOTATE`, `TOUR BADGE`, `TIPS`, `SUGGEST`; F1 / any-key hooks. `link.c`: command `0x6e`.
* Link command **0x6e INSIGHT** (reply `0xEE`): op 0 dump (header, features, primitives), 1 annotate mode, 2 forget the seen tips, 3 tips on / off, 4 tour badge on / off, 5 start the tour, 6 stop it, 7 guide dump (flags, arbiter winner, pointer, kept masks, knob menu focus, tour step, suggestions with reasons), 8 suggestions on / off, 9 queue a tip for the next idle moment. Passive ops do not wake the screen. The full list is in the [manual reference](manual/reference.md).

## Tips

* Annotate = Full when you want rise times and noise on the picture, Off for a plain trace.
* A label never covers the trace; if you miss one, the placement ran out of room: close a popup or switch the cards off.
* If the tour finds nothing (noisy signal), F1 simply opens the menu.

## Limits

* The y position of labels is block granular (8 px); the arrows are exact. Texts are English.
* Zoom is a view of the record the scope has: a window can be as small as 48 samples. The time cursors are not mapped into a zoomed view.
* Auto deliberately hides rise / fall time, overshoot and noise (they are rarely stable at 5 samples per pixel); Full shows them with `±`. A measurement kept in the tour is shown in Auto as well.
* The separation is anchored at the measured 0.5 / 99.5 % levels of the record; for a signal that changes shape quickly it follows at the re-plan rate. The M channel is not analysed and not moved.
* Trigger advice from the features: the burst rule points at the Pulse page, but nothing sets level, hold-off or pulse width from a feature.
* The HELP tabs are numbered F1..F7 although the panel has no F7 (the TIPS tab is reached with the remote key only).
* The look on the real panel, the ARM cost (estimate above) and the behaviour with the physical knobs are **[open]**; the knob logic was tested with the remote key only.

## Tests

`python3 -m pytest -q tools/tests/test_otd_insight.py` covers the features of square / sine / burst / glitch / DC / clipping / noise with their places; no label over another, over a reserved window or over a trace pixel (six scenarios, two channels, a half size grid); the separation (CH1 above CH2, identity with annotate off, nothing with cursors, register shadow unchanged); lock-in; the immediate re-plan when a window opens; the tour round trip; tips once, one at a time, 9 s apart; a reference curve that follows the separation. `test_otd_guidance.py` covers suggestions, the pointer, the arbiter, the welcome tip and the tour steering.

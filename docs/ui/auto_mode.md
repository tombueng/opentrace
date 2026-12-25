# AUTO mode: the scope helps until you take over

Code: `target/otd/auto.c` (state machine), hooks in `vert.c`, `menu.c`, `measure.c`, `snap.c`, `extras.c`, `overlay.c` (separation), `led.c` (LED), `ui.c` (status bar, COMPARE, toast). Tests: `tools/tests/test_otd_auto.py`. User view: [chapter 8](../manual/08-insight.md).

## Principles

1. **One owner at a time.** The scope owns display shift and scale only while AUTO is on. Otherwise the user does. Both never move the same trace.
2. **A touch ends it, quietly.** Any manual change of a position, range, time base or trigger level switches AUTO off at once and the LED goes dark. A short notice `AUTO off (you took over)` says why the traces stopped following the signal.
3. **Pressing is cheap, predictable and reversible.** AUTOSET with AUTO off starts it, every further press steps to the next level, after the last level one more press switches AUTO off.

AUTO is **off at every start** (the level is not saved); the first AUTOSET press is the layout level, the first autoset function comes with level 2.

## Levels

| Level | Press | What the scope may do | LED |
|---|---|---|---|
| 0 off | - | nothing on its own; annotations (if enabled) only describe, they never move traces | off |
| 1 LAYOUT | 1st | keeps CH1 and CH2 apart and inside the grid (display shift and scale only, never the analog stage) | on |
| 2 SETUP | 2nd | level 1 plus the classic autoset once (range, time base, trigger level); then keeps the signal framed when it changes a lot | on, one short blink every 2 s |
| 3 DETECT | 3rd | level 2 plus signal and bus recognition: sets up trigger / zoom for the recognised signal and offers the bus view | on, two short blinks every 2 s |
| off | 4th | back to level 0 | off |

Presses within a 3 s window are counted; a later press restarts the count but still steps. The level is shown in the status bar (`AUTO 1/3` ... `AUTO 3/3`, amber, right of the `wfm/s` text) and in the notice (`AUTO 2/3 SETUP`). The LEDs of this scope are on/off only, so blink patterns use steps of 250 ms or longer.

| Level | While on |
|---|---|
| 1 LAYOUT | `overlay.c` `plan_xform()` may separate CH1 / CH2 and shrink a trace that fills the grid (display only) |
| 2 SETUP | every 1.5 s the stable frequency / amplitude is compared with those after the autoset; a change by more than a factor of 2.6 that holds for three looks in a row runs the autoset again (at most once per 6 s) |
| 3 DETECT | `autodet_start()` as soon as the autoset has finished; the passive AUTO HINT is on whatever the setting says |

The separation needs AUTO: annotations (Auto / Full) only describe and never move a curve; with AUTO on the separation works even when ANNOTATE is Off.

## What counts as taking over

Position knobs (CH1, CH2, horizontal, trigger level), V/div knobs, the time base knob, trigger and trigger type entries, cursors, a stored setup, DEFAULT SETUP, and menu entries that change a range, coupling, bandwidth, probe, invert or channel on/off. A running autoset or DETECT is stopped **before** the manual change is applied, so nothing runs on against the hand.

Not counted: opening menus, the colour scheme, browsing with V0, pinning, history browsing, RUN / STOP, SINGLE, FORCE.

## COMPARE

Draws the **other channel faintly at the baseline of this channel**, and the reverse, so synchrony can be judged without moving the curves over each other. Menu: Acquire page, `COMPARE` Off / Faint / Strong (default Off). The other channel's zero line is mapped onto the destination's zero line, the amplitude is only ever shrunk to a quarter (Strong: a third) of the grid height; alpha 25 % (Strong 50 %). It is rebuilt with every new record and every change of position, range, time base or display mapping, is hidden while the tour zooms, and is clipped by the same rectangles as menus and toasts. Display only.

## Persistence layers

Persistence (afterglow) is **off by default** (1 layer). The layers of a channel are keyed by position, range / probe of the shown record, calibration zoom, CH1/CH2 separation, time base and processing; a change of any of these drops the older layers, so no dim copy of a trace stays at an old place after a knob move.

## KEY FACT card

`MEASURE > TOAST CH` (`toastch`): Auto (default) = the channel that has a stable signal, both channels in one card when both have one (`KEY FACT · CH1 + CH2`, `~` marks an unsteady value); CH1 or CH2 = that channel only. A channel counts when it is on, has a usable frequency and at least 8 values.

## Remote

Link `0x6e`: op 24 `[24, level | 0xFF]` sets or reads the level (reply: level, presses, touches, LED lit, autoset running, DETECT state); op 25 the key-fact text, op 26 the notice text. See [reference](../manual/reference.md).

## Limits

* **[open]** The AUTOSET LED mapping and the feel of the levels need confirmation on the scope.

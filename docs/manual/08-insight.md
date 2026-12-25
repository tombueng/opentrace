# 8. Autoset, DETECT and the insight overlay

## Purpose

Let the scope do what you would turn knobs for. **AUTO mode** keeps the traces apart and framed, **autoset** finds a time base and trigger, **DETECT** recognises buses and signal classes, the **insight engine** finds period, levels, rise times, pulses, bursts and glitches in every record, and the **overlay** writes them on the picture without covering the traces. The **zoom tour** (F1) takes you to the interesting features and back; **tips** and **suggestions** point you to the functions. Background: [insight_overlay.md](../insight_overlay.md), [auto_mode.md](../ui/auto_mode.md), [stable_display.md](../ui/stable_display.md).

![AUTO mode: two channels apart, annotated, key-fact card](../hero/annotated_auto.png)

*Simulation: CH1 sine, CH2 square on one clock. Period, frequency, duty and edge times on the trace; the card says what the signal is.*

How *good* the signal is (edges, overshoot, ringing, noise, jitter, glitches, crosstalk, hum) is measured, graded and explained in [chapter 22](22-signal-integrity.md); the tour shows each measurement and the explanation popup.

![The explanation popup: overshoot of a slow-damped edge](../hero/integrity_overshoot.png)

*Simulation: the popup of the tour / F1 for an edge with strong overshoot: what you see, the values, the rating and what to do.*

| Feature | Status |
|---|---|
| AUTO mode (levels, LED, taking over) | **[host]**; the LED mapping and the feel at the key are **[open]** |
| Autoset | **[host]** (state machine and notices); the signal chain it drives is **[device]** |
| DETECT, passive hint | **[device]**: recognised in 2.0 to 2.6 s: UART 115200 / 9600 Bd, RS-485 250 kBd, CAN 125 / 500 kbit/s with ID, DMX512, I2C 100 kHz (0x48), LIN / Modbus RTU / CAN FD (synthetic records and host simulation), SPI 1 MHz / 250 kHz, 1-Wire, WS2811 400 kHz, plus PWM, burst, ringing (signals from the ESP32 bus simulator, 0 .. 3.3 V, not real buses) |
| Annotations, separation, `F1 > TOUR` badge, welcome tip | **[device]**: tested on the scope (80 us/div); frame rate 132 .. 145 wfm/s with annotations, insight 0.5 ms per run |
| Zoom tour, tips, suggestions, pointer `F0 ->`, V0 steering | **[host]**; look and the physical knob events are **[open]** |

## AUTO mode: the AUTOSET key (`CT-AUTOSET`)

**The scope helps until you take over.** The key is a switch with levels; the LED of the key and the status bar (`AUTO 2/3`, amber, in the top bar) show the state. **AUTO is off at every start and never saved.** Status **[host]**; the LED assumption is **[open]** (see [chapter 2](02-front-panel.md)).

| Press | Level | What the scope may do |
|---|---|---|
| 1 | **1 LAYOUT** | keeps CH1 and CH2 apart and inside the grid (display shift and scale only, never the analog stage), moves labels |
| 2 | **2 SETUP** | level 1 plus the classic autoset **once** (below), then keeps the signal framed: when frequency or amplitude change by more than a factor of 2.6 and stay so (three looks, 1.5 s apart) the autoset runs again, at most once per 6 s |
| 3 | **3 DETECT** | level 2 plus DETECT (below) after the autoset, with the passive AUTO HINT on; the card and the notice say what it found |
| 4 | off | AUTO off, a running autoset or DETECT stops |

Presses inside 3 s are counted; a later press still steps to the next level. The first press does **not** run the autoset; press twice for the classic autoset.

**Taking over.** Any change by hand switches AUTO off **at once**: a position knob (CH1, CH2, `PZERO`), VOLTS/DIV, TIME/DIV, the trigger level knob, keys and the trigger pages, a cursor, an entry of the channel page (coupling, bandwidth, probe, invert, on / off), a stored setup or DEFAULT SETUP. The LED goes dark within the 20 ms of its next poll, the separation is released within one tick, a running autoset / DETECT is stopped before your change is applied (so nothing runs on against your hand), and **once** the notice says `AUTO off (you took over)`. Browsing menus, V0 navigation, a colour scheme, pins, history browsing, RUN / STOP do **not** count. **Without AUTO nothing moves a curve:** the annotations (ANNOTATE) only describe the signal.

**LED.** Steady on at level 1; at level 2 it drops out for 250 ms once every 2 s, at level 3 twice. The LEDs of this scope are on / off only, so the pattern uses steps of 250 ms.

## Autoset (level 2 of AUTO)

A state machine that advances once per new record: rising edge, auto trigger, run; measure CH1 (CH2 if CH1 is flat) at the current time base; with no period found try the time bases 14, 13, 15, 12, 16 ... 22; with a frequency pick the time base whose 16 visible divisions show **3 to 5 periods** (else the closest to 4), measure again and correct if needed (at most two corrections);
put the trigger level in the middle of the signal (CH1 only). The notice says what it found (`autoset: 10.00 kHz sine`); a flat signal ends with `autoset: no signal` and changes nothing but edge / auto / level 0. Timeout 25 s. Autoset and DETECT exclude each other; a finished autoset with a result plays a short rising tone sequence (if sound is on).
**Autoset never writes the analog stage** (V/div, position, coupling stay as they are): if the signal clips, the tips and suggestions tell you to turn VOLTS/DIV.

## DETECT

Starts the automatic recognition: Acquire page entry DETECT (row 5) or Display page DETECT (pressed while running: cancel).

1. The scope saves the present setting and probes the time bases **11, 13, 15, 17, 19, 21** through the normal acquisition path (rising edge, auto, run; the level goes to the middle of CH1 as soon as there is a signal). An amber card `DETECT running` shows the step (`timebase 13 (2/6)`).
2. Every record gives its best card; the time base with the best score wins (a decoded bus scores its confidence, reduced when partial or below 8 samples per bit; ties go to the faster one). The time base the best card recommends is probed as a seventh step when it was not among the six.
3. The winner is configured and shown as a card for 30 s: title (`CAN 500 kbit/s ID 0x2B0`), decoded text, `tb 13 (200 ns/pt), valid`. **Green** = valid bus, **blue** = signal class, **amber** = weak.
4. Nothing recognisable: the previous setting comes back (also stopped mode) and the card `Nothing recognisable` shows for 12 s.

![CAN 500 kbit/s recognised and decoded](../hero/can_decoded.png)

*Simulation: a CAN bus recognised and shown in the bus view ([chapter 9](09-bus-view.md)).*

**AUTO HINT** (Display page, default on, `hint`): the passive part. Every 2 s one record of the present time base is analysed; a decoded bus with confidence of at least 80 % that is the top result three times in a row gets a green card `seen at tb 13 (setting unchanged)` for 6 s. The setting is never touched.
With the bus view active the passive analysis feeds it ([chapter 9](09-bus-view.md)). **DETECT ON M** (Filter page) analyses the math channel M alone, for differential buses ([chapter 12](12-math-filter.md)).

The on-device recognition agrees with the PC library on 190 of 192 recorded signals.

## The insight overlay (annotations)

**Display > ANNOTATE: Off / Auto (default) / Full** (setting `annot`). The scope writes onto the picture what you would turn knobs for (it only *describes*; moving the curves is AUTO's job):

* a **period arrow** with `T` and `f`, the **pk-pk arrow**, dashed **high / low** (or max / min) lines with their values, **pulse widths** with the duty, **burst** brackets with `START` / `END`, **glitches**, the **DC level** of a flat line, **clipping** warnings (`CH1 CLIPPED`);
* **Full** adds rise and fall time, overshoot, noise and the `±` uncertainty.
* **Auto** shows only calm values (confidence of at least 50 % on top of the 3 s calm gate below; warnings such as clipping and glitch from 0.25 s); **Full** from 0.25 s and confidence 25. A measurement you kept in the tour is shown in Auto as well.

**Calm annotations:** a feature is accepted only after it stood still for 3 s (value inside its tolerance, places inside two pixels, at least 8 records); the accepted set does not change while the signal stands, a feature that is gone leaves after the same time, a single record with a glitch changes nothing, and what you turn (range, time base, trigger, position) starts the phase again. A stopped record is taken as it is, at once.

**Smart positioning:** labels are placed on a grid of 8 x 8 pixel blocks, in free areas, and **never overlap** the traces, each other or a popup (checked in the tests from the samples, six scenarios, two channels). A placement stays for 1.5 s (lock-in); a knob turn, a changed window or zoom or a new popup re-plans at once.
**Channel separation (AUTO 1 and up):** CH1 is moved to the upper half and CH2 to the lower half of the grid and shrunk to at most 70 % of a band if needed, **in display space only**; a single trace that fills the whole grid is shrunk to 80 % so that labels have room. Without AUTO nothing is moved, whatever ANNOTATE says; turning a knob switches AUTO off, so the separation does not fight the hand. With cursors on, nothing is moved. This is not a shadow: see [chapter 10](10-curves.md).

![Annotated two-channel view with the `F1 > TOUR` badge (simulation)](img/main_auto.png)

*Simulation: CH1 a square wave (period, high / low, pk-pk, pulse width arrows), CH2 a 5 kHz sine, separated. The badge `F1 > TOUR` at the right edge shows when something was found and the scope is idle.*

## The zoom tour (F1)

With **the menu closed press F1**.

1. The scope zooms (600 ms, Normal speed) from the full view to a window of the record around a feature and shows the measurement: for **edges** first the last edges laid over each other (`averaging 24 edges`), then their thick bright average, then the 10 % and 90 % lines with markers and the time arrow, then the number (`tr 12 ns ±3 %`; for overshoot the peak with a line to the final level `+8.2 % / 0.41 V`, for ringing the period of the swing and the settling time, for jitter the scatter of the edge position as bars). Then the **explanation popup** of the step stays until V0 steps on or 12 s have passed ([chapter 22](22-signal-integrity.md)). The caption says `TOUR 2/5  Rise time 12 ns ±3 % (10-90 %)`. The steps are period, rise, fall, overshoot, high / low pulse, glitch, burst, block start, clipping and, from the integrity measurement, ringing, noise, jitter, droop, crosstalk, hum and duty; at most fourteen. **Display > TOUR SPEED** (Slow / Normal / Fast) sets the time: Fast is 350 ms zoom, 2.2 s hold, 0.8 s pause, Normal twice as long, Slow three times; **Display > TOUR TEXT** (Off / Short / Full) sets the popup. With text on, the tour makes one pass, with Off two.
2. **V0** steers it: turn = previous / next feature (350 ms zoom from where the picture is; the tour then waits and ends after 30 s without a key); **click keeps** the measurement of the step (it goes on the next card of its channel and into the Auto overlay, the caption shows `[kept]`); **hold clears** everything kept and restores the replaced cards.
3. **Any other key ends it** at once (F1 again too); the full view is back exactly.

The badge `F1 > TOUR` appears at the right edge after 3 s without a key when something was found (Display > TOUR BADGE, `tourbadge`). The tour refuses to start with the cursors on or while the bus view is active. Zoom is a view of the 4064 samples the scope has (a window can be as small as 48 samples); the time cursors are not mapped into a zoomed view.

## Tips, suggestions and pointers

* **Tips** (Display > TIPS, `tipson`): one short friendly line at the right edge, each function once (the seen bits are saved as `tips`), at most one at a time, 9 s apart, never while a menu is open or a key was pressed in the last 1.5 s. The 16 texts are also the help page TIPS; examples: `F1 (menu closed) > a guided tour of this signal`, `Clipped: turn VOLTS/DIV up`, `Bus found: Bus page > NOW opens the BUS VIEW`,
  `Hold V0 on an entry to pin it: pins come first`, and a welcome (`Welcome! V0: turn = browse, click = select, hold = pin`, 12 s, 2.5 s after the very first start).
* **Pointer `F0 ->`:** a tip that belongs to a menu entry adds `F0 ->` and sets a pointer for 25 s: press F0 and the page opens with the cursor on the entry, the tile blinks and names the key to press ([chapter 5](05-menus.md)); the knob LED (V0) blinks 300 ms on / off in the same time when the LED module drives the LEDs ([chapter 2](02-front-panel.md)). Pressing the entry clears the pointer.
* **Suggested (knob menu):** up to five rules turn the findings into entries at the top of the knob menu: channel clipped -> `CHn V/DIV` (up), small signal (pk-pk below 18 counts) -> `CHn V/DIV` (down), recognised bus -> Bus page NOW, burst -> Pulse page TYPE, glitch -> Acquire HISTORY, noisy signal -> Acquire AVERAGING, a saved setup that differs from the present one
  ("Saved setup A: 10.0 kHz SINE"), and with the bus view `N deviations from the golden bus` and `N hits of ...`. The list is rebuilt once per second and when the knob menu opens; the focused suggestion shows its reason ("CH1 clipped: turn V/DIV up"). Switch: Display > SUGGEST (`suggest`).
* **Who may talk:** four systems compete for the right edge and the highest wins: bus view offer card (priority 4), DETECT hint card (3), a tip (2), the tour badge (1). A tip or badge is withdrawn while a stronger one is live, and never shows over the bus view.

## Tips for use

* Turn ANNOTATE to **Full** when you want rise times and noise on the picture, to **Off** when you want the plain trace for a photo.
* A label never covers the trace, so if you miss one the placement ran out of room: close a popup or widen the free area by switching the cards off.
* The tour needs features with confidence of at least 40 and stable for 0.3 s: with a noisy signal it may find nothing and F1 then simply opens the menu.

## Limits

* The M channel is not analysed and not moved. "Auto" deliberately hides rise / fall time, overshoot and noise (they are rarely stable at 5 samples per pixel).
* The y position of labels is block granular (8 px); the arrows are exact. Texts are English.
* Trigger advice from the features: the burst rule points at the Pulse page, but nothing sets level, hold-off or pulse width from a feature yet.
* Cost on the ARM: the insight engine takes 0.45 to 0.5 ms per run on the device (max 1.5 ms), the overlay plan 3.8 ms, one plan per 0.3 to 1 s; the look on the real panel with the tour, the suggestions and the physical knob events is **[open]**.

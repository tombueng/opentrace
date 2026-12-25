# 10. Dimmed curves: persistence, references, compare, separation

## Purpose

Several things on the screen are drawn **dimmed**, and they come from different places. This chapter lists **every** dim curve the firmware can draw, says where each one comes from, how to tell them apart, and how to use them on purpose.
**Persistence layers** ("shadow curve") are the two previous pictures of the trace, drawn at lower intensity behind the newest one. They are **off by default** (PERSISTENCE = 1 layer); switch them on to see what is not synchronous. They are a small, fixed feature, not a phosphor simulation.

Status: persistence layers and references were drawn on the scope (**[device]**); **COMPARE** is **[host]** (section 5). The channel separation was tested on the scope; the bus view curve is **[host]**.

## What can be dim on the screen: the whole list

| # | Dim curve | Where it comes from | Intensity | Controlled by |
|---|---|---|---|---|
| 1 | **Persistence layers** ("shadow curve"): the same channel at the previous one or two drawn records | the last **3** drawn pictures of every channel (CH1, CH2 and M) are kept; PERSISTENCE says how many are drawn: the newest solid, the older ones fade | newest 100 %, one older 43 %, two older 22 % (of the channel colour, blended into the background) | Acquire > **PERSISTENCE** 1 / 2 / 3 layers (`persist`, default **1** = off) |
| 2 | **Reference curves** R1 .. R4 | a record you stored with the Reference page (a channel pair with its time base), drawn thin behind the live traces | 35 % (alpha 90 of 255) in the colour of its channel | Reference page: **STORE**, **SHOW**, **ALL**, **CLEAR** |
| 3 | **Dimmed curve in the bus view** | the real record, drawn in the background of the Timeline so the decoded events stand out | dimmed | Bus page > **CURVE** Real / Rebuilt / Both |
| 4 | **COMPARE**: the other channel, drawn faintly at the baseline of this one | the shown record of CH1 / CH2, each drawn at the zero-volt line of the other channel | 25 % (Faint) or 50 % (Strong) | Acquire > **COMPARE** Off / Faint / Strong (`compare`, default **Off**) |
| 5 | the **overlay lines** (dimension arrows, dashed level lines) | the insight overlay, drawn *under* the traces | slightly transparent (alpha 235) | Display > ANNOTATE |
| - | *not dim, but easily taken for a ghost:* the **channel separation** | CH1 and CH2 moved apart and shrunk **in display space**, so each looks different from the "true" position | solid | **AUTO** on (the `CT-AUTOSET` key, [chapter 8](08-insight.md)); never by the annotations alone |

M (the math channel) has persistence layers of its own in magenta. A channel that is switched off draws no layers.

![PERSISTENCE 1 (default): one solid curve per channel (simulation)](img/persist_1.png)

![PERSISTENCE 3: the same signals, CH2 (not the trigger source) shows its two older pictures dimmed (simulation)](img/persist_3.png)

*Simulation: CH1 is a 10 kHz sine and the trigger source, CH2 a 7.3 kHz sine that is **not** synchronous with the trigger. With one layer (top) CH2 is a single trace; with three layers (bottom) the two older CH2 pictures appear dim at other phases. The trace of CH1 stays sharp because it is locked to the trigger.*

## 1. The persistence layers ("shadow curve")

**What it is.** After every picture that is drawn, `otd` keeps the trace as a *slot* (a list of vertical spans per pixel column). Three slots per channel are alive; PERSISTENCE decides how many the row sweep draws (default 1: only the newest). The row sweep draws them together: where the newest picture has a pixel, the pixel is solid; where only an older picture has one, it is blended at 43 % (one picture old) or 22 % (two old) of the channel colour into the background.
No pixel is drawn twice in one pass, so there is no flicker.

**Why is CH2 usually the one with a shadow?** The hardware trigger works on **CH1 only**. Everything on CH1 is locked to the trigger point, so successive pictures lie on top of each other and the shadow hides behind the solid trace. CH2 is only synchronous with CH1 if it comes from the same source; any phase difference, jitter, or an asynchronous signal makes CH2 land at a different place every record, and the older pictures
show as dim copies. That is exactly what the picture above shows. If both channels carry the same synchronous signal you will see almost no shadow at all.

**What the layers are, precisely** (so you do not expect more):

* They are **the last three drawn pictures**, not the last three records. While the acquisition runs the screen takes a new picture at most every 40 ms (and at most every five draw times; the acquisition itself goes on at full speed). At 100+ records per second the layers are therefore pictures about 40 ms or more apart, not consecutive records.
* They are **not a decaying phosphor**: the fade is three fixed steps (100 / 43 / 22 %), nothing depends on how often a pixel was hit and nothing fades with time. There is **no infinite persistence, no colour grading by frequency of occurrence, no peak-detect and no averaging of the waveform** (the AVERAGING entry averages the *numbers*, [chapter 7](07-measure.md)). Those are on the roadmap, not in the firmware.
* A **stopped** scope keeps its last three pictures; so a frozen screen still shows the shadow. In the **history view** only one layer (the shown record) is drawn.
* The layers are **dropped** (and the next picture starts a new set) whenever something changes that decides **where the trace stands**: its **position**, its **range or probe**, the **time base**, the display mapping (calibration zoom, the AUTO separation of CH1 / CH2), invert, a filter or the math setting; also when you enter or leave the history view or the zoom of the tour is used. They are never redrawn from the old pictures: a layer is only worth showing at the place where it was taken, so after you move a trace there is **no dim copy at the old position** (covered by a regression test).
* The traces are drawn in the colour of the channel; a channel's persistence layer is never drawn over a newer layer of the same pixel.

**Steps (use it on purpose):**

1. **See what is not synchronous.** Set PERSISTENCE to 3 (it is 1 by default) (Acquire page, `MENU-ACQUIRE`, row 3, or the knob menu). Look at CH2 (or CH1 when you trigger on something else): a jitter band means jitter in time, a second shadow at another amplitude means the signal changed between pictures, a thick dim band behind a solid trace means a slowly drifting signal.
2. **See that something happened.** A rare change (an amplitude step, a different pulse) shows for two pictures in dim colour, then goes. This is a quick look, not a capture: for rare events use the software trigger or the history search ([chapter 6](06-trigger.md), [13](13-history-search.md)).
3. **Calm the screen.** PERSISTENCE 1 gives one clean trace per channel (also for photos and for `CT-STU`, whose screenshot never contains persistence layers).
4. **Confirm what you are looking at.** If you are unsure whether a dim copy is persistence: set PERSISTENCE to 1. If the copy disappears it was persistence.

## 2. Reference curves (R1 .. R4)

**What it is.** A reference is the **channel pair of one record** (2 x 4064 samples) together with its time base, trigger slope, level and sensitivity, kept as a file `/own/ref/rN.ref` (8160 bytes) so it survives a reboot. Up to **four** (R1 .. R4). It is drawn **thin (one pixel column per sample group, like a trace) and dim (35 %)**, in the colour of its channel,
**behind** the live traces: where a live pixel is, the live trace wins; only pixels that are neither live nor cursor are written. It is drawn **only while the time base of the shown record equals the time base of the reference** (a reference of 2 ms/div at 5 ms/div would be a lie): then the menu's TIME BASE row turns grey with `!` and the link says `matches = 0`.
References are **not** drawn in the zoom tour, are not part of a `CT-STU` screenshot, and a filter never changes them (they hold raw data).

**Steps:**

1. Get a record you like on the screen: a live picture, or stop and browse the history to the record you want ([chapter 13](13-history-search.md)).
2. `MENU-SR` opens the **Reference** page. **SLOT** picks R1 .. R4; **STORE** copies the *shown* record (live or from the history) into it and writes the file (the only flash write; a half-written file never replaces a good one). The value of SLOT shows `shown`, `hidden` or `empty`.
3. Change something (the circuit, a parameter, the signal source). The stored curve stays behind the live traces: you see the difference as the dim curve peeking out from behind the solid one.
4. **SHOW** on / off per slot (saved as `refshow`); **ALL** hides or shows all; **CLEAR** deletes the slot and its file; **FILE** says `saved` or `RAM only`.

![Simulation: a stored 10 kHz reference behind a live 13 kHz signal](img/reference_dim.png)

*Simulation: R1 was stored from a 10 kHz sine on both channels, then the source changed to 13 kHz: the dim curves are the stored references, the solid curves the live signal.*

**Use it on purpose:**

* **Before / after:** store, change, compare (a filter capacitor swapped, a probe changed).
* **Golden waveform:** store a good record, then switch on the **mask test** against it ([chapter 14](14-mask.md)): the scope counts how often the live signal leaves a tolerance band around the reference. The band itself is not drawn, only the reference.
* **A good record out of the history:** stop, browse to the record, STORE.

## 3. The bus view curve

In the bus view the real curve is drawn dim *under* the decoded events (Timeline layout) so the events stand out; CURVE = Rebuilt draws the ideal curve from the events alone as a bright line, Both draws both ([chapter 9](09-bus-view.md)). The persistence layers are not part of it.

## 4. The channel separation: not a shadow, but it looks like one

With **AUTO on** (AUTOSET pressed, [chapter 8](08-insight.md); the LED shows it) the two traces are moved apart and shrunk, **in display space only**; without AUTO nothing is ever moved, whatever ANNOTATE says: the analog stage is not written (a test checks that nothing is written). If the same curve appears twice at **different heights**, one of them is a **reference stored under the other mapping**, or an old picture
from before the mapping changed. Both are covered: every layer the sweep draws (live, persistence, reference) uses the same display mapping, and a changed mapping rebuilds the reference layers.

If a ghost appears with **no** reference stored, clear the references first (Reference page, CLEAR) to rule them out. Details: [insight_overlay.md](../insight_overlay.md).

## 5. COMPARE: the other channel at this baseline

**What it is.** Judging whether CH1 and CH2 are synchronous normally means moving the curves over each other. COMPARE leaves them where you put them and draws, **faintly, the other channel at the baseline (zero-volt line) of this one, and the reverse**: CH2 in the CH2 colour hangs on the CH1 baseline, CH1 in the CH1 colour on the CH2 baseline. Only shape and timing are meant: the amplitude is **only ever shrunk** (never enlarged) so that the ghost fits into a quarter of the grid height (Strong: a third), so it does not hide the own trace.
**Display only**; the analog stage is never written. **Acquire > COMPARE** (the Display page already holds the 16 entries a page can have): **Off** (default), **Faint** (25 %), **Strong** (50 %), saved as `compare`.

**How it behaves.** It is a layer of the same system as the reference curves: under the live traces, clipped by menus and popups (it never writes into a menu), part of the one-write-per-pixel row sweep (no flicker; the flicker meter of the paint tests counts none). It is rebuilt with every new picture and at once when a position, a range, the time base or the display mapping changes, so it follows the baseline when you turn the position knob and is **not** left at the old place. It needs both channels on; it is hidden while the zoom tour is active.

**Steps:** 1. Acquire page (`MENU-ACQUIRE`), entry COMPARE, press: Faint. 2. Turn the CH1 position knob: the faint CH2 curve rides on the CH1 baseline, the CH1 curve rides on the CH2 baseline. 3. Press again for Strong, again for Off.

## Which dim curve is it? A short key

| What you see | Most likely | How to check |
|---|---|---|
| a dim copy of a channel at about the same place, shifted in time or amplitude, changing from moment to moment | persistence (1), only if you set PERSISTENCE above 1 | PERSISTENCE = 1 makes it go |
| a dim thin copy that does **not** change while the live signal changes, still there after RUN / STOP | a reference (2) | Reference page: SLOT shows `shown`; ALL hides it |
| it only appears at the time base where you stored it, and is gone at another | a reference (2) | change TIME/DIV; the TIME BASE row says `!` when it does not match |
| dim curves behind decoded bars, text over a curve | bus view (3) | Bus page CURVE |
| the same curve twice, one clearly higher / lower | a stale reference, the AUTO separation or COMPARE (4, 5) | turn a knob (AUTO goes off, the separation with it); COMPARE Off; clear references |
| dim dashed lines and arrows | the overlay lines | ANNOTATE Off |

## Tips

* The shadow is *the* quick answer to "is CH2 locked to CH1?". If the shadow band is wide, trigger on a signal that is, or use the history to compare.
* Pin PERSISTENCE and ANNOTATE in the knob menu ([chapter 5](05-menus.md)): flipping between a clean and a "busy" picture is then one click and two turns.
* A stored reference at a different time base is not lost: switch back to its time base and it shows again.

## Limits

* At most three layers (default one), fixed intensities. No decay, no infinite persistence, no waveform averaging, no frequency-graded colour. The persistence layers belong to the **live** view; the history view shows one layer.
* Four references; a reference is a **record**, not a drawn mask: the tolerance band of the mask test is not drawn.
* Persistence layers, references and cursors are **not** in the `CT-STU` screenshot.
* A reference keeps its time base, not its vertical scale: after a range change it is no longer comparable.
* COMPARE costs two more layers in the sweep (about as much as two reference curves). **[host]**: not tested on the scope yet.
* Layers cost memory accesses in the sweep (three slots per channel of 4.2 KB); the sweep is cache bound on the ARM.

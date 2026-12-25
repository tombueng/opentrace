# 2. Front panel: keys, knobs, LEDs

## Purpose

Name every key and knob the way the firmware sees it, say what it does under OpenTrace, and describe V0, the multi-purpose knob, in detail. The key and
encoder map of the DSO5072P is built in (**[device]**); a `/own/ui/keys.cfg` overrides them.
What each key does **in the menus** is in [chapter 5](05-menus.md); this chapter is about the hardware.

A plain key acts when it is pressed (except V0, see below). A **rotary encoder** gives four steps per click of a knob; the order tells the direction. The key table is in [reference.md](reference.md).

## The keys

| Group | Key (firmware name) | Function under OpenTrace |
|---|---|---|
| **Soft keys** | `FN-0` .. `FN-7` | the soft keys beside the screen; with the default `F KEYS = F0 = menu`: **F0 = MENU ON/OFF**, **F1 .. F5 = the five rows** of the open menu column, **F6 (printed MODE) = next column** ([chapter 5](05-menus.md)). With the menu closed F0 opens the last page; F1 with the menu closed starts the zoom tour when the scope has found something |
| **Control** | `CT-AUTOSET` | **AUTO mode** (off at every start): 1st press LAYOUT (keeps the channels apart, no autoset yet), 2nd SETUP (the classic autoset), 3rd DETECT, 4th off; any change by hand switches it off; the LED shows the level ([chapter 8](08-insight.md)) |
| | `CT-RS` | RUN / STOP (from SINGLE: run) |
| | `CT-SINGLESEQ` | single record; this model has no SINGLE key; SINGLE is also an entry on the Acquire page |
| | `CT-HELP` | help page over the grid (tabs KEYS, KNOBS, MENUS, STATUS, FILES, ABOUT, TIPS); HELP again closes it. A long press ("hold HELP") does not exist: key releases are not evaluated |
| | `CT-DS` | DEFAULT SETUP: press twice within 3 s ([chapter 15](15-setups.md)) |
| | `CT-STU` | SAVE TO USB: screenshot and CSV to a stick at the front port ([chapter 5](05-menus.md)) |
| **Menus** | `HZ-MENU` | Horizontal page (time per division) |
| | `TG-MENU` | Trigger page, 2nd press Trigger type (Edge / Pulse / Overtime), 3rd closes |
| | `MENU-ACQUIRE` | Acquire page (run / stop, single, persistence, averaging, DETECT, history, setups A / B) |
| | `MENU-DISPLAY` | Display page (cards, popups, brightness, annotations, tips, UI zoom, V0 speed); pressed a second time while a bus view is offered or active: the page Bus (otherwise a second press closes the page; the page Bus is always in the knob menu) |
| | `MENU-MEASURE` | Measure page, 2nd press Log, 3rd closes |
| | `MENU-CURSOR` | Cursor page, then History, Search, SW trigger, then closes |
| | `MENU-SR` | Reference page (R1 .. R4), 2nd press Mask, 3rd closes |
| | `MENU-UTILITY` | System page (sleep, info, dead time, key LEDs, sound, colour scheme, background, ...) |
| | `VT-MATH-MENU` | Math page, then Filter, Spectrum, Trend, then closes. **While the pairing question is on the screen it is the key that allows shell access** (every other key denies; [chapter 17](17-remote.md#pairing-for-shell-access)) |
| | `VT-CH1-MENU`, `VT-CH2-MENU` | channel page (coupling, bandwidth limit, probe, invert, on / off); the other channel's key switches the page, the same key closes it |
| **Vertical** (per channel) | `VT-CHn-VBSUB` / `VT-CHn-VBADD` | the VOLTS/DIV knob, turned left / right |
| | `VT-CHn-PSUB` / `VT-CHn-PADD` | the vertical position knob, turned left / right |
| | `VT-CHn-PZERO` | the position knob pressed: position 0 |
| **Horizontal** | `HZ-TBSUB` / `HZ-TBADD` | the TIME/DIV (SEC/DIV) knob: faster / slower (index 9 .. 22, 2 us/div .. 40 ms/div) |
| | `HZ-PSUB` / `HZ-PADD` | the horizontal position knob: moves the display window over the record (left / right; one detent = 1/160 of the window, [chapter 3](03-main-view.md)). On the Cursor page it moves the selected cursor; on the History, Search and Software trigger pages and while a stored record is shown it walks through the stored records (one record older / newer; a notice says `history: press STOP first` in run mode) |
| | `HZ-PZERO` | the horizontal position knob pressed: position 0 (the trigger point in the middle; the zoom stays); while a stored record is shown also back to the live record |
| **Trigger** | `TG-PSUB` / `TG-PADD` | the trigger level knob: level -2 / +2 counts per step; while stopped (or browsing) with a history: 10 records older / newer (this is also the way into the stored records from the main view: the horizontal position knob moves the window) |
| | `TG-PZERO` | level 0 |
| | `TG-PHALF` | level to the middle of CH1 (50 %) |
| | `TG-FORCE` | take one record now ([chapter 6](06-trigger.md)) |
| | `TG-PROBECHECK` | probe compensation help with a live check of CH1 ([chapter 7](07-measure.md)) |
| **V0** | `FN-MLEFT` / `FN-MRIGHT` | turn left / right |
| | `FN-MZERO` | press the knob (click or hold) |

`FN-MZERO` also closes menus and popups from the link (`UI_KEY`, [chapter 17](17-remote.md)); on the panel it is the V0 click.

### Knob feel (**[device]**)

| Knob | Behaviour |
|---|---|
| position knobs (CH1, CH2, horizontal) and trigger level | **one step per code**, four per detent: direct feel |
| TIME/DIV and VOLTS/DIV | one step per detent (four codes); a new direction counts after two codes the same way, so a wobbling contact does not turn |
| V0 | `v0div` codes make one step (DISPLAY > V0 SPEED, below); a change of direction counts again from zero |

A lost code resynchronises; an idle knob (more than 1 s) forgets its position.

## V0, the multi-purpose knob

V0 is the knob that has a function that depends on what is open. One **click** is a press shorter than 0.6 s (decided at the release), a **hold** is 0.6 s or longer.

| Situation | Turn | Click | Hold (0.6 s) |
|---|---|---|---|
| nothing open | notice `click V0 to open your pinned menu`; while browsing stored records: **left pins** the record, **right cycles the filter** | opens the **knob menu** (focus on Suggested if there are suggestions, else where you left it); closes popups when popups are open | nothing |
| knob menu open, walking | moves the focus through all entries of all pages (slow = one entry per step, clearly fast = from section to section, a half turn leaps) | presses the entry; if its value changed, **value mode** starts | on an entry: **pins or unpins it at once** (a short tone sequence if sound is on) |
| knob menu open, value mode | changes the value of the entry | back to walking | - |
| F-key menu open | walks the cursor through the entries across columns, same click and value rules | | opens a small menu **PIN / UNPIN** and **CANCEL** for the entry |
| zoom tour running (F1) | previous / next feature | keeps the measurement on a card | forgets everything kept; any other key ends the tour |
| bus view active | steps through the decoded events (the first turn holds the view) | opens the knob menu at ZOOM (turn = zoom to the bits, click leads back) | leaves the bus view |
| help page open | | closes it | |

Details and every entry: [chapter 5](05-menus.md), bus view: [chapter 9](09-bus-view.md), tour: [chapter 8](08-insight.md).

### V0 SPEED

DISPLAY page, entry `V0 SPEED` (setting `v0div`): **4 fast, 8 normal (default), 12 slow, 16 slowest**. The number is how many quadrature codes make one step, so a bigger number is slower. The real detent of V0 gives more than four codes,
which is why the default is 8. The window of the half-turn leap grows with the setting, so the turning speed in codes per second that triggers it stays the same. Remote `UI_KEY` turns are always one step. **[host]**: the pixel tests and the key tests ran in the
simulation; the feel at the scope is **[open]**.

## The LEDs

OpenTrace drives these LEDs (**[device]**):

| LED | when it is on |
|---|---|
| CH1 | CH1 is shown |
| CH2 | CH2 is shown |
| MATH | M is shown; **blinks 300 ms on / 300 ms off while the pairing question is on the screen** ([chapter 17](17-remote.md#pairing-for-shell-access)): the MATH key is then the key that allows, the LED shows it. **[open]** at the real panel |
| STOP | stopped |
| RUN | running |
| V0 (multi-purpose knob) | a menu is open (the knob has a function); **blinks 300 ms on / 300 ms off while a tip points at a menu entry** (`F0 ->`) |
| **AUTOSET LED** (**[open]**) | AUTO level: dark = AUTO off, steady = 1 LAYOUT, one 250 ms dip every 2 s = 2 SETUP, two dips = 3 DETECT; dark again the moment you touch a control |

* `otd` owns the LEDs only when it was started with `-K` (the `novendor` boot, [chapter 1](01-install.md)). Otherwise the original program drives them and `otd` leaves them alone: after the normal boot they stay as that program left them.
* **The LEDs are on or off.** A software PWM was tried and rejected: the kernel timer ticks every 5 ms, so dimming would flicker at 50 Hz or less, and a loop fast enough to hide it would starve the display. The boot gets a chase light instead (a bright spot with a tail over the seven LEDs and back three times, 1.8 s).
* **UTILITY > KEY LEDS**: **Off**, **On** (state only), **On, pulse tips** (default, `ledlevel=2`; `ledlevel=1` is "On"). Whether a 300 ms step of the knob LED is visible enough on the scope is **[open]**.
* **The AUTOSET LED** is **dark** with AUTO off; whether it is the LED a user expects for AUTOSET is **[open]**.
* A tip that means a key such as CH1 does not blink that key's LED, because those LEDs carry state.

## The screen as a picture on the PC (Experimental)

The web workbench's **Front panel** widget shows the **real picture of the scope's screen** in its screen area, so you see the menus, cards, popups and overlays the scope draws while you press the keys of the panel next to it. Python and AI assistants get the same picture: `Scope.screen()`, `python3 -m opentrace --device screenshot out.png` and the MCP tool `screenshot`.

* **Layout like the scope:** the picture keeps the 800 x 480 proportion; the function keys **F0 .. F7** sit in a row right under it, below them the MENU and CONTROL keys, the LEDs and the VERTICAL, HORIZONTAL and TRIGGER groups with all eight knobs (turn with the wheel or the arrows, the centre of a knob presses it; all 49 keys of the key table are on the panel). **size** chooses **1:1** (one pixel of the picture per pixel of the page, sharp, not smoothed), **2x** or **Fit** (fills the width); larger sizes scroll.
* **Live:** 0.5, 1 or 2 pictures per second (the **rate** box), only while the widget is visible (a minimised or hidden window, or a hidden browser tab, asks for nothing). **Pause** freezes the picture; after a key press the next picture comes within about a quarter of a second. **Save screenshot** stores the picture shown as PNG (800 x 480).
* **What is in it:** the same picture as SAVE TO USB (`CT-STU`): the back buffer of the display with menus and overlays, plus the traces of the shown record. Cursors, references and persistence layers are **not** in it ([chapter 10](10-curves.md)). The scope never reads the frame buffer `/dev/fb0` for it (that is far too slow).
* **Cost on the scope:** once per picture the scope freezes a copy (one pass over the screen buffer, what `CT-STU` does at a key press) and hands it out in pieces; run-length coding shrinks a typical picture to about 13 % (about 100 kB in two requests instead of 768 kB in 13).
* **A click in the picture does nothing.** The scope's screen has no touch input, so the page makes up no key press from a click on it; use the keys and knobs around it.
* **Old firmware:** a scope with an older `otd` answers "not available"; the widget then says so in plain words and asks no more (update `otd`, then **Try again**). The simulator in the web app draws a plain stand-in (grid and the last record, marked as simulated); the real drawing comes from `otd` itself, also from its host build.

Status: **[host]** the whole path (firmware C code in the host build, Python, web with the simulator) is covered by tests; **[open]** on the real scope: the picture over USB (60000-byte replies on the real link), the time the freeze takes on the ARM9, and how it looks with every menu.

## Tips

* Not sure what a key does? Press `CT-HELP` and F2 (KNOBS) or F1 (KEYS): the page lists it. Keys that are known but have no function show their name in the notice line; unknown codes are logged to `/tmp/otd.keys` and reported (`unknown key code 42 (logged)`).
* The remote `UI_KEY` link command executes the same function as a panel key with the key index (0 .. 48), so every key can be tried from the PC ([chapter 17](17-remote.md)).

## Limits

* **F7:** the key map has `FN-7`, but the panel has `F0 .. F6` with F1 .. F5 next to the screen, F0 above and F6 (MODE) below; the help page nevertheless labels seven tabs F1 .. F7 and the TIPS tab (F7) is reachable
  with the remote key only. What exactly `FN-7` is on the physical panel is **[open]** (to be confirmed).
* Reading the key release is not implemented for plain keys, so there is no "hold key X" function other than V0 hold.
* Other models: the key table is built in for the DSO5072P only; others are untested ([compatibility](../compatibility.md)).

# 15. Setups A / B and default setup

## Purpose

Two named **snapshots of the time base and the trigger** (setups A and B) that you can save, load and swap with one key, and a **DEFAULT SETUP** that returns the acquisition to a known state. Both leave the analog stage alone. This chapter also says what is saved to flash and when.
Background: [setups.md](../setups.md), [ui/menu.md](../ui/menu.md) (section "Help, default setup, USB, force trigger, probe check").

**Status: [host]** for both (PC simulation and tests); the snapshots were never tried on the scope.

## Setups A and B

**What is stored:** the time base and the trigger (`struct cfg`: time base, slope, level, auto / normal, trigger type with its pulse / overtime parameters), taken under a **name from the signal**: frequency and shape of CH1 (`10.0 kHz SINE`, `1.00 MHz SQUARE`), or the time base (`80 us/div`) when the signal is not stable.
**Not stored, never written by a snapshot:** the vertical stage (volts per division, position, coupling, probe: the analog stage), the trigger sensitivity (it stays automatic), the run mode and the sleep time. A snapshot is restored through the same routine as the link command CONFIG (a new time base: new statistics, the acquisition restarts).

**Steps** (Acquire page, `MENU-ACQUIRE`, entries 6 / 7 / 8, in the second column):

1. **SETUP A** / **SETUP B**: the value shows the name or `empty`. A click on an **empty** slot **saves** into it; a click on a **saved** slot **loads** it. In value mode: **turn right = save again** (overwrite), **turn left = load**; the click then commits (a setup armed by a right turn is saved when you click).
2. **SWAP A/B:** what you changed goes back into the setup you leave and the other one is loaded. If the other one is empty the present setup becomes it (the saved one stays as it was); at the very first use the present setup becomes A. A second press goes back, so **two settings can be compared by pressing one key**.
3. **Suggested:** a saved setup that differs from the present one appears in the **Suggested** section of the knob menu ("Saved setup A: 10.0 kHz SINE"), so one click loads it ([chapter 8](08-insight.md)).

Link: `0x6e` op 13 `[13, cmd, slot]`, cmd 0 save, 1 load, 2 swap, 3 query; reply `00`, result (0 ok, 1 bad parameter, 2 not possible), current slot (255 none), per slot `used` and the name (20 bytes). Settings keys: `snaa0..8`, `snab0..8`, `snapcur`; a damaged line leaves the slot empty.
There is no web-app or command-line wrapper yet.

## DEFAULT SETUP (`CT-DS`)

1. Press `CT-DS`. An amber card says `press DEFAULT SETUP again to confirm (within 3 s)`.
2. Press it again within 3 s. The scope sets: **time base 14 (80 us/div), rising edge, auto trigger, level 0, default trigger sensitivity, trigger type edge (positive, `>`, 1 us), RUN**, closes menus, help and all popups, leaves the history view, sets persistence 1 (off), the averaging window 40 (4 s), the cards on, and cancels an autoset. A green card says `DEFAULT SETUP`, the notice `default setup done`. After 3 s the confirmation lapses.
3. **Not touched:** the analog stage (VOLTS/DIV, position, coupling), cursors, references, mask, math and filter settings, the measurement log, the history contents, brightness, sleep time, the key map and the measurement card selection.

## What is saved, and when

| What | Where | When written |
|---|---|---|
| menu settings (`settings.cfg`) | `/own/ui/settings.cfg` (text, `key=value`) | at most every 5 s after a change (the first change after start at once), at quit and when the display sleeps; never when nothing changed |
| reference curves | `/own/ref/r1.ref` .. `r4.ref` | **only** on STORE or a link transfer commit; show / hide is a setting |
| measurement log | `/own/log/measure.csv` | every 10 s while LOG runs (rotated at 1 MB) |
| mask log | `/own/log/mask.csv` | every 10 s while ON FAIL = log, 256 KB limit |
| golden bus | `/own/ui/busgold.bin` | only when you press GOLDEN BUS |
| custom backgrounds | `/own/ui/bg/<name>.raw` | by the installer |
| history, pins, trend, counters | RAM | never written; gone after a restart |

Every key of `settings.cfg` with default and range: [reference](reference.md). To return the menus to their defaults delete `/own/ui/settings.cfg` (over the shell command of the link, e.g. `rm /own/ui/settings.cfg`) and restart; nothing else in `/own/ui` is affected.

## Tips

* Compare two probing points: save SETUP A at point 1, move, SETUP B at point 2, then SWAP to flip.
* After AUTO SETUP (second AUTOSET press) of a good picture, save it as SETUP A before you start changing things.
* A setup is *time base and trigger*: vertical settings are deliberately left out because they are relays; set the range by hand.

## Limits

* No third slot, no renaming; matching a live signal against the saved names ("this looks like your CAN 500k: load?") is not done.
* DEFAULT SETUP, like the setups, does not return V/DIV or position to a default.
* Nothing here was run on the scope.

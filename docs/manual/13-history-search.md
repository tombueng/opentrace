# 13. History and search

## Purpose

The scope remembers the last **512 records** of the run mode. Stop it and walk **back in time** record by record, search all 512 for a glitch, a runt, a wide pulse or a bus event, pin the interesting ones so the ring cannot overwrite them, and filter the walk to hits, pins or mask fails.

| Part | Status |
|---|---|
| Ring of 512, browsing, search | **[device]**: the ring held 512 records after a few seconds; a search over all 512 took **under 1.5 s** (glitch <= 1500 ns: 99 hits, runt < 80 %: 54 hits, wider than 30 us: 404 hits, ESP32 `glitch` source); storing costs **0.16 to 0.41 ms per record** |
| Pin on event, filters (pinned / hits / fails), the menu pages and keys | **[host]** (PC simulation and unit tests) |
| Search type `Bus data` | **[host]** |

![Browsing the history: `37/512` in the top bar (simulation)](../img/otd_ui_history_browse.png)

![The Search page with amber hit marks in the browse bar (simulation)](../img/otd_ui_history_search.png)

## What a record is

Per record: 2 x 4064 int8 samples, the status words, the device clock, the time base and trigger settings valid at that time, the sample period, the read time, the blind time and the vertical settings (range, probe, position) the record was taken with, so an old record is measured and drawn with its own scale. Memory: 512 x 8.2 KB = 4 MB of RAM, a pin pool of 32 more records (260 KB). **The history is RAM only: it is gone after a restart.**
Storing happens only in **run mode**, directly after the read; single mode, the link's acquire command and the bench do not store. If copying costs more than 1/8 of the record interval the ring takes every n-th record (`1 in n` in the menu, `skipped` counts the rest).

## Steps: browse

1. **Stop** (`CT-RS`), or open the History page (`MENU-CURSOR` twice) and set **BROWSE On** (it stops and shows the newest record). Entering the view **pauses storing**.
2. **Walk:** the trigger level knob (`TG-PSUB` / `TG-PADD`) = 10 records older / newer while stopped or browsing with a non-empty history (in run mode it still moves the trigger level). The horizontal position knob (`HZ-PSUB` / `HZ-PADD`) = one record older / newer **while a stored record is shown or while the History, Search or Software trigger page is open**; on the plain main view it moves the display window instead ([chapter 3](03-main-view.md)). The menu does the same: OLDER -1, NEWER +1, BACK 10, FORWARD 10. The position and zoom of the window stay while you walk, so a stored record is shown with the same window as the live one.
3. **Read the screen.** The top bar's wfm/s field becomes the **browse bar**: `37/512  -4.2 s` (position, age against the newest record), a pin symbol when the shown record is pinned, small blue ticks for pins and amber ticks for search hits, an orange cursor; the grid shows the stored record (**one layer**, the cards and popups belong to it); the hint at the bottom left reads `HISTORY 37/512` (`MATCH` with an amber stripe for a search hit, `PIN`, `F:...` for a filter). The footer shows the time base of the shown record.
4. **Back to live:** RUN (`CT-RS`), `HZ-PZERO` (also sets the horizontal position to 0), or BROWSE Off (which stays stopped). Positions are 1-based from the oldest record.
5. **STORE** on the History page switches storing off or on; CLEAR empties the ring and the pins.

## Steps: search all 512 records

1. `MENU-CURSOR` three times: the **Search** page. **TYPE** (Wider, Narrower, Glitch, Runt, Edges >, Level, Differs, and **Bus data** when a bus view is offered or active), **THRESH - / +**, **CHANNEL** CH1 / CH2 (conditions: [chapter 6](06-trigger.md); Bus data: [chapter 9](09-bus-view.md)).
2. **RUN SEARCH.** It runs in the background in slices of at most 4 ms so the display and the link stay alive (about 0.2 to 0.5 ms per record estimated on the ARM; the measured total was under 1.5 s for 512). The hits are marked as amber ticks in the browse bar. Each hit has a score: width in ns, number of runts or edges, the extreme sample or the deviation.
3. **NEXT / PREV** jump to the next / previous hit from the shown position (from the live record PREV = the newest hit; `search: no more matches` ends the list); the jump stops the acquisition.
4. The same condition runs live as the **software trigger** ([chapter 6](06-trigger.md)); a hit record is stored in any case.

## Steps: pins and filters

* **Pin:** a pinned record is not lost when the ring wraps (it moves into a pool of 32 entries). Records are pinned **automatically** when the software trigger finds a hit or the mask test fails (switchable, default both), and **by hand**: with the menu closed and browsing, **V0 turn left pins or unpins the shown record** (the newest while live; a short tone sequence plays if sound is on). A pin by hand outlives automatic pins when the quota of **32** is full (the oldest automatic one is dropped, never deleted from the ring if it is still there).
  The hits of the *history search* are **not** pinned (one search can mark all 512 records).
* **Filter:** **V0 turn right** (or `FN-MRIGHT` from the link) cycles **all -> pinned -> hits -> fails**; with a filter the browse keys visit only matching records (a message appears when there is none). The filter name shows in the browse bar (`F:Pinned`, `F:Hits`, `F:Fails`) and in front of `n/N` on OLDER / NEWER.
* Pins are **RAM only** and gone after a restart.

## Tips

* Typical flow for a rare event: set a software trigger (stop on match), or just let it run, stop, search, jump through the hits, pin the two that matter, store one as a reference ([chapter 10](10-curves.md)).
* Search "Differs" needs a repeating, trigger-aligned signal; a PWM with 10 % duty has "glitches" unless the glitch threshold is below its pulse.
* The history is a record of *records*: between two stored records lies the dead time ([chapter 6](06-trigger.md)); for a long gap-free text stream use the stitched decode over many records ([chapter 17](17-remote.md): `decode_long`).
* The ring pauses while you browse: nothing is lost that was stored, but new records are not stored until you run again.

## Limits

* 512 records, 32 pins, RAM only; a record holds 4064 samples per channel at 8 bits.
* A search sees the records the ring holds, so it cannot find what happened in the dead time or before the ring began.
* The history view of a bus uses the stored record alone (no stream); the bus view does not follow the history browser with another time base than the live one.
* The vertical scale is stored with each record, but the mask test and references do not carry it ([chapter 14](14-mask.md)).

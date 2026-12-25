# 5. Menus: the knob menu and the F-key menus

## Purpose

Two ways to reach every setting: the **F-key menus** (the five soft keys beside the screen, one page per menu key) and the **knob menu** (V0, a carousel with every entry of every page, pins and suggestions). Both change the same settings through the same code, and both
are saved in `settings.cfg`. Background: [ui/menu.md](../ui/menu.md), [ui/menu_navigation.md](../ui/menu_navigation.md). Status: the menu logic, all pages, values and pixels were exercised in the PC simulation and through the link (`UI_KEY`) (**[host]**);
the key and knob map is tested on the device (**[device]**); operating the menus with the physical keys and V0 at the scope is implemented and **[open]** (to be confirmed by hand).

![An F-key menu: the Display page with three columns (simulation)](../img/otd_ui_menu.png)

*Simulation. The Display page: three columns, the column nearest to the keys on the right with the F tags `F1 .. F5`.*

## The F-key menus

The keys: **F0 = MENU ON/OFF**, **F1 .. F5 = the five rows**, **F6 (printed MODE) = next column**. So a page has five rows per column; the entries are spread evenly over as many columns as they need (11 entries become 4 + 4 + 3, not 5 + 5 + 1), the column nearest the keys is the **active** one and wears the F tags. The empty slots are faint tiles.
Column 0 replaces the cards in the right column; further columns are an overlay to its left over the grid, the traces are redrawn around it.

1. Press a menu key (`HZ-MENU`, `TG-MENU`, `MENU-ACQUIRE`, ...) or F0 (opens the last page). The page title shows in the top bar above the column (`Display  1/3`).
2. Press **F1 .. F5** to press the row of the active column. A press either changes the entry (steps to the next value, toggles) or runs an action (`DETECT`, `STORE`, `CLEAR`) or opens a page.
3. **F6** moves to the next column; the F tags move with it.
4. Close with the page's own menu key, **F0**, `FN-MZERO` (also closes popups), or wait **60 s** without a key.

Colours of the value text: white = plain, **green = on**, grey = off, light grey = information only (a read-only line; pressing it gives a notice or nothing). The row pressed last has a 1 px outline for a second.

**UTILITY > F KEYS** (`fkeys`): `F0 = menu` (default) or `F0..F6 rows`: then F0 .. F6 are rows 1 .. 7 and the menu opens with the menu keys only. **UTILITY > MENU ROWS** (`menurows`, 3 .. 7, default 5): other scopes have other numbers of keys; with 7 rows F7 takes the MODE job (next column) and the 7th row of a column is reached with V0.

A **tip with a pointer** (`F0 ->`, [chapter 8](08-insight.md)) makes F0 open the page of the entry with the cursor on it; then the tile **blinks** (3 px border, 400 ms) and its corner names the key to press now: the row key `F1 .. F5`, or `F6` when the entry is in another column.

### Pages

Entries in order; the page is spread over columns of five. `(i)` = information line, `(a)` = action (press to run).  AUTOSET is the `CT-AUTOSET` key, not a menu entry.

| Open with (press again = next page / close) | Page | Entries |
|---|---|---|
| `HZ-MENU` | Horizontal | TIME/DIV -, TIME/DIV +, SAMPLE RATE (i), WINDOW 16 div (i; 8, 4, 2, 1, 0.5 div with the zoom), **POSITION -**, **POSITION +** (value = the position as time, [chapter 3](03-main-view.md)), **ZOOM** x1 .. x32 (press cycles), **CENTER** (a: position 0) |
| `TG-MENU` | Trigger | EDGE rising / falling, LEVEL -, LEVEL +, MODE auto / normal, SENSITIVITY High / Mid / Low, LEVEL 0, LEVEL 50 %, **HOLDOFF -**, **HOLDOFF +** (100 ns .. 10 s, [chapter 6](06-trigger.md)) |
| `TG-MENU` (2nd) | Trigger type | TYPE Edge / Pulse / Overtime, POLARITY, WHEN `=` `!=` `>` `<` (pulse only), TIME -, TIME + |
| `MENU-ACQUIRE` | Acquire | RUN / STOP, SINGLE, PERSISTENCE 1 / 2 / 3 layers, AVERAGING off / 2 / 4 / 8 s, **DETECT**, **HISTORY** (value = records stored; opens the History page), SETUP A, SETUP B, SWAP A/B, **COMPARE** Off / Faint / Strong ([chapter 10](10-curves.md)) |
| `MENU-DISPLAY` | Display | CARDS, HISTOGRAM, SPECTRUM, BRIGHTNESS -, BRIGHTNESS +, **DETECT**, AUTO HINT, RIGHT CARDS, ANNOTATE, TOUR BADGE, TIPS, SUGGEST, UI ZOOM, BUS SOUND, V0 SPEED, TOUR TEXT, TOUR SPEED |
| `MENU-UTILITY` | System | SLEEP, VERSION (i), INFO wfm/s (i), F KEYS, KEYS unknown count (i), DEAD TIME (i), REC RATE (i), KEY LEDS, MENU ROWS, SOUND, KEY CLICK, GEIGER, COLOUR SCHEME, BACKGROUND, JINGLE, DIRECT PWM, **PAIRED CLIENTS** (the programs that may use the shell; press: the list with names and ages), **REVOKE ALL** (takes the shell access away from all of them; asks for the blinking MATH key to confirm, any other key cancels) ([chapter 17](17-remote.md#pairing-for-shell-access)) |
| `MENU-MEASURE` | Measure | CH1 CARD 1 .. 3, CH2 CARD 1 .. 3 (each press: next of the 14 measurements), DEFAULT (FREQ, PK-PK, SHAPE), **TOAST CH** Auto / CH1 / CH2 (which channel the KEY FACT toast describes) |
| `MENU-MEASURE` (2nd) | Log | LOG start / stop, CLEAR, ROWS (i), SIZE (i), FILE WRITES (i) |
| `MENU-CURSOR` | Cursor | CURSORS on / off, SELECT T1 / T2 / V1 / V2, MOVE -, MOVE +, STEP fine / normal / coarse, T2 - T1 (i), V1 - V2 (i) |
| `MENU-CURSOR` (2nd) | History | BROWSE, OLDER -1, NEWER +1, BACK 10, FORWARD 10, STORE, CLEAR |
| `MENU-CURSOR` (3rd) | Search | TYPE, THRESH -, THRESH +, NEXT, PREV, RUN SEARCH, CHANNEL |
| `MENU-CURSOR` (4th) | SW trigger | LIVE off / stop on match / count, the condition (i), CHECKED (i), MATCHES (i), HIT LIST n/32 (i), CLEAR, CHECK all / every n-th |
| `MENU-SR` | Reference | SLOT R1 .. R4, STORE, SHOW, CLEAR, ALL, TIME BASE (i), FILE saved / RAM only (i) |
| `MENU-SR` (2nd) | Mask | MASK, REFERENCE, TOLERANCE V, TOLERANCE T, ON FAIL count / stop / log, CHANNELS, OUTLIERS |
| `VT-MATH-MENU` | Math | MATH M, OPERATION, SCALE, CARDS, M CARD 1 .. 3 |
| `VT-MATH-MENU` (2nd) | Filter | CH1 FILTER, CH1 CUTOFF, CH2 FILTER, CH2 CUTOFF, DETECT ON M, RAW DATA (i) |
| `VT-MATH-MENU` (3rd) | Spectrum | SPECTRUM, PEAK TABLE, WINDOW Hann / Rect, SOURCE, FFT TIME (i) |
| `VT-MATH-MENU` (4th) | Trend | TREND, CHANNEL, MEASURE, RESTART, VALUES n / 600 (i), MEAN (i) |
| `VT-CH1-MENU`, `VT-CH2-MENU` | CH1 / CH2 | COUPLING, BW LIMIT, PROBE, INVERT, CHANNEL, V/DIV (i), POSITION ([chapter 4](04-channels.md)) |
| (knob menu, or `MENU-DISPLAY` pressed again while a bus view is offered or active) | Bus | 32 entries: VIEW, NOW, RADIX, GROUP, CURVE, FILTER, ID FILTER, HIGHLIGHT, HOLD, ZOOM, SPI LINE, SPI ORDER, WS ORDER, SURE AFTER, FORGET, COST, LAYOUT, DMX SLOTS, JOIN, STREAM, FIND, FIND VALUE, FIND NEXT, FIND PREVIOUS, STOP AT HIT, GOLDEN BUS, GOLDEN CHECK, GOLDEN TIMING, GOLDEN DEV, GOLDEN CLEAR, GRID, GRID OPT ([chapter 9](09-bus-view.md)) |
| (knob menu) | Pinned | the entries you pinned, in the order you pinned them |

The `Open with` column follows the order `menu.c` cycles; every page also exists in the knob menu. A page with more than 16 entries (only Bus) is reachable through its own code path.

![The Acquire page with the setups A / B entries (simulation)](img/acquire_page.png)

*Simulation. Two columns: RUN / STOP .. DETECT, then HISTORY .. SWAP A/B.*

## The knob menu (V0 carousel)

Every entry of every page sits in **one list**, shown as a carousel: the focused entry is large in the middle (label, value, a one-sentence explanation and the hint `TURN: BROWSE  CLICK: SELECT  HOLD: PIN`), the neighbours shrink and dim, coloured headers separate the pages, and a **strip of marks at the right edge**
shows where you are (one segment per section in the section's colour, in proportion to its length, the focused section bright). The last place is remembered (`carpg`, `care`); the menu closes after 60 s without a key.

![The knob menu with the focus on Trigger MODE (simulation)](img/knob_menu.png)

*Simulation: the carousel after the knob was turned seven steps. The explanation under the focused entry says what it does.*

**Order of the list:** the section **Suggested** (entries that the scope proposes from what it sees, [chapter 8](08-insight.md); the focus starts here when it has entries), then **Pinned**, then every page.

1. **Open:** click V0 with nothing open. (With the bus view active the click opens the carousel at ZOOM.)
2. **Walk:** turn V0. Slow or normal turning = one entry per step; **clearly fast** turning (steps closer than 40 ms) = from section to section; a **half turn** (8 steps in 300 ms at 4 codes per step) leaps `list length / 24` entries per step, from top to bottom of the list in about one turn. A pause of 250 ms or a change of direction starts again. DISPLAY > **V0 SPEED** sets how many codes make a step ([chapter 2](02-front-panel.md)).
3. **Select:** click. The entry is pressed (a toggle toggles, an action runs, a page entry opens its page). If the **value changed**, you are in **value mode**: the label shows it, and turning now changes the value.
4. **Change the value:** turn right = forward, left = back; click = back to walking.
5. **Pin:** **hold V0 0.6 s** on an entry: it is pinned (or unpinned if it was) at once, the carousel rebuilds and the focus stays on it. Pinned entries come first in the list after Suggested; up to 16 (`pina`, `pinb`, ... in the settings). The same hold on a Suggested entry pins the underlying entry. In the **F-key menus** the hold opens a small menu `PIN` / `UNPIN` and `CANCEL` for the entry under the cursor instead.

### Value mode: forward and back

Every entry that holds a value has a way back (checked for every entry by a test, turning right then left gives the start value):

| Kind | Entries | Turning |
|---|---|---|
| pairs of minus / plus entries | TIME/DIV, trigger LEVEL, pulse TIME, BRIGHTNESS, history OLDER / NEWER and BACK / FORWARD, search THRESH, cursor MOVE | the matching one of the pair |
| both ways directly | V/DIV and POSITION of CH1 / CH2, KEY LEDS, sound entries, setup slots, bus view values, UI ZOOM, V0 SPEED | step both ways |
| cycles with a known number of states | EDGE, MODE, SENSITIVITY, AVERAGING, WINDOW, COLOUR SCHEME, mask values, ... | back = the other N-1 forward steps (a two-state entry: one step) |
| coupling | COUPLING of a channel | **forward only**: a relay is switched; turning left gives a message and switches nothing |
| actions | clear, store, run, open a page | not turned: `press to run: click V0` |
| information lines | VERSION, INFO, ... | `read only` |

A setup entry (`SETUP A`, `SETUP B`) armed by a right turn is saved when you click ([chapter 15](15-setups.md)).

### The pinned menu

With the menu closed a click opens the carousel; the **Pinned** page (also F-key shaped, several columns when more than five are pinned) shows your pins. Use it for the five things you change all day: pin `TIME/DIV +`, `LEVEL +`, `PERSISTENCE`, `ANNOTATE`, `DETECT`.

### UI zoom

Display > **UI ZOOM** (`uizoom`): 100 %, 125 %, 150 %. Tile width, carousel card heights and neighbours grow by the factor and larger fonts are picked. Above 100 % the column nearest the keys is wider than the baked right column, so it becomes an overlay over the grid like the other columns and the trace area narrows.
**What does not scale:** cards, top bar, bus view and popups. **[host]** (pixel tests at 100 % and 150 %).

## The help page, default setup, USB

* **`CT-HELP`** opens a help page (600 x 376 px over the grid). While it is open the F keys choose its tabs: **KEYS, KNOBS, MENUS, STATUS** (live: mode, time base, trigger, rate, history, version), **FILES** (USB), **ABOUT**, and **TIPS** (the texts of all 16 tips, marked once shown; reachable with the remote key `FN-7` only). `CT-HELP` again, F0 or `FN-MZERO` closes it. Any key that opens a page closes it too.
* **`CT-DS` DEFAULT SETUP** ([chapter 15](15-setups.md)).
* **`CT-STU` SAVE TO USB** (**[host]**, not tried on the scope): a USB stick at the **front** port (the stick appears as `/dev/sda1` or `/dev/sda`; FAT first, then whatever `mount` detects).
  1. Press `CT-STU`: the screen is captured at once (back buffer plus the traces of the shown record; **never read from `/dev/fb0`**; cursors, references and persistence layers are not in it) and the CSV text is built at the same instant.
  2. `otd` mounts the stick in a shell child (limit 10 s). No stick: notice `no USB stick`, nothing is written (the files would land on the root file system otherwise).
  3. It writes `opentrace_NNNN.png` (800 x 480 RGB, uncompressed deflate blocks, about 1.15 MB) and `opentrace_NNNN.csv` (`channel,measurement,value,unit,usable,noisy,spread,n`, `SETUP` rows, one row per measurement of CH1, CH2 and M while on). NNNN is the first number where neither file exists, nothing is overwritten.
  4. `sync; umount`, notice `saved opentrace_0001.png`. **Do not pull the stick while `saving` is shown.** Other notices: `USB: write failed`, `USB: no free file number`, `saved, unmount timeout: wait before removing`, `save: busy`.
* **`TG-PROBECHECK`**: [chapter 7](07-measure.md).

## Settings are saved

Every change is saved to `/own/ui/settings.cfg` (text, `key=value`), but a change only marks the file as changed: it is written **at most every 5 s** (the first change after start at once), at quit and when the display goes to sleep, and never when nothing changed (flash wear). Every key is listed in the [reference](reference.md).

## Tips

* Quick tour of your own scope: open the knob menu, click through `Display > ANNOTATE` and watch the screen change; every entry has a one-sentence explanation under the focus.
* Lost in a page? `FN-MZERO` closes everything (menus, popups, help, probe check).
* Every F-key press when no menu is open opens the last page; a first press of a *menu* key opens that page directly.

## Limits

* The remote `UI_KEY FN-n` presses **entry n** of the open page (0-based, counted over all columns), while the panel's F1 .. F5 press the rows of the active column; a script and a hand differ by one (`FN-1` is the second entry, the panel key F2 on a one-column page). See [chapter 17](17-remote.md) before scripting menu presses.
* A message (toast, notice) that does not fit left of an open menu is not shown while the menu is open; the notice lives 3.5 s, so it is usually gone when the menu closes.
* No letter search in the knob menu yet; a long page limit (MAXENT 32) exists.
* Paint order and flicker rules: [ui/paint_order.md](../ui/paint_order.md).

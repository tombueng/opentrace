# 3. The main view

## Purpose

Read the screen: what every area shows, what the trace colours mean, how the cards decide what to show, and how to change colours and background. The display is 800 x 480 pixels and
drawn by the scope itself; no PC is needed. Everything in this chapter that is about drawing was checked on the scope unless a tag says otherwise.

![The main view on the scope, with the areas named in the text](img/device_main.png)

*Scope (a real signal: CH1 clipped, CH2 a flat DC level with ripple).*

## The areas

| Area | What it shows |
|---|---|
| **Top bar, left** | the run state: a coloured dot and one word: `RUN`-pill on the far left, then `TRIG'D` (the last record was triggered by the signal), `AUTO` (the auto trigger forced the last record), `WAIT` (normal mode, waiting), `SINGLE` (armed), `STOP`; next to it `AUTO` or `NORMAL` for the trigger mode |
| **Top bar, middle** | the **mini-map**: the whole 4064-sample record as a thin overview with the visible window as a rectangle (it moves and narrows with the horizontal position and zoom, see below) and the trigger point as an orange mark; right of it the fixed label `4k NORMAL` (record length and acquisition mode: there is no peak-detect or waveform-averaging mode) and the **waveforms per second** (`wfm/s`). While you browse stored records the wfm/s field becomes the **browse bar** (`37/512  -4.2 s`, pins, hit marks, [chapter 13](13-history-search.md)). An orange `REMOTE` badge appears here while a PC sends commands over the link |
| **Grid** | 16 divisions wide, 8 high. Vertically 25 counts per division (50 px, so 2 px per count); horizontally 40 px per division = **200 samples per division, 5 samples per pixel**; the visible window is 3200 of the 4064 samples (640 columns); the trigger point (sample index 2022) sits in the middle until you move the window with the **horizontal position** knob (section below). The **orange triangle** at the top edge of the grid marks the trigger point wherever it is on the screen; when it is outside the window an arrow at the left or right edge says on which side |
| **Left edge** | **zero-volt markers**: a small triangle in the colour of each channel at the row of that channel's zero volts (CH1 and CH2 side by side); beyond the grid it sticks to the edge |
| **Right edge of the grid** | the **trigger level marker** `T` (it moves with the level; drawn live) |
| **Right column** | six **cards** (below) or, while a menu is open, the first menu column |
| **Bottom strip** | per channel a badge with number, volts per division, coupling, probe and bandwidth limit (`100 mV  DC 10x  BW FULL`; an overbar on the badge = inverted, an outlined badge and `off` = channel off); the `M` badge (lit magenta while the math channel is on); `H` = time per division, sample rate and the **horizontal position** (`0 ns`; with a position or a zoom it turns orange: `x4  +12.4 µs` = zoom x4, the trigger point 12.4 µs right of the screen centre); `T` = trigger level in volts of CH1 with slope arrow, trigger type (`EDGE`, `PULSE >40us`, `OVERTIME 1ms`) and coupling |
| **Popups** | histogram, spectrum, peak table, trend, cursor card, help, probe check, toasts: they float over the grid; the traces run behind them without flicker ([chapter 11](11-spectrum-trend.md)) |
| **Toast "KEY FACT"** | a card at the lower right of the grid built from the stable values of a channel once it has 8 values (`KEY FACT · CH2`: `714 Hz square, 37 mVpp`, second line `noisy: ±13 % ±5 mV` for an unsteady signal). **Measure > TOAST CH** (`toastch`): **Auto** (default) = the channel that has a stable signal, **both in one card** (`KEY FACT · CH1 + CH2`, one line each) when both have one; CH1 or CH2 = only that channel |
| **Status bar** | top bar: RUN / STOP state, trigger mode, `wfm/s`, and **`AUTO n/3`** (amber) while AUTO is on ([chapter 8](08-insight.md)) |
| **Notice line** | one line near the bottom that tells what a key did or why it refused (`front end locked: start otd with -K`, `autoset: 10.00 kHz sine`); lives about 3.5 s; moves left of an open menu; when it does not fit there it is cut to the room (`...`) over a menu of several columns, and with the knob menu open it shows as a line under the focused card of the carousel |
| **Annotations** | dimension arrows, level lines, labels, `F1 > TOUR` badge: [chapter 8](08-insight.md) |

The **left of the screen** holds no menu: menus replace the right column and, with more than one column, overlay the grid to its left ([chapter 5](05-menus.md)).

### Horizontal position and zoom window (**[host]**, Experimental)

The scope always acquires 4064 samples per channel with the trigger point at sample 2022; the screen shows 3200 of them. The **horizontal position** knob (`HZ-PSUB` / `HZ-PADD`) moves that window over the record, the **zoom** narrows it. Both are **display settings**: nothing is written to the FPGA, the acquisition and the trigger stay as they were set, and the measurements keep reading the whole record. They work while running and while stopped, and every layer follows (traces, persistence, references, cursors, annotations, the mini-map and the trigger marker).

| What | How | Range |
|---|---|---|
| **Position** | turn the knob: one detent moves the window by 1/160 of its width (4 px = 20 samples at x1). Turned right the waveform moves right and shows more of the time **before** the trigger; turned left it moves left and shows what happens **after** it | x1: -442 .. +422 samples = -2.2 .. +2.1 divisions; the window stops at the ends of the record |
| **Reset** | press the knob (`HZ-PZERO`): position 0, the trigger point in the middle. The zoom stays. While a stored record is shown the same press also goes back to the live record | |
| **Zoom** | `HZ-MENU` page > ZOOM: x1, x2, x4, x8, x16, x32 = 3200 / zoom samples (16 .. 0.5 divisions of the time base) around the centre of the screen. Between samples the trace is drawn with straight lines | position range grows with the zoom (x32: -1992 .. +1972 samples) |
| **Readout** | footer card `H`: the position as time (`+12.4 µs`) and the zoom; menu page > POSITION | |

![The display window moved one division to the right: the trigger marker and the footer card show it (simulation)](../img/otd_ui_horizontal_position.png)

*Simulation: position +1 division (turned right by ten detents); the orange triangle at the top edge is the trigger point.*

The position is kept **in time** when you change the time base (a position of +40 us stays +40 us as far as the record reaches), and it is saved in `settings.cfg` (`hz`).

What this is not: a **trigger delay**. The scope does not wait before it records; it shows another part of the same 4064 samples. A delay beyond the 2042 samples after the trigger point (or before the 2022 samples before it), a separate zoom time base and a second window below the first are not done. **Unconfirmed on the real scope:** the display on the scope's own screen (everything above was checked in the PC simulation and its pixels).

The **knob keeps its second job**: on the **Cursor** page it moves the selected cursor, and on the History, Search and Software trigger pages and while a stored record is shown it walks through the stored records ([chapter 13](13-history-search.md)).

### Channel colours

CH1 is yellow, CH2 is cyan, the math channel M is pink in the default scheme (see the schemes below). The colour follows through everything of that channel: trace, badge, cards, level lines, bubbles, cursor values.
Status colours: green = on / run, amber = waiting / caution / search hit, red = stop / error, orange = trigger, blue = information. Text: white = plain, grey = information only.

### The cards

Six cards in the right column show stable measurements: by default the three upper ones for CH1 (**FREQ**, **PK-PK**, **SHAPE**) and the three lower ones for CH2. Each card has a label, the value, a sub line and a small history graph (sparkline).

* The value is the **stable** value: the median of a sliding window of 40 values (about 4 s; Acquire > AVERAGING: off, 2, 4, 8 s) when the signal is steady, the trimmed mean of the middle 60 % when it is not, so the last digit does not flicker.
* The sub line says `stable` (grey) or the **spread** with `±` (amber): `±13 %` for a frequency that varies, `±5 mV` for an amplitude that varies; for pk-pk it shows the AC RMS while stable (`ac 2.12 V`). The sparkline draws the values that were accepted (a flat line while the signal stands).
* A card says `no period`, `unsteady`, `measuring` or `-` when there is nothing trustworthy: a frequency above 25 % spread or without a period is never shown as a number. A card with a filter says `(LP)`, `(HP)` or `(MED)` in the label.
* The new signal is followed by the statistics within about 0.3 s (three consecutive values that all differ from the older window by more than three spreads plus a floor empty the window); the **cards** take a new value over only after it stood still for 3 s and otherwise do not change at all ([chapter 7](07-measure.md), calm display). Before the first stable phase, and while a value keeps hopping, a card says `-` / `measuring`.
* **STOP, SINGLE and FORCE (stopped):** the record on the screen is measured once, completely, at once; the cards show that result until you run again.
* **Which measurement** a card shows is your choice (Measure page, 14 quantities, [chapter 7](07-measure.md)); **which channel** the right column belongs to is **Display > RIGHT CARDS**: CH1 + CH2 (default), CH1, CH2 or M. With one channel all six cards belong to it: the first three are the ones you chose, the other three show the next measurements in the list order, so the column never shows a value twice.
  Cards can be switched off completely (Display > CARDS).

## Steps

1. **Read the state first**: top left (is it triggered, running?), bottom strip (V/div, time/div, trigger).
2. **Look at the cards.** A `±` means the value moves; a sparkline that is flat means a steady value.
3. **Change what is shown**: Display page (`MENU-DISPLAY`): CARDS, HISTOGRAM, SPECTRUM, BRIGHTNESS - / +, RIGHT CARDS, ANNOTATE ([chapter 8](08-insight.md)).
4. **Change colours**: `MENU-UTILITY` > COLOUR SCHEME (steps through the four schemes on each press). **BACKGROUND** (same page) cycles through the default and the files in `/own/ui/bg/`.

## Colour schemes **[host]**

System > **COLOUR SCHEME** (setting `scheme`): 0 Classic (default), 1 Panel, 2 High contrast, 3 Colour-blind safe. A press steps to the next one; the change shows at once and is saved with the other settings.

| Colour | Classic | Panel | High contrast | Colour-blind safe |
|---|---|---|---|---|
| CH1 | yellow | green (like the CH1 LED) | bright yellow | orange |
| CH2 | cyan | blue (like the CH2 LED) | cyan | sky blue |
| M | pink | pink | magenta | pink |
| Trigger | orange | orange | orange | yellow |
| RUN | green | lime | green | teal |
| STOP | red | red | red | vermilion |

`Panel` follows the LEDs of the front panel; RUN moves to lime and INFO to cyan so that no status colour doubles a channel. `Colour-blind safe` uses Okabe-Ito hues and no red / green pair. `High contrast` raises text and accent colours only; the grid and panel colours are the same in all schemes.
Full RGB table: [../ui/themes.md](../ui/themes.md).

| Classic | Panel | High contrast | Colour-blind safe |
|---|---|---|---|
| ![Classic](../img/otd_ui_scheme_0.png) | ![Panel](../img/otd_ui_scheme_1.png) | ![High contrast](../img/otd_ui_scheme_2.png) | ![Colour-blind safe](../img/otd_ui_scheme_3.png) |

*Simulation. The colours on the real panel look different (RGB565 and the backlight): that comparison is **[open]**.*

The chrome that is baked into the background image (channel badges, trigger badge, RUN pill, colour bars of the cards, trigger position marker) is repainted at run time per scheme; the static grey labels baked in the image stay grey in every scheme (also in High contrast).

## Custom backgrounds **[host]**

A background is a file `/own/ui/bg/<name>.raw`: 800 x 480, RGB565 little endian, exactly 768000 bytes (other sizes are ignored); up to 12 are listed, names up to 23 characters. No picture is shipped with the firmware: you supply it.

1. Make the file on the PC: `python3 tools/make_bg.py PICTURE -o mybg.raw [--dim 0.32] [--blur 3]`. It crops to 800 x 480, blurs, darkens (inside the grid by `--dim`, outside much more) so the traces stay readable, and puts the picture behind the standard chrome (only plain dark areas are replaced; every pixel with text, cards or top bar is kept). Needs Pillow and numpy.
2. Upload: `python3 tools/install.py --background mybg.raw [--background-name NAME]` (a `.raw` or a PNG / JPG, which is converted). It goes through the same verified path as the other files and only over the fast link; the name may contain letters, digits, `-`, `_`.
3. Select: System > BACKGROUND (a press steps through Default and the files). Any colour scheme works on any background.
4. Remove: delete the file on the scope (`rm /own/ui/bg/<name>.raw`); the menu then returns to the default. A missing or damaged file silently falls back to the default.

![A custom background behind the traces (simulation)](../img/otd_ui_custom_bg.png)

*Simulation.*

## Brightness and sleep

Display > BRIGHTNESS - / + changes the backlight in steps of 10 of 109 (shown in %), saved. System > SLEEP: **1 / 5 / 15 / 60 min / never** (default 60 min): after that time without a key or link command the backlight dims to level 1, drawing stops, the acquisition goes on; any command wakes it, a key that wakes the display is not executed.
The dim level was set and read back on the device; how it looks was not checked visually (**[open]**).

## Tips

* Wide screenshot for a report: set PERSISTENCE to 1 layer and close the menus, then `CT-STU` ([chapter 5](05-menus.md)); the saved picture does not contain persistence layers, references or cursors ([chapter 10](10-curves.md)).
* Too much going on? ANNOTATE Off and TIPS Off give the plain picture; CARDS Off gives the whole width back.
* For colour-blind users or a projector, start with High contrast or Colour-blind safe.

## Limits

* The cards show at most six values; more are in the Measure table over the link ([chapter 17](17-remote.md)).
* The text fonts are a pre-rendered atlas of seven sizes; there is no continuous scaling, so **UI ZOOM** ([chapter 5](05-menus.md)) scales the menus only, not the cards, the top bar, popups and bus view.
* A background cannot be uploaded from the web app yet; the installer is the only way.
* Colours were checked in the simulation only; the time of a scheme change on the ARM (it reads 768 KB and repaints; expected well below 100 ms) was not timed.

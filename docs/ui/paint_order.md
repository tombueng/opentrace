# Paint order of the otd display

Code: `target/otd/ui.c` (`ui_tick`), tests `tools/tests/test_otd_paint.py`. This page describes how the screen is built and the one general rule that keeps popups, menus and messages from flickering over each other.

## 1. The buffers

| buffer | content |
|---|---|
| `bg` | the background below everything (baked image, scheme colours, custom background) |
| `back` | RAM copy of what the screen should show: every layer is composed here |
| `bus_img` | the picture of the bus view (640 x 400); it is part of the base image of the layers above it |
| frame buffer `fb` | the screen. Never read on the device (35 ns per access); written in bursts (`copy_words`, ldm/stm) |
| sweep | the traces, cursors and overlay lines are NOT in `back`: `sweep()` writes them straight into `fb` row by row (bit masks, diff against the last sweep) and leaves out the rectangles in `ovl[]` |

All word copies need even `x` and even width (a misaligned access is a fault on the ARM).

## 2. The rule

### 2.1 Layers (z-order, bottom to top)

The order of `enum { R_PMARK, ... }` in `ui.c` IS the z-order and the order of drawing:

| z | layer | rectangle | cached? |
|---|---|---|---|
| base | top bar, mini map, status cards, footer, right column (menu column 0 or the cards) | fixed | menu column 0 only redraws when its content changed (`menu_keep`) |
| 0 | `R_PMARK` position marks | x 0..14 | no |
| 1 | `R_BUS` bus view over the plot | 14.. up to the menu | yes (`bus_img`, redrawn when `bvu.gen` or its width changes) |
| 2 | `R_TMARK` trigger marker T | x 652..668 | no |
| 3 | `R_TICK` remote ticker | 22, 44, 440 or 210 wide | no |
| 4 | `R_TOAST` key-fact toast (CH1, CH2 or both in one card, `MEASURE > TOAST CH`) / external card | 346, 372, 300 x 56, moved left of the menu | no |
| 5..8 | `R_HIST`, `R_SPEC`, `R_PEAKS`, `R_TREND` popups | see ui.c | no |
| 9 | `R_ICARD` integrity card (while the INTEGRITY page is open) | 8, 8, 344 x 262 | no |
| 10..12 | `R_LAB`, `R_PROBE`, `R_HELP` | | no |
| 13 | `R_LENS` measurement lens of the tour (edges laid over each other, average, 10 / 90 % lines) | 40, 6, 560 x 212 | no |
| 14 | `R_EXPL` explanation popup (large type, four blocks); in the tour as a short strip (150 px) or the full panel | 24, 40, 620 x up to 362: ends above the notice row; strip 150 high | no |
| 15..17 | `R_MBADGE`, `R_HINT`, `R_CURS` | | no |
| 18 | `R_NOTE` notice | 22, 406, text width x 22, moved left of the menu | no |
| 19 | `R_MENUX` further menu columns | from `menu_colx(n-1)` to 666 (or 800 with UI zoom) | yes (`menu_keep`) |
| 20 | `R_CAR` knob menu | 392, 34, 408 x 444 | yes (content signature) |
| 21 | `R_PAIR` the pairing modal (the question `A PROGRAM WANTS SHELL ACCESS ...`, the list of paired clients, the confirmation of REVOKE ALL; `pairing_ui.inc`) | 100, 64, 600 x 352 | no |
| top | annotation bubbles, badges, caption (overlay.c) | per bubble | yes (hash of rectangles and texts) |

Design decision: messages (toast, notice) lie BEHIND the menu. Where the menu covers them they move: the toast and the notice shift left so that they end
left of the menu (`menu_left()`); the toast then sits above the notice row. If there is no room left of the menu (three or more columns for the toast) the toast is not shown while the menu is open; a notice is cut to the room or, with the knob menu, shown in the carousel (section 6).

The one layer that lies **above** the menu is `R_PAIR`, the pairing modal ([manual chapter 17](../manual/17-remote.md#pairing-for-shell-access)): `A PROGRAM WANTS SHELL ACCESS TO THIS SCOPE ...`. It is the highest sensible layer: a question that allows a program to run commands on the scope must not be hidden by a menu column, the knob menu, a popup, the toast or the notice, and it has to stay fully readable (an opaque panel with an amber frame, type of 24 and 30 px like the explanation popup). The layers below are clipped by its rectangle like by any higher layer. The cached ones (menu columns, knob menu, the right menu column, the bus view) have lost the pixels under it by the time it goes, so `pair_ui_gen()` is part of their content signatures (and `R_PAIR` counts like `R_MENUX` / `R_CAR` for the bus view's `bus_force`): they are redrawn once when the modal appears or goes. The overlay bubbles are the one thing drawn after it; they keep out of its rectangle because it is one of the rectangles the overlay engine must not use (`ovl[]`). The trace sweep leaves the rectangle alone, the acquisition runs on behind it. The same layer shows the list of paired clients and the REVOKE ALL confirmation (System page entries 16 and 17).

### 2.2 Core rule: a lower layer never writes into the area of a higher layer

Every layer is drawn between `layer_begin(r)` and `layer_end(r)`:

* `layer_begin(r)` builds the **clip list** `clipr[]` from the rectangles of all active layers above `r` (and the bubbles) that touch the layer, then restores
  the layer rectangle from the base image **minus the clip list**.
* While the clip list is set, `fill()` and `text()` (the only functions that write into `back`) skip clipped pixels, and `restore()` and `dmark()` cut the
  rectangles. So the notice, toast, popups and ticker draw only into the part of their rectangle that is visible; the menu pixels in `back` are not touched,
  the cached menu layers need no redraw and no repair strip.
* `layer_end(r)` puts the (clipped) rectangle on the **dirty list** `dr[]`.

Order of the means against overlap (preferred first), and what is used:

1. clipping at the primitives (`fill`, `text`, `restore`, `dmark`): used for all layers.
2. save and write back the overlap: not used (clipping replaces it).
3. the higher layer redraws the overlap: only for the bus view, which is drawn around cached menu layers; when such a layer leaves (its rectangle ends in the view),
   `bus_force` redraws the view. Everything else above the bus view is redrawn every tick anyway.
4. redraw of the whole menu: only after a change of the background (`bg_dirty`) or on request (link op 18).

### 2.3 Invalidation

* The plan phase of `ui_tick` computes the new rectangle of every layer (`rg[]`) before anything is drawn, `rgo[]` is the picture of the tick before.
* **Vacate:** when a layer is off or its rectangle changed, the OLD rectangle is restored from the base image (minus the clip list) once, before any layer is
  drawn. So nothing that is drawn later can be wiped.
* **Base image:** `restore` copies from `bg`, but where the bus view stands it copies from `bus_img` (so a notice that goes away shows the bus view again, not the grid).
* A layer that is on is restored and redrawn every tick unless it is cached (table above); cached layers are protected by the clip list of the layers below them.
* The annotation layout (`ann_plan`) runs in the plan phase too: the places the bubbles left are vacated first, then the rectangles go into the clip lists and into
  `ovl[]`.

### 2.4 One write per pixel and tick

* Nothing is copied to the screen while drawing. `layer_end` and the chrome only `dmark` rectangles.
* At the end of the tick `dflush()` writes the union of the dirty rectangles: per row the intervals are sorted and merged, every pixel is written at most once
  (copy_words, word aligned). No extra full-screen copy; only rectangles that changed are on the list (a knob menu that did not change is not copied at all).
* The sweep comes after the flush. Places that a layer left inside the grid are NOT copied (the background would show for one frame before the traces come back):
  they go to `fixr[]`, and the sweep paints them from bg and traces in one write per pixel (`fm` mask in the word loop). What the sweep leaves alone
  (other layers in `ovl[]`) is copied as usual.
* Rectangles of layers inside the grid are in `ovl[]` (the sweep clips them): all layers of the table, the two grid columns of the trigger marker, the bubbles.

## 3. Cost

The tick copies as little as possible: one union copy instead of one per region (the chrome rectangles are copied only when they were
drawn: with an unchanged menu the right column is not copied), the knob menu is redrawn only when its signature changes,
and no strip is saved. Costs: `bus_img` (512 KB RAM, copied once per redraw of the bus view), the clip tests in `fill` / `text` (only while a clip list
exists), the clip cut in `restore` (per row, few rectangles). Host counters `t_mid` / `t_copy` (link 0x6e op 11) are low; the device
measurement is done with `tools/perf_probe.py` (target: UI tick <= 30 ms, 100..140 wfm/s).

## 4. The flicker meter and the tests

Host only (`#ifdef HOST` in `ui.c`): every store into the frame buffer goes through `wr32()` / `FBST()`. A pixel that gets a different value than the one written
before in the same tick counts one **transient write** (`tw_cnt`). A tick starts at `ui_tick`; a sweep outside a tick (new record) starts its own epoch.

Link `0x6e`:

| op | meaning |
|---|---|
| 17 | `[17, reset, x, y, w, h]` (u16 little endian): reply `[0, u32 count]` = transient writes in the rectangle since the last reset; `reset` = 1 clears the counters of that rectangle |
| 18 | the next tick composes the whole screen from scratch (reference picture) |
| 19 | `[19, text]` shows a notice |
| 20 | reply `[0, ncols]`: columns of the open menu page |

`tools/tests/test_otd_paint.py`:

* notice and external card churn (changing texts and widths, changing signal and bubbles) over the F-key menu with 1, 2 and 3 columns and over the knob menu: 0
  transient writes in the menu, notice and toast rectangles, menu pixels equal before and after;
* menus opened and closed (F columns, knob menu): 0 transient writes on the whole screen; popups (histogram + spectrum) with notices, toast and ticker: 0 in the popups,
  the notice, the toast and the ticker; bus view with notices: 0 and no hole in the picture; trigger marker moving: 0;
* the screen after a complete redraw (op 18) equals the screen reached incrementally by the same sequence (menus, popups, messages, all of it; the ticker and
  the rate in the top bar are masked, they change by themselves).

## 5. Open

* The layers redrawn every tick (ticker, popups, toast, notice) could get a content signature so that they are not even redrawn when nothing changed (saves
  CPU, not flicker).
* The sweep itself writes trace pixels in the grid; those are single writes per sweep, but a main-loop sweep and the tick sweep are two writes in two ticks (new data).

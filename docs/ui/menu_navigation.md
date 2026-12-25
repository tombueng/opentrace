# Menu navigation with the F keys and the V0 knob

Code: `target/otd/menu.c` (navigation block), `target/otd/ui.c` (`draw_menu_col`, region `R_MENUX`).

## The keys of the DSO5072P

F1..F5 sit next to the screen, **F0** above them is MENU ON/OFF, **F6** below is printed MODE. So a menu has **5 rows** (`menurows`, UTILITY > MENU ROWS, 3..7: other scopes have other numbers of keys). With 7 rows the panel has no key left for "next column": **F7 then takes the MODE job** (next column), the 7th row of a column is reached with V0.

## Layout

* A page has any number of entries (up to 16; the page Bus has 30 and is only reachable through its own code path, its limit is `MAXENT` = 32: the key of every other page is `page * 16 + entry`, so `menu_item` / `menu_press` refuse entries >= 16). They are shown in **columns of `menu_rows` entries**, the column nearest to the keys first. The number of columns follows from the entries, nothing is fixed: the geometry (tile width, gap, row height) is computed from `menu_rows`, so a UI zoom only scales these numbers.
* **Balanced columns:** the entries are spread evenly over the columns the count needs, not filled five by five: 11 entries on 5 rows are 4 + 4 + 3, the 16 entries of System are 4 x 4. `menu_per()` (menu.c) is the number of entries per column; entry `e` sits in column `e / per`, row `e % per`; the F key of a row that a short column does not have does nothing. The empty slots are faint tiles.
* **Larger text:** with few rows (tile height >= 70 px) the label is drawn in the 15 px font and the value in the largest font that fits (19 px, 24 px at UI zoom 125 / 150); a longer text falls back one font size.
* **UI zoom** (Display > UI ZOOM, entry 12, setting `uizoom` 100 / 125 / 150): tile width, carousel card heights and the neighbours grow by the factor and larger fonts are picked. Above 100 % the column nearest to the keys is wider than the baked right column, so it is an overlay over the grid like the other columns (region `R_MENUX`, the trace area narrows accordingly). What does not scale: the cards, the top bar, the bus view and the popups (the fonts come from a pre-rendered atlas with seven sizes, there is no continuous scaling).
* Column 0 is the right column. Further columns are an overlay to its left over the grid (a region like the popups, the traces are redrawn around it).
* **F1..F5** press the rows of the **active column** (the column of the cursor); the F tags are drawn on that column only. **F6** (MODE) moves to the next column.

## V0 (multi-purpose knob)

| Action | Menu closed | Menu open, walking | Value mode |
|---|---|---|---|
| turn | (browsing stored records: pin / filter as before) | the cursor walks through all entries, across columns | changes the value of the entry |
| click | opens the **pinned menu** (or closes popups) | presses the entry; if its value changed: **value mode** | back to walking |
| hold 0.6 s | - | **knob menu (carousel):** pins or unpins the entry at once (focus stays on it). **F-key menu:** opens a small **PIN / UNPIN** and **CANCEL** menu for the entry | - |

* The knob menu starts with the section **Suggested** (entries chosen from what the scope sees: clipped -> V/DIV, bus -> BUS VIEW, ...; Display > SUGGEST), the focus starts there when it has entries (docs/insight_overlay.md section 11).
* In the zoom tour (F1) V0 turn steps to the previous / next feature, click keeps the measurement on a card, hold clears; any other key ends it. In the bus view V0 turn steps through the stream, click opens the knob menu at ZOOM (turn = zoom to the bits), hold leaves (docs/bus_view.md).
* A tip with a pointer (`F0 ->`) points at an entry: F0 opens its page with the cursor on it, then the **tile blinks** (3 px border, 400 ms phase, `guide_blink`) and its corner names the key that presses it **now**: the row key (`F1` .. `F5`) in the column of the cursor, or `F6` (MODE) when the entry lies in another column (`V0` when UTILITY > F KEYS is set to rows only): `menu_key_for()` in menu.c, drawn by `draw_menu_col`. The badge itself says `F0` only: it is hidden as soon as a menu is open. F1 has two jobs: with the menu **closed** it starts the tour (badge `F1 > TOUR`, the tour tips now say "F1 (menu closed)"), with a page **open** it is row 1.
* Value mode: pairs of minus / plus entries (TIME/DIV, trigger level, pulse time) use the matching one, V/DIV and POSITION of CH1/CH2 and KEY LEDS step both ways, every other entry has a way back too (`v0_kind` in menu.c): sound entries, setup slots, the bus view values, UI ZOOM and V0 SPEED step both ways; cyclic entries with a known number of states (slope, mode, averaging, window, scheme, mask values, ...) go back by the other N-1 forward steps (a two-state entry: one); the coupling of a channel is switched by a relay and only steps forward (turn left: message, nothing is switched); actions (clear, store, run, open a page) are not turned: "press to run: click V0"; read-only lines say "read only". Turning right then left gives the start value (checked for every entry, `tools/tests/test_otd_value_mode.py`).
* The cursor stays while the menu is open; the menu closes after 60 s without a key.
* The pinned menu (page "Pinned") shows the pinned entries of any page, in the order they were pinned (16 at most, `pina`.. in settings.cfg). It has several columns when more than 5 are pinned.
* The remote key `FN-MZERO` keeps its meaning "close menu and popups".

## The knob menu (carousel)

* **Section strip:** a strip of marks at the right edge of the carousel, one segment per section (page) in the colour of the section and in proportion to its length, the section of the focus bright, a short bar at the focus itself. Geometry from the region (`CAR_X = W - CAR_W`, `CAR_Y`, `CAR_H`), no 800x480 literals; `UZ()` applies the UI zoom.
* **Turning:** one step = `v0div` quadrature codes in one direction (setting `v0div`, DISPLAY > V0 SPEED: 4 fast, **8 normal** (default), 12 slow, 16 slowest; a bigger value is slower; a change of direction counts again from zero). Slow or quick turning = one entry per step, **clearly fast** turning (steps closer than 40 ms) = from section to section, and a **half turn** (8 steps within 300 ms at 4 codes, the window grows with `v0div` so the turning speed in codes per second stays the same) leaps `list length / 24` entries per step: from the top to the bottom of the 400 entries in about one turn. A pause of 250 ms or a change of direction starts again (`car_turn`). The quadrature path of `panel_key` is the only user of `v0div`; remote `UI_KEY` turns are always one step.
* Tests: `tools/tests/test_otd_card_layout.py` (pixel test of the card heights and brightness at 100 % and 150 %, strip colours and the moving highlight, the leap, balanced columns, UI zoom columns).

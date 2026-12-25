# otd menu and key handling

The soft-key menu of the device service `target/otd` (code: `menu.c`, drawing: `ui.c`). A page has **five rows per column** (`menurows`, 3..7), the keys
are F1 .. F5 for the rows, F0 = MENU ON/OFF and F6 (printed MODE) = next column (details: [menu_navigation.md](menu_navigation.md)), values are text, not
segmented controls, and a menu is closed with its own menu key, F0, FN-MZERO, or after 60 s without a key. AUTOSET is the `CT-AUTOSET` key.
User view: [chapter 5](../manual/05-menus.md); every setting: [reference](../manual/reference.md).

![Trigger page](../img/otd_ui_trigger.png)

## Layout

An open menu replaces the measurement cards in the right column and puts its title in the top bar above the column
(`Trigger`, orange underline for the trigger page, white for the others). A tile shows label, key hint (`F1`..`F5` on the active column
only) and the current value. A page with more entries than rows is spread evenly over several columns (balanced: 11 entries are 4 + 4 + 3);
the empty slots are faint tiles. Colours of the value: white = plain, green = on, grey = off, light grey = information only. The tile
pressed last has a 1 px outline for one second. There is no AUTOSET entry on any page.

## Pages

The columns e1 .. e7 are the first entries of a page in order (older versions of this table named them F0 .. F6; today the key of an entry depends on its column and row). Newer entries (setups A / B, annotations, sound, bus, ...) are listed in [the manual, chapter 5](../manual/05-menus.md), which is the complete list.

| Key | Page | e1 | e2 | e3 | e4 | e5 | e6 | e7 |
|---|---|---|---|---|---|---|---|---|
| HZ-MENU | Horizontal | time/div - | time/div + | sample rate (info) | window 16 div (info; 8, 4, 2, 1, 0.5 with the zoom) | position - | position + | zoom x1 .. x32, center (8th: position 0) |
| TG-MENU | Trigger | edge rising/falling | level -2 counts | level +2 counts | mode auto/normal | sensitivity High (0x5500) / Mid (0x4000) / Low (0x39C0) | level 0 | level to the middle of CH1 (entries 8 and 9: hold-off - / +, 1-2-5 series 100 ns .. 10 s, the value shows the time) |
| TG-MENU (2nd press) | Trigger type | type Edge / Pulse / Overtime | polarity (edge: rising/falling, pulse and overtime: positive/negative) | condition `=` `!=` `>` `<` (pulse only) | time - | time + | | |
| MENU-ACQUIRE | Acquire | run/stop | single | persistence 1/2/3 layers | averaging (statistics window) off/2/4/8 s | **DETECT** (press = start, pressed while running = cancel) | **HISTORY** (opens the History page, value = records stored) | |
| MENU-DISPLAY | Display | cards on/off | histogram popup | spectrum popup | brightness - | brightness + | **DETECT** (as on Acquire) | **AUTO HINT** on/off |
| MENU-MEASURE | **Measure** | CH1 card 1 | CH1 card 2 | CH1 card 3 | CH2 card 1 | CH2 card 2 | CH2 card 3 (each press: next of FREQ, PK-PK, SHAPE, PERIOD, DUTY, PULSE +, PULSE -, RISE, FALL, OVERSHOOT, MEAN, RMS, MIN, MAX) | **DEFAULT** (FREQ, PK-PK, SHAPE) |
| MENU-MEASURE (2nd press) | **Log** | **LOG** start / stop | **CLEAR** | rows (info) | size (info) | file writes (info) | | |
| MENU-SR | **Reference** | **SLOT** R1..R4 | **STORE** the shown record (live or history) | **SHOW** on / off | **CLEAR** | **ALL** hide / show all | time base of the slot (info, `!` = not the shown one) | file `saved` / `RAM only` (info) |
| MENU-SR (2nd press) | **Mask** | **MASK** on / off | **REFERENCE** R1..R4 | **TOLERANCE V** +-1 .. 25 counts | **TOLERANCE T** +-0 .. 64 samples | **ON FAIL** count / stop / log | **CHANNELS** CH1 / CH2 / both | **OUTLIERS** samples outside the band that a record may have: 0, 1, 2, 4, 8, 16, 32 |
| MENU-UTILITY | System | sleep 1/5/15/60 min/never | version | info (wfm/s) | restart note | unknown key count | **DEAD TIME** (blind time, info) | **REC RATE** (records per second, info) |
| MENU-CURSOR | **Cursor** | **CURSORS** on/off | **SELECT** T1 / T2 / V1 / V2 | **MOVE -** (value = position of the selected cursor) | **MOVE +** | **STEP** fine / normal / coarse | `T2 - T1` (info, press: 1/dt) | `V1 - V2` (info) |
| MENU-CURSOR (2nd press) | History | **BROWSE** on/off (on: stop and show the newest record) | older -1 | newer +1 | back 10 | forward 10 | **STORE** on/off (`1 in n` when the ring skips records) | **CLEAR** |
| MENU-CURSOR (3rd press) | Search | **TYPE** Wider / Narrower / Glitch / Runt / Edges > / Level / Differs | threshold - | threshold + | **NEXT** hit | **PREV** hit | **RUN SEARCH** | channel CH1 / CH2 |
| MENU-CURSOR (4th press) | SW trigger | **LIVE** off / stop on match / count (starts with the condition of the Search page) | condition (info) | **CHECKED** records tested (info) | **MATCHES** count and rate (info) | **HIT LIST** n/32 (info) | **CLEAR** counters and list | **CHECK** all / every n-th (press doubles the minimum n) |
| VT-MATH-MENU | **Math** | **MATH M** on / off | **OPERATION** CH1 - CH2, CH1 + CH2, CH1 x CH2, CH1 / CH2, d/dt CH1, d/dt CH2, int CH1, int CH2 | **SCALE** auto (shows the shift in use) / x1/16 .. x16 | **CARDS** CH1 + CH2 / CH1 + M | **M CARD 1** | **M CARD 2** | **M CARD 3** |
| VT-MATH-MENU (2nd press) | **Filter** | **CH1 FILTER** off / low-pass / high-pass / median | **CH1 CUTOFF** n = 2 .. 256 sample periods | **CH2 FILTER** | **CH2 CUTOFF** | **DETECT ON M** (the recognition analyses M) | RAW DATA (info: history and references stay raw) | |
| VT-MATH-MENU (3rd press) | **Spectrum** | **SPECTRUM** popup | **PEAK TABLE** popup | **WINDOW** Hann / Rect | **SOURCE** of the table CH1 / CH2 / M | FFT TIME (info) | | |
| VT-CH1-MENU / VT-CH2-MENU | **CH1** / **CH2** | **COUPLING** DC / AC / GND | **BW LIMIT** Full / 20 MHz | **PROBE** 1x / 10x / 100x (software) | **INVERT** on / off (software) | **CHANNEL** on / off (software) | **V/DIV** (info: range x probe; press: notice) | **POSITION** (value in counts; press: zero) |
| VT-MATH-MENU (4th press) | **Trend** | **TREND** popup | **CHANNEL** CH1 / CH2 / M | **MEASURE** (14) | **RESTART** | VALUES n / 600 (info) | MEAN (info) | |

DETECT (Acquire entry 5, Display entry 6) starts the automatic recognition of the device (`autodet.c`, [reference](../manual/reference.md)): it probes the
timebases 11, 13, 15, 17, 19, 21, picks the one that shows the signal or bus best, sets it and shows the result as a card for 30 s (green for a valid bus);
meanwhile an amber card `DETECT running` shows the step, the value of the entry reads `running` (green). Nothing recognisable: the previous setting comes
back and the card `Nothing recognisable` appears. AUTO HINT (Display F6, default on, saved as `hint=` in `settings.cfg`) is the passive part: every 2 s one record
of the current timebase is checked and a decoded bus with high confidence (seen three times in a row) gets a card without changing the setting. DETECT is
refused while autoset runs and vice versa.

Trigger type page: the time steps through the 1-2-5 series from 20 ns to 1 s (20 ns, 50 ns, 100 ns, ... 500 ms, 1 s; values set from outside
snap to the next series value; shown as ns, us, ms, s). The type, polarity and condition are only active for Pulse (condition) and
Pulse / Overtime (polarity, time); with Edge the entries show the edge slope and the time as information. Every press goes through CONFIG
(offsets 12..18); trigger types: [../trigger_types.md](../trigger_types.md). The trigger card of
the footer reads `EDGE`, `PULSE >40us` or `OVERTIME 1ms` (type and time on the upper line, the level below, the icon shows the polarity).

![Trigger type page](../img/otd_ui_trigger_type.png)

Notes: a level step is 2 counts = 0.08 V at 1 V/div; time/div keys stay within index 9..22 (above that the FPGA scans);
RESTART only shows how to restart (`otd` has no restart command: power cycle, or stop it with 0x7e and let the supervisor start
it); brightness steps are 10 of 109; the sleep time and the brightness are saved. Every change of the acquisition runs through
the CONFIG routine (`cfg_apply_payload`), the same as the link command 0x70.

## Keys

| Key (hantek.KEYS) | Action |
|---|---|
| FN-0 .. FN-6 | the keys F0 .. F6: F0 = MENU ON/OFF (closed menu: opens the last page), F1 .. F5 = rows of the active column, F6 = next column (UTILITY > F KEYS = rows: F0 .. F6 are rows 1 .. 7) |
| HZ-MENU / TG-MENU / MENU-ACQUIRE / MENU-DISPLAY / MENU-UTILITY | open page; the same key closes it (TG-MENU: a second press switches from Trigger to Trigger type, a third closes) |
| HZ-TBADD / HZ-TBSUB | time/div slower / faster |
| TG-PADD / TG-PSUB / TG-PZERO / TG-PHALF | level +, -, zero, 50 %; **while stopped (or browsing) with a non-empty history: TG-PADD / TG-PSUB = 10 records newer / older** |
| HZ-PADD / HZ-PSUB | history: one record newer / older (only while stopped or browsing; in run mode the notice `history: press STOP first`) |
| MENU-CURSOR | Cursor page, 2nd press History, 3rd Search, 4th SW trigger page, 5th closes; on the Cursor page HZ-PSUB / HZ-PADD move the selected cursor |
| MENU-MEASURE | Measure page, 2nd press Log page, 3rd closes |
| MENU-SR | Reference page, 2nd press Mask page, 3rd closes |
| CT-RS / CT-SINGLESEQ / CT-AUTOSET | run-stop / single / autoset |
| VT-CH1-MENU / VT-CH2-MENU | channel page (coupling, bandwidth, probe, invert, on / off); the other channel's key switches the page, the same key closes it. Writes to the analog stage only with `-K` or behind `analog.enable` (see [reference](../manual/reference.md) section 21) |
| VT-CH1-VBADD / VT-CH1-VBSUB, VT-CH2-... | VOLTS/DIV: one range per detent through `afe_set_vb`, walked at least 100 ms per range; notices at the ends and when the front end is locked or the relay limit (40 per 10 minutes) is reached |
| VT-CH1-PADD / VT-CH1-PSUB / VT-CH1-PZERO, VT-CH2-... | position: one count per code (fine knob), zero; a triangle at the left edge of the grid shows the zero-volt line |
| VT-MATH-MENU | Math page, 2nd press Filter, 3rd Spectrum, 4th Trend, 5th closes (the spectrum popup: Display page entry 3 or Spectrum page entry 1) |
| FN-MZERO | close menu and all popups (histogram, spectrum, peak table, trend), the help page and the probe check |
| CT-HELP | help page over the grid (see below); HELP again closes it |
| CT-DS | DEFAULT SETUP (press twice within 3 s, see below) |
| CT-STU | SAVE TO USB: screenshot and CSV to the stick at the front port (see below) |
| TG-FORCE | FORCE TRIG: one record now |
| TG-PROBECHECK | probe compensation help with live check of CH1 |
| HZ-PZERO | horizontal position 0 (the zoom stays); with a stored record shown also back to the live record |
| HZ-PSUB / HZ-PADD | horizontal position: the display window left / right by one pixel per code (four codes per detent = 1/160 of its width, `horiz.c`); on the Cursor page the selected cursor, on the History / Search / Software trigger pages and while a stored record is shown the records older / newer |

The panel codes are built into `otd` (press = even code, release = odd code
and ignored; encoders: four quadrature codes per detent, see [reference](../manual/reference.md)). Unknown codes go to `/tmp/otd.keys`
(`t=<ms> code=0x2a (42)`) and to the notice line; the map is overridden by `/own/ui/keys.cfg`:

```
# <code> <key name or index>          "reset" as a line clears the default map first
0x30 CT-RS
31 = HZ-TBADD
32 17
```

The link command **0x72 UI_KEY `[key u16]`** executes the same function with the key index (0..48), reply `[0]` ok, `[1]` unknown.
Tests and remote control therefore exercise the logic of the panel (`tools/tests/test_otd_ui.py`).

## Help, default setup, USB, force trigger, probe check (`extras.c`)

These keys had no function before. `ui_key()` offers every key to `extras_key()` first; drawing is in `ui_extra.inc` (included by `ui.c`).

| Key | What it does |
|---|---|
| CT-HELP | Opens the help page (600 x 376 px over the grid). The physical keys **F1 .. F6** choose the page (F0 = MENU ON/OFF closes the help; with UTILITY > F KEYS = rows: F0 .. F5; the remote key names FN-0 .. FN-5 always mean page 0 .. 5): **KEYS**, **KNOBS**, **MENUS**, **STATUS** (live: mode, time base, trigger, rate, history, version), **FILES** (USB), **ABOUT**. Closed by HELP or FN-MZERO; any key that opens a soft key page closes it, too. While the help is open the F keys select help pages, not menu rows; the menu is closed when the help opens. "Hold HELP" (long press) does not exist: the release code of a key is not evaluated. |
| CT-DS (DEFAULT SETUP) | First press: amber card `press DEFAULT SETUP again to confirm (within 3 s)`. Second press within 3 s: **time base 14, rising edge, auto trigger, level 0, default sensitivity (`SENS_DEFAULT` of `config.c`), trigger type edge (positive, `>`, 1 us), RUN**, menu, help and all popups closed, history view left, persistence 1, averaging window 40, cards on, autoset cancelled; green card `DEFAULT SETUP` and notice `default setup done`. After 3 s the confirmation lapses. The change goes through CONFIG (`cfg_apply_payload`), the same as a remote CONFIG. **Not touched:** the analog stage (VOLTS/DIV, position, coupling; no `analog` files, no AFE registers), cursors, references, mask, math and filter settings, the measurement log, the history contents, brightness, sleep time, the key map, measurement card selection. `settings.cfg` (UI file) is written by the usual delayed write. |
| CT-STU (SAVE TO USB) | See below. |
| TG-FORCE | Forces one record. It is done in software: the auto trigger is switched on for exactly one record (the FPGA forces it after about 100 ms) and the old setting comes back (notice `forced record taken`). While stopped it takes one SINGLE record and stays stopped. With RUN and auto trigger there is nothing to force (notice). |
| TG-PROBECHECK | Popup at the top centre: `Probe compensation: connect the probe to the 1 kHz output, adjust the trimmer until the square wave has flat tops.` As soon as CH1 shows a 0.85 .. 1.15 kHz signal with more than 6 counts peak-to-peak it shows the frequency, **overshoot** (highest sample in the first quarter of a high phase above the plateau, in % of the swing) and **top slope** (first half minus second half of the middle of the plateau, % of the swing, smoothed over about 4 records) and a verdict: green **FLAT** (|slope| <= 2.5 % and overshoot <= 5 %), amber **OVER** (top falls: slope > 2.5 %, overcompensated), **UNDER** (top rises, undercompensated), **RINGING** (overshoot only). Needs complete high and low phases in the record: `set the time base to 200 us/div .. 1 ms/div` if not. Closed by the key again or FN-MZERO. |
| HZ-PZERO | Leaves the history view (back to the live record); live: notice only. |

![Help page](../img/otd_ui_help.png)

### SAVE TO USB

A USB stick at the **front** port (the Linux kernel of the scope has `usb-storage` and OHCI; the stick appears as `/dev/sda1`, `/dev/sdb1`, or without partition table as `/dev/sda`, `/dev/sdb`). FAT (vfat) first, then whatever `mount` detects. Steps (state machine in `extras_poll()`, the main loop never waits):

1. Key press: the **screen is captured** (back buffer of `ui.c` plus the traces of the shown record; **never read from /dev/fb0**; cursors, references and persistence layers are not in it) and the **CSV text is built** at the same instant (so the notice of the next steps is not on the picture).
2. Shell child `mount` (`os_usb_cmd(0)`, `/mnt/usb`; it creates `/tmp/otd.usb.ok` only if the mount worked), time limit 10 s. No marker: notice `no USB stick`, nothing is written (the files would otherwise land on the root file system).
3. The files `opentrace_NNNN.png` and `opentrace_NNNN.csv` (NNNN: first number where neither file exists, 0001 .. 9999, nothing is overwritten) are written: 800 x 480 RGB PNG with stored deflate blocks (no compression, 1.15 MB, own writer without libc, the heartbeat for the watchdog is given between the 64 kB blocks), and the CSV `channel,measurement,value,unit,usable,noisy,spread,n` with `SETUP` rows (time per div, sample period, trigger level, falling, auto) and one row per measurement of CH1, CH2 (and M while on): value in the raw unit of the table (`mHz`, `ps`, `permille`, `uV` for the voltages, `code` for SHAPE: 0 signal, 1 sine, 2 square).
4. Shell child `sync; umount` (time limit 10 s). Notice `saved opentrace_0001.png` (the CSV has the same number); `USB: write failed`, `USB: no free file number` or `saved, unmount timeout: wait before removing` otherwise. A second press while busy: notice `save: busy`.

The same composition serves the link command `0x66` (the picture of the screen for the PC, Experimental): offset 0 freezes one snapshot, see [host_api.md](../host_api.md#33-the-picture-of-the-screen-link-command-0x66-experimental).

Host simulation: the directory `$OTD_TMP/usb` (default `./usb`) is the stick; it is "mounted" if it exists (`OTD_USB_SLOW=n` makes the mount take n seconds, for tests).

## Remote overlay

![Remote overlay](../img/otd_ui_remote.png)

A command from the link (UI_KEY, CONFIG, register writes, acquisition, shell) shows an orange `REMOTE` badge in the top bar and
a ticker with the last four commands at the top left of the grid (`UI_KEY HZ-TBADD`, `CONFIG tb=14 lv=10`); repeated
commands are merged (`x3`), lines age and disappear after 8 s. Passive commands (STATUS 0x71) do not show it.

## Popups

![Histogram and spectrum](../img/otd_ui_popups.png)

Histogram (top right): both channels in 64 bins, peaks marked, text `digital +2.46 V / -2.34 V` (high / low level), `DC +0.90 V` or
`analog (no levels)`. Spectrum (left of it): 512-point FFT, 60 dB range, peak frequency per channel. Details and the cost
estimate for the ARM in [reference](../manual/reference.md)

## Math channel, filters, peak table, trend

![Math channel M](../img/otd_ui_math.png)

The Math page (VT-MATH-MENU) switches the third trace **M** on: magenta, drawn in the same row sweep as CH1 and CH2 (also with the persistence layers, without flicker), lit `M` badge in the bottom strip. OPERATION chooses CH1 - CH2
(differential measurement), CH1 + CH2, CH1 x CH2, CH1 / CH2, the derivative d/dt or the integral of CH1 or CH2; SCALE `Auto` fits the result into the 8 bit range (the shift in use is shown, `Auto x1/2`). CARDS `CH1 + M` replaces the CH2
cards by the cards of M (their measurements: M CARD 1..3); the recognition can analyse M (Filter page, DETECT ON M). Details, formulas and the limits: [reference](../manual/reference.md)

![Math page](../img/otd_ui_math_menu.png)

The Filter page sets a filter per channel in front of the display and the measurements (not in front of the history, the references or the mask test): low-pass (time constant n sample periods), high-pass, median of three
(against spikes). A card with a filter says `(LP)`, `(HP)` or `(MED)` in its label.

![Peak table](../img/otd_ui_peaks.png)

The Spectrum page adds the **peak table** (second row, left): the five largest peaks of CH1, CH2 or M with the frequency (sub-bin interpolation) and the level in dB against the largest, and `THD 2..5` in percent; WINDOW switches Hann /
rectangle. The spectrum is computed at most every 500 ms; the same numbers over the link: command 0x7a (`Scope.spectrum_peaks()`).

![Trend](../img/otd_ui_trend.png)

The Trend page shows the last 10 minutes of one measurement (channel and measurement are chosen on the page; one value per second, newest at the right edge, min / max / mean below, a gap where there was no usable value). A new selection
restarts the ring. Over the link: command 0x7b (`Scope.trend_read()`).

## Stable cards

![Noisy signal](../img/otd_ui_noisy.png)

CH1 (clean sine): `10.000 kHz` `stable`, `6.00 V` `ac 2.12 V`. CH2 (noise): `163 kHz` `±5.4 %`, `2.4 V` `±1.0 V`. See
[reference](../manual/reference.md) for the statistics.

## Settings

`/own/ui/settings.cfg`: `sleep`, `tcfg`, `tpt`, `thold`, `tsens` (time base, trigger and hold-off, packed), `hz` (horizontal position and zoom, packed), `brightness`, `persist`, `avg`, `cards`, `hint`, `m10`..`m22` (cards), `log`, `refshow` (bits of the shown references), `xc0`..`xc2` (cards of M), `pmath`, `pmop`, `pmsc`, `pmcd`, `pmdt` (math), `pf1t`, `pf1n`, `pf2t`, `pf2n` (filters), `pwin`, `psrc` (spectrum), `tchan`, `tmeas` (trend), `mask`, `msl`, `mch`, `mx`, `my`, `mact`, `mmin` (mask test) (text, `key=value`). A change only marks the file as changed: it is written at most every 5 s
(the first change after start at once), at quit and at standby, and never when nothing changed (flash wear; [reference](../manual/reference.md)).

## Cursors, measurements, log

![Cursors](../img/otd_ui_cursor.png)

Cursor page: two dotted time cursors (blue) and two voltage cursors (amber) in the grid, drawn inside the trace sweep; the card at the bottom left shows `dt`, `1/dt`, `dV`, the levels V1 / V2 and the times T1 / T2 relative to
the trigger point (1 V/div and 25 counts per division as everywhere). SELECT picks the cursor, MOVE - / + (or HZ-PSUB / HZ-PADD) moves it by the STEP (1 sample, 1 pixel = 5 samples, 8 pixels).

![Chosen measurements](../img/otd_ui_measure_cards.png)

Measure page: each of the six cards of the right column shows the measurement of your choice (here CH1 FREQ, PERIOD, DUTY and CH2 FREQ, RMS, SHAPE). Rise and fall times shorter than three sample periods are shown as
`<` the resolution with `unresolved` in amber:

![Unresolved edge](../img/otd_ui_measure_unresolved.png)

Log page: LOG start / stop writes a row of the stable values per second to `/own/log/measure.csv` (flushed every 10 s, rotated at 1 MB), CLEAR deletes it; the PC reads it with 0x76 / `Scope.log_read()` ([reference](../manual/reference.md)).

## History and search

The ring holds the last 512 records of the run mode; browsing needs STOP (or the menu `BROWSE`). The top bar then shows the browse bar
(`37/512  -4.2 s`: position, age relative to the newest record, amber ticks for search hits, orange cursor), the grid shows the stored record
(single layer, the cards and popups belong to it) and the hint `HISTORY 37/512` at the bottom left (`MATCH` for a search hit).
Run (CT-RS) or any command that starts the acquisition returns to the live record. NEXT / PREV on the Search page jump to the next / previous hit
from the shown position (from the live record: PREV = the newest hit); `search: no more matches` ends the list. Types, thresholds and the
link commands: [reference](../manual/reference.md)

### Software trigger (stop on match / count)

LIVE on the SW trigger page tests every new record of the run mode with the condition of the Search page (type, threshold, channel). **stop**: the first match stops the
acquisition, the hit record stays on the display (and in the history: browse with the arrow keys), an amber card `MATCH: glitch 1.2 us` shows the records tested and the time
since start; RUN watches again. **count**: the acquisition goes on, the card shows hits, rate and the length of the hit list (last 32 hit records, read over the link). If the test
would cost more than 20 % of the record interval only every n-th record is tested; the card then says `checks every 4th record` (blind time, [reference](../manual/reference.md)).

![History browse](../img/otd_ui_history_browse.png)

![Search hits](../img/otd_ui_history_search.png)

## Reference curves and mask test

Reference page (MENU-SR): STORE copies the shown record (live or the one of the history view) with its time base into the selected slot R1..R4 and writes `/own/ref/rN.ref` (the only
flash write; SHOW / HIDE are saved with the settings). The reference is drawn thin and dim behind the live traces, only at its own time base. The Mask page (MENU-SR twice) sets the tolerance
band around a reference (+-counts vertically, +-samples horizontally), the channels, the number of tolerated outlier samples (OUTLIERS; single spikes are removed anyway) and the action on a fail (count, stop, log to `/own/log/mask.csv`); the card shows pass, fail, the fail rate and
`checks every n-th record` when the test is too slow for every record. Details, files and the link commands 0x78 / 0x79: [reference](../manual/reference.md).

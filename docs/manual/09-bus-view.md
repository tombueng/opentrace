# 9. The bus view

## Purpose

When the automatic recognition is **sure** about a bus, the scope stays on it and shows it in the most informative form: the **data stream is in focus**, the curve goes to the background (or to a strip) and is **aligned bit by bit** with the decoded events. V0 steps through the events and zooms from the whole decoded span down to the single bits of one event.
Decoders: **UART** (also RS-485 and RS-232), **I2C**, **SPI**, **CAN** (11 / 29 bit, with CRC and stuff bits), **CAN FD** (bit rate switch, 0 .. 64 bytes, CRC 17 / 21, stuff count), **LIN** (break, sync, protected ID with parity, classic / enhanced checksum), **Modbus RTU** (over UART or RS-485: address, function, data, CRC16), **1-Wire**, **DMX512** (a universe of up to 512 slots), **WS2812 / SK6812** (colour chips, LED matrix).

Besides the time-true Timeline and the Table of the stream the bus view has a **third layout that shows what the data means**: the CAN / CAN FD **node table** (one row per identifier with count, period, stable and varying bytes, changes in colour), the **DMX grid** (the universe as a raster of coloured cells), the **WS2812 strip or matrix** in the real colours of the LEDs, and the UART **text**. Every bus type is shown below as the simulation delivers it: recognised, decoded, in the layout that suits it (both channels carry the same clock or the clock / data pair of the bus).

| | |
|---|---|
| ![UART as text: lines, control characters marked, gaps marked](../hero/bus_uart.png) | ![RS-485 / Modbus RTU: address, function, data, CRC per frame](../hero/bus_rs485.png) |
| *UART 9600 8N1 as text (`~` = time between records that was not seen)* | *RS-485: Modbus RTU frames* |
| ![CAN node table: one row per identifier](../hero/bus_can.png) | ![CAN FD node table](../hero/bus_canfd.png) |
| *CAN 500 kbit/s: node table with count, period, stable / varying / changed bytes* | *CAN FD 1 / 2 Mbit/s: node table* |
| ![LIN frames](../hero/bus_lin.png) | ![I2C transactions](../hero/bus_i2c.png) |
| *LIN 19200: break, sync, ID, data, checksum* | *I2C 100 kHz: address, data, ACK* |
| ![SPI bursts](../hero/bus_spi.png) | ![1-Wire: reset, presence, ROM command, bytes](../hero/bus_1wire.png) |
| *SPI mode 0, 1 MHz: one transaction per row* | *1-Wire: skip ROM, convert, read scratchpad* |
| ![DMX grid](../hero/bus_dmx.png) | ![WS2812 strip](../hero/bus_ws2812_strip.png) |
| *DMX512: the universe as a 32 x 16 grid, values in the cells* | *WS2812 strip: 20 LEDs, length from the frame* |
| ![WS2812 matrix](../hero/bus_ws2812_matrix.png) | ![CAN timeline: frame fields and CRC over the dimmed curve](../hero/can_decoded.png) |
| *WS2812 8 x 4 matrix, zigzag wiring, first LED top left* | *The Timeline: CAN frame fields at their true time* |

**Status: [host].** The bus view, its search and the golden bus were built and tested with the PC simulation of `otd` (view tests, a sanitizer fuzzer, decoders against a generator, reconstruction against the record) and the recognition on the device with the ESP32 bus simulator. The redraw cost on the scope (estimated 10 to 25 ms, the largest single cost of the view) and the real time-stamp jitter between records are **[open]**. Background and design: [bus_view.md](../bus_view.md).

![Timeline layout: I2C with the cursor on a data byte (simulation)](../img/bus_timeline_i2c.png)

*Simulation: the Timeline layout, I2C, the curve dimmed in the background, the decoded events at their true time.*

## How it opens (and how you leave)

```
OFF -> CANDIDATE   a decoded bus with confidence >= 80 that is not closed by you
CANDIDATE -> SURE  >= 3 decoded records of the same bus over the SURE AFTER time (default 1.5 s)
SURE -> ACTIVE     VIEW = Auto (default);  SURE -> OFFER: VIEW = Offer (card "BUS VIEW", click V0)
ACTIVE -> OFF      you hold V0, or the signal / the time base changes (twice; three times when active)
```

* **VIEW** (Bus page, setting `bvm`): **Off**, **Offer** (a card offers it, click V0 opens it), **Auto** (default: it opens by itself).
* **You are never locked in.** Hold V0 (0.6 s) leaves; the page entry `NOW` leaves or opens; the F keys keep opening the menu next to the view (the view narrows to the free width); a changed signal or time base closes it by itself. A signal that you closed is remembered (8 signals, `bvd0` .. `bvd7`) and does not reopen until **FORGET** on the Bus page. `VIEW = Off` or a lost signal is no memory.
* While the view is open the traces under it are not swept (the plot area belongs to the view): the rebuilt curve is cheaper than the sweep.
* The decoded data stays on the screen while a record holds no message (header: `WAITING`, `last data n s ago`).

## Steps

1. Connect the bus, set the time base so that a bit is at least 8 samples wide (or press DETECT: [chapter 8](08-insight.md)). After about 2 to 4 s the plot area is replaced by the view (header: title of the card, `LIVE`, counts, errors, decode time).
2. **Turn V0:** step through the stream. The first turn **holds** the view (`HELD`) on the first event of the shown record; turning left starts at the newest event; further turns walk back and forward over record borders (an earlier record is shown from a ring of the last four raw records while it is kept); turning right past the newest event returns to `LIVE`.
3. **Click V0:** the knob menu opens with the focus on **ZOOM**; click selects it, turn zooms in **1/3-octave steps** (27 steps, about 24 samples at the end) around the cursor event until the **bit cells** show, click leads back.
4. **Hold V0:** leave the view.
5. Open the page **Bus** (MENU-DISPLAY a second time while a view is offered or active, or the last section of the knob menu) for every setting; each entry has a help text.

### Reading the Timeline (default layout)

* The whole area between header and footer is the **time axis** of the shown record. Per lane (CH1 / CH2, or CLK + data for I2C / SPI) the curve is drawn **dimmed in the background**; the decoded events lie over it as bars at their **true time**. Value text in the chosen radix as soon as a bar is wide enough, otherwise a coloured block (error red, ACK / NACK, address, CAN fields, pixel colour). Adjacent bars alternate in brightness.
* Above the lanes an **overview bar** shows the whole record, the decoded span and the window; below them a time ruler.
* When a bit cell is wider than 12 px (5 px for the cursor event) every event grows a second row: one box per **bit cell** with its value, cell boundaries through the lane, the **sampling instants** as orange dots on the real curve, and at 16 px the kind of the cell (S start, D data, P parity, T stop, A ack, x stuff bit, I id, C control, R crc ...).
* **Bubbles:** an event too narrow for its text that is an error, a NACK, a start / repeated start / stop or a CAN error frame gets a label with a dotted leader (`!` + text, red for errors, blue for the rest), at most 8, placed by the same no-overlap placement as the annotations.
* The footer says in words what the cursor event is (`[FOUND]`, `[GOLDEN: other value]` where it applies), its time, the zoom and hints.

![UART at bit level: the knob menu on ZOOM, bit cells and sampling instants (simulation)](../img/bus_timeline_bits.png)

*Simulation: zoom 17, UART.*

### The Table layout (menu Bus > LAYOUT = Table)

The renderers read the **stream** over many records, not a single record; a scrollable history with gap markers (`~ not seen 3.9 ms`), newest at the bottom, and a curve strip about a third of the height.

| Bus | Table |
|---|---|
| UART | byte cells in the chosen radix (Hex / Decimal / ASCII / Binary), grouped by 1 / 2 / 4 / 8, the ASCII character under each (`P` / `F` for parity / framing error, cell red) and the stream as a text line; the biggest font in which every byte fits |
| I2C | one row per transaction with its start time: chips `S`, address, `R` / `W`, `A` (green) / `N` (red), data bytes with their ACK, `Sr`, `P` |
| SPI | one row per burst (clock gap), byte chips; with two analog channels one is the clock and one a data line, labelled MOSI or MISO (menu SPI LINE; the other line is not captured and the header says so); the chip select is only inferred from clock gaps; SPI ORDER MSB / LSB first |
| CAN | frame table `time / ID / type / DLC / data / CRC / ACK`, the field of the cursor outlined; stuff bits show in the strip at bit level; a differential pair CH1 - CH2 is used when the card says so; the node table is the third layout (below) |
| CAN FD | the CAN frame table; type `FD STD` / `FD EXT`, DLC column = number of data bytes (up to 64); the footer says whether the bit rate was switched; CRC bad also when the stuff count is wrong |
| LIN | one row per frame: `BREAK`, `SYNC`, `ID 0x23` (red with the parity bad), data bytes, `CHK ok` / `CHK enh` / `CHK bad` |
| Modbus RTU | one row per frame: `addr 1`, `fn 3` + name (READ HOLDING ...), data bytes, `CRC ok` / `CRC bad` (red); a function with bit 7 set is an exception response |
| 1-Wire | `RESET` + presence time, `ROM` command with its name (READ ROM, MATCH ROM ...), bytes |
| DMX512 | one bar per slot of the **universe** (up to 512), unseen slots a thin line; header: slots seen, frame length, runs placed, break and MAB; V0 steps through the known slots; the grid is the third layout |
| WS2812 | colour chips (menu WS ORDER) of the newest frame with the LED count; the chip of the cursor is outlined with its R / G / B values; the matrix is the third layout |

![Table layout: UART stream with gap markers (simulation)](../img/bus_table_uart_stream.png)

![Table layout: a DMX universe (simulation)](../img/bus_table_dmx.png)

### The view of the bus (LAYOUT = Nodes / Grid / Matrix / Text)

Menu Bus > LAYOUT steps Timeline, Table and, for CAN / CAN FD, DMX, WS2812 and UART, the view of the bus (setting `bvy` = 2; the other buses skip it). It uses the whole area.

**CAN / CAN FD: node table.** One row per identifier: `ID`, `TYPE` (STD, EXT, RTR, FD STD, FD EXT), `FRAMES`, `PERIOD`, `DATA`. The data bytes tell what moves on the bus: **dim = stable** (never changed), **boxed blue = varies** (differed at least once), **amber = changed since the frame before** (the diff against the previous frame of that identifier). **V0** turn steps through the rows (the footer gives the counts, the period range and how many bytes are stable or vary; turning past the last row ends the selection), **ID FILTER** keeps one row, **FILTER = Errors only** keeps the identifiers with a bad CRC (`!n` after the count). LAYOUT = Table gives the frame list again.

What the table does **not** claim: a record is 4064 samples, so the table counts **what was seen**. Records are not gapless; the header says how many gaps passed, `+` after a count means "at least" (the identifier was counted over a gap), fragments cut by a record edge are named, never counted. The **period** is the shortest interval between two frames of an identifier inside one stretch without a gap: it exists only for identifiers that repeat within one record (at 500 kbit/s with 400 ns per sample: about 1.6 ms), otherwise the cell shows `-`; `~` marks an irregular identifier (intervals differ by more than a quarter). There is no bus load and no statement about completeness ([chapter 20](20-limits.md)).

**DMX: grid.** The universe as cells, slot 1 first: 32 x 16 (default), 16 x 16, 16 x 32 or 8 x 64 (menu GRID; with 16 x 16 the page follows the cursor). The colour is the value (dark blue 0 .. white 255, legend at the lower right), GRID OPT shows the number in the cell (hex; decimal with RADIX = Decimal when it fits), **slots not seen are dimmed**, the row labels give the first slot of each row, **V0** moves the cursor over the seen slots and the footer names channel, value, percent and hex. The header gives start code, break, MAB and the frame length (learned from a frame that fits a record, or set with DMX SLOTS: a 512 slot frame does not fit one record, so set it).

**WS2812 / SK6812: strip and matrix.** Every LED is a cell in its real colour (a 4 byte LED adds its white channel); a LED that is on but black is a dark outlined cell, a LED not seen is dimmed. Menu **GRID** chooses the strip (as big as all LEDs fit) or a matrix of 4 x 4, 8 x 4, 8 x 8, 16 x 8, 16 x 16, 32 x 8, 8 x 32, 32 x 16 or 16 x 32 (columns x rows; the matrix size also sets the frame length); **GRID OPT** chooses rows or **zigzag** and the **start corner** (top left, top right, bottom left, bottom right); **WS ORDER** the wire order GRB, RGB, BRG, GBR, RBG, BGR with 3 bytes, or the same with 4 bytes (white last, RGBW). The LED count comes from the frame length (a reset in front and behind in one record, or the matrix size). A record shows only the LEDs at the start and at the end of a frame (about 13 + 13 at 100 ns per sample, 27 + 27 at 200 ns); the middle of a longer frame stays dimmed as not seen, what is shown is exact. V0 steps over the LEDs, the footer gives R, G, B, W and hex.

**UART / RS-232 / RS-485: text.** The stream as running text: a line ends after LF and after CR (CR LF counts once), control characters are marks (`CR`, `LF`, `TAB`, `BEL`, `NUL`, `ESC` ... or the hex value), a byte with a parity or framing error is a red cell, `~` is a gap. The newest lines are at the bottom; V0 holds and walks over the characters.

### The stream over many records

Records of a live capture are **not gapless** (dead time, read-out, display). The stream never completes a message from a neighbour by guessing: records are joined only where the first events of the new record equal the last events of the stream **and** the time stamps agree (tolerance JOIN Strict 0.2 / Normal 0.5 / Loose 2 ms + 1 % of the record);
otherwise a **gap marker** with the length is inserted. A message the record cut (I2C without STOP, CAN without end of frame) is flagged open and completed by a later record that repeats it, or stays marked as cut. Duplicates (bit-identical records) are dropped. A stream of very short repeating messages can be joined wrongly: use JOIN = Strict.
The DMX universe fills up from records that overlap the part that is known (the frame length is learned or set with DMX SLOTS = 512 / 256 / 128 / 64 / 32).

### Search, stop and mark

One condition on the Bus page: **FIND** = Off / I2C address / Data byte / CAN ID / Error / Text (up to 8 characters, case sensitive, bytes of one message in a row), **FIND VALUE** (V0 steps the value by one, a click by 16; for the text a click appends a character, V0 changes the last one).

* Matching events are **marked** (coloured frame around the chip / cell, a bar over the Timeline event, a bar at the CAN row); the header counts `find ...: N hits`.
* **FIND NEXT / FIND PREVIOUS**: the next hit in the stream (the live view holds on it), else in the shown stored record, else the next stored record with a hit (the first press starts the history search, press again when its notice says it is done).
* **STOP AT HIT**: a new hit stops the acquisition (a software trigger on the event list), the view holds on it, notice `bus hit: ...`, a Geiger tick and the hit tone, the record is pinned.
* The same condition is the search type **Bus data** of the history ([chapter 13](13-history-search.md)).
* Not done: ranges and masks, combined conditions, hex entry of text, search in the DMX universe.

### The golden bus

The event list of a good run is the **reference**; the live stream is compared with it and deviations are marked.

1. **GOLDEN BUS** saves the longest gap-free run of complete messages of the stream (at most 768 events; DMX not supported) to `/own/ui/busgold.bin` (flash, written only when you save).
2. **GOLDEN CHECK** compares every new complete message: `different` (value, kind or error flag), `extra`, `missing`, and with **GOLDEN TIMING** 10 / 25 / 50 % (Off = not checked) `timing` of an event inside its message or the distance to the previous message.
3. Marks: red frame / bar for different, extra, missing; violet for timing; amber for a search hit. The header shows `golden: N deviations`; **GOLDEN DEV** shows the counters (press clears them); the Suggested section of the knob menu shows `N deviations from the golden bus`; a card `GOLDEN BUS` names the last deviation; each new deviation plays the **deviation tone** ([chapter 16](16-sound.md)).
4. **GOLDEN CLEAR** removes the reference.

Limit: the reference is **one gap-free run**; the live bus is compared where it is gap-free. Open: several runs in one reference, one reference per bus type, tolerance per field, DMX and WS2812 frame compare.

### LIN, Modbus RTU and CAN FD

DETECT and the passive hint name them on the card: `LIN 19200 Bd ID 0x23`, `Modbus 9600 Bd 8E1: addr 1 fn 3` (`Modbus (RS-485)` on a CH1 / CH2 pair), `CAN FD 500k/2M ID 0x123`. A wrong checksum or CRC is **marked, not hidden**: the card says `CHK BAD` / `CRC BAD`, the view shows a red chip and counts it under errors. The card is only green for a verified checksum / CRC (or a LIN header with a valid ID parity); plain UART text stays UART and a classic CAN frame stays CAN. Limits: a whole CAN FD frame must fit in the record and the data phase needs at least 3 samples per bit (500 kbit/s / 2 Mbit/s: 100 ns per sample or faster); the CAN FD CRC is checked against the standard as understood here and was **not verified with a real CAN FD capture**. Test signals for the host simulation: `otd_host -1 lin -2 same` (also `modbus`, `canfd`); both channels carry the same signal at the same rate.

## Settings of the Bus page (32 entries)

VIEW, NOW, RADIX (Hex / Decimal / ASCII / Binary), GROUP (1, 2, 4, 8 bytes), CURVE (Real / Rebuilt = the ideal curve from the events as a bright line / **Both**, default), FILTER (all / errors only), ID FILTER (one CAN ID / I2C address), HIGHLIGHT (none / address-ID / data / errors), HOLD, ZOOM, SPI LINE, SPI ORDER, WS ORDER, SURE AFTER (0.5 / 1 / 1.5 / 3 / 5 s), FORGET, COST (decode us, draw ms), LAYOUT (**Timeline** default / Table / the view of the bus), DMX SLOTS,
JOIN, STREAM (events, gaps), FIND, FIND VALUE, FIND NEXT, FIND PREVIOUS, STOP AT HIT, GOLDEN BUS, GOLDEN CHECK, GOLDEN TIMING, GOLDEN DEV, GOLDEN CLEAR, GRID (DMX grid size / WS2812 strip or matrix), GRID OPT (DMX numbers / WS2812 zigzag and start corner). WS ORDER offers the six orders with 3 or 4 bytes per LED. Keys saved in the settings: see [reference](reference.md).

## Tips

* **Rebuilt curve:** CURVE = Rebuilt draws the signal from the decoded events alone; where it disagrees with the Real curve (outside +-3 samples around edges) the decoder and the signal differ. Tests show 0.00 % difference for UART, CAN, 1-Wire and DMX, 0.03 to 0.39 % for I2C, 1.1 % for WS2812.
* On a slow bus with long pauses 3 good records are enough: the rule is 3 records in 3 x SURE AFTER + 1 s.
* If the view never opens: check the time base (at least 8 samples per bit), the AUTO HINT card, and that the bus was not closed before (FORGET).

## Limits

* One data line next to the clock for SPI (two analog channels); the chip select is inferred.
* Not decoded: Modbus ASCII / TCP, LIN wake-up and sleep frames, register values of Modbus (data bytes are shown raw), CAN FD error frames. LIN and Modbus were not tested on real transceivers.
* WS2812 at 800 kHz cannot be resolved with the ESP32 simulator (a bit is three samples wide at 2.4 MS/s and the DAC smears it); the 400 kHz variant (WS2811) is recognised. The host simulation (`ws2812`) and synthetic records resolve it. A record holds the LEDs at the start and at the end of a frame only.
* A DMX universe of 512 slots lasts 22 ms, a record 4 ms: most records hold no break and the recognition calls them a 250 kBd 8N2 stream or finds nothing. The open DMX view tolerates that, but now and then it closes (`signal changed`) and opens again after a few seconds; the universe starts again then.
* The CAN node table counts frames seen in single records (not gapless): periods only inside one record, counters are lower bounds, no bus load ([chapter 20](20-limits.md)).
* The ring keeps four raw records; items of older records keep a **coarse min / max envelope** (no events, no cells) instead of the curve.
* Not tested on the scope, and decoded **only with signals from the ESP32 simulator and synthetic generators**, never with a real bus on the scope.
* Memory: about 270 KB of RAM for models, stream and ring.

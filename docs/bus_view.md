# Bus view

When the automatic recognition is sure about a bus, the scope stays on it and shows the bus in the most informative form: the data stream is in focus and the curve is **aligned bit by bit in time with the decoded events**. The curve can be the real record, the curve **rebuilt from the decoded events**, or both on top of each other. V0 steps through the events and zooms from the whole decoded span down to the single bits of one event.

Decoders: **UART** (also RS-485 and RS-232), **I2C**, **SPI**, **CAN** (11 / 29 bit, CRC, stuff bits), **CAN FD** (bit rate switch, 0 .. 64 bytes, CRC 17 / 21, stuff count), **LIN** (break, sync, protected ID with parity, classic / enhanced checksum), **Modbus RTU** (over UART or RS-485), **1-Wire**, **DMX512** (a universe of up to 512 slots), **WS2812**. User view: [manual chapter 9](manual/09-bus-view.md).

![I2C, timeline layout](img/bus_timeline_i2c.png)
![UART at bit level](img/bus_timeline_bits.png)

## Files (all in `target/otd/`)

| file | content |
|---|---|
| `busview.h` | event / bit / model structures, API of the decoders, of the stream and of the runtime part |
| `busdec.c` | decoders: record + recognition card -> events with bit cells; curve reconstruction. No UI, no libc, host testable |
| `busstream.c` | the data stream over many records: alignment, gap markers, DMX universe. No UI, no libc, host testable |
| `busnode.c` | the decoded views: CAN node table, matrix and grid layouts of WS2812 and DMX, value colours, UART text layout. No UI, no libc, host testable |
| `busgold.c` | search conditions and the golden bus |
| `busview.c` | mode logic (candidate, sure, active), cursor, zoom, configuration, menu page "Bus", settings |
| `busview_ui.inc` | drawing (included by `ui.c`; every size comes from a `struct bv_geo` and the font metrics) |
| `busview_help.inc` | explanations of the page Bus |
| `busview_host.c`, `busstream_host.c`, `busnode_host.c`, `fuzz_busview.c` | host harnesses (events / stream / node table / layout helpers as JSON) and a sanitizer fuzzer |
| `tools/tests/test_otd_busview.py` | tests |
| `tools/busview_shot.py` | take a screenshot of a running `otd_host` (helper, not a test) |

## 1. Modes

```
OFF --(analysis: decoded bus, conf >= 80, not closed by the user before)--> CAND
CAND --(>= 3 decoded records of the same bus over >= SURE AFTER, default 1.5 s)--> SURE
SURE --(VIEW = Auto)--> ACTIVE          SURE --(VIEW = Offer)--> OFFER (card "BUS VIEW", click V0 opens it)
CAND / OFFER / ACTIVE --(the analysis sees another signal twice (three times when active), or the time base changes)--> OFF
ACTIVE --(hold V0, menu Bus: NOW)--> OFF and the signal is remembered
```

* The recognition is the one of `detect.c` (card: kind, source, rate, bit time, SPI mode). The passive analysis of `autodet.c` (one record every 2 s) is the source of candidates; it also runs when AUTO HINT is off as long as VIEW is not Off. "Consistent" is decided by the bus view's own decoders on every record (at least one complete message, no error for I2C), so a bus with long pauses needs only 3 good records in 3 x SURE AFTER + 1 s.
* **V0 click** opens the knob menu with the focus on the entry ZOOM of the page Bus (click selects it, V0 turns the zoom, click leads back); the view stays next to the menu. In Offer mode a click opens the view.
* The user is never locked in: V0 hold leaves, the menu keeps working next to the view (the view shrinks to the free width when the knob menu or a second column is open), a changed signal or time base closes it by itself. A closed signal (`kind`, `src`, rate class) is remembered (8 signals, settings `bvd0..bvd7`); menu Bus > FORGET lets them open again, NOW opens the candidate at once. Switching VIEW to Off or a lost signal is no memory.
* While the view is open the traces under it are not swept (the plot area is an overlay region): the reconstructed curve is cheaper than the sweep.
* The decoded data stays on the screen while a record holds no message (header: WAITING, "last data n s ago").

## 2. Operation

With the menu closed: **turn V0** = step through the stream (the first turn holds the view, HELD, on the first item of the shown record, turn left on the newest item; further turns walk back / forward over record borders, an earlier record is shown from the ring of the last 4 raw records while it is kept; turning right past the newest item returns to LIVE), **click** = knob menu with the focus on ZOOM (hold = pin), **hold 0.6 s** = leave. With the menu open V0 works on the menu and the view stays next to it.

Menu page **Bus** (DISPLAY pressed twice, or the last section of the knob menu; 32 entries): VIEW (Off / Offer / Auto), NOW, RADIX, GROUP, CURVE, FILTER (all / errors only), ID FILTER (one CAN ID / I2C address, steps through the ones of the record), HIGHLIGHT (none / address-ID / data / errors), HOLD, ZOOM, SPI LINE, SPI ORDER, WS ORDER, SURE AFTER, FORGET, COST, LAYOUT, DMX SLOTS, JOIN, STREAM, FIND, FIND VALUE, FIND NEXT, FIND PREVIOUS, STOP AT HIT, GOLDEN BUS, GOLDEN CHECK, GOLDEN TIMING, GOLDEN DEV, GOLDEN CLEAR, GRID, GRID OPT. Every entry has a help text. WS ORDER takes the 6 byte orders with 3 or 4 bytes per LED, LAYOUT the third view of the bus, GRID the DMX grid or the WS2812 matrix size, GRID OPT the DMX numbers or the WS2812 zigzag and start corner. Settings are saved as `bvm bvr bvg bvc bvf bvh bvs bvt bvw bvl bvy bvn bvj bvz bvd0..7` (`bvz` packs the DMX grid size, the DMX numbers, the WS2812 zigzag / corner and the matrix size into one number: [reference](manual/reference.md)) and the search / golden keys in settings.cfg (30 lines of the Bus page, at most 450 bytes of the 4096 byte write buffer; the writer keeps 768 bytes in reserve before every block, and the test of the largest file stays below it: that is why the four grid settings share one key).

The remote key FN-MZERO (link command 0x72) acts like the V0 click. The page Bus has 32 entries (MAXENT of `menu.c` is 32: the page is full; a further entry would need a larger MAXENT and the pin keys `pina..pinh`, which hold page * 256 + entry, stay valid).

## 3. Displays

Three layouts (menu Bus > LAYOUT, setting `bvy`; default **Timeline**; the third one exists for CAN, CAN FD, DMX, WS2812 and UART, the other buses skip it). All draw into the plot area (`struct bv_geo`, narrower when a menu is open): header (title of the card, LIVE / HELD / WAITING, counts, errors, decode time), the layout, footer (the event under the cursor in words, zoom, hints).

### 3.1 Timeline

The whole area between header and footer is the time axis of the shown record. Per lane (CH1 / CH2, or CLK + data for I2C / SPI) the curve is drawn **dimmed in the background** (menu CURVE: Real, Rebuilt = the ideal curve from the events as a bright line, Both). The decoded events lie over it as bars **at their true time**: value text in the chosen radix as soon as the bar is wide enough, otherwise a coloured block (error red, ACK / NACK, address, CAN fields, pixel colour); adjacent bars alternate in brightness. Above the lanes an overview bar shows the whole record, the decoded span and the window; below them a time ruler.

* **Continuous zoom** (menu ZOOM, steps of 1/3 octave, 27 steps, about 24 samples at the end): zoom 0 = the decoded span of the record, every step narrows the window around the **cursor event** (the middle of the span without a cursor). When a bit cell is wider than 12 px (5 px for the cursor event) every event with bit cells grows a second row: one box per cell with its value, the cell boundaries run through the lane, the **sampling instants** sit as orange dots on the real curve, and at 16 px the kind of the cell (S start, D data, P parity, T stop, A ack, x stuff bit, I id, C control, R crc ...) is written below.
* **Cursor correlation:** V0 turn steps through the events (visible ones under FILTER / ID FILTER); the footer says it in words and gives the time; the cursor event is a band through all lanes, so the band and the bit boundaries show which samples belong to which bit.
* **Bubbles:** an event too narrow for its text that is an error, a NACK, a start / repeated start / stop or a CAN error frame gets a label with a dotted leader (`!` + text, red for errors, blue for the rest), at most 8. The place comes from the same placement as the overlay (`overlay_place_xlabels()`: 8 x 8 pixel blocks, nearest free place above the anchor, then below, then to the upper right); the event bars and the extent of the dimmed curve stay free.
* **Old items:** for the last 48 records that gave stream items a coarse min / max envelope (128 columns per lane) is kept. When V0 selects an item whose raw record left the ring of 4, the view shows that envelope instead: a coarse band per lane over the whole record, the item as a marker; no events and no bit cells.
* The header does not show the stream (it would redraw the view for every record); the Table layout does.

### 3.2 Table

The renderers per bus read the **display model of the stream** (section 7), not the single record: a scrollable history with gap markers (`~ not seen 3.9 ms`, `~~ gap` cells in the UART grid, `|` in the text line), time of every message since the oldest item of the stream, newest at the bottom (or the part around the cursor when held).

* **UART**: byte cells in the chosen radix (Hex / Decimal / ASCII / Binary), grouped by 1 / 2 / 4 / 8, the ASCII character (or `P` / `F` for parity / framing error, cell red) under each, and the stream as a text line. The biggest font in which every byte fits is used.
* **I2C**: one row per transaction with the time of the start: chips `S`, address, `R` / `W`, `A` (green) / `N` (red), data bytes with their ACK, `Sr`, `P`.
* **SPI**: one row per burst (clock gap), byte chips. Two analog channels hold the clock and one data line: the line is labelled MOSI or MISO (menu), the other line is not captured and the header says so. The chip select is only inferred from the clock gaps.
* **CAN**: frame table `time / ID / type / DLC / data / CRC / ACK`, the field of the cursor is outlined; stuff bits show in the strip at bit level.
* **1-Wire**: `RESET` + presence time, `ROM` command with its name (READ ROM, MATCH ROM ...), bytes.
* **DMX**: one bar per slot of the **universe** (up to 512), slots not seen yet are a thin line; header: slots seen, frame length, runs placed, break and MAB; V0 steps through the known slots.
* **WS2812**: colour chips (RGB from GRB) of the newest frame with the pixel count; the chip of the cursor is outlined and its R / G / B values shown.
* **Curve strip**: the same drawing as the Timeline in a strip of about a third of the height; same zoom.

### 3.3 The view of the bus (LAYOUT = Nodes / Grid / Matrix / Text, `bvy=2`)

The third layout turns what was decoded into what helps in practice. It takes the whole area (no curve strip), reads the stream (the stored record of the history browser for DMX, WS2812 and UART; a stored CAN record has no node table and shows the Table). The helpers live in `busnode.c`; the renderers in `busview_ui.inc` only ask them where things go.

* **CAN / CAN FD: node table.** One row per identifier (standard and extended apart), sorted: ID, type (STD, EXT, RTR, FD STD, FD EXT), **frames**, **period**, **data**. A frame is counted when it is complete (identifier, control field, end of frame, no stuff or format error, not cut by a record end) and its CRC is right; a frame with a bad CRC counts under `!n` of its row and does not touch the data. Per byte: dim = **stable** (same in every frame seen), boxed blue = **varies** (differed from the frame before at least once), amber = **changed in the newest frame**; a row with one frame only shows neutral bytes. **Honest by design:** the records are not gapless, so every counter is *what was seen* (a `+` marks an identifier counted over a gap: at least), the header says how many gaps (time between records that was not seen) passed and how many fragments were cut or damaged; the **period** is the shortest interval between two frames of the identifier **inside one stretch** (no gap marker in between: one record, or records that overlap), `-` where it cannot be measured, `~` when the intervals differ by more than a quarter (irregular), the footer of the selected row gives the range and the number of intervals. No bus load, no completeness. V0 turn steps through the rows (`ncur` = the identifier; past the last row the selection ends), ID FILTER and FILTER (errors only) work on the rows, LAYOUT switches back to the frame list. Up to 48 identifiers (`BN_MAX`; further ones are counted and named in the header), 64 data bytes.
* **DMX: grid.** The universe as a raster of cells, slot 1 first (the start code is in the header): **32 x 16** (default), **16 x 16** (256 slots per page, the page follows the cursor), **16 x 32**, **8 x 64** (menu GRID); the cell colour is the value (dark blue 0, blue, cyan, green, yellow, white 255; the legend shows the ramp), the value in the cell as hex (decimal with RADIX = Decimal, if three digits fit) with GRID OPT = Numbers; **slots not seen are dimmed**; the row labels give the first slot of every row; V0 turn moves the cursor over the seen slots and the footer names slot, value, percent and hex. A record without a break that the recognition calls "UART 250 kBd 8N2" does not close the open DMX view.
* **WS2812 / SK6812: LED strip or matrix with the real colours.** One cell per LED in its colour (the white channel of a 4 byte LED is added to red, green and blue); a LED that is on but black is a dark cell with an outline, one that was not seen is dimmed. **Layout** (menu GRID): strip (as big as all LEDs fit, left to right, wrapped) or a matrix of 4 x 4, 8 x 4, 8 x 8, 16 x 8, 16 x 16, 32 x 8, 8 x 32, 32 x 16, 16 x 32 (columns x rows); GRID OPT: **rows or zigzag** and the **start corner** (top left, top right, bottom left, bottom right). **Colour order** (menu WS ORDER, `bvw`): GRB, RGB, BRG, GBR, RBG, BGR with 3 bytes, or the same with 4 bytes (white last: RGBW LEDs). The **number of LEDs comes from the frame length**: a frame with a reset in front and behind inside one record gives it; a matrix size sets it. The frame is built over many records (see below). V0 turn steps over the LEDs; the footer gives R, G, B, W and the hex value.
* **UART / RS-232 / RS-485: text.** The stream as running text: line break after LF and after CR (CR LF is one break); control characters are small marks (`CR`, `LF`, `TAB`, `BEL`, `NUL`, `ESC`, ... or the hex value above 126), a byte with a parity or framing error is a red cell, `~` is a gap (time between records that was not seen); the biggest font in which the whole stream fits, the newest lines at the bottom (the part around the cursor when held); the search marks show here too.

**The WS2812 frame over many records** (`busstream.c` ws_merge, `busdec.c` dec_ws): a pause longer than two bit times ends a segment. A segment behind a pause (or at the record start inside a long low) is the **head** of a frame and numbers its LEDs from 0; the segment in front of the first pause is the **tail**: its LEDs are grouped backwards from the pause and numbered backwards from the frame length (needs the length: learned or from the matrix size); a run without any pause is not placed (its first bit is not known). A frame is complete (length learned) when a pause stands in front and behind and the bits divide by 24 (32). Consequence: a record sees about `record time / 30 us` LEDs at the start and at the end of a frame (13 + 13 at 100 ns per sample, 27 + 27 at 200 ns); **the middle of a longer frame is shown as not seen**, and what is shown is exact (animated content may mix two frames, like the DMX universe).

While a stored record of the history browser is shown the Table shows that record only (no stream) and the stream is not fed.

![Table layout: UART stream with gap markers](img/bus_table_uart_stream.png)
![Table layout: DMX universe](img/bus_table_dmx.png)

## 4. Event format

`struct bv_ev { int s, e; unsigned v; u16 msg, idx, b0; u8 kind, flags, lane, nb; }`: sample numbers of the shown record, `v` the value, `msg` the message (I2C transaction START..STOP, CAN frame, SPI burst, 1-Wire reset sequence, DMX frame, WS2812 frame), `idx` the number in the message (byte, slot, pixel), `b0` / `nb` the cells in `bv_model.bit`. `struct bv_bit { int s, e, c0; u8 v, kind, idx, fl; }`: cell `s..e`, sampling instant `c0` (I2C: SCL rising edge), value, kind (start, data, parity, stop, ACK, stuff bit, SOF, ID, control, CRC, delimiter, EOF, address, R/W, presence, reset). Flags: error, parity, framing, NACK, read, extended, remote, partial.

| bus | events (kind) | cells |
|---|---|---|
| UART | `BYTE` v = byte, flags PAR / FRM | start, D0..Dn, parity, stop (per format) |
| I2C | `START`, `RSTART`, `ADDR` (7 bit, R/W, NACK), `DATA` (NACK), `STOP` | 8 + ACK per byte, SDA value at the SCL rising edge |
| SPI | `SPI` byte, msg = burst (gap > 1.6 clock periods) | 8 bits at the sampling edge of the mode |
| CAN | per frame `ID` (11 / 29 bit, EXT, RTR) `CTRL` (DLC) `DATA` x n `CRC` (+ delimiter, bad CRC = error) `ACK` (+ delimiter, NACK flag) `EOF`; `ERR` for a stuff error / cut frame | every raw bit incl. **stuff bits** |
| 1-Wire | `RESET` (v = presence in us, NACK = none), `ROM` (first byte after a reset), `BYTE` | one cell per slot |
| DMX | `BREAK` (v = us), `SLOT` idx 0 = start code, 1.. = slots | first 40 slots of a record |
| LIN | per frame `LIN_BREAK` (v = bit times), `LIN_SYNC` (0x55), `LIN_PID` (v = protected ID, id = v & 63, FL_ERR = parity wrong), `LIN_DATA` x n, `LIN_CHK` (FL_ERR = checksum wrong, FL_READ = enhanced) | break (low cell + delimiter), 10 cells per byte |
| Modbus RTU | per frame `MB_ADDR`, `MB_FUNC` (bit 7 = exception), `MB_DATA` x n, `MB_CRC` (v = low byte + 256 x high byte, FL_ERR = CRC16 wrong; FL_PART instead when the record cuts the frame) | 11 cells per character (format of the card), CRC = 22 cells |
| CAN FD | the CAN events: `CAN_ID`, `CAN_CTRL` (v = data bytes + `CTRL_FD` 0x100 + `CTRL_BRS` 0x200 + `CTRL_ESI` 0x400), `CAN_DATA` x 0..64, `CAN_CRC` (stuff count + CRC 17 / 21 + fixed stuff bits + delimiter; FL_ERR = CRC or stuff count wrong), `CAN_ACK`, `CAN_EOF` | every raw bit incl. dynamic **and** fixed stuff bits (kind STUFF), data phase cells at the data bit time |
| WS2812 | `PIX` v = 0xRRGGBB (wire order GRB or RGB), idx = pixel | 24 bit cells |

The decoders take only kind, source, rate / bit time, SPI mode and the UART format text from the card; everything else is derived from the samples: Schmitt trigger on the 2..98 % levels with linear interpolation of the crossing (1/16 sample), idle level = the level that lasts longer (both tried for UART / CAN: RS-232 and inverted lines), UART format = the best of the 7 formats (the card's format is a tie breaker), a record that starts inside a back-to-back character stream is synchronised on the edges of the first character time, I2C SDA / SCL and SPI clock / data lines by trying both assignments, CAN with hard resync at every edge, destuffing and CRC-15 check, a differential pair (CH1 - CH2) when the card says so. Up to 400 events and 1600 cells per record (flag "list full" in the header).

## 5. Reconstruction against the record

`bvd_recon()` draws the ideal curve from the events alone. The samples where the thresholded record and the ideal curve differ (not counting +-3 samples around every edge) are:

| signal | samples that differ |
|---|---|
| UART 115200 8N1 / 9600 8E1 | 0.00 % |
| CAN 500k, 125k extended / remote / bad CRC / no ACK | 0.00 % |
| I2C 100 kHz | 0.03 % (SCL) / 0.39 % (SDA) |
| SPI mode 0 / 3, 1 MHz | 0.00 % (clock) / 3.2 % (data line between bursts) |
| 1-Wire, DMX 60 slots | 0.00 % |
| WS2812 4 pixels | 1.1 % |

The SPI data line has no defined value between bursts: the rebuilt curve holds the last bit. Where the rebuilt and the real curve disagree, the decoder and the signal differ.

## 6. Search, stop and mark

One **search condition** (page Bus, entries FIND / FIND VALUE; settings `bvq`, `bvv`, `bva`, `bvb`, `bve`) is tested against the decoded events (`busgold.c`):

| FIND | matches |
|---|---|
| I2C address | an `ADDR` event with that 7 bit address (read or write, ACK or NACK) |
| Data byte | a data byte of any bus (UART byte, I2C data, SPI byte, CAN data byte, 1-Wire byte or ROM command) with that value |
| CAN ID | a CAN ID event with that identifier (standard or extended) |
| Error | any event with an error flag (parity, framing, bad CRC, NACK, missing ACK) or a CAN error frame |
| Text | up to 8 characters, case sensitive: data bytes of one message in a row (non-data events such as the I2C address do not break it) |

V0 steps the value by one, a click by 16; for the text a click appends a character and V0 changes the last one (the link command sets any value, 0x6e op 15). The same condition serves three places:

* **The shown record, the stream and the display model:** matching events are **marked** (a coloured frame round the chip / cell, a bar over the Timeline event, a bar at the row of a CAN frame); the header counts `find ...: N hits`; the footer names the mark (`[FOUND]`). A text marks all its bytes and counts as one hit.
* **History browser:** the search page of the History has the type `Bus data` (link 0x75 op 4 type 7): every stored record of the ring is decoded with the card of the view (only records of the time base the card was found at) and its events are tested; hits are marked in the browser like the other search types. It is also usable as the live software trigger of the History (type `bus`).
* **FIND NEXT / FIND PREVIOUS:** the next hit in the stream (live view: the view holds on it), else in the shown stored record, else the next stored record with a hit (the first press starts the history search, press again when its notice says it is done).
* **STOP AT HIT:** a new hit in the stream stops the acquisition (software trigger on the event list): the view holds on the item, notice `bus hit: ...`, a Geiger tick and the hit tone (BUS SOUND), the newest record is pinned when the History pins hits. RUN watches again.

Changing the condition clears the marks of the old one and the history search result.

## 7. The stream over many records (`busstream.c`)

The records of a live capture are **not gapless** (dead time, read-out, display): between two records lies blind time. The stream therefore never completes a message from a neighbour by guessing; what was not seen is marked.

`struct bs_stream`: up to 1536 items, **t = absolute time on the stream clock** (the wall clock of the device at the end of the record minus the record length, corrected by an offset that is re-learned at every join). Every decoded live record is fed (not in the history view, not for DMX events), also before the view is active, so a history exists when it opens.

* **Duplicate:** a record whose raw samples are bit for bit the previous one is dropped.
* **Join (tail / head match):** the first k events of the new record (>= 3 unless fewer exist) equal the last k events of the stream (kind, value, error flags) **and** the time stamp agrees: the position the overlap implies differs by less than the `JOIN` tolerance (Strict 0.2 / Normal 0.5 / Loose 2 ms + 1 % of the record) from the position the difference of the wall time stamps says. Of several candidates the one with the smallest time error wins. Overlaps are tried only when the records are not further apart than their length.
* **No overlap:** the events are appended behind a **gap marker** with the distance from the end of the last item (0 = unknown).
* **Open tail:** the last message of a record may be cut by the record end (I2C without STOP, CAN without EOF; not UART): its items are flagged `open`. A later record that repeats and completes them replaces them; otherwise they stay and are flagged as cut.
* A repeating message (the same line every 40 ms) cannot fake an overlap because the time check fails; a message that repeats with a period shorter than the tolerance can (use JOIN = Strict).
* The DMX decoder reads a break that follows a frame directly, learns the frame length, and decodes slots before the first break (floating events) and runs without a break.

The **display model** turns the newest items that fit (or the part around the cursor) into an ordinary event model with gap markers, so the Table renderers read the stream through the same interface as a single record.

**DMX universe.** Slots are not stream items but a universe of 513 values: (a) slots after a break are numbered from it, (b) slots in front of the first break are numbered backwards from the frame end (the frame length is learned from a frame that is complete in a record, or set with DMX SLOTS = 512 / 256 / 128 / 64 / 32), (c) a run of >= 8 slots without any break is placed by content: it must agree (>= 85 %) with >= 12 known slots at exactly one offset, otherwise it is not placed. A 512 slot frame fills up by records that overlap the part that is known.

## 8. Golden bus

The event list of a good run is kept as the **reference**; the live stream is compared with it and the deviations are marked.

* **GOLDEN BUS** saves the longest gap-free run of complete messages of the stream (at most 768 events; a message the record cut, an I2C message without STOP, a CAN frame without end of frame and the last message while idle has not followed are not complete). It stores kind, value, error flags, the start time in us since the first event and the message number in `/own/ui/busgold.bin`, written only when it is saved; a damaged file is ignored. The check is switched on by saving. DMX has no event list and is not supported. Link: 0x6e op 14.
* **GOLDEN CHECK** compares every new complete message of the stream. The reference is cyclic: after a gap or at the start the message is paired with the most similar reference message, afterwards with the next one. If it does not fit (less than half of its events equal) the three next reference messages are tried (those in between are **missing**), then the next live message (this one is **extra**), otherwise the two are paired and their events differ. Inside a pair:
  * different: a different value, kind or error flag (the 1-Wire presence length is ignored: it jitters),
  * extra: an event after the end of the reference message, or a whole message that the reference has not,
  * missing: events missing, marked on the last event of the message; skipped reference messages count with their events,
  * timing (GOLDEN TIMING 10 / 25 / 50 %, Off = not checked): an event that starts later or earlier inside its message than the reference by more than that share of its offset plus 3 samples, or a message whose distance to the one before (inside one run, no gap) differs by more than that share plus 3 samples.
* **Marks:** red frame / bar for different, extra and missing, violet for timing, amber for a search hit; the footer names the cause (`[GOLDEN: other value]`). The header shows `golden: N deviations`.
* **Counters** (GOLDEN DEV; a press clears them and compares the stream again): messages compared, without deviation, with deviation, events different / extra / missing, timing. The knob menu section **Suggested** shows `N deviations from the golden bus` (and `N hits of ...` for the search) as long as they are not zero; a card `GOLDEN BUS` names the count and the last deviation; every new deviation sounds the deviation tone (BUS SOUND). GOLDEN CLEAR removes the reference.

## 9. Cost

The view draws only on change (a frame stays within 30 ms).

* **Decode of one record**, host: 20 .. 60 us (UART 28 with a short text, 84 for a record full of back-to-back text, CAN 33, I2C 17, SPI 14, 1-Wire 10, DMX 31, WS2812 8). On the ARM the instruction counts are UART 198 k (short) / 489 k (full of text), CAN 198 k, I2C 191 k, DMX run without a break 336 k; at 200 MHz that is an estimated 1.3 .. 4.9 ms. Live records are decoded at most every 80 ms, so decoding costs at most 6 % of the main loop.
* **Stream alignment** of one record: 10 .. 16 us on the host.
* **Redraw** of the Timeline / Table: 1.1 .. 1.4 ms on the host; on the ARM an estimated 10 .. 25 ms, the largest single cost of the view. It is drawn only when the event list (positions quantised to 4 samples), cursor, zoom, configuration or state changed, or an overlay region over the view went away. In the Timeline layout a longer stream is no change of the picture; in the Table layout every record that adds events is (at most 10 per second). A stable record gives no redraw.
* **Where to read it:** menu Bus > COST (decode us, redraw ms), menu Bus > STREAM (events, gaps), and the link command **0x6e op 10**: state u8, decode us u32, worst decode u32, last redraw u32, worst redraw u32, stream items u16, gaps u16, records u32, joins u32, hint band x y w h u16, alignment us u32 (then bubbles placed and the envelope slot).
* **Memory** (bss): three models of 38 KB (shown, being decoded, display model of the stream), the stream 63 KB (1536 items), the ring of 4 raw records 33 KB, 8 KB reconstruction, 12 KB wave edges, 6 KB CAN scratch: about 270 KB.

## 10. Interface for other modules

* `int busview_active(void)`: the view is shown (state ACTIVE and a decoded bus). The tour and the guide use it: no tour and no tips over the view.
* `int busview_hint_area(struct bv_geo *g)`: returns 1 and the rectangle of the band that the view keeps free for one line of hints (the right half of the upper header line); 0 when no view is shown. The band moves when a menu narrows the view.
* `bvu.state` (OFF / CAND / OFFER / ACTIVE), `bvc.layout` and `busview_stats()` for telemetry.

## 11. LIN, Modbus RTU, CAN FD

Recognition in `detect.c` (kinds `DK_LIN`, `DK_MODBUS`, `DK_CANFD`; `det_card.rate2` = data rate of CAN FD), decoders in `busdec.c`, events in `busview.h` (`EK_LIN_*`, `EK_MB_*`; CAN FD uses the CAN events), displays in `busview_ui.inc`, signal sources `lin`, `modbus`, `canfd` in `hw_sim.c`, tests `tools/tests/test_otd_bus2.py` (generators `tools/tests/bus2_synth.py`).

| bus | what the card says | evidence |
|---|---|---|
| LIN | `LIN 19200 Bd ID 0x23 +1` (baud from the sync field, snapped to 1200 .. 20000 incl. 10417), first ID, `enhanced ok` / `classic ok` / `CHK BAD` / `header only` | break >= 10 bit times, delimiter, **five edges of the sync byte 0x55 on a 2 T grid** (T is measured there), PID with valid parity bits, response bytes, checksum classic (data) or enhanced (PID + data). Checksum ok: conf 90 .. 99; headers only (>= 2): 82, one header: 70; a header with a wrong ID parity gives no card |
| Modbus RTU | `Modbus 9600 Bd 8E1: addr 1 fn 3` (`Modbus (RS-485) ...` for a pair), first frame as hex in line 1, `n CRC ok, m CRC BAD` in line 2 | the characters of the UART decode, frames = groups closer than 2 character times; address 0..247, known function (or exception 0x80 + f), CRC16 (0xA001, low byte first). >= 1 frame with CRC ok: conf 91 .. 99 (-15 % per bad share); only wrong CRCs: **>= 2 frames whose length fits the function** (request or response rule): conf 70, line 2 says `CRC BAD`; a single wrong frame gives no card. A frame the record may cut (first group right at the start, last right at the end) is not counted as bad |
| CAN FD | `CAN FD 500k/2M ID 0x123`, line 2 `CRC ok at 500k/2M (n of m frames)` / `CRC BAD ...` / `FD frame cut` | FDF = 1, r0 = 0, **bit rate switch at the sample point of BRS (80 %) and back at the CRC delimiter**, nominal rates of the CAN list, data rate = nominal / k (k = 1..20, the last one that worked is tried first), data 0..64 bytes, dynamic stuffing SOF .. data, **stuff count (Gray code + parity)**, CRC 17 (<= 16 bytes) / 21 bit with fixed stuff bits, ACK, EOF. CRC and stuff count ok: conf 90 .. 99; structure ok but CRC / stuff count wrong: 75 (marked `CRC BAD`); a frame cut by the record only: no card |

* **Ranking:** a LIN / Modbus / CAN FD result with conf >= 60 derates the UART (and CAN FD also the CAN) card of the same line to 40 %, so the specific card is on top; plain text stays UART, classic CAN stays CAN (no FDF bit, no CAN FD card; mixed buses decode classic frames as before).
* **Bus view:** LIN and Modbus are shown in the Table layout as one row per frame (chips `BREAK SYNC ID 0x23 .. CHK ok`, `addr 1 fn 3 READ HOLDING .. CRC ok`); a wrong checksum / CRC / ID parity is a red chip and counts as an error. The Timeline shows the same events over the curve with the cells (UART cells of the characters). CAN FD uses the CAN frame table (type column `FD STD` / `FD EXT`, DLC column = data bytes); the footer says `CAN FD, 12 data bytes, bit rate switch`. FIND CAN ID also finds LIN IDs, FIND I2C address also Modbus addresses, ID FILTER works on LIN ID / Modbus address.
* **Simulation:** `otd_host -1 lin -2 same` (also `modbus`, `canfd`; CH2 `same` = the same signal at the same rate). `lin` 19200 Bd: IDs 0x23 (4 bytes, enhanced), 0x10 (header only), 0x30; `modbus` 9600 8E1: read 2 holding registers of address 1 and its response; `canfd` 500 kbit/s / 2 Mbit/s (4th parameter = ratio), ID 0x123, 12 bytes.
* **Not verified:** the CAN FD CRC (polynomials 0x3685B / 0x302899, start value 1 at the top bit, stuff bits included, stuff count not in the CRC) follows ISO 11898-1:2015 and was **tested only against the own generator** (no real CAN FD capture, no reference tool); the transmitter sample point is assumed to be 80 % (+-0.4 data bit at the switch, then hard resync on every falling edge); a data phase needs >= 3 samples per bit and a whole frame must fit the record (162 us at 40 ns: a 12 byte frame at 500k / 2M just fits). LIN and Modbus were not measured on real transceivers (levels, 12 V LIN bus): the card uses the level the scope sees.
* **Not done:** Modbus ASCII / TCP, LIN diagnostic frame contents, LIN wake-up and sleep frames, decoding of Modbus register values (data bytes are shown raw), CAN FD error frames, search of CAN FD by data.

## 12. Simulation sources for the decoded views

`hw_sim.c` has a source for every bus type, so each one can be shown decoded on the host (`otd_host -t <time base> -1 <source> -2 <source>`; both channels carry the same clock, or the clock / data pair of the bus; `tools/hero_shots.py` writes `docs/hero/bus_*.png` from them):

| source | signal | time base |
|---|---|---|
| `uarttext` | a text log with CR LF, TAB and BEL, 9600 Bd 8N1 (first parameter = baud) | 19 (20 us) |
| `modbus`, `lin`, `i2c` + `i2cclk`, `canfd` | as in section 11 and the manual | 18, 17, 14, 12 |
| `cannodes` | CAN bus with seven identifiers: 0x0C0 and 0x1A0 every 400 bit times (changing counters), 0x3E8 and 0x2B0 every 1600, 0x5D0, 0x6F0 and 0x7E0 slower, some bytes constant (first parameter = bit rate, default 500 kbit/s) | 14 (400 ns) |
| `canfdnodes` | the same identifiers as CAN FD frames, 1 Mbit/s nominal, 4th parameter = data phase factor (default 2) | 12 (100 ns) |
| `spiclk` + `spi` | SPI mode 0, 1 MHz, one transaction `03 00 10 00 DE AD BE EF` per 170 us (CH1 clock, CH2 data) | 13 (200 ns) |
| `onewire` | temperature sensor: reset, skip ROM, convert, reset, skip ROM, read scratchpad (25.0625 C) | 16 (2 us) |
| `dmx` | DMX512, 512 slots: ramp, sine, blocks, scattered values; set DMX SLOTS = 512 | 15 (1 us) |
| `ws2812:<LEDs>:<amp>:<offset>:<columns>` | WS2812 GRB, 800 kHz; columns 0 = rainbow strip, else a zigzag-wired matrix with coloured corners (top left white, top right blue, bottom left green, bottom right yellow) | 13 (200 ns) |

The screenshots take 10 to 25 s each of simulation time (the DMX universe and the WS2812 frame fill up from many records).

## Tips

* If the view never opens: check the time base (at least 8 samples per bit), the AUTO HINT card, and that the bus was not closed before (FORGET).
* A stream of very short repeating messages can be joined wrongly: use JOIN = Strict.
* CURVE = Both shows at once whether the decoder and the signal agree.

## Limits

* Stream over records: records are joined only where the time stamps agree; the alignment assumes a jitter below 0.5 ms (+1 % of the record) between two records. The ring keeps 4 raw records; items of older records keep a coarse envelope (no events, no cells).
* A 512 slot DMX universe (22 ms) in records of 4 ms: most records hold no break, so the recognition card is a 250 kBd 8N2 UART or partial DMX or nothing. `busview_card` keeps an open DMX view for the first two and for a partial DMX card, but a record window without a card still counts as a miss: the view closes after three of them and opens again (the universe starts again).
* The DMX universe needs non-periodic data to place a run without a break; slots in the middle of a 512 slot frame are only reached through records that overlap known slots.
* WS2812: a record that starts in the middle of a frame has no first pixel to number from: only the heads and tails of a frame are placed (see 3.3), the middle of a long frame stays unseen; 800 kHz needs 250 ns per sample or faster (200 ns in the simulation).
* The CAN node table is built from single records of 4064 samples (about 1.6 ms at 500 kbit/s and 400 ns): see [manual chapter 20](manual/20-limits.md) for what that means for periods, counts and completeness.
* SPI: one data line next to the clock (two channels); the chip select is inferred. LIN, Modbus RTU and CAN FD: see section 11 (what is not done is listed there).
* The view does not follow the history browser with another time base than the live one (the stored record is shown alone). The Table layout has no bubbles.
* Search: ranges, masks, combined conditions, hex entry of text and search in the DMX universe are not available. Golden bus: one gap-free run per reference (no several runs, no reference per bus type, no tolerance per field, no DMX / WS2812 frame compare); a message followed by the same idle time is taken as finished, so one more byte that comes later counts as extra on the next message; timing is checked inside the stream's record resolution.
* Look and timing on the scope, the redraw cost on the ARM and real time stamps of live records are **[open]**; decoding was tested with signals of the ESP32 bus simulator and synthetic generators.

## Tests

`python3 -m pytest -q tools/tests/test_otd_busview.py` covers decoders (UART in 6 formats incl. inverted, CAN standard / extended / remote / bad CRC, I2C incl. NACK, SPI modes 0..3, 1-Wire, DMX, WS2812), the reconstruction deviation, the stream against long synthetic signals (text joined once and in order, gap lengths, duplicates, cut I2C transactions, a whole 512 slot DMX frame), and the logic on the host build (modes, V0 steps, zoom, memory of closed signals, menu entries, quiet screen for a stable record, Timeline and Table pixels, cost report). `tools/tests/test_otd_ui_details.py` covers search, stop at hit, history search and the golden bus. `make -C target/otd host-asan` builds a sanitizer fuzzer of decoders, stream, node table, WS2812 frame and layout helpers. The decoded views have tests of their own in the same files: node table (counts, period, stable / varying bytes, diff, gaps, bad CRC, cut frame, extended IDs), WS2812 byte orders (6 x 3 / 4 bytes), head / tail / length and the frame over many records, UART text layout, matrix mapping of all 8 zigzag / corner variants, DMX grid sizes, and the **pixels of the screenshot** (colour of the cell of every LED, of every slot, dimmed unseen cells, numbers on / off, amber changed bytes, V0 and ID FILTER on the node table).

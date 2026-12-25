# Reference

Complete lists for look-up: the settings file, the link commands and the `0x6e` ops, the key names, the files on the scope, timebases, the `otd` options and the test hooks of the PC simulation.
Checked against `target/otd/menu.c`, `link.c` and the module sources. Defaults are the defaults of the **device build**; the PC simulation starts with annotations, tips, the tour badge and suggestions **off** unless `OTD_INSIGHT=1`.

## 1. `settings.cfg`

`/own/ui/settings.cfg` on the scope (the simulation: `$OTD_TMP/settings.cfg`), text, one `key=value` per line, numbers decimal (or `0x` hex). Written at most every 5 s after a change (the first change after start at once), at quit and when the display sleeps, never when nothing changed.
Unknown keys and out-of-range values are ignored. A missing file means all defaults. The values below are what the menu writes.

### Display, system, menu

| Key | Menu entry | Default | Values / range |
|---|---|---|---|
| `sleep` | System > SLEEP | 3600 | seconds: 60, 300, 900, 3600, 0 = never (the `-s` argument of `otd` wins over the file) |
| `brightness` | Display > BRIGHTNESS - / + | 56 | 1 .. 109 (applied only if the file exists) |
| `persist` | Acquire > PERSISTENCE | 1 | 1 .. 3 layers |
| `compare` | Acquire > COMPARE | 0 | 0 Off, 1 Faint (25 %), 2 Strong (50 %): the other channel at this baseline ([chapter 10](10-curves.md)) |
| `toastch` | Measure > TOAST CH | 0 | 0 Auto (the channel with a stable signal, both when both have one), 1 CH1, 2 CH2 |
| `avg` | Acquire > AVERAGING | 40 | 1 .. 80 values (menu: 1 = off, 20 = 2 s, 40 = 4 s, 80 = 8 s) |
| `cards` | Display > CARDS | 1 | 0 / 1 |
| `hint` | Display > AUTO HINT | 1 | 0 / 1 |
| `rcards` | Display > RIGHT CARDS | 0 | 0 CH1 + CH2, 1 CH1, 2 CH2, 3 M |
| `fkeys` | System > F KEYS | 1 | 1 = F0 is MENU ON/OFF, F1 .. F5 rows, F6 next column; 0 = F0 .. F6 are rows |
| `menurows` | System > MENU ROWS | 5 | 3 .. 7 |
| `uizoom` | Display > UI ZOOM | 100 | 100, 125, 150 |
| `v0div` | Display > V0 SPEED | 8 | 4 fast, 8 normal, 12 slow, 16 slowest (quadrature codes per V0 step) |
| `ledlevel` | System > KEY LEDS | 2 | 0 off, 1 on, 2 on and the knob LED pulses for tips |
| `scheme` | System > COLOUR SCHEME | 0 | 0 Classic, 1 Panel, 2 High contrast, 3 Colour-blind safe |
| `bg` | System > BACKGROUND | (none) | file name (no `.raw`) in `/own/ui/bg/`; a missing file is dropped |
| `carpg`, `care` | (last place in the knob menu) | Horizontal, 0 | page number, entry |
| `tcfg` | Horizontal > TIME/DIV, Trigger > EDGE, LEVEL, MODE, Trigger type page | (14, rising, auto, edge, level 0) | packed: bits 0..4 time base - 9 (restored at start only when 9 .. 22 and no `-t` is given; 23 and up scan: not restored), 5 slope 0 / 1, 6 auto 0 / 1, 7..8 type 0 edge / 1 pulse / 2 overtime, 9 pulse polarity, 10..11 condition 0 `=` 1 `!=` 2 `>` 3 `<`, 12..22 level + 1000 (0 .. 2000) |
| `tpt` | Trigger type page > TIME | 1000 | pulse / overtime time in ns (20 .. 4000000000) |
| `thold` | Trigger > HOLDOFF | 50 | hold-off in clocks of 10 ns (10 .. 1000000000 = 100 ns .. 10 s) |
| `tsens` | Trigger > SENSITIVITY | (absent) | only written when the sensitivity was chosen by hand (0x1000 .. 0xFFFE); while the automatic sensitivity runs the key is absent |
| `hz` | Horizontal > POSITION, ZOOM | 4096 | packed: bits 0..12 **position + 4096** in samples (a position of -140 is 3956; at x1 3654 .. 4518), bits 13..15 zoom 0 .. 5 = x1 .. x32 ([chapter 3](03-main-view.md)) |
| `pina`, `pinb`, ... `pinp` | pinned entries | none | `page * 256 + entry + 1`, up to 16 |

### Insight, tips, guidance, setups

| Key | Menu entry | Default | Values / range |
|---|---|---|---|
| `annot` | Display > ANNOTATE | 1 | 0 Off, 1 Auto, 2 Full |
| `tourbadge` | Display > TOUR BADGE | 1 | 0 / 1 |
| `intg` | INTEGRITY page > INTEGRITY | 1 | 0 / 1 |
| `intgtoast` | INTEGRITY page > TOAST | 1 | 0 off, 1 only poor, 2 all |
| `intgcls` | INTEGRITY page > SIGNAL TYPE | 0 | 0 Auto, 1 3.3 V logic, 2 5 V logic, 3 analog |
| `tourtext` | Display > TOUR TEXT | 2 | 0 Off, 1 Short, 2 Full |
| `tourspd` | Display > TOUR SPEED | 1 | 0 Slow, 1 Normal, 2 Fast |
| `tipson` | Display > TIPS | 1 | 0 / 1 |
| `tips` | (the seen tips) | 0 | bit mask of the 16 tips already shown |
| `suggest` | Display > SUGGEST | 1 | 0 / 1 |
| `sub0`, `sub1` | (measurements kept in the tour, per channel) | 0 | bit mask of feature kinds |
| `sv0` .. `sv5` | (cards taken over by kept measurements) | none | packed: `1 \| channel << 1 \| slot << 2 \| old << 4 \| new << 12` |
| `snaa0` .. `snaa8`, `snab0` .. `snab8` | Acquire > SETUP A / B | empty | packed fields (flags, level, sensitivity, pulse time) and the name, four characters per number |
| `snapcur` | | 0 | 0 none, 1 A, 2 B |

### Sound

| Key | Menu entry | Default | Values / range |
|---|---|---|---|
| `sound` | System > SOUND | **0** | 0 off, 1 quiet, 2 normal, 3 loud |
| `click` | System > KEY CLICK | 1 | 0 / 1 |
| `geiger` | System > GEIGER | 1 | 0 off, 1 events, 2 every record |
| `jingle` | System > JINGLE | 1 | 0 off, 1 tones, 2 sample |
| `sound_direct` | System > DIRECT PWM | 0 | 0 / 1 |
| `bussound` | Display > BUS SOUND | 1 | 0 / 1 |

### Channels, measurements, analysis

| Key | Menu entry | Default | Values / range |
|---|---|---|---|
| `vp0`, `vp1` | CH1 / CH2 > PROBE | 1 | 0 = 1x, 1 = 10x, 2 = 100x |
| `vi0`, `vi1` | CH1 / CH2 > INVERT | 0 | 0 / 1 |
| `vo0`, `vo1` | CH1 / CH2 > CHANNEL | 1 | 0 off, 1 on |
| `m10`, `m11`, `m12` | Measure > CH1 CARD 1 .. 3 | 0, 1, 2 | 0 .. 13: FREQ, PK-PK, SHAPE, PERIOD, DUTY, PULSE +, PULSE -, RISE, FALL, OVERSHOOT, MEAN, RMS, MIN, MAX |
| `m20`, `m21`, `m22` | Measure > CH2 CARD 1 .. 3 | 0, 1, 2 | same |
| `xc0`, `xc1`, `xc2` | Math > M CARD 1 .. 3 | 0, 1, 2 | same |
| `log` | Log > LOG | 0 | 0 / 1 (the log resumes after a restart) |
| `pmath` | Math > MATH M | 0 | 0 / 1 |
| `pmop` | Math > OPERATION | 0 | 0 CH1 - CH2, 1 +, 2 x, 3 /, 4 d/dt CH1, 5 d/dt CH2, 6 int CH1, 7 int CH2 |
| `pmsc` | Math > SCALE | 0 | 0 auto, 1 .. 9 = shift -4 .. +4 |
| `pmcd` | Math > CARDS | 0 | 0 CH1 + CH2, 1 CH1 + M |
| `pmdt` | Filter > DETECT ON M | 0 | 0 / 1 |
| `pf1t`, `pf2t` | Filter > CH1 / CH2 FILTER | 0 | 0 off, 1 low-pass, 2 high-pass, 3 median |
| `pf1n`, `pf2n` | Filter > CUTOFF | 8 | 2 .. 256 sample periods |
| `pwin` | Spectrum > WINDOW | 1 | 1 Hann, 0 Rect |
| `psrc` | Spectrum > SOURCE | 0 | 0 CH1, 1 CH2, 2 M |
| `tchan`, `tmeas` | Trend > CHANNEL, MEASURE | 0, 0 | 0 .. 2, 0 .. 13 |
| `refshow` | Reference > SHOW / ALL | 0 | bit mask of the shown references R1 .. R4 (0 .. 15) |
| `mask` | Mask > MASK | 0 | 0 / 1 |
| `msl` | Mask > REFERENCE | 0 | 0 .. 3 (R1 .. R4) |
| `mch` | Mask > CHANNELS | 3 | 1 CH1, 2 CH2, 3 both |
| `mx` | Mask > TOLERANCE V | 4 | 0 .. 127 counts (menu: 1, 2, 3, 4, 6, 8, 12, 16, 25) |
| `my` | Mask > TOLERANCE T | 4 | 0 .. 200 samples (menu: 0, 1, 2, 4, 8, 16, 32, 64) |
| `mact` | Mask > ON FAIL | 0 | 0 count, 1 stop, 2 log |
| `mmin` | (check every n-th record) | 1 | 1 .. 64 |
| `mout` | Mask > OUTLIERS | 4 | 0 .. 255 (menu: 0, 1, 2, 4, 8, 16, 32) |

### Bus view

| Key | Menu entry | Default | Values / range |
|---|---|---|---|
| `bvm` | Bus > VIEW | 2 | 0 Off, 1 Offer, 2 Auto |
| `bvr` | Bus > RADIX | 0 | 0 Hex, 1 Decimal, 2 ASCII, 3 Binary |
| `bvg` | Bus > GROUP | 1 | 0 .. 3 = 1, 2, 4, 8 bytes |
| `bvc` | Bus > CURVE | 2 | 0 Real, 1 Rebuilt, 2 Both |
| `bvf` | Bus > FILTER | 0 | 0 all, 1 errors only |
| `bvh` | Bus > HIGHLIGHT | 1 | 0 none, 1 address / ID, 2 data, 3 errors |
| `bvs` | Bus > SPI LINE | 0 | 0 MOSI, 1 MISO |
| `bvt` | Bus > SURE AFTER | 2 | 0 .. 4 = 0.5, 1, 1.5, 3, 5 s |
| `bvw` | Bus > WS ORDER | 0 | 0 .. 5 = GRB, RGB, BRG, GBR, RBG, BGR (3 bytes per LED); 6 .. 11 the same with 4 bytes (white last) |
| `bvl` | Bus > SPI ORDER | 0 | 0 MSB first, 1 LSB first |
| `bvy` | Bus > LAYOUT | 0 | 0 Timeline, 1 Table, 2 the view of the bus (CAN node table, DMX grid, WS2812 matrix, UART text) |
| `bvz` | Bus > GRID, GRID OPT | 4 | one number with the grid settings: bits 0 .. 1 DMX grid (0 32 x 16, 1 16 x 16, 2 16 x 32, 3 8 x 64), bit 2 DMX numbers in the cells, bits 3 .. 5 WS2812 option (bit 3 zigzag, bits 4 .. 5 start corner: 0 top left, 1 top right, 2 bottom left, 3 bottom right), bits 6 .. 9 WS2812 matrix (0 strip, 1 4 x 4, 2 8 x 4, 3 8 x 8, 4 16 x 8, 5 16 x 16, 6 32 x 8, 7 8 x 32, 8 32 x 16, 9 16 x 32; columns x rows) |
| `bvn` | Bus > DMX SLOTS | 0 | 0 learn, 1 .. 5 = 512, 256, 128, 64, 32 |
| `bvj` | Bus > JOIN | 1 | 0 Strict, 1 Normal, 2 Loose |
| `bvk` | Bus > STOP AT HIT | 0 | 0 / 1 |
| `bvo` | Bus > GOLDEN CHECK | 0 | 0 / 1 |
| `bvp` | Bus > GOLDEN TIMING | 2 | 0 Off, 1 10 %, 2 25 %, 3 50 % |
| `bvq`, `bvv`, `bve`, `bva`, `bvb` | Bus > FIND, FIND VALUE | 0 | search kind (0 Off, 1 I2C address, 2 Data byte, 3 CAN ID, 4 Error, 5 Text), value, text length, text bytes (4 characters per number) |
| `bvd0` .. `bvd7` | (closed signals) | none | remembered closed bus signals |

## 2. Link commands

All numbers little endian. Frame: head `S` (0x53) or `C` (0x43), length, command, payload, checksum. Reply command = request | 0x80 (for the `0x7x` commands the reply is `0xFx`; `0x6e` replies `0xEE`). Payload layouts follow the tables below and [host_api.md](../host_api.md).

| Cmd | Name | Purpose |
|---|---|---|
| S 0x00 | echo | the same bytes back |
| S 0x10 | read file | `00 <path>`, frames of up to 10208 bytes, then a checksum; stops after 512 MiB, path at most 1023 bytes |
| C 0x11 | shell | `/bin/sh -c`, stdout and stderr, at most 60000 bytes; killed after 6 s. **Only for a paired client** (inside AUTH 0x52); otherwise the reply is `00 01 "not authorized (pair first)"` ([pairing](../host_api.md#11-shell-access-pairing-link-commands-0x51-pair-and-0x52-auth)) |
| C 0x50 | write file | open / data / close with sum |
| C 0x51 | PAIR | pairing for the shell: op 0 request (nonce 16, label), 1 status (nonce), 2 list and 3 revoke (both inside AUTH), 4 info (`[0][flags][count][device id 8]`: is the shell lock on, is a question up, locked out); reply `0xD1`; host_api.md section 11 |
| C 0x52 | AUTH | `[token 16][inner cmd][inner payload]`: the inner request with a pairing token; the reply is that of the inner request (`0xD2 [2][text]` for a broken frame) |
| C 0x60 | write registers | records `[op, reg, lo, hi]`: op 0 write, op 1 sleep (x 10 us); **whitelist** (relays, gains, position DACs refused); reply `[0]` done, `[1, i]` record i refused, `[3]` no hardware, `[4]` **PROFILE_LOCKED**: the unit does not match its device profile, nothing is written (also the answer of `0x62`, `0x70`) |
| C 0x61 | read registers | `[first, count]`; read only |
| C 0x62 | acquire | one record: 4064 int8 per channel |
| C 0x63 / 0x64 | throughput helpers | |
| C 0x65 | frame buffer write | `[offset u32][bytes]` |
| C 0x66 | screenshot (Experimental) | `[offset u32][count u16 <= 60000][flags u8]`; reply `[0][total u32][bytes]` or one byte (1 not available, 2 offset too large, 3 no frozen picture). Offset 0 freezes the picture (back buffer as SAVE TO USB composes it, never `/dev/fb0`); flag bit 0 = run-length coded. Older firmware: `[1]` on the scope ([host_api.md](../host_api.md#33-the-picture-of-the-screen-link-command-0x66-experimental)) |
| C 0x70 | CONFIG | time base, slope, level, sensitivity, auto, mode, sleep, trigger type with polarity, condition and time (offsets 12 .. 18), the tail from offset 19 (math, filters, spectrum, trend), the **hold-off** at offset 37 (u32, clocks of 10 ns, 10 .. 1000000000, `0xFFFFFFFF` = keep; a payload of 41 bytes: the tail fields 19 .. 36 are `0xFF` = keep). A hold-off out of range changes nothing and answers 1 |
| C 0x71 | STATUS | passive; 318 bytes (state, setup, stable values and spreads, popups, trigger type, recognition, history, log, mask, references, math, filters, trend, vertical state, front end, then offset 301: horizontal position i16, zoom u8, window samples u16, first visible sample u16, hold-off u32 in 10 ns clocks, then offset 312: device profile, Experimental: state u8 (0 supported, 1 readonly, 2 unknown, 3 unchecked), reason u8, fingerprint u32; see [CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md)) |
| C 0x72 | UI_KEY | `[key u16]` index 0 .. 48 of the table in section 3; reply `[0]` ok, `[1]` unknown |
| C 0x73 | CARD | `[ttl_s][accent 0 info, 1 green, 2 amber, 3 red][title\0][line1\0][line2\0]` shows an external card; ttl 0 removes it |
| C 0x74 | DETECT | op 0 start, 1 status, 2 cancel, 3 passive hint on, 4 passive hint off |
| C 0x75 | HISTORY | op 0 info, 1 goto, 2 header, 3 samples, 4 search (sub 0 start, 1 step, 2 list, 3 jump, 4 cancel), 5 store (0 off, 1 on, 2 clear), 6 software trigger (0 off, 1 stop, 2 count), 7 hit list data, 8 pins (sub 0 info, 1 pin, 2 unpin, 3 unpin all, 4 auto flags, 5 filter, 6 navigate, 7 list, 8 state) |
| C 0x76 | LOG | op 0 info, 1 start, 2 stop, 3 clear, 4 read the file |
| C 0x77 | CURSOR | op 0 get, 1 set, 2 measurement table (all 14 per channel), 3 choose a card, 4 table of M, **5 horizontal position get, 6 set `[6][position i16 (0x7FFF keep)][zoom u8 (0xFF keep)]`, 7 position 0**: a display setting (position = samples the trigger point sits right of the screen centre, -442 .. +422 at x1; zoom 0 .. 5 = x1 .. x32); reply `[0][position i16][zoom u8][window u16][first sample u16][min i16][max i16][sample period ns u32][position ns i64][hold-off u32]` (28 bytes), 1 = out of range |
| C 0x78 | REF | op 0 info, 1 store, 2 show, 3 hide, 4 clear, 5 read, 6 write (begin / chunks / commit) |
| C 0x79 | MASK | op 0 set, 1 clear, 2 info, 3 status (counters, optional reset), 4 read `mask.csv` |
| C 0x7a | SPEC | op 0 peaks and THD, 1 raw bins |
| C 0x7b | TREND | op 0 info, 1 read points, 2 select, 3 clear |
| C 0x7c | AFE | gated analog-stage status and writer; closed by default, bring-up only |
| C 0x7d | RAW | gated register writer, bring-up only |
| C 0x7e | quit | `otd` exits (the boot chain then starts the original program) |
| C 0x6e | INSIGHT | ops below |
| host only | 0x67 key press into the simulated key register, 0x68 register image, 0x69 replace a signal source at run time | simulation only |

### `0x6e` ops

| Op | Meaning |
|---|---|
| 0 | dump of the insight engine: header, features, primitives, overlap check |
| 1 | annotate mode `[1, arg]`: 0 Off, 1 Auto, 2 Full |
| 2 | forget the seen tips |
| 3 / 4 | tips on / off, tour badge on / off `[op, arg]` |
| 5 / 6 | start / stop the tour |
| 7 | guide dump: flags, arbiter winner, pointer, kept masks, knob menu focus, tour step, suggestions with reasons |
| 8 | suggestions on / off |
| 9 | queue a tip for the next idle moment (test) |
| 10 | bus view: state, decode and redraw cost, stream counts, hint band, alignment time |
| 11 | main loop time accounting `[0][PF_N]` then per section u64 us, u32 calls, u32 max; `arg 1` resets |
| 41 | device profile (Experimental) `[41]` -> `[0][state][reason][fingerprint u32][analog writes allowed][display ok]` then four texts ending in 0: profile id, name, the first difference found, what was read (never a serial number); `opentrace profile` shows it |
| 40 | signal integrity `[40, sub]`: 0 dump (format in [host_api.md](../host_api.md) section 10), 1 setting `[40, 1, what, value]` (1 on / off, 2 toast, 3 signal type, 4 tour text, 5 tour speed), 2 open the popup `[40, 2, index or 255]`, 3 close it, 4 texts of finding `[40, 4, index]`, 5 reset, 6 open a finding `[40, 6, channel, type]`, 7 layout and tour state of the popup (test) |
| 12 | debug mask for the sweep (1 no line pixels, 2 no trace pixels, 4 no erase; dropped after 10 s) |
| 13 | setups A / B `[13, cmd, slot]`: 0 save, 1 load, 2 swap, 3 query |
| 14 | golden bus (save, check, counters; [bus_view.md](../bus_view.md) section 13) |
| 15 | bus search condition ([bus_view.md](../bus_view.md) section 12) |
| 16 | menu probe: entry text and kind, value mode (test access) |
| 17 | transient-write count in a rectangle (host flicker meter, [paint_order.md](../ui/paint_order.md)) |
| 18 | next tick composes the whole screen from scratch |
| 19 | show a notice `[19, text]` (3.5 s) |
| 20 | number of columns of the open menu page |
| 21 / 22 / 23 | input path counters, injected key codes, legacy input path ([input_latency.md](../ui/input_latency.md)) |
| 24 | AUTO mode `[24, level]` sets (0 .. 3, as presses would), `[24, 0xFF]` asks: reply level, presses in 3 s, touches u32, LED lit, autoset running, DETECT state ([auto_mode.md](../ui/auto_mode.md)) |
| 25 | the KEY FACT toast now: channels shown, title, line 1, line 2 |
| 26 | the notice line now (empty when none) |
| 27 | `[27, k]`: card k (0 .. 5) as drawn: `[0][changes u32]` `value|unit|sub` 0; the counter counts a change of a card text while the same measurement stands in the slot (the calm display holds it at 0 for a steady signal) |

## 3. Key names and indices

The index is what `UI_KEY` takes. The key map of the DSO5072P is built in; a `/own/ui/keys.cfg` file can override it (`reset` clears the built-in map first).

| Index | Name | Note |
|---|---|---|
| 0 | `FN-0` |  |
| 1 | `FN-1` |  |
| 2 | `FN-2` |  |
| 3 | `FN-3` |  |
| 4 | `FN-4` |  |
| 5 | `FN-5` |  |
| 6 | `FN-6` |  |
| 7 | `FN-7` |  |
| 8 | `FN-MLEFT` | knob |
| 9 | `FN-MRIGHT` | knob |
| 10 | `FN-MZERO` |  |
| 11 | `MENU-SR` |  |
| 12 | `MENU-MEASURE` |  |
| 13 | `MENU-ACQUIRE` |  |
| 14 | `MENU-UTILITY` |  |
| 15 | `MENU-CURSOR` |  |
| 16 | `MENU-DISPLAY` |  |
| 17 | `CT-AUTOSET` |  |
| 18 | `CT-SINGLESEQ` |  |
| 19 | `CT-RS` |  |
| 20 | `CT-HELP` |  |
| 21 | `CT-DS` |  |
| 22 | `CT-STU` |  |
| 23 | `VT-MATH-MENU` |  |
| 24 | `VT-CH1-MENU` |  |
| 25 | `VT-CH1-PSUB` | knob |
| 26 | `VT-CH1-PADD` | knob |
| 27 | `VT-CH1-PZERO` |  |
| 28 | `VT-CH1-VBSUB` | knob |
| 29 | `VT-CH1-VBADD` | knob |
| 30 | `VT-CH2-MENU` |  |
| 31 | `VT-CH2-PSUB` | knob |
| 32 | `VT-CH2-PADD` | knob |
| 33 | `VT-CH2-PZERO` |  |
| 34 | `VT-CH2-VBSUB` | knob |
| 35 | `VT-CH2-VBADD` | knob |
| 36 | `HZ-MENU` |  |
| 37 | `HZ-PSUB` | knob (horizontal position left; walks the stored records on the History pages) |
| 38 | `HZ-PADD` | knob (horizontal position right) |
| 39 | `HZ-PZERO` | position 0 |
| 40 | `HZ-TBSUB` | knob |
| 41 | `HZ-TBADD` | knob |
| 42 | `TG-MENU` |  |
| 43 | `TG-PSUB` | knob |
| 44 | `TG-PADD` | knob |
| 45 | `TG-PZERO` |  |
| 46 | `TG-PHALF` |  |
| 47 | `TG-FORCE` |  |
| 48 | `TG-PROBECHECK` |  |

Feel: position knobs and trigger level one step per code; TIME/DIV and VOLTS/DIV one step per detent; V0 `v0div` codes per step. See [chapter 2](02-front-panel.md).

## 4. Time base indices

`otd` offers index 9 .. 22 (index 23 .. 31 are scan modes: written but untested; nothing is offered in the UI). Time per division = 2, 4, 8 times a power of ten; the sample period is the time per division / 200.

| Index | 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20 | 21 | 22 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| time per div | 2 us | 4 us | 8 us | 20 us | 40 us | 80 us | 200 us | 400 us | 800 us | 2 ms | 4 ms | 8 ms | 20 ms | 40 ms |
| sample period | 10 ns | 20 ns | 40 ns | 100 ns | 200 ns | 400 ns | 1 us | 2 us | 4 us | 10 us | 20 us | 40 us | 100 us | 200 us |
| sample rate | 100 MS/s | 50 | 25 | 10 | 5 | 2.5 | 1 | 500 kS/s | 250 | 100 | 50 | 25 | 10 | 5 |

DETECT probes 11, 13, 15, 17, 19, 21. Startup default: index 14, DEFAULT SETUP: 14. The record is 4064 samples (about 20 divisions), the visible window 3200 samples (16 divisions).

## 5. Files on the scope

| Path | Content |
|---|---|
| `/own/otd`, `/own/otdog`, `/own/boot.sh`, `/own/otd.prev` | the programs, the boot script, the previous `otd` |
| `/own/profile.json` | the device profile of this scope (a file of `profiles/`, put there by the installer, uploaded before `otd`): `otd` compares the unit with it at every start; without it, or with a unit that differs, it writes nothing to the hardware ([CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md)) |
| `/own/disable`, `/own/novendor`, `/own/nosplash`, `/own/nodog`, `/own/settle`, `/own/count` | marker files and the boot counter ([chapter 1](01-install.md)) |
| `/own/ui/bg.raw`, `/own/ui/font.bin` | background image and font atlas (about 0.8 MB) |
| `/own/ui/settings.cfg`, `/own/ui/keys.cfg` | saved settings, key map override |
| `/own/ui/bg/<name>.raw` | custom backgrounds (768000 bytes, RGB565) |
| `/own/ui/busgold.bin` | the golden bus |
| `/own/ui/analog.enable` | permission file of the analog writer without `-K` (developer) |
| `/own/ref/r1.ref` .. `r4.ref` | reference curves (8160 bytes each) |
| `/own/log/measure.csv`, `measure.1.csv`, `mask.csv` | logs |
| `/dso/run.sh`, `/dso/run.sh.orig` | the start script and the saved original (created by the installer) |
| `/tmp/otd.hb`, `/tmp/otd.out`, `/tmp/otd.cold`, `/tmp/otd.keys` | heartbeat, program output, result of the cold start, unknown key codes (RAM) |

## 6. `otd` options

`otd [-P] [-t INDEX] [-s SECONDS] [-L] [-S] [-K VB0,VB1] [-n FRAMES] [-a ASSETS] [-l SOCKET] [-1 SRC1] [-2 SRC2] [-d DUMP]`

| Option | Meaning |
|---|---|
| `-P` | only check the device profile and exit: 0 the unit matches (the boot script then takes over from the original program), 7 read-only (known board, other variant), 8 unknown; the reason goes to `/tmp/otd.log` (RAM). Reads only |
| `-t` | start time base index (default 14) |
| `-s` | sleep time in seconds (wins over the file) |
| `-L` | automatic trigger level (the boot script passes it) |
| `-S` | start-up animation (the boot script passes it unless `/own/nosplash`) |
| `-K vb0,vb1` | cold-start the analog stage at these ranges (the `novendor` boot) and take the front-panel LEDs; refused (exit 9) when the unit does not match its profile |
| `-n`, `-a`, `-l`, `-1`, `-2`, `-d` | host simulation: frame limit, asset directory, socket path, signal sources (`sine`, `square`, `pwm`, `uart`, `dc`, `noise`, `ringing`, `gauss`, `flicker`, `pwmramp`, `glitch`, `spiky`, `probe`, `can`, `i2c`, `i2cclk`, `lin`, `modbus`, `canfd`, `file:<raw>:<period_ns>`, with `[:freq:amp:offset]`), screenshot dump |

## 7. Test hooks of the simulation (environment)

`OTD_INSIGHT=1` annotations, tips, tour badge and suggestions on (default off on the host); `OTD_TMP` directory for settings, logs and the simulated USB stick; `OTD_SETTINGS_MS` (at least 10) settings write gap; `OTD_LOG_INTERVAL_MS`, `OTD_LOG_FLUSH_MS`, `OTD_LOG_MAX` log timing;
`OTD_MASK_FLUSH_MS`, `OTD_MASK_MAX` mask log; `OTD_TREND_MS` trend interval; `OTD_HINT_MS` passive hint interval; `OTD_RELAY_WINDOW_MS` (at least 100) relay window; `OTD_USB_SLOW=n` makes the simulated mount take n seconds; `OTD_LED=1` starts the LED module without `-K`; `OTD_STABLE_MS=<ms>` phase of acceptance of the calm display (default 3000, any build); `OTD_CALM_SCALE=<n>` (host only, 1 .. 100) runs the calm clock n times faster; `OTD_NOTE_ROOM=<px>` pretends the knob menu leaves that little room for the notice (it then shows in the carousel); `OTD_DEVROOT=<dir>` (host only) plays a scope with the files of that directory (`sys.inf`, `proc/version`, `proc/cpuinfo`, `i2c.log`, `dn.rbf`, `param/sav/...`, `sys/class/graphics/fb0/...`, `own/profile.json`): without it the profile check is skipped (the simulator is no device); `OTD_FPGA_VERSION=<hex>` (host only) the FPGA design the simulated register 0x13 shows; `OTD_ASSETS`, `OTD_SOCKET`, `OTD_SRC1`, `OTD_SRC2` as the options above.

## 8. Notices (the one-line messages)

| Notice | Where it comes from |
|---|---|
| `history: press STOP first`, `history: empty`, `record pinned`, `record unpinned`, `history filter: Pinned` | history keys, V0 |
| `search: no more matches` | Search NEXT / PREV |
| `forced record taken` | TG-FORCE |
| `autoset: 10.00 kHz sine`, `autoset: no signal` | autoset |
| `AUTO 1/3 LAYOUT`, `AUTO 2/3 SETUP`, `AUTO 3/3 DETECT`, `AUTO off`, `AUTO off (you took over)` | AUTOSET key; a change by hand while AUTO is on (once) |
| `default setup done`, `press DEFAULT SETUP again to confirm (within 3 s)` | CT-DS |
| `saved opentrace_0001.png`, `no USB stick`, `USB: write failed`, `USB: no free file number`, `saved, unmount timeout: wait before removing`, `save: busy` | CT-STU |
| `front end locked: start otd with -K`, `front end not initialised: start otd with -K`, `front end locked (fault), restart`, `relay limit: 40 per 10 min, wait n s`, `limit reached`, `no hardware` | vertical keys |
| `unknown key code N (logged)` | key register |
| `click V0 to open your pinned menu` | V0 turn with nothing open |
| `this F key has no function in the menu`, `knob menu: turn V0 to browse, click to select` | F keys |
| `bus hit: ...`, `mask off: reference changed`, `MATCH: ...`, `MASK FAIL: 18 cnt outside` | search, mask, software trigger |

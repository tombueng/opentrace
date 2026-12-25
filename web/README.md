# OpenTrace Web

A browser workbench for a Hantek DSO5072P running OpenTrace (`otd`), over WebUSB: the views are windows you place yourself: scope view, controls, measurement cards, cursors, spectrum with waterfall, histogram, status and link log, and the analysis windows of the scope that its own screen cannot show: **bus decoder** (ten buses), **history** browser, **trend** logger, **event table**, **XY**, **eye diagram**, **math channel**, **record and replay**, **setups**, an **AI panel**, and for captured signals an **audio** player, an AM / FM / PM **demodulator** and a **video** widget (PAL / NTSC line view and slow scan; none of the three is real time, see [below](#audio-demodulator-video)). Also a diagnosis and a support report
(`opentrace-diag/1`, see [chapter 18](../docs/manual/18-telemetry.md)) as `.json` and as a Markdown ticket. It has a built-in simulator, so everything can be tried without a scope. No backend, no build step, no external scripts: the files in this folder
are the whole app and it runs offline.

![Workbench, Bus preset: scope view, bus decoder with the CAN ID table, events and link log](../docs/hero/web_bus_decoder.png)

## Safety model

**The firmware is the only, and the only meaningful, enforcement point.** OpenTrace on the scope (`target/otd`) decides what every link command does and whether it is allowed, for every caller alike — this web app, the Python tools (`tools/opentrace`), the MCP server, all go through the same device and the same checks. Two examples, because they are the ones that matter for what this app can do:

- **Raw register writes** (link command 0x60) are filtered on the device itself: `target/otd/hw.c` `hw_reg_allowed()` is a fixed list (mode, divider, hold-off, counters, the trigger and sensitivity DACs, the frequency-counter gate) that excludes the analog front end's relays, divider and gain, and the position DACs; it applies to `hw_write()` no matter who called it. Reading a register (0x61, `do_read_regs`) never writes anything, so there is nothing to filter there at all.
- **The relay budget** (at most 40 relay-bit changes in any 10 minutes, at least 100 ms between range changes of a channel, the safe order divider-then-gain and DC/GND-only-through-AC) is counted and enforced on the device, in `target/otd/analog.c`, over the whole run of `otd` — not per caller, not per session, not per web page tab.

A second copy of these checks in this app's JavaScript would not make anything safer: it would only duplicate logic that already runs, correctly, on the device, while creating the appearance of a limit that was never really there (anyone with the Python tools already had the same access). So `js/protocol.js` is a thin pass-through: it builds the link frame, sends it, decodes the reply. No positive or negative list decides whether a frame may go out, for CONFIG (0x70), the register reads (0x61, every register, not just a fixed read-back table), the analog writer AFE (0x7c, every op that is not the cold start, see below), the panel keys UI_KEY (0x72, every key) and the device's own record history HISTORY (0x75, every op, all of them reads). `js/vertical.js` does not pre-check the relay budget before sending (it shows the budget the device reports, as information); and the front-panel widget (`js/frontpanel.js`, `js/widgets/frontpanel.js`) does not grey out any key — every key and knob is clickable and sent, through whichever road suits it best in this UI (CONFIG for RUN / STOP and the trigger, the AFE writer for V/div and position with a read-back and a log line, or a plain `UI_KEY` press for everything else), and the firmware decides what pressing it does from the scope's current state, exactly as it would from the real panel.

**Exactly two things do not go out from this app**, by design rather than because the firmware lacks anything:

- **The AFE gate steps and cold start** (the gate steps and the cold start of the analog writer, command 0x7c) rewrites the whole analog front end from nothing. The analog stage is controlled only in the `-K` boot (otd writes the front end itself); in the default boot it stays locked. That start option is not a link command, so this app has no road to it either.
- **The raw `SHELL` command** (0x11) keeps its own narrow, read-only list in the diagnosis (`cat`, `ls`, `ps`, `df`, `free`, `uname`, `dmesg | tail`, `md5sum` ...; no redirects, no `;`, no `/dev`, `shellRefusal()` in `js/protocol.js`). Since `otd` locks the shell itself (next section) this list is not the protection; it is a client-side help so that the diagnosis, which holds a token, cannot run more than it needs by a slip in its own code. The installer is the one place that uses the shell with writes, on its own link.

**The shell lock of `otd` and pairing (this app does it).** A running `otd` serves the shell (0x11), the file read / write (0x10, 0x50), RAW (0x7d) and quit (0x7e) only for a *paired* client ([host_api.md section 11](../docs/host_api.md#11-shell-access-pairing-link-commands-0x51-pair-and-0x52-auth)): the page asks, the scope shows a large question and blinks its **MATH** key, you press it once, and the scope gives this browser a secret token. Everything with a fixed, narrow purpose (measuring, trigger, the vertical stage, keys, history, log, screenshots) needs no pairing and works as before. See [Pairing in the browser](#pairing-in-the-browser).

Everything else goes out unchanged and the device's own answer is what decides: a bad CONFIG field is answered with 1 and changes nothing (`target/otd/config.c`); an AFE write outside the gate, the relay budget or the position limit is answered with the device's reason code (`js/vertical.js` REASONS, shown in the widgets); a `UI_KEY` press that means nothing on the current page simply does nothing. `configRefusal()` and `afeRefusal()` (the AFE-op check) are pure functions — `configRefusal()` is used by `js/setups.js` to flag an imported setup file before it would ever be sent (a UI convenience), and `afeRefusal()` is only the cold-start check — but neither is a gate on what the link will carry.

What the app can change: **time base, trigger (type, slope, level, auto / normal, pulse polarity, condition and width, hold-off), RUN / STOP / SINGLE, the horizontal position and zoom window of the display, the vertical stage** (V/div, coupling, bandwidth limit, position, probe, invert, channel on / off) **and every other key of the front panel** (the firmware decides what it does). What it still cannot reach from here: the cold start of the analog stage, opening or closing its gate, and anything on the real Linux shell beyond the narrow read-only list above.
With a real scope the control widgets (Control, Vertical, Front panel) are locked until you tick **Enable control**; the simulator is unlocked. Every command that was sent is in the **Status / Link** widget (writes are marked and never merged). Tests: `tests/suite.js` "guard", "config"; `tests/vertical_tests.js` for the AFE and UI_KEY pass-through, the relay budget, the simulator, auto range, the front panel and the error class.

## Run it

```
cd web
python3 -m http.server 8765        # any static server works
```

Open `http://localhost:8765/` in Chrome, Edge or Opera and click **Connect scope**. `http://localhost:8765/?sim=1` starts the built-in simulator (no scope needed; also what `Use simulator` does).
WebUSB only works on `https://` pages and on `localhost`; opening `index.html` from `file://` does not work.

## Browser support

| Browser | Works | Notes |
|---|---|---|
| Chrome, Edge, Opera (desktop) | yes | WebUSB |
| Firefox, Safari | no | No WebUSB. Collect the report on the command line (`python3 -m opentrace diag`); the **Report** tab opens the resulting `.json` ("Load report") without a scope |
| Chrome on Android | not tested | the scope's USB port is a device port, an OTG host adapter would be needed |

## Setting up the connection

The scope must be on, running OpenTrace (otd starts about 45 s after power-on), and connected to the PC by the rear USB-B port. With only the original program running, the commands used here are not answered.

### Linux

The kernel binds `cdc_subset` (a USB network driver) to `049f:505a`, and a browser cannot claim an interface that a kernel driver holds ("Unable to claim interface").
Install the udev rule once:

```
sudo cp tools/70-hantek-dso.rules /etc/udev/rules.d/
sudo udevadm control --reload && sudo udevadm trigger
```

then unplug and re-plug the scope. The rule gives the logged-in user access and unbinds `cdc_subset` from this device only. **The rule is untested with the real scope**; if the claim still fails,
`ls /sys/bus/usb/drivers/cdc_subset/` shows whether the driver is bound, and the last resort (a modprobe blacklist, affecting all users of that module) is written at the end of the rule file.
The Python tools (`tools/hantek.py`) detach the driver themselves and need no rule except the access part (`tools/70-hantek-dso.rules`). Close those tools before using the browser; only one program can hold the interface.

### Windows

Windows needs the **WinUSB** driver for WebUSB. Install it once with [Zadig](https://zadig.akeo.ie): Options > List all devices, select the scope (`049f:505a`), driver WinUSB, Replace Driver.
Afterwards the Hantek PC software does not find the scope until the old driver is restored (Zadig or Device Manager > Roll Back Driver). Not tested with the real scope.

### macOS

No kernel driver is bound; it should work without setup. Close other programs that use the scope. Not tested.

## The workbench

Open the page, click **Use simulator** (or **Connect scope**). The workbench starts with the preset **Scope**.

### Windows

- **Move**: drag the title bar. **Resize**: drag any edge or corner. **Snap**: position and size snap to a grid (cell size 8 to 64 px in the toolbar; **Snap** switches it off). Hold **Alt** or **Shift** while dragging to move or resize freely.
- **Overlap** is allowed; a click on a window brings it to the front. **Minimize** rolls the window up to its title bar, **maximize** (or a double click on the title bar) fills the workspace, **close** removes it.
- **Add**: the buttons in the toolbar add a widget of that kind at the first free place. Any number of each kind, for example one scope view per channel or one zoomed in on an event; every instance keeps its own settings.
- **Keyboard**: **F6** moves between windows. With a title bar focused: arrow keys move by one grid cell (Alt: one pixel), Shift+arrows resize, Enter maximizes, **M** minimizes, Delete closes. Press **?** for the full list.
- **Theme and size**: **Theme** (or **T**) switches dark and light, **A-** and **A+** scale the whole interface (85 % to 150 %, also for touch screens).

### The widgets

Add them with **Add widget**; presets (keys 1 to 9, **Layouts**): Scope, Analysis, Bus, History, Trend, Signal, Compact, Panel, Media. Every widget keeps its settings in the saved layout; data (records, logs, references) lives in memory only.

#### Vertical, Horizontal, Front panel

**Vertical** (Add widget > Vertical): per channel V/div (arrows = one range like the knob, or the list of the eleven ranges 2 mV .. 5 V at the input, shown in volts times the probe factor), DC / AC / GND, 20 MHz limit, position (+- and zero, +-4 div), probe 1x / 10x / 100x (only scales volts), invert and on / off. **One change per call**, written one range at a time, waited for, read back from STATUS and logged; every write and a plain-words summary line (`VERTICAL CH1 V/div: 1 V/div -> 2 V/div`) are in the link log, refusals too. The **relay quota** (`34 of 40 changes left (10 min)`, amber under 11, red at 0 with the wait) is the device's own count, shown here as information; it is not pre-checked before a change is sent (the device refuses a write that would exceed it, the same way for every caller). There is no session limit. **Autorange** picks V/div for 60 to 80 % of the grid with at most 4 changes (the algorithm of `opentrace.autorange`, never touches coupling, position or probe; the sensitive ranges only with the permission), **Restore** goes back to the settings the page found at connect, one change at a time; a setting that would need more of the relay budget than remains is refused by the device at that point, the settings before it in the plan stay changed. Errors say which rule refused: control not enabled, gate closed, locked, relay limit, sensitive range, menu open on the scope, value not allowed. Code: `js/vertical.js` (port of `vertical.py`), `js/widgets/vertical.js`.

**Horizontal** (Add widget > Horizontal; Experimental): the **position of the trigger point** on the scope's screen (slider, arrows of five detents and **Center** = the press of the HORIZONTAL POSITION knob), the **zoom window** x1 .. x32 and the **trigger hold-off** (100 ns .. 10 s, 1-2-5 series, Min = 100 ns). A small map of the 4064-sample record shows the window that the scope displays and the trigger point (orange). Position and zoom are a **display setting** of the scope (link command 0x77 ops 5, 6, 7, `js/horizontal.js`): nothing is written to the FPGA and the measurements read the whole record; the hold-off goes to the trigger registers through CONFIG. The Scope widget follows the scope's window (it moves and zooms with it, you can still pan it by hand). With a real scope it is locked until you tick **Enable control**. A true trigger delay is not part of this and not confirmed on a real scope. The simulator answers like the firmware (limits -442 .. +422 samples at x1; the position stays the same in time when you change the time base); the panel keys `HZ-PSUB` / `HZ-PADD` / `HZ-PZERO` work on it too.

**Front panel** (Add widget > Front panel, preset 8 **Panel**): the scope's panel as an SVG with all 49 keys and 8 knobs under the firmware names (`js/frontpanel.js`; key number = index in `hantek.KEYS`). Click = key, mouse wheel (or the arrows) on a knob turns it, the knob centre presses it. **Every key and knob is sendable**: RUN / STOP, SINGLE, TIME/DIV, trigger level, 0 and 50 % through CONFIG; VOLTS/DIV, position and position zero of both channels through the vertical stage (read back and logged); every other key (F keys, menus, V0, AUTOSET, HELP, DEFAULT SETUP, SAVE TO USB, FORCE, probe check, horizontal position) as a plain `UI_KEY` press — the firmware decides what it does from the scope's current state, exactly as it would from the real panel. The LEDs (CH1, CH2, MATH, RUN, STOP, V0 = a menu is open) are **derived from STATUS**; the scope does not report its LED register. Nothing is sent before **Enable control** is ticked. The screen area shows the **real picture of the scope's screen** (Experimental, link command `0x66`, `js/screenshot.js`): in the proportion 800 x 480 with the size **Fit**, **1:1** (one picture pixel per page pixel, sharp) or **2x**, the F keys F0 .. F7 in a row under it, live at 0.5 / 1 / 2 pictures per second, only while the window is visible, with **Pause** and **Save screenshot**; a click in the picture does nothing (no touch input on the scope, so no key press is made up). A scope with an older `otd` is told so in plain words. The simulator draws a plain stand-in marked as simulated (`js/simscreen.js`). Tests: `tests/screen_tests.js`.

The simulator (`js/simfront.js`, rules of `tools/opentrace/frontend_sim.py`) models the ranges, coupling (AC removes the mean, GND shows zero), invert, 20 MHz limit, position, the clipping of the ADC, the probe factor the scope assumes (the simulated probe is 10x, so a wrong setting scales volts as it would at the scope), the relay quota and the gate. Its panel (Vertical widget, bottom) sets the gate to **open** (started with `-K`, cold start done), **closed** (default boot: the analog stage stays locked) or **locked** (fault) and uses up the relay quota, for testing the refusals (`?gate=closed&relays=38` on the URL). The trace follows the range: too small a range clips, and volts, cards and the grid labels use the real V/div (2 mV .. 5 V at the input, times the probe factor).

**Status: [host] only.** Everything was run against the JavaScript simulator and the Python reference; **nothing was tried on the real scope [open]** (first range steps with open inputs, read-back of the range with a known signal, the channel keys on the real panel).

#### Faults of the page itself

A JavaScript error is shown as **Program error in the page** (message, file:line from the stack, the hint to reload with Ctrl+Shift+R, the request to copy the text into a report), never as a USB problem; a frame this app still refuses to send (the AFE cold start, or a SHELL line outside its list) is shown as such (`js/errors.js`, tested).

#### Bus decoder

The browser decodes the record that the scope views show. Ten buses: **UART** (auto baud rate, 7 / 8 bits, N / E / O parity, 1 / 2 stop bits, RS-232 / RS-485 / TTL polarity), **I2C**, **SPI** (mode and bit grid are found from the signals), **CAN 2.0A/B** (stuffing, CRC-15, ACK), **CAN FD** (bit rate switch, fixed stuff bits, stuff count, CRC-17 / CRC-21), **LIN** (break, sync, protected id with parity, classic and enhanced checksum), **Modbus RTU** (frames at the 3.5 character gap, CRC-16, function names), **DMX512**, **WS2812 / SK6812** and **1-Wire**. The decoders are JavaScript ports of the Python library (`tools/analysis`; LIN, Modbus and CAN FD follow `target/otd/busdec.c`); on the simulator records they give the same results as the Python library (`python3 web/tests/crosscheck.py` compares them line by line).

* **Recognition.** *Auto detect* runs every decoder on both channels and ranks the results. The **card** at the top names the protocol and variant, shows the confidence bar (a ranking score, not a probability), rate, source channel, packet and error counts, bus load and the evidence ("CRC ok at 500 kbit/s (2 of 2 frames)"). Other readings are chips (*Also:*); a click shows that reading. A forced protocol and the channel choice (*CH1 + CH2*, *CH1 only*, *CH2 only*) are in the toolbar. Hint: at least 4 samples per bit, trigger on the first edge, a swing of 0.8 division or more; a record often cuts the message ("record cuts the message").
* **Tabs.** *Timeline*, *Packets* and *Statistics* exist for every bus; the tab that fits the bus is added and chosen first until you pick a tab yourself.
  * **Timeline:** the signal lanes (CH1 and CH2, named SDA / SCL, CLK / DATA or CAN_H / CAN_L where that applies), a lane of packets, a lane of fields (cells with their value; error cells red with an outline and a corner mark, warnings amber) and, when you zoom in far enough, the **bit raster** (stuff bits marked `s`, start bits `S`). Wheel zooms, drag moves, double click shows everything, hover shows time and meaning, click selects a field and the **detail pane** at the bottom lists name, value in hex, decimal, binary and ASCII, time, duration and the problem. Arrow keys step through packets (Shift+arrows through fields). A click also scrolls the **scope views** to the packet and marks it there (white band with a label).
  * **Packets:** one row per packet (number, time re. trigger, ID or address, direction, length, hex data, text, result). The **filter** accepts several terms, all of which must match: `id=0x123`, `addr=0x48`, `byte=DE AD`, `text=ack`, `dir=r`, `err`, `ok` or plain words. *Errors only* and *Stop on match* (stops following when a new record has a match). A click selects and marks; **CSV** saves the listed rows.
  * **Text (UART, Modbus, LIN):** an ASCII terminal; control characters are shown as marks (␊ ␍ ␉), characters with framing or parity errors as red marks, optional time stamps, hex mode, and *Collect records* appends every new record.
  * **IDs (CAN, CAN FD):** one row per identifier with count, period (median time between two frames of that ID in one record), the last data bytes (grey = stable, amber = changes now and then, highlighted = changed against the previous frame) and a bit-change heat map of the first 8 bytes. Sort by clicking a heading, filter by ID. The packet list is the second tab.
  * **Universe (DMX512):** a grid of the 512 slots, layout 32 x 16, 16 x 32, 16 x 16, 8 x 64, 64 x 8 and others, colour scale (heat, grey, blue-red, rainbow), value as number or percent, a click shows the channel number and its history. Slots are collected over the records (a record rarely holds more than a part of a universe).
  * **LEDs (WS2812 and similar):** the LEDs in their real colours as a strip or a matrix: colour order GRB, RGB, BRG, GBR, RBG, BGR, or 4 bytes per LED (GRBW, RGBW), rows and columns (columns 0 = automatic), serpentine (zigzag) wiring, start corner, glow or flat; the number of LEDs follows from the frame length; a click shows the pixel values.
  * **Transactions (I2C, SPI, 1-Wire):** I2C: address, READ / WRITE, ACK / NAK, every byte with its ACK, and a hint for common devices (temperature sensors, EEPROMs, RTC, OLED, ...: the register after a write). SPI: bursts as words of 8 to 32 bits in MOSI / MISO columns (the scope has one data channel: choose which column it is). 1-Wire: reset and presence, command names (SKIP ROM, READ SCRATCHPAD ...), ROM code with family name and CRC-8 check, DS18B20 temperature from the scratchpad bytes.
* **Export** (toolbar): **CSV** of the packets, **JSON** (`opentrace-bus/1`: protocol, confidence, parameters, packets with fields, times in seconds re. the trigger point) and **VCD** (1 ns timescale; signals `ch1`, `ch2` as the decoder saw them, `bits` (the decoded bit values), `frame` and `error` markers; opens in PulseView and sigrok).

Pictures of the ten buses in the simulator: [UART](../docs/hero/web_bus_uart.png), [CAN](../docs/hero/web_bus_can.png), [CAN FD](../docs/hero/web_bus_canfd.png), [LIN](../docs/hero/web_bus_lin.png), [Modbus](../docs/hero/web_bus_modbus.png), [I2C](../docs/hero/web_bus_i2c.png), [SPI](../docs/hero/web_bus_spi.png), [1-Wire](../docs/hero/web_bus_onewire.png), [DMX512](../docs/hero/web_bus_dmx.png), [WS2812](../docs/hero/web_bus_ws2812.png).

![Bus decoder: I2C transactions](../docs/hero/web_bus_i2c.png)

#### Simulator sources

*Signal* (top of the page) switches the simulated signal; on every source both channels run on the same clock. Buses with two lines carry both (I2C: SDA on CH1, SCL on CH2; SPI: clock on CH1, data on CH2; CAN and CAN FD: CAN_H on CH1, CAN_L on CH2); single-wire buses carry the same signal on CH2.

| Source | Content |
|---|---|
| Sine, Square | 1 kHz sine with harmonics and 45 degree phase shift; 1 kHz square with a triangle on CH2 |
| Glitch | 1 kHz square with glitches, runts and ringing (History search, event table) |
| UART | 9600 8N1 "OpenTrace" on CH1, "ACK" on CH2; UART text: 115200 8N1 "Hello, OpenTrace!" |
| I2C | 100 kHz, temperature sensor 0x48: write pointer, repeated start, read two bytes (NAK on the last) |
| SPI | mode 0, 2 MHz, two bursts of four bytes |
| CAN, CAN bus traffic | 500 kbit/s frame 0x123 with stuffing; 1 Mbit/s traffic with five IDs, counters and changing bytes, a different frame in every record |
| CAN FD | 500 kbit/s / 2 Mbit/s, 8 bytes (CRC-17) and 20 bytes (CRC-21), bit rate switch |
| LIN | 19200 bit/s, id 0x2C, four bytes, enhanced checksum |
| Modbus | 38400 8N1, read of two holding registers with reply, CRC-16 |
| DMX512 | break, mark, start code and 40 slots |
| WS2812 | nine LEDs in the colours red .. white, GRB |
| 1-Wire | reset, presence, SKIP ROM, READ SCRATCHPAD, 25.06 degrees |
| AM, FM, PM | 100 kHz carrier with 1 kHz modulation (50 %, 5 kHz deviation, 1 rad), CH2 the modulation; depth, deviation and modulation frequency can be changed in the Demodulator widget |
| Audible chord, speech-like AM | 440 / 550 / 660 Hz at 50 kHz sampling; a voiced sound on a 25 kHz AM carrier |
| PAL, NTSC (and `_scan`: simulated line trigger) | composite video test picture with sync, burst, field sync and interlace; CH2 the composite sync |

The simulator's amplitude drifts slowly (about 12 %, period 24 s) so that the trend log has something to show. A source can be selected at start with `?sim=1&source=i2c`.

#### History

Film strip of the records the browser has seen (the newest 25 to 1000, *Keep*; pinned records are never dropped). Browse with the buttons, the wheel or Left / Right / Home / End; click selects, Shift+click sets the compare record B, **P** pins, double click or Enter shows the record in all views (*Show in scope*; badge STORED until *Live*). Compare: difference (A minus B, max and rms in counts) or overlay. **Search** over the stored records: glitch (a pulse of one or two samples on a settled level), runt (leaves its level by more than a quarter of the swing but does not reach the other level), frequency below N Hz, text in the decoded bus data; hits are marked amber in the strip and listed (a click shows the record, scrolls and marks). **Fetch from scope** copies the newest 10 to 100 records of the scope's own history through the read-only HISTORY link command and marks them with a blue corner (see the safety model; the vertical scale of the live view is used, because the stored header has no V/div).

![History: film strip, scope view, events, measurements](../docs/hero/web_history.png)

#### Trend

Logs one value per record (any measurement of CH1 or CH2, or bus statistics) over 1 minute to 24 hours ("Fit data" shows everything logged so far). A ring buffer of 20000 points merges neighbours when it is full and keeps min, max and mean per point (band and line). High and low limits draw dashed lines, count samples beyond them and mark alarms. *Every record* or a minimum interval of 0.5 s to 1 min; pause, clear. **Export CSV**: `time_iso,seconds,value,min,max,mean`.

![Trend: two logs with limits, scope view, measurement cards, record / replay](../docs/hero/web_trend.png)

#### Events

Table of what the incoming records contain: glitch, runt, ringing (overshoot at an edge above 8 / 12 / 20 / 35 % of the swing) and bus error (optional: runs the bus decoders and lists the packets with errors). Columns: number, type, channel, time re. trigger, record time, detail; filter by type; up to 1000 events; **CSV**. A click scrolls the scope views to the event and marks it.

#### XY, Eye, Math

**XY:** CH1 on X over CH2 on Y with grid, auto or full scale, persistence, lines or dots, the frequency ratio and, for equal frequencies, the phase of CH2 against CH1. **Eye:** folds the record by the unit interval (automatic from the edges, a baud-rate preset or a value in ns), 2 UI wide, density heat map over the records; eye height, eye width, jitter rms, crossing level. **Math:** an expression over `ch1 ch2 ref t pi` in volts: `+ - * / ^`, unary minus, parentheses, SI suffixes (`1k`, `20m`, `3u`), functions `abs sqrt sin cos min max`, `ddt` (d/dt), `integral`, `lowpass(x, f)`, `highpass(x, f)`, `avg(x, n)`. The parser is the app's own (no `eval`, no `Function`): `constructor` or `function(){}` are parse errors with the position. *Store reference* keeps CH1, CH2, the result or a stored record as `ref`; views: result, result with reference, result minus reference, inputs with result.

![Signal preset: spectrum with waterfall, XY, eye diagram, math channel](../docs/hero/web_analysis2.png)

#### Audio, Demodulator, Video

![Media preset widgets: Audio with the demodulator output playing](../docs/hero/web_audio.png)

**What these three can and cannot do.** The scope delivers a *record* of 4064 samples and then needs about 2 ms to read it out (130 to 200 records a second at best): there is **no gapless stream** and nothing here can follow a signal live. A real AM broadcast station can be made audible only as chopped-up sound, FM not at all; about 3 % of the lines of a live video signal are visible. Everything works on recorded or simulated signals, or on the records that arrive, and shows the gaps. Gapless audio, radio or video needs a streaming acquisition (a later FPGA design). Nothing of this was tried on the real scope **[open]**; the numbers below are from the simulator and the unit tests **[host]**. Preset **Media** (key 9, or **Layouts**) puts Scope, Demodulator, Audio and Video side by side.

**Audio** (Add widget > Media > Audio). The sound starts only after a click on **Start audio** (the browser does not allow it before) and fades in; **Stop audio** fades out and suspends the sound card. *Volume* starts at 12 % of the slider, which is -37 dB (the slider is quadratic, so the lower half is gentle); a rise of more than a factor two takes about a second; a limiter keeps every sample below 0.9 and a compressor behind it is the second line. *Mute* fades out and keeps playing silently. Sources: **Last record, looped** (the loop seam is a crossfade of 20 ms), **Recorded records, chained** (the latest 5 to 50 stored or replayed records, crossfade at every seam: the seams are hidden, the signal is still not continuous), **Live: each record once** (every record is played when it arrives; the dead time between is silent), **Demodulator output** (from the Demodulator widget, switch on *To Audio* there) and **Bus data as tones** (every decoded byte one 70 ms tone, pitch 220 .. 1760 Hz by value, CAN IDs first). Modes: **Direct** plays the samples at a chosen rate (*record rate* keeps every frequency: useful for signals in the audio range sampled around 50 kHz; the sound-card rate is reached by a windowed-sinc resampler with anti-aliasing), **Bat: time expansion** plays N times slower (÷2 .. ÷64: 40 kHz at ÷10 is heard as 4 kHz and lasts ten times longer) and **Bat: heterodyne** mixes with a local oscillator and low-passes (a tone at f is heard at |f - LO|, the duration stays). Also speed (like a tape), which scope channel goes to which ear (or mixed), a waveform of the buffer that is played with the limit marked and a playhead, a level meter of the output (peak, RMS in dBFS), the length of the sound and the share of the time the records cover at the current spacing, and **Save WAV** (the played buffer without the volume; the toolbar *Export > WAV* of the shown record is a separate export). Without Web Audio, or when the browser refuses the context, the widget says so and keeps the waveform.

**Demodulator** (Add widget > Media > Demodulator). Takes one channel of the shown record (or the part between the time cursors) and shows the record with its envelope and, below it, the demodulated curve of **AM** (envelope), **FM** (instantaneous frequency) or **PM** (phase minus the carrier), computed from the analytic signal (Hilbert transform by FFT). Read-outs: carrier frequency, modulation frequency, AM depth (an envelope that touches zero is shown as 100 % or more), FM deviation and index, PM deviation, a signal to noise estimate, the kind of modulation found, and the cycles of modulation in the record (below 2.5 the numbers are marked unsure). *pre LP* is a low pass on the RF signal before the demodulation, *post LP* one on the demodulated curve (default *auto*: 8 times the modulation frequency); both are zero-phase Butterworth filters. *To Audio* sends the curve of every new record to the Audio widget (*Send now* once). With the simulator the widget shows controls for depth, deviation, phase deviation and modulation frequency of the simulated carrier. Accuracy against synthetic signals (record of 4064 samples, 30 dB signal to noise, tests in `tests/media_tests.js`): carrier **within 1 %**, modulation frequency **within 1 %**, AM depth **within 2 percentage points** (up to 100 %), FM deviation **within 5 %**, PM deviation **within 5 %**, signal to noise **within 2 dB**; down to 25 dB signal to noise the same limits hold, at 15 dB the AM depth is within 5 points. The sample rate must be well above the carrier (five samples per carrier period or more) and the record must hold at least three periods of the modulation. A frequency *or* phase modulated carrier cannot be told apart from one record (a phase deviation is a frequency deviation seen through an integrator): both are shown.

**Video** (Add widget > Media > Video). Analog composite video, PAL (625 lines, 15625 Hz) and NTSC (525 lines, 15734 Hz), luma only. It finds the sync tip, the blanking level and the white level from the record, the sync pulses (normal 4.7 us, equalising, broad), the line frequency (least squares over all pulses, which all lie on a grid of half lines) and decides the norm by it (*Norm: auto*; **within 0.5 %** is the test limit, the simulator is within 0.01 %). The field sync (broad pulses with equalising pulses before and after, 5 + 5 + 5 for PAL, 6 + 6 + 6 for NTSC) gives the field (A or B, by the half-line phase of the interlace) and the numbers of the lines inside the field. **Line view**: one line as a curve with levels in IRE (NTSC) or percent of white (PAL), calibrated by the measured sync amplitude (40 IRE, 42.9 %), with the sync, burst and picture parts marked, sync amplitude, blanking, sync tip, white level and whether the **colour burst** (4.43 / 3.58 MHz) is present (only the presence, no colour decoding; needs 4 or more samples in the burst, so a time base of 100 us/div or faster). **Slow scan**: the lines of many records are put together to a grey picture (rows from the line number, interlaced fields, 160 to 640 pixels a line) with "Lines captured x of 625 (PAL)", the picture lines found, the coverage in percent, the number of records with numbered lines and the age of every line (older lines are paler, 10 s to 10 min until 25 %). **A line can only be numbered when the field sync is in the same record** (a few percent of the records) or when the trigger point of the record is on a known line: sources for the numbers are *field sync* (the lines near the field sync only, the middle of the picture stays empty), *sim line trigger* (the simulator imitates a scope whose video line trigger is stepped through the lines; the whole picture fills in a few dozen records) and *manual* (you say which line the trigger point is on; a real scope needs a video trigger or a pulse trigger on the broad sync pulse with a stepped trigger delay for this: **[open]**, the link commands do not carry it yet). The sample period must be 1 us or less (the 2.3 us equalising pulses), and the noise below about 8 % of the sync amplitude (3 counts at a 37 count sync: 20 of 20 records recognised; 5 counts: 17 or more).

Simulator sources for these widgets: **AM / FM / PM** (100 kHz carrier, 1 kHz modulation, 50 % depth, 5 kHz deviation, 1 rad; CH2 the modulating signal), **audible chord** 440 / 550 / 660 Hz (50 kHz sampling), **speech-like AM** (25 kHz carrier, a voiced sound with two formants whose vowel moves on with every record), **PAL and NTSC test pictures** (grey staircase, gradient, a moving block; sync 4.7 us, burst, field sync with equalising pulses, interlace, edge trigger on any sync pulse; CH2 the composite sync) and the two **simulated line trigger** variants of them. Both channels always share one clock.

![Video widget: one PAL line with the staircase, sync and burst marked](../docs/hero/web_video_line.png)

![Video widget: slow scan of the PAL test picture, 100 % of the picture lines captured](../docs/hero/web_video_scan.png)

![Demodulator: FM carrier with the demodulated frequency curve](../docs/hero/web_demod.png)

#### Spectrum

FFT 512 to 4096, six windows, dB or linear, log axis, span, peak table, harmonic markers (3 to 20 harmonics with level and dBc), THD / SNR / SINAD. *View*: Spectrum, **Waterfall** (the last 32 to 256 spectra as rows, colour map heat, viridis-like or grey, a click shows time, frequency and level) or both. Averaging: power average, exponential, max hold, min / max envelope. **CSV** saves the spectrum.

#### Record and replay

Records every live record while you record (up to 2000 records or 6 hours) and saves it as `*.opentrace-session.json`, format `opentrace-session/1`: header (created, app, source, simulator flag, settings, notes) and per record the time offset in ms, the sequence number, a status subset (time base, sample period, trigger, state, vertical scale) and both channels as base64 of the Int8 samples. Loading checks the format and the 4064-sample size, drops damaged records and reports them, flags a newer format and refuses files over 40 MB. Play, pause, step, speed 0.25x to 8x, loop and the seek slider feed the stored records back as ordinary records, so **every widget shows them**; *Back to live* restarts the live loop.

#### Export

Every window has an export button in its title bar (PNG, SVG and the widget's own data). The toolbar menu **Export** adds the whole workspace as PNG or SVG, the CSV of the shown record (`index, t_s` re. trigger, `ch1_counts, ch1_V, ch2_counts, ch2_V`), the JSON `opentrace-record/1` with measurements, the WAV of a channel (16 bit PCM, mono or stereo, 8 to 96 kHz; *real frequencies* resamples a signal in the audio range to the WAV rate, *slowed down* plays the samples as they are) and the **report page**: one self-contained HTML file with settings, measurements of both channels, a screenshot of each visible widget and your notes. Pictures are drawn from the window's DOM and canvases into an SVG `foreignObject`; the canvas stays untainted in Chrome.

#### Setups

A setup holds only the guarded CONFIG fields (`tb, slope, level, auto, trigType, pulseNeg, pulseWhen, pulseNs`) under the name you give; stored in the browser (`opentrace.setups`), exported and imported as `opentrace-setups/1` (every entry is validated with the ranges of the CONFIG guard). *Save current* reads the fields from STATUS; *Apply* sends them with the guarded CONFIG command (disabled with the reason shown while the scope is not connected or control is not enabled). A / B slots are kept in memory. RUN / STOP, the vertical stage and registers are never part of a setup.

#### AI panel and agent port

Explains the state in plain words, live and throttled, from STATUS and the shown record: time base, what the trigger waits for, level in counts and volts, the vertical scale, the measurements, session statistics, and cautions (forced record without trigger, clipped channel, too small a swing, unknown frequency); the same logic as `explain_state` of the MCP server where it makes sense in the browser. The page installs `window.opentraceAgent` for an agent that drives the page: reads (`explainState()`, `getStatus()`, `measure(1|2|'both')`, `capture()`) always work; changes (`setTimebase(tb)`, `setTrigger({...})`, `setMode('run'|'stop'|'single')`) only when you tick *Allow agent control* in the panel (off at every page load) **and** *Enable control* in the Control widget. Every call goes through the same guarded link as your clicks; in the **Status / Link** log the agent's lines carry an `agent` badge (and `[agent]` in the saved text), refused calls are listed too, and *Agent only* filters the log. There is no message bridge.

### Files

```
index.html, favicon.svg, css/style.css, css/bus.css, css/analysis.css, css/session.css, css/vertical.css, css/pairing.css
js/app.js        page glue: connection, tabs, diagnosis, report          js/hub.js        data hub: acquisition loop, records, held record, control, link log
js/workbench.js  toolbar, menus, shortcuts, theme, persistence           js/workspace.js  window manager (move, resize, snap, stack, keyboard, export button)
js/geom.js       snapping, move, resize, free spot (pure)                js/layout.js     layout format, validation, presets (pure)
js/frames.js     time base table, scale, frame model (pure)              js/dsp.js        FFT, windows, peaks, THD, measurements, statistics (pure)
js/bus/          sigprep.js (levels, edges, bit time), uart.js (UART, Modbus, LIN), can.js (CAN, CAN FD), i2cspi.js, misc.js (DMX512, WS2812, 1-Wire),
                 detect.js (recognition), model.js (table, filter, statistics, ID table, universe, CSV / JSON / VCD), common.js   (all pure)
js/analysis/     histsearch.js, trendbuf.js, events.js, eye.js, mathexpr.js, specutil.js   (pure)
js/histstore.js  history of the last N records       js/session.js  session format, recorder, player       js/export.js  CSV, WAV, report, PNG / SVG
js/setups.js     named setups                        js/explain.js  plain-words state                       js/agent.js   agent port
js/widgets/      scope, control, measure, cursors, spectrum, histogram, status, busdec (+ busviews), history, trend, events, xy, eye, mathch, session, setups, ai, index.js (registry)
js/frame.js, js/usb.js (WebUSB transport), js/protocol.js (commands, the two still-refused exceptions, CONFIG, decoding), js/sim.js and js/simsources.js (simulated scope and its signal sources)
js/diag.js, js/report.js, js/variant.js, js/redact.js, js/ticket.js, js/errors.js, js/ui.js
js/pairing.js    pairing with the shell lock of otd: PAIR / AUTH frames, token store, state machine, GatedLink (no DOM)   js/pairingui.js  the Pairing section (Install tab, Diagnosis tab, widget)
js/simpair.js    the lock as the simulator and the install mock answer it (one class for both)
js/installui.js  Install tab (DOM glue only)          js/install/      installer protocol and state machine (see "Install over WebUSB" below), no DOM, tested against web/tests/install_mock.js
udev/            Linux rule
tests/           node web/tests/run.mjs [part of a test name]  or  tests/index.html in a browser; crosscheck.py (Python library as reference), serve_nocache.py, shots.sh, cdpshot.mjs, install_mock.js / install_tests.js (installer chaos tests), pairing_tests.js
```

A new widget is one module that exports `{label, units, minW, minH, create(ctx)}` and an entry in `js/widgets/index.js`; `ctx` gives its settings object (saved with the layout), the hub events and `changed()`. Hub events: `record` (every new record, live or replayed), `frame` (the record the views show; `f.shown` marks a held record that must not be accumulated), `held`, `jump` (scroll the scope views), `mark` (mark a range there), `status`, `conn`, `cursors`, `log`, `mode`.

## Tests

`node web/tests/run.mjs` (no dependencies), or serve the folder and open `/tests/index.html`. They cover the frame bytes of `tools/tests/test_framing.py`, parsing, the guard (the two still-refused exceptions, the pass-through of everything else) and the CONFIG payload layout, the transport against the simulator
(kick, lost and corrupted replies, pacing, serialization), error texts, redaction, report shape and the ticket, and for the workbench: snapping, move and resize geometry, layout serialization and import, presets, FFT, windows, peaks, THD / SNR / SINAD,
the measurement functions, the time base table, CONFIG through the link into the simulator, the simulator sources and the data hub. Phase 2 adds:

* **Bus decoders** (`tests/bus_tests.js`): signal preparation; UART with a parity error, I2C with an unacknowledged address, SPI, CAN (stuffing, ACK, a wrong CRC), CAN FD (both CRC lengths, a wrong CRC), LIN (checksum error), Modbus (CRC-16 vectors, a wrong CRC), DMX512, WS2812 (colour orders, RGBW), 1-Wire (CRC-8); recognition of every simulator source and of no bus on a sine or square wave; stability against noise; the packet table, filter and search terms, statistics, the CAN ID table, the DMX universe, terminal lines, CSV, JSON and VCD (parsed back).
* **Analysis** (`tests/analysis_tests.js`): history search (glitch, runt, frequency, text), trend ring buffer and CSV, event detection, eye folding, the expression parser and evaluator (including injection strings); **sessions and export** (`tests/session_tests.js`): the session format round trip, damaged and oversized files, recorder, player with a fake clock, CSV, WAV, report page, setups through the guarded link; **AI and spectrum** (`tests/ai_tests.js`): explanation texts, agent port permissions, link log origin, waterfall and averaging helpers.
* **Media** (`tests/media_tests.js`): the audio processing (the limiter never lets a sample above its limit, crossfade and loop without a jump, resampling factor and anti-aliasing, time expansion and heterodyne pitch, WAV bytes), the demodulator against synthetic AM, FM and PM signals (tolerances above, noise from 40 to 15 dB, 8 bit quantisation, other carriers and sample rates), the simulator's video test pictures (timing, norm and line frequency, levels in IRE / percent, burst, field sync and line numbers for every trigger position, line trigger hint) and the slow scan (the test picture is reconstructed, coverage and counts are reported, age shading).
* **Against the Python library:** `python3 web/tests/crosscheck.py` (from `publish/`; needs node and numpy) decodes the simulator records with both and compares UART text, CAN frames, I2C transactions, SPI bursts, DMX slots, WS2812 pixels and 1-Wire bytes.

* **Pairing** (`tests/pairing_tests.js`): the AUTH, PAIR_REQUEST, STATUS, INFO, LIST and REVOKE frames against the examples of host_api.md section 11 (head S for the file read, the 17 byte minimum, the refusal replies), the token store (memory, an IndexedDB double, a failing backend), the redaction of tokens in every spelling, the state machine against a simulated scope with a fake clock (allowed, denied, timed out, locked out after three, list full, file not writable, no random source, busy, cancel, a repeated request), the `GatedLink` over the real `UsbLink`, the installer against the gated mock (pairing in the middle of an update, denied, timed out, revoked during the run, token lost, the first installation on the vendor program untouched) and the diagnosis without a token.

The window manager and the widgets (DOM and canvas) are checked by hand and by the screenshots (`sh tests/shots.sh`, headless Chrome, 1600 x 1000), not by unit tests.

## Limits: not verified on the real scope

WebUSB claim of the interface on Linux (with the rule) and Windows (with WinUSB), `transferIn` behaviour with the 512-byte endpoint and the kick frame, timing at 100 ms spacing in the browser, the descriptor values
(interface class, endpoints) seen by Chrome, and whether Chrome's protected-interface-class list blocks the interface.

Also not run against the real scope: the CONFIG command from the browser (it is the same command the Python tools and the MCP server send, which was run on the device), reading the vertical stage block of STATUS (offset 272), the record rate of the live view over WebUSB, and the **HISTORY reads** (op 0, 2, 3: the Python library `scope.history_*` was run on the device; the browser version only against the simulator). The widgets, the window manager and the analysis run on simulated data only; the bus decoders were cross-checked with the Python library on simulated records, not on signals of real buses. Known limits of the analysis: a record rarely holds a whole message (decoders say so), a CAN FD frame needs about 4 samples per data-phase bit, the browser history has no V/div of its own (fetched records use the vertical scale of the live view), and the Trend log runs only while the page is open.

Audio, Demodulator and Video were run on simulated records and synthetic signals only **[open]**: how a real carrier, a real video source (levels, ringing, a clamp, the vertical scale of the front end) and the real record rate behave, whether the sound card sounds right with real signals, and the **line trigger** for the slow scan (the scope's video trigger or a stepped trigger delay is not part of the link commands the page sends). In the simulator the vertical scale of the front end differs from the nominal by about 9 %; all video levels are therefore taken relative to the measured sync amplitude.

## Pairing in the browser

**What it is for.** An `otd` with the shell lock refuses the shell, file transfers, RAW and quit to every client that has not been allowed once. In this app that matters for two things: the **installer** (an *update* of an installed OpenTrace writes files and runs commands on the scope) and the **full diagnosis** (system files are read through the shell). The first installation on a scope that still runs the original program is not affected: that program's own shell is open and `otd` does not exist yet. Measuring, trigger, the vertical stage and everything else of the Workbench never needed it.

![The Pairing section of the Install tab: the question, the blinking key, the time left](../docs/hero/web_pairing.png)

**The section "Pairing"** is in the **Install** tab, in the **Diagnosis** tab and as the widget **Pairing** (Add widget > Session). It shows `paired` or `not paired` (or `not needed`: the scope runs the original program or an OpenTrace without the lock), a field **Name shown on the scope** (1 to 24 plain characters, preset to the browser, e.g. `OpenTrace Chrome Linux`; it tells you on the scope which program asks, it is not a proof), the button **Pair this browser**, the programs the scope trusts (name and age; `age unknown` where the scope's clock is not set) and **Revoke this browser**.

**How it goes.** Click **Pair this browser**. The page shows **Press the blinking MATH key on the scope** with a bar for the 30 seconds the scope waits, and the scope shows a large question with the name and blinks its MATH key (any other key denies; the key is ignored in the first 0.7 s). Press it; the page says `Paired`, and the scope never asks this browser again. The installer and the diagnosis ask for it themselves when they need it: *Install / Update* on an installed `otd` stops at its first shell command, shows the question, and **goes on** after the key press (pairing in the middle of an update); *Check* and the diagnosis never ask by themselves. Without a token the diagnosis still makes a report and leaves the shell fields out with `shell is locked: pair for the full report`, marks the self test `read_file` as not applicable, says so in a note, and the report tab offers **Pair this browser and run again**.

**What goes wrong, and what the page says to do:**

| Situation | What you see |
|---|---|
| another key pressed | *The scope said no*: press the blinking MATH key next time; three refused or unanswered questions in a row stop the scope's questions for 5 minutes |
| nobody pressed it in 30 s | *Nobody pressed the key at the scope in time*: go to the scope, look for the question, click again |
| three unanswered in a row | *The scope is not asking right now (locked out)* with the wait of about 5 minutes; browsers that are already paired are not affected |
| the list is full (8) | *The scope has no room for another browser*: REVOKE ALL on the System page at the scope, or revoke one from a paired browser or PC |
| the scope cannot write its pairing file | *The scope cannot save the pairing* (it fails closed): power-cycle it |
| no random source on the scope | *The scope has no random source* (urandom unavailable): power-cycle, report it |
| another question is on the screen or one was asked within 10 s | *busy*: wait, or answer / deny the one on the screen |
| the token was revoked at the scope while the page ran | the next command notices, the old token is dropped, the question comes again and the run continues |
| the browser lost the token (storage cleared) | the same: it asks again (the scope keeps the old entry until it is revoked) |

**Privacy: where the token lives.** The token is 128 random bits that the scope made for this browser. It is kept **only in this browser**, in the IndexedDB of this page's **origin** (`https://host` or `http://localhost:port`), **per scope** (keyed by the device id the scope makes up, which is not a secret and not the serial number). Another origin (another page, another port, another host) has its own, empty store and cannot read it; that separation is the browser's, and it is the reason there is no `localStorage` copy and no global variable. The token goes **only** to the scope, inside an AUTH frame. It never appears in the page's text, the link log, the step log, an error message, a report, a ticket or a support text: every token is also registered with `js/redact.js`, which scrubs it from any text it redacts (hex, spaced, with colons and base64), and a line that mentions a token is dropped. If the browser offers no storage (a private window, storage blocked) the pairing lasts until the page is closed and the section says so. **Revoke this browser** removes the entry on the scope and the token here; **Revoke all** exists only at the scope (System page, confirmed with the blinking key). Clearing the site data of the page forgets the token here only: pair again, and revoke the old entry at the scope if you wish.

**In the code.** `js/pairing.js` (no DOM): `Pairing` (request, status every 500 ms, info, list, revoke), `TokenStore` (`IdbBackend`, memory fallback), `GatedLink` (a locked command goes out plain first; when the scope refuses it, the stored token is used and the command repeats inside `AUTH`; no token: `ensurePaired()` or `NotAuthorizedError`; a refusal is only believed after the scope confirmed the token invalid, because a reply one request late can be the refusal of an earlier request), `explainPairingError()`. The simulator (`?sim=1`) locks its shell like `otd`; its section has buttons for the key at the scope and a list of faults; `?simpair=0` switches the lock off, `?simpair=allow|deny|timeout|manual` chooses what the simulated user does. The Install tab's mock (`?installsim=otd&pairing=manual|allow|deny|timeout&installfiles=1`, verification only) does the same.

**Not verified on the real scope [open]:** the whole flow was run against the simulator, the install mock and the C code in its host build (`tools/tests/test_otd_pair.py`); the key press at the real panel, the blinking LED and the timing over the real USB link (replies one request late) were not tried.

## Install over WebUSB

The **Install** tab (`js/installui.js`, protocol and state machine in `js/install/`) puts OpenTrace on the scope straight from the browser: `otd`, `otdog`,
the boot script and the UI assets, the same md5-verified path as the command-line installer (`python3 tools/install.py`, see
[`docs/INSTALL.md`](../docs/INSTALL.md), which stays the primary, more-tested way until the web path has been run on the real scope).
It is its own tab, not a widget in the workspace: installing changes the scope's flash, which no other feature of this app does, so it is never a window you can
drag away or lose track of, and it uses its own USB connection (separate from the Workbench tab's "Connect scope" / simulator - only one program can hold the
USB interface at a time).

**Why the correctness has to sit entirely in this page.** Everywhere else in this app, the firmware (`target/otd`) is the real enforcement point (see "Safety
model" above): a bad command is simply refused or answered with a reason code, no matter who sent it. Installing is different. Writing a file to `/own/otd` or
replacing `/dso/run.sh` happens *before* OpenTrace's own checks exist to run, through the base system's shell and the small file-upload command of `ownd`/`otd`
(`target/ownd.c`) - there is no equivalent of `hw_reg_allowed()` or the relay budget guarding those paths. So `js/install/*.js` is a faithful, hand-kept port of
`tools/install.py` / `tools/takeover.py` / `tools/ownd_client.py`: the same state machine, the same fixed shell-command templates (built only from the constants
in `js/install/manifest.js`, never from free text), the same atomic `<name>.new` + md5 check + `mv` for every file.

**Which scope is this? (Experimental)** Before the first write, `identify()` in `js/install/stateMachine.js` reads the scope with a fixed list of read-only commands
(`js/install/profile.js`, a port of `tools/opentrace/profile.py`; the profiles are `profiles/*.json` as `js/install/profiles_data.js`, generated by
`tools/gen_profiles_js.py`) and compares it with the profiles. No match: `runInstall()` throws `unknown-model`, nothing was written, the original program keeps
running; the page offers "Install anyway" only for a known board with an unknown variant (the firmware then runs read-only), never for an unknown board.
`putVerified()` and `installBoot()` refuse without a successful identification. Tests: `web/tests/profile_tests.js` (the same cases as
`tools/tests/test_profile.py`, in every device state) and the mock `web/tests/install_mock.js` (`model` option).

**Safety invariants (tested in `web/tests/install_tests.js`, the Python originals in `tools/tests/test_install.py`):**

- every file is written to `<remote>.new` first, its md5 is checked against the device's own `md5sum`, and only then is it renamed onto the final name in one
  shell call (`chmod ...; mv ...; sync`); a transfer that breaks (connection drop, a corrupted chunk) never leaves a half-written file at the final name;
- `/dso/run.sh` is only ever replaced after `/dso/run.sh.orig` has been copied **and** read back identical; an existing `/dso/run.sh.orig` is never overwritten;
  an unrecognised `run.sh` is refused (the page offers no "force" override - use `python3 tools/install.py --install-boot --force` for that, after
  checking it yourself);
- `/own/disable` is never created or removed by this page at all (there is no "autostart" toggle, unlike `tools/install.py --disable`);
- a running `otd` is never killed by the installer; only `boot.sh` decides what starts at the next boot, so an updated `otd` binary simply waits for the next
  power-cycle, exactly as the command-line tool documents.

**What happens on an error.** Every shell request, file transfer and status check is one entry in the live step log (name, the command in short form, result,
duration), not a spinner; the first failing step stops everything after it. The page then re-reads the device (a fresh, read-only `Check`) to report the last
confirmed state and whether the way back (`run.sh.orig`, what the next boot does) is still intact, and shows a concrete next action (for example: "ownd did not
come up within the wait: power-cycle the scope and run Check again", or a pointer to the udev rule / Zadig for a USB claim conflict, reusing `js/errors.js`).
Closing the tab or navigating away while an operation is running asks for confirmation first (`beforeunload`); because of the atomic write pattern above, even
an uncontrolled close during a transfer never leaves a broken file at a final name.

**Install boot chain** (replacing `/dso/run.sh`) is a second action with its own separate confirmation dialog, worded the same way as
`python3 tools/install.py --install-boot` on the command line. **Uninstall** restores `/dso/run.sh` from `/dso/run.sh.orig` (optional `--purge` to also remove
this project's files in `/own`) and also asks for confirmation first.

**Pairing.** An update of an installed `otd` needs this browser to be paired (section above): every shell and file command of the installer goes through the `GatedLink`, so the first refusal of the scope shows the question and the run goes on after the key press, and a token that is revoked during the run is asked for again. The *first installation* on the original program is untouched (no token, no PAIR frame, the slow shell as before); once the new `otd` runs, its first shell command asks once. *Check* never asks: on a locked `otd` it says what runs and that the shell is locked for this browser.

**Chaos tests, not just the happy path** (`web/tests/install_mock.js` is a JS mock of the installer-relevant subset of the link protocol - echo, the shell
commands this module actually sends, and the file-upload command - driven by the real `UsbLink`, no WebSocket bridge needed): the original program running end to
end through handover to `otd`, the bridge (`ownd`) already running, `otd` running an old binary (never killed, updated binary waits for the next boot), `otd`
already current (nothing re-uploaded), a stray `.new` file left from an earlier interrupted attempt (overwritten safely, never read as final), a self-healing
corrupted transfer (retries, as `tools/ownd_client.write_file` does) and a permanently corrupted one (fails outright, final name untouched), a USB claim
conflict, a connection drop during the slow bridge upload, during the fast upload, and during the handover itself (ownd never actually starts: a clear timeout,
not a hang), a completely silent device, and an unparseable `ps()` reply (reported as "unknown", never guessed at); with the shell lock (`tests/pairing_tests.js`, the mock locks while `otd` runs): locked without a token, pairing in the middle of an update, denied, timed out, revoked during the run (with and without a second allow), the token lost, the vendor program and the bridge never locked.

**Not verified on the real scope** (like the rest of this app, see "Limits" above): every scenario above was only run against the JS mock device; the exact
shell templates and the file-upload command (0x50) are ports of the Python tools that **were** run on the device (see `docs/INSTALL.md`, "Installer test on the
device"), but the web port of them has not been. This path should not be recommended until a real install over WebUSB has been run and reviewed.

## Caching

Served copies are version-stamped by `tools/stamp_web.py` (version = `VERSION` plus a hash over all files): stylesheets, the entry module and, through an import map, every module get `?v=<version>`, so a changed file is always fetched again. The page itself (`index.html`) is not versioned: use a server that sends `Cache-Control: no-cache` for it (`python3 web/tests/serve_nocache.py`, GitHub Pages does), otherwise a browser may keep showing an older page until a hard reload (Ctrl+Shift+R). The running version is shown in the page (`app-version`).

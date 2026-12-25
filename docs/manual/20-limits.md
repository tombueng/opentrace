# 20. Limits and known state

## Purpose

An honest page: what was tested on what, what was only run in simulation, what is missing, and what can hurt. Backlog: [roadmap.md](../roadmap.md).

## Tested on one DSO5072P

* **A unit that does not match its profile is not written to (Experimental):** `otd` and the installer compare the scope with the device profile of the DSO5072P (board, kernel, software version, display and further identification). Another variant runs read-only, an unknown board is not touched at all, and the boot script leaves the original program running ([CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md)). This protection was tested against simulated foreign devices; **it has not been tried on a real scope yet.**
* **One scope, one firmware:** a Hantek DSO5072P with original firmware 3.40.0, with a Linux PC. **Other models and other firmware versions are untested.** Which other scopes could run OpenTrace, and why not: [compatibility.md](../compatibility.md).
* **Signals:** the recognition, decoders and triggers were tested with signals from an ESP32 (two 8-bit DACs, 0 .. 3.3 V) and with a signal generator, **not with real buses**; the amplitude accuracy is tied to the unit's own calibration, not to a reference voltage.

## State by feature

| Feature | Device | Host only | Still open at the scope |
|---|---|---|---|
| Boot chain, fallback marker, watchdog, installer | yes ([chapter 1](01-install.md)) | | three-unhealthy-starts rule and a crash loop of `otd` (logic only) |
| Acquisition, time base 2 us/div .. 40 ms/div, edge, pulse, overtime trigger | yes | | slope, video, alternate trigger |
| Vertical stage through the gated writer (`novendor` boot) | yes (acceptance 53 / 53) | | the physical VOLTS/DIV and position knobs; range walk and AC with a known signal |
| Cards, spread, 14 measurements (3 default ones) | yes | the other 11 | |
| Cursors, histogram, spectrum popup | | yes | |
| Peak table and THD | yes (over the link) | the popup | |
| Measurement log | yes | | |
| Annotations, separation, `F1 > TOUR` badge, welcome tip | yes (look and frame rate) | | tour, tips, suggestions with the physical knobs |
| Zoom tour, suggestions, pointer `F0 ->` | | yes | look and feel |
| Signal integrity: measurements, popup, card, toast, tour lens ([chapter 22](22-signal-integrity.md)) | | yes (synthetic signals with known values; the records of a probe session offline) | look on the panel, cost on the ARM, a long run on real signals |
| History ring, search (7 types) | yes (timings) | pins, filters, `Bus data` | |
| Software trigger (glitch) | yes | the other types | |
| Reference curves, mask test | yes | menu pages | |
| DETECT, AUTO HINT | yes | | with real buses |
| Bus view, search, golden bus, node table, DMX grid, WS2812 matrix, UART text | | yes | **a real look at the device**, a real CAN bus |
| Math channel M, filters, trend | | yes | |
| Colour schemes, custom backgrounds | | yes | colours on the real panel |
| Setups A / B, DEFAULT SETUP | | yes | |
| Knob menu (carousel), F-key menus, pins, UI zoom, V0 speed | tested on the device | pixel and logic tests | **the feel with the physical keys and V0** |
| Key LEDs | tested on the device | pulse logic | visibility of the 300 ms pulse |
| Sound | tested on the device (driver) | all patterns | **everything by ear**; direct PWM never run on the device |
| SAVE TO USB (PNG + CSV) | | yes | with a real stick |
| Support report | yes (own unit) | variant on other models | a second model |
| Web app | | its own simulator | the real scope |
| MCP server | | simulator | `--device` |
| Pairing for the shell (question, blinking MATH key, token, `paired.cfg`, menu entries, `opentrace pair`) | | yes (host build, same C code; the press is simulated) | **the press at the real panel, the blinking MATH LED (visibility of 300 ms steps), `/dev/urandom` and the flash write on the device, the scope's clock** |

## How good is the CAN analyser in practice?

An honest answer, because the node table looks more complete than it is:

* **What it sees:** single records of **4064 samples** per channel. At 500 kbit/s with 400 ns per sample that is 1.6 ms (7 to 8 frames of 8 bytes at most), at 125 kbit/s with 1 us per sample 4 ms. Records are **not gapless**: between two records lies time that was not seen (read-out and display take most of it; the view decodes a record about every 80 ms).
* **Counts are lower bounds.** The table counts frames that were seen complete (identifier, control field, end of frame, no stuff or format error, not cut by a record edge) and with a right CRC. Frames in the unseen time are not counted; a `+` after a count says the identifier was counted over a gap. There is **no bus load and no completeness statement**; the number of identifiers is only the number seen.
* **Periods only inside one record.** The period is the shortest interval between two frames of one identifier inside one stretch without a gap. An identifier slower than a record (10 ms, 100 ms, 1 s cycles, which is most of a vehicle bus) shows `-`: there is no period, not a wrong one. Time stamps across records are no help: their jitter (read-out, millisecond range) is larger than the periods of the fast identifiers, and a missed frame would make a double period look like the real one.
* **Stable or varying** is judged from the frames seen: a byte that changes once a minute shows as stable until it changes. The amber diff is against the previous frame *seen* of that identifier, which may be many frames earlier.
* **Not a logger:** no trace over minutes, no filter on the bus, no sending, no error counters of the controllers, no J1939 / UDS / OBD decoding, no DBC signals. For a gapless trace use a CAN interface; the scope view answers "which identifiers are there, which bytes move, is the bus alive and are the frames valid" for a few seconds of look.
* **Where it was tested:** against the **ESP32 bus simulator** and **synthetic frames** (generators and the host simulation: seven identifiers with periods and changing data), including bad CRC, cut frames and gaps. **Never on a real vehicle or ECU bus**: levels, termination, differential probing (CAN_H - CAN_L with two channels is decoded, but was only fed synthetic data), error frames and bus-off behaviour of real controllers, and the load of a real bus are unknown. CAN FD: the CRC is checked against the own generator only.

The same limits apply to the WS2812 matrix (a record shows the LEDs at the start and at the end of a frame only; the middle of a long strip is shown as not seen) and to the DMX grid (a 512 slot frame does not fit one record: the universe is assembled from records that overlap what is known).

## What is not there

* **Analog stage:** only through the `novendor` boot or an armed gate; the original program is still needed for the first 45 s of a normal boot. Not offered: trigger on CH2, probe auto-detection (the probe factor is a setting you choose).
* **Acquisition modes:** no peak detect, no waveform averaging, no infinite persistence, no roll / scan mode (nothing slower than 40 ms/div) and nothing faster than 2 us/div; a record is 4064 samples per channel, 8 bits.
* **Triggers:** no slope, video, alternate or external trigger; the hold-off (100 ns .. 10 s) is a setting but was not tested on a burst signal on the scope **[open]**; glitch, runt and N-edge triggers exist only as software triggers with blind time.
* **Horizontal:** the horizontal position and zoom move and narrow the display window over the 4064 samples that were taken (**[host]**, Experimental, not yet tested on the scope's own screen). Not there: a true trigger delay (more than 2042 samples after the trigger point or more than 2022 before it), a zoom with its own time base and the second window of other scopes.
* **Decoders:** UART, I2C, SPI, CAN, 1-Wire, DMX512, WS2812 / WS2811; LIN, Modbus RTU and CAN FD (host simulation only; the CAN FD CRC is checked against the own generator, not a real capture; LIN and Modbus were not tested on a real transceiver; no Modbus register values, no LIN wake-up / sleep, no CAN FD error frames); **not** IR, MIDI, Modbus ASCII / TCP. WS2812 at 800 kHz cannot be resolved with the ESP32 test source (three samples per bit).
* **Not done:** spectrogram, eye fold for slow serial, SCPI / USB-TMC, sigrok connection, export of references and setups to a USB stick, tolerance band drawn on the screen, ranges and masks in the bus search, several runs in one golden bus, a web-app upload of backgrounds, a network connection (an Ethernet bridge is planned), battery operation.
* **The fan:** not controllable by software; it hangs directly on a regulator of the power board.
* **Estimates:** several ARM costs are estimates, not timings: the spectrum and peak table, the math / filter view (about 1.5 ms), the mask test per record (0.2 to 0.3 ms), the bus view redraw (10 to 25 ms) and the stream alignment.

## Risks you take

* **The USB link has no authentication, except for the shell.** the shell `0x11`, the file read `0x10`, the file write `0x50`, `0x7d` and quit `0x7e` run only for a paired PC ([chapter 17](17-remote.md#pairing-for-shell-access)); the commands with a narrow purpose are open on purpose. While the original program runs, anyone with the cable can still replace the firmware or brick the scope.
* **Pairing limits:** 8 paired PCs; one question in 10 s, 30 s to answer, three unanswered or refused questions in a row lock new questions for 5 minutes; a question is not asked when `/dev/urandom` is missing or `/own/ui/paired.cfg` cannot be written. Borderline commands left open: log read, reference curves, UI key ([host_api.md](../host_api.md#11-shell-access-pairing-link-commands-0x51-pair-and-0x52-auth)). The lock exists in our firmware only; the first installation happens before the lock exists. The web app (diagnostics, installer, dump) does not pair yet **[open]**.
* The USB protocol accepts a frame whose last byte is `0x66` **without checking the checksum** (a wildcard kept for compatibility with existing PC tools); after a lost frame boundary a stray frame can pass.
* The load segment of `otd` is writable and executable and there is no stack protector. Flash writes of the log and settings are rate limited.
* **Installing other software on a device is at your own risk** and may void the warranty ([chapter 1](01-install.md)).
* The analog stage is protected by a whitelist, a gate and a relay rate limit, and the cold start needs the unit's own calibration data stored on the scope; without it `otd` reports the failure on the screen and the front end stays unset.

## Honesty rules the firmware follows

1. A value that cannot be resolved says so (`unresolved`, `no period`, `unsteady`).
2. A test that skips records says so (`checks every 4th record`); dead time and blind time are measured and shown.
3. Hardware constants that depend on conditions are computed from them, not copied from one measurement.
4. Anything not run on the device is marked as such in the documents, including this manual.

## Where the roadmap is

[roadmap.md](../roadmap.md) (priority list and the full backlog).

# OpenTrace roadmap

What works and what was only tested in simulation is listed per feature in [manual chapter 20](manual/20-limits.md). Ratings: effort S = days, M = weeks, L = more.

The implemented features are described in the [manual](manual/README.md). This page lists what is open.

## Next

| # | Item | Effort |
|---|---|---|
| 1 | Check the physical keys, knobs, LEDs and sound at the scope and fix the findings (the feel is only judged in simulation so far) | S |
| 2 | Run the PC-side features against the real scope: MCP server `--device`, web app, measurements of math, filter and ARM cost | S |
| 3 | Measurement limits with pass / fail counts and actions (reuse of the mask actions) | S |
| 4 | Align before compare for references and mask; learn a mask from an envelope of N records | S-M |
| 5 | Remote arbitration and audit trail (announce remote sessions on screen, a panel key takes control back, log every change) | S |
| 6 | Setups, references and screenshots to a USB stick; waveform export (CSV, sigrok session) | S-M |
| 7 | Session report (Markdown / HTML with screenshot, setup, measurements, decode, verdicts) | M |
| 8 | Power-rail card (mean, ripple, hum, switching frequency) | S |
| 9 | SCPI / USB-TMC and a sigrok connection | M |
| 10 | Slope and video trigger tests with known signals | S |

## Later

* Decoders: IR, MIDI, DALI, Manchester (see Decoded views below).
* Setup / hold and serial-match software triggers; spectrogram; eye fold for slow serial; jitter.
* Digital voltmeter readout, data logger, sub-sample frequency counter.
* Frequency-response sweep with the ESP32 generator; golden decode diff between sessions.
* Guard mode for rare faults (learn the normal signal, freeze and pin on deviation); undo for settings; recipes ("analyse a UART") that set probe, range, trigger, decoder and annotations; channel skew; logic-level recognition; noise-source hints from the spectrum.
* Web app, second generation: views of its own, a view builder, compute on the PC, sessions, live sync with the scope.
* Layout mode with user-sized windows.
* Time base faster than 2 us/div and scan mode slower than 40 ms/div; deeper record memory.
* Ethernet bridge (ESP32 in the case) with authentication on the link.
* Support for other models through model profiles ([compatibility](compatibility.md)).

## Decoded views

Open ideas that follow the same line as the CAN node table, the DMX grid and the WS2812 matrix: not only the decoded events, but what they mean. Feasibility is judged against one record of 4064 samples per channel, records that are not gapless, 2 channels, and the fastest usable sampling (about 25 MS/s, 40 ns).

| Idea | What it would show | Feasibility |
|---|---|---|
| PAL / NTSC composite video as a slow-scan picture | sync detection (sync tip, back porch, burst), line count by the field sync (broad pulses), a luma picture assembled from many records | **Hard (L).** A line is 64 us (PAL) / 63.6 us (NTSC); luma up to 5 MHz needs about 10 MS/s, a colour burst (4.43 / 3.58 MHz) about 20 MS/s. One record at 40 ns is 162 us: 2.5 lines, so a field (312 lines) needs 125 records at the very least. The problem is the line number: records are not gapless and their time stamps jitter by milliseconds (a line is 64 us), so the number of a line is known only for records that contain the field sync. Ways: (1) a **line view** (S): sync amplitude, line length (PAL / NTSC, 50 / 60 Hz), burst present, luma level of the line, no picture; (2) a **mosaic** (M): rows of unknown line number from the records that contain a field sync, placed by the distance to it; (3) a real picture needs a trigger on a chosen line (video trigger plus hold-off, not available in the FPGA registers known so far) so that one record equals one line number: 312 records per picture, about 30 s per field at 10 records per second. The colour carrier comes last and needs the full 20 MS/s. |
| IR remote control (NEC, RC5) | protocol, address, command, repeat, bits as timing | **Easy (S-M).** Needs the receiver module output (demodulated, idle high), not the 38 kHz carrier: a NEC frame is 67 ms, a record at 20 us is 81 ms, so one frame per record; RC5 (14 bits, 889 us half bit) fits easily. A raw carrier would need 5 us per sample and covers only 20 ms. Recognition by the 9 ms + 4.5 ms leader. |
| Servo / PWM decoding | pulse width in us, position in degrees, period and refresh rate, jitter | **Easy (S).** 1 .. 2 ms every 20 ms: four pulses per record at 20 us per sample; the measurement of pulse width and period already exists, the view adds the interpretation (endpoints 1.0 / 1.5 / 2.0 ms, ESC and servo) and a table per channel. |
| MIDI | note on / off with note names, channel, velocity, controller, program change, running status | **Easy (S).** 31250 Bd 8N1 is a UART; a record at 4 us holds 16 ms (about 50 bytes). Needs the opto-coupler output (the loop is a 5 mA current loop, not a voltage). Interpretation only: a status byte table. |
| PS/2 keyboard and mouse | scan codes (set 2) with key names, make / break, host commands, mouse packets, parity | **Easy to medium (S-M).** Clock 10 .. 16 kHz, data read on the falling edge, 11-bit frames with odd parity: an SPI-like decoder on CLK + DATA with a key table. Needs both channels (clock and data), so no second signal at the same time. |
| I2C sensors with register interpretation | `0x48` write `0x00`, read 2 bytes -> "temperature 23.4 C (TMP102 / LM75?)" | **Medium (M).** A table of well-known devices (address, register pointer, format) per sensor family: TMP102 / LM75, DS3231, MPU6050, BME280, SSD1306, ADS1115. The guess must be marked as a guess (an address does not identify a chip); needs the register pointer write and the read in one transaction, which a gap between records can split. Grows with every device added. |
| 1-Wire DS18B20 temperature | scratchpad: temperature in C, resolution, alarm limits, **CRC-8 of the scratchpad checked** | **Easy (S).** ROM and function commands are decoded already; after `0xBE` nine bytes follow: LSB / MSB as signed value / 16, configuration byte for the resolution, Dallas CRC-8 over the first eight bytes (a real check, unlike a table guess). The read slots of a master that polls fast fit one record. |
| SPI flash commands | `0x9F` JEDEC ID with manufacturer, `0x03` read with 24-bit address, `0x02` program, `0x20` erase, `0x05` status | **Easy (S) for the command, limited for the answer.** The scope has two channels: clock + MOSI shows the command and address, the answer on MISO needs a third channel; with CLK + MISO the command is missing. A mode "command from MOSI, data from MISO" would have to alternate records. Command names and addresses are cheap; interpretation of the JEDEC ID needs a manufacturer table. |
| Modbus register table | per slave: register, last value, change in colour, rate | **Medium (M).** The same method as the CAN node table, but a response has no register address: it is known only from the request before it (function 3 / 4: start, count), so only request-response pairs that were seen together can be tabled, and a gap between two records loses the pair. Values as 16 bit, 32 bit and float guesses must be marked as guesses. |

## Rejected

* Hardware glitch, runt and N-edge triggers: not available in the FPGA, so they stay software triggers with blind time.
* Fan control in software: the fan hangs on a regulator of the power board.


Browser app: the full plan (widget workspace, analysis widgets, control, export) is in [`webapp_roadmap.md`](webapp_roadmap.md).

## Ideas that need a different acquisition path

- **Streaming acquisition** (gapless data): audio and radio listening, real-time composite video decoding (every line of every frame), continuous bus capture. The scope captures records of 4064 samples with a dead time between them, so these ideas need a different programmable-logic design that streams samples. This is a long project with hardware risk; it starts with the analysis of how the logic is configured and what the board allows.

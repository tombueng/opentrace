# End-to-end display tests (Experimental)

The firmware's own numbers are not trusted here. A **judge** reads only the pixels of the 800 x 480 screen picture of the PC simulation (`otd_host`), finds the
grid, the traces, the markers, the cards and the text by itself and compares them with three things: the **truth of the signal** that was fed in (from its
specification), what the **trace measures in divisions**, and what the **screen prints**. Any difference beyond the rounding of the last digit fails the test.

Everything runs on the simulator (`python3 -m pytest tools/tests/test_e2e_*.py`); nothing touches a scope. Pictures of every case are left in `tools/work/e2e/shots/`.

## The judge (`tools/e2e/`)

| Module | What it does |
|---|---|
| `textread.py` | Text recognition from the font atlas: every glyph of every font is correlated against the ink of a region, a dynamic programme picks the chain that explains most of it (several fonts on one baseline, stacked lines by peeling, text on chips with a local background). Also `find_text` / `confirm` (is exactly this string there, and not a one-character variation of it in the same place?) and a measure of text running into text. |
| `displayjudge.py` | `Screen`: frame and grid found from the dots, channel colours from the badges, traces by colour, zero / trigger markers, cards, bottom strip, menus (tiles), overlays; trace statistics (height, repetition rate, edges, high time) in divisions. |
| `synth.py` | Pictures painted on purpose, to test the judge itself. |
| `truth.py` | What a simulated source is (`sine:f:amp:off`: one count = 40 mV at probe 10x, 25 counts per division). |

`test_e2e_judge_selftest.py` proves the judge: it reads painted text, measures painted traces, notices a picture that lies (20 % more height, a changed digit,
a neighbouring digit at the same place), flags text on text and stays quiet for clean text.

## Feature matrix

| Feature | Test file | What is checked against what |
|---|---|---|
| Grid, scales, bottom strip | `test_e2e_basic` | 16 x 8 divisions of 40 x 50 px; V/div, time/div, sample rate, trigger level text; trace height and cycles per division vs the source |
| Time base (13 settings) | `test_e2e_scales` | time/div and sample rate text vs the time base table; 0.8 cycles per division measured on the trace; no text collision in the strip |
| Duty cycle | `test_e2e_scales` | high time of 25 / 50 / 75 % PWM measured on the trace |
| Voltage ranges (all 11), probes | `test_e2e_vertical` | V/div text vs range; a source of 4 divisions fills 4 divisions at every range; probe renames the scale, not the trace; PK-PK card = divisions x V/div |
| Measurement cards (all 14) | `test_e2e_cards` | FREQ, PK-PK, PERIOD, DUTY, PULSE +/-, MEAN, RMS, MIN, MAX vs the truth of sine and PWM sources |
| Edge trigger | `test_e2e_trigger` | trigger marker at the centre, level marker, level text, slope icon, and the trace crossing the level at the marker (within the simulated comparator hysteresis) |
| Horizontal position, zoom | `test_e2e_horizontal` | marker x, trace phase and the `x4 +24.0 us` text vs the set position; zoom keeps the picture of a signal that is 2^zoom faster |
| Math M (add, subtract) | `test_e2e_math` | M trace = CH1 +/- CH2, column by column, read from the three traces on the same screen |
| Spectrum popup | `test_e2e_spectrum` | printed peak frequencies and the bar positions vs the source frequencies (within 0.15 bin) |
| Levels popup (histogram) | `test_e2e_popups` | digital high / low level and DC level vs the source levels |
| KEY FACT / signal quality | `test_e2e_insight` | frequency, shape and size claims for sine, square, PWM, two channels, noise rms |
| Cursors | `test_e2e_cursors` | position of the dotted T1 / T2 / V1 / V2 lines vs dt, 1/dt, V1, V2, T1, T2 on the card |
| Invert, channel off, vertical position | `test_e2e_channels` | inverted trace = negated trace; no trace of an off channel; marker and trace move together |
| Colour schemes (4) | `test_e2e_channels` | one colour per channel on trace, badge, card accent and zero marker |
| Run state | `test_e2e_channels` | pill colour and word, state word beside it |
| Menus (19 pages) | `test_e2e_menus` | every label of the manual present; every tile legible, none clipped, no label touching its F tag |
| Bus view: I2C, UART, CAN, SPI, 1-Wire, DMX512, WS2812 | `test_e2e_bus` | decoded bytes / frames / levels / LED colours of a synthetic record with known payload; cards beside the view stay intact |
| Persistence, reference | `test_e2e_layers` | fainter copies behind a changing signal; a stored reference stays when the signal changes |
| Pulse / overtime trigger panel | `test_e2e_trigger_types` | type, condition and time on the trigger panel vs the ones set (and not their neighbours) |
| Setups A / B | `test_e2e_trigger_types` | loading A and B puts the saved time base back on the screen |
| Mask test | `test_e2e_mask` | verdict follows the signal; pass / fail counts add up to the percentage |
| History browser | `test_e2e_history` | counter in the top bar; 400 records back shows the larger signal of before |
| Trend popup | `test_e2e_popups` | min / max / avg of a frequency that doubled |
| Web workbench (headless Chrome) | `test_e2e_web` | sine and square: card, canvas pixels and the waveform's own truth agree; bus decoder text for UART, I2C, CAN vs the known payload |

Not covered by an end-to-end case yet: software triggers on the screen, the signal-integrity popup, UI zoom (the tile reader assumes the 100 % layout), brightness and
sleep (not visible in the picture), the web workbench beyond the two waveforms and three buses above (media views, front panel, cursors).

Web: `node web/tests/cdpeval.mjs <url> <seconds> <script>` runs a script in the page; `web/tests/e2e_probe.js` and `e2e_bus_probe.js` are the page scripts. The simulator
takes `?drift=0` (no slow amplitude breathing) so that a measurement can be compared with the waveform.

Every statement here is about the PC simulation; the scope itself shows the same pixels by construction (the same C code), but this was not compared on hardware.

<p align="center">
  <img src="docs/img/opentrace-logo-dark.svg" alt="OpenTrace" width="220">
</p>

<h1 align="center">OpenTrace</h1>

<p align="center">
  <a href="https://github.com/tombueng/opentrace/actions/workflows/ci.yml"><img src="https://github.com/tombueng/opentrace/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tombueng/opentrace/badges/version.json" alt="Version"></a>
  <a href="https://github.com/tombueng/opentrace/releases"><img src="https://img.shields.io/github/v/release/tombueng/opentrace?include_prereleases&label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/tombueng/opentrace" alt="License: Apache-2.0"></a>
  <a href="#status"><img src="https://img.shields.io/badge/status-experimental-orange" alt="Status: experimental"></a>
  <a href="docs/ci.md"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tombueng/opentrace/badges/tests.json" alt="Tests"></a>
  <a href="docs/ci.md#coverage"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tombueng/opentrace/badges/coverage-c.json" alt="Coverage (C)"></a>
  <a href="docs/ci.md#coverage"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tombueng/opentrace/badges/coverage-python.json" alt="Coverage (Python)"></a>
  <a href="docs/ci.md#badges"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tombueng/opentrace/badges/firmware-size.json" alt="Firmware size"></a>
  <a href="docs/INSTALL.md"><img src="https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey" alt="Platforms: Linux, macOS, Windows"></a>
  <a href="docs/compatibility.md"><img src="https://img.shields.io/badge/hardware-Hantek%20DSO5072P-informational" alt="Hardware: Hantek DSO5072P"></a>
  <a href="docs/webapp_roadmap.md"><img src="https://img.shields.io/badge/WebUSB-supported-informational" alt="WebUSB"></a>
  <a href="docs/host_api.md"><img src="https://img.shields.io/badge/MCP-server-informational" alt="MCP"></a>
  <a href="https://tombueng.github.io/opentrace/"><img src="https://img.shields.io/badge/web%20app-live%20demo-brightgreen" alt="Web app: live demo"></a>
</p>

<p align="center">
  <b>A modern firmware for the Hantek DSO5072P: calm measurements, bus decoding that finds the bus for you, and a scope an AI agent can drive.</b>
</p>

<p align="center">
  <b>⚠ Experimental software. Use it at your own risk.</b> It runs on the scope's own hardware and can misbehave, give wrong readings or leave the scope unable to start. Tested on a single DSO5072P. Read <a href="#risks-read-this-first">Risks</a> before you install.
</p>

## Install in three steps

You need the scope switched on, its **rear USB-B port** connected to your computer (Linux, macOS or Windows), and Python 3.10 or newer.

1. Download the archive from the [**Releases**](https://github.com/tombueng/opentrace/releases) page: `opentrace-<version>.tar.gz` (Linux, macOS) or `opentrace-<version>.zip` (Windows).
2. Unpack it and open a terminal in the new folder.
3. Run the installer. It checks your computer, shows the plan and asks before it changes anything:

```bash
./install.sh            # Windows: .\install.ps1
```

`./install.sh --dry-run` only shows the plan and never touches the scope. The way back to the original program is kept at every step: a reboot after the first run brings it back, and `./install.sh --uninstall` undoes the boot changes again (`--purge` also deletes OpenTrace's own files on the scope). Details, USB permissions and troubleshooting: [INSTALL.md](docs/INSTALL.md). Prefer not to install anything? The [web app](https://tombueng.github.io/opentrace/) runs a simulation in your browser.

## Risks: read this first

OpenTrace is **experimental, unfinished and provided "as is", without warranty of any kind** (see [LICENSE](LICENSE), sections 7 and 8). **You use it entirely at your own risk.** By installing it you accept that:

- **The scope may stop working normally.** The installer replaces the scope's start script and puts programs into the scope's own storage. The original start script is saved first and is the automatic fallback after three failed starts or a crash, and the installer never writes the kernel or the boot loader. But a bug, a power loss during the install or a scope that differs from the tested one can still leave you with a scope that does not boot as before. Getting it back may then need the serial console on the board (a soldering-level job). Optional extras such as `--install-logo` write to the flash chip and carry their own risk: leave them out if in doubt.
- **The firmware drives the analog front end itself** (input relays, attenuators, gain and offset converters). It does so with guarded, rate-limited sequences, but nobody has proven them on every unit. A wrong setting can give **wrong readings** and in the worst case damage the instrument.
- **Measurements are not guaranteed.** OpenTrace is not a calibrated instrument. Do not use it for anything where a wrong number can hurt someone: mains voltage, high voltage, medical or safety work. Your own safe practice with probes and voltage limits always applies.
- **Warranty.** Changing the software of the scope will very likely void any warranty, and you do it on your own responsibility.
- **Remote access.** A paired PC can run commands on the scope over USB (the scope asks for a key press first). The MCP server for AI assistants can change scope settings (relay changes are limited and need a confirmation). Pair only computers and tools you trust.
- **Only one model has been tested** (DSO5072P, original software 3.40.0). The installer refuses scopes it does not recognise. `--force` exists for experts; use it at your own risk.
- **No affiliation.** This is an independent project, not made, supported or endorsed by Hantek. "Hantek" and the model names belong to their owners. No vendor software is included or needed to build it.

Back up what you care about first, read [INSTALL.md](docs/INSTALL.md) section 4 and [Status](#status), and do not install if you cannot afford to lose the scope for a while.

---

<p align="center">
  <img src="docs/hero/annotated_auto.png" alt="AUTO mode: CH1 sine and CH2 square on the same clock, held apart on the screen, annotated with period, frequency and edge times, plus a key-fact card" width="760">
</p>
<p align="center"><i>AUTO mode: both channels are kept apart, the scope writes what it sees onto the trace and says in one card what the signal is (simulation).</i></p>

OpenTrace is a firmware for the Hantek DSO5072P, compatible with that scope's hardware, plus PC software and a browser workbench. It adds what the original program lacks: an AUTO mode that helps without fighting you, measurements that stay calm, automatic signal-integrity checks, bus decoding for ten protocols, a guided zoom tour, and a scope an AI assistant can drive through safe paths.

Pictures marked *simulation* come from the PC simulation of the firmware (the same C code with a simulated FPGA and screen); the manual tags every statement as **[device]**, **[host]** or **[open]**, see [Status](#status).

---

## At a glance

<table align="center">
<tr><td align="center"><a href="#auto-mode-the-scope-helps-until-you-take-over"><img src="docs/hero/annotated_auto.png" alt="AUTO mode" width="250"></a></td><td align="center"><a href="#a-calm-display-and-stable-measurement-cards"><img src="docs/img/otd_ui_measure_cards.png" alt="Calm measurement cards" width="250"></a></td><td align="center"><a href="#signal-integrity-measured-rated-and-explained"><img src="docs/hero/integrity_card.png" alt="Signal integrity" width="250"></a></td></tr>
<tr><td align="center" valign="top"><b>AUTO mode</b><br>The scope annotates the trace and says in one card what each channel carries.</td><td align="center" valign="top"><b>Calm measurement cards</b><br>Values stay put; unsteady signals show their spread instead of flickering.</td><td align="center" valign="top"><b>Signal integrity</b><br>Rise time, overshoot, ringing, jitter, levels: rated green, amber, red.</td></tr>
<tr><td align="center"><a href="#the-tour-see-how-the-number-is-made"><img src="docs/hero/tour_rise_average.png" alt="Guided tour" width="250"></a></td><td align="center"><a href="#bus-recognition-and-the-bus-view"><img src="docs/hero/bus_can.png" alt="Bus recognition" width="250"></a></td><td align="center"><a href="#bus-recognition-and-the-bus-view"><img src="docs/hero/bus_ws2812_matrix.png" alt="Bus view" width="250"></a></td></tr>
<tr><td align="center" valign="top"><b>Guided tour</b><br>F1 zooms in and shows how a number is made, in the graph.</td><td align="center" valign="top"><b>Bus recognition</b><br>UART, I2C, SPI, CAN, CAN FD, LIN, Modbus, 1-Wire, DMX512, WS2812, found for you.</td><td align="center" valign="top"><b>Bus view</b><br>See what the data means: text, node tables, DMX grid, real LED colours.</td></tr>
<tr><td align="center"><a href="#triggers-history-with-search-mask-test-references"><img src="docs/img/otd_ui_trigger_type.png" alt="Triggers" width="250"></a></td><td align="center"><a href="#triggers-history-with-search-mask-test-references"><img src="docs/img/otd_ui_history_search.png" alt="History and search" width="250"></a></td><td align="center"><a href="#spectrum-thd-math-filters-and-trend"><img src="docs/img/otd_ui_trend.png" alt="Spectrum, math, trend" width="250"></a></td></tr>
<tr><td align="center" valign="top"><b>Triggers</b><br>Edge, pulse width, runt, timeout, pattern and more.</td><td align="center" valign="top"><b>History and search</b><br>Browse past records, search for an address, byte or error.</td><td align="center" valign="top"><b>Spectrum, math, trend</b><br>FFT, THD, math channel, filters and measurement trend.</td></tr>
<tr><td align="center"><a href="#and-also"><img src="docs/img/otd_ui_probe_over.png" alt="Probe check" width="250"></a></td><td align="center"><a href="#the-web-workbench"><img src="docs/hero/web_scope.png" alt="Web workbench" width="250"></a></td><td align="center"><a href="#ai-and-pc-software"><img src="docs/img/otd_ui_remote.png" alt="PC and AI control" width="250"></a></td></tr>
<tr><td align="center" valign="top"><b>Probe check</b><br>Guided probe compensation: flat, over, under, ringing.</td><td align="center" valign="top"><b>Web workbench</b><br>The same scope in the browser, over WebUSB, with a live demo.</td><td align="center" valign="top"><b>PC and AI control</b><br>Python library, CLI and an MCP server with safe paths; the screen shows REMOTE.</td></tr>
</table>

Each picture leads to its section below; the full list of smaller features is in [And also](#and-also).

---

## Highlights

### AUTO mode: the scope helps until you take over

<p align="center"><img src="docs/hero/annotated_auto.png" alt="AUTO mode with annotations on the trace and a key-fact card for both channels" width="640"></p>

One key, three levels: **LAYOUT** keeps CH1 and CH2 apart and inside the grid, **SETUP** adds autoset and keeps the signal framed, **DETECT** adds signal and bus recognition. Touch any knob and the help switches off at once, so the scope never works against your hand. The trace carries annotations (period, frequency, duty, rise and fall time, overshoot, clipping) placed so they never cover the curve, a **key-fact card** says in words what each channel carries, and **COMPARE** draws the other channel faintly at this channel's baseline to judge synchrony without moving the curves.
Manual: [chapter 8](docs/manual/08-insight.md), [chapter 10](docs/manual/10-curves.md), [AUTO mode in detail](docs/ui/auto_mode.md). *Levels and annotations ran in the simulation; annotations and separation were also tested on the scope.*

### A calm display and stable measurement cards

<p align="center"><img src="docs/img/otd_ui_measure_cards.png" alt="Measurement cards with stable values and the plus-minus spread" width="640"></p>

Three cards per channel (frequency, peak-to-peak and shape by default, 14 quantities to choose from). A value appears after about 3 s of stable signal and then stays put: outliers are rejected, the value changes only when a new level held still for the same time, and an unsteady signal shows its `±` spread or says `measuring` instead of flickering. STOP and SINGLE measure the shown record once, completely, and keep the result. A rise time that the sampling cannot resolve says `unresolved` instead of showing a made-up number.
Manual: [chapter 7](docs/manual/07-measure.md), [calm display](docs/ui/stable_display.md). *Cards checked on the scope with a 10 kHz test square; the other 11 quantities in the simulation.*

### Signal integrity: measured, rated and explained

<table align="center">
<tr>
<td><img src="docs/hero/integrity_ringing.png" alt="Explanation popup for ringing: what you see, the values, the rating and what to do" width="440"></td>
<td><img src="docs/hero/integrity_card.png" alt="Integrity card with the values of both channels and traffic-light squares" width="440"></td>
</tr>
<tr>
<td align="center"><i>The explanation popup: what you see, the values, the rating, what to do</i></td>
<td align="center"><i>The integrity card: every value per channel, green / amber / red</i></td>
</tr>
</table>

On calm signals the scope measures by itself how *good* a signal is: rise and fall time (separately), overshoot, ringing, settling, noise and SNR, jitter, duty, levels against 3.3 V or 5 V logic, droop, glitches and runts, clipping, crosstalk between the channels and mains hum. Every value is rated good / ok / poor against a table of limits. Press **F1** and a large popup explains the worst finding in four blocks: what you see, the values, the rating with its reason, and up to three things to do (for example "add 22 to 47 ohm in series at the driver output"). A toast tells you when a channel is poor.
Manual: [chapter 22](docs/manual/22-signal-integrity.md). *Run on synthetic signals with known values and on records of a probe session, offline; not yet on the real panel.*

### The tour: see how the number is made

<table align="center">
<tr>
<td><img src="docs/hero/tour_rise_averaging.png" alt="Tour step: four rising edges laid over each other, averaging" width="440"></td>
<td><img src="docs/hero/tour_rise_average.png" alt="Tour step: the averaged edge with 10 and 90 percent lines and the rise time as a number" width="440"></td>
</tr>
<tr>
<td align="center"><i>First the edges are laid over each other ...</i></td>
<td align="center"><i>... then their average, the 10 / 90 % lines and the number</i></td>
</tr>
<tr>
<td><img src="docs/hero/tour_ringing.png" alt="Tour step: averaged edge with ringing, ring frequency and settling time" width="440"></td>
<td><img src="docs/hero/tour_popup.png" alt="Tour step: explanation popup for a good duty cycle" width="440"></td>
</tr>
<tr>
<td align="center"><i>Ringing: frequency of the swing and settling time</i></td>
<td align="center"><i>Every step ends in the explanation popup</i></td>
</tr>
</table>

With the menu closed, **F1** zooms from the full view to a feature and shows the measurement *in the graph*: the last edges stacked, their thick average, the 10 % / 90 % lines with markers, then the number. The knob steps from feature to feature, a click keeps the measurement on a card, any other key brings the full view back exactly. Tips with a pointer (`F0 ->`) lead you to the menu entry that fits.
Manual: [chapter 8](docs/manual/08-insight.md), [chapter 22](docs/manual/22-signal-integrity.md), [insight overlay](docs/insight_overlay.md). *Simulation.*

### Bus recognition and the bus view

DETECT probes time bases, runs every decoder and configures the best match. The **bus view** then shows what the data means, not only the bits: UART as text, a CAN node table (one row per identifier with count, period, stable and changing bytes), the DMX512 universe as a grid, the real colours of a WS2812 strip or matrix. Ten protocols: UART (also RS-485), I2C, SPI, CAN, CAN FD, LIN, Modbus RTU, 1-Wire, DMX512, WS2812. Search for an address, byte, ID, error or text, stop at the hit, and compare against a **golden bus** to see deviations. Long traffic is joined across records only where the line was idle, and the view says what it did not see.

<table align="center">
<tr>
<td><img src="docs/hero/bus_uart.png" alt="UART shown as text with control characters marked" width="290"></td>
<td><img src="docs/hero/bus_can.png" alt="CAN node table with one row per identifier" width="290"></td>
<td><img src="docs/hero/bus_canfd.png" alt="CAN FD node table" width="290"></td>
</tr>
<tr>
<td align="center"><i>UART 9600 8N1 as text</i></td>
<td align="center"><i>CAN 500 kbit/s: node table</i></td>
<td align="center"><i>CAN FD</i></td>
</tr>
<tr>
<td><img src="docs/hero/bus_lin.png" alt="LIN frames with break, sync, identifier, data and checksum" width="290"></td>
<td><img src="docs/hero/bus_rs485.png" alt="Modbus RTU frames on RS-485" width="290"></td>
<td><img src="docs/hero/bus_i2c.png" alt="I2C transactions with address, data and ACK" width="290"></td>
</tr>
<tr>
<td align="center"><i>LIN 19200</i></td>
<td align="center"><i>Modbus RTU on RS-485</i></td>
<td align="center"><i>I2C 100 kHz</i></td>
</tr>
<tr>
<td><img src="docs/hero/bus_spi.png" alt="SPI bursts, one transaction per row" width="290"></td>
<td><img src="docs/hero/bus_1wire.png" alt="1-Wire reset, presence, ROM command and bytes" width="290"></td>
<td><img src="docs/hero/bus_dmx.png" alt="DMX512 universe as a 32 by 16 grid" width="290"></td>
</tr>
<tr>
<td align="center"><i>SPI mode 0, 1 MHz</i></td>
<td align="center"><i>1-Wire</i></td>
<td align="center"><i>DMX512: 512 slots as a grid</i></td>
</tr>
<tr>
<td><img src="docs/hero/bus_ws2812_strip.png" alt="WS2812 strip with 20 LEDs" width="290"></td>
<td><img src="docs/hero/bus_ws2812_matrix.png" alt="WS2812 matrix 8 by 4 in the real LED colours" width="290"></td>
<td><img src="docs/hero/can_decoded.png" alt="CAN timeline with frame fields and CRC over the dimmed curve" width="290"></td>
</tr>
<tr>
<td align="center"><i>WS2812 strip</i></td>
<td align="center"><i>WS2812 matrix, zigzag wiring</i></td>
<td align="center"><i>Timeline: CAN fields at their true time</i></td>
</tr>
</table>

Manual: [chapter 9](docs/manual/09-bus-view.md), [bus view](docs/bus_view.md). *Recognition was run on the scope with signals from an ESP32 bus simulator, not with real buses; the bus view, LIN, Modbus and CAN FD ran in the simulation. A CAN analysis on a single record is a look, not a logger: [limits](docs/manual/20-limits.md).*

### Triggers, history with search, mask test, references

<table align="center">
<tr>
<td><img src="docs/img/otd_ui_trigger_type.png" alt="The trigger type page" width="290"></td>
<td><img src="docs/img/otd_ui_history_search.png" alt="History search: 38 matches marked in the browse bar" width="290"></td>
<td><img src="docs/img/otd_ui_history_browse.png" alt="Browsing the history, record 37 of 512" width="290"></td>
</tr>
<tr>
<td align="center"><i>Trigger types</i></td>
<td align="center"><i>Search in 512 records</i></td>
<td align="center"><i>Browse back in time</i></td>
</tr>
</table>

**Hardware triggers** armed in the FPGA: edge, pulse width (`>`, `<`, `=`), timeout. **Software triggers** on records already taken: glitch, runt, wider, narrower, edge count, level, differs, bus data, with *stop on match* or *count*; the blind time between records is shown, not hidden. The scope keeps the last **512 records** in RAM: stop, walk back record by record, search all of them for a glitch, runt, wide pulse or bus event (under 1.5 s on the scope), pin the interesting ones. The **mask test** checks every record against a tolerance band around a reference and counts, stops or logs; four **reference curves** stay dimmed behind the live trace.
Manual: [chapter 6](docs/manual/06-trigger.md), [13](docs/manual/13-history-search.md), [14](docs/manual/14-mask.md), [10](docs/manual/10-curves.md), [trigger types](docs/trigger_types.md). *Edge, pulse, timeout, the glitch trigger, the history and the mask test were tested on the scope; the other software trigger types and the menu pages ran in the simulation. Slope, video and alternate triggers do not exist.*

### Spectrum, THD, math, filters and trend

<table align="center">
<tr>
<td><img src="docs/img/otd_ui_peaks.png" alt="Spectrum popup and peak table with THD" width="290"></td>
<td><img src="docs/img/otd_ui_math.png" alt="Math channel M drawn in magenta" width="290"></td>
<td><img src="docs/img/otd_ui_trend.png" alt="Ten-minute trend of a measurement" width="290"></td>
</tr>
<tr>
<td align="center"><i>Spectrum, peak table, THD</i></td>
<td align="center"><i>Math channel M</i></td>
<td align="center"><i>10-minute trend</i></td>
</tr>
</table>

A 512-point **spectrum** with a table of the five largest peaks and the **THD**; a 10 kHz square wave gave THD 38.89 % against 38.9 % in theory. A **math channel** M (CH1 - CH2 for differential signals, sum, product, quotient, derivative, integral) with its own cards, **filters** (low-pass, high-pass, median) in front of display and measurements while the history stays raw, a **level histogram**, and a **trend** of ten minutes of any measurement.
Manual: [chapter 11](docs/manual/11-spectrum-trend.md), [12](docs/manual/12-math-filter.md). *Peak table and THD were tested on the scope over the link; popups, math, filters and trend ran in the simulation.*

### The web workbench

<p align="center">
  <img src="docs/hero/web_scope.png" alt="The OpenTrace web workbench: scope view, control, measurement cards, cursors and link log as freely placed widgets" width="820">
</p>

A browser app over WebUSB (Chrome, Edge, Opera), no install, no backend, offline-capable, with a built-in **simulator** so everything can be tried without a scope. Every view is a **widget you move and resize on a snapping grid**: scope view with zoom and overview strip, control, measurement cards, cursors, spectrum with waterfall, histogram, XY, eye diagram, math, event table, **bus decoder** (ten buses), history browser, trend logger, vertical controls, a clickable **front panel**, record and replay, setups, an AI panel, and the **audio**, **demodulator** and **video** widgets. Presets (Scope, Analysis, Bus, History, Trend, Signal, Compact, Panel, Media), saved and shared layouts, light and dark theme, UI scale 85 to 150 %; export to PNG, SVG, CSV, WAV, JSON and VCD for PulseView.
Manual: [web/README.md](web/README.md), [chapter 23](docs/manual/23-audio-demodulation-video.md), [web roadmap](docs/webapp_roadmap.md). *Tested against its own simulator; the real scope with the web app is still open.*

<table align="center">
<tr>
<td><img src="docs/hero/web_bus_decoder.png" alt="Web workbench: CAN decoder with ID table, events and link log" width="400"></td>
<td><img src="docs/hero/web_analysis.png" alt="Web workbench: spectrum with waterfall, XY, histogram, trend and math" width="400"></td>
</tr>
<tr>
<td align="center"><i>Bus decoder with the CAN ID table</i></td>
<td align="center"><i>Spectrum with waterfall, XY, histogram, trend, math</i></td>
</tr>
<tr>
<td><img src="docs/hero/web_history.png" alt="Web workbench: history film strip with glitch search and event table" width="400"></td>
<td><img src="docs/hero/web_frontpanel.png" alt="Web workbench: clickable front panel and vertical controls" width="400"></td>
</tr>
<tr>
<td align="center"><i>History film strip, search, event table</i></td>
<td align="center"><i>Clickable front panel and vertical stage</i></td>
</tr>
<tr>
<td><img src="docs/hero/web_demod.png" alt="Web workbench: FM demodulator with carrier, deviation and audio" width="400"></td>
<td><img src="docs/hero/web_video_scan.png" alt="Web workbench: slow-scan picture of a PAL test picture assembled from 80 records" width="400"></td>
</tr>
<tr>
<td align="center"><i>FM demodulator and audio</i></td>
<td align="center"><i>Video: PAL test picture as a slow scan</i></td>
</tr>
</table>

Audio, demodulator and video work on **records**, not on a gapless stream: there is no live radio and no real-time video (that needs a streaming design in new FPGA logic, a roadmap topic).

### AI and PC software

The **`opentrace`** Python package is a library and command line for the scope and for a built-in simulator, so scripts and tests run without hardware: capture, measure, decode long bus traffic into telegrams, search records for glitches and text, sweep a parameter, watch a signal, record to files. The **MCP server** (`python3 -m opentrace mcp`) gives an AI assistant about 20 tools: `capture`, `measure`, `decode`, `insights`, `signal_integrity`, `set_trigger`, `find_event`, `count_events`, `autoset`, `vertical_state`, `set_vertical`, `autorange` and more. Results are JSON with units.

```python
# "Where is the problem with this signal?"
from opentrace import Scope                  # run from tools/, or set PYTHONPATH=tools
sc = Scope.sim("sine")                       # or Scope.device()
sc.configure(timebase="auto", trigger={"level": "auto"})
rec = sc.grab()
print(sc.measure(rec, channel="both"))       # frequency, Vpp, duty, rise / fall ...
print(sc.insights(rec))                      # what is on the channels, buses, advice
```

Over MCP the same question is one call, `explain_state`: the setup and the last record in plain words, with cautions (forced trigger, clipping, noise).

*Safety.* The MCP server has no tool for registers, the shell, files or the installer; vertical changes need a confirmation, are rate limited and are undone on request; every call lands in an audit trail. The analog stage is protected on the scope itself by a whitelist and a relay budget, for every caller alike. Shell and file access of the link need a **pairing: one press of the blinking MATH key at the scope**, once per PC; a key sent over the link cannot answer the question.
Manual: [host API, CLI and MCP](docs/host_api.md), [chapter 17](docs/manual/17-remote.md). *Library, CLI and MCP ran against the simulator and the host build of the firmware; `--device` on the real scope was run for measuring, screenshots, time base, trigger, V/div and position; coupling, bandwidth limit, probe factor and autoset are still open there.*

### Install, with a way back

```bash
git clone <this repository> && cd opentrace
./install.sh            # checks the PC, builds, shows the plan, asks before it installs
```

`./install.sh --dry-run` never touches the scope, `--yes` asks nothing; `install.ps1` is the Windows counterpart. The first install is RAM-only, a reboot brings the original program back; a second question makes OpenTrace start at every power-up. The original program stays as the fallback: it starts again if OpenTrace fails to start, or on request. Back at any time: `python3 tools/install.py --uninstall`. The web app has an **Install** tab as an alternative; it was tested against a mock device only and **not yet on the real scope**.
Details: [INSTALL.md](docs/INSTALL.md), [chapter 1](docs/manual/01-install.md). *The installer ran against the scope from Linux; macOS and Windows are only checked in CI (the installer starts, dry run).*

### Quality

- **Tests:** pytest suites for the firmware (through the PC simulation), the Python library, the analysis code, the MCP server and the installer, plus node tests for the web app including a cross-check of the bus decoders against the Python decoders.
- **AddressSanitizer and fuzzing:** the firmware is built with ASAN and UBSan and run against robustness tests and link and interaction fuzzers in CI.
- **Simulator:** the same C code runs on the PC with a simulated FPGA and screen; the screenshots in this README come from it.
- **CI:** ARM and host builds without warnings, web tests, link and publish checks, coverage and badges ([docs/ci.md](docs/ci.md)).

---

## And also

| Feature | In short | Manual |
|---|---|---|
| Own background picture | 800 x 480 `.raw`, PNG or JPG files are converted on upload; any colour scheme works on any background | [chapter 3](docs/manual/03-main-view.md), [themes](docs/ui/themes.md) |
| Colour schemes | four: Classic, Panel (like the LEDs), High contrast, Colour-blind safe | [chapter 3](docs/manual/03-main-view.md) |
| UI zoom | 100 / 125 / 150 %, for the **menus only**; cards, top bar, popups and bus view do not scale | [chapter 5](docs/manual/05-menus.md) |
| Setups A / B | two named snapshots of time base and trigger, swap with one key | [chapter 15](docs/manual/15-setups.md) |
| V0 knob | click opens the carousel menu with every entry, hold pins an entry, **V0 SPEED** sets the turn rate (4 / 8 / 12 / 16 codes per step) | [chapter 2](docs/manual/02-front-panel.md), [5](docs/manual/05-menus.md) |
| F-key menus | five soft keys beside the screen, pages in columns; F0 or row mode and number of rows are settable | [chapter 5](docs/manual/05-menus.md) |
| Suggestions | the knob menu proposes entries from what the scope sees (clipped: turn VOLTS/DIV) | [chapter 8](docs/manual/08-insight.md) |
| Tips and help | one friendly tip at a time, each function once; the help page (key CT-HELP) has tabs for keys, knobs, menus, live status, files, about | [chapter 5](docs/manual/05-menus.md) |
| Sound | key clicks, Geiger ticks, tones for start, autoset, bus found; **off by default** | [chapter 16](docs/manual/16-sound.md) |
| Key LEDs | LEDs follow the state; a tip can pulse the V0 LED | [chapter 2](docs/manual/02-front-panel.md) |
| Screen sleep | 1 / 5 / 15 / 60 min or never; acquisition keeps running | [chapter 3](docs/manual/03-main-view.md) |
| Remote indicator | orange `REMOTE` badge and a ticker of the last link commands while a PC changes something | [chapter 17](docs/manual/17-remote.md) |
| Probe check | guided compensation of a probe: FLAT, OVER, UNDER, RINGING | [chapter 7](docs/manual/07-measure.md) |
| Cursors, measurement log | time and voltage cursors; a CSV log of stable values on the scope | [chapter 7](docs/manual/07-measure.md) |
| Persistence | up to three dimmed older traces; all dim curves explained | [chapter 10](docs/manual/10-curves.md) |
| Save to USB | screenshot (PNG) and measurements (CSV) to a stick | [chapter 5](docs/manual/05-menus.md) |
| Diagnosis report | `python3 -m opentrace diag`: redacted support report as `.json` and a Markdown ticket | [chapter 18](docs/manual/18-telemetry.md) |
| Other scope models | `python3 -m opentrace dump-system` reads identification (and optionally the software) for a device profile, without personal data: **help us support other models** | [CONTRIBUTING-DEVICES.md](docs/CONTRIBUTING-DEVICES.md) |

Most of these ran in the PC simulation only; per feature, [chapter 20](docs/manual/20-limits.md) says what was run where.

<table align="center">
<tr>
<td><img src="docs/img/otd_ui_scheme_0.png" alt="Colour scheme Classic" width="190"></td>
<td><img src="docs/img/otd_ui_scheme_1.png" alt="Colour scheme Panel" width="190"></td>
<td><img src="docs/img/otd_ui_scheme_2.png" alt="Colour scheme High contrast" width="190"></td>
<td><img src="docs/img/otd_ui_scheme_3.png" alt="Colour scheme Colour-blind safe" width="190"></td>
</tr>
<tr>
<td align="center"><i>Classic</i></td>
<td align="center"><i>Panel</i></td>
<td align="center"><i>High contrast</i></td>
<td align="center"><i>Colour-blind safe</i></td>
</tr>
</table>

## Install

Connect the scope's **rear USB-B port** to a Linux PC, power the scope on, then run `./install.sh` (see [Install, with a way back](#install-with-a-way-back)). Details, backup advice and troubleshooting: [`docs/INSTALL.md`](docs/INSTALL.md).

## Status

**The whole project is experimental.** Everything was developed and tested on **one** DSO5072P (firmware 3.40.0); other models and versions are untested ([compatibility](docs/compatibility.md)). Part of the features ran only in the PC simulation: the manual tags each statement **[device]** (run on the scope), **[host]** (simulation) or **[open]** (needs hands and eyes at the scope). Signals for the recognition and the decoders came from an ESP32 and a signal generator, not from real buses.

Still open: the feel of the physical keys and V0, sound by ear, the web app, MCP server and web installer against the real scope, and the web app pairing. Gapless streaming (live audio, real-time video, continuous bus capture) is a roadmap topic and needs new FPGA logic. Details: [`docs/manual/20-limits.md`](docs/manual/20-limits.md), [`docs/roadmap.md`](docs/roadmap.md).

## Documentation

- [User manual](docs/manual/README.md) (23 chapters, [quick start](docs/manual/quickstart.md), [every setting](docs/manual/reference.md))
- [Installing](docs/INSTALL.md), [host API, CLI and MCP](docs/host_api.md), [web app](web/README.md), [another scope model: send us data](docs/CONTRIBUTING-DEVICES.md)
- Features in depth: [AUTO mode](docs/ui/auto_mode.md), [calm display](docs/ui/stable_display.md), [bus view](docs/bus_view.md), [trigger types](docs/trigger_types.md), [setups](docs/setups.md), [sound](docs/sound.md)
- [All documents](docs/index.md)

## Build and test

```bash
make -C target/otd arm            # the firmware for the scope
make -C target/otd host           # PC simulation with simulated FPGA and screen
python3 -m pytest -q tools/tests  # firmware tests against the simulation
node web/tests/run.mjs            # web app tests
```

# OpenTrace user manual

> **Experimental.** OpenTrace is a work in progress and was tested on one DSO5072P (firmware 3.40.0). Features can change, and some were only run in the PC simulation; the tags below say which.

OpenTrace is a modern firmware for the Hantek DSO5072P. This manual is for the person at the scope. What stands out:

* **AUTO mode** keeps both channels apart and in the grid, runs autoset and recognises signals, until you touch a knob ([chapter 8](08-insight.md)).
* **A calm display**: measured values appear after about 3 s of stable signal and stay put; annotations on the trace and a key-fact card say what the signal is ([chapters 3, 7, 8](07-measure.md)).
* **Signal integrity**: edges, overshoot, ringing, noise, jitter, droop, glitches, crosstalk and hum are measured by themselves, graded good / ok / poor and explained in a large popup, also step by step in the tour ([chapter 22](22-signal-integrity.md)).
* **Bus recognition and bus view** for UART, I2C, SPI, CAN, 1-Wire, DMX512 and WS2812, with search, stop at hit and a golden-bus comparison ([chapter 9](09-bus-view.md)).
* **Software triggers** (glitch, runt, wider / narrower, edge count) with stop on match ([chapter 6](06-trigger.md)), and **512 records of history with search** ([chapter 13](13-history-search.md)).
* **PC software**: the `opentrace` library and command line, an **MCP server for AI agents** and a WebUSB web app ([chapter 17](17-remote.md)).

New here? Start with the [quick start](quickstart.md). The way back to the original program is always there ([chapter 1](01-install.md)).

![The OpenTrace screen on the scope itself](img/device_main.png)

*The scope's own 800 x 480 display; whatever signals were connected at that moment (CH1 happens to be clipped, so `CH1 CLIPPED` is annotated).*

## How to read this manual

Every chapter has the same shape: **Purpose**, **Steps** (what to press, in order), **Screenshot(s)**, **Tips**, **Limits**.

Every statement about behaviour carries one of these tags where it matters. They are honest: a feature that was only run in the PC
simulation is not described as if it had been tested on the scope.

| Tag | Meaning |
|---|---|
| **[device]** | run on our own DSO5072P (tested on the scope) |
| **[host]** | run only in the PC simulation `otd_host` (the same C code with a simulated FPGA and screen) and its tests; the code is the same, but nobody has looked at it on the real scope yet |
| **[open]** | can only be confirmed by someone at the scope (how it sounds, how it feels, whether a LED is visible) |

**Status.** Developed and tested on **one** DSO5072P with firmware 3.40.0; other models and versions are untested ([chapter 20](20-limits.md)). `python3 tools/install.py --check` shows whether the program on your scope differs from the one in the tree.

Screenshots come from two places and the caption says which: **scope** (taken from the real display with `tools/fbgrab.py` or
scope sessions) and **simulation** (screenshots of `otd_host`; the device draws the same pixels, but the signals are simulated). Simulation
screenshots driven through the link show the orange `REMOTE` badge and a ticker of the last link commands at the top left; on a scope that is
operated from the panel they do not appear.

Notation: **F0 .. F6** are the soft keys beside the screen, **V0** is the multi-purpose knob, **TIME/DIV** (SEC/DIV), **VOLTS/DIV** and so on are the
knobs by their printed names. Key names in `monospace` such as `TG-MENU` are the names the firmware uses ([02](02-front-panel.md), [reference](reference.md)).

## Contents

| | Chapter | What it answers |
|---|---|---|
| | [Quick start](quickstart.md) | The first ten minutes: power on, probe check, autoset, read the screen, open the menus, catch something |
| 1 | [Installation and the way back](01-install.md) | Installer, update, uninstaller, boot chain, marker files, USB stick, serial console, backup |
| 2 | [Front panel: keys, knobs, LEDs](02-front-panel.md) | Every key and knob by name, V0 (the multi-purpose knob) and V0 SPEED, the LEDs |
| 3 | [The main view](03-main-view.md) | Traces, grid, top bar, cards, bottom strip, colours, colour schemes, backgrounds |
| 4 | [Channels: CH1, CH2 and the analog stage](04-channels.md) | VOLTS/DIV, coupling, bandwidth limit, probe, invert, position, when the front end is locked |
| 5 | [Menus: the knob menu and the F-key menus](05-menus.md) | Carousel, pins, value mode, F0 .. F6, every page and entry, UI zoom, help, default setup, USB |
| 6 | [Trigger](06-trigger.md) | Edge, pulse width, overtime, software triggers (glitch, runt, N edges), force, single |
| 7 | [Measurements, cards, cursors, log](07-measure.md) | The 14 measurements, stable values and the `±` spread, cursors, measurement log, probe check |
| 8 | [Autoset, DETECT and the insight overlay](08-insight.md) | AUTO mode (the AUTOSET key and LED), autoset, DETECT, annotation, zoom tour (F1), tips, suggestions |
| 9 | [The bus view](09-bus-view.md) | UART, I2C, SPI, CAN, 1-Wire, DMX, WS2812; timeline and table; search; golden bus |
| 10 | [Dimmed curves: persistence, references, separation](10-curves.md) | **Where the shadow curve comes from**, how to use it on purpose |
| 11 | [FFT, spectrum, histogram, trend](11-spectrum-trend.md) | Popups, peak table, THD, 10-minute trend |
| 12 | [Math and filters](12-math-filter.md) | Channel M, low-pass, high-pass, median |
| 13 | [History and search](13-history-search.md) | 512 records back in time, pins, search types, filters |
| 14 | [Mask test](14-mask.md) | Tolerance band around a reference, pass / fail, actions |
| 15 | [Setups A / B and default setup](15-setups.md) | Named snapshots, swap, default setup, what is saved |
| 16 | [Sound](16-sound.md) | Buzzer (off by default): clicks, Geiger ticks, tones |
| 17 | [Remote control](17-remote.md) | Python API, command line, MCP server for AI assistants, web app, the link |
| 18 | [Telemetry and diagnosis](18-telemetry.md) | Support report, panel learning, counters and costs |
| 19 | [Troubleshooting](19-troubleshooting.md) | Link hangs, no trigger, locked front end, no USB stick, silent buzzer, ... |
| 20 | [Limits and known state](20-limits.md) | What is not there, what was only tested in simulation, risks |
| 21 | [Glossary](21-glossary.md) | Terms used by the firmware and this manual |
| 22 | [Signal integrity](22-signal-integrity.md) | Rise time, overshoot, ringing, noise, jitter, glitches, crosstalk, hum measured automatically, graded and explained in large type |
| 23 | [Audio, demodulation and video (web app)](23-audio-demodulation-video.md) | Hear a record, demodulate AM / FM / PM, PAL / NTSC line view and slow-scan picture; records, not a stream: what the dead time allows |
| | [Reference](reference.md) | Every `settings.cfg` key, link commands and `0x6e` ops, key names and codes, files, variables |
| | [Documentation index](../index.md) | All documents: bus view, triggers, host API, UI design |

## Principles of the firmware (short)

* **One program.** `otd` does display, acquisition, link and screen sleep in one non-blocking loop. The hardware watchdog supervisor `otdog` resets the scope if `otd` freezes.
* **The way back is always there.** One marker file (`/own/disable`) or three unhealthy starts bring the original program back ([chapter 1](01-install.md)).
* **The analog stage is protected.** `otd` writes only a whitelist of FPGA registers; relays, input divider, gain and position DACs are only reached through a gated, rate-limited writer ([chapter 4](04-channels.md)).
* **Honest numbers.** A measurement that cannot be resolved says so (`unresolved`, `no period`, `unsteady`), a test that skips records says `checks every 4th record`, a bus decoder marks the time it did not see.
* **Display space is software.** The channel separation, the zoom tour and the annotations move and scale pictures only; they never write the analog stage ([chapter 10](10-curves.md)).

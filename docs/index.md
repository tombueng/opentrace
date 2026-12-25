# OpenTrace documentation

Firmware and PC software for the Hantek DSO5072P. Start with the [project README](../README.md); this page lists what is in `docs/`.

## Use it

| Document | What it covers |
|---|---|
| [Quick start](manual/quickstart.md) | The first ten minutes: AUTO mode, calm measurements, bus recognition |
| [User manual](manual/README.md) | 23 chapters plus the [reference](manual/reference.md) of every setting, key and link command |
| [Installing](INSTALL.md) | USB permissions, installer, boot chain, the way back to the original program |
| [Compatibility](compatibility.md) | What was tested, what is untested |
| [Limits and known state](manual/20-limits.md) | Per feature: run on the scope, run only in the simulation, still open |

## The features

| Feature | Where |
|---|---|
| **AUTO mode** (layout, autoset, detect; the scope helps until you take over) | [ui/auto_mode.md](ui/auto_mode.md), [manual chapter 8](manual/08-insight.md) |
| **Calm display**: stable values, key-fact card, honest `unresolved` | [ui/stable_display.md](ui/stable_display.md), [manual chapter 7](manual/07-measure.md) |
| **Annotations, zoom tour, tips** | [insight_overlay.md](insight_overlay.md), [manual chapter 8](manual/08-insight.md) |
| **Signal integrity** (rise time, overshoot, ringing, noise, jitter, glitches, crosstalk, hum: measured, graded, explained) | [manual chapter 22](manual/22-signal-integrity.md), [host_api.md](host_api.md) section 10 |
| **Bus recognition and bus view** (UART, I2C, SPI, CAN, CAN FD, LIN, Modbus RTU, 1-Wire, DMX512, WS2812), search, golden bus | [bus_view.md](bus_view.md), [manual chapter 9](manual/09-bus-view.md) |
| **Triggers**: hardware and software | [trigger_types.md](trigger_types.md), [manual chapter 6](manual/06-trigger.md) |
| **History and search**, mask test, references, persistence | [manual chapters 10, 13, 14](manual/13-history-search.md) |
| **Spectrum, THD, math channel, filters, trend** | [manual chapters 11, 12](manual/11-spectrum-trend.md) |
| **Setups A / B**, default setup | [setups.md](setups.md), [manual chapter 15](manual/15-setups.md) |
| **Colour schemes, custom background, UI zoom** (menus only), V0 knob and carousel menu, F-key menus | [ui/themes.md](ui/themes.md), [manual chapters 3, 5](manual/03-main-view.md) |
| **Sound** (off by default) | [sound.md](sound.md), [manual chapter 16](manual/16-sound.md) |
| **Audio, demodulation (AM / FM / PM) and video (PAL / NTSC)** in the web app: records, not a gapless stream | [manual chapter 23](manual/23-audio-demodulation-video.md), [web/README.md](../web/README.md) |

## PC software and AI agents

| Document | What it covers |
|---|---|
| [host_api.md](host_api.md) | The `opentrace` Python library, command line and MCP server |
| [web/README.md](../web/README.md) | The WebUSB web app |
| [manual chapter 17](manual/17-remote.md) | Remote control overview, the link, security |
| [manual chapter 18](manual/18-telemetry.md) | Support report (`opentrace diag`) |
| [CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md) | Another scope model: `opentrace dump-system`, what it copies and removes, how to hand the result over |

## Design and development

| Document | What it covers |
|---|---|
| [ui/menu.md](ui/menu.md), [ui/menu_navigation.md](ui/menu_navigation.md) | Menu structure and navigation |
| [ui/paint_order.md](ui/paint_order.md), [ui/themes.md](ui/themes.md), [ui/input_latency.md](ui/input_latency.md) | Layered display, colour schemes, input latency |
| [roadmap.md](roadmap.md) | Done and planned |
| [ci.md](ci.md) | Continuous integration, coverage, badges, releases |
| [e2e_display_tests.md](e2e_display_tests.md) | End-to-end tests of what the screen shows: a pixel-only judge, the feature matrix (Experimental) |
| [CHANGELOG](../CHANGELOG.md) | What changed |
| [esp32/bus_sim](../esp32/bus_sim/README.md) | ESP32 bus simulator used for tests |

- [Web app roadmap](webapp_roadmap.md): the planned workstation (widgets, analysis, control, export)

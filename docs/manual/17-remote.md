# 17. Remote control

## Purpose

Drive the scope from a PC: a **Python library** (`opentrace`), a **command line**, an **MCP server** so an AI assistant can use the scope as a set of tools, a **web app** over WebUSB, and the raw **link commands** that everything else is built on. All of them work without hardware through a **simulator** that behaves like the device.
Background: [host_api.md](../host_api.md), [web/README.md](../../web/README.md), [reference.md](reference.md).

## At a glance

* **MCP server for AI agents** (`python3 -m opentrace mcp`): tools to set time base and trigger (edge, pulse width, timeout), capture, measure, decode, find edges, search, **find a rare event with stop on match (`find_event`) and count it (`count_events`)**, autoset, and `explain_state`, which describes the current state in plain words. Results are JSON with units. **The vertical front end** (V/div, coupling, bandwidth limit, position, channel on / off) can be read (`vertical_state`) and changed one setting at a time (`set_vertical`, `autorange`, `restore_vertical`) through the guarded paths of the firmware; the gate is never opened by a tool, the relay quota (40 changes per 10 minutes) is shown and respected ([below](#mcp-server-for-ai-assistants), [chapter 4](04-channels.md)).
* **`opentrace` Python library and command line**: capture, measure, decode long bus traffic into telegrams, search records for glitches, runts or text, sweep a parameter, watch a signal, record to files.
* **Web app** (WebUSB, Chrome or Edge, no install): a workbench of freely placed windows with snapping, saved layouts and themes: scope view, control panel, measurement cards, cursors, spectrum with waterfall, histogram, **bus decoder** (UART, I2C, SPI, CAN, CAN FD, LIN, Modbus, DMX512, WS2812, 1-Wire in the browser, with automatic recognition), history browser with search, trend logger, event table, XY, eye diagram, math channel, record and replay, setups, AI panel, link log, exports (PNG, SVG, CSV, WAV, VCD, report page) and a built-in simulator with a source for every bus. It changes only time base, trigger, RUN / STOP / SINGLE and, in the Vertical widget and the front panel, the vertical stage through the guarded paths of the Python library; it never opens the gate ([web/README.md](../../web/README.md)). **[host]** against its simulator; **[open]** on the real scope.
* **Simulator**: every one of them also runs without hardware (`--sim sine`, `uart`, `can`, `i2c`, ...), so scripts and tests need no scope.

| Part | Status |
|---|---|
| Link, `Scope.device()` basics: `configure`, `grab`, history, log, `autodetect()` (3.4 to 7.8 s per bus) | **[device]** (`Scope.autodetect()` was run on the real scope; fast link 790 KB/s up, 3.7 MB/s down, 99 records/s with one request per record) |
| Everything else of the Python API, the CLI, the MCP server | tested against the **simulator** (`--sim`); MCP `--device` is "not yet run against it" |
| Vertical front end through the library, the CLI and the MCP tools (`vertical_state`, `set_vertical`, `autorange`, `restore_vertical`) | **[host]**: the simulated front end of `opentrace` and the host build of `otd` (same C code as on the scope, simulated analog stage). **Not run on the real scope**: no relay was ever switched by these calls on the hardware |
| Hardware trigger by library, CLI and MCP (`set_trigger`: edge, pulse width, timeout) and software events (`find_event`, `count_events`, `arm_event_trigger`) | **[host]**: simulator and the host build of `otd` (same C code as on the scope, including the firmware's software trigger for the device backend). The pulse and timeout triggers and the glitch software trigger were measured on the real scope ([chapter 6](06-trigger.md)); **the library, CLI and MCP path to them was not run on the real scope** **[open]** |
| Horizontal position and zoom window, trigger hold-off through the library, the CLI, the MCP tools (`horizontal_info`, `set_horizontal_position`, `reset_horizontal_position`, `set_holdoff`, `set_trigger(holdoff_ns=)`, CLI `horizontal`, MCP `get_horizontal_position` / `set_horizontal_position`) and the web Horizontal widget | **[host]**, Experimental: simulator, the host build of `otd` and the JavaScript simulator. A display setting of the scope (nothing is written to the FPGA); **not run on the real scope**, and the hold-off effect on a real burst signal was not measured **[open]** |
| Web app | workbench with all widgets, tested against its own JavaScript simulator only (`node web/tests/run.mjs`; the bus decoders are also checked against the Python library with `python3 web/tests/crosscheck.py`), not against the real scope |

## The USB link

The scope's rear USB-B port appears as device `049f:505a`. The frame format is the one the scope's USB bridge already uses (so existing PC tools can talk to it): a head byte (`S` / `C`), a length, a command, a payload and a checksum, little endian.
The scope driver answers one request late, so clients send a tiny packet right behind each request (`hantek.KICK`, handled by our tools; if you write your own client, do the same). The original program's protocol needs about 100 ms between commands; `otd`'s fast path has no such pause. Only one program may hold the interface (close the browser app before the Python tools).

**Security: the USB link is not authenticated, except for the shell.** `0x11` (shell, any command as root) is served only for a **paired** client ([below](#pairing-for-shell-access)). The original program's own shell is open: anyone with the cable can still replace the firmware or brick the scope while that program runs. Treat the USB cable like a root console.

While a link command that changes something runs, an orange **`REMOTE`** badge shows in the top bar and a ticker at the top left of the grid lists the last four commands (`UI_KEY HZ-TBADD`, `CONFIG tb=14 lv=10`, repeated ones merged as `x3`); lines vanish after 8 s. STATUS and other passive commands do not show it.

### The commands (summary; every payload is in [reference.md](reference.md))

`0x00` echo, `0x10` read file, `0x11` shell, `0x50` write file, `0x60` write registers (whitelist), `0x61` read registers, `0x62` acquire one record (4064 samples per channel), `0x63` / `0x64` throughput helpers, `0x65` write into the frame buffer, `0x66` screenshot (the picture of the screen, Experimental), `0x70` CONFIG, `0x71` STATUS, **`0x72` UI_KEY**, `0x73` CARD, `0x74` DETECT,
`0x75` HISTORY, `0x76` LOG, `0x77` CURSOR / measurement table, `0x78` REF, `0x79` MASK, `0x7a` SPEC, `0x7b` TREND, `0x7c` AFE and `0x7d` RAW (gated writers for the analog stage, closed by default, bring-up only), **`0x6e` INSIGHT** (ops 0 .. 20: annotations, tips, tour, guide, bus view stats, setups, golden bus, performance counters), `0x7e` quit.

**`UI_KEY [key u16]`** executes exactly the logic of a panel key (the key index 0 .. 48, see [reference.md](reference.md)): a script can press every key. Differences from a hand: `FN-n` means **entry n** of the open page (0-based over all columns) while the panel's F1 .. F5 press the rows of the active column; `FN-MZERO` is "close menu and popups" (with the bus view or the tour it acts like the V0 click);
every `FN-MRIGHT` / `FN-MLEFT` is exactly one V0 step (no quadrature accumulation). The panel's V0 click and hold exist only through the key register.

## Pairing for shell access

The shell command of the link runs anything on the scope's Linux. So that a web page that happens to get USB access to the scope cannot do that, our firmware runs it, and the other commands that read or write any file or can stop the service (file read `0x10`, file write `0x50`, RAW `0x7d`, quit `0x7e`), **only for a PC that was paired once** with a press of a key at the scope. Measuring, trigger, CONFIG, the vertical stage (with its guards), keys, history, log, references and screenshots need no pairing and ask nothing (the table of every command is in [host_api.md](../host_api.md#11-shell-access-pairing-link-commands-0x51-pair-and-0x52-auth)). The lock exists in `otd`; the first installation (which uses the original program's shell) needs no pairing, an update of an installed firmware does once: `tools/install.py` offers it.

1. On the PC: `python3 -m opentrace --device pair` (or `Scope.pair()` in a script). The scope shows a **large question over everything**: `A PROGRAM WANTS SHELL ACCESS TO THIS SCOPE: <name>. This lets it run any command on the scope.`
2. **The MATH key blinks** (and its name is written large on the screen, so the question also works when the LED does not). Press **MATH** to allow, **any other key** to deny. You have 30 s; then the PC is told `timed out`.
3. The scope hands the PC a random token; the PC keeps it in `~/.config/opentrace/tokens.json` (file mode 0600) and sends it with every shell command. **Once per PC and scope, then permanent**: nothing asks again after a restart.

What else you should know:

* **Only a key at the scope counts.** A key sent over the link (`UI_KEY`, the injected key codes) does not answer the question, so a program cannot answer for itself. The measurement keeps running during the question; only the question's rectangle and the keys are taken.
* **Flood protection:** one question in 10 s at most; three unanswered or refused questions in a row lock new questions for 5 minutes (the asking program is told `locked out, try later`). PCs that already have a token are not affected.
* **Up to 8 PCs.** When the list is full a new question is refused (`list full: revoke one on the scope`).
* **Revoke:** `python3 -m opentrace --device pairings --revoke` (this PC's token revokes itself), or **UTILITY > REVOKE ALL** at the scope (asks you to confirm with the blinking key). **UTILITY > PAIRED CLIENTS** lists the names and ages. `opentrace pairings --list` shows the tokens kept on the PC (names only).
* **Nothing secret is stored on the scope:** `/own/ui/paired.cfg` holds a SHA-256 of each token with its name and times, never the token. If the file cannot be written, or `/dev/urandom` is missing, the scope allows nothing and says why.
* Without a token the shell answers `not authorized (pair first)`; `opentrace diag` still works and leaves the shell based fields out ("pair for the full report"). The web app pairs as well ([below](#pairing-in-the-browser)).
* **[host]** the whole flow is tested in the host build; **[open]** the press at the real panel and the blinking MATH LED were not tried on the scope.

### Pairing in the browser

The web app ([web/README.md](../../web/README.md), "Pairing in the browser") needs the pairing for two things: the **Install** tab (an update of an installed `otd`) and the **full diagnosis**. Open the section **Pairing** (Install tab, Diagnosis tab, or the widget *Pairing*), type a short name if you like, click **Pair this browser** and press the blinking **MATH** key at the scope within 30 s. The page shows the time left and what to do for every failure (another key pressed, no press in time, locked out after three unanswered questions, list full, the scope cannot write its file, no random source). The installer and the diagnosis ask for it by themselves when they need it; an update on a running `otd` goes on right after the key press. Without it the diagnosis still makes a report and leaves the shell fields out ("shell is locked: pair for the full report"); the Report tab then offers to pair and run again.

The token stays **only in this browser**, in the IndexedDB of this page's address (another page or port cannot read it), once per scope, and is never part of a log, a report or a ticket. **Revoke this browser** in the same section removes it; **UTILITY > REVOKE ALL** at the scope removes every client. **[host]** against the simulator and the C code's host build; **[open]** the press at the real panel and the real USB timing.

Protocol, errors and an example: [host_api.md section 11](../host_api.md#11-shell-access-pairing-link-commands-0x51-pair-and-0x52-auth).

## Python API

```python
import sys; sys.path.insert(0, "tools")
from opentrace import Scope

sc = Scope.sim("uart")                 # Scope.device() for the real scope
sc.configure(timebase="auto", trigger={"slope": "fall", "level": "auto", "mode": "auto"})
rec = sc.grab()
sc.measure(rec)["freq_hz"]; sc.decode(rec=rec)[0]["text"]
```

Run from `tools/` or with `PYTHONPATH=tools`. `Scope` has: `configure` (time base, edge / pulse / overtime trigger, level in counts or volts), `capture`, `grab`, **history** (`history_info`, `history_goto`, `history_get`, `history_search`, `history_live` = the software trigger, `history_next`), **log**, **cursors**, **measurements**
(SI units), **references** (`ref_store`, `ref_show`, `ref_get`, `ref_put`, ...), **mask** (`mask_set`, `mask_status`, `mask_log_rows`), **math and filters**, **spectrum peaks and bins**, **trend**, `measure`, `fft`, `histogram`, `insights`, `decode`, `decode_long` (stitched decode of many records: UART text, CAN telegrams, DMX universe, WS2812 strips, with every blind time marked as an unseen gap),
`find_pattern`, `search`, `sweep`, `watch`, `auto_timebase`, `autodetect`, compression, `record` / `load`, and the vertical front end: `vertical_state()` (read only), `set_vertical(channel, vdiv= | coupling= | bw_limit= | position= | enabled= | probe= | invert=)` (one guarded change per call, waits for the relays, reads the state back), `vertical_snapshot()`, `restore_vertical()`, `with scope.vertical_scope():` and `autorange(channel)` ([host_api.md](../host_api.md), section 3.1); the horizontal position of the display and the trigger hold-off: `horizontal_info()`, `set_horizontal_position(position_div= | position_s= | position_samples= | delay_s=, zoom=, center=)`, `reset_horizontal_position()`, `holdoff_info()`, `set_holdoff(ns= | us= | ms= | s= | step=)` ([chapter 3](03-main-view.md), [chapter 6](06-trigger.md); Experimental). The simulator raises `TransportError: command 0x.. not supported by simulator` for the device-only commands (history, log, references, mask, math, spectrum, trend).
Setups A / B, the bus view settings and the insight ops have **no Python wrapper** (use the raw link command `0x6e`).

Limits of the library: records are 4064 samples per channel (trigger at index 2022), dead time costs about 10 ms between records. Volts use the real V/div and probe factor of the scope when it can be read (every record carries `vdiv`, `probe` and `vdiv_source`: `device` or `software`); a `vdiv` you pass is only a fallback for a scope that cannot be read, and the output says so. The library **never opens the gate of the analog writer, never arms it and never cold-starts it**; without a human having done that (or the `-K` start) a vertical change fails with `gate_closed` / `not_armed`.

## Command line

```
python3 -m opentrace [--sim SOURCE [--sim-opt k=v ...] | --device] [setup options] COMMAND [options] [--json]
COMMAND: info | sources | capture | measure | insights | decode | decode-long | sweep | watch | fft | record | search | trigger | find-event | watch-event | compress | diag | vertical | horizontal | autorange | screenshot | pair | pairings | mcp
```

Run from `tools/`. **Nothing is written to the scope unless a setup option is given or an acquisition starts.** Exit codes: 0 ok, 2 usage, 3 no record, 4 `tools/analysis` missing, 5 device error, 6 a vertical change was refused, 7 the hardware cannot do the trigger setting asked for, 1 `find-event` found nothing. Examples:

```
python3 -m opentrace --sim sine --sim-opt freq=2e3 --timebase 14 measure --json
python3 -m opentrace --sim uart --timebase auto --slope fall --level auto decode --json
python3 -m opentrace --device decode-long --history --records 200 --protocol can --can-db ids.json
python3 -m opentrace diag                       # support report, read only (chapter 18)
python3 -m opentrace --device screenshot out.png   # the picture of the scope's screen as PNG (Experimental, chapter 2); nothing is written to the scope
python3 -m opentrace --device trigger --type pulse --when '>' --width-ns 400 --polarity pos --level-v 1.2 --mode normal --capture 5   # hardware pulse width trigger
python3 -m opentrace --device find-event --condition glitch --width-ns 500 --timeout 60   # software trigger, stop on match; exit code 1 if nothing was found
python3 -m opentrace --device watch-event --condition glitch --width-ns 500 --duration 60 # count, rate, intervals, dead time
python3 -m opentrace --device vertical --state  # V/div, coupling, bandwidth, position, relay quota, gate: read only
python3 -m opentrace --device vertical --set ch=1 vdiv=0.5 coupling=ac    # one guarded change after the other; --restore goes back
python3 -m opentrace --device horizontal --div 1 --zoom 4                 # the display window one division to the right, x4 (Experimental, display only); --center, --us, --samples, --delay-us
python3 -m opentrace --device trigger --holdoff-ms 0.02                   # trigger hold-off 20 us (100 ns .. 10 s)
python3 -m opentrace --device autorange --channel 1 --max-changes 4       # V/div for 60 .. 80 % of the grid
python3 -m opentrace --device pair --label "my laptop"                # shell access: press the blinking MATH key at the scope (once per PC)
python3 -m opentrace pairings --list                                      # the tokens this PC holds (names only); --revoke, --forget
```

Simulator sources: sine, square, pwm, uart, can, dmx, i2c, spi, ws2812, ringing, burst, dc, noise, onewire (`python3 -m opentrace sources`); every source accepts `glitch_every_ns`, `glitch_width_ns`, `glitch_amp`, `glitch_phase_ns`.

## MCP server (for AI assistants)

```
cd tools && python3 -m opentrace mcp --sim sine          # simulator
cd tools && python3 -m opentrace mcp --device            # real scope (not yet run against it)
options: --rate-limit N (tool calls per second, default 30)  --max-request-bytes N (default 1 MiB)  --max-vertical-changes N (default 20)  --timebase --slope --mode --level --vdiv
```

Client configuration (the JSON most MCP clients use; adjust the path):

```json
{ "mcpServers": { "opentrace": { "command": "python3", "args": ["-m", "opentrace", "mcp", "--sim", "sine"], "cwd": "/path/to/publish/tools" } } }
```

Tools: `describe`, `explain_state`, `set_timebase`, `set_trigger`, `capture`, `measure`, `insights`, `decode`, `find_edges`, `search`, `find_event`, `count_events`, `autoset`, `vertical_state` (read only), `set_vertical`, `autorange`, `restore_vertical` (guarded vertical changes), `get_horizontal_position` (read only), `set_horizontal_position` (position, zoom, centre of the scope's display window: a display setting, no `confirm` needed), `read_log` (the server's own audit trail, or the device's measurement log, read only), `sim_set_source` (simulator only); resources `opentrace://capabilities` and `opentrace://state`. Results are JSON text with units in the names; sample data is opt-in and always decimated, min / max reduced, edge-coded or compressed.
**Safety:** no tool touches registers, the shell, files, the installer or firmware; errors come back as results with a `hint`, never crash the server; limits: request line 1 MiB, result 256 KiB, 20 records per call, 30 calls per second. The server is sequential: one client per scope.
**Vertical tools:** they use the same guarded firmware paths as the knobs. **No tool opens the gate** (`-K` is a human step: [chapter 4](04-channels.md)), none cold-starts, none reaches a register. Every hardware change needs `confirm: true`, changes one setting, is refused before it starts when the relay quota (40 per 10 minutes, shown as `relay.remaining` in `vertical_state`) does not suffice, and counts against a budget of **20 changes per session** (`--max-vertical-changes`). The tools are rate limited each (0.2 s, 1 s, 2 s, 5 s between calls of `vertical_state`, `set_vertical`, `restore_vertical`, `autorange`) and every call is in the audit trail (`read_log`) with what changed and what quota was left. Never leave unknown or large signals on the inputs; the server cannot see what is connected.
There is no on-device audit trail or remote arbitration yet; use the MCP server unattended only with the simulator or with a human watching the scope.

## Catch a rare event (AI flow)

An agent that has to find something that happens only now and then should **describe it to the trigger first** and use the dead-time-prone search last:

1. **Hardware trigger, if the event has a width.** A pulse that is too narrow or too wide, a signal that stays low too long: `set_trigger` with `type` `pulse` (`when` `<`, `>`, `=`, `!=`; `width_ns`; `polarity` `pos` = high pulse, `neg` = low pulse) or `type` `timeout` (`width_ns`, `polarity`) and `mode` `normal`; then `capture` (it waits for the event and returns the record with the event at the trigger point) or `count_events` **without a condition** to count the records over time. The FPGA watches at full sample rate; only the read-out after each record is blind. `level_v` sets the threshold in volts of CH1 (`level_counts`: counts, 25 per division). Limits: source **CH1 only**, no hold-off setting, no trigger coupling, no noise rejection: `set_trigger` refuses them (`kind: not_supported_by_hardware`) and the `hint` names the alternative.
2. **Software event, if it has not.** A glitch, a runt, a wrong number of edges, a level, a record that differs from the last one, or anything on CH2: `find_event` (`condition` `glitch`, `runt`, `wider`, `narrower`, `edges`, `level`, `differs` with `width_ns`, `runt_pct`, `edge_count`, `level_counts` / `level_v`, `delta_counts`; `channel` 1 or 2; `timeout_s`). It takes record after record, stops at the first one that holds the event and returns it with the position of the event in ns relative to the trigger point and its time on the scope clock.
3. **Read the dead time.** Every answer says how much of the time was **not** observed: between two records the scope is blind (about 12 ms on the real scope). At timebase 14 (records of 1.6 ms) 89 % of the time falls into the gaps, a single occurrence is seen with a probability of about 11 %, and a periodic event has to occur about 20 times to be seen at least once with 90 % certainty. `stats.observed_fraction`, `stats.dead_time_fraction`, `stats.occurrences_for_90_percent` and the `note` say so; an empty result starts with `No event in the records looked at.`. A slower timebase puts more time into each record (timebase 20: 163 ms, more than 90 % observed), and with `backend` `device` the firmware tests the records in its own loop (no USB request per record, the scope stays stopped on the hit).
4. **Count and time it.** `count_events` with the same condition for `duration_s` seconds: `count`, `rate_per_s_estimate` (per second of observed time) with `rate_uncertainty_per_s`, `intervals_s` and the dead time. The intervals of events seen are multiples of the true period when some were missed.
5. **Narrow it down.** From the hit record (its width in `width_ns`) set a hardware pulse trigger for exactly that width and let the FPGA wait for it.

A conversation for *"find the glitch that shows up every few seconds"* (example values):

```
set_timebase   timebase 18                                        (records of 40 ms hold the glitch, the pulses are 10 us per sample)
find_event     condition glitch, width_ns 500, timeout_s 60, max_records 3000
  -> matched: true, events[0] = glitch, width_ns 400 at time_ns -812000 (re. trigger point), stats.observed_fraction 0.77
count_events   condition glitch, width_ns 500, duration_s 60
  -> count 11, rate_per_s_estimate 0.18 +- 0.05, intervals_s.median 5.2
set_trigger    type pulse, when '<', width_ns 600, polarity pos, mode normal   (hardware: waits for that pulse, no gaps)
capture        records 1                                           (the record with the glitch at the trigger point)
```

The same from the command line: `python3 -m opentrace --device find-event --condition glitch --width-ns 500 --timeout 60`, `python3 -m opentrace --device watch-event --condition glitch --width-ns 500 --duration 60`, `python3 -m opentrace --device trigger --type pulse --when '<' --width-ns 600 --polarity pos --mode normal --capture 3`. Details and every field: [host_api.md](../host_api.md) section 3.2.

## Web app

A static page (`web/index.html`, no backend, no build step, no external scripts) that talks to a scope running `otd` over **WebUSB**: a workbench of windows you place yourself (scope view, control panel, measurement cards, cursors, spectrum with THD and waterfall, histogram, link log, and the analysis windows below; snapping to a grid, saved and exported layouts, presets, light and dark theme), a diagnosis (read only; the shell based fields need the pairing of the browser with the scope), a support report as `.json` and as a Markdown ticket, the pairing section, and a simulator (`?sim=1`) that locks its shell like the scope does.

The analysis windows work on the record the scope views show:

* **Bus decoder:** decodes UART, I2C, SPI, CAN, CAN FD, LIN, Modbus RTU, DMX512, WS2812 and 1-Wire from the shown record, recognises the bus by itself (a card names the protocol and the evidence), draws a timeline with bit raster and fields, lists the packets with filter and search (`id=0x123`, `addr=0x48`, `byte=AA`, `text=ok`, `err`), and offers the view that fits the bus: terminal text, CAN ID table with bit-change heat map, DMX universe grid, LED strip or matrix, I2C / SPI / 1-Wire transactions. A click on a packet scrolls and marks the scope views. Export as CSV, JSON and VCD (readable by PulseView).
* **History, Trend, Events, XY, Eye, Math:** film strip of the stored records with pin, compare and search (glitch, runt, frequency, text); a trend log of any measurement over minutes to hours with limits and CSV; a table of glitches, runts, ringing and bus errors; CH1 over CH2; an eye diagram of a serial signal; a math channel with an expression editor (no script execution).
* **Record and replay, Setups, AI panel:** record the records in the browser, save them as a file and play them back through the same windows; named setups that are applied only through the guarded CONFIG command; a plain-words explanation of the state and a marked log of what an agent or the app sent.

```
cd web && python3 -m http.server 8765      # then open http://localhost:8765/ in Chrome, Edge or Opera and click "Connect scope"
```

* **Vertical stage and front panel (web):** the *Vertical* widget sets V/div, coupling, 20 MHz limit, position, probe, invert and channel on / off one change at a time, shows the relay quota (`34 of 40 changes left (10 min)`), the gate and why it is closed, has Autorange (at most 4 changes), Restore and a session limit (20 by default). It uses the same commands as `opentrace.vertical` (link command `0x7c` ops 5 .. 8, and the channel menu keys of `UI_KEY 0x72` for the software settings). A closed or unarmed gate locks the analog controls with the reason; **the page never opens the gate, never arms and never cold-starts the front end** (`tools/afe.py` and the `-K` boot stay the human steps). The *Front panel* widget draws the panel; only 20 listed keys are sent, everything else is grey. Controls stay locked until **Enable control** is ticked. Only the simulator was used: **[open]** on the real scope.
* **Guarded by construction:** `js/protocol.js` refuses every request not on a short allow list (echo, STATUS, ACQUIRE of one record, LOG reads, the AFE status, register reads of the read-back table, a shell allow list) and allows one write, the CONFIG command with exactly the fields time base, trigger and RUN / STOP / SINGLE (the firmware validates each value). There is no code path that writes a register or a file; V/div, coupling and position are shown, never changed. With a real scope the controls stay locked until you enable them.
* **Browsers:** Chrome, Edge, Opera (desktop). Firefox and Safari have no WebUSB: use `python3 -m opentrace diag` and load the resulting file in the **Report** tab.
* **Linux:** the kernel binds `cdc_subset` to the scope; install `tools/70-hantek-dso.rules` (untested with the real scope), replug. **Windows:** install the WinUSB driver with Zadig (other PC software then no longer finds the scope until the old driver is restored). **macOS:** should work without setup. All untested.
* The Python tools and the browser cannot hold the interface at the same time.

## Other tools you may meet

| Tool | What it does |
|---|---|
| `tools/ownctl.py` | status, `enable` / `disable`, `novendor`, `commit`, `reboot` ([chapter 1](01-install.md)) |
| `tools/otd_check.py` | function test of `otd` (STATUS, CONFIG round trip, `--sleep`) |
| `tools/accept.py` | on-device acceptance run that needs a generator ([INSTALL.md](../INSTALL.md)) |
| `tools/perf_probe.py` | wfm/s, insight and overlay cost, CPU share (annotate mode switched through `0x6e` op 1 and restored) |
| `tools/fbgrab.py NAME` | screenshot of the real display (reads the frame buffer through a shell command, slow; for the screen of a running `otd` use `opentrace screenshot`, link command `0x66`) |
| `tools/afe.py` | **gated** analog-stage writer for the human steps (`enable`, `arm`, `cold`) and for bring-up; channels are called **1 and 2**, the output is labelled (CH1 / CH2, V/div as number and text, coupling, bandwidth limit, position, relay count). It carries a security warning ([chapter 4](04-channels.md)) |
| `esp32/bus_sim`, `esp32/dac_demo` | an ESP32 plays 16 bus modes (UART, CAN, I2C, SPI, 1-Wire, DMX, WS2812, glitch, ...) on its two DACs into the scope inputs (0 .. 3.3 V) |

## Tips

* Develop against the simulator first (same code, `Scope.sim(...)`), then switch to `Scope.device()`.
* For a long gap-free text stream use `decode_long(200, history=True)` (it joins records only where the line was idle and tells you what it did not see: read `status` and `reasons`).
* Prefer `--samples edges` or `minmax:K` and the measurement dicts over raw sample lists when handing data to someone else.
* If a link command returns nothing or the link seems stuck: [chapter 19](19-troubleshooting.md).

## Limits

* The simulator models the vertical front end only as far as the rules and the gain (range, coupling, position, invert, relay quota); it does not filter for the bandwidth limit, and does not model CH2 as a trigger source (the hardware has none) nor the effect of the hold-off on the trigger (only its value); its signals are idealised. The source `rare` gives events of a known rate for tests.
* Software events are blind between records (stated in every result); the hardware trigger is the better tool for anything with a width. Trigger coupling and noise rejection do not exist in the hardware; the hold-off is a setting (`set_trigger(holdoff_ms=)`) and events have a software hold-off (`holdoff_s`).
* Frequencies below about two periods per record or above about a quarter of the sample rate cannot be measured; one record rarely holds a whole long message.
* A shell child of `otd` is killed after 6 s; never `sleep` more than 5 s in a link shell command.

# Host API: `opentrace` (Scope, simulator, CLI)

*A Python library and command line to run the DSO5072P with our firmware from a PC, built for scripts and AI
assistants. Everything works without hardware through a simulator that behaves like the device.*

The simulator and all tests run offline. The device transport talks to the scope's USB link
(`tools/tbtrig.py`, `tools/ownd_client.py`); `configure`, `grab`, history and log commands run through `otd`.
Chapter 17 of the manual ([Remote and AI](manual/17-remote.md)) shows the typical flows; this page is the reference.

## 1. Layout

```
tools/opentrace/
  transport.py   Transport (abstract), OwndTransport (real scope), SimTransport (simulator)
  sources.py     signal sources for the simulator (sine, square, pwm, uart, can, dmx, i2c, spi, ws2812, ringing, burst, dc, noise, onewire, rare)
  scope.py       Scope: configure / capture / measure / fft / histogram / insights / decode / search / sweep / watch ...
  record.py      Record: one acquisition (numpy int8, 4064 samples per channel)
  trigger.py     hardware trigger and events: set_trigger / trigger_info / arm_event_trigger / count_events / resume_run (mixed into Scope)
  events.py      the event conditions of the software trigger (wider, narrower, glitch, runt, edges, level, differs), port of the firmware's test
  vertical.py    vertical front end: vertical_state / set_vertical / snapshot / restore / vertical_scope / autorange (mixed into Scope)
  frontend_sim.py  simulated analog front end with the rules of the firmware (gate, relay quota, order of the relays)
  measure.py     plain numpy measurements (no dependency on tools/analysis)
  compress.py    lossless (delta + varint), min/max decimation, edge list
  storage.py     .npz / .jsonl recordings
  cli.py         python3 -m opentrace
  mcp_server.py  python3 -m opentrace mcp: MCP server for AI clients (JSON-RPC over stdio, standard library only)
tools/tests/test_opentrace_*.py   pytest, simulator only
```

Optional: `tools/analysis/` (signal classification, bus decoders, insight cards, timebase suggestion) is imported
lazily by `insights()`, `decode()`, `decode_long()` and `configure(timebase="auto")`. If it is missing those calls raise
`AnalysisMissing` with the expected path; everything else keeps working. 

Run from `tools/` (the package lives there next to `tbtrig.py`), or set `PYTHONPATH=tools`:

```
cd tools
python3 -m opentrace --sim sine capture --json
cd .. && python3 -m pytest tools/tests -q
```

## 2. Transports

| Method | Meaning | Device mapping |
|---|---|---|
| `write_regs(items)` | list of `(register, value)` or `("sleep", 10 us units)`; raises `IOError` if refused | `tbtrig.write_regs` (ownd 0x60) |
| `read_regs(first, count)` | list of 16-bit values | `tbtrig.read_regs` (0x61); FIFO 0..3 and 0x0e are refused |
| `acquire(delay_us, timeout_ms)` | `(info, ch1, ch2)`; `info["ok"]` False and channels None on timeout | `tbtrig.acquire` (0x62) |
| `shell(cmd)` | run a command on the device; the firmware runs it only for a paired PC (section 11): `ownd_client.shell` sends the stored token, `ShellNotAuthorized` says what to do | `ownd_client.shell` (0x11, inside AUTH 0x52 when the scope asks for a token) |
| `pair_request(cmd, payload, token=None)` | PAIR (0x51), with a token inside an AUTH frame (0x52): the calls of `Scope.pair()`, `pairings()`, `unpair()` | `ownd_client._request` |
| `status_payload()`, `afe_request(payload)`, `key_request(key)`, `sleep(s)` | the vertical front end: STATUS (0x71), AFE (0x7c) and UI_KEY (0x72) of the device service; the simulator answers them from `SimFrontEnd` and advances its clock in `sleep` | `ownd_client._request` |

`OwndTransport()` is lazy: constructing it imports and opens nothing; the first call imports `hantek`/`tbtrig` (needs
pyusb) and opens USB. `SimTransport(source, **options)` keeps a register file written by the same register sequences
`tbtrig.configure` sends (a test checks the two are identical) and refuses the same registers as ownd's whitelist.

What the simulator reproduces: 4064 samples per channel, 25 counts per division, noise sigma 0.8 (about +-2),
rare single-sample outlier spikes (default 1 in 6000 samples, +-21..35 counts), trigger point at index 2022
(first sample after the crossing), sample period from the timebase index (`tbtrig.sample_period_ns`), edge
(rising/falling) and level triggering with level to DAC mapping (`tbtrig.level_to_dac`), auto (forced record, status
bit 6 clear, `Record.triggered` False) and normal mode (timeout), a free-running time axis with dead time between
records (read 2.1 ms plus about 10 ms request/response), and framed sources that repeat their message so that the
trigger finds a frame start. The vertical front end is modelled with the rules of the firmware (section 3.1): range gain, coupling
(AC removes the mean, GND shows zero), position, invert, the gate, the relay quota and the order of the relays; bandwidth limit and probe are state only (the bandwidth
limit does not filter the simulated signal). The pulse and overtime triggers are modelled like the hardware does (`=` window 95 .. 105 %). It does **not** model trigger coupling or CH2 as trigger source (the hardware has none), nor the effect of the hold-off on the trigger (it keeps the value, `set_holdoff`). The horizontal position and zoom of the display (link 0x77 ops 5 .. 7) and the hold-off field of CONFIG (0x70) are answered like the firmware does (`opentrace/horizontal.py`). The source `rare` gives rare events of a known rate (section 3.2). The trigger search looks through at most 600k samples; a very slow signal at a fast timebase
therefore ends as "no trigger".

Simulator options: `seed`, `noise`, `spike_rate`, `spike_amp`, `sync` (framed sources: arm in the idle gap),
`usb_ms`, `source2` (source for CH2 when the first source has no second channel), `frontend` (`closed` default: the gate is closed, the state can be read and nothing written,
like a scope on which no human opened anything; `live`: like a scope started without the original program, everything works; `off`: a firmware without the commands),
`relay_window_s` (window of the relay quota, default 600), plus the options of the source
(`python3 -m opentrace sources` lists them). Every source accepts `glitch_every_ns`, `glitch_width_ns`,
`glitch_amp`, `glitch_phase_ns` to inject a periodic narrow pulse on CH1 (for `search`/`watch` exercises).

## 3. Scope API

```python
import sys; sys.path.insert(0, "tools")
from opentrace import Scope

sc = Scope.sim("uart")                 # Scope.device() for the real scope; Scope(transport) for your own
sc.configure(timebase="auto", trigger={"slope": "fall", "level": "auto", "mode": "auto"})
rec = sc.grab()                        # one Record; sc.capture(n) -> list
sc.measure(rec)["freq_hz"]; sc.decode(rec=rec)[0]["text"]
```

| Call | Result |
|---|---|
| `configure(timebase=idx or "auto", trigger={...}, vdiv=, probe=)` | writes timebase and trigger registers; trigger keys `slope` (rise/fall), `mode` (auto/normal), `level` (ADC counts, 25 per division, or `"auto"` = middle of the signal), `level_v` (volts, uses `vdiv` of CH1), `sens`. Source is always CH1. `vdiv` is a fallback factor for volts, used only while the range of the scope cannot be read (section 3.1). Returns the applied setup. |
| `set_trigger(type=, slope=, mode=, level_counts= / level_v= / level="auto", sensitivity=, when=, width_ns= / width_us= / width_ms=, polarity=, holdoff_ns= / holdoff_ms=)` | the hardware trigger: edge, pulse width, timeout (section 3.2), with the hold-off (100 ns .. 10 s, steps of 10 ns, default 500 ns; Experimental); refuses source ch2, coupling and noise rejection with `TriggerUnsupported` (a `ValueError` with `.hint`); returns the whole trigger |
| `horizontal_info()` | read only (Experimental): the horizontal position of the scope's display window as `position_samples` / `position_s` / `position_div` / `position_text` (positive = the trigger point sits right of the screen centre, the waveform moved right), `delay_s` (= -position_s), `zoom` (1 .. 32), `window_samples`, `window_s`, `first_sample`, `limits_samples` / `limits_s` / `limits_div` at this zoom, `holdoff_ns`; a display setting: nothing is written to the FPGA and the measurements use the whole record (4064 samples, trigger point at 2022). A true trigger delay is **not** part of it and unconfirmed on the real scope |
| `set_horizontal_position(position_div= / position_s= / position_samples= / delay_s=, zoom=, center=)` | at most one position, and/or `zoom` 1, 2, 4, 8, 16, 32, or `center=True` (position 0, the press of the knob); returns `horizontal_info()`. Out of range raises `HorizontalError` (a `ValueError` with `.hint` and `.allowed`), a scope without the command `HorizontalUnsupported` (an `IOError` with `.hint`). x1: -442 .. +422 samples = -2.2 .. +2.1 divisions; the position stays the same in time when the time base changes |
| `reset_horizontal_position()` | position 0, the zoom stays |
| `set_holdoff(ns= / us= / ms= / s= / step=)`, `holdoff_info()` | the trigger hold-off through CONFIG (registers 0x0a / 0x0b only); `step=+1` / `-1` goes along the 1-2-5 series |
| `trigger_info()` | the hardware trigger as the scope has it: type, level in counts and volts, condition, width, limits, warnings |
| `arm_event_trigger(condition, params, max_records=300, timeout_s=None, stop=True, channel=1, max_hits=1, holdoff_s=0, backend="auto", resume=False)` | software trigger with stop on match: `EventResult` with the hit record(s), the position of the event and the dead-time statistics (section 3.2) |
| `count_events(condition=None, params, duration_s=10, max_records=2000, channel=1, holdoff_s=0, backend="auto")` | how often, at what rate, at what intervals (section 3.2); without a condition the records of the hardware trigger are counted |
| `vertical_state()` | read only: both channels with range, probe, V/div as shown, coupling, bandwidth limit, position, on / off, invert; relay count and remaining quota; gate (open or why not); session counters (section 3.1) |
| `set_vertical(channel, vdiv= / coupling= / bw_limit= / position= / enabled= / probe= / invert=)` | ONE guarded change per call, waits for the relays, reads the state back, returns it plus `change`; errors `VerticalError.kind` (section 3.1) |
| `vertical_snapshot()`, `restore_vertical(snapshot)`, `with vertical_scope():` | save the vertical settings and bring them back (also after an exception) |
| `autorange(channel, max_changes=4, fill=(0.6, 0.8), ...)` | choose V/div automatically; returns the protocol of every step |
| `arm()` | no-op that makes sure the registers are written (the device arms inside every acquire) |
| `capture(n=1, raw=False, timeout_ms=3000, skip_timeouts=False)` | list of `Record`; `raw=True` keeps spikes in `ch1/ch2` (the original data is always in `raw1/raw2`); a timeout raises `AcquisitionTimeout` |
| `grab()` | one `Record` |
| `measure(rec, channel=1|2|"both")` | dict: `freq_hz, period_s, freq_source, vpp, vmin, vmax, vmean, vrms, vac_rms` (counts, `*_v` twins in volts), `duty, rise_ns, fall_ns, overshoot_pct, edges, kind_hint (flat/analog/logic/noise), regular, edge_limited` |
| `fft(rec, channel, window="hann", peaks=6, full=False)` | `peaks` (freq, amplitude in counts, dB), `thd_pct`, `bin_hz`, `nyquist_hz` |
| `histogram(rec, channel, bins=64)` | counts, modes, `low_level/high_level`, `bimodal` |
| `insights(rec)` | list of insight cards from `tools/analysis` (title, lines, severity, action) |
| `decode(protocol="auto", rec, channel=1, **opts)` | list of results (`label, confidence, text, params, frames`); protocols uart, can, dmx, ws2812, onewire, i2c, spi; options go to the decoder (`baud=115200`) |
| `decode_long(records=20, protocol="auto", channel=None, history=False, can_db=None, **opts)` | stitched decode of many records: `records` = number to capture (raw), a list of `Record` / dicts, or with `history=True` the newest N records of the device history (`None` = all, through `history_get`); returns a dict: `telegrams` (time, source record, `complete` / `partial`, `check` = CRC / parity / ACK, `text`, `hex`, CAN `diff`, `layers` such as I2C device name, CAN signal names, AT / Modbus), `gaps` and `coverage` (every blind time as `unseen gap` with estimated length, `seen_pct`, ASCII bar), `universe` (DMX, 512 slots with age) or `pixels` (WS2812 with LED index), `streams.text` (UART text with gap markers). Options: `uart_mode`, `idle_chars`, `max_join_gap_ms`, `dmx_slots`, `leds`, `order`, `min_conf`. `as_object=True` returns the `StitchResult`. Without a configured timebase the simulator sources get one that resolves them (`SIM_DECODE_TB`) and the start edge as trigger |
| `find_pattern(pattern, rec, ...)` | template waveform (array), bit string with `bit_ns`, or text/bytes in the decoded stream; matches with score and time relative to the trigger |
| `search(condition, max_records=200, max_time_s=None, stop_after=1)` | capture until `glitch`, `runt`, `forced`, `bytes=TEXT`, `freq<N`, `vpp>N`, `duty<N`, `edges>N` ... or a callable matches; returns hits with the record |
| `sweep(param, values, metrics, channel, records)` | table of measurements while `timebase`, `level`, `level_v`, `slope`, `mode`, `sim.<option>` or a custom `setter` runs through `values`; `.table()`, `.to_dict()`, `.column(name)` |
| `watch(records=, duration_s=, tol=0.05, baseline=5, on_event=)` | events `change`/`recovered` (a metric left +-tol around the baseline), `timeout`, `forced`, `glitch` |
| `compress(rec, mode)`, `decompress(bytes)`, `compression_report(rec)` | see section 5 |
| `record(path, n)`, `Scope.load(path)` | `.npz` (arrays plus JSON meta) or `.jsonl` (header line, one record per line) |
| `info()` | setup, limits, transport state, counters |

`Record`: `ch1, ch2` (int8), `raw1, raw2`, `timebase`, `period_ns`, `trigger_index` (2022), `triggered`,
`timestamp_s`, `time_ns()` (axis relative to the trigger), `volts(ch)`, `to_dict(samples="full|none|minmax:K|edges|lossless")`.

Spike handling: `raw=False` replaces isolated single-sample outliers (more than 12 counts from the median of three).
A real glitch that lasts one sample looks the same, so use `raw=True` when you hunt glitches. `search("glitch")`
reports pulses of 2..8 samples and ignores single-sample outliers.

`timebase="auto"` scans one index per decade (12, 15, 18, 21, 9), takes the first that shows a regular frequency
(then puts about 4 periods into the record) or many edges (then at least about 6 samples into the shortest pulse),
and asks `tools/analysis` for a better value when it recognises a bus with confidence above 0.7. It is a heuristic:
for bursts and unusual protocols set the index yourself.

### 3.1 The vertical front end (V/div, coupling, bandwidth, position, channel on / off)

```python
sc = Scope.sim("sine", frontend="live")            # Scope.device() for the scope; "live" = like a scope started without the original program
st = sc.vertical_state()                           # read only
st["channels"]["ch1"]  # {'range_index': 5, 'input_vdiv_v': 0.1, 'probe': 10, 'vdiv_v': 1.0, 'coupling': 'dc', 'bw_limit': False, 'position_div': 0.0, 'enabled': True, ...}
st["relay"]            # {'changes_in_window': 0, 'limit': 40, 'remaining': 40, 'window_s': 600, 'wait_s': 0}
st["gate"]             # {'writable': True, 'live': True, 'armed': True, 'fault': False, 'reason': None, ...}
sc.set_vertical(1, vdiv=0.5)                       # one setting per call; returns the new state plus st["change"]
with sc.vertical_scope():                          # the settings come back at the end, also after an exception
    sc.autorange(1)
    rec = sc.grab()
```

**Channels are called 1 and 2 everywhere.** `vdiv` and `vdiv_v` are the volts per division **as shown on the scope** (range at the input x probe factor): with a 10x probe the eleven ranges are
0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50 V/div (2 mV .. 5 V/div at the input); `input_vdiv_v` is the value at the input. Position is in divisions (+ up, at most +-4, the visible grid;
`position_counts` takes counts, 25 per division).

| `set_vertical` parameter | Values | Relay changes (count against the quota) |
|---|---|---|
| `vdiv` | a 1-2-5 value of the table above (1 % tolerance); the library walks one range per firmware call like the knob, at least 100 ms apart | 1 when the 1:25 divider is crossed (between 200 mV and 500 mV at the input), else 0 |
| `coupling` | `dc`, `ac`, `gnd`; DC and GND only through AC | 1 per step: dc <-> ac 1, ac <-> gnd 1, dc <-> gnd 2 |
| `bw_limit` | `True` = 20 MHz limit | 1 |
| `position` / `position_counts` | -4 .. +4 div | 0 |
| `enabled`, `invert`, `probe` (1, 10, 100) | software settings of `otd`, pressed through the menu keys of the channel page (UI_KEY); refused with `menu_busy` when a menu is open on the scope | 0 |

Rules: exactly one setting per call; the ranges below 20 mV/div at the input need `allow_sensitive=True`; `max_relay_changes=N` refuses a change that needs more; the whole change is checked against the
remaining quota **before** anything is written (a coupling change that needs two relays is not started with one left); after the change the library waits (`settle_s`, default 0.15 s), reads the state
back and raises `verify_failed` if it differs. `Scope.vertical_change_limit` (default none; the MCP server sets 20) caps the changes per object (`session_limit`).

**Errors** (`VerticalError`, an `IOError`; `.kind`, `.reason`, `.hint`, `.state`): `gate_closed`, `not_armed`, `channel_locked` (a hardware rule latched a fault: restart `otd`), `relay_limit` (the message
gives the wait), `sensitive_range`, `session_limit`, `menu_busy`, `too_fast`, `calibration_missing`, `no_hardware`, `unavailable` (old firmware, no answer), `verify_failed`. `VerticalValueError` (also a `ValueError`,
kind `value_not_allowed`, `.allowed`) means the value is not available and nothing was sent.

**The gate.** The library never opens the gate and never cold-starts the front end: the analog stage is controlled only on a scope started with `-K`. How the firmware lets a write through (`analog.c`, `gate_ok`):

| How `otd` was started | What lets a vertical change through | Who does it |
|---|---|---|
| without the original program (`otd -K`, `novendor` boot) | the cold start succeeded (`gate.live`); no file is needed | the start option |
| normal boot (the original program runs first) | nothing: the analog gate stays closed, `otd` does not write the analog stage | - |

In the normal boot `set_vertical` raises `gate_closed` and sends nothing; `vertical_state` and `autorange(max_changes=0)` still work. The software settings (`enabled`, `invert`, `probe`) write no register and need no gate.
In every mode the rules of the firmware stay: 10 ms between relay bits, 100 ms between range changes of a channel, divider and gain in the safe order, DC <-> GND only through AC, a hardware-rule violation latches a fault
until restart, and **at most 40 relay-bit changes in any 10 minutes** (the quota in `relay`).

**Snapshot and restore.** `vertical_snapshot()` returns a plain dict; `restore_vertical(snapshot)` brings both channels back one change at a time (software settings, range, bandwidth, coupling, position), checks the relay quota for
all of them first and changes nothing if it would not suffice; it is not counted against the session limit. `with sc.vertical_scope():` does this at the end of the block; an error of the restore is raised if the block itself
succeeded, otherwise it is kept in `sc.vertical_restore_error` and a warning is issued.

**Auto range.** `autorange(channel, max_changes=4, fill=(0.6, 0.8), records=2, allow_sensitive=False, use_last=True)` measures (the last record when it was taken with the present settings, else new ones), predicts peak to
peak and peak at each range from the gain ratios and picks the most sensitive range at which the signal stays within `fill` of the grid height (8 divisions = 200 counts) and the peak stays below 120 counts. A clipped record
(3 or more samples at the ADC limit) steps one range up (two when more than 5 % are clipped); a record under 8 counts peak to peak (the library's "flat" limit) steps the sensitivity up by two ranges, at most twice, then gives
`no_signal`. `status`: `converged`, `best_available` (the discrete ranges give no better fill, or the sensitive ranges are not allowed, or a DC offset limits it), `no_signal`, `overdriven` (clipped at 5 V/div), `max_changes`,
`relay_limit`, `session_limit`, `no_record`, `refused` (gate closed: nothing written). It returns `steps` (every measurement with fill in % and the decision, every range change with its relay cost), `changes`,
`relay_changes`, `relay_remaining` and the final `state`. Coupling, position, probe and trigger are never touched; after a stop at the relay limit the front end is in the last valid state, not half way.

**Volts.** With a readable scope (`vertical_state` works and the range is known: the scope was started with `-K`) every record carries the real `vdiv` (range x probe x the unit's
calibration, from the scope), `probe` and `vdiv_source = "device"`, and `measure()` / the MCP tools give `*_v` values with it. A `vdiv` given to `Scope(...)`, `configure(vdiv=)` or `--vdiv` is only a fallback for a scope
that cannot be read; then `vdiv_source = "software"` and `vdiv_info()["note"]` says why (`front end not armed`: the scope was not started with `-K`, or `probe factor unknown, assuming 1x` when the service does not answer). The state is cached for one second
(`vertical_max_age_s`) and read again after every vertical change. A knob turned on the scope between two reads is seen at the next read.

### 3.2 Trigger and events (rare things)

Two kinds of trigger, kept apart on purpose ([trigger_types.md](trigger_types.md), [chapter 6](manual/06-trigger.md)):

* **Hardware trigger** (`set_trigger`): the FPGA watches CH1 at full sample rate and decides which record is taken: **edge**, **pulse width** (`<`, `>`, `=`, `!=`, high or low pulse, 20 ns .. 4 s in steps of 10 ns) and **timeout** (the signal stays high or low longer than the width). The scope is blind only for the read-out after each record.
* **Software trigger** (`arm_event_trigger`, `count_events`): every record that was taken is tested, on CH1 **or CH2**: **wider**, **narrower**, **glitch**, **runt**, **edges**, **level**, **differs**. The test is the firmware's own (`history.c`), so host and scope agree. Between two records the scope is blind, and every result says how much.

| Part | Status |
|---|---|
| `set_trigger`: edge, pulse, timeout, level in counts and volts, refusals | **[host]**: simulator (register image identical to `tbtrig`) and the host build of `otd` (the C trigger unit catches glitch, runt, wide, narrow and missing pulses of the source `rare`: `tools/tests/test_otd_events.py`). The pulse and timeout triggers themselves were tested on the real scope ([chapter 6](manual/06-trigger.md)); **the library path (`set_trigger` over USB) was not run on the real scope** |
| Software events, host backend (the PC fetches and tests every record) | **[host]** |
| Software events, device backend (the firmware's live software trigger, link command `0x75` op 6 / 7) | **[host]**: against `otd_host`; **[open]** on the real scope (the live trigger itself ran there with a glitch source) |
| Hold-off (100 ns .. 10 s) | **[host]**, Experimental: simulator and the host build of `otd` (the registers follow the setting); not tested on a burst signal on the real scope **[open]** |
| Horizontal position and zoom window of the display (`set_horizontal_position`) | **[host]**, Experimental: simulator and the host build of `otd`; a display setting, **not run on the real scope** **[open]** |
| Trigger coupling, noise rejection, source CH2 / external, glitch or runt as a hardware trigger | **not available**: refused with an explanation |

```python
sc = Scope.sim("rare", event="glitch", every_cycles=100)        # a glitch every 100 ms on a 1 kHz clock, the same on both channels
sc.configure(timebase=14)

# hardware: a pulse narrower than 10 us on CH1, wait for it (no dead time except the read-out)
sc.set_trigger("pulse", when="<", width_us=10, polarity="pos", mode="normal", level_v=0.0)
rec = sc.grab()                                     # the pulse ends at the trigger point (sample 2022)
sc.set_trigger("timeout", width_ms=5, polarity="neg")   # the line stays low longer than 5 ms
sc.set_trigger("edge", slope="fall", level_v=1.2, sensitivity="low", mode="auto")

# software: stop on the first record that holds a glitch of at most 5 us
res = sc.arm_event_trigger("glitch", {"width_ns": 5000}, max_records=2000, timeout_s=60)
res.matched, res.hits[0]["events"], res.hits[0]["record"]          # the record, the event at time_ns re. the trigger point
res.stats["dead_time_fraction"], res.note                           # how much was NOT observed, and what that means

# how often does it happen?
d = sc.count_events("glitch", {"width_ns": 5000}, duration_s=30).to_dict()
d["count"], d["rate_per_s_estimate"], d["rate_uncertainty_per_s"], d["intervals_s"]
```

**`set_trigger`** changes only what is given and returns the whole trigger (`trigger_info()`): `type` (`edge`, `pulse`, `overtime` = `timeout`), `slope`, `mode`, `level_counts` (ADC counts, 25 per division, -128 .. 127) or `level_v` (volts of CH1, with the real range and probe factor when the scope can be read) or `level="auto"`, `sensitivity` (`high` / `mid` / `low`: the hysteresis, the only noise filter of the trigger), `when`, `width_ns` / `width_us` / `width_ms`, `polarity` (`pos` = high pulse or stays high, `neg` = low), `holdoff_ns` / `holdoff_ms` (the trigger hold-off, 100 ns .. 10 s in steps of 10 ns, default 500 ns, Experimental; the result carries `holdoff_ns`). Switching to `pulse` needs `when` and a width, to `overtime` a width. The result has `level_counts` and `level_v`, `width_ns_effective` (10 ns steps), the window of `=` (`window_ns`), the `limits` of the hardware and `warnings` (a pulse longer than the part of the record before the trigger point, mode auto: a record is taken after about 50 ms without an event and flagged not triggered). Refusals are `TriggerError` (a wrong value) or `TriggerUnsupported` (the hardware cannot: `source` ch2 / ext, `coupling`, `noise_reject`, the types glitch, runt, slope, video, alternate); both carry `hint`, which says what to do instead.

**Events.** `condition` and its parameter (the name carries the unit):

| condition | parameter | hit if |
|---|---|---|
| `wider` / `narrower` | `width_ns` (20 .. 4e9) | a complete high pulse is wider / narrower than that |
| `glitch` | `width_ns` | a pulse of either polarity of at most that width that is at most a quarter as wide as both neighbours, or a single sample sticking out of both neighbours by half the swing |
| `runt` | `runt_pct` (10 .. 99) | an excursion above 25 % of the swing (at least 2 samples) whose peak stays below that percentage |
| `edges` | `edge_count` (1 .. 4000) | more than that many edges in the record |
| `level` | `level_counts` (-127 .. 127) or `level_v` | the maximum reaches the level (>= 0) or the minimum reaches it (< 0) |
| `differs` | `delta_counts` (1 .. 254) | the largest deviation from the previous record of the same time base is at least that |

`arm_event_trigger` returns an `EventResult`: `matched`, `hits` (per record with events: `record_index`, `time_s` on the scope clock, `events` with `time_ns` relative to the trigger point, `width_ns`, `peak_pct_of_swing` ..., and the `Record`), `events`, `stats`, `note`; `to_dict(samples="none")` is JSON. `stop=False` collects up to `max_hits` hit records. `holdoff_s` is a **software hold-off**: an event closer than that to the previous counted one is ignored (the FPGA hold-off is fixed at 50 sample clocks and cannot be set). `backend="host"` fetches and tests every record on the PC; `"device"` arms the firmware's own software trigger (history live mode: no USB request per record, far less dead time) and fetches the hit record: the scope **stays stopped on the hit** (`resume=True` or `resume_run()` goes back to RUN); `"auto"` takes the device backend on the real scope and the host backend on the simulator.

`count_events` returns the same plus `count`, `rate_per_s_seen` (events per elapsed second), `rate_per_s_estimate` with `rate_uncertainty_per_s` (events per second of **observed** time, the better guess of the true rate), `intervals_s` (min, median, max, list; a missed event makes an interval a multiple of the true period) and `rate_note`. Without a condition it counts the records of the **hardware** trigger (`set_trigger` pulse / timeout / edge, mode `normal`; forced records are not counted and the note says how many there were); there `rate_per_s_if_random_arrival` corrects for events that arrive at random during the read-out.

**Dead time, stated every time.** Between two records the scope is blind (read-out, USB request, re-arm: about 12 ms per record on the real scope, 12.1 ms in the simulator). `stats` has `records_checked`, `elapsed_s`, `record_ns`, `observed_s`, `observed_fraction`, `dead_time_s`, `dead_time_fraction`, `dead_time_per_record_s` with its `dead_time_basis` (taken from the scope clock for software events; simulated or estimated for the hardware trigger) and `occurrences_for_90_percent` (how often a periodic event has to happen to be seen at least once with 90 % probability). Example: timebase 14 (records of 1.6 ms) gives 89 % dead time, a single occurrence is seen with about 11 %, and 20 occurrences are needed for 90 %; timebase 20 (record 163 ms) sees more than 90 %. An empty result is therefore **not** "does not happen": the `note` starts with `No event in the records looked at.` and says how much was looked at.

The simulator source **`rare`** has `freq`, `lo`, `hi`, `duty`, `event` (`glitch`, `runt`, `wide`, `narrow`, `stall`), `every_cycles` (rate = `freq / every_cycles`), `event_ns`, `runt_frac`, `phase_cycles`; `ch2` defaults to `copy`: the **same clock and the same events** on both channels. The host build of `otd` has `rare:freq:amp:kind:N` (kind 0 glitch, 1 runt, 2 wide, 3 narrow, 4 missing pulse; N periods per event).

### 3.3 The picture of the screen (link command `0x66`, Experimental)

`Scope.screen(rle=True)` returns a `screen.Screen`: `.rgb` (480 x 800 x 3, uint8), `.rgb565`, `.png()`, `.save(path)` and `.info` (bytes transferred, requests, whether run-length coded). CLI: `python3 -m opentrace --device screenshot out.png` (`--no-rle` for the raw transfer; nothing is written to the scope). MCP tool `screenshot` (read only; returns the PNG as an image and the facts as text). The web workbench shows it live in the Front panel widget.

What is in the picture: the screen as SAVE TO USB composes it, from the back buffer of `ui.c` with menus, cards, popups and overlays, plus the traces of the shown record. **Not** in it: cursors, references and persistence layers. The frame buffer `/dev/fb0` is never read (it is far too slow); the host build reads its virtual frame buffer only for the old request without flags, which the paint tests use.

Wire format: request `[offset u32][count u16 <= 60000][flags u8]` (the flags byte is optional; without it the answer is the raw picture), reply `[0][total u32][bytes]`, or one byte: `1` no picture available (older firmware: it answered only in the simulation), `2` offset beyond the picture, `3` no frozen picture of this kind (start again at offset 0; a frozen picture is kept for 20 s). **Offset 0 freezes a new snapshot** on the scope; the next requests read pieces of that frozen copy, so one picture is consistent although it needs several replies (13 pieces raw). Flags: bit 0 run-length coded, bit 1 take the composed picture also on the host build (the device always does). Raw: 800 x 480 RGB565 little endian, 768000 bytes. Coded (PackBits over 16 bit pixels): a control byte `c < 128` is followed by `c + 1` literal pixels, `c >= 128` by one pixel repeated `c - 127` times; `offset` and `total` then count bytes of the coded stream, which is never longer than 1.01 times the raw picture and 13 % of it for a typical screen (2 requests). The command is passive (it does not wake the screen and shows no `REMOTE` badge).

Measured on the host build (the same C code as on the scope, a PC CPU): the freeze takes 0.8 ms raw and 1.7 ms coded, a piece of 60000 bytes 0.16 ms. The cost on the ARM9 was **not timed** (**[open]**); the freeze does what the capture of SAVE TO USB does at a key press, once per picture.

## 4. Command line

```
python3 -m opentrace [--sim SOURCE [--sim-opt k=v ...] | --device] [setup options] COMMAND [options] [--json]

setup:   --timebase IDX|auto  --slope rise|fall  --mode auto|normal  --level COUNTS|auto  --level-v VOLTS  --vdiv V (fallback only)
         --seed N  --sim2 SOURCE  --raw
COMMAND: info | sources | capture | measure | insights | decode | decode-long | sweep | watch | fft | record | search | trigger | find-event | watch-event | compress | diag | vertical | autorange | screenshot | dump-system | pair | pairings | mcp
```

Global options may stand before or after the command. Nothing is written to the scope unless a setup option is given
or an acquisition starts. Exit codes: 0 ok, 2 usage/value error, 3 no record, 4 `tools/analysis` missing, 5
device/transport error, 6 a vertical change was refused (gate closed, relay limit, ...), 7 the hardware cannot do the requested trigger setting (source, coupling, noise rejection ...), 1 `find-event` found no event within the budget, 8 pairing: the scope did not pair this PC (section 11); with `--json` errors are `{"error": ..., "type": ..., "kind": ..., "hint": ...}` on stdout.

```
python3 -m opentrace --sim sine --sim-opt freq=2e3 --timebase 14 measure --json
python3 -m opentrace --sim uart --timebase auto --slope fall --level auto decode --json
python3 -m opentrace --sim sine --timebase 14 sweep --param sim.freq --values 1000,2000,4000 --metrics freq_hz,vpp
python3 -m opentrace --sim pwm --timebase 12 --level 30 --sim-opt glitch_every_ns=3e6 --sim-opt glitch_phase_ns=1.07e6 \
        --sim-opt glitch_width_ns=500 --sim-opt glitch_amp=-40 search --condition glitch --json
python3 -m opentrace --sim square watch --records 200 --tol 0.02
python3 -m opentrace --device trigger --type pulse --when '>' --width-ns 400 --polarity pos --level-v 1.2 --mode normal --capture 5   # hardware pulse trigger, then 5 records
python3 -m opentrace --device trigger --type timeout --width-ms 20 --polarity neg --mode normal                                     # the line stays low for 20 ms
python3 -m opentrace --device find-event --condition glitch --width-ns 500 --max-records 2000 --timeout 60 --json                    # software trigger, stop on match
python3 -m opentrace --sim rare --sim-opt event=glitch --timebase 14 watch-event --condition glitch --width-ns 5000 --duration 30    # count, rate, intervals, dead time
python3 -m opentrace --device watch-event --duration 20                                                                             # count the records of the hardware trigger
python3 -m opentrace --sim sine --timebase 13 capture --samples edges --json     # compact output
python3 -m opentrace --sim sine --timebase 13 record --file run.npz -n 50
python3 -m opentrace --sim uart decode-long --records 20 --json          # stitched decode of 20 records (simulator: free-running trigger, cut messages)
python3 -m opentrace --device decode-long --history --records 200 --protocol can --can-db ids.json   # the newest 200 history records
```

`decode-long` options: `--records N` (capture N records, or with `--history` the newest N of the device history), `--protocol auto|uart|can|dmx|ws2812|i2c|spi`,
`--channel 1|2|pair`, `--can-db FILE`, `--uart-mode auto|lines|frames`, `--idle-chars X`, `--dmx-slots N`, `--leds N`, `--limit ROWS` (text mode). Text output: header,
coverage bar and every unseen gap, then one row per telegram (`partial` rows say why), the DMX universe as a table of 32 slots per row and the LED list. On the simulator
`sync=False` is set unless you pass `--sim-opt sync=...`, so that the records cut the messages anywhere (like a free running trigger); `--history` needs the device
(the simulator answers with exit code 5). The device is only touched with `--device`.


`trigger` options: `--type edge|pulse|overtime|timeout`, `--when '<'|'>'|'='|'!='`, `--width-ns` / `--width-us` / `--width-ms`, `--polarity pos|neg`, `--slope`, `--mode`, `--level COUNTS|auto`, `--level-counts`, `--level-v`, `--sensitivity high|mid|low`, `--capture N` (then take N records and report how many were triggered); `--holdoff-ms` / `--holdoff-ns` set the hold-off; `--source`, `--coupling` and `--noise-reject` exist so that the refusal explains the hardware (exit code 7, with `--json` the error carries `kind` and `hint`). The simulator starts a new process per call, so `trigger` on the simulator shows the setting and `--capture` runs with it; on the device the setting stays in the scope.
`find-event` / `watch-event` options: `--condition wider|narrower|glitch|runt|edges|level|differs` (required for `find-event`; without it `watch-event` counts the hardware trigger), `--width-ns`, `--runt-pct`, `--edge-count`, `--event-level-counts` / `--event-level-v`, `--delta-counts`, `--event-channel 1|2`, `--max-records`, `--holdoff-s`, `--backend auto|host|device`; `find-event`: `--timeout S`, `--max-hits`, `--no-stop`, `--samples`, `--resume`; `watch-event`: `--duration S`, `--follow` (print each event when seen), `--max-events`. The text output always ends with the dead-time statement.

### `opentrace vertical` and `opentrace autorange`

```
python3 -m opentrace --device vertical --state                                 # read only
python3 -m opentrace --device vertical --set ch=1 vdiv=0.5 coupling=ac bw=on position=-2 enabled=true
python3 -m opentrace --device vertical --restore                               # back to the state saved before the first --set
python3 -m opentrace --device autorange --channel 1 [--max-changes 4] [--fill 60:80] [--allow-sensitive]
python3 -m opentrace --sim sine --sim-opt frontend=live vertical --state       # simulator (default frontend=closed: the gate is closed)
```

`--set` takes `ch=1|2` and `vdiv` (V/div as shown), `coupling` (`dc|ac|gnd`), `bw` (`on|off`), `position` (divisions), `enabled`, `invert` (`true|false`), `probe` (`1|10|100`); the settings are applied one after
the other (one firmware change each) and stop at the first refusal (exit code 6, the ones applied before are listed on stderr). `--allow-sensitive` and `--max-relay-changes N` apply to all. Before the first change
`--set` (and `autorange --snapshot-file`) saves the state to `--snapshot-file` (default `opentrace-vertical.json`, kept if it exists, so the oldest state wins); `vertical --restore` reads it. The CLI never opens
the gate (section 3.1): with a closed gate every `--set` ends with `gate closed` and exit code 6.

### `opentrace dump-system`

Copies identification, file list and (optionally) the software of the scope to the PC, for building the device profile of another model.
Read only (only `/tmp/ot.*` in the scope's RAM is written, and removed); no network access; personal data is removed. What is in the result and how to
hand it over: [CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md).

```
python3 -m opentrace dump-system --dry-run                 # plan, sizes, times; the scope is not opened
python3 -m opentrace dump-system --manifest-only           # only the small manifest (a few KB) for an issue
python3 -m opentrace dump-system --level files --out dump  # info + small files -> dump/opentrace-system-<type>-<hash>.tar.gz
python3 -m opentrace dump-system --level full --resume     # whole file system (fast link only), continue after an interruption
```

Options: `--level info|files|full`, `--out DIR`, `--resume`, `--dry-run`, `--manifest-only`, `--yes` (skip the consent question), `--log FILE`
(step log, one JSON line per access; default next to the archive), `--raw-mtd`, `--keep-work`, `--step-timeout S`, `--hash-timeout S`,
`--shell-token TOKEN` (or `OPENTRACE_SHELL_TOKEN`; sent with every shell command as a leading `#<token>` line, for a firmware that asks
for pairing; the reply `not authorized (pair first)` is reported with that hint). Exit codes: 0 ok, 2 usage (or an interrupted dump is waiting for
`--resume`), 5 link or device error, 8 stopped (a step took too long), 130 interrupted. The work folder `<out>/sysdump-work` is kept
after every stop and deleted after a complete run. Library: `opentrace.sysdump.dump(Options(...), transport)`; the transport needs `shell`
and `read_file` (and `read_regs` for the FPGA read-back).

### `opentrace profile`

```
python3 -m opentrace profile --device                  # state, profile, first difference, what the firmware read
python3 -m opentrace --json profile --device           # the same as JSON
python3 -m opentrace profile --report --out report.md  # the report template of docs/CONTRIBUTING-DEVICES.md, filled in from the scope (--device) or empty
```

Experimental. Reads only (STATUS `0x71`, `0x6e` op 41). `state` is `supported` (the unit matches its device profile), `readonly` (known board, other
variant: nothing is written to the hardware) or `unknown` (not a known device: only the link answers); `unchecked` is an older firmware, the simulator
reports `supported` with reason `simulator`. Python: `Scope.profile_info()`; the decoders are `opentrace.profile.status_profile` (STATUS offset 312) and
`parse_info` (op 41). The commands of the link that would write to the hardware (`0x60`, `0x62`, `0x70`) answer `[4]` (PROFILE_LOCKED) while the state is not
`supported`; the analog commands `0x7c` / `0x7d` refuse with reason 22.

### `opentrace diag`

Support report for bug reports and for users of other scope models. Read only: no register write, no file write on the scope. Writes `<name>.json` (format `opentrace-diag/1`)
and `<name>.md` (a ticket to paste into an issue) into the current directory; serial numbers, MAC and IP addresses, host name and home paths are removed.
Every stage catches its own errors, so a report is also written with no scope attached.

```
python3 -m opentrace diag                       # real scope: USB, link, device state, short self-test
python3 -m opentrace diag --no-device           # PC and USB description only (the scope is not opened)
python3 -m opentrace --sim sine diag --out t    # simulator: t.json and t.md
python3 -m opentrace diag --ticket --note "after firmware update"
python3 -m opentrace diag --panel panel.json    # attach a front-panel description of this model
```

The report also carries a `variant` part (model strings, hardware variant, kernel, flash, memory, display, timing, panel, and a same / differs / unknown list against our DSO5072P);

Redaction rules and what is never included: [chapter 18](manual/18-telemetry.md). Library: `opentrace.diag.collect_report()`, `write_report()`, `render_markdown()`.

`capture --json` returns `{"info": ..., "records": [...]}`; `--samples` chooses `full` (default), `none`,
`minmax:K`, `edges` or `lossless` (base64) to keep answers small.

## 5. Compression

| Mode | Kind | Measured on 4064-sample records |
|---|---|---|
| `lossless` | delta, zigzag, zero-run, byte or nibble varint (smaller one) | 1.8..1.9x on records with the real +-2 noise; 50x and more on noise-free logic signals |
| `minmax:K` | lossy, minimum and maximum (and their order) per K samples | about K/2 x (8x at K=16 on a noisy sine, 25x+ at K=64); peaks survive |
| `edges` | lossy, threshold crossings with 1/16 sample position | 50..400x for logic-like signals (UART/PWM/SPI), 10 bytes for a clean square |

The noise floor of the 8-bit front end limits lossless coding; for logic signals use `edges`, for overview use `minmax`.
`tools/tests/test_opentrace_compress.py` pins these rates.

## 6. How an AI assistant drives the scope (typical flows)

1. **Find out what is there.** `configure(timebase="auto", trigger={"level": "auto"})`, `grab()`, then `measure()`
   (is it flat, analog, logic, noise? frequency?) and `insights()` / `decode("auto")`.
2. **Look closer.** Re-`configure` with an explicit timebase from the suggestion (about 8 samples per bit or 2..5
   periods per record), set slope and level on the edge you care about (start bit, START condition), `capture(5)`
   and compare.
3. **Measure a series.** `sweep("timebase", range(11, 17))` to see which setting resolves the signal;
   `sweep("level_v", [...])` to find the threshold; `sweep("sim.freq", ...)` on the simulator to test a script first.
4. **Catch something rare.** Describe it to the hardware first: a pulse that is too short or too long, a signal that stays low: `set_trigger(type="pulse", when="<", width_ns=..., polarity=..., mode="normal")` or `type="timeout"`, then `grab()`, `capture(n)` or `count_events(None, duration_s=...)`: the FPGA watches continuously. What the hardware cannot describe (glitch, runt, edge count, level, change against the last record, anything on CH2): `arm_event_trigger("glitch", {"width_ns": ...}, timeout_s=60)`; `search("glitch")`, `search("freq<900")` or `watch(duration_s=60)` for metrics and text. Hits carry the record, so call `measure`/`decode`/`to_dict("edges")` on it.
   *"Find the glitch that shows up every few seconds":* `sc.configure(timebase=<slow enough that a record holds several periods>)`, `r = sc.arm_event_trigger("glitch", {"width_ns": 500}, timeout_s=120)`; if `r.matched` read `r.hits[0]["events"]` (where in the record, how wide) and `r.hits[0]["record"]`; if not, read `r.stats["observed_fraction"]` and `r.note` before saying it does not happen, then `count_events` for the rate, or narrow it with `set_trigger` once its width is known.
5. **Long data streams.** One record holds only a few telegrams: for UART text over seconds, CAN traffic, a DMX universe or a long LED strip call
   `decode_long(records)` (or fetch the history: `decode_long(200, history=True)`). It joins the records only where the line was idle and says what it did
   not see (`gaps`, `coverage.seen_pct`); read `status` and `reasons` before trusting a telegram.
6. **Hand results back.** Prefer `--samples edges` or `minmax:K`, the measurement dicts and decode texts over raw
   sample lists; save evidence with `record()`.
7. **Develop against the simulator first** (`Scope.sim(...)`, same code), then switch to `Scope.device()`.
8. **Set the front end for a signal** (only with a scope on which a human has opened the gate, or one started with `-K`):
   `st = sc.vertical_state()` (is `gate.writable` true? how much `relay.remaining` is left? do the `probe` factors match the probe on the input?), then
   `with sc.vertical_scope(): sc.autorange(1); rec = sc.grab(); ...` (the settings come back afterwards), or by hand one change per call: `sc.set_vertical(1, coupling="ac")`, `sc.set_vertical(1, vdiv=0.2)`.
   Read `res["status"]` and `res["steps"]` of `autorange`: `best_available` and `no_signal` are honest answers, not errors. On `gate_closed` / `not_armed` do not retry: tell the user what to do (section 3.1).
9. **Volts only when they are right:** check `rec.vdiv_source` (`device` = real range and probe factor) and `sc.vdiv_info()["note"]` before quoting a voltage; with `software` the values are counts times a number somebody typed.

## 7. Limits

- **Record length 4064 samples per channel**, trigger at index 2022 (about 50 % pre-trigger). The record covers
  `4064 * sample_period`: 40 us at 10 ns up to 0.8 s at 200 us (timebase 22). Frequencies below about 2 periods per
  record or above about 1/4 of the sample rate cannot be measured; slow protocols need a slow timebase and then
  lose bit resolution. One record rarely holds a whole long message.
- **Dead time, and how it is stated.** Each acquisition costs the post-trigger fill (about 2042 sample periods), 2.1 ms FIFO read on the
  device and about 10 ms request/response over USB, so about 100 records per second at best and 10 ms or more
  blind between records . `search`, `watch`, `arm_event_trigger` and `count_events` miss anything that happens
  between records; a single narrow glitch is only caught if it falls into a record or the trigger is set on it. The event results report the share of the time that was not
  observed (section 3.2); at timebase 14 only about 11 % of the time is in a record. The hardware trigger and the `device` backend of the events have far less dead time.
- **Timebases.** Indices 9..22 (10 ns .. 200 us per sample) are verified; 23..31 (scan/roll) can be written but have
  not been tested. Index 9..11 give very few periods of fast signals.
- **Trigger.** `Scope.set_trigger` (and `configure`) set edge, pulse width and timeout on CH1 with level (counts or volts), slope, auto or normal. **Not in the hardware:** a source other than CH1,
  trigger coupling, noise rejection, glitch / runt as hardware triggers (they are software events); asking for them is refused with an explanation. The hold-off (100 ns .. 10 s) is a setting.
  The trigger point is sample 2022 of the record; the window the scope shows can be moved over the record with `set_horizontal_position` (display only, Experimental). The trigger level in volts uses the V/div of CH1 (the real one when the scope can be read).
- **Vertical front end.** Reads and guarded changes through `vertical_state` / `set_vertical` / `autorange` (section 3.1). The registers, relays and DACs are never reached directly; the gate, the arming and
  the cold start stay human steps; 40 relay changes per 10 minutes. **Only the simulator and the host build of `otd` (`make -C target/otd host`) were used; no change was ever made on the real scope.**
- **Amplitudes** are ADC counts (25 per division); volts use the real V/div and probe factor when the scope can be read (section 3.1), else the `vdiv` you tell `Scope` about (flagged `vdiv_source: software`).
- **Spikes.** Single-sample outliers occur about once per two records; `raw=False` removes isolated ones only.
- **Stitched decode** never closes the blind time between records: telegrams cut at a record border stay `partial`, and only an idle line (UART pause, DMX break,
  WS2812 reset) lets it join or number data across a gap. The gap length comes from the time stamps (device history 1 ms, live capture about 15 ms).
- **Analysis** (`insights`, `decode`, `decode_long`, auto timebase help) needs `tools/analysis`; measurements, FFT, search,
  sweep, watch and compression do not.
- **Simulator** is for software tests: its timing and noise follow measurements on the device, but signals
  are idealised and the trigger search budget is finite.

## 8. Tests

`python3 -m pytest tools/tests -q` runs everything; the `test_opentrace_*.py` files use only
`SimTransport` (the device transport is tested with stubs, and a test asserts that `--device info` opens no USB
connection). The vertical front end has three layers of tests: `test_opentrace_vertical.py`, `test_mcp_vertical.py` and `test_opentrace_cli_vertical.py` on the simulated front end,
and `test_opentrace_vertical_host.py`, which runs the same library against `otd_host` (started with `-K`, and without `-K` to check that the gate stays closed).
Trigger and events: `test_opentrace_events.py` (simulator: each hardware trigger type and its refusals, each event condition, the dead-time statement, the rate estimate, the CLI exit codes, the MCP schemas and audit) and `test_otd_events.py` (host build of `otd`: the C trigger unit catches the events of the source `rare`, and the device backend of the events runs against the firmware's software trigger).

## 9. MCP server (`opentrace mcp`)

A Model Context Protocol server wraps the Scope API so that MCP clients (AI assistants, editors) can use the scope as a set of
tools. It is one file, `tools/opentrace/mcp_server.py`, speaks JSON-RPC 2.0 with one message per line over stdin / stdout, and
needs nothing beyond what `opentrace` already imports (numpy). Protocol versions 2024-11-05 and 2025-03-26 are negotiated.

```
cd tools
python3 -m opentrace mcp --sim uart --sim-opt baud=9600      # simulator
python3 -m opentrace mcp --device                            # real scope 
options: --sim SOURCE  --sim-opt K=V  --timebase IDX|auto  --slope --mode --level  --vdiv V   (as for every command)
         --rate-limit N (tool calls per second, default 30, 0 = off)  --max-request-bytes N (default 1 MiB)
         --max-vertical-changes N (hardware changes of the vertical front end per session, default 20)
```

Client configuration (the JSON most MCP clients use; adjust the path):

```json
{
  "mcpServers": {
    "opentrace": {
      "command": "python3",
      "args": ["-m", "opentrace", "mcp", "--sim", "sine"],
      "cwd": "/path/to/opentrace/tools"
    }
  }
}
```

Use `"env": {"PYTHONPATH": "/path/to/opentrace/tools"}` instead of `cwd` if the client has no working directory setting. Replace
`--sim sine` by `--device` for the real scope. Nothing is printed on stdout except protocol messages; diagnostics go to stderr.

### Tools

Parameters have JSON schemas (`tools/list`); unknown or mistyped parameters are rejected with a message. Results are JSON text with
units in the names (`_hz`, `_ns`, `_s`, `_v`; amplitudes without a suffix are ADC counts, 25 per division) and a `units` block.

| Tool | What it does | Touches the scope |
|---|---|---|
| `describe` | channels (2), resolution (8 bit), record (4064 samples, trigger at 2022), timebase table 9..31 with verified flags, trigger options, decoders, search conditions, limits, hints | no |
| `explain_state` | setup and last record in plain words plus numbers; cautions: forced trigger, clipping, noise, no frequency, volts assume V/div | no |
| `set_timebase` | timebase index 9..31 or `auto`, optional `vdiv` (fallback factor for volts, used only while the real range cannot be read) | timebase and trigger registers via `Scope.configure` |
| `set_trigger` | hardware trigger: `type` edge / pulse / overtime (`timeout`), `slope`, `mode`, `level_counts` / `level_v` / `level`, `sensitivity`, `when`, `width_ns` / `width_us` / `width_ms`, `polarity`, `holdoff_ms` / `holdoff_ns` (hold-off, 100 ns .. 10 s; Experimental); source CH1 only. `source` ch2, `coupling` and `noise_reject` are in the schema so that the call can fail with `kind: not_supported_by_hardware` and a hint; the result has level in counts and volts, limits and warnings | same |
| `get_horizontal_position` | read only (Experimental): position of the trigger point from the screen centre (samples, s, divisions), delay, zoom, window, limits, hold-off; a display setting | no |
| `set_horizontal_position` | `position_div` / `position_us` / `position_samples` / `delay_us` (at most one), `zoom` 1 .. 32, `center`: moves and zooms the window the scope's screen shows over the record (display only, no `confirm`; refused values are `invalid_parameters` with a hint, a scope without the command `not_supported`) | the display setting of the scope (link 0x77 op 6 / 7) |
| `capture` | 1..20 records: statistics, frequency, duty, rise / fall, edge count and first edges; `raw` = `decimated`, `minmax`, `edges` or `lossless_b64` with `max_points` (at most 4 records with raw data) | acquisition |
| `measure` | measurements of channel 1, 2 or both over 1..20 records | acquisition |
| `insights` | analysis cards (what is on the channels, buses, suggested timebase and trigger) | acquisition |
| `decode` | uart, can, i2c, spi, dmx, ws2812, onewire or `auto`; frames bounded by `max_frames` | acquisition |
| `find_edges` | threshold crossings with times re. trigger and intervals | acquisition |
| `search` | capture until `glitch`, `runt`, `forced`, `bytes=TEXT`, `freq<N` ... matches (at most 500 records, 30 s) | acquisition |
| `find_event` | software trigger with stop on match: `condition` (`wider`, `narrower`, `glitch`, `runt`, `edges`, `level`, `differs`) with `width_ns` / `runt_pct` / `edge_count` / `level_counts` or `level_v` / `delta_counts`, `channel` 1 or 2, `max_records` (up to 3000), `timeout_s` (up to 120, scope time), `stop`, `max_hits`, `holdoff_s`, `backend`, `raw` + `max_points` for the sample data of the first hit; returns the hit with the position of the event in ns re. the trigger point and `stats` with the dead time (`observed_fraction`, `occurrences_for_90_percent`) | acquisition (device backend: arms the firmware's software trigger and leaves the scope stopped on the hit) |
| `count_events` | count an event over `duration_s` (up to 120 s of scope time): `count`, `rate_per_s_seen`, `rate_per_s_estimate` with its uncertainty, `intervals_s`, the events (`max_events`), the dead time; without `condition` it counts the records of the hardware trigger | acquisition |
| `autoset` | `timebase`: scan for a timebase and set an automatic level; `detect`: try timebases, run all decoders, keep the best | timebase / trigger |
| `signal_integrity` | **read only**, needs the device: both channels as the scope measured them on calm records: rise and fall time **separately** (each averaged over N edges of many records, with uncertainty; an upper bound when unresolved), edge asymmetry, overshoot / undershoot (percent and volts), ringing (amplitude, frequency, damping), settling, noise, SNR, jitter, duty, levels, droop, plateau glitches (delay after the edge, records with / seen), clipping, crosstalk, mains hum, each with grade and flags | no |
| `vertical_state` | **read only**: both channels (V/div as shown and at the input, probe factor, coupling, bandwidth limit, position, on / off, invert), relay count and **remaining quota**, gate open or why not, session budget, volt scale source | no |
| `set_vertical` | ONE change of one channel per call: `vdiv_v`, `coupling`, `bw_limit_20mhz`, `position_div`, `enabled`, `probe_factor` or `invert`; needs `confirm: true`; `allow_sensitive`, `max_relay_changes` (default 2); waits for the relays, reads back, returns the state | **relays, input divider, gain, position DAC** (guarded firmware paths) |
| `autorange` | choose V/div of a channel for 60 .. 80 % grid fill (`fill_min_pct`, `fill_max_pct`), at most `max_changes` (default 4, up to 8) range changes, returns the protocol of every step; needs `confirm: true` | acquisition + range changes |
| `restore_vertical` | back to the state before the first vertical change of the session (`to: session_start`) or before the last one (`before_last_change`); needs `confirm: true` | like `set_vertical` |
| `read_log` | `server`: audit trail of this server's tool calls; `device`: the scope's measurement log (read only; not on the simulator) | read only |
| `sim_set_source` | simulator only: change the simulated source or its options | no (simulator) |

Resources: `opentrace://capabilities` (same as `describe`) and `opentrace://state` (same as `explain_state`).

### Safety and limits

- **No hardware writes beyond the scope API.** There is no tool for registers (0x60 / 0x7c / 0x7d), the shell, files, the installer or
  firmware. The changes to the scope are the timebase and trigger setup that `Scope.configure` sends, the acquisitions themselves and, through
  `set_vertical` / `autorange` / `restore_vertical`, the vertical front end by the same guarded firmware paths as the knobs of the scope.
- **Vertical safety.** (1) **The gate is never opened**: there is no tool that creates `analog.enable`, arms the front end or cold-starts it; with the gate closed every hardware change fails with
  `kind: gate_closed` / `not_armed` and a hint that a human has to act (start the scope with `-K`). (2) **Relay quota**: the firmware allows 40 relay changes in any
  10 minutes; `vertical_state.relay.remaining` shows what is left, a change that needs more than left (or more than `max_relay_changes`, default 2) is refused before anything is written. (3) **Confirmation and
  one change at a time**: `confirm: true` is required (schema), exactly one setting per `set_vertical` call; the ranges below 20 mV/div at the input need `allow_sensitive`. (4) **Budget**: at most
  `--max-vertical-changes N` hardware changes per server session (default **20**, counted over `set_vertical` and every range change of `autorange`; `restore_vertical` is not counted so that the start state can always
  be restored); then `kind: session_limit`. (5) **Rate limit per tool**: at least 0.2 s between `vertical_state` calls, 1 s between `set_vertical`, 2 s between `restore_vertical`, 5 s between `autorange`
  (`kind: rate_limited`; the overall 30 calls per second stay). (6) **No register access, no raw writes, no cold start**, ever. (7) A `channel_locked` answer means the firmware latched a fault: restart `otd`.
  (8) The tools are annotated `destructiveHint: true` so that clients can ask the user first. Keep unknown or large signals off the inputs; the server cannot see what is connected.
- **Errors never crash the server.** Bad parameters, no trigger event (`kind: no_record`), missing `tools/analysis`, transport problems,
  rate limit and oversized results come back as a tool result with `isError: true`, `error`, `kind` and a `hint` saying what to do.
  Protocol faults use JSON-RPC errors: -32700 broken JSON, -32600 invalid or too large request, -32601 unknown method, -32602 unknown
  tool or missing tool name, -32002 request before `initialize`.
- **Limits**: request line 1 MiB (longer lines are skipped, not buffered), result 256 KiB, 20 records per call, 4064 points per channel,
  20 tool calls in a JSON-RPC batch, 30 tool calls per second. Sample data is opt-in and always decimated, min / max reduced, edge-coded or compressed.
- **Audit trail**: every call is kept (last 200) and readable with `read_log`. The vertical tools add a `vertical` entry to each call: what was changed (`channel`, `param`, `from`, `to`, `relay_changes`,
  `relay_remaining`, `session_changes`), the `status` of an autorange, or the `refused` kind with the message. An on-device audit trail and remote arbitration are on the [roadmap](roadmap.md).
- **The server is sequential**: one request at a time, one scope. Two clients must not share one scope.

`tools/tests/test_mcp_server.py` covers the handshake, every tool on the simulator, error cases and the protocol over a real subprocess; `tools/tests/test_mcp_vertical.py` the vertical tools (schema, confirmation, audit, limits, refusals).
`describe` and `explain_state` list the vertical state (V/div, probe, coupling, relay quota, whether writing is possible); every measurement carries `vdiv_v` and `probe`.

Example of an AI run (simulator `--sim sine` with the option `frontend=live`; with a real scope the same calls need an open gate):

```
vertical_state                                   -> ch1 1 V/div, probe 10, dc; relay.remaining 40; gate.writable true
autorange {channel: 1, confirm: true}            -> status converged, 2 changes, fill_pct 72, steps: measure, set_range 0.5 V/div, measure ...
set_vertical {channel: 1, confirm: true, coupling: "ac"}      -> change dc -> ac, relay_changes 1, relay.remaining 37
capture {records: 3} / measure {channel: 1}      -> vpp_v with vdiv_v 0.5, probe 10, vdiv_source device
restore_vertical {confirm: true}                 -> back to 1 V/div, dc
set_vertical {channel: 1, confirm: true, vdiv_v: 0.5}  (gate closed)  -> isError, kind gate_closed, hint: "only a human opens it ... do not retry"
```

## 10. Signal integrity (link command `0x6e` op 40)

The scope measures the integrity values itself ([manual chapter 22](manual/22-signal-integrity.md)); `Scope.signal_integrity()` (library), the MCP tool `signal_integrity` and the link give them to PC tools. Only calm values are reported (the 3 s gate), with uncertainty, number of edges and flags.

`C 0x6e [40, 0]` (reply `0xEE`): `[0][2]` then, for CH1 and CH2:

| Field | Type |
|---|---|
| valid, class (1 3.3 V logic, 2 5 V logic, 3 analog, 4 digital other), overall grade (0 none, 1 good, 2 ok, 3 poor), digital, flat | 5 x u8 |
| edges in the profile: rising, falling | 2 x u16 |
| records looked at for plateau glitches, records with a glitch | 2 x u32 |
| number of glitches in the latest record `ng` (<= 6), then per glitch: delay after the preceding edge (ps), width (ps), height (counts) | u8, `ng` x (i64, i64, i32) |
| per quantity (order below): have, grade, flags | 3 x u8 |
| v, v2 | 2 x i64 |
| unc (one sigma), aux, aux2 | u32, i32, i32 |

Quantities in this order, with the units of `v`, `v2`, `aux`, `aux2` (times ps, voltages uV re the zero line, ratios per mille of the swing):

| # | name | `v` | `v2` | `aux` | `aux2` |
|---|---|---|---|---|---|
| 0, 1 | rise, fall | 10-90 % time; an upper bound when `unresolved` | the shorter pulse | edges averaged | occupied phase bins of 32 |
| 2 | slew | faster edge, uV/ns | slower edge | 0 / 1: which edge is the slow one | slow / fast x 10 |
| 3, 4 | over, under | permille | uV | edges | |
| 5 | ring | first reversal, permille | frequency mHz (0 unresolved) | swings | damping ratio x 1000 |
| 6 | settle | ps into +-2 % (`never_settles` flag) | the shorter pulse | | |
| 7 | noise | uV rms | uV pk-pk | sigma x 100 counts | |
| 8 | snr | 1/10 dB | | | |
| 9 | jitter | ps rms (bound when `unresolved`) | ps pk-pk | edges used | permille of the period |
| 10 | duty | permille | high time ps | periods | |
| 11, 12 | high, low | uV | | | |
| 13 | droop | permille over the pulse (positive towards the middle) | uV | 0 high / 1 low plateau | |
| 14 | glitch | glitches + runts, rolling window | narrowest width ps | glitches | runts |
| 15 | clip | permille of the samples | | samples | |
| 16 | xtalk | permille of the other channel's swing (a bound with `not_significant`) | uV | delay of the peak (samples) | |
| 17 | hum | uV peak | frequency mHz (0: 50 / 60 Hz not told apart) | permille of max(swing, 1 div) | |
| 18 | dc | uV | | | |

Flags (bits): 1 unresolved (upper bound), 2 estimate, 4 single, 8 undersampled (ring), 16 not significant, 32 never settles. `opentrace.integrity.decode()` returns the same as a dictionary with units in the names; the MCP tool wraps it.

Other sub commands: `[40, 1, what, value]` set (1 integrity on / off, 2 toast 0 / 1 / 2, 3 signal type 0 .. 3, 4 tour text 0 .. 2, 5 tour speed 0 .. 2), `[40, 2, index]` open the popup (255 the worst), `[40, 3]` close it, `[40, 4, index]` texts of a finding (`[0][channel][type][grade]` then title, what, values, rating, up to three measures, each zero terminated), `[40, 5]` forget the profiles, `[40, 6, channel, type]` open one finding, `[40, 7]` test: layout of the popup and the state of the tour.

## 11. Shell access: pairing (link commands `0x51` PAIR and `0x52` AUTH)

The link has a few commands with a wide reach: the raw shell (`0x11`, any Linux command as root), reading any file (`0x10`), writing any file (`0x50`; a file written there can be run by the next boot), the raw register writer (`0x7d`) and quit (`0x7e`, the boot chain then starts the original program). Without a lock every web page that gets WebUSB access to the scope (the user chose the device in the browser prompt once) could use them. The firmware therefore serves these commands **only for a paired client**: the client asks, the scope shows a large question and **blinks one key**, the user presses that key at the scope, and the scope gives that one client a secret token. Every command with a fixed, narrow purpose (measuring, trigger, CONFIG, the vertical stage with its guards, keys, history, log, references, screenshots ...) is open as before and needs no pairing; the table in 11.1 classifies every command of `link.c`. **[host]**: all of it runs in the host build of `otd` (the same C code as on the scope) in `tools/tests/test_otd_pair.py` and `test_opentrace_pair.py`; **[open]**: the press of the key at the real panel and the visibility of the blinking LED were not tried on the scope.

It protects the firmware that `tools/install.py` installs. The first installation on a scope that still runs the original program happens before this lock exists: it needs no pairing. An update of an installed firmware (`otd` running) needs it once: `tools/install.py` offers it (`The scope needs your OK: press the blinking MATH key on the scope`) and goes on.

### 11.1 Frames and the command table

| Frame | Meaning |
|---|---|
| `C|S 0x52 [token 16][inner cmd][inner payload]` | AUTH: the request `inner cmd` with its payload, sent with a token. The inner request has the head of the AUTH frame (`S` for the file read `0x10`, `C` for the others). The reply is the reply of the inner request (`inner cmd | 0x80`, the same head); the token is not part of any log or ticker line. |
| reply `C 0xD2 [2][text]` | AUTH frame broken: shorter than 17 bytes, or an AUTH inside an AUTH. |
| a locked command without a valid token | refused, nothing is done. The reply is the normal reply of that command: `00 01 "not authorized (pair first)"` (code 1 and the text; for `0x50` that is a non-empty reply, which old clients read as an error). For the file read `0x10` the reply is one frame `S 0x90 [03][01]"not authorized (pair first)"` (tag 3 instead of the data tags). A client that knows nothing of tokens shows the text instead of waiting; a client that does reads the first bytes. |
| `C 0x51 [op][...]` | PAIR, reply `C 0xD1`. Operations below. |

Existing frames do not change. What needs a token: `0x10`, `0x11`, `0x50`, `0x7d`, `0x7e` and the PAIR operations 2 (list) and 3 (revoke); a token that is wrong, revoked or from another scope is the same as no token. A wrapped request that needs no token (STATUS, ...) works with any token bytes.

The classification of **every** command of `link.c` (rule: anything that reads, writes, deletes or moves arbitrary files, starts programs, changes boot or system configuration, or can stop the service is locked; a command with a fixed, narrow purpose stays open):

| Command | What it can do | Locked | Why |
|---|---|---|---|
| `0x00` echo | returns the payload | no | no effect |
| `0x10` read file | reads any file of the scope (the path comes from the client) | yes | arbitrary file read (settings, keys, system files) |
| `0x11` shell | any command as root | yes | arbitrary program execution |
| `0x50` write file | writes any file with mode 0755 | yes | arbitrary file write, can be run by the next boot |
| `0x51` PAIR | request / status / info free; list and revoke only with a token | ops 2, 3 | list shows names of other clients, revoke removes a client; request needs the key at the scope |
| `0x52` AUTH | wrapper of a request with a token | no | it carries the token; the inner command is classified here |
| `0x60` write registers | records to the FPGA | no | positive list of registers (relays, gains, position DACs refused) |
| `0x61` read registers | FPGA registers (the FIFO and the key register read as 0) | no | read only, fixed range |
| `0x62` acquire, `0x63` bench, `0x64` stream | take records, measure throughput | no | acquisition only |
| `0x65` blit | writes pixels into the frame buffer | no | display only, no file or program |
| `0x66` screenshot | the picture of the screen, composed from the back buffer of `ui.c` (as SAVE TO USB does), never from `/dev/fb0` (Experimental, section 3.3) | no | read only, no file, no pairing; costs one pass over the screen buffer |
| `0x67`, `0x68`, `0x69` simulation helpers | key, register state, source of the simulation (host build only) | no | not on the device |
| `0x6e` INSIGHT | annotations, tips, tour, guide, bus view and golden bus, setups, test access (key injection op 22, notice, counters) | no | fixed ops, fixed file names (`busgold.bin`, setups), no client path |
| `0x70` CONFIG | time base, trigger, sleep, math / filter / spectrum settings | no | validated values, the settings file only through the normal save |
| `0x71` STATUS | state | no | read only |
| `0x72` UI_KEY | the logic of a panel key | no | the same as a finger; it cannot answer the pairing question |
| `0x73` CARD | an external card on the screen | no | display only |
| `0x74` DETECT, `0x75` HISTORY, `0x77` CURSOR, `0x79` MASK, `0x7a` SPEC, `0x7b` TREND | analysis and the ring of records; `0x79` op 4 reads `mask.csv` | no | fixed purpose; the only file reads have a fixed name |
| `0x76` LOG | start / stop / clear the measurement log, read it (op 4) | no | fixed file (`measure.csv`), measurement values only; judged a borderline case |
| `0x78` REF | store / show / read / write the reference curves (slots 0..3) | no | fixed directory and format, slot numbers only; borderline: the data is measurement data and the call cannot name a path |
| `0x7c` AFE | the guarded analog stage | no | its own gate (only after the cold start of `-K`, relay quota; the position-DAC ops also need `analog.enable`, which needs the shell) |
| `0x7d` RAW | any register 0x00..0x4f through the rules of `afe_raw_write` | yes | bring-up writer for the analog stage, needs a gate file (`raw.enable`) that only the shell can make; locked as well because a wrong value can damage the front end |
| `0x7e` quit | `otd` exits, the boot chain starts the original program | yes | stops the service, starts a program |
| any other number | an empty answer | no | nothing happens |

### 11.2 PAIR operations (`0x51`)

| op | name | payload after the op byte | needs a token |
|---|---|---|---|
| 0 | PAIR_REQUEST | nonce (16 random bytes chosen by the client), label (1 to 24 printable ASCII characters) | no |
| 1 | PAIR_STATUS | nonce | no |
| 2 | PAIR_LIST | - | yes (inside AUTH) |
| 3 | PAIR_REVOKE | - | yes (inside AUTH): revokes the token that sent it, nothing else |
| 4 | PAIR_INFO | - | no: reply `[0][flags][paired count][device id 8]`; flags 1 = the shell lock is on, 2 = a question is on the screen, 4 = locked out, 8 = the device id is known |

Reply of ops 0 and 1: `[status u8][device id 8][seconds u16][token 16 | text]`. The device id is made up by the scope at its first use (8 random bytes, kept in `paired.cfg`), is **not secret** and is not the serial number; a client keys its tokens by it. It comes in every reply of ops 0, 1 and 4 (STATUS `0x71` is unchanged). With status 0 the last field is the token, otherwise a short text (`waiting for the key at the scope`, `denied at the scope`, `timed out`, `locked out, try later`, ...). `seconds` is the time left of the question, or the time until a new one is accepted.

| status | meaning | text |
|---|---|---|
| 0 | allowed, the token follows | |
| 1 | pending: the question is on the screen | `waiting for the key at the scope` |
| 2 | denied: another key was pressed | `denied at the scope` |
| 3 | timed out: nobody pressed within 30 s | `timed out` |
| 4 | locked out: three unanswered or refused questions in a row, 5 minutes | `locked out, try later` |
| 5 | busy: another question is on the screen, or the last one was less than 10 s ago | `busy: ...` / `too soon, try again later` |
| 6 | the list is full (8 clients) | `list full: revoke one on the scope` |
| 7 | the file cannot be written: nothing is allowed (fail closed) | `pairing file not writable: ...` |
| 8 | no random source (`/dev/urandom` missing or too short): nothing is allowed | `no random source: pairing refused` |
| 9 | bad request (nonce or label) | |
| 10 | no such request (status with a nonce that was not sent here, or the answer is gone) | `no such request` |
| 11 | op 2 or 3 without a valid token | `not authorized (pair first)` |

Reply of op 2 (inside AUTH): `[0][count u8][device time u32]` then per client `[created u32][last used u32][this one u8][label length u8][label]`. Times are seconds since 1970 and 0 where the scope's clock is not set. There is **no token and no hash** in it. Reply of op 3: `[0]` revoked, `[7]` revoked in RAM but the file could not be written (it would return after a restart). "Revoke all" does not exist over the link: it is the entry REVOKE ALL on the System page at the scope, confirmed with the blinking key.

Requests are idempotent: the same nonce again returns the same state (a repeated frame after a lost reply does not start a second question), and the token can be collected again for a short time (until 15 s after the first delivery, 60 s after the decision at most) in case the reply was lost; after that it is wiped from RAM and the client has to pair again.

### 11.3 The question at the scope

* **Display**: a large modal over everything, the menus included (layer `R_PAIR`, the top layer of [ui/paint_order.md](ui/paint_order.md)): `A PROGRAM WANTS SHELL ACCESS TO THIS SCOPE:`, the label, `This lets it run any command on the scope.`, `Press the BLINKING key to ALLOW,` the name of the key **MATH** in a large amber box (`VT-MATH-MENU` under it), `any other key to DENY.`, and a bar with the seconds left. The type is as large as in the explanation popup of the integrity page (24 px, the title and label 30 px). The measurement behind it keeps running; the question takes only its rectangle and the keys.
* **The key**: MATH (`VT-MATH-MENU`): a rare key (nobody presses it all the time), its LED is tested on the scope, the LED blinks 300 ms on / 300 ms off (steps of 250 ms or more, no PWM) and goes back to its normal meaning (M is shown) when the question is gone. The screen names the key in large letters so that the question works without a working LED (the LEDs are driven only with `-K`, and with KEY LEDS Off they stay dark).
* **Answer**: the MATH key allows, any other key press denies; turning a knob and key releases do nothing. Keys in the first 0.7 s after the question appeared are ignored (a press that was meant for something else). **Only a key at the panel counts**: `0x72` UI_KEY and injected key codes (`0x6e` op 22) never answer the question on the scope, otherwise the page that asks could also press the key. The host build lets a test switch the injected code on (below).
* **Limits**: 30 s to answer, then `timed out`; at most one question in 10 s; three unanswered or refused questions in a row lock new questions for 5 minutes (clients that already have a token are not affected); a question never stops the acquisition; a question is not asked when the list is full, the random source is missing or the file cannot be written (the client gets the reason at once).
* **Label**: the client chooses it; the scope shows it as given. It tells the user which program asked, it is not proof of who asked: the user decides at the scope.

### 11.4 What is stored

Only on the scope, in `/own/ui/paired.cfg` (host: next to `settings.cfg`): the device id and per client the **SHA-256 of the token**, label, creation time and last use (written at most once a day, to spare the flash). The file is written through `paired.cfg.tmp` and a rename, mode 0600 as far as the system lets, at most 8 entries. The token is 128 bits from `/dev/urandom` (no other source, no weaker fallback), compared in constant time over the whole table, never written to a file, log, ticker or notice, and kept in RAM only between the key press and its delivery. The SHA-256 is implemented in `target/otd/sha256.c` (no libc) and tested with the standard vectors.

### 11.5 Example

```
-> C 0x51  00 <nonce 16> "my program"            PAIR_REQUEST
<- C 0xD1  01 <devid 8> 1e 00 "waiting for the key at the scope"      the question is on the screen, 30 s
-> C 0x51  01 <nonce 16>                          PAIR_STATUS (every 0.5 s)
<- C 0xD1  01 <devid> 14 00 "waiting ..."          ... the user presses the blinking MATH key ...
<- C 0xD1  00 <devid> 00 00 <token 16>             allowed: keep the token per device id
-> C 0x52  <token 16> 11 "ls /own"                 AUTH around the shell command
<- C 0x91  <output>
-> C 0x11  "ls /own"                               without the wrapper
<- C 0x91  00 01 "not authorized (pair first)"
```

### 11.6 Library, command line, tools

* `Scope.pair(label=None, timeout=40, progress=None)` asks and waits (`progress(seconds_left, text)` at every look); the token goes to `~/.config/opentrace/tokens.json` (`$OPENTRACE_CONFIG_DIR` overrides the folder; the folder 0700, the file 0600, written through a temporary file) keyed by the device id, and only after the scope handed it over. `Scope.pairings()` lists the clients of the scope (labels and times), `Scope.unpair()` revokes this PC's token. `PairingError` carries `status` and `retry_s`.
* `opentrace --device pair [--label NAME] [--wait S]`, `opentrace pairings [--list | --revoke | --forget [--device-id HEX]]` (`--list` shows the local tokens by name, with `--device` also the clients the scope knows). Exit code 8: the scope did not pair this PC.
* `tools/ownd_client.shell()`, `write_file()` and `read_file()` (shell, file upload, file read) send the request plain; when the scope refuses (`00 01 "not authorized (pair first)"`) it asks for the device id, takes the stored token and repeats the command inside an AUTH frame (and remembers the token for the connection). Without a stored token it raises `NotAuthorized` (`OwndTransport.shell`: `ShellNotAuthorized`) with the hint. All tools that run shell commands or move files on an `otd` (`afe.py`, `accept.py`, `fbgrab.py`, `perf_probe.py`, `ui_assets.py`, `opentrace dump-system`, `install.py`) go through it. `tools/install.py` against a running `otd` offers the pairing (`The scope needs your OK: press the blinking MATH key on the scope`) and continues; the installation on the original program is untouched. `ownctl.py` recognises a locked `otd` as `otd`. `--shell-token` / `OPENTRACE_SHELL_TOKEN` (32 hex digits) give a token explicitly.
* `opentrace diag` without a token still completes: the shell based fields (processes, file list, settings.cfg, kernel log, version files) are left out with `shell is locked: pair for the full report`, the self test marks `read_file` as not applicable, and a note says what to do. The MCP server has no shell tool and is not affected.
* The simulator answers PAIR like the scope (`SimTransport.pair_mode` = `allow`, `deny`, `timeout`, `locked`).

### 11.7 For a web app (done in `web/js`, **[host]**; **[open]** on the real scope)

`web/js/pairing.js` does what this section asks for (the web README, "Pairing in the browser", describes the page): the token store is IndexedDB per origin and device id (memory for the session where the browser offers none), the pairing flow is 11.2 with a 16 byte `crypto.getRandomValues` nonce and a status poll every 500 ms, and a `GatedLink` wraps every locked command in AUTH after the scope refused it plain (the original program and the bridge need no token). The read-only list of the diagnosis (`shellRefusal` in `js/protocol.js`) is a client-side help, not the protection. The requirements it implements: (1) a token store in IndexedDB **per origin and device id** (the page must never share a token with another origin: the origin is the boundary, a token in `localStorage` or a global would defeat the pairing); (2) the pairing flow of 11.2 with `crypto.getRandomValues(new Uint8Array(16))` as the nonce, one PAIR_REQUEST, PAIR_STATUS every 500 ms until the status is not 1, a progress display that tells the user to look at the scope and press the blinking key, and an honest message for statuses 2 to 8; (3) a wrapper that sends `C 0x52 [token][0x11][command]` (head `C`, `HEAD_DEBUG`) and treats a reply starting `00 01` as `not authorized` (delete the token, offer to pair again); (4) the reply wait for AUTH is the one of the inner command (`0x91`); only a broken frame is answered with `0xD2`. Without a token the web diagnosis leaves the shell fields out (`shell is locked: pair for the full report`) and the installer asks to pair. The same wrapper covers the file read (`S 0x52 [token][0x10]...`, tag 3 as the refusal) and the file write (`0x50`).

### 11.8 Limits, host test hooks

* The lock covers the commands marked in the table in 11.1, nothing else. What stays open is open on purpose and has a fixed, narrow purpose; the borderline cases are the log read (`0x76`, measurement values of a fixed file), the reference curves (`0x78`, slots, no paths) and the UI key (`0x72`, same as a finger).
* The lock exists in our firmware only. While the original program runs there is no lock.
* The clock of the scope may be unset: ages show `age unknown`, nothing is guessed. Flash writes: the file changes only when a client is added or removed, and once a day for the last-use time.
* Host build only (never in the ARM binary; `test_arm_binary_has_no_test_hook` checks the strings): `OTD_AUTH_DISABLE=1` serves the locked commands without a token (the many tests and tools that use the shell, files or quit run with it; `tools/tests/conftest.py`, `otd_fuzz.py`, the hero / latency scripts), and PAIR operations `0xF0` .. `0xF5` set a clock offset, the random source (missing / too short), whether injected key codes count, forget the state, set the three time limits and read the state.

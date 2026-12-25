# 18. Telemetry and diagnosis

## Purpose

Two jobs: (1) when something does not work, or you own **another model**, produce a **read-only support report** that a helper can read; (2) read the **counters and costs** the scope keeps about itself (frame rate, dead time, decode and redraw cost) to see what it is doing. Nothing is sent anywhere: the report is a file on your PC and you decide who gets it.
Background: [compatibility.md](../compatibility.md).

| Part | Status |
|---|---|
| Support report `opentrace-diag/1` on our own DSO5072P | **[device]**: with `otd` running: link ok, self-test 5/5 |
| `variant`, `features`, panel file for another model | built and tested in the simulation and with unit tests; **not run against a second model**. Some variant fields are reported as unknown when the original program is not running |
| Counters (`0x6e` ops), menu COST, STATUS fields | **[device]** for the performance numbers; the bus view costs are **[host]** |

## Steps: write a support report

```
python3 -m opentrace diag                       # real scope: USB, link, device state, short self-test
python3 -m opentrace diag --no-device           # PC and USB description only (the scope is not opened)
python3 -m opentrace --sim sine diag --out t    # on the simulator: t.json and t.md
python3 -m opentrace diag --ticket --note "after firmware update"
python3 -m opentrace diag --panel panel.json    # also attach the front panel of this model
```

Run it from `tools/`. It writes `<name>.json` (the report) and `<name>.md` (a ticket to paste into an issue, generated from the JSON and never containing more). The default name is `opentrace-diag-<date>-<time>` in the current directory. Exit code 0 even if the scope is missing: the report then says so.

**What it does and does not do**

* **Read only**: no register write, no file write on the scope, no restart, no key press, no CONFIG. The link commands it uses are a short fixed list; the shell commands are a fixed list (`cat`, `ls`, `ps`, `df`, `free`, `md5sum`, `dmesg`, `uname`, `head`, `tail`); hardware reads only of a fixed list, never of anything that consumes data.
* **Redaction** runs over the whole finished report: passwords, tokens, network data (MAC, IP, host names, user names in paths), the serial number, and anything matching secret patterns are removed and counted in `privacy`.
* **Never included:** calibration data (only names and sizes), programs of the scope or parts of them, waveform samples (only counts and min / max), screenshots. Of the original program's files only a fingerprint (size and md5) is recorded.
* Every stage catches its own errors, so a report is always produced (no scope, dead link, broken transport).
* **Read the report before you send it.** Redaction works on patterns and cannot know every private word.

What is in it: host and USB description, link tests with and without the kick frame, the device state (STATUS fields, history / log / reference / mask info, the settings file text), a short self-test (an acquisition with counts only), the **`variant`** part (model strings, hardware variant and fingerprints, kernel, flash, memory, display, record timing, the panel, and a **same / differs / unknown** list against the DSO5072P),
and the **`features`** part: what the newer features are set to (sound, scheme and background, annotation, bus view, insight, menu rows, pins, tips, the `0x6e` costs), so a ticket shows which build and settings you run.

## Another model of scope: `dump-system`

To let us build the profile of your model, `python3 -m opentrace dump-system` collects the identification and the list of the scope's files with
md5 and, if you choose, more files (`--level files`, `--level full`) into **one archive on your PC**. It asks for your consent first, reads only, sends
nothing, removes serial number, operator name, MAC and IP addresses, host and user names, and leaves out credentials and saved data. A small
`--manifest-only` file can be pasted into an issue; the archive itself is offered privately. Details, the file format, the privacy
rules and how to check the result: [CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md).

## Another model: the support report

`python3 -m opentrace diag --panel panel.json` attaches a front-panel description of that model (key names with scan codes, knob groups, LED names; format `opentrace-panel/1`) to the report. The same report can be produced by the web app ([chapter 17](17-remote.md)) with **Attach panel.json**; the CLI and the browser write the same key paths.

Whether your model could run OpenTrace at all, and why: [compatibility.md](../compatibility.md). **Only the DSO5072P with firmware 3.40.0 was tested.**
Do not install on another model because a table says "likely": send the read-only report first.

## Counters and costs on the scope itself

| Where | What |
|---|---|
| top bar | `wfm/s` (waveforms per second over the last second) |
| System page | INFO (wfm/s), **DEAD TIME** (blind time per record, ms), **REC RATE** (records per second), KEYS (count of unknown key codes), VERSION |
| Spectrum page | FFT TIME |
| Bus page | COST (decode in us, redraw in ms), STREAM (events, gaps) |
| Search / SW trigger pages | records tested, hits, rate, the n-th rule |
| link `STATUS` (`0x71`, 301 bytes) | state, setup, stable measurements and spreads, popups, trigger type, recognition state, history, mask, math, filters, trend, vertical state and relay counters |
| link `0x6e` | op 0 insight dump (features, primitives, overlap check), 7 guide dump, **10 bus view cost and stream**, **11 time accounting of the main loop** (arg 1 resets), 12 debug mask for the sweep, 13 setups, 14 / 15 golden bus and search, 17 .. 20 flicker meter and test helpers |

`python3 tools/perf_probe.py [--annotate 0|1|2] [--secs 8]` measures wfm/s, insight and overlay cost and the CPU share of `otd` from `/proc/<pid>/stat`; the annotate mode is switched through `0x6e` op 1 and restored afterwards. Reference numbers (**[device]**, time base 14, two channels, 3 persistence layers): **annotate Off 142 .. 158 wfm/s, Auto 132 .. 145 wfm/s**, CPU of `otd` 97 % at time base 14 with a signal (the acquisition is the load),
25 % at a slow trigger, 23 % while stopped; insight 0.45 to 0.5 ms per run (max 1.5), overlay plan 3.8 ms per plan.

The **key LED**, **buzzer**, **bus view** and **setups** state shows up in the `features` part of the report; the **remote overlay** (`REMOTE` badge, ticker) tells you at the scope that a PC is talking to it.

## Tips

* `python3 -m opentrace diag --no-device` is the right first step when the link does not work at all.
* If the report says `link` stage failed: power-cycle the scope and wait for the boot (about 45 s of the original program, then `otd`) before trying again ([chapter 19](19-troubleshooting.md)).
* Put the build you run in the ticket (`python3 tools/install.py --check` says `DIFFERENT` when the binary differs from your tree).

## Limits

* Some `variant` fields stay unknown while the original program is not running.
* WebUSB cannot report the USB speed.
* The report is a snapshot: it does not trace behaviour over time (use the trend, the measurement log and `perf_probe.py` for that).

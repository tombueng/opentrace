# 4. Channels: CH1, CH2 and the analog stage

## Purpose

Set range, position, coupling, bandwidth limit, probe factor, inversion and visibility of CH1 and CH2, and understand why the keys sometimes answer with `front end locked`.

Status in one table (details below):

| Part | Status |
|---|---|
| Range, coupling, position, bandwidth through the gated writer, with the original program stopped and `otd` started with `-K` (`novendor` boot) | **[device]**: the acceptance run (`tools/accept.py`, 53 of 53 checks) tested gain consistency across ranges 4 to 7, position linearity, AC coupling, zero and noise on ranges 3 to 9 with a signal generator on both inputs |
| Probe factor, invert, channel on / off | software; **[host]** (no register is written) |
| The same settings from a PC script or an AI agent (`opentrace`: `vertical_state`, `set_vertical`, `autorange`, `restore_vertical`, CLI, MCP tools) | **[host]**: simulated front end of the library and the host build of `otd`. **Not run on the real scope** |
| The channel page, the keys and the notices as described below | **[host]** for the menus; the knobs `VT-*` on the real panel are **[open]** (first run of the knobs after the `-K` boot, range walk with a known signal, AC coupling with the probe-compensation signal) |

## The two kinds of settings

**Hardware (the analog stage):** range (VOLTS/DIV), coupling (DC / AC / GND), bandwidth limit (full / 20 MHz), vertical position. These move relays, the input divider, the gain amplifier and the position DACs.
`otd` never writes them freely: only the gated writer in `analog.c` does, in the safe order of the hardware (divider in before the gain is raised and out after it is lowered; DC and GND only meet through AC; 10 ms between two relay bits; 100 ms between range changes), and a rule that protects the hardware latches a fault until the next restart.

**Software (display space):** probe factor, invert, channel on / off, the channel separation of the annotation ([chapter 10](10-curves.md)), the zoom of the tour, the math channel. Nothing is written to any register for these.

## Steps

1. **Range.** Turn VOLTS/DIV of the channel. One range per detent (11 ranges, **2 mV, 5, 10, 20, 50, 100, 200, 500 mV, 1 V, 2 V, 5 V per division at the input**). The knob sets a target and `otd` walks to it one range per step, at least 100 ms apart, so a fast turn is no jump. Notices at the ends: `most sensitive range` / `largest range`.
2. **Position.** Turn the vertical position knob (one count per code, 2 px; the visible grid is ±100 counts); press it for position 0. The limit of the range gives `limit reached`. **While stopped** (STOP, a single record, a history record) the knob moves the record on the screen: the hardware offset goes through the gated writer exactly as for the live trace, and the stopped record is shifted by the same number of counts in display space (the stored samples stay as captured); the zero-volt marker, the trigger marker and the annotations follow; with RUN the live trace carries its own position again. For big offsets on the sensitive ranges (±5000 counts possible) use position zero and the link: there is no acceleration yet.
3. **Channel page.** `VT-CH1-MENU` / `VT-CH2-MENU`: the page has seven entries in two columns (F1 .. F5 press the rows of the active column, F6 moves to the other column): **COUPLING** DC -> AC -> GND -> DC; **BW LIMIT** Full / 20 MHz; **PROBE** 1x -> 10x -> 100x (software); **INVERT** Off / On (software); **CHANNEL** On / Off (software); **V/DIV** (information: range x probe; pressing it gives a notice with the scale); **POSITION** (value in counts; press = zero).
   The coupling of a channel is switched by a relay and only steps forward: turning V0 left in value mode gives a message and switches nothing.
4. **Set the probe factor to match your probe** (PROBE entry; default **10x**). Volts are computed from range and probe: one ADC count = (V/div at the input) x probe / 25. A wrong probe setting makes every voltage wrong by that factor and changes nothing in the hardware.
5. **The zero-volt marker** at the left edge of the grid follows the position of each channel.

### The voltage scale

One count in microvolts is an integer for every range and probe: `uV per count = (V/div at the input) x probe / 25` (then corrected by the unit's own calibration table, `V/div x probe / 25 x zoom / 1024`, taken from the calibration data stored on the scope).
Range 5 (100 mV/div at the input) with probe 10x is 40 mV per count: 1 V per division on the screen. Numbers have three significant digits, never finer than a tenth of a count (`480 mV`, `1.20 V`, `800 µV`). A stored record keeps the scale it was taken with
(the history shows an old record with its own range, probe and position).

After a change that alters the signal (range, coupling, bandwidth, probe, invert) the measurements restart, the acquisition re-arms and the next two records are not measured. Position and channel on / off only repaint.

## When the front end is "locked": the situations

| How `otd` was started | Gate | What the vertical keys do |
|---|---|---|
| **`novendor` boot** (`ownctl.py novendor on`, `otd -K vb0,vb1`): no original program, `otd` cold-started the analog stage from the calibration file | the successful cold start opens the gate | everything works |
| a failed cold start | stays closed | refused with a notice |
| **normal boot** (the original program runs first, then `otd` takes over, no `-K`) | the analog gate stays closed: `otd` does not write the analog stage at all | `front end locked: start otd with -K`. Measuring and display work as always; probe, invert and channel on / off work in every mode |

Notices you may meet: `front end locked: start otd with -K`, `front end not initialised: start otd with -K`, `front end locked (fault), restart`, `no hardware`, `limit reached`, `relay limit: 40 per 10 min, wait 90 s`.

**Relay limit.** At most **40 relay-bit changes in any 10 minutes**, counted over the whole run of `otd` (a range change across the divider is one change, DC to GND two). It protects the relays from chatter, not from a long session; a normal session never hits it, and the worst case is bounded to 240 changes an hour. The screen shows `relay limit: 40 per 10 min, wait n s`; the window slides. The start-up of `-K` (16 changes) is not counted.

## Setting the front end from a PC or an AI agent

The Python library `opentrace`, its command line and the MCP server can read the whole vertical state and change one setting at a time ([chapter 17](17-remote.md), [host_api.md](../host_api.md) section 3.1). They use exactly the paths of the knobs (the link command `0x7c` into the gated writer of `analog.c` for range, coupling, bandwidth and position; the key logic of the channel page for channel on / off, probe and invert), so every rule above holds: the safe order of the relays, 100 ms between range changes, three most sensitive ranges only on request, the relay limit, the fault latch.

**The analog stage is controlled only in the `-K` boot.** Nothing in the library, the command line or the MCP server cold-starts the front end or opens a gate. A write goes through only when `otd` was started with `-K` (the `novendor` boot) and its cold start succeeded: that is the permission. In the default boot the analog stage stays locked.

Otherwise `set_vertical` answers `gate closed` and sends nothing (the state can still be read; `vertical_state` says why writing is not possible). The channel on / off, probe and invert settings write no register and work in every mode.

What a script sees and does:

* **Read:** per channel the range (V/div as shown and at the input), probe factor, coupling, bandwidth limit, position in divisions, on / off, invert; the number of relay changes in the last 10 minutes and **what is left of the 40**; gate open or why not.
* **Change:** `vdiv` (1-2-5 value as shown, i.e. input range x probe), `coupling`, `bw_limit`, `position` (+-4 divisions), `enabled`, `probe`, `invert`: one per call, the library waits for the relays, reads the state back and returns it. The relay cost is checked before the first write (a coupling change DC to GND needs two relay changes and is not started with one left). An error says which rule refused (`gate_closed`, `not_armed`, `channel_locked`, `relay_limit` with the wait, `sensitive_range`, `value_not_allowed`).
* **Come back:** `vertical_snapshot()` / `restore_vertical()` and `with scope.vertical_scope():` restore the settings, also after an exception.
* **Auto range:** `autorange(channel)` picks V/div for 60 to 80 % of the grid height without clipping, with at most four range changes; it stops cleanly at the relay limit and reports every step. It never changes coupling or position.
* **Volts:** with the range read from the scope every voltage value uses the real V/div and probe factor; without it the output says `vdiv_source: software` and why.

**From the web app** the *Vertical* widget does the same for a person: V/div by arrows or list (shown in volts, with the probe factor), DC / AC / GND, 20 MHz limit, position, probe, invert, channel on / off, the remaining relay quota with a warning colour, Autorange (at most four changes) and Restore (back to the settings the page found). It sends the same link commands (`0x7c` ops 5 .. 8, channel keys of `0x72`), asks for **Enable control** first, keeps a session limit (20 changes by default) and never opens the gate: with a closed or unarmed gate the analog controls stay locked and the widget says why. The *Front panel* widget is the same panel as a clickable picture. **[host]**: simulator only, **[open]** on the real scope ([web/README.md](../../web/README.md)).

An AI agent should read `vertical_state` first, keep unknown or large signals off the inputs, and expect that the 40 relay changes in 10 minutes are shared with the knobs and `afe.py`. Only the simulation was used to test this; **on the real scope it is [open]** (first relay changes through the library with open inputs, read-back of the range with a known signal).

## Tips

* After a `novendor` boot start with a high range (the default 7 = 500 mV/div) and turn VOLTS/DIV down while watching the signal; do not connect a signal beyond the range of the input protection of the probe.
* `otd` does not switch the 20 MHz limit on by itself at 2 mV/div: at the most sensitive ranges set BW LIMIT yourself if the noise is too large.
* AUTO mode, autoset and DEFAULT SETUP never touch the analog stage ([chapter 8](08-insight.md), [chapter 15](15-setups.md)); neither do the setups A / B ([chapter 15](15-setups.md)).
* Mask test and references compare counts: after a range change they are no longer comparable (a reference keeps its own time base, not its scale) ([chapter 10](10-curves.md), [14](14-mask.md)).
* Level markers, levels in the histogram and the cursors give volts relative to the zero-volt line of the channel (sample minus position, times scale).

## Limits

* **Not verified:** the zoom table (calibration factors) was checked at range 5 only; other ranges should be checked with a known amplitude. Range walk and AC coupling with a known signal at the scope: **[open]**.
* The trigger marker and the level comparison still treat the trigger level as a raw screen count (2 px per count); with the calibration zoom they differ by the factor. How the comparator reference follows the position DAC is not verified.
* The spectrum shows relative levels only (dB to the largest peak) and does not depend on the scale; M shows counts of CH1's scale.
* Positions beyond the range limit are refused; the 1:25 divider and the gain are never set independently by the user.
* Amplitude accuracy is "calibrated to the unit's own table", not to a reference voltage: **a reference of known voltage for the absolute accuracy is still open** ([roadmap](../roadmap.md)).

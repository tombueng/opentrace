# 6. Trigger

## Purpose

Decide **when** a record is taken. OpenTrace has two kinds of trigger and keeps them apart on purpose:

* **Hardware triggers** are armed in the FPGA, which watches the signal at full sample rate: **edge**, **pulse width**, **overtime**. They decide which record is taken.
* **Software triggers** look at records that were already taken: **glitch, runt, wider, narrower, N edges, level, differs**. They decide which record is *kept* (stop on match, or count), and they work at the speed of the processor, so there is **blind time** between records. The scope says so openly.

Background: [trigger_types.md](../trigger_types.md). Both kinds work on **CH1 only**: the hardware trigger source is always CH1.

| Feature | Status |
|---|---|
| Edge trigger rising / falling, auto and normal, automatic level, automatic sensitivity | **[device]** (8 of 8 records triggered at three levels on both slopes) |
| Pulse width trigger `>`, `<`, `=`, positive or negative | **[device]**: PWM ramp, `> 40 us` gave 40.2 to 44.2 us at the trigger point, `< 10 us` 9.8 us, `= 25 us` 26.2 to 26.4 us |
| Overtime trigger | **[device]**: T = 5 ms on a source with 20 ms pauses, the record starts after 4.91 ms of low level |
| Software trigger (stop on match, count) | **[device]**: glitch (up to 1500 ns) stopped the scope after 2 records. Runt, width and edge types share the same code; only glitch was tried on the device. The menu pages themselves are **[host]** |
| Setting these triggers and the software events **from a PC, a script or an AI agent** (`Scope.set_trigger`, `arm_event_trigger`, `count_events`, CLI `trigger` / `find-event` / `watch-event`, MCP `set_trigger` / `find_event` / `count_events`) | **[host]**: simulator and the host build of `otd`; **[open]** on the real scope (the triggers and the glitch software trigger themselves were tested there, the PC path was not): [chapter 17](17-remote.md) |
| Slope trigger | **inconclusive** on the device, not offered in the menu |
| Trigger **hold-off** (100 ns .. 10 s, trigger page and `set_trigger`, `set_holdoff`, MCP `set_trigger`) | **[host]**, Experimental: the hold-off (default 500 ns) is written from the setting; the effect on a real burst signal is **[open]** (not tested on the scope) |
| Video trigger, alternate trigger, CH2 as source, trigger offset | **not available** (video and alternate untried). The **horizontal position** of the display ([chapter 3](03-main-view.md)) moves the window over the record; it is not a trigger offset |

![The trigger page (simulation)](../img/otd_ui_trigger.png)

*Simulation: the Trigger page.*

## Steps: edge trigger

1. Press **`TG-MENU`**. The page has EDGE (rising / falling), LEVEL -, LEVEL +, MODE (auto / normal), SENSITIVITY, LEVEL 0, LEVEL 50 %, HOLDOFF - and HOLDOFF + (see **Hold-off** below).
2. **Level:** turn the trigger level knob (2 counts per step = 0.08 V at 1 V per division; the value is shown in volts of CH1) or use LEVEL - / +; `TG-PZERO` sets 0, `TG-PHALF` the middle of CH1. The orange `T` marker at the right edge of the grid moves with it. After a manual change the automatic level keeps still for 30 s.
3. **Slope:** EDGE toggles rising / falling.
4. **Mode:** **Auto** free-runs when no trigger arrives (the top bar says `AUTO`; the record is flagged forced); **Normal** waits for a trigger (`WAIT`). A level that never triggers gives about 20 forced records per second, a level on the very edge of the signal only 2.5 records per second ([device]); that is why the automatic level exists.
5. **Look at the top bar:** `TRIG'D` = the last record was triggered by the signal.

### Automatic level and automatic sensitivity

* **Automatic level** (`-L`, which the normal boot uses): with auto mode on and the edge type, when three records in a row were not triggered the level moves to the middle of the signal (the 0.5 % .. 99.5 % range of CH1, needs a swing of at least 12 counts). Autoset also puts the level in the middle of CH1. It stays passive for pulse and overtime, and for 30 s after a manual level change (knob, menu or link).
* **Automatic sensitivity**: the trigger hysteresis follows the signal size. About every 1.5 s it takes the wide setting when the pk-pk of CH1 is at least 36 counts and goes back to the default at 26 counts or less. **Choosing SENSITIVITY yourself (High / Mid / Low) switches the automatic function off.**

## Steps: pulse width and overtime

1. Press `TG-MENU` twice: the **Trigger type** page: TYPE (Edge / Pulse / Overtime), POLARITY, WHEN, TIME -, TIME +.
2. **Pulse:** WHEN `=` (a window of 95 to 105 % of T), `!=`, `>` (wider than T), `<` (narrower than T). POLARITY **positive** judges high pulses, **negative** low pulses (checked on the device: with negative, `> 40 us` found a low pulse longer than 40 us).
   TIME steps through the 1-2-5 series from **20 ns to 1 s** (20 ns, 50 ns, 100 ns, ... 500 ms, 1 s; values set from outside snap to the series; over the link up to 4 s).
3. **Overtime** (timeout): the trigger fires when the signal has stayed **low** for T (negative polarity) or **high** for T (positive; the test source never produced a long high state, so that direction was only checked as "no record in normal mode"). WHEN is fixed to `>`.
4. With Edge the slots show the slope and the time as information. The trigger card in the footer reads `EDGE`, `PULSE >40us` or `OVERTIME 1ms`.

![The trigger type page (simulation)](../img/otd_ui_trigger_type.png)

*Simulation: the Trigger type page.*

## Steps: software triggers (catch a glitch)

1. **Set the condition** on the Search page (`MENU-CURSOR`, third press): TYPE **Wider / Narrower / Glitch / Runt / Edges > / Level / Differs** (with a bus view open also **Bus data**, [chapter 9](09-bus-view.md)), the threshold (THRESH - / +) and the CHANNEL.

   | Type | Threshold | Hit if |
   |---|---|---|
   | Wider | time | a complete high pulse is wider than the threshold |
   | Narrower | time | a complete high pulse is narrower |
   | Glitch | time | a complete pulse of either polarity of at most the threshold width that is at most a quarter as wide as both neighbours, or a single sample sticking out of both neighbours by at least half the swing |
   | Runt | percent (10 .. 99) | an excursion above 25 % of the swing (at least 2 samples) whose peak stays below the threshold percent |
   | Edges | count (1 .. 4000) | more than that many edges in the record |
   | Level | counts (-127 .. 127) | the maximum reaches the value (>= 0) or the minimum reaches it (< 0) |
   | Differs | counts (1 .. 254) | the largest deviation from the previous record of the same time base is at least that |

   Time thresholds run from 20 ns to 4 s (1-2-5 steps in the menu); signals with a swing under 12 counts have no edges.
2. Press `MENU-CURSOR` a **fourth** time: the **SW trigger** page. **LIVE**: `off` / `stop on match` / `count`.
   * **stop**: the first match stops the acquisition, the hit record stays on screen and in the history (browse around it, [chapter 13](13-history-search.md)); an amber card `MATCH: glitch 1.2 us` shows the number of records tested and the time since start. RUN watches again.
   * **count**: the acquisition goes on; the card shows hits, rate per second and the length of the hit list (last **32** hit records, read over the link).
3. **Check the blind time.** If the test of one record costs more than 20 % of the record interval, only every n-th record is tested; the card then says `checks every 4th record`, and CHECK shows `every 4 auto` (CHECK doubles the minimum n by hand: 1, 2, 4 .. 64). That is blind time on top of the dead time below, stated and not hidden.
4. Hits are pinned automatically (software trigger hits and mask fails, 32 pins at most) so a fast hit source cannot overwrite them.

## Setting the trigger from outside (library, command line, MCP)

Everything on the Trigger type page can be set from a script or an AI agent, with the same limits; what the hardware cannot do is **refused with an explanation**, not ignored.

* **Edge:** `set_trigger(type="edge", slope="rise"|"fall", level_counts=.. | level_v=.. | level="auto", mode="auto"|"normal", sensitivity="high"|"mid"|"low")`. Level in counts (25 per division) or in volts of CH1.
* **Pulse width:** `set_trigger(type="pulse", when="<"|">"|"="|"!=", width_ns=.. | width_us=.. | width_ms=.., polarity="pos"|"neg")`; 20 ns to 4 s in steps of 10 ns (the menu offers the 1-2-5 series).
* **Timeout (overtime):** `set_trigger(type="timeout", width_ms=5, polarity="neg")`: fires when the signal has stayed low (neg) or high (pos) for longer than the width.
* **Hold-off:** `set_trigger(holdoff_ns=500)` (or `holdoff_ms=0.0005`; 100 ns to 10 s, steps of 10 ns), `Scope.set_holdoff(...)`.
* **Refused, with a hint:** a source other than CH1, trigger coupling, noise rejection, and the types glitch, runt, slope, video, alternate as hardware triggers. Glitch and runt are **software events**: `arm_event_trigger("glitch", {"width_ns": 500})` is the PC side of the software trigger of this chapter (stop on match, on CH1 or CH2), `count_events` counts them. The software hold-off of the events (`holdoff_s`) ignores events that come too soon after a counted one.
* **Every result states the dead time:** how much of the time was not observed because the scope is blind between records (about 89 % at time base 14 on a 1 kHz event source, 8 % at time base 20), the chance of seeing a single occurrence and how many occurrences make 90 %. A search that finds nothing says so as "no event in the records looked at", never as "it does not happen".

Details, examples and the command line: [chapter 17](17-remote.md), [host_api.md](../host_api.md) section 3.2.

## Hold-off (**[host]**, Experimental)

After a trigger the scope ignores further triggers for the **hold-off** time. It helps on a burst or a bus frame whose inside would otherwise trigger again, so that every record starts at the same place of the burst. The setting is **100 ns to 10 s in steps of 10 ns**; the default is **500 ns** (what the firmware always used before).

* **Trigger page:** HOLDOFF - / + step through the 1-2-5 series (100 ns, 200 ns, 500 ns, 1 us, ... 10 s); both entries show the value. With the knob menu or V0 value mode a turn steps the value.
* **From outside:** `set_trigger(holdoff_ns=.. | holdoff_ms=..)`, `Scope.set_holdoff(ns= | us= | ms= | s= | step=)`, CLI `trigger --holdoff-ms`, MCP `set_trigger` with `holdoff_ms` ([chapter 17](17-remote.md)); `trigger_info()` and `holdoff_info()` read it.
* It applies to all hardware trigger types (edge, pulse, overtime) and is written again after every time base or trigger change, so it is not forgotten. Only the trigger hold-off registers are written (nothing of the analog stage). It is saved in `settings.cfg` (`thold`, in 10 ns clocks).
* **Unconfirmed on the real scope:** a hold-off other than 500 ns has not been tested on a burst signal there. The simulation does not model its effect on the trigger (it has one trigger per record anyway), only the value.

## Single and force

* **SINGLE** (Acquire page): arms one record; the top bar says `SINGLE`, then `TRIG'D` and `STOP` when done; `CT-RS` runs again.
* **`TG-FORCE`**: one record now. The hardware has no forced trigger, so it is software: the auto trigger is switched on for exactly one record and the old setting returns (notice `forced record taken`); while stopped it takes one single record and stays stopped; with RUN and auto trigger there is nothing to force.

## The trigger point and the dead time

The trigger point is **sample 2022 of 4064** in the record (the orange triangle at the top of the grid, the orange mark in the mini-map). It sits in the middle of the screen until you move the display window with the horizontal position knob ([chapter 3](03-main-view.md)); the record itself is the same, and there is no true trigger delay. Pulse and overtime offsets in the record are separate and are tested for edge only.

Between two records the FPGA is blind: **dead time = read-out + re-arm + refill of the pre-trigger data**. Measured and shown (System > DEAD TIME and REC RATE): blind time **3.2 / 4.3 / 10.2 ms at time base index 13 / 15 / 17** (20 / 24 / 45 % of the time), 63 / 55 / 44 waveforms per second there; 132 .. 145 wfm/s at index 14 with annotations (**[device]**). A glitch that falls into the dead time is not seen.

## Tips

* To **find** something rare: use a hardware pulse or overtime trigger on its width if you can describe it; use the software trigger when you cannot; use the history search afterwards for what already happened.
* The edge trigger on a noisy signal: raise the level into the middle of the swing (`TG-PHALF`) before blaming the sensitivity.
* The classic autoset (AUTO level 2, [chapter 8](08-insight.md)) always switches to rising edge, auto, run; set pulse or overtime afterwards.
* A software trigger with Glitch on the ESP32 simulator finds nothing when `smooth` is on: a low-pass of 6 removes spikes of 0.5 to 1 us completely ([INSTALL.md](../INSTALL.md) troubleshooting).

## Limits

* **Slope trigger** (rise time between two levels): attempted on the device, inconclusive ([trigger_types.md 13.2](../trigger_types.md)); the menu does not offer it. **Video and alternate trigger** are untried.
* Glitch, runt and N-edge triggers exist **only as software triggers**, with the blind time above; there is no hardware glitch trigger. Setup / hold and serial-match triggers are not done.
* Hardware source is CH1 only; there is no external trigger input support (the software trigger has CH1 or CH2, and a software hold-off over the events; the hardware hold-off is the setting above).
* Level changes go through the level DAC with a measured zero; the trigger level marker uses raw counts ([chapter 4](04-channels.md)).
* The time base range is **2 us/div to 40 ms/div** (index 9 .. 22); nothing faster (interpolator) and nothing slower (scan mode) is offered.

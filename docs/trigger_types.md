# Trigger types

OpenTrace has two kinds of trigger. The user view with all menu steps is [chapter 6](manual/06-trigger.md); this page is the overview and the developer reference.

| Kind | Types | Decides | Where |
|---|---|---|---|
| Hardware | edge (rising / falling), pulse width (`=`, `!=`, `>`, `<`; positive or negative), overtime (timeout) | which record is taken | armed in the FPGA, `target/otd/config.c` (`cfg_configure`) |
| Software | wider, narrower, glitch, runt, edges, level, differs, bus data | which record is kept (stop on match, or count) | `target/otd/history.c` (live software trigger and search) |

Not offered: slope trigger (tried on the device, inconclusive), video trigger, alternate trigger (CH1/CH2 time multiplex), CH2 as hardware trigger source, trigger coupling, noise rejection, a true horizontal trigger delay (the display window can be moved over the record: [manual chapter 3](manual/03-main-view.md)). The hold-off (100 ns .. 10 s, default 500 ns) is a setting (Experimental: [manual chapter 6](manual/06-trigger.md)). The hardware source is CH1. The software trigger tests CH1 or CH2.

Both kinds can be set from a PC or an AI agent: `Scope.set_trigger` (hardware), `Scope.arm_event_trigger` / `count_events` (software; the same conditions as below, tested on the host with the firmware's own rules), the CLI commands `trigger`, `find-event`, `watch-event` and the MCP tools `set_trigger`, `find_event`, `count_events` ([host_api.md](host_api.md) section 3.2, [chapter 17](manual/17-remote.md)). Each result of the software kind states the dead time.

## Hardware triggers

* **Edge:** slope, level, mode (auto / normal), sensitivity (hysteresis). The automatic level moves the level into the middle of the signal after three untriggered records in auto mode; the automatic sensitivity follows the signal size (see chapter 6).
* **Pulse width:** time T from 20 ns to 1 s in 1-2-5 steps (up to 4 s over the link). `=` matches a window of 95 to 105 % of T. Polarity positive judges high pulses, negative low pulses. Device check: PWM ramp, `> 40 us` triggered at 40.2 to 44.2 us, `< 10 us` at 9.8 us, `= 25 us` at 26.2 to 26.4 us.
* **Overtime:** fires when the signal has stayed low (negative) or high (positive) for T. Device check: T = 5 ms on a source with 20 ms pauses, the record starts after 4.91 ms of low level.

All three work on CH1, and the trigger point is the middle of the record (sample 2022 of 4064).

## Software triggers

A software trigger tests every record that was taken (on the device it costs time, so the scope may test only every n-th record and says so: blind time, `checks every 4th record`). Hits stop the acquisition (stop on match) or are counted; the hit record stays in the history and is pinned.

| Type | Threshold | Hit if |
|---|---|---|
| Wider / Narrower | time | a complete high pulse is wider / narrower than the threshold |
| Glitch | time | a complete pulse of either polarity of at most the threshold width that is at most a quarter as wide as both neighbours, or a single sample sticking out of both neighbours by at least half the swing |
| Runt | percent (10 .. 99) | an excursion above 25 % of the swing (at least 2 samples) whose peak stays below the threshold percent |
| Edges | count (1 .. 4000) | more than that many edges in the record |
| Level | counts (-127 .. 127) | the maximum reaches the value (>= 0) or the minimum reaches it (< 0) |
| Differs | counts (1 .. 254) | the largest deviation from the previous record of the same time base is at least that |
| Bus data | bus condition | an event of the open bus view matches ([bus view](bus_view.md)) |

The same conditions are used by the history search ([chapter 13](manual/13-history-search.md)).

## Register image (developer reference)

`cfg_configure` always forms registers 0x00 and 0x01 completely, so a change of the type leaves no stale bits:

| Type | reg 0x01 | reg 0x00 |
|---|---|---|
| edge | `0x0200` | `0x8000 \| slope << 3` |
| pulse | `0x0204` | `0x8000 \| 1 \| neg << 4 \| when << 5` (`when` code 0x00 `=`, 0x20, 0x40, 0x60) |
| overtime | `0x0202` | `0x8000 \| 4 \| neg << 4` |

For pulse and overtime the time T is written in 10 ns ticks to 0x04/0x05 (T), 0x08/0x09 (T x 95 / 100, low width) and 0x06/0x07 (T x 105 / 100, high width), low word first. Level DACs 0x18/0x19 and 0x1a/0x1b carry the trigger level, 0x22/0x23 the sensitivity, 0x2e bit 0 the auto trigger.

The simulation (`target/otd/hw_sim.c`) reproduces these types, so the trigger logic is tested without a scope (`tools/tests`). Its source `rare:freq:amp:kind:N` puts one event (kind 0 glitch, 1 runt, 2 wide pulse, 3 narrow pulse, 4 missing pulse) into every N-th period of a square clock, the same on both channels, for events of a known rate (`test_otd_events.py`); the Python simulator has the source `rare` with the same events.

## Limits

* Glitch, runt and edge-count triggers exist only as software triggers, with the blind time between records; there is no hardware glitch trigger.
* Between two records the FPGA is blind (read-out, re-arm, refill of the pre-trigger data): 3.2 / 4.3 / 10.2 ms at time base index 13 / 15 / 17, shown in System > DEAD TIME and REC RATE.
* Time base range 2 us/div to 40 ms/div.

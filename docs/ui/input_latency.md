# Input latency: position knob and menu key

Code: `target/otd/main.c` (`key_drain`, `key_pump`), `menu.c` (`panel_key_q`, `panel_flush`, `ui_key_n`), `vert.c` (`vert_pos_move`, `vert_batch`),
`ui.c` (`ui_kick`, tick gap), tests `tools/tests/test_otd_input.py`, measuring tool `tools/input_latency.py`.

## Purpose

A turn of the position knob (CH1 / CH2, trigger level) takes effect at once, a reversal of direction turns the position round at once, and the menu key is answered within one tick. A quick turn delivers several hundred codes per second while one main-loop pass takes 30..100 ms, so the input path never waits for the end of a pass.

## How it works

* **Register look-up:** `key_drain()` reads the key register at the start of every pass, after the record, before the draw, before and after the tick, and inside the long draws (every tick section and every 16th row of the sweep). It takes every code that waits (256 per look-up, 512 in the ring) and only fills the ring, so it can be called from anywhere. `key_pump()` works the ring off at the pass points.
* **Fine knobs** (CH1 / CH2 position, trigger level): `panel_key_q` sums the steps (`knob[k].net`); `panel_flush` applies **one net step per knob** after the batch: `ui_key_n` -> `vert_pos_move` (one write of the front end, cut at the range limit) and one trigger configuration. A reversal inside a batch cancels out; a reversal between batches turns round at once, there is no queue left that runs on. The click sounds once per batch.
* **Stepped knobs, V0, plain keys** act at once. V0 keeps its click / hold logic: the click acts on the release, hold = 600 ms for the pin menu.
* **Tick after a key:** `ui_kick()` starts the next tick at once (at least 16 ms after the last one); the gap stays at most 40 ms for 1.5 s after the last key; in the main loop the tick goes before the trace draw of the pass.
* **Menu key** (F0 press / release): applied in the pump of the same pass.
* The analog stage is untouched: the position is written only by `afe_set_pos` behind the gate, once, with the target value.

## Counters (link `0x6e` op 21)

`[21, reset]` -> `[0][N u8][N x u32 LE][mode u8]`, names in `otd.h` (`KS_*`): `polls`, `codes`, `burst_max` (codes taken in one look-up), `qmax` (deepest backlog), `qdrop`, `gap_*` (time between two looks: max and histogram), `lat_*` (arrival of a code -> its effect applied: count, sum, max, histogram), `show_*` (arrival -> end of the tick that draws it), `knob_codes`, `steps_in` (fine steps seen), `steps_out` (net steps applied), `flushes`, `keys`, `inj`, `caphit`, `batch_max_us`, `pass_max_us`.
The arrival time of a code is: host simulation = the time of the `0x67` command; injected codes = the time of the command; a real code from the register has no time, its arrival is taken as the time of the previous look at the register (an upper bound of its age).

* op 22 `[22, code u16, ...]` puts codes into the ring as if the register had delivered them (host and device; the quadrature codes of the knobs and the key codes are those of `menu.c`).
* op 23 `[23, 0|1]` switches to a simple reference input path (8 codes per pass, one action per code), for comparison measurements only; it resets with the next start.
* Host: `0x67` takes several codes per command and the simulated register holds 512; `OTD_SLOW_TICK_US` (host only) lets a tick take as long as on the device.

## Measurement (`python3 tools/input_latency.py host|device`)

Scenario: CH1 position knob, 160 codes right then 96 codes left (32 codes per command, about 500 codes/s, op 22), net +64; then 60 times MENU ON/OFF and 20 times the same with 12 knob codes before and after. Range 5, position 0, turned back at the end. The numbers are for codes injected into the same ring (register 0x0e itself cannot be driven from the PC), with the real main loop and the real draw load.

| Device | Result |
|---|---|
| steps in the old direction after the reversal | 0 |
| position settled after the last code | 13 ms |
| deepest backlog (`qmax`) | 32 (= one command) |
| code -> effect applied, average / max | 3.5 ms / 6.5 ms |
| code -> picture drawn (reversal run), average / max | 39 ms / 48 ms |
| longest gap between two looks at the register | 9.5 ms |
| menu on/off, key -> end of the tick that draws it, average / max | 79 ms / 103 ms |
| menu key with knob codes around it: code -> applied, max | 2.2 ms |

The menu line is bound by the cost of drawing the menu (a menu tick takes 50..100 ms): the key itself is applied within a few ms, the picture follows after one tick ([paint_order.md](paint_order.md)). The status polling of `input_latency.py` is not a latency measure of the keys: a link command is answered once per pass.

## Tests (`tools/tests/test_otd_input.py`)

Burst with reversal; a reversal inside one batch cancels out; net step = one write per knob; range limit; menu on/off 200 times without a lost toggle and `lat_max < 50 ms`; menu key between knob codes; latency < 50 ms with a 30 ms tick; the register is looked at inside a 160 ms tick (`gap_max < 40 ms`); picture of the menu within one tick after idle; reference-path switch; injection op and reset.

## Limits

* How many codes per detent / per second the real knob delivers and how deep the hardware FIFO of register 0x0e is can only be read from the counters after a real turn (`burst_max`, `qmax`, `gap_max_us`, `lat_max_us`).
* The cost of the menu tick (50..100 ms) bounds the menu response.

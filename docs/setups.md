# Named setup snapshots A and B

Code: `target/otd/snap.c`, menu entries in `menu.c` (Acquire page), rule in `guide.c`, link command in `link.c`. Tests: `tools/tests/test_otd_card_layout.py`.

## What is stored

The **time base and the trigger** (`struct cfg`: time base, slope, level, auto / normal, trigger type and its pulse / overtime parameters), taken under a **name from the signal**: frequency and shape of CH1 ("10.0 kHz SINE", "1.00 MHz SQUARE"), or the time base ("80 us/div") when the signal is not stable. The **vertical stage is not part of a snapshot** and is never written by it (volts per division, position, coupling, probe: the analog stage). The trigger sensitivity (automatic), the run mode and the sleep time stay as they are. A snapshot is restored through `cfg_apply_payload()`, the path of the link command 0x70 (new time base: new statistics, acquisition restarts).

## Use

* **Menu** (Acquire page, entries 6 / 7 / 8): `SETUP A`, `SETUP B`: the value shows the name or "empty". A click **saves** into an empty slot and **loads** a saved one; in value mode turn right = save again (overwrite), turn left = load. `SWAP A/B`: what you changed goes back into the setup you leave and the other one is loaded; if the other one is empty the present setup becomes it (the saved one stays as it was), at the very first use the present setup becomes A. A second press goes back, so two settings can be compared by pressing one key.
* **Suggested:** a saved setup that differs from the present one appears in the section Suggested of the knob menu ("Saved setup A: 10.0 kHz SINE", the entry itself), so a click on it loads it.
* **Link command** `0x6e` op 13: `[13, cmd, slot]`, cmd 0 save, 1 load, 2 swap, 3 query. Reply: `00`, result (0 ok, 1 bad parameter, 2 not possible), current slot (255 none), then per slot `used` and the name (20 bytes, zero padded).
* **Settings:** `snaa0..8` / `snab0..8` (packed fields, level, sensitivity, pulse time, the name four characters per number) and `snapcur`; a damaged line leaves the slot empty.

## Limits

* Tested in the PC simulation, not yet tried on the scope **[open]**.
* No web-app / CLI wrapper (the link command is there). Vertical settings are deliberately out. A third slot, renaming and "this looks like your CAN 500k: load?" (matching a live signal against the saved names) are not done.

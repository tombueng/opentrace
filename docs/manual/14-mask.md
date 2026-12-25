# 14. Mask test

## Purpose

Check, record after record, whether the live signal stays inside a **tolerance band around a reference**: count passes and fails, stop at the first fail, or log it. This is a *golden waveform* test for production-style checks and for catching a signal that changes.

**Status: [device]** for the test itself (ESP32 test signals), **[host]** for the menu pages as described here. The cost per record on the ARM (0.2 to 0.3 ms) is an estimate; the adaptive "every n-th record" rule keeps it safe.

## How the test works

* **The mask is a band around ONE reference.** A live sample passes if it lies between the lowest value of the reference in the window ±y samples minus x counts, and the highest value plus x counts. x is the vertical tolerance (counts; 25 per division = 40 mV at 1 V/div at the default scale), y the horizontal one (samples). The band is computed once when the mask is set; a record then costs one compare pass over the visible window of the chosen channels.
* **Outliers:** real records contain single spike samples (ADC or read-out spikes of 30 to 50 counts). A sample outside the band does **not count** if it is a single spike (it differs from both neighbours on the same side by more than half the band width there). A record **fails** when more than `max_out` counted samples remain (**OUTLIERS**: 0, 1, 2, 4, 8, 16, 32; link default 4); 0 demands none.
* **Which records:** every new record of the **run mode** (not STOP / SINGLE, not while DETECT or autoset run). A record without trigger is compared like any other (a signal that stops fails the mask). A record of **another time base than the reference is not tested** and counted (`time base differs`).
* **Cost limit:** if the test costs more than 1/5 of the record interval, only every n-th record is tested (n up to 64); the card says `checks every 4th record`: the blind time is shown, not hidden.

## Steps

1. Get the good signal on the screen, run, wait for a calm picture (or stop and pick a record in the history).
2. `MENU-SR` opens the **Reference** page: **STORE** into a slot, e.g. R1 ([chapter 10](10-curves.md)).
3. `MENU-SR` again: the **Mask** page. **REFERENCE** R1 .. R4 (an empty slot is marked), **TOLERANCE V** ±1, 2, 3, 4, 6, 8, 12, 16, 25 counts, **TOLERANCE T** ±0, 1, 2, 4, 8, 16, 32, 64 samples, **CHANNELS** CH1 / CH2 / both, **OUTLIERS**, **ON FAIL** `count` / `stop` / `log`, and **MASK** On.
   A change while the mask is on restarts it (counters cleared).
4. The **card** (lower right, refreshed four times a second) shows `MASK R1: PASS` (green), `MASK R1: FAIL 3.3 %` (amber), `MASK R1 FAIL: stopped` (red), or `time base differs` (amber), with pass, fail, the rate and what is tested.
5. **ON FAIL:**
   * **count:** counters only; a fail record is stored in the history in any case (also when the stride would skip it), flagged like a search hit (amber tick, `MATCH`) and **pinned** automatically ([chapter 13](13-history-search.md)).
   * **stop:** as count, and the acquisition stops with the fail record on the display (`MASK FAIL: 18 cnt outside`); RUN tests on (state `stopped` -> `testing`). A sound alarm (four beeps) plays if sound is on.
   * **log:** as count, plus one row in `/own/log/mask.csv` (`t_ms,rec_seq,fail_no,chan,first_sample,dev_counts,violations`; at most 256 KB, no rotation, rows that do not fit are dropped and counted).
6. A new STORE into the mask's slot rebuilds the band and restarts the counters; CLEAR or a transfer ends the test (`mask off: reference changed`). A mask that was on starts again at boot when its reference file loads.

## Reading the result

| Item | Meaning |
|---|---|
| pass / fail | records tested that stayed inside / left the band |
| fail rate | permille of the tested records |
| skipped | records not tested because of the n-th rule |
| other time base | records of a time base that is not the reference's |
| worst deviation | counts outside the band in the last fail record |

## Example results

Reference R1 stored from the live `ringing` signal (time base 13, file 8160 bytes). Same stable signal: ±6 counts gave 43 % fails, ±12 counts 11 %; with `max_out` 0 / 4 / 16 and band ±6 counts / ±20 samples: 33 % / 19 % / 11 % fails; band ±12 with `max_out` 4: 13 %; the **changed** signal (`glitch`): **100 % fails**.
The PWM source, whose pulse widths change continuously, cannot pass a single-record mask (97 % fails, as it should).

## Tips

* **A mask is only as quiet as its signal.** The generator drifts by 1 to 6 samples and two of eleven records differed over hundreds of samples (another phase of the pattern). For a repeating test pattern use more OUTLIERS, a wider band, or a signal without phase jumps.
* Use `count` to measure how often something happens (the rate on the card), `stop` to freeze the first bad record for the history, `log` for an unattended run.
* Chain it: a mask fail pins the record, and the history filter `fails` ([chapter 13](13-history-search.md)) walks only those.
* Set the vertical scale before you store the reference: after a range change a reference is no longer comparable.

## Limits

* The tolerance band is **not drawn** (the reference itself is, when shown); the test sees only the visible window (samples 422 to 3621 around the trigger point).
* A mask checks only records of the **run mode**; single and stopped records are not looked at.
* One reference at a time; a mask learned from an envelope of many records, alignment of the mask and pass / fail limits on measurements are on the roadmap, not in the firmware.
* The counters are not saved; the settings (`mask`, `msl`, `mch`, `mx`, `my`, `mact`, `mmin`, `mout`) are.

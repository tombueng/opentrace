# Compatibility

OpenTrace is built for the **Hantek DSO5072P** and was developed and tested on **one** such scope (original firmware 3.40.0).
Nothing else was tested.

| Device | Status |
|---|---|
| Hantek DSO5072P, firmware 3.40.0 | works (experimental), everything in the manual was run on it or in the PC simulation |
| Other DSO5072P units, other firmware versions | untested; same hardware family, but a different board revision or hardware variant may behave differently |
| DSO5102P / DSO5202P and other Hantek models | untested; may share the hardware family, no claim |
| Other brands | not supported: a different processor, FPGA or display needs a new hardware layer |

## Why other units are a risk

- The scope's own program sets up the analog stage during the first seconds of a normal boot; OpenTrace takes over afterwards
  (about 45 s later, or immediately with the `novendor` boot, see [chapter 1](manual/01-install.md)). This only works if the original program
  of the unit is present and the hardware behaves as OpenTrace expects.
- OpenTrace writes only to a fixed, known part of the hardware (acquisition and trigger). A different hardware variant could treat the same write differently.
- The key map of the front panel, timebase tables and calibration data may differ between models.

## If you want to try another unit

1. Run `python3 tools/install.py --check` first: it only reads.
2. Do not start anything that writes to the analog stage before you have compared the first reads (status, version) with a DSO5072P.
3. Keep the way back in mind: the original program starts again with `ownctl.py disable` or by itself if OpenTrace fails ([INSTALL.md](INSTALL.md), section 6).
4. Then run `python3 -m opentrace dump-system --manifest-only` and post the small manifest ([CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md)); it only reads.
5. A different serial console (3.3 V, 115200 8N1) is the safe way to look at an unknown board. Wrong wiring or 5 V adapters can damage the processor.

A port to other hardware would reuse the user interface, analysis and link code (everything above `target/otd/hw.c`) and need a new hardware
layer: acquisition, trigger and display output.

Reports about other units are welcome: `python3 -m opentrace diag` collects a redacted support report ([chapter 18](manual/18-telemetry.md)). To help build a profile of your model, `python3 -m opentrace dump-system` collects its identification and file information without personal data; see [CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md).

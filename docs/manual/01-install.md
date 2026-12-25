# 1. Installation and the way back

## Purpose

Put OpenTrace on the scope, know what happens at every power-up, and know every way back to the original program. This chapter is the short
operational version; the full text with all troubleshooting rows is [INSTALL.md](../INSTALL.md).

**Read this first.** Installing other software on a device is at your own risk. It may void the warranty, and a mistake can leave the
scope without a working start-up script. The installer is built so that this does not happen (it refuses to touch the start script unless it can
save a known-good original first), but nothing here comes with a guarantee. Status of everything in this chapter: **[device]**, tested on one
DSO5072P (original firmware 3.40.0) with a Linux PC.

## What you need

| | |
|---|---|
| Scope | Hantek DSO5072P, powered on, the **rear USB-B port** connected to the PC (not the front USB-A port) |
| PC | Linux, Python 3.10 or newer, `libusb-1.0`; `pip install -r tools/requirements.txt` (pyusb, numpy, pillow) |
| Package | a release archive `opentrace-<version>.tar.gz` (binaries and assets included), or a source checkout that you build (`gcc-arm-linux-gnueabi`, fonts, see INSTALL.md section 3) |
| USB permission | `sudo cp tools/70-hantek-dso.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`, then unplug and replug the cable |

## Steps: first installation

1. **Look before you leap.** `python3 tools/install.py --dry-run` prints the plan with every file, size and md5 and touches nothing (no USB at all). `python3 tools/install.py --check` is read-only and compares the device with the package.
2. **Install.** `python3 tools/install.py --install-boot` the first time (it replaces the start script `/dso/run.sh` as the very last step, after saving the original as `/dso/run.sh.orig`, and only if the current script is the one this project was developed against; an existing `run.sh.orig` is never overwritten). Later runs: `python3 tools/install.py` (files that already match are skipped).
3. **What the installer does**, depending on what it finds on the scope:
   * *The original program runs* (a fresh scope): only the small bridge `ownd` (6 KB) and the watchdog supervisor `otdog` (1.4 KB) go up first; then the hand-over (RAM only: the watchdog feeder is replaced by `otdog`, the original program stops, `ownd` starts); everything else goes up fast (about 790 KB/s), every file as `<name>.new`, md5 checked, then moved into place. A fresh scope takes about 3 min 25 s end to end (**[device]**).
   * *`otd` already runs*: everything goes up fast. A changed `otd` binary is **not** started over the running one; it runs after the next power cycle. The previous binary stays as `/own/otd.prev`.
4. **Check** again: `python3 tools/install.py --check` (all lines `ok`), then `python3 tools/ownctl.py status`.
5. **Function test** (optional): `python3 tools/otd_check.py` (STATUS, a CONFIG round trip; `--sleep` also tests the screen sleep).

## What happens at every power-up

1. The original program starts first. It sets up the analog stage, so the stage is in a known state when OpenTrace takes over.
2. After **about 45 seconds** (`/own/settle` holds the number of seconds) `/own/boot.sh` first asks `otd -P` whether this unit matches the device profile in `/own/profile.json` (reads only, [CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md)); if not, **the original program simply keeps running**. If it does, `/own/boot.sh` stops the original program and starts `otd` (the start-up animation plays, the interface comes up in about 3 s). Only `otd` and `otdog` remain running.
3. The **boot counter** (`/own/count`) is cleared when `otd` has run for 90 seconds, or when the PC writes 0 to it. Three starts in a row that never became healthy bring the original program back by itself. The same happens when `otd` quits or crashes, or when `/own/otd` is missing.

The three-unhealthy-starts rule was only played through in logic, and a crash loop of `otd` was never tested on the device. The marker-file way back, the
fallback after a `quit`, and the watchdog (a frozen `otd` resets the scope within a minute) **were** tested on the device.

### Booting without the original program (optional)

`python3 tools/ownctl.py novendor on [VB0,VB1]` creates `/own/novendor`. At the next boot `boot.sh` skips the original program, waits for the hardware to come up and starts `otd` with `-K VB0,VB1`: `otd` then writes the whole
analog stage itself (relays, divider before gain, gain, coupling, position settings from the unit's calibration data) and shows `ANALOG COLD START DONE` or `... FAILED`
(also in `/tmp/otd.out` and `/tmp/otd.cold`). The start range should be a high one (default 7 = 500 mV/div with the 1:25 divider) because the start state is written before anything is known about the inputs.
Return: `ownctl.py novendor off`. **[device]**. This mode is also what the vertical knobs need ([chapter 4](04-channels.md)).

## The way back (in order of effort)

1. **Reboot after a RAM-only switch.** The installer's hand-over changes nothing on flash.
2. **Marker file.** `python3 tools/ownctl.py disable` (or `touch /own/disable` on the scope). The next boot starts the original program only. `ownctl.py enable` removes the marker and sets the counter to 0. The installer never creates or removes the marker on its own (only `--disable` does).
3. **Automatic.** Three unhealthy starts, an exiting or crashing `otd`, or a missing `/own/otd`.
4. **The uninstaller.** `python3 tools/install.py --uninstall` (`--dry-run` lists the steps without touching USB): puts `run.sh.orig` back, restores `rcS` (if you used `--install-early`), removes `/own/novendor`, erases the boot logo partition only if it still holds exactly our picture (if you used `--install-logo`). Add `--purge` to also remove our files in `/own` (`otd`, `otdog`, `boot.sh`, `ui/`, counters); without `--purge` the files and the backups stay. After an uninstall the scope starts only the original program. The installer never writes the kernel or the bootloader; `--uninstall` only reports a modified kernel.
5. **Serial console.** A 3.3 V serial console (pads GND / TX / RX next to the USB-B socket, 115200 8N1) gives a root shell without a password. `touch /own/disable`, or `cp /dso/run.sh.orig /dso/run.sh`. Do not tie the adapter ground to the metal shell of the USB-B socket (mains leakage dropped the adapter at every power-up).
6. **The scope's own recovery partition**, which the installer never touches.

### Marker files on the scope

| File | Effect |
|---|---|
| `/own/disable` | next boot starts only the original program |
| `/own/novendor` | next boot without the original program (contains the start ranges, e.g. `7,7`) |
| `/own/nosplash` | no start-up animation |
| `/own/nodog` | keep the original watchdog feeder `wdg` instead of `otdog` |
| `/own/settle` | seconds to wait for the original program before `otd` takes over (default 45) |
| `/own/ui/keys.cfg`, `/own/ui/settings.cfg` | key map override; saved menu settings ([reference](reference.md)) |
| `/own/ui/bg/<name>.raw` | custom backgrounds ([chapter 3](03-main-view.md)) |

### Switching what boots

```sh
python3 tools/ownctl.py status       # who runs (hantek / otd / ownd), marker files, boot counter
python3 tools/ownctl.py disable      # next boot: original program only
python3 tools/ownctl.py enable       # next boot: OpenTrace
python3 tools/ownctl.py commit       # this start was good: counter back to 0
python3 tools/ownctl.py reboot
```

## The USB stick

* **As an installation medium: not available.** A rescue or install path over a USB stick (the bootloader can read a FAT stick; its start command would have to be set) is planned ([roadmap](../roadmap.md)), nothing of it exists.
* **For screenshots and measurements: SAVE TO USB.** A FAT stick at the **front** USB-A port; the key `CT-STU` (SAVE TO USB) writes `opentrace_0001.png` (the screen) and `opentrace_0001.csv` (the measurements and the setup); the number counts up, nothing is overwritten
  ([chapter 5](05-menus.md)). **[host]**: tested in the PC simulation only, not tried on the scope.

## Updating

Run `python3 tools/install.py` again with the new package. If `otd` runs, the new binary is checked and moved into place and takes over at the next power cycle (power-cycle the scope, wait for the boot).
**Never stop `otd` by hand** on a scope that started it from `boot.sh`: the chain then starts the original program in its place (the intended fallback, but not what you want during an update).
Release archives contain `MANIFEST.md5`: `tar xzf opentrace-<version>.tar.gz && cd opentrace-<version> && md5sum -c MANIFEST.md5`.

## Tips

* Count the processes after any switch (`ps` on the scope): either the original program with its helpers, or `otd` and `otdog`. Two display programs at once garble the screen.
* A shell command through the link is killed after 6 seconds; never use `sleep` longer than 5 s in one.
* Never write negative values to `/dev/bkl` (the backlight driver blocks the scope).
* Do not stop `otdog` or the original watchdog feeder by hand without starting the other in the same shell command: the unfed hardware watchdog resets the scope after about 15 seconds.

## Limits

* The original program is still needed for the first 45 s of every normal boot (unless `novendor` is on).
* Kernel and bootloader are never part of an update; the installer does not write them.
* The USB link has **no authentication**: anyone with the cable can run commands as root, read and write any file. Treat the cable like a root console ([chapter 20](20-limits.md)).
* Other models are untested; do not use `--force` on a start script you have not looked at.

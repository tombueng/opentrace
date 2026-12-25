# 19. Troubleshooting

## Purpose

Find the cause and the fix for what goes wrong most often. Sorted by where you see the problem. For install and boot problems the long table is [INSTALL.md section 7](../INSTALL.md).

## First, the rule of thumb for the link

**If the link hangs (a tool waits forever, answers stop, `The scope does not answer`): switch the scope off and on again** and wait for the boot to finish (about 45 s of the original program, then `otd` with the start-up animation). Do not hammer the link with retries; close every other program that holds the USB interface first
(a second terminal, the browser app, the original PC software). A stuck link can have its cause on either side of the cable (the PC's USB stack, the scope's USB gadget side), and it is not the same as a frozen scope: if the picture still moves and the keys still work, the scope itself is fine and only the link needs the power cycle. A *frozen* `otd` (the picture stands still **and** the keys do nothing) is reset by the hardware watchdog within a minute.

## At the PC

| Symptom | Cause and fix |
|---|---|
| `No Hantek DSO found (049f:505a)` | scope off, wrong port (use the **rear USB-B**), or no cable. `lsusb -d 049f:505a` |
| `Access denied` / `Permission denied` | the udev rule is missing or not applied: [chapter 1](01-install.md), then replug. A quick test: run once with `sudo` |
| `Resource busy` | another program holds the device. Close it. In your own script call `usb.util.dispose_resources(dso.dev)` before opening a second `HantekDSO()` |
| `The scope does not answer` | neither protocol answered: power-cycle the scope, wait for the boot, retry |
| replies come one request late | scope USB driver quirk; our tools handle it (`hantek.KICK`); in your own client send a tiny packet right behind each request |
| a shell command through the link returns nothing or is cut | a shell child is killed after 6 s; never `sleep` more than 5 s in it; run long jobs in the background and poll |
| `--check` says `cannot tell what runs` / `unknown` | `ps` shows neither the original program nor `otd` (the 45 s start-up gap); wait and retry |
| `md5 mismatch for ...` | a transfer was corrupted and deleted on the scope; run the installer again, or try another cable or port |
| `... is not the start script we know` | your `/dso/run.sh` differs from the one this project was developed against (another firmware?); look at it before you use `--force` |
| `ui_build/bg.raw or font.bin missing` | `python3 tools/ui_assets.py` (needs fonts-inter, fonts-firacode, Pillow, numpy) or use a release archive |
| `ModuleNotFoundError: usb` / `numpy` | `pip install -r tools/requirements.txt` |
| the browser app: "Unable to claim interface" | the kernel driver `cdc_subset` holds the scope (Linux): install the udev rule of `web/udev` and replug; close the Python tools |
| `dump-system`: `original program's shell is too slow for level full` | the scope still runs the original program: you get level `info` and a small selection. For `files` or `full` install OpenTrace first (`./install.sh`), then run it again |
| `not authorized (pair first)` (a shell command, a file read or write, `dump-system`, an update of an installed firmware, the browser app's diagnostics, installer or dump) | the firmware runs these only for a PC that was paired once; `tools/install.py` offers the pairing itself (`The scope needs your OK: press the blinking MATH key on the scope`). Run `python3 -m opentrace --device pair`, look at the scope: it shows a large question and **blinks the MATH key**; press MATH (any other key denies, 30 s). The token is kept in `~/.config/opentrace/tokens.json` and used automatically; `--shell-token` / `OPENTRACE_SHELL_TOKEN` give one by hand. See [chapter 17](17-remote.md#pairing-for-shell-access) |
| pairing: `locked out, try later` | three questions in a row were not answered or were refused: wait 5 minutes (the scope allows one question in 10 s) |
| pairing: `list full: revoke one on the scope` | 8 PCs are paired: UTILITY > PAIRED CLIENTS shows them, UTILITY > REVOKE ALL removes all, or `opentrace pairings --revoke` from a paired PC removes that one |
| pairing: `pairing file not writable` / `no random source` | the scope allows nothing on purpose (it cannot keep the pairing, or has no `/dev/urandom`); the notice on the screen says the same. Check the flash (`df`, `ls -l /own/ui`) |
| `not authorized` although you paired | the token was revoked at the scope, or the scope was reset, or this PC holds the token of another scope (tokens are kept per device id): pair again; `opentrace pairings --list` shows what the PC holds |
| the question does not blink the key | the LEDs are driven only with `-K` and KEY LEDS other than Off; the question names the key (MATH) in large letters on the screen, press it anyway |
| the question went away before I could answer | it stays 30 s; a key pressed in the first 0.7 s is ignored; press a key that is not MATH and it counts as a refusal |
| `dump-system`: `did not answer` / `link is not used any more` | a step got no answer. Nothing is damaged. Power-cycle the scope if it hangs, then run the same command with `--resume` |
| `dump-system`: `an interrupted dump is in ...` | add `--resume` to continue, or delete `<out>/sysdump-work` to start over |

## At the scope: it does not start

| Symptom | Cause and fix |
|---|---|
| the original screen shows for ~45 s | **normal**: the original program sets up the analog stage first, then `otd` takes over (not with the `novendor` boot) |
| after the boot the original program stays | `/own/disable` exists (`ownctl.py status`), or three unhealthy starts, or `otd` crashed / quit, or `/own/otd` is missing. `ownctl.py enable`, then reboot |
| OpenTrace never takes over, the original program keeps running, although it is installed | the device profile check said no (`/tmp/otd.log` holds the reason; `python3 -m opentrace profile` after the next start shows it): the unit differs from the profile of the DSO5072P, or `/own/profile.json` is missing (run the installer again). Nothing is wrong with the scope. How to get your model supported: [CONTRIBUTING-DEVICES.md](../CONTRIBUTING-DEVICES.md) |
| the screen says READ-ONLY or UNKNOWN DEVICE, the web app shows a profile banner | `otd` was started by hand or by the installer on a unit that does not match its profile: it writes nothing to the hardware (no setup, no record, no LED, no backlight). Power-cycle: the original program starts |
| the picture is garbled after a switch | two display programs running at once. `ps` on the scope; reboot |
| unexpected restart during work | `otdog` got no heartbeat for 30 s, or someone stopped `wdg` / `otdog` by hand (hardware timeout 15 s). Let the boot chain bring it back |
| the scope hangs after something touched the backlight | a negative value written to `/dev/bkl`: the driver blocks; the watchdog resets; never write negative values there |
| the display is dark | the screen sleep dimmed it (System > SLEEP: 1 / 5 / 15 / 60 min, default 60); press a key (that key is not executed). Brightness: Display page |

## At the scope: the picture

| Symptom | Cause and fix |
|---|---|
| the top bar says `AUTO` but never `TRIG'D` | the trigger never fires: a level outside the signal, a signal too small for the sensitivity, or not on CH1. `TG-PHALF` (level to the middle), `TG-PZERO`; the hardware trigger works on **CH1 only** ([chapter 6](06-trigger.md)). A level on the very edge gives 2.5 records per second |
| the top bar says `WAIT` | normal mode and nothing triggers: switch MODE to Auto or fix the level |
| `no period` / `unsteady` on a card | fewer than 3 periods in the record, or the spread is above 25 %: slow the time base, autoset, or the signal is unsteady |
| `unresolved` in amber | the edge is faster than 3 sample periods: use a faster time base |
| CH2 shows dim copies, CH1 does not | **persistence layers** (only when PERSISTENCE is above its default of 1) of the previous pictures, visible because CH2 is not locked to the CH1 trigger ([chapter 10](10-curves.md)); PERSISTENCE = 1 removes them |
| the same curve twice at different heights | a stale reference or the channel separation: Reference page ALL / CLEAR, ANNOTATE Off ([chapter 10](10-curves.md)) |
| labels do not appear | ANNOTATE is Off, or the values are not calm yet (values appear only after about 3 s of stable signal), or there is no free area (close a popup) |
| the cards are gone | Display > CARDS Off, or the menu column covers them (close the menu) |
| flicker | should not occur: every pixel is written once per tick ([paint_order.md](../ui/paint_order.md)); a report with a screenshot is welcome |
| wfm/s low | the signal does not trigger (forced records are about 20 per second), or a popup / bus view / many annotations at a slow tick; 132 .. 145 wfm/s at time base 14 is the reference; the dead time is on the System page |
| a software trigger finds nothing on the ESP32 simulator | the simulator's `smooth` is stored in its flash; a low-pass of 6 removes spikes of 0.5 to 1 us. Reset with `bussim.set_mode("glitch", smooth=0)` |
| the colours look wrong | System > COLOUR SCHEME and BACKGROUND; the colours of the real panel were not compared with the simulation |

## At the scope: keys and menus

| Symptom | Cause and fix |
|---|---|
| F keys do nothing | no menu open: F0 opens the last page; the menu closes after 60 s without a key; `UTILITY > F KEYS` may be set to `F0..F6 rows` |
| a key shows its name in the notice but does nothing | known key without a function in this build; the key map is in [reference.md](reference.md) |
| `unknown key code 42 (logged)` | a key this build does not know: the code is in `/tmp/otd.keys`; override it in `/own/ui/keys.cfg` |
| V0 turns too fast or too slow | Display > V0 SPEED (4 fast, 8 normal, 12 slow, 16 slowest) |
| `history: press STOP first` | the position keys browse only while stopped; press `CT-RS` or use History > BROWSE |
| `front end locked: start otd with -K` | the analog stage is only controlled in the `novendor` boot (`-K`); the default boot leaves it locked: [chapter 4](04-channels.md) |
| `relay limit: 40 per 10 min, wait n s` | too many relay changes (rapid coupling toggling or range changes); wait, the window slides |
| `limit reached`, `most sensitive range`, `largest range` | the end of the position range or the range list |
| the bus view does not open | the time base gives fewer than 8 samples per bit, or the signal was closed before (Bus > FORGET), or VIEW = Off; DETECT may help |
| you cannot leave the bus view | hold V0 for 0.6 s, or Bus > NOW, or VIEW = Off; changing the time base also closes it |
| `no USB stick` | no FAT stick at the **front** port, or the mount timed out (10 s); `saved, unmount timeout: wait before removing` means do not pull yet |
| the buzzer is silent | **SOUND is Off by default**: System > SOUND; also check KEY CLICK, GEIGER, BUS SOUND; the display sleep silences it; `no buzzer` in the menu means the device node could not be opened |
| the settings look reset | `settings.cfg` is written at most every 5 s (it keeps the time base, the trigger, the hold-off and the horizontal position as well as the menu settings): a power cut within 5 s of a change loses that change; a damaged line is ignored. Deleting `/own/ui/settings.cfg` returns the menus to their defaults |

## Safe ways to get information

* `python3 tools/ownctl.py status` (who runs, marker files, boot counter), `python3 tools/install.py --check` (read-only), `python3 -m opentrace diag` (read-only report, [chapter 18](18-telemetry.md)).
* The help page `CT-HELP` > STATUS shows live mode, time base, trigger, rate, history and version without a PC.

## When nothing helps

1. Way back to the original program: `ownctl.py disable` (or `touch /own/disable` from the serial console), reboot ([chapter 1](01-install.md)).
2. Uninstall: `python3 tools/install.py --uninstall` (then `--purge` if you want our files gone).
3. The serial console (3.3 V pads next to the USB-B socket, [INSTALL.md](../INSTALL.md)) is the last resort for a scope that does not boot. The installer never flashes the kernel or bootloader.

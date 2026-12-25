# Installing OpenTrace on a Hantek DSO5072P

> **Experimental.** This installs experimental software on your scope. The original program stays available as the way back (section 6), but make the backup in section 4 first and use it at your own risk.

The installer puts OpenTrace on the scope: `otd` (display, acquisition, USB link), `otdog` (hardware watchdog supervisor), the boot
script and two image assets. Afterwards the scope boots into OpenTrace. The way back to the original program is one marker
file, and it happens by itself if OpenTrace fails to start (section 6).

Tested on one DSO5072P with the original firmware 3.40.0 and a Linux PC. Other models are untested ([`compatibility.md`](compatibility.md)).
All documents: [`index.md`](index.md).

Tools used below: `install.py` (put everything on the scope), `ownctl.py` (status, `disable`, `enable`), `otd_check.py` (function test),
`afe.py` (ranges, coupling, bandwidth, position, see [chapter 4](manual/04-channels.md)).

## 1. What you need

| | |
|---|---|
| Scope | Hantek DSO5072P, powered on, **rear USB-B port** connected to the PC (not the front USB-A host port) |
| PC | Linux, Python 3.10 or newer, `libusb-1.0` |
| Python modules | `pip install -r tools/requirements.txt` (pyusb, numpy, pillow) |
| To build from source | `arm-linux-gnueabi-gcc` (Debian/Ubuntu: `sudo apt install gcc-arm-linux-gnueabi binutils-arm-linux-gnueabi make`); `gcc` for the PC simulation `otd_host` |
| To bake the UI assets | `fonts-inter`, `fonts-firacode`, `python3-pil`, `python3-numpy` (the script silently falls back to another font if they are missing, so check they are installed) |

If you use a release archive (`opentrace-<version>.tar.gz`), the binaries and assets are already inside: skip section 3.

## 2. USB permissions (udev rule)

The scope appears as USB device `049f:505a`. Linux binds a network driver (`cdc_subset`) to that ID; our tools detach it
themselves, but your user needs permission to open the device:

```sh
sudo cp tools/70-hantek-dso.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger
```

Unplug and replug the USB cable. The rule gives the logged-in user access (`uaccess`) and tells NetworkManager to leave the
device alone. Check with `lsusb -d 049f:505a`.

## 3. Build (source checkout only)

```sh
make -C target/otd arm host    # target/otd/otd (ARM, for the scope) and otd_host (PC simulation, used by the tests)
make -C target ownd otdog      # otdog (watchdog supervisor); ownd is only the installer's small bridge
python3 tools/ui_assets.py     # writes ui_build/bg.raw and font.bin (the start-up animation is vector code in otd)
```

`ownd` (`target/ownd.c`) is only the small bridge the installer uses (section 5).

## 4. Before the first write

`install.py --check` is read-only and shows what is on the scope. The installer never touches the original program: it saves the original
start script as `/dso/run.sh.orig` before it changes anything, and never overwrites that copy. The kernel, the bootloader and the
recovery partition are not written.

**Which scope is this? (Experimental)** Before the first write of any kind, the installer (and the Install tab of the web app) reads what the
scope says about itself, with read-only commands only: board and kernel, the software version, the model and hardware variant and the display (never the serial number). It compares that with the profiles in `profiles/`. Only the DSO5072P has one, and it is marked
experimental. `python3 tools/install.py --identify` does just this and writes nothing.

| Result | What happens |
|---|---|
| every value matches a profile | the install goes on; the profile is uploaded to `/own/profile.json` before `otd`, which checks it again at every start |
| known board, this variant has no profile (for example another hardware variant) | **nothing is written**, the original program keeps running, exit status 3. `--force` installs anyway; the firmware then starts read-only and writes nothing to the hardware |
| board not known, or not readable | **nothing is written**, exit status 3, never released by `--force` |

In both refused cases the message names the differences and says how to help: `python3 -m opentrace dump-system` (it only reads) and the
report template (`python3 -m opentrace profile --report`), see [CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md). `--check` shows the same
verdict and `--uninstall` needs none (it only restores what the installer saved).

## 5. Install

Always start with the two safe modes:

```sh
python3 tools/install.py --dry-run     # no USB access: prints the plan, every file, size and checksum
python3 tools/install.py --check       # read-only: compares the device with this package
```

Then install (first time on a scope that still has the original `/dso/run.sh`: add `--install-boot`, see below):

```sh
python3 tools/install.py
```

What the installer installs (all checksum-verified):

| File on the scope | Purpose |
|---|---|
| `/own/otd` | the device program (`ls -l target/otd/otd` for the size) |
| `/own/otdog` | watchdog supervisor, replaces the original watchdog feeder `wdg` |
| `/own/boot.sh` | start chain with fallback, called by `/dso/run.sh` |
| `/own/ui/bg.raw`, `/own/ui/font.bin` | background image and font atlas (about 0.8 MB) |

What happens:

1. The installer connects and looks at `ps` on the scope: the original program, `/own/otd` means `otd`, `/own/ownd` the bridge.
2. **The original program runs** (a fresh scope, or after a plain boot with `/own/disable`). Only a small bridge goes up first, because `otd`
   (about 170 KB) would take far too long that way: `ownd` (6 KB) and `otdog` (1.4 KB). Then the handover:
   the watchdog feeder `wdg` is replaced by `otdog`, the original program stops and `ownd` starts. This is RAM only: **a reboot brings the original program back**.
3. **`ownd` or `otd` runs.** Everything else goes up fast (about 790 KB/s). Every file is uploaded as `<name>.new`, checksum-checked, then moved into place.
   A failed transfer is removed and reported; a half-written file never sits at its final name. Files that already match are skipped.
4. From the bridge the installer then stops `ownd` and starts `otd`. If `otd` was already running and its binary changed, the old one keeps running until the next
   boot (power-cycle the scope); the installer never kills a running `otd`, because `boot.sh` would start the original program in its place.
5. The way back is verified: if `/dso/run.sh` already calls `/own/boot.sh`, then `/dso/run.sh.orig` must exist.

Run it again at any time (for example after an update): files that already match are skipped.

**An update while `otd` runs needs a one-time pairing.** `otd` runs shell commands and file transfers only for a paired PC ([chapter 17](manual/17-remote.md#pairing-for-shell-access)). When `install.py` (or `install.sh`) finds a running `otd` it prints `The scope needs your OK: press the blinking MATH key on the scope`; press MATH at the scope within 30 s (any other key denies), and the installer goes on. The token is kept in `~/.config/opentrace/tokens.json`, so later updates from this PC ask nothing. The first installation, which goes through the original program's own shell, is not affected.

### First-time boot chain

A fresh scope runs its own `/dso/run.sh`. To let our boot script take part (with the fallback of section 6):

```sh
python3 tools/install.py --install-boot
```

This saves the original script as `/dso/run.sh.orig` **first**, and only if the current `/dso/run.sh` is the script this package was made for (checksum match;
`--force` overrides this if you checked it yourself), then replaces `/dso/run.sh` as the very last step. An existing `/dso/run.sh.orig` is never overwritten.
**From the next boot on the scope starts OpenTrace** (after about 45 seconds, during which the original program still sets up the analog stage), unless `/own/disable` exists.
Use `--disable` to create that marker file in the same run if you want to install first and switch later (`tools/ownctl.py enable` removes it).
The installer never creates or removes `/own/disable` on its own.

### Boot extras and the way out (installer and uninstaller)

Everything the installer changes outside `/own` has an undo in `--uninstall`:

| Option | What it does | What `--uninstall` does about it |
|---|---|---|
| `--install-boot` | replaces `/dso/run.sh` (the original script is saved as `run.sh.orig` first, never overwritten) | copies `run.sh.orig` back |
| `--install-early` | `/own/bootfill` fills the screen at the very top of the boot (one line after `mdev -s` in `/etc/init.d/rcS`; the original rcS is saved as `/own/rcS.orig`, an unknown rcS is refused) | restores rcS from `/own/rcS.orig` (checked against the known checksum), removes `/own/bootfill` |
| `--install-logo` | writes our boot logo (`ui_build/boot_logo.rgb565`, made by `tools/make_boot_logo.py`) to the LOGO NAND partition, which the bootloader shows before the kernel; read back and compared | erases the partition only if it still holds exactly our picture (`/own/boot_logo.md5`); a picture someone else put there is left alone |
| `ownctl.py novendor on` (boot without the original program, `otd -K`: the only boot in which `otd` writes the analog stage itself) | `/own/novendor` | removes the file: the original program runs again and the analog stage stays locked for `otd` |
| `--uninstall --purge` | | also removes our files in `/own` (`otd`, `otdog`, `boot.sh`, `ui/`, counters); without `--purge` the files and the backups stay |

`python3 tools/install.py --uninstall --dry-run` lists the steps without touching USB. After an uninstall the scope starts only the original program at the next power-up.
The installer never writes the kernel or the bootloader.

### Switching what boots

```sh
python3 tools/ownctl.py status       # who runs (original program / otd / ownd), marker file, boot counter
python3 tools/ownctl.py disable      # next boot: original program only
python3 tools/ownctl.py enable       # next boot: OpenTrace (removes /own/disable, counter 0)
python3 tools/ownctl.py commit       # this start was good: counter back to 0 (otd does it by itself after 90 s)
python3 tools/ownctl.py reboot
```

Three starts in a row that were not healthy bring the original program back by itself.

### Function test

With `otd` running:

```sh
python3 tools/otd_check.py             # STATUS, CONFIG (timebase and slope round trip)
```

`otd` already contains the key map of the DSO5072P; a different key map can be placed in `/own/ui/keys.cfg` (read at start, power-cycle afterwards).

### Checks on the scope

With `otd` running (all read the scope and change only settings, never the analog stage):

```sh
python3 tools/accept.py                    # acceptance run against known signals (see its header)
```

These need the signal of the ESP32 bus simulator on CH1 / CH2 (GPIO25 / GPIO26, 0..3.3 V); `bus_sim` is flashed with `arduino-cli`, see [`../esp32/bus_sim/README.md`](../esp32/bus_sim/README.md).
`python3 -m pytest tools/tests/test_install.py -q` runs the installer against an in-memory fake scope (no USB) and is a good first test.

### Optional start files on the scope

| File | Effect |
|---|---|
| `/own/disable` | next boot starts only the original program |
| `/own/nosplash` | no start-up animation |
| `/own/nodog` | keep the original watchdog feeder `wdg` instead of `otdog` |
| `/own/settle` | seconds to wait for the original program before `otd` takes over (default 45) |
| `/own/ui/keys.cfg`, `/own/ui/settings.cfg` | key map; menu defaults ([setups](setups.md), [reference](manual/reference.md)) |

### Alternative: installing from the browser (WebUSB)

The **Install** tab of the web app ([`web/README.md`](../web/README.md), "Install over WebUSB") can do the same install / update, "install boot chain" and
uninstall from Chrome, Edge or Opera over WebUSB, with the same atomic `<name>.new` + md5 + `mv` pattern and the same safety invariants as this tool
(`tools/install.py` and `tools/takeover.py` are the ones that were actually run against the real device; see "Installer test on the device" at the end of this
file). **This page is an alternative, not the primary path** - it has not been recommended as the main path until a real install over WebUSB has been run and reviewed. Everything in the web installer was tested against a mock device in the browser, never against the real scope.

**Updating an installed `otd` from the browser needs the same one-time pairing as `install.py`** (see "An update while `otd` runs needs a one-time pairing" above): the section **Pairing** on the Install tab asks, the scope shows the question and blinks MATH, and the update goes on after the key press; the browser keeps its token (in its own storage, for that page address only), so the next update asks nothing. The first installation on the original program needs no pairing. Details: [`web/README.md`](../web/README.md), "Pairing in the browser".

## 6. The way back and safety

In order of effort:

1. **Reboot after the handover.** The installer's handover is RAM only; the next boot follows the boot chain again.
2. **Marker file.** `python3 tools/ownctl.py disable` (or `touch /own/disable` on the scope) makes the next boot start the original program only.
3. **Automatic.** After three starts that were not healthy (a start is healthy when `otd` has run for 90 s, or the PC wrote 0 to `/own/count`),
   or when `otd` quits or crashes, `/own/boot.sh` starts the original program on its own.
4. **Serial console.** 3.3 V pads GND / TX / RX next to the USB-B socket, 115200 8N1, root shell. Then:
   `touch /own/disable`, or `cp /dso/run.sh.orig /dso/run.sh`.
5. The original recovery partition, which is never touched.

Safety notes:

- **Watchdog.** `otdog` feeds the hardware watchdog only while `otd` keeps changing `/tmp/otd.hb`. A frozen `otd` therefore resets the scope within a minute.
  Never stop the original feeder `wdg` and start `otdog` in two separate shell commands: the unfed watchdog resets the scope after about 15 seconds.
  The installer does it in one command.
- **Device shell commands.** A shell child of `otd`/`ownd` is killed after 6 seconds: never use a `sleep` longer than 5 s in such a command.
- **Do not stop `otd` by hand** on a scope that started it from `boot.sh`: the chain then starts the original program in its place (which is the intended fallback, but
  not what you want during an update).
- **Never write negative values to `/dev/bkl`** (the backlight driver blocks); `otd` clamps its own values.
- **The analog stage** is only written through guarded, rate-limited sequences ([chapter 4](manual/04-channels.md)).
- **Two display programs at once** garble the screen. After any manual switch check with `ownctl.py status` that exactly one of them runs.

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `No Hantek DSO found (049f:505a)` | Scope off, wrong USB port (use the rear USB-B), or no cable. Check `lsusb -d 049f:505a`. |
| `usb.core.USBError: Access denied` / `Permission denied` | udev rule missing or not applied: section 2, then replug. A quick test: run once with `sudo`. |
| `Resource busy` | Another program holds the device (a second terminal, or the original PC software). Close it. The installer detaches `cdc_subset` itself. In your own script: call `usb.util.dispose_resources(dso.dev)` before you open a second `HantekDSO()` in the same process (the installer does this before every reconnect). |
| `ownctl.py` reports no answer | Neither protocol answered. Power-cycle the scope, wait for the boot to finish (about 45 s of the original program, then `otd`), retry. |
| `ModuleNotFoundError: usb` / `numpy` | `pip install -r tools/requirements.txt`. |
| `ui_build/bg.raw or font.bin missing` | Run `python3 tools/ui_assets.py` (needs fonts-inter, fonts-firacode, Pillow, numpy) or use a release archive. |
| `missing files: ... (build with: ...)` | Build the binaries (section 3) or use a release archive. |
| `Not a scope OpenTrace may be installed on` (exit status 3) | The model check refused the scope; the message says which value differs. Nothing was changed and the original program still runs. Send a report ([CONTRIBUTING-DEVICES.md](CONTRIBUTING-DEVICES.md)); `--force` exists only for a known board with another variant. |
| `ownd did not come up` / `otd did not come up` | Reboot the scope (the boot chain or the original program returns), then run the installer again. |
| `checksum mismatch for ...` | A transfer was corrupted and has been deleted on the scope. Run the installer again; if it repeats, use another USB cable or port. |
| `... is not the script we know` (`--install-boot`) | Your `/dso/run.sh` differs from the one this package was made for (a different firmware version?). Look at it, and only then use `--force`. |
| Screen garbled after a switch | Probably two display programs running. Reboot. |
| `--check` says `cannot tell what runs` / `unknown` | `ps` shows none of the known programs, for example during the 45 s start-up gap. Wait and retry. |
| `/own/otdog` missing | Upload `otdog` first (run `install.py`). |
| Fonts look different after `ui_assets.py` | Inter or Fira Code not installed, a fallback font was used. Install `fonts-inter` and `fonts-firacode`. |
| Replies come one request late | Scope USB quirk. Our tools handle it; if you write your own client, send a tiny packet right behind each request. |
| A shell command through the link returns nothing or is cut | A shell child of `otd` is killed after 6 s. Never use `sleep` longer than 5 s in such a command; run long jobs in the background and poll. |
| Scope hangs after a command that touches the backlight | Someone wrote a negative value to `/dev/bkl`; the driver blocks. `otdog` lets the hardware watchdog reset the scope; never write negative values there (`otd` clamps its own). |
| Software trigger or glitch search finds nothing on the ESP32 simulator | `bus_sim` stores `smooth` and `noise` in its flash and keeps them across restarts. A low-pass of 6 removes spikes of 0.5 to 1 us completely. Reset with `bussim.set_mode("glitch", smooth=0)` (`tools/bussim.py`). |
| Unexpected restart of the scope during work | `otdog` stopped getting a heartbeat (30 s unchanged `/tmp/otd.hb`) or you stopped `wdg` / `otdog` by hand (hardware timeout 15 s, `HW_TIMEOUT_S` in `target/otdog.c`). Let the boot chain bring it back; see section 6. |

## 8. Verifying a download

Release archives contain `MANIFEST.md5`:

```sh
tar xzf opentrace-<version>.tar.gz && cd opentrace-<version>
md5sum -c MANIFEST.md5
```

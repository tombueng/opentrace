# Contributing data of another scope model

OpenTrace was developed on one unit, a DSO5072P with software 3.40.0. Other models of the same family differ in details that the code
must know: the hardware variant, the memory and display configuration, which optional hardware they have. We do
not guess these values, and we do not ship settings for a model we have never seen. A **device profile** (a file of such values, each
tagged with whether it was verified on a real unit) is built from data of that model, and only you can provide
it. This page describes the command that collects the data, what is in the result, and how to hand it over.

You do not need to install anything on the scope for the first step. You need the PC software ([README](../README.md)) and a USB cable.

## Device profiles: what OpenTrace does on a scope it does not know (Experimental)

OpenTrace writes to the hardware of a scope only when it has a **profile** of exactly that unit. A profile is a small file in
[`profiles/`](../profiles) with the values that identify a model (board, kernel, software version, model name, hardware variant, display). Today there is one, for the DSO5072P, marked
experimental; the other models of the family are listed as `unknown` (a name and nothing else). Nothing is guessed: a value that cannot be
read counts as a difference.

| Where | What it does with a scope that does not match |
|---|---|
| installer (`install.py`, `install.sh`, `install.ps1`, the Install tab of the web app) | reads the scope first (read only). No match: **nothing is installed**, the original program keeps running, exit status 3. `--force` is accepted only for a *known board with an unknown variant*, never for an unknown board. |
| firmware (`otd`, every start) | compares the unit with `/own/profile.json`. **Known board, other variant**: read only. Nothing is written to the analog or acquisition hardware, no LED, no backlight; the link and the screen say so. **Board not known, or no profile file**: the hardware and the screen are not opened at all, only the link answers. |
| boot script | asks `otd -P` before it takes over from the original program; anything but "matches" leaves the original program running, as if OpenTrace were not installed. |

Where you see it: `python3 -m opentrace profile` (state `supported`, `readonly` or `unknown`, the first difference and what was read),
the field `profile` in the link `STATUS` (offset 312), the Status widget and a banner of the web app, and a line at the bottom of the
scope's screen when it runs read-only. `python3 -m opentrace profile --report` writes the report template that goes with your data.

**What you send for a model that has no profile**

1. Run `python3 -m opentrace dump-system` (below). It only reads.
2. Run `python3 -m opentrace profile --report --out report.md` and fill in the gaps (model, where and when you bought it, what happened).
3. Send both files as described at the end of this page. A profile for your model is made from them; only after someone has tried it on that
   model is it marked as tested, and everything stays *experimental* for a long time.

The report holds no serial number.

## What `dump-system` does

```
python3 -m opentrace dump-system --dry-run                  # plan, sizes, times; the scope is not opened
python3 -m opentrace dump-system --manifest-only            # level info, writes only the small manifest
python3 -m opentrace dump-system                            # level info, writes one archive
python3 -m opentrace dump-system --level files              # plus the small files (configuration, scripts, kernel modules)
python3 -m opentrace dump-system --level full               # plus the whole file system (needs the fast link)
```

Run it from the `tools/` folder. It first shows what it will copy and asks for your consent (`--yes` skips the question once you have
read it). It then writes into `--out DIR` (default `./opentrace-system`):

* `opentrace-system-<type>-<hash>.tar.gz`, the archive, or with `--manifest-only` the file `opentrace-system-<type>-<hash>.manifest.json`
* `opentrace-sysdump-<time>.log`, a step log with one JSON line per access to the scope (`--log FILE` puts it elsewhere); it holds no file contents

| Level | Content | Time |
|---|---|---|
| `info` | identification (software version, hardware variant, kernel, CPU, memory, flash partitions, display, process list, which optional hardware the unit has), the list of all files with size and md5, a profile draft | a few minutes (the plan shows the estimate for both links) |
| `files` | plus the small files: configuration, scripts, kernel modules | fast link: seconds to a minute; original program: a small selection, a time is shown before it starts |
| `full` | plus every file of the root file system, in blocks of 256 KB that are checked one by one; `--raw-mtd` adds the raw bootloader, kernel and logo partitions | fast link only: the plan shows the size and time (typically tens of MB, some minutes) |

**Two links.** With OpenTrace running on the scope the link is fast. With the original program still running (nothing installed yet)
the scope's shell answers about 150 bytes per second, replies are limited to a few KB, and long command lines get lost. The command
then does level `info` and a small selection of files, tells you how long that takes, and says how to get the fast link:
install OpenTrace first (`./install.sh`, [INSTALL.md](INSTALL.md)) and run `dump-system` again for `files` or `full`.

**Read only.** Nothing on the scope is changed: no setting, no register write, no key. The only things written there are temporary
files named `/tmp/ot.*` in its RAM (the file list, one 256 KB block at a time), and they are removed at the end. Every command sent is
checked against a read-only rule before it goes out.

**Interrupting and resuming.** Press Ctrl-C at any time: nothing is damaged. The finished parts stay in `<out>/sysdump-work/`;
`--resume` continues, and files and blocks that are already complete and checked are not read again. A step that gets no answer within
`--step-timeout` seconds (default 60) ends the run with a message and the same way back. No archive appears under its final name
until it is complete and checked (it is written as `.part` first).

If a firmware asks for a pairing before it accepts shell commands, the command stops with `not authorized (pair first)` and tells you
to pair this PC (`opentrace pair`, which comes with that firmware); the token is then passed with `--shell-token` or
`OPENTRACE_SHELL_TOKEN`. Firmware that does not ask needs no token.

## What is in the archive

```
opentrace-system-<type>-<hash>/
  manifest.json      format opentrace-system/1 (below)
  README.txt         what this is, what was removed, how to send it
  info/*.txt         system information as text, personal data removed
  files/<path>       the copied files (levels files, full)
  raw/*.bin          raw flash partitions (only --raw-mtd)
```

`manifest.json`:

| Field | Content |
|---|---|
| `schema`, `tool`, `created_utc`, `level`, `requested_level`, `complete`, `notes` | format, tool version, time (UTC), the level that was done and asked for, whether every wanted file was copied, remarks (for example "too slow for level full") |
| `link` | `fast` or `original-program-shell`, echo time |
| `device` | model name, software version, hardware variant, kernel, CPU, memory, flash partitions, display geometry |
| `hardware_presence` | which optional hardware the unit has (below) |
| `fingerprint` | a hash over the sorted md5 list of the files: two units with the same software have the same one |
| `files` | per file: `path`, `size`, `md5`, `sha256`, `status`, and for stored files `stored_size`, `stored_sha256`, `redacted` |
| `privacy` | counts of what was replaced, files held back, the list of what is never included |
| `profile` | a draft of a device profile; every value is `{"value": ..., "evidence": "device", "verified_on_device": false}`; `not_collected` names the fields that could not be read |
| `steps` | the steps that failed and the number of steps |

`status` of a file is `listed` (only in the list), `stored`, `hash_only` (a binary that may contain personal data: its hash is
given, the file is not), `excluded: <reason>` (never copied, see below, and no hash is given), or `failed: ...`.

### `hardware_presence`

What the unit has, as `{"value": "yes" | "no" | "unknown", "evidence": "..."}` for each of `sd_slot`, `usb_host`, `ethernet`, `touch`,
`battery`, `fan_control`, `external_fifo`. When the sources disagree, or nothing could be read, the value is `unknown` and the
evidence says so. `usb_host` also lists the vendor and product ids of attached devices (no serial numbers).

## What is removed or left out

* **Removed from text files and from the information text:** serial numbers, operator name, MAC addresses, IPv4 and IPv6 addresses, the
  host name of your PC, home paths and user names, and every line that mentions a password, key, token or network name. The numbers are
  in `privacy.redactions`.
* **Hash only:** a binary file that contains one of these (the serial number, your host or user name, a MAC address, a home path) is
  listed with its hash and not stored. IP addresses cannot be told from version numbers in programs; the addresses of the scope itself
  are checked.
* **Never read into the archive:** the OpenTrace installation on the scope
  (`/own`), saved user data (`/param`, USB sticks, home directories), shell histories, network configuration, passwords, keys,
  certificates, Wi-Fi settings, and any file whose content looks like credentials. They are listed as `excluded: credentials`,
  `network`, `personal`, `volatile` or `own-software`, without a hash.

After the archive is built, the tool opens it again, compares every member with the manifest and searches all of it for the
patterns above; if anything is found it writes no archive at all.

**The tool has no network code and sends nothing.** The result is a file on your PC.

## Check it yourself

```
tar tzf opentrace-system-dst1202b-1a2b3c4d.tar.gz               # the list of members
mkdir check && tar xzf opentrace-system-*.tar.gz -C check       # unpack into an EMPTY folder
python3 -m json.tool check/*/manifest.json | less                # read the manifest
grep -r "<serial>" check | head                                 # where something was replaced
```

Redaction works on patterns and cannot know every private word. Look through `files/` before you send it.

## Handing it over

1. **Open an issue** with the form [device-report](../.github/ISSUE_TEMPLATE/device-report.yml): model, firmware version, operating
   system, link state, and the content of the small `.manifest.json` (a few KB; made with `--manifest-only`). It is safe to paste
   publicly: it has hashes, identification and the profile draft, no file contents.
2. **Offer the archive.** Say in the issue that you can provide it. A maintainer answers and tells you where to send it. **Do not attach the
   archive to the public issue**: it contains system files of the scope, which must not be uploaded to a public place.
3. The maintainers use the files privately, to build the profile. They do not publish or redistribute them. What goes public
   afterwards are the profile values (numbers and tables), with the evidence field marking them as coming from a unit.

Sending the archive is entirely your decision. The manifest alone already helps a lot.

Related: [compatibility](compatibility.md), the support report `opentrace diag` ([chapter 18](manual/18-telemetry.md)), the command line
([host_api.md](host_api.md)).

#!/usr/bin/env python3
"""Control what the scope boots: the Hantek software or our own (otd/ownd).

    python3 tools/ownctl.py status        # who is running, lock file, boot counter
    python3 tools/ownctl.py enable        # from the next boot run our software (otd; resets the counter)
    python3 tools/ownctl.py disable       # from the next boot run the Hantek software (default)
    python3 tools/ownctl.py commit        # the current boot was good: boot counter to 0
    python3 tools/ownctl.py handover      # switch from the Hantek software to ownd right now (RAM only)
    python3 tools/ownctl.py novendor on [VB0,VB1]   # next boot without the Hantek program: otd sets up the analog stage itself (range 3..10, default 7,7)
    python3 tools/ownctl.py novendor off            # back: the Hantek program initializes the analog stage
    python3 tools/ownctl.py reboot

Mechanism: /dso/run.sh -> /own/boot.sh (boot counter, lock file /own/disable); falls back to /dso/run.sh.orig.
"""
import re
import sys
import time

import hantek
from hantek import HantekDSO
import ownd_client as oc


def classify_ps(ps):
    """Tell from the device's `ps` output what is running: 'hantek' (dso.exe), 'otd' (/own/otd -t ...),
    'ownd' (bridge/fallback) or 'unknown'. Hantek is checked first (both run briefly during a handover).
    A shell answering "not authorized (pair first)" means otd with a locked shell (pairing, docs/host_api.md section 11)."""
    if "not authorized (pair first)" in ps and len(ps) < 100:
        return "otd"
    if re.search(r"(^|[\s/])dso\.exe\b", ps, re.M):
        return "hantek"
    if re.search(r"/own/otd\s+-t\b", ps):
        return "otd"
    if re.search(r"/own/ownd\b", ps):
        return "ownd"
    return "unknown"


def connect():
    """Connect to the Hantek software, otd or ownd; returns (device, 'hantek'|'otd'|'ownd'|'unknown')."""
    for kick, who in ((False, "hantek"), (True, "ownd")):
        hantek.KICK = kick
        d = HantekDSO()
        for _ in range(4):
            try:
                d.echo(b"x")
                # all three programs have the shell: tell them apart via ps
                return d, classify_ps(d.shell("ps"))
            except Exception:
                d._flush()
        d.dev.reset() if False else None
        import usb.util
        usb.util.dispose_resources(d.dev)
    raise SystemExit("The scope does not respond")


def handover(d):
    """Stop the Hantek software and start /own/ownd (RAM only; a reboot undoes it)."""
    pids = d.shell("pidof dsod").split(); dso = d.shell("pidof dso.exe").split()
    d.shell(f"(kill -9 {' '.join(pids)}; sleep 1; kill -9 {' '.join(dso)}; sleep 2; /own/ownd) >/dev/null 2>&1 &")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    d, who = connect()
    sh = lambda c: d.shell(c).strip()
    if cmd == "status":
        if "not authorized" in sh("echo ok"):
            sys.exit("Currently running: our software (otd). Lock file, boot counter and novendor are readable only after pairing (MATH key, e.g. during tools/install.py).")
        print("Currently running:", {"otd": "our software (otd)", "ownd": "our software (ownd, fallback)",
                              "hantek": "Hantek software"}.get(who, "unknown"))
        print("Lock file /own/disable:", "yes (next boot: Hantek)" if sh("[ -e /own/disable ] && echo yes || echo no") == "yes" else "no (next boot: otd)")
        print("Boot counter:", sh("cat /own/count"))
        nv = sh("cat /own/novendor 2>/dev/null")
        print("Running without the Hantek program (/own/novendor):", f"yes, ranges {nv or '7,7'}" if sh("[ -e /own/novendor ] && echo yes || echo no") == "yes" else "no")
    elif cmd == "enable":
        sh("rm -f /own/disable; echo 0 > /own/count; sync")
        print("Our software will run at the next boot.")
    elif cmd == "disable":
        sh("touch /own/disable; echo 0 > /own/count; sync")
        print("The Hantek software will run at the next boot.")
    elif cmd == "novendor":
        sub = sys.argv[2] if len(sys.argv) > 2 else ""
        if sub == "on":
            rng = sys.argv[3] if len(sys.argv) > 3 else "7,7"
            if not re.fullmatch(r"(10|[3-9]),(10|[3-9])", rng):
                sys.exit("Ranges as VB0,VB1 with 3..10 (e.g. 7,7)")
            sh(f"echo {rng} > /own/novendor; echo 0 > /own/count; sync")
            print(f"At the next boot otd runs WITHOUT the Hantek program (ranges {rng}). After three failed boots the Hantek program comes back automatically.")
        elif sub == "off":
            sh("rm -f /own/novendor; echo 0 > /own/count; sync")
            print("At the next boot the Hantek program initializes the analog stage again.")
        else:
            sys.exit(__doc__)
    elif cmd == "commit":
        sh("echo 0 > /own/count; sync"); print("Boot counter set to 0.")
    elif cmd == "handover":
        if who != "hantek": sys.exit(f"{who} is already running")
        handover(d)
        print("Handover started: ownd takes over (a reboot undoes it).")
    elif cmd == "reboot":
        d.shell("(sleep 1; sync; reboot) >/dev/null 2>&1 &"); print("Reboot triggered.")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

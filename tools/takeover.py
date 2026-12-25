#!/usr/bin/env python3
"""Switch a running Hantek scope over to OpenTrace (RAM only; a reboot brings Hantek back).

    python3 tools/takeover.py            # watchdog to otdog, ownd, timebase/trigger, ownui
    python3 tools/takeover.py --no-ui    # only ownd + watchdog

Order: stop wdg -> start otdog (feeds the hardware watchdog, heartbeat monitoring) -> stop dsod/dso.exe
-> start ownd -> FPGA (timebase 14, rising edge, level -40) -> ownui. Lists the processes at the end.
"""
import sys
import time

import hantek
import ownd_client as oc
import tbtrig as t


def procs(d):
    return [l.split(None, 3)[-1] for l in oc.shell(d, "ps").splitlines()
            if any(k in l for k in ("dso.exe", "dsod", "ownd", "ownui", "otdog", "wdg"))]


def switch_to_ownd(d):
    """Hantek -> ownd (RAM only): replace wdg by otdog, stop dsod/dso.exe, start ownd, reconnect.
    `d` is a live HantekDSO connection (KICK False); returns the new connection to ownd (KICK True).
    Also used by tools/install.py as a bridge."""
    d._flush()
    ps = d.shell("ps")
    if "/own/ownd" in ps:
        raise SystemExit("ownd is already running")
    pids = {}
    for l in ps.splitlines():
        for k in ("dsod", "dso.exe", "wdg", "otdog"):
            if l.split()[-1:] and (l.endswith(k) or l.endswith("./" + k) or l.endswith("/" + k)):
                pids.setdefault(k, []).append(l.split()[0])
    if "otdog" not in pids:
        if "yes" not in d.shell("sh -c '[ -x /own/otdog ] && echo yes'"):
            raise SystemExit("/own/otdog is missing: without it the hardware watchdog would go unfed")
        # one command, no gap: the hardware watchdog would reset the scope if nobody feeds it for ~15 s
        kill = ("kill " + " ".join(pids["wdg"]) + "; ") if "wdg" in pids else ""
        d.shell(f"sh -c '{kill}/own/otdog </dev/null >/dev/null 2>&1 &'")
        time.sleep(2)
    vend = pids.get("dsod", []) + pids.get("dso.exe", [])
    if vend:
        d.shell(f"sh -c '(kill -9 {' '.join(pids.get('dsod', []))}; sleep 1; kill -9 {' '.join(pids.get('dso.exe', []))}; sleep 2; "
                "/own/ownd) </dev/null >/dev/null 2>&1 &'")
    else:
        d.shell("sh -c '/own/ownd </dev/null >/dev/null 2>&1 &'")
    time.sleep(9)
    import usb.util
    usb.util.dispose_resources(d.dev)
    hantek.KICK = True
    d = hantek.HantekDSO()
    d._flush()
    return d


def main():
    ui = "--no-ui" not in sys.argv
    hantek.KICK = False
    d = switch_to_ownd(hantek.HantekDSO())
    t.configure(d, 14, 0, level=-40)
    if ui:
        oc.shell(d, "sh -c '/own/ownui 400 0 1 </dev/null >/tmp/ui.out 2>&1 &'")
        time.sleep(3)
    print("Processes:", procs(d))


if __name__ == "__main__":
    main()

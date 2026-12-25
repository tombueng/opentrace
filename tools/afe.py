#!/usr/bin/env python3
"""Analog front end through the gated writer of otd (link command 0x7c ops 5..11): ranges, coupling, bandwidth, position.

CHANNELS ARE CALLED 1 AND 2 (CH1, CH2) everywhere in this tool. 0-based numbers are only accepted with --zero-based (then 0 = CH1, 1 = CH2);
without it the channel 0 is refused. Ranges are the index VB 0..10 = 2 5 10 20 50 100 200 500 mV, 1 2 5 V per division AT THE INSTRUMENT INPUT (the scope shows
this times the probe factor, e.g. 10x probe: VB 5 = 1 V/div).

    python3 tools/afe.py enable --i-understand        # creates /own/ui/analog.enable (needed only for position DAC writes over the link); `disable` removes it
    python3 tools/afe.py vb CH VB [--allow-sensitive] --i-understand
    python3 tools/afe.py couple CH dc|ac|gnd --i-understand
    python3 tools/afe.py bw CH on|off --i-understand  # on = 20 MHz limit
    python3 tools/afe.py pos CH COUNTS --i-understand # position in ADC counts (25 per division)
    python3 tools/afe.py cold VB0 VB1 [dc|ac|gnd] [--force] --i-understand   # repeat the cold start (steps C10..C12); --force replays over the existing state
    python3 tools/afe.py state | log                  # read only; state prints CH1 and CH2 with V/div, coupling, bandwidth and position

The analog stage is controlled ONLY on a scope started with -K (otd writes the whole front end itself from the calibration file, boot file /own/novendor).
In the default boot the analog gate stays closed and every command here is refused. The library `opentrace` (Scope.set_vertical, MCP tools) uses the same firmware paths.

!!! SECURITY WARNING !!!  Ranges, coupling and bandwidth switch relays and the input divider of the analog input stage. Keep both inputs OPEN (no probes,
no signal source) while you try them, never connect mains or an unknown signal, change one thing at a time. otd keeps the safe orders (gain before the
divider when removing it, divider before gain when inserting it, DC <-> GND only through AC, 10 ms between relay bits, 100 ms between range changes of a
channel, 40 relay-bit changes in any 10 minutes) and locks after a rule that protects the hardware is hit. The scope shows a warning card while a gate file exists."""
import struct
import sys

import hantek
import ownd_client as oc

hantek.KICK = True
WARN = """
  ***  SECURITY WARNING: analog input stage  ***
  This switches relays, the input divider and the gain. Keep both inputs OPEN (no probes, no signal source). Never connect mains
  or an unknown signal. One change at a time. otd refuses dangerous orders and locks until restart after a hardware rule is hit.
"""
REASONS = {1: "bad channel", 2: "locked: the analog stage is controlled only on a scope started with -K", 3: "front end not initialised (cold start with -K needed)", 4: "fault latched: restart otd", 5: "out of window", 6: "too fast", 7: "write cap",
           8: "no hardware", 12: "unused", 13: "not armed (no cold start on this run)",
           14: "calibration file missing or implausible", 15: "sensitive range (<20 mV) needs --allow-sensitive", 16: "range change too fast (wait 100 ms)",
           17: "relay limit: 40 relay-bit changes in any 10 minutes reached, wait", 18: "bad parameter", 19: "FPGA not configured (register 0x13 != 0x81xx)",
           20: "already initialised by the cold start: use --force to repeat it", 21: "DACs not enabled yet (register 0 bit 15)"}
COUPLE = {"dc": 0, "ac": 1, "gnd": 2}


def op(d, *payload):
    d._send(0x7C, bytes(payload), debug=True)
    return bytes(d._recv(0x7C, debug=True, timeout=5000))


def result(r):
    return "done" if r[0] == 0 else f"REFUSED: {REASONS.get(r[0], 'reason ' + str(r[0]))}"


VDIV_INPUT = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0)
PROBE_X = (1, 10, 100)


def vdiv_text(v):
    return f"{v * 1000:g} mV" if v < 1 else f"{v:g} V"


def probes(d):
    """probe factors of CH1 / CH2 as set on the scope (STATUS 0x71), None when the service does not tell"""
    try:
        d._send(0x71, b"", debug=True)
        r = bytes(d._recv(0x71, debug=True, timeout=5000))
        return [PROBE_X[r[272 + 12 * c + 3]] for c in range(2)] if len(r) >= 301 else None
    except Exception:
        return None


def describe(d, st=None):
    """labelled lines: CH1 / CH2 with V/div (number and text), coupling, bandwidth, position, plus the relay count"""
    st = st or state(d)
    pr = probes(d)
    lines = [f"armed: {'yes' if st['armed'] else 'NO (the scope was not started with -K)'}"]
    for c in range(2):
        vb, p = st["vb"][c], (pr[c] if pr else None)
        vin = VDIV_INPUT[vb]
        shown = f"{vin * p:g} V/div as shown ({vdiv_text(vin)} at the input x probe {p}x)" if p else f"{vdiv_text(vin)}/div at the input (probe factor unknown)"
        lines.append(f"CH{c + 1}: VB {vb} = {shown}, coupling {st['couple'][c]}, bandwidth limit {'20 MHz' if st['bw_limit'][c] else 'off (full)'}, "
                     f"position {st['pos'][c]:+d} counts ({st['pos'][c] / 25:+.2f} div)")
    lines.append(f"relay-bit changes in the last 10 minutes: {st['relay_changes']} of 40 (left: {max(0, 40 - st['relay_changes'])})")
    return "\n".join(lines)


def state(d):
    r = op(d, 10)
    return {"armed": r[0], "vb": [r[1], r[2]], "couple": [["DC", "AC", "GND"][r[3]], ["DC", "AC", "GND"][r[4]]], "bw_limit": [r[5], r[6]],
            "pos": [struct.unpack("<h", r[7:9])[0], struct.unpack("<h", r[9:11])[0]], "relay_changes": r[11] | r[12] << 8, "log_entries": r[13] | r[14] << 8}


def channel(args, i, zero_based):
    """channel argument -> firmware index 0 / 1; the user's numbers are 1 and 2"""
    try:
        n = int(args[i])
    except (IndexError, ValueError):
        raise SystemExit(f"channel missing or not a number (use 1 or 2 = CH1 / CH2): {args[i:i + 1]}")
    if zero_based:
        if n not in (0, 1):
            raise SystemExit("with --zero-based the channel is 0 (CH1) or 1 (CH2)")
        return n
    if n == 0:
        raise SystemExit("channel 0 does not exist: the channels are called 1 and 2 (CH1, CH2). The old numbering needs --zero-based (then 0 = CH1, 1 = CH2)")
    if n not in (1, 2):
        raise SystemExit("channel must be 1 or 2 (CH1, CH2)")
    return n - 1


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    ack = "--i-understand" in argv
    allow = "--allow-sensitive" in argv
    zb = "--zero-based" in argv
    args = [a for a in argv if not a.startswith("--")]
    cmd, args = args[0], args[1:]
    needs_ack = cmd in ("enable", "vb", "couple", "bw", "pos", "cold")
    if needs_ack:
        print(WARN)
        if not ack:
            print("Nothing done. Repeat with --i-understand.")
            return 2
    if cmd in ("vb", "couple", "bw", "pos"):
        c = channel(args, 0, zb)                           # checked before the scope is touched
    d = hantek.HantekDSO()
    d._flush()
    if cmd == "enable":
        oc.shell(d, "touch /own/ui/analog.enable")
        print("gate file created (red card on the scope); ranges, coupling and bandwidth need a scope started with -K")
    elif cmd == "disable":
        oc.shell(d, "rm -f /own/ui/analog.enable /own/ui/raw.enable")
        print("gates closed")
    elif cmd in ("vb", "couple", "bw", "pos"):
        if cmd == "vb":
            r = op(d, 5, c, int(args[1]), 1 if allow else 0)
        elif cmd == "couple":
            r = op(d, 6, c, COUPLE[args[1].lower()])
        elif cmd == "bw":
            r = op(d, 7, c, 1 if args[1].lower() == "on" else 0)
        else:
            r = op(d, 8, c, *struct.pack("<h", int(args[1])))
        print(f"CH{c + 1} {cmd}: {result(r)}")
        print(describe(d))
        return r[0]
    elif cmd == "cold":
        cp = COUPLE[args[2].lower()] if len(args) > 2 else 0
        r = op(d, 11, int(args[0]), int(args[1]), cp, cp, 1 if "--force" in argv else 0)
        print(result(r))
        print(describe(d))
        return r[0]
    elif cmd == "state":
        print(describe(d))
    elif cmd == "log":
        r = op(d, 9)
        for i in range(len(r) // 3):
            print(f"W 0x{r[3 * i]:02x} 0x{r[3 * i + 1] | r[3 * i + 2] << 8:04x}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

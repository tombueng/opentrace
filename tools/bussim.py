"""Console of the ESP32 bus simulator (esp32/bus_sim): set_mode(name, **opts).

    import bussim
    bussim.set_mode("can500")
    bussim.set_mode("uart", noise=2, smooth=1)
    bussim.set_mode("i2c", live=2000)      # counters advance every 2 s (tiny glitch at every swap)

Built on dacgen (same port and wiring). Does not touch the oscilloscope.
"""
import re
import time

import serial

import dacgen

MODES = ("uart", "uart9600", "rs485", "can125", "can500", "dmx", "i2c", "spi", "spi250k", "onewire",
         "ws2812", "ws2812_slow", "pwm", "burst", "ringing", "glitch")
ALIAS = {"can": "can125"}
OPTS = ("noise", "smooth", "live")        # stored in flash, each change restarts the chip


def _open(timeout=0.3):
    """Open the console without toggling DTR/RTS (no auto-reset of the chip)."""
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = dacgen.PORT, 115200, timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser


def _boot_wait(cmd, token, timeout=10.0):
    """Send cmd (re-sent every 2.5 s until confirmed: opening the port may reset the chip and swallow the command),
    wait for the restart banner containing token, return the status line."""
    ser = _open()
    try:
        end, text, last_send = time.time() + timeout, "", 0
        while time.time() < end:
            if time.time() - last_send > 2.5:
                ser.write((cmd + "\n").encode()); last_send = time.time()
            text += ser.read(300).decode(errors="replace")
            for l in text.splitlines():
                if l.startswith("mode=") and token in l + " " and l[-1:].isdigit():
                    time.sleep(0.3)
                    return l.strip()
        raise RuntimeError(f"no confirmation of {cmd!r}: {text.strip()[-200:]!r}")
    finally:
        ser.close()


def status(timeout=6.0):
    """Current state as dict (mode, rate, samples, period_ms, noise, smooth, live, clk, ...)."""
    ser = _open()
    try:
        end, text = time.time() + timeout, ""
        while time.time() < end:
            ser.write(b"?\n")
            text += ser.read(300).decode(errors="replace")
            lines = [l for l in text.splitlines() if l.startswith("mode=") and l.endswith(tuple("0123456789"))]
            if lines:
                return dict(kv.split("=", 1) for kv in lines[-1].split() if "=" in kv)
        raise RuntimeError("no status line")
    finally:
        ser.close()


def set_mode(name, tries=3, **opts):
    """Select a bus mode (and optionally noise=, smooth=, live=). Returns the status line of the new state."""
    name = ALIAS.get(name, name)
    if name not in MODES:
        raise ValueError(f"unknown mode {name!r}, known: {MODES}")
    for k in opts:
        if k not in OPTS:
            raise ValueError(f"unknown option {k!r}, known: {OPTS}")
    last = None
    for _ in range(tries):
        try:
            cur = status()
            for k, v in opts.items():
                if str(cur.get(k)) != str(int(v)):
                    cur = dict(kv.split("=", 1) for kv in _boot_wait(f"{k} {int(v)}", f"{k}={int(v)} ").split())
            if cur.get("mode") != name:
                return _boot_wait(name, f"mode={name} ")
            return " ".join(f"{k}={v}" for k, v in cur.items())
        except (RuntimeError, IndexError) as e:
            last = e
    raise RuntimeError(f"bus simulator does not respond: {last}")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print(status())
    else:
        o = {a.split("=")[0]: int(a.split("=")[1]) for a in sys.argv[2:]}
        print(set_mode(sys.argv[1], **o))

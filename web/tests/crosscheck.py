"""Compares the browser decoders with the Python library on the records of the simulator sources.
   python3 web/tests/crosscheck.py          (needs node and numpy; run from publish/)
   Prints one line per source and exits 1 if a result differs. LIN, Modbus and CAN FD exist only in the browser and in target/otd/busdec.c."""
import json
import os
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from tools.analysis.buses import detect_buses, flat  # noqa: E402

hx = lambda b: bytes(b).hex()


def py_summary(res):
    p = res.protocol
    if p == "UART":
        return {"text": res.text, "baud": round(res.params["baud"])}
    if p == "CAN":
        return {"frames": [[f.ident, int(f.extended), int(f.rtr), f.dlc, hx(f.data)] for f in res.frames if f.ok]}
    if p == "I2C":
        return {"txns": [[t.addr, "R" if t.rw else "W", hx(d for d, _ in t.data)] for t in res.frames if t.addr is not None]}
    if p == "SPI":
        return {"bursts": [hx(b.data) for b in res.frames], "mode": res.params["mode"]}
    if p == "DMX512":
        return {"start": res.params.get("start_code"), "slots": res.params.get("slots", [])}
    if p == "WS2812":
        return {"pixels": [list(px) for px in res.params["pixels"]]}
    if p == "1-Wire":
        return {"bytes": list(res.params["bytes"])}
    return None


def main():
    raw = subprocess.run(["node", os.path.join(HERE, "dump_bus.mjs")], check=True, capture_output=True).stdout
    data = json.loads(raw)
    bad = 0
    for name, d in data.items():
        a = np.array(d["ch1"], dtype=np.int8)
        b = np.array(d["ch2"], dtype=np.int8)
        det = detect_buses(a, b, d["period_ns"])
        py = [(r.protocol, py_summary(r)) for r in flat(det) if r.confidence >= 0.5 and py_summary(r)]
        js = [(x["protocol"], {k: v for k, v in x.items() if k not in ("protocol", "source", "confidence")}) for x in d["js"] if x["confidence"] >= 0.5]
        seen = set()
        notes = []
        browser_only = {"LIN", "Modbus", "CAN FD"} & set(d["strong"])      # these buses are unknown to the Python library, which reads them as UART
        for proto, summ in py:
            if proto in seen or (browser_only and proto == "UART"):
                continue
            seen.add(proto)
            match = [s for p, s in js if p == proto]
            ok = bool(match) and any(json.dumps(s, sort_keys=True) == json.dumps(summ, sort_keys=True) for s in match)
            if not ok:
                bad += 1
            notes.append(f"{proto}:{'same' if ok else 'DIFFERS'}")
            if not ok:
                print("   python:", json.dumps(summ)[:300])
                print("   js    :", json.dumps(match)[:300])
        print(f"{name:10s} {' '.join(notes) or '(no specific bus)'}")
    print("all browser results equal the Python library" if not bad else f"{bad} difference(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

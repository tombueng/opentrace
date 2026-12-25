"""Hero screenshots from the host simulation: python3 tools/hero_shots.py [scene ...]   (writes docs/hero/*.png; no scene = all)
Needs target/otd/otd_host (make -C target/otd host). Same clock on both channels in every scene (CH2 = "same", or the clock / data pair of the bus).
Working files of every scene go to tools/work/hero/<scene>/ (settings.cfg, socket)."""
import os as _os
_os.environ.setdefault("OTD_AUTH_DISABLE", "1")      # host build only: the shell / file / quit commands of the link need no pairing token here (docs/host_api.md section 11)
import subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tests")); sys.path.insert(0, str(HERE))
import numpy as np
from PIL import Image
from test_otd_host import Client
from hantek import KEY_INDEX as K

ROOT = HERE.parent
BIN = ROOT / "target/otd/otd_host"
OUT = ROOT / "docs/hero"
OUT.mkdir(exist_ok=True)


def grab(c):
    fb = c.screenshot().astype(np.uint32)
    return np.stack([((fb >> 11) & 31) << 3, ((fb >> 5) & 63) << 2, (fb & 31) << 3], -1).astype(np.uint8)


def shot(c, name):
    """the picture of a frame that is complete: grabbed again (a few times at most) until two grabs in a row are equal; the view redraws while the records come in"""
    img = grab(c)
    for _ in range(8):
        time.sleep(0.08)
        nxt = grab(c)
        same = np.array_equal(nxt, img)
        img = nxt
        if same:
            break
    Image.fromarray(img).save(OUT / f"{name}.png")


def ready(d, cond, timeout=150):
    """wait until the bus view is active and the conditions hold (busview.state of the scene: ready:nodes>=6,nframes>=150)"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.25)
        try:
            st = dict(x.split("=", 1) for x in (d / "busview.state").read_text().split() if "=" in x)
        except (FileNotFoundError, ValueError):
            continue
        if st.get("state") != "active":
            continue
        ok = True
        for c in cond.split(","):
            k, v = c.split(">=")
            ok = ok and st.get(k, "0").isdigit() and int(st[k]) >= int(v)
        if ok:
            time.sleep(0.4)
            if (d / "busview.state").read_text().split()[0] == "state=active":
                return
    print("not ready:", cond, file=sys.stderr)


def scene(name, args, actions, files=None):
    d = HERE / f"work/hero/{name}"
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*"):
        f.unlink()
    for n, t in (files or {}).items():
        (d / n).write_text(t)
    p = subprocess.Popen([str(BIN), "-a", str(ROOT / "ui_build"), "-l", "otd.sock", *args], cwd=d, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    c = Client(d / "otd.sock")
    cond = "ev>=0"
    try:
        for a in actions:
            if isinstance(a, (int, float)):
                time.sleep(a)
            elif a == "auto1":
                c.request(0x43, 0x6e, bytes([24, 1]))
            elif a.startswith("ready:"):
                ready(d, a[6:])
                cond = a[6:]
            elif a.startswith("shot:"):
                shot(c, a[5:])
                for _ in range(4):                                       # the view left while the picture was taken ("signal changed"): wait for it again and take it again
                    if (d / "busview.state").read_text().split()[0] == "state=active":
                        break
                    ready(d, cond)
                    shot(c, a[5:])
            else:
                c.ui_key(K[a]); time.sleep(0.3)
    finally:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        p.wait(5)


S = "sound=0\nhint=0\ntourbadge=0\nintgtoast=0\n"
BUS = lambda tb, a, b="same": ["-t", str(tb), "-1", a, "-2", b]
SCENES = {
    "annotated_auto": (["-t", "14", "-1", "sine:10000:60", "-2", "square:10000:80"], ["auto1", 8, "shot:annotated_auto"], S + "annot=2\n"),
    # bus view, one picture per bus type: the bus is recognised and shown decoded (bvy: 0 timeline, 1 table, 2 the view of the bus)
    "bus_uart": (BUS(19, "uarttext"), ["ready:ev>=3,nrec>=40", "shot:bus_uart"], S + "bvy=2\n"),
    "bus_rs485": (BUS(18, "modbus"), ["ready:ev>=3,nrec>=40", "shot:bus_rs485"], S + "bvy=1\n"),
    "bus_can": (BUS(14, "cannodes"), ["ready:nodes>=7,nframes>=250", "shot:bus_can"], S + "bvy=2\n"),
    "bus_canfd": (BUS(12, "canfdnodes"), ["ready:nodes>=6,nframes>=150", "shot:bus_canfd"], S + "bvy=2\n"),
    "bus_lin": (BUS(17, "lin"), ["ready:ev>=3,nrec>=40", "shot:bus_lin"], S + "bvy=1\n"),
    "bus_i2c": (BUS(14, "i2c", "i2cclk"), ["ready:ev>=3,nrec>=40", "shot:bus_i2c"], S + "bvy=1\n"),
    "bus_spi": (BUS(13, "spiclk", "spi"), ["ready:ev>=3,nrec>=40", "shot:bus_spi"], S + "bvy=1\n"),
    "bus_1wire": (BUS(16, "onewire"), ["ready:ev>=3,nrec>=40", "shot:bus_1wire"], S + "bvy=1\n"),
    "bus_dmx": (BUS(15, "dmx"), ["ready:dmxn>=512,nrec>=40", "shot:bus_dmx"], S + "bvy=2\nbvn=1\n"),
    "bus_ws2812_strip": (BUS(13, "ws2812:20"), ["ready:wsn>=20,nrec>=40", "shot:bus_ws2812_strip"], S + "bvy=2\n"),
    "bus_ws2812_matrix": (BUS(13, "ws2812:32:30:30:8"), ["ready:wsn>=32,nrec>=40", "shot:bus_ws2812_matrix"], S + "bvy=2\nbvz=%d\n" % (4 | 1 << 3 | 2 << 6)),
}
# the older shots of the manual: the same pictures with the default layout (timeline)
SCENES["can_decoded"] = (["-t", "13", "-1", "can", "-2", "can"], [9, "shot:can_decoded"], S)
SCENES["i2c_decoded"] = (["-t", "14", "-1", "i2c", "-2", "i2cclk"], [9, "shot:i2c_decoded"], S)
SCENES["uart_decoded"] = (["-t", "16", "-1", "uart", "-2", "uart"], [9, "shot:uart_decoded"], S)

if __name__ == "__main__":
    for name in (sys.argv[1:] or list(SCENES)):
        args, actions, cfg = SCENES[name]
        scene(name, args, actions, {"settings.cfg": cfg})

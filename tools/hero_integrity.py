"""Screenshots of the signal integrity popup, card and tour from the host simulation: python3 tools/hero_integrity.py [scene ...]  (writes docs/hero/integrity_*.png, tour_*.png)
Needs target/otd/otd_host (make -C target/otd host). Both channels carry the same clock (records from tools/tests/integrity_synth.py, source file:<raw>:<period_ns>).
Working files of every scene: tools/work/hero/<scene>/."""
import os as _os
_os.environ.setdefault("OTD_AUTH_DISABLE", "1")      # host build only: the shell / file / quit commands of the link need no pairing token here (docs/host_api.md section 11)
import subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tests")); sys.path.insert(0, str(HERE))
import numpy as np
import integrity_synth as S
from hero_shots import shot, grab, OUT, ROOT, BIN
from PIL import Image
from test_otd_host import Client
from hantek import KEY_INDEX as K

CFG = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=2\n"
FD = ["ring", "over", "slow", "noise", "jitter", "clip", "droop", "glitch", "xtalk", "hum", "duty"]


import os, struct


def tour_shot(name, rec1, rec2, kind, stage, speed=1, tb=12, period=100, what="lens", goto=None):
    """F1, then the picture when the tour lens of `kind` (0 edge, 1 overshoot, 2 ring) is in `stage` (or the popup of the tour: what = "popup")"""
    cfg = CFG.replace("tourtext=2", "tourtext=2") + f"tourspd={speed}\nannot=2\n"
    d = HERE / f"work/hero/{name}"
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*"):
        f.unlink()
    rec1.tofile(d / "r1.raw"); (rec2 if rec2 is not None else rec1).tofile(d / "r2.raw")
    (d / "settings.cfg").write_text(cfg)
    env = dict(os.environ, OTD_INSIGHT="1", OTD_CALM_SCALE="6")
    p = subprocess.Popen([str(BIN), "-a", str(ROOT / "ui_build"), "-l", "otd.sock", "-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", f"file:r2.raw:{period}"],
                         cwd=d, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    c = Client(d / "otd.sock")
    try:
        time.sleep(7)
        c.ui_key(K["FN-1"])
        t0 = time.time()
        while time.time() - t0 < 60:
            if goto is not None:                                              # V0 turn: step on until the step of this kind is shown
                tk = c.request(0x43, 0x6e, b"\x07")[21]
                if tk not in goto:
                    c.ui_key(K["FN-MRIGHT"]); time.sleep(0.8)
                    continue
            r = c.request(0x43, 0x6e, bytes([40, 7]))
            pop, total, avail, font, lines, lens_on, lens_stage, lens_kind, step, nsteps, active, in_tour = struct.unpack("<BHHHHBBBBBBB", r[1:18])
            if what == "lens" and lens_on and lens_kind == kind and lens_stage == stage:
                time.sleep((0.25 if speed == 2 else 0.9) if stage == 3 else 0.35)                    # inside the stage; one grab (the picture moves, no wait for two equal ones)
                Image.fromarray(grab(c)).save(OUT / f"{name}.png")
                break
            if what == "popup" and pop and in_tour:
                time.sleep(0.5)
                shot(c, name)
                break
            time.sleep(0.05)
    finally:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        p.wait(5)


def run(name, rec1, rec2, actions, tb=12, period=100, cfg=CFG):
    d = HERE / f"work/hero/{name}"
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*"):
        f.unlink()
    rec1.tofile(d / "r1.raw"); (rec2 if rec2 is not None else rec1).tofile(d / "r2.raw")
    (d / "settings.cfg").write_text(cfg)
    p = subprocess.Popen([str(BIN), "-a", str(ROOT / "ui_build"), "-l", "otd.sock", "-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", f"file:r2.raw:{period}"],
                         cwd=d, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    c = Client(d / "otd.sock")
    try:
        for a in actions:
            if isinstance(a, (int, float)):
                time.sleep(a)
            elif a.startswith("shot:"):
                shot(c, a[5:])
            elif a.startswith("open:"):
                ch, ty = a[5:].split(":")
                c.request(0x43, 0x6e, bytes([40, 6, int(ch), FD.index(ty)]))
            elif a == "close":
                c.request(0x43, 0x6e, bytes([40, 3]))
            else:
                c.ui_key(K[a]); time.sleep(0.3)
    finally:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        p.wait(5)


CLEAN = lambda: S.square(127, 2.0, hi=60, lo=0)
SCENES = {
    "integrity_ringing": lambda: run("integrity_ringing", S.square(254, 1.0, ring=(0.15, 1 / 6.0), hi=60), CLEAN(), [7, "open:0:ring", 0.6, "shot:integrity_ringing"]),
    "integrity_overshoot": lambda: run("integrity_overshoot", S.square(254, 1.0, ring=(0.45, 1 / 8.0), hi=60), CLEAN(), [7, "open:0:over", 0.6, "shot:integrity_overshoot"]),
    "integrity_slow_edge": lambda: run("integrity_slow_edge", S.square(127, 14.0, shape="rc", hi=60), CLEAN(), [7, "open:0:slow", 0.6, "shot:integrity_slow_edge"]),
    "integrity_noise": lambda: run("integrity_noise", S.square(127, 2.0, hi=60, noise=2.2), CLEAN(), [7, "open:0:noise", 0.6, "shot:integrity_noise"]),
    "integrity_jitter": lambda: run("integrity_jitter", S.square(127, 6.0, hi=60, jitter=2.2, seed=4), CLEAN(), [7, "open:0:jitter", 0.6, "shot:integrity_jitter"]),
    "integrity_clipping": lambda: run("integrity_clipping", S.square(127, 2.0, lo=-60, hi=170), CLEAN(), [7, "open:0:clip", 0.6, "shot:integrity_clipping"]),
    "integrity_card": lambda: run("integrity_card", S.square(254, 1.0, ring=(0.2, 1 / 6.0), hi=60), CLEAN(), [7, "MENU-MEASURE", "MENU-MEASURE", "MENU-MEASURE", 0.8, "shot:integrity_card"]),
}
RING = lambda z, f: S.square(254, 1.0, ring=(z, f), hi=60)
SCENES.update({
    "tour_rise_averaging": lambda: tour_shot("tour_rise_averaging", S.square(127, 14.0, shape="rc", hi=60), CLEAN(), 0, 0),
    "tour_rise_average": lambda: tour_shot("tour_rise_average", S.square(127, 14.0, shape="rc", hi=60), CLEAN(), 0, 3),
    "tour_overshoot": lambda: tour_shot("tour_overshoot", RING(0.3, 1 / 8.0), CLEAN(), 1, 3, speed=2, goto=(7, 101)),
    "tour_ringing": lambda: tour_shot("tour_ringing", RING(0.15, 1 / 8.0), CLEAN(), 2, 3, speed=2, goto=(100,)),
    "tour_popup": lambda: tour_shot("tour_popup", RING(0.15, 1 / 8.0), CLEAN(), 0, 0, what="popup"),
})
if __name__ == "__main__":
    for n in (sys.argv[1:] or list(SCENES)):
        SCENES[n]()

"""Host harness of the recognition (target/otd/detect_host.c): build it and run one record through detect.c."""
import json
import subprocess
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OTD_DIR = ROOT / "target" / "otd"
HARNESS = OTD_DIR / "detect_host"


def build_harness():
    """gcc build of the host harness (same flags as the otd host build)."""
    srcs = [OTD_DIR / "detect_host.c", OTD_DIR / "detect.c"]
    if HARNESS.exists() and HARNESS.stat().st_mtime >= max(s.stat().st_mtime for s in srcs + [OTD_DIR / "detect.h"]):
        return HARNESS
    subprocess.run(["gcc", "-DHOST", "-O2", "-g", "-Wall", "-Wextra", "-fno-strict-aliasing", "-I", str(OTD_DIR), "-o", str(HARNESS)]
                   + [str(s) for s in srcs], check=True)
    return HARNESS


def export_raw(ch1, ch2, directory, name):
    """Write one record as two raw int8 files (4064 bytes each) for the harness; returns the two paths."""
    directory = Path(directory)
    p1, p2 = directory / f"{name}_1.raw", directory / f"{name}_2.raw"
    np.asarray(ch1, dtype=np.int8).tofile(p1)
    np.asarray(ch2, dtype=np.int8).tofile(p2)
    return p1, p2


def run_c(ch1, ch2, period_ns, workdir, name="rec", repeat=1):
    """Analyse one record with detect.c; returns the parsed JSON (cards sorted by rank)."""
    p1, p2 = export_raw(ch1, ch2, workdir, name)
    out = subprocess.run([str(build_harness()), str(int(period_ns)), str(p1), str(p2), str(repeat)], capture_output=True, text=True,
                         check=True)
    return json.loads(out.stdout)

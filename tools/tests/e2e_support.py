"""Shared pieces of the end-to-end display tests (tools/tests/test_e2e_*.py): an otd_host with a signal fed in, a picture of its screen, the judge."""
import time
from pathlib import Path

import numpy as np
import pytest

from e2e.displayjudge import Screen
from test_otd_ui import spawn, wait_for  # noqa: F401  (fixtures)
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)

OUT = Path(__file__).resolve().parent.parent / "work" / "e2e" / "shots"


class Rig:
    """one otd_host instance with a client; shot() is the picture the screen shows now, judged"""

    def __init__(self, c, d):
        self.c, self.d = c, d
        OUT.mkdir(parents=True, exist_ok=True)

    def src(self, ch, spec):
        assert self.c.set_src(ch, spec) == 0, spec

    def shot(self, name=None, assume_frame=False):
        s = Screen(self.c.screenshot(), assume_frame=assume_frame)
        if name:
            s.save(OUT / f"{name}.png")
        return s

    def settle(self, seconds=4.5, n=30):
        """wait until the statistics window is full and the calm display has taken the values over"""
        wait_for(lambda: self.c.status()["stat"][0]["n"] >= min(n, 30), timeout=12)
        time.sleep(seconds)


@pytest.fixture
def rig(spawn):
    def make(args=("-t", "14"), files=None):
        c, d = spawn(files=files, args=args)
        return Rig(c, d)
    return make

"""Shadow artefacts: after the AUTO separation nothing dimmed may remain at the old place."""
import time

import numpy as np

from test_otd_host import binary, pytestmark  # noqa: F401
from test_otd_auto import CH1, CH2, auto, dump, enable, key, kspawn, live, pixels_of, spawn, wait_for  # noqa: F401


def test_no_dim_remnant_at_the_old_place_after_the_separation(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("square:10000:80", "square:10000:80"))
    assert live(c)
    enable(c, 1)
    time.sleep(1.0)
    fb0 = c.screenshot()
    key(c, "CT-AUTOSET")
    assert wait_for(lambda: (dd := dump(c)) and dd["sep"] and dd["xf"][0][0] and dd["xf"][1][0] and dd, timeout=5)
    time.sleep(3)
    ys = np.where(np.asarray(fb0)[:, 14:654] != 0)[0]
    worst = 0
    t0 = time.time()
    while time.time() - t0 < 6:
        fb = c.screenshot()
        d1 = pixels_of(fb, CH1, (110, 55, 64, 90)).sum() + pixels_of(fb, CH2, (110, 55, 64, 90)).sum()
        worst = max(worst, int(d1))
        time.sleep(0.3)
    print("worst dim", worst)
    from PIL import Image
    a=np.asarray(c.screenshot()).astype(np.uint32)
    rgb=np.stack([((a>>11)&31)*255//31,((a>>5)&63)*255//63,(a&31)*255//31],-1).astype(np.uint8)
    Image.fromarray(rgb).save('tools/work/shadow_sim.png')
    assert worst < 50

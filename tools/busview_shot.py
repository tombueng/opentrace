"""Screenshot of a running otd_host (socket path given) as PNG: python3 tools/busview_shot.py <socket> <out.png> [ui_key names ...]"""
import os as _os
_os.environ.setdefault("OTD_AUTH_DISABLE", "1")      # host build only: the shell / file / quit commands of the link need no pairing token here (docs/host_api.md section 11)
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent / "tests")); sys.path.insert(0, str(Path(__file__).parent))
import numpy as np
from PIL import Image
from test_otd_host import Client
from hantek import KEY_INDEX as K
c = Client(sys.argv[1])
for k in sys.argv[3:]:
    if k.startswith("wait"):
        time.sleep(float(k[4:]))
    else:
        c.ui_key(K[k])
        time.sleep(0.3)
fb = c.screenshot().astype(np.uint32)
rgb = np.stack([((fb >> 11) & 31) << 3, ((fb >> 5) & 63) << 2, (fb & 31) << 3], -1).astype(np.uint8)
Image.fromarray(rgb).save(sys.argv[2])

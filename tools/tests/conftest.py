"""Make tools/ importable (also under `python3 -I`, which drops the current directory from sys.path)."""
import os
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
ROOT = TOOLS.parent
for p in (TOOLS, ROOT / "docs" / "ui" / "mockups"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


# Host otd serves the shell command (0x11) only with a pairing token; the test hook disables the check. test_otd_pair.py removes it from its own instances.
os.environ.setdefault("OTD_AUTH_DISABLE", "1")
# No test may touch real hardware, even with a scope on the USB port (inherited by subprocesses).
os.environ["OPENTRACE_NO_DEVICE"] = "1"

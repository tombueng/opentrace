#!/usr/bin/env python3
"""Load a small program into the scope's RAM over USB, run it, delete it.

    python3 tools/run_on_scope.py target/fpgaprobe

Transferred with printf through the shell (the only proven mechanism, but
slow: about 150 bytes/s). Nothing is written to flash.
"""
import hashlib
import sys
from pathlib import Path

from hantek import HantekDSO

REMOTE = "/tmp/p"
CHUNK = 16  # bytes per command; the command line may be at most ~100 characters


def run(dso, line):
    return dso.shell(f"sh -c '{line}'")


def upload(dso, data, remote=REMOTE):
    run(dso, f"rm -f {remote}")
    for pos in range(0, len(data), CHUNK):
        octal = "".join(f"\\{b:03o}" for b in data[pos:pos + CHUNK])
        run(dso, f'printf "{octal}">>{remote}')
    reply = run(dso, f"md5sum {remote}").split()
    if not reply or reply[0] != hashlib.md5(data).hexdigest():
        raise IOError("transfer corrupted (md5 mismatch), nothing executed")


def main():
    data = Path(sys.argv[1]).read_bytes()
    dso = HantekDSO()
    print(f"transferring {len(data)} bytes ...", file=sys.stderr)
    try:
        upload(dso, data)
        run(dso, f"chmod +x {REMOTE}")
        print(run(dso, f"{REMOTE} 2>&1; echo exit=$?"), end="")
    finally:
        run(dso, f"rm -f {REMOTE}")


if __name__ == "__main__":
    main()

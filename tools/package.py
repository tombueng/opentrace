#!/usr/bin/env python3
"""Build the release archives from the built binaries and UI assets.

    make -C target/otd arm; make -C target otdog ownd; python3 tools/ui_assets.py
    python3 tools/package.py [version] [--out dist]

Writes <out>/opentrace-<version>.tar.gz (Linux, macOS) and <out>/opentrace-<version>.zip (Windows) with the same
content: the repository layout, so install.sh / install.ps1 / tools/install.py work unchanged from inside the archive,
without an ARM compiler. A MANIFEST.md5 lists every file."""
import argparse
import hashlib
import io
import re
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BINARIES = ["target/otd/otd", "target/otdog", "target/ownd", "target/boot/boot.sh", "target/boot/run.sh",
            "ui_build/bg.raw", "ui_build/font.bin"]
FILES = ["README.md", "VERSION", "install.sh", "install.ps1", "tools/install.py", "tools/hantek.py", "tools/ownctl.py",
         "tools/ownd_client.py", "tools/takeover.py", "tools/run_on_scope.py", "tools/tbtrig.py", "tools/make_bg.py",
         "tools/otd_check.py", "tools/requirements.txt", "tools/70-hantek-dso.rules", "tools/data/timebase_table.json"]
OPTIONAL = ["LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "licenses/OFL-1.1.txt"]
EXEC = {"install.sh", "target/otd/otd", "target/otdog", "target/ownd", "target/boot/boot.sh", "target/boot/run.sh"}


def collect():
    """[(archive path, bytes)] for everything that goes into the release."""
    missing = [p for p in BINARIES + FILES if not (ROOT / p).is_file()]
    if missing:
        sys.exit("missing: " + ", ".join(missing) + "\n(build first: make -C target/otd arm; make -C target otdog ownd; "
                 "python3 tools/ui_assets.py)")
    names = BINARIES + FILES + [p for p in OPTIONAL if (ROOT / p).is_file()]
    names += sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "profiles").glob("*.json"))     # device profiles: the installer and the firmware compare the scope with them
    for d in ("opentrace", "analysis"):                       # host API and analysis library (pure Python)
        names += sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tools" / d).glob("*.py"))
    names += sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "web").rglob("*")
                    if p.is_file() and "tests" not in p.relative_to(ROOT / "web").parts and "node_modules" not in p.parts)
    docs = {p for p in (ROOT / "docs").glob("*.md")}
    for md in [ROOT / "README.md", ROOT / "docs" / "INSTALL.md"]:        # everything under docs/ that the entry pages link to
        if md.is_file():
            for m in re.finditer(r"docs/[A-Za-z0-9_./-]+\.(?:png|svg|gif|jpg|md)", md.read_text(encoding="utf-8")):
                if (ROOT / m.group(0)).is_file():
                    docs.add(ROOT / m.group(0))
    names += sorted(p.relative_to(ROOT).as_posix() for p in docs)
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append((n, (ROOT / n).read_bytes()))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("version", nargs="?", help="default: contents of VERSION")
    ap.add_argument("--out", default="dist", help="output directory (default: dist)")
    args = ap.parse_args(argv)
    version = args.version or (ROOT / "VERSION").read_text().strip()
    name = f"opentrace-{version}"
    files = collect()
    manifest = "".join(f"{hashlib.md5(d).hexdigest()}  ./{n}\n" for n, d in files).encode()
    files.append(("MANIFEST.md5", manifest))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tgz, zp = out / f"{name}.tar.gz", out / f"{name}.zip"
    with tarfile.open(tgz, "w:gz") as tf:
        for n, d in files:
            ti = tarfile.TarInfo(f"{name}/{n}")
            ti.size, ti.mtime, ti.mode = len(d), 0, 0o755 if n in EXEC else 0o644
            tf.addfile(ti, io.BytesIO(d))
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, d in files:
            zi = zipfile.ZipInfo(f"{name}/{n}", (1980, 1, 1, 0, 0, 0))
            zi.external_attr = (0o755 if n in EXEC else 0o644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, d)
    print(tgz)
    print(zp)
    print(f"{len(files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())

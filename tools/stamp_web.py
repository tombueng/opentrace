#!/usr/bin/env python3
"""Cache busting for the web app without a build step: stamps a folder that is served (the preview, the Pages artifact).

    python3 tools/stamp_web.py <dir>            # <dir> holds index.html, css/, js/ (a copy of web/)

The version is "<VERSION file>.<12 hex digits of a hash over all files>", so every change of any file changes it.
  * css links and favicon get "?v=<version>"
  * the entry module gets "?v=<version>"
  * an import map (before the first module script) maps every module URL under js/ to "<url>?v=<version>", so that the
    browser fetches the modules again whenever the version changes, however deep they import each other
  * <meta name="app-version"> and the element with id "ver" (if present) show the version
The source tree (web/) stays unstamped; run this on the copy that is served. The script is idempotent."""
import hashlib, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def digest(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file() and p.name != "index.html" and "tests" not in p.parts:
            h.update(str(p.relative_to(d)).encode()); h.update(p.read_bytes())
    idx = d / "index.html"
    s = re.sub(r"\?v=[^\"']*", "", idx.read_text())
    s = re.sub(r"<!-- stamp:begin -->.*?<!-- stamp:end -->\n?", "", s, flags=re.S)
    h.update(s.encode())
    return h.hexdigest()[:12]


def stamp(d: Path) -> str:
    base = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else "0"
    ver = f"{base}.{digest(d)}"
    idx = d / "index.html"
    s = idx.read_text()
    s = re.sub(r"<!-- stamp:begin -->.*?<!-- stamp:end -->\n?", "", s, flags=re.S)
    s = re.sub(r"\?v=[^\"']*", "", s)
    s = re.sub(r'(<link rel="(?:icon|stylesheet)" href="[^"?]+)"', rf'\1?v={ver}"', s)
    s = re.sub(r'(<script type="module" src="[^"?]+)"', rf'\1?v={ver}"', s)
    mods = sorted(p.relative_to(d).as_posix() for p in (d / "js").rglob("*.js"))
    imap = {"imports": {f"./{m}": f"./{m}?v={ver}" for m in mods}}
    block = ('<!-- stamp:begin -->\n<meta name="app-version" content="%s">\n<script type="importmap">%s</script>\n<!-- stamp:end -->\n'
             % (ver, json.dumps(imap, indent=0, separators=(",", ":"))))
    i = s.index('<script type="module"')
    s = s[:i] + block + s[i:]
    s = re.sub(r'(<[^>]*id="ver"[^>]*>)[^<]*', rf"\g<1>{ver}", s, count=1)
    idx.write_text(s)
    return ver


if __name__ == "__main__":
    print("stamped", stamp(Path(sys.argv[1]).resolve()))

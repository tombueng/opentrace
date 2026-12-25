#!/usr/bin/env python3
"""Checks the relative links of EVERY Markdown file in the tree (docs/, web/, target/, esp32/, tools/, README.md).

    python3 tools/check_all_links.py

Every [text](target), ![alt](target) and <img src> / <a href> that is not an http(s)/mailto link must point to an existing
file or directory (a #fragment is cut off; code blocks and inline code are skipped). Exit status 1 when a target is missing.
No network, no USB."""
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".pytest_tmp", "work"}   # work: tools/work, scratch of the tests and tools
FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`\n]*`")
MD_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_LINK = re.compile(r"""<(?:img|a|source)\b[^>]*?\b(?:src|href)\s*=\s*["']([^"']+)["']""", re.I)
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)


def targets(text):
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        line = INLINE_CODE.sub("", line)
        for m in MD_LINK.finditer(line):
            yield n, m.group(1)
        for m in HTML_LINK.finditer(line):
            yield n, m.group(1)


def check_file(path):
    dead = []
    for n, tgt in targets(path.read_text(encoding="utf-8")):
        if EXTERNAL.match(tgt) or tgt.startswith("#"):
            continue
        rel = unquote(tgt.split("#", 1)[0].split("?", 1)[0])
        if not rel:
            continue
        dest = (ROOT / rel.lstrip("/")) if rel.startswith("/") else (path.parent / rel)
        if not dest.exists():
            dead.append((n, tgt))
    return dead


def main():
    files = sorted(p for p in ROOT.rglob("*.md") if not SKIP_DIRS & set(p.relative_to(ROOT).parts))
    bad = 0
    for p in files:
        for n, tgt in check_file(p):
            print(f"{p.relative_to(ROOT)}:{n}: missing: {tgt}")
            bad += 1
    print(f"{len(files)} Markdown file(s) checked, {bad} dead link(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

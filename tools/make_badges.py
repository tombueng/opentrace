#!/usr/bin/env python3
"""Writes the shields.io endpoint files of the README badges to tools/work/badges/ (or --out).

    python3 tools/make_badges.py [--out DIR] [--node-count N] [--summary FILE]

coverage-c.json, coverage-python.json   from tools/work/coverage/summary.json (tools/coverage.py)
tests.json                              passed tests of pytest (same summary) plus the node tests of web/tests/run.mjs (run here unless --node-count)
version.json                            the number in VERSION
firmware-size.json                      size of the ARM binary target/otd/otd in KiB
Each file is {"schemaVersion": 1, "label": ..., "message": ..., "color": ...}; a value that cannot be determined is left out (no file)."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def coverage_color(p):
    for limit, color in ((90, "brightgreen"), (80, "green"), (70, "yellowgreen"), (60, "yellow"), (50, "orange")):
        if p >= limit:
            return color
    return "red"


def badge(label, message, color):
    return {"schemaVersion": 1, "label": label, "message": message, "color": color}


def node_tests():
    """(passed, total) of web/tests/run.mjs, None without node"""
    try:
        r = subprocess.run(["node", str(ROOT / "web" / "tests" / "run.mjs")], capture_output=True, text=True, cwd=ROOT, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)/(\d+) passed", r.stdout)
    return (int(m.group(1)), int(m.group(2))) if m else None


def build(summary, node, size_file):
    out = {}
    for key, name, label in (("c", "coverage-c", "coverage (C)"), ("python", "coverage-python", "coverage (Python)")):
        s = (summary or {}).get(key)
        if s:
            out[name] = badge(label, f"{round(s['percent'])}%", coverage_color(s["percent"]))
    py = (summary or {}).get("pytest")
    if py or node:
        passed = (py["passed"] if py else 0) + (node[0] if node else 0)
        failed = (py["failed"] if py else 0) + ((node[1] - node[0]) if node else 0)
        out["tests"] = badge("tests", f"{passed} passed" if not failed else f"{passed} passed, {failed} failed", "brightgreen" if not failed else "red")
    version = ROOT / "VERSION"
    if version.exists():
        out["version"] = badge("version", version.read_text().strip(), "blue")
    if size_file.exists():
        out["firmware-size"] = badge("firmware", f"{size_file.stat().st_size / 1024:.0f} KiB", "blue")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "tools" / "work" / "badges"))
    ap.add_argument("--summary", default=str(ROOT / "tools" / "work" / "coverage" / "summary.json"))
    ap.add_argument("--node-count", type=int, help="number of passing node tests (default: run them)")
    ap.add_argument("--size-file", default=str(ROOT / "target" / "otd" / "otd"))
    a = ap.parse_args()
    sp = Path(a.summary)
    summary = json.loads(sp.read_text()) if sp.exists() else None
    node = (a.node_count, a.node_count) if a.node_count is not None else node_tests()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, doc in build(summary, node, Path(a.size_file)).items():
        (out / f"{name}.json").write_text(json.dumps(doc) + "\n")
        print(f"{name}.json: {doc['label']} {doc['message']} ({doc['color']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

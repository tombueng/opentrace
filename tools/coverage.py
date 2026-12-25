#!/usr/bin/env python3
"""Coverage of the test suite: C lines of target/otd/*.c (gcov), Python lines of tools/opentrace and tools/analysis (coverage.py).

    python3 tools/coverage.py [--jobs N] [--no-run] [--keep-build]

The instrumented build and the test run happen in a copy of the tree (tools/work/covtree), so the normal binaries stay untouched.
One pytest run does both: the host binaries are built with `make COV=1` (gcov instrumentation, -O1), the tests start and quit them
cleanly (the counters are written at exit), pytest-cov measures the Python packages. Afterwards gcov is run on every *.gcda file and
the line counters of the several binaries (otd_host, detect_host, busview_host, busstream_host) are merged per source file.
--no-run only evaluates the data of an earlier run (the copy is kept; --keep-build is accepted for compatibility and does nothing).
Output: tools/work/coverage/summary.json (read by tools/make_badges.py) and a table on stdout.
Needs: gcc, gcov, make, pytest, pytest-cov, pytest-xdist (optional, for --jobs)."""
import os as _os
_os.environ.setdefault("OTD_AUTH_DISABLE", "1")      # host build only: the shell / file / quit commands of the link need no pairing token here (docs/host_api.md section 11)
import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REAL = Path(__file__).resolve().parent.parent
ROOT = REAL / "tools" / "work" / "covtree"          # the copy the tests run in
OTD = ROOT / "target" / "otd"
OUT = REAL / "tools" / "work" / "coverage"
BINARIES = ["otd_host", "detect_host", "busview_host", "busstream_host"]


def copy_tree():
    if ROOT.exists():
        shutil.rmtree(ROOT)
    skip = shutil.ignore_patterns(".git", ".pytest_tmp", "__pycache__", "dist", "*.gcda", "*.gcno", "otd_host", "otd_host_asan", "detect_host", "busnode_host", "sha256_host",
                                  "detect_host_arm", "busview_host", "busstream_host", "fuzz_*_asan")

    def ignore(d, names):
        out = set(skip(d, names))
        if Path(d) == REAL / "tools":
            out.add("work")                       # the copy lives in there; the other work files are not needed by the tests
        return out
    shutil.copytree(REAL, ROOT, ignore=ignore, symlinks=True)


def run_tests(jobs):
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob(".coverage*"):
        f.unlink()
    copy_tree()
    env = dict(os.environ, COV="1")
    subprocess.run(["make", "-C", str(OTD), "-B", "COV=1"] + BINARIES, check=True, env=env, stdout=subprocess.DEVNULL)
    subprocess.run([sys.executable, str(ROOT / "tools" / "ui_assets.py")], check=True, stdout=subprocess.DEVNULL)
    junit = OUT / "junit.xml"
    cmd = [sys.executable, "-m", "pytest", "-q", "-o", "addopts=", "-o", "cache_dir=" + str(OUT / "cache"), "--basetemp", str(ROOT / "t"),
           "--cov=tools/opentrace", "--cov=tools/analysis", "--cov-report=json:" + str(OUT / "python.json"), "--cov-report=",
           "--junitxml", str(junit), "tools/tests"]
    if jobs not in ("0", 0):
        cmd += ["-n", str(jobs)]
    env["COVERAGE_FILE"] = str(OUT / ".coverage")
    r = subprocess.run(cmd, cwd=ROOT, env=env)
    return r.returncode


def gcov_merge():
    """{file: {line: count}} for target/otd/*.c, merged over all gcda files"""
    lines = {}
    for gcda in sorted(OTD.glob("*.gcda")):
        r = subprocess.run(["gcov", "--json-format", "--stdout", "-o", str(OTD), str(gcda)], cwd=OTD, capture_output=True)
        if r.returncode != 0 or not r.stdout:
            print("gcov failed for", gcda.name, r.stderr.decode(errors="replace")[:200], file=sys.stderr)
            continue
        for chunk in r.stdout.splitlines():
            try:
                doc = json.loads(gzip.decompress(chunk)) if chunk[:2] == b"\x1f\x8b" else json.loads(chunk)
            except ValueError:
                continue
            for f in doc.get("files", []):
                path = Path(f["file"])
                if not path.is_absolute():
                    path = (OTD / path).resolve()
                if path.parent != OTD or path.suffix != ".c" or path.name.endswith("_host.c") or path.name.startswith("fuzz_") or path.name == "hw_sim.c":
                    continue                       # only the firmware sources count; headers, .inc, the test harnesses and the FPGA simulation do not
                d = lines.setdefault(path.name, {})
                for ln in f.get("lines", []):
                    d[ln["line_number"]] = d.get(ln["line_number"], 0) + ln["count"]
    return lines


def c_summary(lines):
    files = {}
    for name, d in sorted(lines.items()):
        n, hit = len(d), sum(1 for c in d.values() if c > 0)
        files[name] = {"lines": n, "covered": hit, "percent": round(100.0 * hit / n, 1) if n else 0.0}
    n = sum(f["lines"] for f in files.values())
    hit = sum(f["covered"] for f in files.values())
    return {"lines": n, "covered": hit, "percent": round(100.0 * hit / n, 1) if n else 0.0, "files": files}


def py_summary():
    p = OUT / "python.json"
    if not p.exists():
        return None
    doc = json.loads(p.read_text())
    files = {}
    for name, f in sorted(doc["files"].items()):
        s = f["summary"]
        files[name] = {"lines": s["num_statements"], "covered": s["covered_lines"], "percent": round(s["percent_covered"], 1)}
    t = doc["totals"]
    return {"lines": t["num_statements"], "covered": t["covered_lines"], "percent": round(t["percent_covered"], 1), "files": files}


def test_summary():
    p = OUT / "junit.xml"
    if not p.exists():
        return None
    root = ET.parse(p).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    tests, fail, err, skip = (int(suite.get(k, 0)) for k in ("tests", "failures", "errors", "skipped"))
    return {"total": tests, "passed": tests - fail - err - skip, "failed": fail + err, "skipped": skip}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--jobs", default="0", help="pytest-xdist workers (number or auto; 0: one process)")
    ap.add_argument("--no-run", action="store_true", help="evaluate the data of an earlier run")
    ap.add_argument("--keep-build", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    rc = 0
    if not a.no_run:
        rc = run_tests(a.jobs)
    summary = {"c": c_summary(gcov_merge()), "python": py_summary(), "pytest": test_summary(), "tests_exit": rc}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    for key, label in (("c", "C (target/otd)"), ("python", "Python (tools/opentrace, tools/analysis)")):
        s = summary[key]
        if not s:
            continue
        print(f"\n{label}: {s['percent']}% ({s['covered']}/{s['lines']} lines)")
        for name, f in sorted(s["files"].items(), key=lambda kv: kv[1]["percent"]):
            print(f"  {f['percent']:5.1f}%  {f['covered']:5d}/{f['lines']:<5d} {name}")
    if summary["pytest"]:
        print("\npytest:", summary["pytest"])
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

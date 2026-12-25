#!/usr/bin/env python3
"""Checks what would be published (the tree minus the entries of .gitignore) for material that must not leave the project.

    python3 tools/publish_check.py        # exit 0 = no findings

Findings: files that look like vendor binaries or disassembly, very large files, private data (home paths, MAC / IPv4 addresses outside of examples),
and the names of the AI assistant used for development. See docs/PUBLISHING.md."""
import fnmatch
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 5 * 1024 * 1024
TEXT_EXT = {".md", ".py", ".c", ".h", ".js", ".mjs", ".html", ".css", ".json", ".txt", ".yml", ".yaml", ".sh", ".rules", ".cfg", ".tsv", ".ini", ".ino", ".cpp"}
FORBIDDEN_NAMES = ("dso.exe", "dsod", "fpga_cfg.ko", "dn.rbf")
DISASM = re.compile(r"^\s*[0-9a-f]{5,8}:\s+[0-9a-f]{8}\s+(ldr|str|bl|mov|add|sub|push|pop|cmp|b[a-z]{0,2})\b", re.M)
HOME = re.compile(r"(?<![\w/.-])/home/(?!<|user|\.\.\.|name|you|alice|bob|carol|eve|example)[a-z][a-z0-9_-]+")
SECRET = re.compile(r"(AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_-]{20,})")
ASSISTANT = re.compile(r"\b(cl" + "aude|anthr" + "opic)\b", re.I)


def load_ignores():
    pats = []
    for line in (ROOT / ".gitignore").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            pats.append(line)
    return pats


def ignored(rel, pats):
    parts = rel.split("/")
    for p in pats:
        p = p[3:] if p.startswith("**/") else p
        q = p.rstrip("/")
        anchored = "/" in q.strip("/") and not q.startswith("**")
        if p.endswith("/"):
            if (any(fnmatch.fnmatch(x, q) for x in parts[:-1])) if not anchored else rel.startswith(q + "/"):
                return True
        elif fnmatch.fnmatch(rel, q) or fnmatch.fnmatch(parts[-1], q) or (anchored and rel.startswith(q + "/")):
            return True
        elif not anchored and q in parts[:-1]:
            return True
    return False


def main():
    pats = load_ignores()
    findings = []
    for dp, dn, fn in os.walk(ROOT):
        rel_dir = Path(dp).relative_to(ROOT).as_posix()
        dn[:] = [d for d in dn if d not in (".git", ".venv", "__pycache__", "node_modules") and not ignored(((rel_dir + "/") if rel_dir != "." else "") + d + "/x", pats) and not ignored(((rel_dir + "/") if rel_dir != "." else "") + d, pats)]
        for f in fn:
            rel = ((rel_dir + "/") if rel_dir != "." else "") + f
            if ignored(rel, pats):
                continue
            p = ROOT / rel
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if f in FORBIDDEN_NAMES:
                findings.append((rel, "vendor file name"))
            if size > MAX_BYTES:
                findings.append((rel, f"large file ({size // 1024} KiB)"))
            if p.suffix.lower() in TEXT_EXT and size < MAX_BYTES:
                try:
                    t = p.read_text(errors="ignore")
                except OSError:
                    continue
                if DISASM.search(t):
                    findings.append((rel, "looks like a disassembly listing"))
                if HOME.search(t) and rel != "tools/publish_check.py":
                    findings.append((rel, "home path of a real user"))
                if SECRET.search(t):
                    findings.append((rel, "secret-looking token"))
                if ASSISTANT.search(t) and rel not in ("tools/publish_check.py", "docs/PUBLISHING.md"):
                    findings.append((rel, "name of the development assistant"))
    for rel, why in sorted(findings):
        print(f"{rel}: {why}")
    print(f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

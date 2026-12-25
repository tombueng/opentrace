"""Packing step of ``opentrace dump-system`` (see sysdump.py): decide per file what may go into the archive, build manifest.json and
README.txt, write the tar.gz as ``.part``, check it and only then give it its name."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
from pathlib import Path

from . import sysdump as S
from . import variant as V


def leaf(v):
    return {"value": v, "evidence": "device", "verified_on_device": False}


def _sha256(b):
    return hashlib.sha256(b).hexdigest()


def decide(priv, path, raw):
    """What goes into the archive for one fetched file -> dict(status, data, redacted, reason).  ``data`` None = hash only / excluded."""
    if S.is_text(raw):
        s = raw.decode("latin-1")
        if S.CREDENTIAL_CONTENT.search(s):
            return {"status": "excluded: credentials", "data": None, "redacted": False, "content_excluded": True}
        t = priv.text(s)
        if priv.scan_text(t):
            return {"status": "hash_only", "data": None, "redacted": False, "note": "personal data pattern could not be removed"}
        return {"status": "stored", "data": t.encode("latin-1", "replace"), "redacted": t != s, "text": True}
    hits = priv.scan_binary(raw)
    if hits:
        return {"status": "hash_only", "data": None, "redacted": False, "note": "binary file that may contain personal data: hash only"}
    return {"status": "stored", "data": raw, "redacted": False, "text": False}


def type_hint(info):
    p = info["parsed"]
    name = (p["type_files"] or [None])[0] or p["sys_inf"].get("dst_type") or "unknown"
    return re.sub(r"[^a-z0-9]+", "", name.lower())[:16] or "unknown"


def device_block(info):
    p, regs = info["parsed"], info.get("regs", {})
    r13 = regs.get("0x13")
    return {
        "type_name": (p["type_files"] or [None])[0] or p["sys_inf"].get("dst_type"),
        "type_files": p["type_files"],
        "software_version": p["sys_inf"].get("soft_version"),
        "fpga_version_text": p["sys_inf"].get("fpga_version"),
        "fpga_register_0x13": None if r13 is None else f"0x{r13:04x}",
        "fpga_read_back": regs,
        "fpga_read_back_errors": info.get("reg_errors", {}),
        "eeprom": {"options": info["eeprom"]["options"], "other_line_names": info["eeprom"]["unlisted_keys"],
                   "withheld_lines": info["eeprom"]["withheld"], "raw_text_included": False},
        "usb_id": info.get("usb_id"),
        "cpu": p["cpu"], "kernel": p["kernel"], "mem_total_kb": p["mem_total_kb"], "flash_partitions": p["mtd"],
        "kernel_cmdline": p["cmdline"], "fb0": p["fb0"], "sys_inf": p["sys_inf"],
    }


def profile_draft(dev, files, hw):
    fh = {}
    for f in files:
        if f["path"] in V.FILES_HASHED or re.fullmatch(r"/dst[0-9]{4}b", f["path"]):
            if f.get("md5") or f.get("size") is not None:
                fh[f["path"]] = {"size": f.get("size"), "md5": f.get("md5")}
    cand = {
        "identity": {"type_name": dev["type_name"], "software_version": dev["software_version"], "usb_id": dev["usb_id"]},
        "detection": {"sys_inf": dev["sys_inf"] or None, "eeprom_options": dev["eeprom"]["options"] or None,
                      "fpga_register_0x13": dev["fpga_register_0x13"], "fb0": dev["fb0"] if dev["fb0"].get("width") else None,
                      "file_sizes_hashes": fh or None},
        "platform": {"cpu": dev["cpu"] or None, "kernel_release": dev["kernel"].get("release"), "kernel_build": dev["kernel"].get("build"),
                     "ram_kb": dev["mem_total_kb"], "flash_partitions": dev["flash_partitions"] or None, "kernel_cmdline": dev["kernel_cmdline"]},
        "display": {k: dev["fb0"].get(k) for k in ("width", "height", "bits_per_pixel", "stride")},
        "fpga": {"design_register_0x13": dev["fpga_register_0x13"], "bitstream_size": (fh.get("/dn.rbf") or {}).get("size"),
                 "bitstream_md5": (fh.get("/dn.rbf") or {}).get("md5")},
        "options": {k: v for k, v in dev["eeprom"]["options"].items()},
        "hardware": {k: v["value"] for k, v in hw.items() if isinstance(v, dict) and v.get("value") in ("yes", "no")},
    }
    prof, missing = {"schema": "opentrace-profile-draft/1"}, []
    for grp, fields in cand.items():
        out = {}
        for k, v in fields.items():
            if v is None or v == {} or v == []:
                missing.append(f"{grp}.{k}")
            else:
                out[k] = leaf(v)
        prof[grp] = out
    prof["not_collected"] = missing
    return prof


README = """OpenTrace system dump  ({name})
=====================================

What this is
  A copy of what a scope of one model carries inside: identification, a list of its files with size and md5, and, depending on the
  level ({level}), the small files or the whole file system. It was made by `python3 -m opentrace dump-system` on the owner's PC so
  that a device profile for this model can be built. Nothing was sent anywhere by the tool.

What is inside
  manifest.json   format opentrace-system/1: device identification, file list (size, md5, sha256, status), a profile draft, the
                  hardware that the unit has or lacks (hardware_presence), what was removed
  info/           text of the system information (kernel, CPU, partitions, processes, ...), personal data removed
  files/          the copied files (levels files and full), under their path on the scope
  raw/            raw flash partitions (only with --raw-mtd)

What was removed or left out
  * serial number, operator name, MAC and IP addresses, the host name of the PC, home paths and user names: removed from text files;
    binary files that could hold such data are listed with their hash only (status hash_only)
  * the EEPROM text is not included, only the values of the option lines
  * files that may hold passwords or network settings, saved user data and the OpenTrace installation: not copied
    (status "excluded: <reason>"); their paths are listed, their content and hash are not
  * {redactions}

How to check it
  tar tzf {archive}                 # list the content
  tar xzf {archive} -C an-empty-folder, then read manifest.json and look through files/

How to send it
  Sending is the owner's decision. Do not attach the archive to a public issue: it contains the manufacturer's files. Post the small
  manifest (`dump-system --manifest-only`) in a device-report issue and say that you can offer the archive; a maintainer will tell
  you where to send it. The maintainers use the files privately for analysis and do not redistribute the manufacturer's files.
"""


def key_file(path, entry):
    b = path.rsplit("/", 1)[-1].lower()
    return (path in V.FILES_HASHED or path.count("/") == 1 or b.endswith((".rbf", ".ko")) or path.startswith("/etc/init.d/")
            or path == "/etc/inittab" or "protocol" in b)


def _members_check(priv, part, expect):
    """Open the finished archive again: every member readable, every stored file equals the manifest, no personal data."""
    seen = set()
    with tarfile.open(part, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                raise IOError(f"unexpected member {m.name}")
            data = tf.extractfile(m).read()
            seen.add(m.name)
            want = expect.get(m.name)
            if want is not None and _sha256(data) != want:
                raise IOError(f"member {m.name} differs from its manifest entry")
            is_bin = m.name.split("/", 2)[1:2] == ["raw"] or (want is not None and not S.is_text(data))
            hits = priv.scan_binary(data) if is_bin else priv.scan_text(data.decode("latin-1"))
            if hits:
                raise IOError(f"personal data ({', '.join(sorted(set(hits)))}) found in {m.name}")
    missing = set(expect) - seen
    if missing:
        raise IOError("members missing: " + ", ".join(sorted(missing)[:3]))


def pack(d, res, level):
    o, priv, info = d.o, d.priv, d.info
    work, out = d.work, d.out
    lst = info["listing"]
    entries, excluded = lst["entries"], lst["excluded"]
    selected = set(getattr(d, "selected", []))
    failed = dict(getattr(d, "failed", {}))
    skipped = dict(getattr(d, "skipped", {}))
    files, blobs, redacted_files = [], {}, 0
    for p in sorted(entries):
        e = entries[p]
        f = {"path": p, "size": e["size"], "md5": e["md5"], "sha256": None, "status": "listed"}
        if p in selected:
            src = work / "files" / p.lstrip("/")
            if p in failed:
                f["status"] = "failed: " + failed[p][:120]
            elif not src.exists():
                f["status"] = "failed: not copied"
            else:
                raw = src.read_bytes()
                if e["md5"] and hashlib.md5(raw).hexdigest() != e["md5"]:
                    f["status"] = "failed: copy does not match the md5 of the scope"
                    failed[p] = "md5"
                else:
                    f["sha256"] = _sha256(raw)
                    dec = decide(priv, p, raw)
                    f["status"] = dec["status"]
                    if dec.get("content_excluded"):
                        f.update(md5=None, sha256=None)
                    if dec["data"] is not None:
                        arc = "files/" + p.lstrip("/")
                        blobs[arc] = dec["data"]
                        f.update(stored=True, stored_size=len(dec["data"]), stored_sha256=_sha256(dec["data"]), redacted=dec["redacted"])
                        if dec["redacted"]:
                            redacted_files += 1
                            f.update(md5=None, sha256=None)
                    if dec.get("note"):
                        f["note"] = dec["note"]
                    if dec["status"] == "hash_only":
                        priv.withheld_files += 1
        elif p in skipped:
            f["status"] = "listed (not copied: " + skipped[p] + ")"
        if p in S.PERSONAL_HASH_OMIT:
            f.update(md5=None, sha256=None, note="hash omitted: the file holds the serial number")
        files.append(f)
    for p in sorted(excluded):
        files.append({"path": p, "size": None, "md5": None, "sha256": None, "status": "excluded: " + excluded[p]})
    raws = {}
    for part in getattr(d, "mtd_raw", []):
        rf = work / "raw" / f"mtd{part['dev'][3:]}-{re.sub('[^a-z0-9]+', '_', part['name'].lower())}.bin"
        if not rf.exists():
            continue
        raw = rf.read_bytes()
        hits = priv.scan_binary(raw)
        f = {"path": "mtd:" + part["name"], "size": len(raw), "md5": hashlib.md5(raw).hexdigest(), "sha256": _sha256(raw), "status": "stored"}
        if hits:
            f["status"] = "hash_only"
            f["note"] = "binary file that may contain personal data: hash only"
        else:
            arc = "raw/" + rf.name
            blobs[arc] = raw
            f.update(stored=True, stored_size=len(raw), stored_sha256=f["sha256"], redacted=False)
        files.append(f)
    for k, why in failed.items():
        if k.startswith("mtd:"):
            files.append({"path": k, "size": None, "md5": None, "sha256": None, "status": "failed: " + why[:120]})

    dev = device_block(info)
    hw = S.hardware_presence(info, entries)
    fp_lines = sorted(f"{f['md5']} {f['path']}" for f in files if f.get("md5") and f["path"] not in S.PERSONAL_HASH_OMIT)
    fingerprint = hashlib.sha256("\n".join(fp_lines).encode()).hexdigest() if fp_lines else _sha256(lst["digest"].encode())
    short = fingerprint[:8]
    hint = type_hint(info)
    base = f"opentrace-system-{hint}-{short}"
    nfail = sum(1 for f in files if f["status"].startswith("failed"))
    complete = nfail == 0
    c = priv.red.counts
    manifest = {
        "schema": S.SCHEMA,
        "tool": {"name": "opentrace", "version": S._version(), "command": "dump-system"},
        "created_utc": S.now_utc(),
        "level": level,
        "requested_level": o.level,
        "link": {"kind": "fast" if d.link.fast else "original-program-shell", "echo_ms": d.echo_ms},
        "complete": complete,
        "notes": list(d.notes),
        "device": dev,
        "hardware_presence": hw,
        "fingerprint": {"files_sha256": fingerprint, "short": short, "files_counted": len(fp_lines)},
        "files": files,
        "files_summary": {"listed": len(entries), "stored": sum(1 for f in files if f.get("stored")),
                          "hash_only": sum(1 for f in files if f["status"] == "hash_only"),
                          "excluded": sum(1 for f in files if f["status"].startswith("excluded")),
                          "failed": nfail, "unusable_names": lst.get("unusable_names", 0)},
        "privacy": {"applied": True, "redactions": dict(c), "dropped_lines": priv.red.dropped, "redacted_files": redacted_files,
                    "withheld_files": priv.withheld_files, "never_included": list(S.NEVER),
                    "exclusion_reasons": sorted({r for r, _ in S.EXCLUDE_RULES})},
        "profile": profile_draft(dev, files, hw),
        "steps": {"failed": d.log.failures()[:50], "total": len(d.log.items)},
    }
    if o.manifest_only:
        return _write_manifest_only(d, res, manifest, base)

    infotexts = {}
    for k, v in info["items"].items():
        if v["ok"] and v["text"] and k != "eeprom":
            t = priv.text(v["text"])
            if not priv.scan_text(t):
                infotexts[f"info/{k}.txt"] = t.encode("latin-1", "replace")
    manifest["info_files"] = sorted(infotexts)
    readme = README.format(name=base, level=level, archive=base + ".tar.gz",
                           redactions=", ".join(f"{n} {k}" for k, n in c.items() if n) or "no pattern had to be replaced") .encode()
    mtext = json.dumps(manifest, indent=1, ensure_ascii=False) + "\n"
    for what, text in (("manifest.json", mtext), ("README.txt", readme.decode())):
        if priv.scan_text(text):
            raise S.DumpStopped(f"internal check: personal data would be in {what}; no archive written. Please report this.", 5)
    expect = {f"{base}/{a}": _sha256(b) for a, b in {**blobs, **infotexts}.items()}
    final = out / (base + ".tar.gz")
    part = out / (base + ".tar.gz.part")
    stamp = int(__import__("time").time())
    try:
        with open(part, "wb") as raw_fh:
            with gzip.GzipFile(fileobj=raw_fh, mode="wb", mtime=0, compresslevel=6) as gz:
                with tarfile.open(fileobj=gz, mode="w") as tf:
                    for name, data in [("manifest.json", mtext.encode()), ("README.txt", readme), *sorted(infotexts.items()), *sorted(blobs.items())]:
                        ti = tarfile.TarInfo(f"{base}/{name}")
                        ti.size, ti.mtime, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname = len(data), stamp, 0o644, 0, 0, "", ""
                        tf.addfile(ti, io.BytesIO(data))
            raw_fh.flush()
            os.fsync(raw_fh.fileno())
        _members_check(priv, part, expect)
        os.replace(part, final)
    except S.DumpStopped:
        raise
    except Exception as e:      # noqa: BLE001
        try:
            part.unlink()
        except OSError:
            pass
        raise S.DumpStopped(f"the archive could not be made ({type(e).__name__}: {e}); nothing was written under its name. "
                            "The work folder is kept; run again with --resume.", 5) from None
    res.archive, res.manifest = final, manifest
    if not (o.keep_work or nfail):
        shutil.rmtree(work, ignore_errors=True)
    d.progress.say(f"archive written: {final} ({S.fmt_size(final.stat().st_size)})")
    return complete


def _write_manifest_only(d, res, manifest, base):
    drv = set(manifest["hardware_presence"].get("driver_files", []))
    key = [{"path": f["path"], "size": f["size"], "md5": f["md5"]} for f in manifest["files"]
           if not f["status"].startswith("excluded") and (key_file(f["path"], f) or f["path"] in drv)][:120]
    compact = {k: v for k, v in manifest.items() if k not in ("files", "info_files")}
    compact["compact"] = True
    compact["files"] = key
    compact["files_total"] = manifest["files_summary"]["listed"]
    compact["files_digest_sha256"] = manifest["fingerprint"]["files_sha256"]
    compact["profile"] = manifest["profile"]
    compact["steps"] = {"failed": manifest["steps"]["failed"][:10], "total": manifest["steps"]["total"]}
    text = json.dumps(compact, indent=1, ensure_ascii=False) + "\n"
    if d.priv.scan_text(text):
        raise S.DumpStopped("internal check: personal data would be in the manifest; nothing written. Please report this.", 5)
    path = d.out / (base + ".manifest.json")
    S._atomic_write(path, text)
    res.manifest_file, res.manifest = path, compact
    d.progress.say(f"manifest written: {path} ({len(text) // 1024 + 1} KB). Paste it into a device-report issue.")
    return manifest["complete"]

"""Device profiles (tools/opentrace/profile.py, profiles/*.json): the decision about an unknown scope, the files themselves, the JavaScript copies and the reports."""
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from opentrace import profile as P

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tools" / "tests" / "data" / "profile_cases.json").read_text())
PROFILES = P.load_profiles()


def texts(patch=None):
    t = dict(CASES["base"])
    t.update(patch or {})
    return t


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["name"])
def test_shared_cases(case):
    r = P.classify(P.detect(texts(case["patch"])), PROFILES)
    assert r["verdict"] == case["verdict"]
    assert sorted(d[0] for d in r["differs"]) == sorted(case["differs"])
    assert sorted(r["unreadable"]) == sorted(case["unreadable"])
    assert r["allowed"] is (case["verdict"] == "match")
    assert r["force_ok"] is (case["verdict"] == "variant"), "--force may release only a known board with an unknown variant"
    if case["verdict"] != "match":
        assert "dump-system" in r["message"] and "CONTRIBUTING-DEVICES" in r["message"]


def test_only_the_dso5072p_has_a_profile_with_support_and_it_is_experimental():
    active = [p for p in PROFILES if p["support"] != "unknown"]
    assert [p["id"] for p in active] == ["dso5072p"] and active[0]["support"] == "experimental"
    unknown = [p for p in PROFILES if p["support"] == "unknown"]
    assert len(unknown) >= 2 and all(p["platform"] is None and p["analog_writes"] == "never" for p in unknown)
    assert {p["id"] for p in PROFILES} == {f.stem for f in (ROOT / "profiles").glob("*.json") if not f.name.endswith(".schema.json")}


def test_the_profile_of_our_unit_matches_what_the_installer_and_the_reports_know():
    from opentrace import variant as V
    m = next(p for p in PROFILES if p["id"] == "dso5072p")["match"]
    ref = {k: v[1] for k, v in V.REFERENCE.items()}
    assert (m["dst_type"], m["soft_version"], m["fpga_design"]) == (ref["dst_type"], ref["soft_version"], ref["fpga_design"])
    assert (str(m["rbf"]["size"]), m["rbf"]["md5"]) == (ref["rbf_size"], ref["rbf_md5"])
    assert {k: m["eeprom"][k] for k in m["eeprom"]} == {k: ref[f"eeprom_{k}"] for k in m["eeprom"]}
    assert str(m["display"]["width"]) == ref["fb_width"] and str(m["display"]["bits_per_pixel"]) == ref["fb_bpp"]


def test_validation_refuses_what_must_never_load():
    good = json.loads((ROOT / "profiles" / "dso5072p.json").read_text())
    assert P.validate(good) == []
    for mutate in (lambda p: p.update(schema="x/1"), lambda p: p.update(support="maybe"), lambda p: p.pop("match"), lambda p: p.update(match={}), lambda p: p.update(id="Bad Id"),
                   lambda p: p.update(platform=None), lambda p: p.update(support="unknown", analog_writes="gated"), lambda p: p.update(analog_writes="always")):
        bad = json.loads(json.dumps(good))
        mutate(bad)
        assert P.validate(bad), bad
    assert P.validate([]) and P.validate("x")


def test_a_broken_profile_file_is_an_error_and_never_skipped(tmp_path):
    (tmp_path / "a.json").write_text("{not json")
    with pytest.raises(P.ProfileError):
        P.load_profiles(tmp_path)
    (tmp_path / "a.json").write_text(json.dumps({**json.loads((ROOT / "profiles" / "dso5072p.json").read_text()), "id": "other"}))
    with pytest.raises(P.ProfileError, match="file name"):
        P.load_profiles(tmp_path)
    with pytest.raises(P.ProfileError):
        P.load_profiles(tmp_path / "missing")


def test_schema_file_agrees_with_the_validator():
    sch = json.loads((ROOT / "profiles" / "profile.schema.json").read_text())
    assert set(sch["required"]) == {"schema", "id", "name", "support", "match"}
    assert sch["properties"]["support"]["enum"] == list(P.SUPPORT_LEVELS)
    assert sch["properties"]["schema"]["const"] == P.SCHEMA


def test_the_serial_number_is_never_read_or_kept():
    t = texts({"eeprom": CASES["base"]["eeprom"] + "[serial number]SN-SECRET-1\n", "sys_inf": CASES["base"]["sys_inf"] + "[serial number]SN-SECRET-2\n"})
    d = P.detect(t)
    r = P.classify(d, PROFILES)
    blob = json.dumps(d) + json.dumps(r, default=str) + P.report_text(d, r) + "\n".join(P.summary_lines(d))
    assert "SECRET" not in blob
    for _, c in P.DETECT_COMMANDS:
        assert "serial" not in c.lower()


def test_fingerprint_is_stable_and_differs_per_variant():
    a = P.detect(texts())
    assert P.fingerprint(a) == P.fingerprint(P.detect(texts())) and re.fullmatch(r"[0-9a-f]{8}", P.fingerprint(a))
    assert P.fingerprint(a) != P.fingerprint(P.detect(texts({"eeprom": CASES["base"]["eeprom"].replace("[buf]2", "[buf]3")})))


def test_status_block_and_info_decode():
    assert P.status_profile(bytes(312)) is None and P.status_profile(None) is None
    d = P.status_profile(bytes(312) + bytes([1, 6]) + struct.pack("<I", 0xA1B2C3D4))
    assert d["state"] == "readonly" and d["reason_code"] == 6 and d["fingerprint"] == "a1b2c3d4"
    assert P.status_profile(bytes(312) + bytes([2, 5, 0, 0, 0, 0]))["state"] == "unknown"
    payload = bytes([0, 1, 6]) + struct.pack("<I", 7) + bytes([1, 1]) + b"dso5072p\0DSO5072P\0EEPROM lcd: 1 (profile: 0)\0dst1202b sw 3.40.0\0"
    i = P.parse_info(payload)
    assert i["state"] == "readonly" and i["profile"] == "dso5072p" and i["why"].startswith("EEPROM lcd") and i["analog_writes_allowed"] and i["display_ok"]
    assert P.parse_info(b"") is None and P.parse_info(bytes([1, 0, 0])) is None


def run_cli(*args):
    r = subprocess.run([sys.executable, "-m", "opentrace", *args], cwd=ROOT / "tools", capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout, r.stderr


def test_cli_profile_on_the_simulator_and_the_report_template(tmp_path):
    rc, out, err = run_cli("profile", "--sim", "sine")
    assert rc == 0 and "simulator" in out and "supported" in out, err
    rc, out, _ = run_cli("--json", "profile", "--sim", "sine")
    assert json.loads(out)["state"] == "supported" and json.loads(out)["reason_code"] == 1
    f = tmp_path / "report.md"
    rc, out, err = run_cli("profile", "--report", "--out", str(f))
    assert rc == 0 and f.is_file(), err
    t = f.read_text()
    for needle in ("OpenTrace device report", "dump-system", "CONTRIBUTING-DEVICES.md", "Permission", "Installer verdict"):
        assert needle in t
    assert not re.search(r"SN[-\d]", t)


def test_javascript_copies_are_current():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_profiles_js.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_public_files_say_nothing_about_how_the_values_were_found():
    words = re.compile(r"reverse|disassembl|decompil|ghidra|dso\.exe|dsod|fpga_cfg|\bdwarf\b|\bsource\b of the original", re.I)
    for f in list((ROOT / "profiles").glob("*")) + [ROOT / "tools" / "opentrace" / "profile.py", ROOT / "docs" / "CONTRIBUTING-DEVICES.md"]:
        m = words.search(f.read_text())
        assert not m, (f.name, m.group(0))


def test_the_package_carries_the_profiles():
    src = (ROOT / "tools" / "package.py").read_text()
    assert '"profiles"' in src and 'glob("*.json")' in src


def test_installer_text_and_scripts_stop_on_an_unknown_scope():
    sh = (ROOT / "install.sh").read_text()
    ps = (ROOT / "install.ps1").read_text()
    assert '"$RC" = 3' in sh and "exit 3" in sh
    assert "$script:Rc -eq 3" in ps and "exit 3" in ps

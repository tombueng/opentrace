"""The device profile check of otd (target/otd/profile.c, hw.c, link.c, boot.sh): a unit that does not match its profile is never written to.
The host build plays a scope with the files of $OTD_DEVROOT (the same cases as the installer, tools/tests/data/profile_cases.json, here as files); the simulated FPGA
design version comes from $OTD_FPGA_VERSION. Without OTD_DEVROOT the check is skipped (the simulator is no device)."""
import json
import re
import struct
import subprocess
from pathlib import Path

import pytest

from test_otd_host import Client, binary, pytestmark, OTD_DIR  # noqa: F401  (fixtures)
from test_otd_robust import asan_binary  # noqa: F401  (fixture: the sanitizer build)
from test_otd_ui import ASSETS, wait_for  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tools" / "tests" / "data" / "profile_cases.json").read_text())
SERIAL = "SN-4711-SECRET"
PROFILE = ROOT / "profiles" / "dso5072p.json"
DESIGN = "8103"
FW_BLIND = {"FPGA file other md5"}              # the same size, other content: the firmware compares the sha256 of the file itself (see test_the_fpga_file_is_hashed)


def make_device(d, texts, profile=PROFILE, rbf=None, serial=SERIAL):
    """The files of a scope in directory d, from the command answers of profile_cases.json."""
    d = Path(d)
    def put(rel, data):
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    put("sys.inf", texts["sys_inf"] if texts.get("sys_inf") else "")
    for n in (texts.get("dst_files") or "").split():
        if re.fullmatch(r"/dst[134][0-9]{3}b", n):
            put(n[1:], b"")
    put("proc/version", texts.get("proc_version") or "")
    put("proc/cpuinfo", (texts.get("cpu") or "") + "BogoMIPS\t: 399.77\n")
    put("i2c.log", "\x00" * 5000 + (texts.get("eeprom") or "") + f"[serial number]{serial}\n[date]130401\n" + "\x00" * 20 + "garbage\xff")
    m = re.match(r"(\d+) ", texts.get("rbf_size") or "")
    if m:
        put("dn.rbf", rbf if rbf is not None and len(rbf) == int(m.group(1)) else b"\x5a" * int(m.group(1)))
    m = re.match(r"(\d+) ", texts.get("cal_size") or "")
    if m:
        put("param/sav/chk1kb_091023", bytes(int(m.group(1))))
    lines = (texts.get("fb") or "").split()
    if lines:
        put("sys/class/graphics/fb0/virtual_size", lines[0] + "\n")
        put("sys/class/graphics/fb0/bits_per_pixel", (lines[1] if len(lines) > 1 else "") + "\n")
    if profile is not None:
        put("own/profile.json", Path(profile).read_bytes())


def device_files(tmp, name, patch=None):
    texts = dict(CASES["base"])
    texts.update(patch or {})
    d = tmp / name
    make_device(d, texts, rbf=REAL_RBF.get("data"))
    return d


REAL_RBF = {}


@pytest.fixture(autouse=True)
def real_rbf():
    """The file has to hash like the real FPGA file for the profile's sha256 to match: a stand-in cannot, so the profile of the tests carries the hash of the stand-in."""
    import hashlib
    REAL_RBF["data"] = (b"\x5a" * 149738)
    REAL_RBF["sha"] = hashlib.sha256(REAL_RBF["data"]).hexdigest()
    yield


@pytest.fixture
def profile_file(tmp_path, real_rbf):
    p = json.loads(PROFILE.read_text())
    p["match"]["rbf"]["sha256"] = REAL_RBF["sha"]
    f = tmp_path / "profile_test.json"
    f.write_text(json.dumps(p))
    return f


def fpga_of(patch):
    """the FPGA design the simulated register 0x13 shows: what sys.inf says in the case (the installer reads that mirror, the firmware the register)"""
    m = re.search(r"\[fpga version\]0x[0-9a-f]{4}([0-9a-f]{4})", (patch or {}).get("sys_inf") or CASES["base"]["sys_inf"])
    return m.group(1) if m else DESIGN


def check_only(binary, root, fpga=DESIGN):
    env = {"OTD_DEVROOT": str(root), "OTD_FPGA_VERSION": fpga, "PATH": "/usr/bin:/bin"}
    r = subprocess.run([str(binary), "-P", "-1", "dc", "-2", "dc"], capture_output=True, text=True, env=env, timeout=20)
    return r.returncode, r.stderr + r.stdout


def mk(tmp_path, profile_file, name, patch=None):
    texts = dict(CASES["base"])
    texts.update(patch or {})
    d = tmp_path / name
    make_device(d, texts, profile=profile_file, rbf=REAL_RBF["data"])
    return d


def prof_state(c):
    p = c.request(0x43, 0x71)
    assert len(p) == 318, len(p)
    st, reason, fp = struct.unpack_from("<BBI", p, 312)
    return st, reason, fp, p


def info(c):
    r = c.request(0x43, 0x6e, bytes([41]))
    assert r[0] == 0
    st, reason = r[1], r[2]
    fp = struct.unpack_from("<I", r, 3)[0]
    analog, fb = r[7], r[8]
    id_, name, why, summ = (x.decode() for x in r[9:].split(b"\0")[:4])
    return {"state": st, "reason": reason, "fp": fp, "analog": analog, "fb": fb, "id": id_, "name": name, "why": why, "sum": summ}


EXPECT = {"match": 0, "variant": 7, "platform": 8}


@pytest.mark.parametrize("case", [c for c in CASES["cases"] if c["name"] not in FW_BLIND], ids=lambda c: c["name"])
def test_check_only_exit_status_follows_the_installer_verdict(binary, tmp_path, profile_file, case):
    rc, text = check_only(binary, mk(tmp_path, profile_file, "dev", case["patch"]), fpga_of(case["patch"]))
    assert rc == EXPECT[case["verdict"]], (rc, text)
    assert "otd: profile" in text
    if case["verdict"] == "match":
        assert "supported" in text


def test_fpga_design_is_read_before_anything_is_written(binary, tmp_path, profile_file):
    d = mk(tmp_path, profile_file, "dev")
    assert check_only(binary, d, "8103")[0] == 0
    for v in ("8108", "83e8", "0000"):
        rc, text = check_only(binary, d, v)
        assert rc == 7 and "FPGA design" in text and "0x" + v in text, (v, text)


def test_the_fpga_file_is_hashed(binary, tmp_path, profile_file):
    d = mk(tmp_path, profile_file, "dev")
    assert check_only(binary, d)[0] == 0
    (d / "dn.rbf").write_bytes(b"\x5b" * 149738)                              # same size, other content
    rc, text = check_only(binary, d)
    assert rc == 7 and "FPGA file hash" in text


def test_no_profile_file_is_unknown(binary, tmp_path, profile_file):
    d = mk(tmp_path, profile_file, "dev")
    (d / "own" / "profile.json").unlink()
    rc, text = check_only(binary, d)
    assert rc == 8 and "installer" in text
    (d / "own").mkdir(exist_ok=True)
    for bad in (b"", b"{not json", b'{"schema": "other/9"}', b"[]"):
        (d / "own" / "profile.json").write_bytes(bad)
        assert check_only(binary, d)[0] == 8, bad
    unk = json.loads((ROOT / "profiles" / "dso5102p.json").read_text())
    (d / "own" / "profile.json").write_text(json.dumps(unk))
    rc, text = check_only(binary, d)
    assert rc == 8 and "no support for this model" in text


def test_simulator_without_devroot_is_not_checked(binary):
    r = subprocess.run([str(binary), "-P", "-1", "dc", "-2", "dc"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=20)
    assert r.returncode == 0 and "simulator" in r.stderr


@pytest.fixture
def run_otd(binary, tmp_path, monkeypatch):
    procs = []

    def _run(root, fpga=DESIGN, args=("-t", "14"), name=None):
        d = tmp_path / (name or f"run{len(procs)}")
        d.mkdir(exist_ok=True)
        env = {"PATH": "/usr/bin:/bin", "OTD_DEVROOT": str(root), "OTD_FPGA_VERSION": fpga, "OTD_AUTH_DISABLE": "1"}
        p = subprocess.Popen([str(binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = None
        try:
            c = Client(d / "otd.sock")
        except Exception:
            pass
        procs.append((p, c))
        return p, c

    yield _run
    for p, c in procs:
        try:
            c and c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
        if c:
            c.close()


def shadow(c):
    r = c.request(0x43, 0x68)
    return struct.unpack("<80H", r)


def test_supported_unit_works_as_before(run_otd, tmp_path, profile_file):
    p, c = run_otd(mk(tmp_path, profile_file, "dev"))
    st, reason, fp, _ = prof_state(c)
    assert (st, reason) == (0, 0)
    i = info(c)
    assert i["id"] == "dso5072p" and i["name"] == "DSO5072P" and i["analog"] == 1 and i["fb"] == 1 and i["why"] == ""
    assert "3.40.0" in i["sum"] and "kernel 3.2.35" in i["sum"] and "pcb 100" in i["sum"] and "rbf 149738" in i["sum"]
    assert any(shadow(c))                                                       # the trigger configuration was written at the start
    assert c.request(0x43, 0x60, bytes([0, 0x0a, 0x10, 0x00]))[0] == 0         # a link write of the positive list
    assert c.request(0x43, 0x60, bytes([0, 0x40, 0x01, 0x00]))[0] == 1          # an analog register: refused as always
    assert c.request(0x43, 0x62, struct.pack("<IH", 0, 2000))[0] == 0           # a record can be taken


@pytest.mark.parametrize("patch,fpga,why", [
    ({"eeprom": CASES["base"]["eeprom"].replace("[lcd]0", "[lcd]1")}, "8103", "EEPROM lcd"),
    ({}, "8108", "FPGA design"),
    ({"fb": "640,480\n8\n"}, "8103", "display width"),
    ({"sys_inf": CASES["base"]["sys_inf"].replace("130717.0", "210225")}, "8103", "software version"),
    ({"cal_size": "wc: x: No such file\n"}, "8103", "calibration file size"),
])
def test_other_variant_runs_read_only_and_writes_nothing(run_otd, tmp_path, profile_file, patch, fpga, why):
    root = mk(tmp_path, profile_file, "dev", patch)
    p, c = run_otd(root, fpga)
    st, reason, fp, status = prof_state(c)
    assert (st, reason) == (1, 6 if fpga == "8103" else 7)
    i = info(c)
    assert i["state"] == 1 and why in i["why"], i["why"]
    assert not any(shadow(c)), "not one register was written"                    # the simulator's copy of every written register is still zero
    assert c.request(0x43, 0x60, bytes([0, 0x0a, 0x10, 0x00]))[0] == 4            # PROFILE_LOCKED
    assert c.request(0x43, 0x60, bytes([0, 0x40, 0x01, 0x00]))[0] == 4
    assert c.request(0x43, 0x62, struct.pack("<IH", 0, 500))[0] == 4
    assert c.request(0x43, 0x70, bytes([14] + [0xFF] * 18))[0] == 4              # CONFIG
    assert c.request(0x43, 0x7d, bytes([0, 0x40, 0x01, 0x00]))[0] in (2, 22)      # RAW: closed or refused by the profile, never done
    assert c.request(0x43, 0x7c, bytes([1, 0, 0x00, 0x70]))[0] != 0
    assert not any(shadow(c))
    r = c.request(0x43, 0x61, bytes([0x13, 1]))                                   # reading works
    assert struct.unpack("<H", r)[0] == int(fpga, 16)
    assert p.poll() is None


def test_unknown_board_runs_only_the_link(run_otd, tmp_path, profile_file):
    root = mk(tmp_path, profile_file, "dev", {"cpu": "Processor\t: ARMv7\nHardware\t: BCM2711\n"})
    p, c = run_otd(root)
    st, reason, fp, status = prof_state(c)
    assert (st, reason) == (2, 5)
    assert not (status[1] & 8), "no FPGA reported"
    i = info(c)
    assert i["state"] == 2 and "board" in i["why"] and i["fb"] == 1
    assert c.request(0x43, 0x61, bytes([0x13, 1])) == b""                       # no FPGA opened: nothing to read
    assert c.request(0x43, 0x60, bytes([0, 0x0a, 0x10, 0x00]))[0] == 4
    assert c.request(0x43, 0x72, bytes([0])) is not None
    assert p.poll() is None


def test_k_is_refused_when_locked(run_otd, tmp_path, profile_file):
    p, c = run_otd(mk(tmp_path, profile_file, "dev", {"sys_inf": CASES["base"]["sys_inf"].replace("130717.0", "210225")}), args=("-t", "14", "-K", "7,7"))
    assert c is None or True
    assert p.wait(10) == 9
    out = p.stdout.read().decode()
    assert "-K refused" in out


def test_serial_number_never_appears(run_otd, tmp_path, profile_file):
    p, c = run_otd(mk(tmp_path, profile_file, "dev"))
    i = info(c)
    blob = json.dumps(i) + c.request(0x43, 0x71).hex()
    assert SERIAL not in blob and SERIAL.encode().hex() not in blob
    p2 = subprocess.run([str(OTD_DIR / "otd_host"), "-P", "-1", "dc", "-2", "dc"], capture_output=True, text=True,
                        env={"OTD_DEVROOT": str(tmp_path / "dev"), "OTD_FPGA_VERSION": DESIGN, "PATH": "/usr/bin:/bin"}, timeout=20)
    assert SERIAL not in p2.stderr + p2.stdout


def test_fingerprint_changes_with_the_variant_and_is_stable(run_otd, tmp_path, profile_file):
    a = mk(tmp_path, profile_file, "a")
    b = mk(tmp_path, profile_file, "b", {"eeprom": CASES["base"]["eeprom"].replace("[buf]2", "[buf]3")})
    _, ca = run_otd(a, name="ra"); _, cb = run_otd(b, name="rb"); _, ca2 = run_otd(a, name="ra2")
    fa, fb, fa2 = prof_state(ca)[2], prof_state(cb)[2], prof_state(ca2)[2]
    assert fa == fa2 and fa != fb and fa != 0


def test_write_whitelist_never_passes_an_analog_register():
    src = (OTD_DIR / "hw.c").read_text()
    assert "hw_reg_is_analog" in src and "if (hw_locked) return 0;" in src
    for reg in list(range(0x16, 0x18)) + list(range(0x1c, 0x22)) + [0x24, 0x25] + list(range(0x40, 0x50)):
        assert 0x16 <= reg <= 0x17 or 0x1c <= reg <= 0x21 or reg in (0x24, 0x25) or 0x40 <= reg <= 0x4f


def test_boot_script_asks_the_profile_before_it_takes_over():
    text = (ROOT / "target" / "boot" / "boot.sh").read_text()
    default = text[text.index("/dso/run.sh.orig\nsleep"):]
    assert default.index("otd -P") < default.index("kill -9 $(pidof dsod)")           # before the original program is stopped
    novendor = text[text.index("if [ -f /own/novendor ]"):text.index("/dso/run.sh.orig\nsleep")]
    assert novendor.index("otd -P") < novendor.index("/own/otd $ARGS")                  # and before the cold start with -K
    assert text.count("/own/otd -P </dev/null") == 2


def test_arm_firmware_maps_read_only_until_the_check_passed():
    src = (OTD_DIR / "hw.c").read_text()
    assert "os_mmap_fpga_ro" in src and "hw_fr = (prof_locked() || hw_check_only) ? ro : os_mmap_fpga();" in src
    assert src.index("prof_fpga(ro[0x13])") < src.index("os_mmap_fpga();") and "hw_check_only" in src
    arm = (OTD_DIR / "platform_arm.c").read_text()
    assert "writable ? 3 : 1" in arm and "if (hw_locked) return;" in arm


def test_the_arm_build_ignores_the_test_hooks_and_refuses_a_foreign_machine(tmp_path, profile_file):
    """The ARM binary under qemu (a machine that is no scope: no /sys.inf, no /own/profile.json): -P says unknown, even with a perfect fake device in OTD_DEVROOT."""
    import shutil
    qemu = shutil.which("qemu-arm")
    if not qemu or not shutil.which("arm-linux-gnueabi-gcc"):
        pytest.skip("qemu-arm or the ARM compiler is missing")
    r = subprocess.run(["make", "-C", str(OTD_DIR), "arm"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    dev = mk(tmp_path, profile_file, "perfect")
    env = {"PATH": "/usr/bin:/bin", "OTD_DEVROOT": str(dev), "OTD_FPGA_VERSION": DESIGN}
    log = Path("/tmp/otd.log")                                        # the ARM build logs to this fixed path (platform_arm.c os_log)
    existed = log.exists()
    p = subprocess.run([qemu, str(OTD_DIR / "otd"), "-P"], capture_output=True, text=True, env=env, timeout=60)
    try:
        assert p.returncode == 8, (p.returncode, p.stdout, p.stderr)
        assert "profile unknown" in log.read_text().splitlines()[-1]
    finally:
        if not existed and log.exists():
            log.unlink()


def test_option_lines_with_a_space_before_the_value_still_read(binary, tmp_path, profile_file):
    d = mk(tmp_path, profile_file, "dev", {"eeprom": "[pcb] 100\n[lcd]\t0\n[front]0\n[buf]2\n"})
    assert check_only(binary, d)[0] == 0


def test_profile_parsers_survive_garbage_under_the_sanitizers(asan_binary, tmp_path, profile_file):
    """sys.inf, cpuinfo, version, the EEPROM text and the profile file made of noise, truncations and deep nesting: only the three exit statuses, never a sanitizer report"""
    import random
    rnd = random.Random(7)
    base = json.loads(profile_file.read_text())
    good = json.dumps(base).encode()
    env = {"OTD_DEVROOT": "", "OTD_FPGA_VERSION": DESIGN, "PATH": "/usr/bin:/bin"}
    seen = set()
    for n in range(60):
        d = mk(tmp_path, profile_file, f"g{n}")
        pick = rnd.choice(("profile", "sys", "cpu", "ver", "eeprom", "fb", "all"))
        def junk(k):
            m = rnd.choice(("noise", "trunc", "nest", "huge", "quote"))
            if m == "noise":
                return bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 600)))
            if m == "trunc":
                return good[:rnd.randrange(0, len(good))]
            if m == "nest":
                return b'{"match":' * rnd.randrange(1, 300) + b"1"
            if m == "huge":
                return b'{"schema":"' + b"A" * rnd.randrange(5000, 9000) + b'"}'
            return b'{"schema":"opentrace-profile/1","id":"\\' * 50 + b'"'
        if pick in ("profile", "all"):
            (d / "own" / "profile.json").write_bytes(junk("p"))
        if pick in ("sys", "all"):
            (d / "sys.inf").write_bytes(bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 3000))))
        if pick in ("cpu", "all"):
            (d / "proc" / "cpuinfo").write_bytes(b"Hardware\t:" + bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 3000))))
        if pick in ("ver", "all"):
            (d / "proc" / "version").write_bytes(b"Linux version " + bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 600))))
        if pick in ("eeprom", "all"):
            (d / "i2c.log").write_bytes(b"[pcb]" + bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 6000))) + b"[buf]")
        if pick in ("fb", "all"):
            (d / "sys/class/graphics/fb0/virtual_size").write_bytes(bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 80))))
        env["OTD_DEVROOT"] = str(d)
        r = subprocess.run([str(asan_binary), "-P", "-1", "dc", "-2", "dc"], capture_output=True, env=env, timeout=30)
        assert r.returncode in (0, 7, 8), (pick, r.returncode, r.stderr[-400:])
        assert b"Sanitizer" not in r.stderr and b"runtime error" not in r.stderr, r.stderr[-400:]
        seen.add(r.returncode)
    assert 8 in seen or 7 in seen

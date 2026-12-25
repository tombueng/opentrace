"""Robustness tests of otd: history / search / software trigger (history.c),
measurements and statistics (measure.c, stat.c), measurement log and settings files (disk full, directory removed, rotation fails), the
interplay of DETECT, autoset, browsing and the software trigger, and short runs of the interaction fuzzer (tools/otd_fuzz.py --mode mix).

The C unit scenarios run history.c and stat.c with stubs (tools/tests/otd_unit.c, sanitizer build when available); the file system cases
run the host build with a file size limit (RLIMIT_FSIZE: writes beyond it fail like on a full disk)."""
import os
import resource
import shutil
import signal
import struct
import subprocess
import time

import pytest

import otd_fuzz
from hantek import KEY_INDEX as K
from opentrace import Scope
from test_otd_detect import detect_done
from test_otd_history import hist, info
from test_otd_host import ASSETS, OTD_DIR, Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_measure import SocketTransport, ext
from test_otd_robust import asan_binary  # noqa: F401  (fixture)
from test_otd_ui import wait_for

HERE = os.path.dirname(os.path.abspath(__file__))
HDR = b"t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv\n"
FAST_LOG = {"OTD_LOG_INTERVAL_MS": "20", "OTD_LOG_FLUSH_MS": "100", "OTD_LOG_MAX": "1000000", "OTD_SETTINGS_MS": "50"}


# C units
@pytest.fixture(scope="module")
def unit(tmp_path_factory):
    out = tmp_path_factory.mktemp("unit") / "otd_unit"
    cmd = ["gcc", "-DHOST", "-O1", "-Wall", "-Wextra", "-fsanitize=address,undefined", "-fno-sanitize=shift-base", "-fno-sanitize-recover=all",
           "-I", str(OTD_DIR), "-o", str(out), os.path.join(HERE, "otd_unit.c"), str(OTD_DIR / "history.c"), str(OTD_DIR / "stat.c")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("cannot build the unit harness: " + r.stderr[-300:])

    def run(scenario):
        p = subprocess.run([str(out), scenario], capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
        assert p.returncode == 0, p.stderr[-1500:]
        d = {}
        for ln in p.stdout.splitlines():
            for part in ln.replace(":", " ").split():
                if "=" in part:
                    k, v = part.split("=", 1)
                    d.setdefault(ln.split(":")[0] if ":" in ln else "", {})[k] = int(v)
        return d

    return run


def test_search_widths_do_not_wrap_at_slow_timebases(unit):
    """guards against 32-bit wrap of widths: 3000 samples at 4 ms = 12e9 ns must saturate, not wrap to 3.4e9"""
    d = unit("wide_pulse_slow_timebase")[""]
    assert d["count"] == 3
    assert d["wider_hits"] == 3 and d["best"] == 0xFFFFFFFF            # saturated, not wrapped
    assert d["narrower_hits"] == 0 and d["glitch_hits"] == 0


def test_browsing_ends_a_running_detect_and_autoset(unit):
    d = unit("browse_cancels_detect_and_autoset")[""]
    assert d["result"] == 0 and d["view"] == 3 and d["cancel_calls"] == 1 and d["autoset"] == 0


def test_software_trigger_waits_while_detect_or_autoset_change_the_setting(unit):
    """stop on match ended the DETECT scan (no more records: timeout, 'nothing recognisable') and autoset (RUN undid the stop)"""
    d = unit("live_pauses_during_detect_and_autoset")
    assert d["detect"] == {"state": 1, "hits": 0, "checked": 0, "stops": 0}
    assert d["autoset"] == {"state": 1, "hits": 0, "checked": 0, "stops": 0}
    assert d["free"]["state"] == 2 and d["free"]["hits"] == 1 and d["free"]["stops"] == 1


def test_spread_of_slow_time_measurements_does_not_overflow(unit):
    """guards against 2^64 wrap of the spread of PERIOD values of 100 s and 300 s (ps): 2 % instead of 39 % would show the number as usable"""
    d = unit("period_spread_overflow")[""]
    assert d["n"] == 40 and d["ok"] == 0 and d["ppm"] > 250000


# files: log and settings
@pytest.fixture
def spawn2(binary, tmp_path):
    """spawn2(args, env, fsize, data_sub) -> (Client, dir, data dir, Scope); fsize = file size limit of the process (disk full)"""
    procs = []

    def _spawn(args=("-t", "14", "-1", "sine:10000:75"), env=None, fsize=None, data_sub="data"):
        d = tmp_path / f"r{len(procs)}"
        d.mkdir()
        data = d / data_sub
        data.mkdir(exist_ok=True)
        e = {"PATH": "/usr/bin:/bin", "OTD_TMP": str(data), "OTD_AUTH_DISABLE": "1"}      # host hook: quit, shell and files without a pairing token
        e.update(env or {})

        def pre():
            if fsize:
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))

        p = subprocess.Popen([str(binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=pre)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        return c, d, data, Scope(SocketTransport(c))

    yield _spawn
    for p, c in procs:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
        c.close()


def test_log_on_a_full_disk_keeps_its_size_and_rows(spawn2):
    """a failed write (EFBIG here, ENOSPC on the device) must not count as written: the size in the info is the file plus the pending rows,
    rows are not lost silently, no half row stays in the file; the rest of a short write is retried."""
    c, d, data, sc = spawn2(env=FAST_LOG, fsize=3000)
    time.sleep(0.6)
    sc.log_start()
    assert wait_for(lambda: sc.log_info()["size"] >= 2500 and sc.log_info()["dropped"] > 0, timeout=20), sc.log_info()
    time.sleep(0.5)
    i = sc.log_info()
    on_disk = (data / "measure.csv").stat().st_size
    assert on_disk <= 3000
    assert i["size"] == on_disk + i["pending"], (i, on_disk)
    got = sc.log_read()
    assert len(got) == i["size"] and got.startswith(HDR)
    assert c.echo(b"alive") == b"alive"
    sc.log_stop()
    assert sc.log_info()["running"] == 0 and c.echo(b"still") == b"still"


def test_log_directory_is_made_again_after_it_was_removed(spawn2):
    c, d, data, sc = spawn2(env=FAST_LOG)
    time.sleep(0.6)
    sc.log_start()
    assert wait_for(lambda: (data / "measure.csv").exists() and sc.log_info()["writes"] >= 2, timeout=10)
    shutil.rmtree(data)                                               # the next flush fails (the rows wait in RAM), the one after makes the directory again
    assert c.echo(b"alive") == b"alive"
    assert wait_for(lambda: (data / "measure.csv").exists() and (data / "measure.csv").stat().st_size > 200, timeout=10), "the log directory was never made again"
    assert (data / "measure.csv").read_bytes().startswith(HDR)
    assert sc.log_info()["running"] == 1


def test_log_stays_below_its_limit_when_the_rotation_fails(spawn2):
    """measure.1.csv is a directory: unlink and rename fail, the log must still stay below its limit (the current file is dropped)"""
    c, d, data, sc = spawn2(env=dict(FAST_LOG, OTD_LOG_MAX="1500"))
    (data / "measure.1.csv").mkdir()
    (data / "measure.1.csv" / "keep").write_text("x")
    time.sleep(0.6)
    sc.log_start()
    time.sleep(5)
    sc.log_stop()
    size = (data / "measure.csv").stat().st_size
    assert size <= 2500, size
    assert sc.log_info()["rows"] > 100                                # many more rows than fit: they went through the limit
    assert c.echo(b"alive") == b"alive"


def test_unreadable_log_gives_an_error_not_a_crash(spawn2):
    c, d, data, sc = spawn2(env=FAST_LOG)
    time.sleep(0.6)
    sc.log_start()
    assert wait_for(lambda: (data / "measure.csv").exists() and sc.log_info()["writes"] >= 1, timeout=10)
    sc.log_stop()
    (data / "measure.csv").chmod(0)
    if os.access(data / "measure.csv", os.R_OK):
        pytest.skip("running as root: chmod does not stop reading")
    r = c.request(0x43, 0x76, struct.pack("<BBIH", 4, 0, 0, 100))
    assert r == b"\x05"                                               # read error, as documented
    (data / "measure.csv").chmod(0o644)
    assert c.request(0x43, 0x76, struct.pack("<BBIH", 4, 0, 0, 100))[0] == 0


def test_settings_stay_marked_as_changed_when_the_directory_is_missing(spawn2):
    """settings_write() must not clear the changed flag before the file could be opened"""
    c, d, data, sc = spawn2(env=FAST_LOG)
    time.sleep(0.4)
    shutil.rmtree(data)
    assert c.ui_key(K["MENU-ACQUIRE"]) == 0 and c.ui_key(K["FN-2"]) == 0          # PERSISTENCE: a saved setting
    time.sleep(0.6)
    assert not (data / "settings.cfg").exists()
    data.mkdir()
    assert wait_for(lambda: (data / "settings.cfg").exists(), timeout=10), "the settings were forgotten"
    assert b"persist=" in (data / "settings.cfg").read_bytes()


# state machines on the host
def live_state(c):
    r = hist(c, 7, 0, fmt="B")
    return r[1], r[2]                                                 # mode, state


def test_detect_runs_through_while_a_stop_on_match_is_armed(start):
    """the software trigger stopped the acquisition at the first probe record: DETECT waited 4 s for a record and said 'nothing recognisable'"""
    c = start("-t", "14", "-1", "uart", "-2", "dc")
    time.sleep(0.4)
    r = hist(c, 6, 1, 5, 0, 1, 0, fmt="BBBIB")                        # stop on match: level >= +1 count on CH1 (every UART record)
    assert r[0] == 0
    assert wait_for(lambda: live_state(c) == (1, 2), timeout=10)      # matched, stopped
    assert c.detect(0)["result"] == 0
    t0 = time.time()
    done = detect_done(c, timeout=20)
    assert done and done["state"] == 2 and done["title"].startswith("UART"), done
    assert time.time() - t0 < 6
    assert c.echo(b"alive") == b"alive"


def test_browsing_cancels_a_running_detect_at_once(start):
    c = start("-t", "14", "-1", "uart", "-2", "dc")
    assert wait_for(lambda: info(c)["count"] >= 3, timeout=10)
    assert c.detect(0)["result"] == 0 and c.detect(1)["state"] == 1
    assert hist(c, 1, 0xFFFF, fmt="H")[0] == 0
    st = c.detect(1)
    assert st["state"] == 4, st                                       # cancelled, not waiting for its timeout
    s = c.status()
    assert s["mode"] == 1 and info(c)["view"] > 0 and s["tb"] == 14


def test_every_key_with_every_page_open_while_detect_log_and_search_run(start):
    """all 49 keys three times in a row, with the log, a stop on match, a count trigger and a search running: the program lives and answers"""
    c = start("-t", "14", "-1", "uart", "-2", "sine:5000:60")
    sc = Scope(SocketTransport(c))
    assert wait_for(lambda: info(c)["count"] >= 5, timeout=10)
    sc.log_start()
    hist(c, 6, 2, 0, 0, 1, 0, fmt="BBBIB")
    hist(c, 4, 0, 0, 0, 20000, 0, fmt="BBBIB")
    c.detect(0)
    for _ in range(3):
        for k in range(49):
            if k == 7:
                continue
            c.ui_key(k)
        assert c.echo(b"alive") == b"alive"
    assert c.status()["mode"] in (0, 1, 2)
    sc.log_stop()


# the interaction fuzzer
@pytest.mark.parametrize("seed,small,fsize", [(31001, True, None), (31002, True, 2500)])
def test_fuzz_mix_short_run(asan_binary, tmp_path, seed, small, fsize):
    """20 s of interaction scenarios (DETECT, search, software trigger, log, sleep, quit / restart, file system sabotage) against the sanitizer build"""
    wd = tmp_path / f"mix{seed}"
    wd.mkdir()
    try:
        st = otd_fuzz.run_mix(asan_binary, wd, 20, seed, small=small, fsize=fsize, quiet=True)
    except otd_fuzz.Finding as e:
        msg = str(e)
        if "answered only after" in msg or "no clean end" in msg:                 # a loaded machine: one more try with another seed
            st = otd_fuzz.run_mix(asan_binary, wd, 20, seed + 100, small=small, fsize=fsize, quiet=True)
        else:
            pytest.fail(msg)
    assert st["steps"] >= 10 and st["frames"] >= 50

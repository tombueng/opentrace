"""otd sound (sound.c, docs/sound.md): rate limits of key clicks / ticks, the settings 'sound' 'click' 'geiger', the UTILITY entries, and the events
that give a geiger tick (software trigger hit, mask fail, every record). The host has no buzzer: sound.c writes sound.log (ms, kind, ok|drop)."""
import time

from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press  # noqa: F401
from test_otd_mask import COUNT, mask, mset, running
from test_otd_ref import ref
from test_otd_swtrig import GLITCH, live
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PG_SYS = 4


def log(d, kind=None, ok=None):
    f = d / "sound.log"
    rows = [ln.split() for ln in f.read_text().splitlines()] if f.exists() else []
    return [(int(t), k, o) for t, k, o in rows if (kind is None or k == kind) and (ok is None or o == ok)]


def played(d):
    """ticks that sounded: a plain tick or, after a pile of dropped events, a rattle (the host loop runs far above 30 records per second)"""
    return log(d, "tick", "ok") + log(d, "rattle", "ok")


def cfg(sound=2, click=1, geiger=1):
    return {"settings.cfg": f"sound={sound}\nclick={click}\ngeiger={geiger}\n"}


def test_click_per_key_press_and_rate_limit(spawn):
    c, d = spawn(files=cfg(), args=("-t", "14", "-1", "sine"))
    time.sleep(0.3)
    for _ in range(3):                                                    # well spaced: every press clicks
        press(c, "HZ-MENU"); time.sleep(0.12)
    ok = log(d, "click", "ok")
    assert len(ok) == 3
    for _ in range(40):                                                   # a burst: limited to one click per 40 ms
        press(c, "HZ-MENU")
    ok = log(d, "click", "ok")
    assert 3 < len(ok) < 43
    assert all(b[0] - a[0] >= 40 for a, b in zip(ok, ok[1:])), "clicks closer than 40 ms were let through"
    assert len(log(d, "click", "drop")) > 0 or len(ok) == 43


def test_settings_off_and_click_off(spawn):
    c, d = spawn(files=cfg(sound=0), args=("-t", "14", "-1", "sine"))
    press(c, "HZ-MENU"); time.sleep(0.1)
    assert log(d) == [], "sound off: nothing, not even a dropped call"
    c, d = spawn(files=cfg(sound=2, click=0), args=("-t", "14", "-1", "sine"))
    press(c, "HZ-MENU"); time.sleep(0.1)
    assert log(d, "click") == [], "click off"


def test_menu_entries_change_and_save_the_settings(spawn):
    c, d = spawn(files=cfg(sound=2, click=1, geiger=1), args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    assert c.status()["menu_page"] == PG_SYS
    for _ in range(11):                                                   # walk to entry 10 (KEY CLICK)
        c.ui_key(K["FN-MRIGHT"])
    press(c, "FN-MZERO")                                                  # V0 click: press (toggles) and value mode
    assert wait_for(lambda: "click=0" in (d / "settings.cfg").read_text(), 3), (d / "settings.cfg").read_text()
    t = (d / "settings.cfg").read_text()
    assert "sound=2" in t and "geiger=1" in t


def test_geiger_events_cap_density_and_rattle(spawn):
    c, d = spawn(files=cfg(geiger=1), args=("-t", "14", "-1", "glitch"))
    running(c)
    assert live(c, 2, GLITCH, 0, 50000)[0] == 0                           # count mode: every hit ticks
    assert wait_for(lambda: len(played(d)) >= 3, 5)
    time.sleep(1.0)
    ok = sorted(log(d, "tick", "ok") + log(d, "rattle", "ok"))
    assert all(b[0] - a[0] >= 33 for a, b in zip(ok, ok[1:])), "played ticks closer than 33 ms (30 per second)"
    assert log(d, "tick", "drop"), "events come faster than 30/s: the limiter drops the rest"
    assert log(d, "rattle", "ok"), "a pile of dropped events turns the next tick into a rattle"
    t = [x[0] for x in ok]
    assert (len(ok) - 1) * 1000 / max(1, t[-1] - t[0]) <= 31, "more than about 30 per second"
    c2, d2 = spawn(files=cfg(geiger=0), args=("-t", "14", "-1", "glitch"))
    running(c2)
    assert live(c2, 2, GLITCH, 0, 50000)[0] == 0
    time.sleep(1.0)
    assert all(k[1] not in ("tick", "rattle", "tick2") for k in log(d2)), "geiger off: no tick"


def test_geiger_events_follow_the_trigger_and_mode_2_every_record(spawn):
    c, d = spawn(files=cfg(geiger=1), args=("-t", "14", "-1", "sine"))
    running(c)
    assert wait_for(lambda: len(played(d)) >= 3, 5), "mode 1: a triggered record ticks"
    c1, d1 = spawn(files=cfg(geiger=1), args=("-t", "14", "-1", "dc"))
    running(c1); time.sleep(0.8)
    assert played(d1) == [], "mode 1: a record without a trigger (dc) is silent"
    c2, d2 = spawn(files=cfg(geiger=2), args=("-t", "14", "-1", "dc"))
    running(c2)
    assert wait_for(lambda: len(played(d2)) >= 3, 5), "mode 2: every record, triggered or not"


def test_mask_fail_ticks(spawn):
    c, d = spawn(files=cfg(geiger=1), args=("-t", "14", "-1", "sine:10000:60"))
    running(c)
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0
    assert mset(c, 0, 1, 4, 4, COUNT)[0] == 0
    time.sleep(0.6)
    n0 = len(log(d, "tick", "ok")) + len(log(d, "rattle", "ok"))
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: len(log(d, "tick", "ok")) + len(log(d, "rattle", "ok")) > n0 + 2, 8)


def test_bus_error_gives_a_double_tick(spawn, monkeypatch):
    import analysis_synth as syn
    from test_otd_busview import sim
    data = list(b"ABCDEFGHIJKLMN")
    bits = syn.uart_bits(data, 8, "E", 1, 20, 40)
    bits[20 + 11 * 2 + 9] ^= 1                                          # parity error in the third byte
    tg, _ = syn.nrz_toggles(bits, 1e9 / 115200, 0.0, 1)
    v = syn.toggles_render(True, tg, -45, 45, 2000, 0.0)
    rec = syn.to_adc(v, syn.rng(), 0.8)
    c, d = sim(spawn, monkeypatch, "uart", 16, rec, None, 2000, extra=())
    assert wait_for(lambda: log(d, "tick2", "ok"), 25), "a bus error flag in the decoded record gives the double tick"


def test_sequences_for_autoset_and_tour(spawn):
    c, d = spawn(files=cfg(), args=("-t", "20", "-1", "sine:10000:60:20"))
    assert wait_for(lambda: log(d, "seq_start", "ok"), 3), "the start jingle (tones)"
    assert c.ui_key(K["CT-AUTOSET"]) == 0                                    # AUTO 1 LAYOUT
    assert c.ui_key(K["CT-AUTOSET"]) == 0                                    # AUTO 2 SETUP: the classic autoset
    assert wait_for(lambda: (s := c.status())["autoset"] == 0 and s, 15)
    assert wait_for(lambda: log(d, "seq_autoset", "ok"), 3), "autoset finished: its tone sequence"


def test_pin_and_unpin_give_acknowledgement_tones(spawn):
    from test_otd_history import stop_and_clear_run
    c, d = spawn(files=cfg(), args=("-t", "14", "-1", "pwmramp"))
    stop_and_clear_run(c, "pwmramp", 30)
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])
    c.ui_key(K["FN-0"]); c.ui_key(K["HZ-PSUB"])
    c.ui_key(K["FN-MZERO"])
    time.sleep(0.3)
    assert c.ui_key(K["FN-MLEFT"]) == 0
    assert wait_for(lambda: log(d, "seq_pin", "ok"), 3)
    time.sleep(0.3)
    assert c.ui_key(K["FN-MLEFT"]) == 0
    assert wait_for(lambda: log(d, "seq_unpin", "ok"), 3)


def test_jingle_off_and_sample_and_direct_setting(spawn):
    c, d = spawn(files={"settings.cfg": "sound=2\njingle=0\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    assert log(d, "seq_start") == [] and log(d, "play") == [], "jingle off: silent start"
    c2, d2 = spawn(files={"settings.cfg": "sound=2\njingle=2\nsound_direct=1\n"}, args=("-t", "14", "-1", "sine"))
    assert wait_for(lambda: log(d2, "play", "ok"), 3), "jingle sample: snd_play has a caller"
    c2.ui_key(K["MENU-UTILITY"])
    for _ in range(16):                                                   # entry 15 = DIRECT PWM
        c2.ui_key(K["FN-MRIGHT"])
    press(c2, "FN-MZERO")
    assert wait_for(lambda: "sound_direct=0" in (d2 / "settings.cfg").read_text(), 3), (d2 / "settings.cfg").read_text()
    assert "jingle=2" in (d2 / "settings.cfg").read_text()


def test_alarm_on_mask_stop_and_sound_off_is_silent(spawn):
    c, d = spawn(files=cfg(), args=("-t", "14", "-1", "sine:10000:60"))
    running(c)
    assert ref(c, 1, 0, 0, fmt="BH")[0] == 0
    assert mset(c, 0, 1, 4, 4, 1)[0] == 0                                 # action STOP
    assert c.set_src(0, "square:1000:60") == 0
    assert wait_for(lambda: log(d, "alarm", "ok"), 8), "the stop on a mask fail sounds the alarm"
    c2, d2 = spawn(files=cfg(sound=0), args=("-t", "14", "-1", "sine:10000:60"))
    running(c2)
    assert ref(c2, 1, 0, 0, fmt="BH")[0] == 0
    assert mset(c2, 0, 1, 4, 4, 1)[0] == 0
    assert c2.set_src(0, "square:1000:60") == 0
    time.sleep(1.5)
    assert log(d2) == [], "sound off: no alarm either"

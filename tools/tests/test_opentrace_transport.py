"""Simulator and transports (no hardware)."""
import numpy as np
import pytest

from opentrace import _tb
from opentrace.sources import SOURCES, make_source, parse_opts
from opentrace.transport import OwndTransport, SimTransport, Transport

try:
    import tbtrig
except Exception:                       # pyusb missing
    tbtrig = None


def sim(source="sine", tb=14, slope=0, auto=True, level=0, **kw):
    t = SimTransport(source, **kw)
    t.write_regs(_tb.config_sequence(tb, slope, auto, level))
    return t


@pytest.mark.parametrize("idx", range(9, 23))
def test_sample_period_matches_tbtrig(idx):
    t = sim(tb=idx)
    assert t.period_ns == _tb.sample_period_ns(idx)
    if tbtrig:
        assert t.period_ns == tbtrig.sample_period_ns(idx)


@pytest.mark.skipif(tbtrig is None, reason="tbtrig not importable")
def test_config_sequence_equals_tbtrig_configure(monkeypatch):
    seen = []
    monkeypatch.setattr(tbtrig, "write_regs", lambda dso, items: seen.append(list(items)))
    for idx, slope, auto, level in ((12, 0, True, None), (16, 1, False, -40), (22, 0, True, 17.5)):
        seen.clear()
        tbtrig.configure(None, idx, slope, auto, level)
        assert _tb.config_sequence(idx, slope, auto, level) == seen[0]


def test_record_format_and_trigger_index():
    t = sim("sine", tb=13, level=0, noise=0.0, spike_rate=0, freq=5e3)
    info, a, b = t.acquire()
    assert a.dtype == np.int8 and a.shape == (4064,) and b.shape == (4064,)
    assert info["ok"] and info["status"] & 0x40
    assert a[2021] <= a[2022] and abs(int(a[2022])) <= 3
    assert _tb.TRIGGER_INDEX == 2022


@pytest.mark.parametrize("level", [-30, 0, 25])
def test_rising_level(level):
    t = sim("sine", tb=13, level=level, noise=0.0, spike_rate=0, freq=5e3)
    _, a, _ = t.acquire()
    assert a[2021] <= a[2022] and abs(int(a[2022]) - level) <= 3


def test_falling_slope():
    t = sim("sine", tb=13, slope=1, level=10, noise=0.0, spike_rate=0, freq=5e3)
    _, a, _ = t.acquire()
    assert a[2021] >= a[2022] and abs(int(a[2022]) - 10) <= 3


def test_noise_is_about_plus_minus_two():
    t = sim("dc", level=0, spike_rate=0)
    _, a, b = t.acquire()
    assert np.abs(b.astype(int)).max() <= 5 and 0.4 < b.std() < 1.4


def test_rare_spikes():
    rates = []
    for seed in range(20):
        t = sim("dc", seed=seed)
        _, a, _ = t.acquire()
        rates.append(int((np.abs(a.astype(int) - 30) > 15).sum()))
    assert 0 < sum(rates) < 20 * 4           # present, but rare (default about one per two records)
    assert max(rates) <= 4


def test_normal_mode_timeout_and_auto_forced():
    t = sim("sine", auto=False, level=100)
    info, a, b = t.acquire(timeout_ms=200)
    assert not info["ok"] and a is None
    t = sim("sine", auto=True, level=100)
    info, a, b = t.acquire()
    assert info["ok"] and not info["status"] & 0x40 and info["forced"]


def test_dead_time_between_records():
    t = sim("sine")
    t.acquire()
    t1 = t.now_ns
    t.acquire()
    assert t.now_ns - t1 >= 10e6


def test_seed_reproducible_and_different():
    a = sim("sine", seed=3).acquire()[1]
    b = sim("sine", seed=3).acquire()[1]
    c = sim("sine", seed=4).acquire()[1]
    assert (a == b).all() and not (a == c).all()


def test_register_whitelist_and_read_refusal():
    t = SimTransport("sine")
    with pytest.raises(IOError):
        t.write_regs([(0x16, 1)])
    with pytest.raises(IOError):
        t.write_regs([(0x40, 1)])
    with pytest.raises(IOError):
        t.read_regs(0, 2)
    t.write_regs([(0x2e, 0)])
    assert t.read_regs(0x2e, 1) == [0]


def test_shell():
    assert SimTransport("dc").shell("echo hi") == "hi\n"
    assert "not available" in SimTransport("dc").shell("rm -rf /")


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_every_source_acquires(name):
    t = SimTransport(name)
    t.write_regs(_tb.config_sequence(13, 1, True, 20))
    info, a, b = t.acquire()
    assert info["ok"] and a.shape == (4064,)
    if name not in ("dc",):
        assert int(a.max()) - int(a.min()) > 20
    src = make_source(name)
    assert src.describe()["source"] == name


def test_two_channel_sources():
    for name in ("i2c", "spi"):
        t = sim(name, tb=12, slope=1, level=30)
        _, a, b = t.acquire()
        assert int(a.max()) - int(a.min()) > 30 and int(b.max()) - int(b.min()) > 30
    t = sim("can", tb=12, slope=1, level=15, differential=True)
    _, a, b = t.acquire()
    assert a.max() > 15 and b.min() < -15
    t = sim("sine", source2="square", tb=13)
    _, a, b = t.acquire()
    assert int(b.max()) - int(b.min()) > 60


def test_source_options_validated():
    with pytest.raises(ValueError):
        make_source("sine", frequency=1)
    with pytest.raises(ValueError):
        make_source("nosuch")
    assert parse_opts(["freq=1e3", "text=Hi", "n=3"]) == {"freq": 1000.0, "text": "Hi", "n": 3}
    t = SimTransport("sine")
    t.set_source(freq=2e3)
    assert t.source.p["freq"] == 2e3


def test_framed_sources_arm_in_idle_and_trigger_on_frame_start():
    t = sim("uart", tb=14, slope=1, level=30, seed=5)
    for _ in range(5):
        info, a, _ = t.acquire()
        assert info["status"] & 0x40
        assert a[:1900].min() > 40              # idle before the start bit
        assert a[2022] < 40 and a[2000] > 40


def test_abstract_transport_cannot_be_instantiated():
    with pytest.raises(TypeError):
        Transport()


def test_ownd_transport_is_lazy_and_delegates(monkeypatch):
    t = OwndTransport()
    assert t.dso is None and t._mods is None             # nothing opened, nothing imported
    pytest.importorskip("usb")
    import ownd_client
    import tbtrig as tb
    calls = []
    monkeypatch.setattr(tb, "write_regs", lambda d, items: calls.append(("w", d, items)))
    monkeypatch.setattr(tb, "read_regs", lambda d, f, c: calls.append(("r", f, c)) or [1, 2])
    monkeypatch.setattr(tb, "acquire", lambda d, delay_us=0, timeout_ms=0: calls.append(("a", delay_us, timeout_ms)) or ({"ok": True}, 1, 2))
    monkeypatch.setattr(ownd_client, "shell", lambda d, c: "out:" + c)
    fake = object()
    t = OwndTransport(dso=fake)
    t.write_regs([(0x2e, 1)])
    assert t.read_regs(0x2e, 2) == [1, 2]
    assert t.acquire(100, 500) == ({"ok": True}, 1, 2)
    assert t.shell("ls") == "out:ls"
    assert calls[0] == ("w", fake, [(0x2e, 1)]) and calls[2] == ("a", 100, 500)

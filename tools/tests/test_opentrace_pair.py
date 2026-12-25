"""The client side of the pairing (tools/opentrace/pairing.py, Scope.pair, tools/ownd_client.shell, `opentrace pair` / `pairings`, the support report without a token):
the token store, the simulated scope, and the real C code of the scope (otd_host, the same frames as USB) through an adapter that looks like the USB connection.
The press of the key at the panel is simulated by the host build (register 0x0e); nothing here touches a real scope."""
import json
import os
import stat
import struct
import threading
import time

import pytest

import hantek
import ownd_client
from opentrace import Scope, diag, pairing
from opentrace.cli import main as cli_main
from opentrace.pairing import PairingError, TokenStore
from opentrace.transport import OwndTransport, ShellNotAuthorized, SimTransport, Transport
from test_diag import FakeDevice, check_schema
from test_otd_host import Client, binary, frame, pytestmark  # noqa: F401  (fixtures)
from test_otd_pair import MATH, spawn  # noqa: F401  (fixture)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "cfg" / "opentrace"
    monkeypatch.setenv("OPENTRACE_CONFIG_DIR", str(d))
    return d


class FakeDSO:
    """what ownd_client needs of hantek.HantekDSO, over the link socket of otd_host: _send / _recv / _flush with the reply cmd check of the real one"""

    def __init__(self, client):
        self.c = client
        self.sent = []

    def _send(self, cmd, data=b"", debug=False):
        self.sent.append((cmd, bytes(data)))
        self.c.s.sendall(frame(0x43 if debug else 0x53, cmd, bytes(data)))        # like HantekDSO: the file read goes with head S

    def _recv(self, cmd, debug=False, timeout=2000):
        want = cmd | 0x80
        while True:
            h, c, p = self.c.recv()
            if c == want:
                return p

    def _flush(self):
        pass

    read_file = hantek.HantekDSO.read_file                                          # the real code over the fake link
    _bulk_in = hantek.HantekDSO._bulk_in


class HostTransport(Transport):
    """Scope transport on otd_host: pair_request goes through ownd_client (the same code as the USB path)"""
    name = "otd-host"

    def __init__(self, dso):
        self.dso = dso

    def write_regs(self, items):
        raise NotImplementedError

    def read_regs(self, first, count):
        raise NotImplementedError

    def acquire(self, delay_us=0, timeout_ms=3000):
        raise NotImplementedError

    def shell(self, command):
        return ownd_client.shell(self.dso, command)

    def pair_request(self, cmd, payload, token=None):
        return ownd_client._request(self.dso, cmd, bytes(payload), retries=1, timeout=3000, token=token)


def press_later(dev, delay=1.0):
    t = threading.Timer(delay, lambda: dev.c.request(0x43, 0x67, struct.pack("<HH", MATH, MATH + 1)))
    t.start()
    return t


# the token store
def test_token_store_is_private_and_atomic(cfg):
    st = TokenStore()
    assert st.load() == {} and st.get("abc") is None
    st.put("0011223344556677", bytes(range(16)), "my label")
    assert st.get("0011223344556677") == bytes(range(16))
    assert stat.S_IMODE(st.path.stat().st_mode) == 0o600 and stat.S_IMODE(cfg.stat().st_mode) == 0o700
    assert json.loads(st.path.read_text())["devices"]["0011223344556677"]["label"] == "my label"
    assert not [p for p in cfg.iterdir() if p.name != "tokens.json"]          # no temporary file is left
    st.put("8899aabbccddeeff", bytes(16), "second")
    assert set(st.load()) == {"0011223344556677", "8899aabbccddeeff"}        # one token per scope
    assert st.delete("0011223344556677") and not st.delete("0011223344556677")
    st.path.write_text("{ broken")
    with pytest.raises(PairingError):                                          # a damaged file is not silently replaced
        st.load()
    assert st.path.read_text() == "{ broken"


def test_labels_are_checked():
    for bad in ("", "x" * 25, "tab\there", "umlaut-ä", "   "):
        with pytest.raises(ValueError):
            pairing.check_label(bad)
    assert pairing.check_label("a" * 24) and len(pairing.default_label()) <= 24 and pairing.check_label(pairing.default_label())


# simulated scope
def test_pair_on_the_simulator_stores_the_token_only_after_the_answer(cfg):
    sc = Scope.sim("sine")
    seen = []
    r = sc.pair("my laptop", progress=lambda s, t: seen.append(s))
    assert r["label"] == "my laptop" and r["devid"] == "53494d5041495200" and seen == [30, 20]
    tok = TokenStore().get(r["devid"])
    assert tok and len(tok) == 16
    ls = sc.pairings()
    assert ls["clients"][0]["label"] == "my laptop" and ls["clients"][0]["this_pc"] and ls["device_time"]
    assert sc.unpair()["revoked"] and TokenStore().get(r["devid"]) is None
    for mode, status in (("deny", pairing.DENIED), ("timeout", pairing.TIMEOUT), ("locked", pairing.LOCKED)):
        tr = SimTransport("sine")
        tr.pair_mode = mode
        with pytest.raises(PairingError) as e:
            Scope(tr).pair("x")
        assert e.value.status == status
        assert TokenStore().get("53494d5041495200") is None                    # nothing stored for a refused question
    with pytest.raises(PairingError) as e:                                     # no token: the list and the revoke say what to do
        Scope.sim("sine").pairings()
    assert "opentrace pair" in str(e.value)


def test_a_wait_that_ends_before_the_answer_stores_nothing(cfg):
    tr = SimTransport("sine")
    with pytest.raises(PairingError) as e:
        Scope(tr).pair("slow", timeout=0.0)
    assert "no answer at the scope in time" in str(e.value) and TokenStore().load() == {}


# the real firmware
def test_pair_and_shell_against_the_firmware(spawn, cfg):
    dev = spawn()
    dso = FakeDSO(dev.c)
    tr = HostTransport(dso)
    sc = Scope(tr)
    with pytest.raises(ownd_client.NotAuthorized) as e:                        # not paired: a clear refusal with the hint, no hang
        ownd_client.shell(dso, "echo hi")
    assert "pair first" in str(e.value) and "opentrace --device pair" in str(e.value)
    with pytest.raises(ShellNotAuthorized):
        OwndTransport.shell(type("T", (), {"_load": lambda s: (None, ownd_client, None), "_dso": lambda s: dso, "shell_token": None})(), "echo hi")
    t = press_later(dev)
    r = sc.pair("py client", timeout=10)
    t.join()
    assert r["devid"] == dev.status(bytes(16))["devid"]
    assert ownd_client.shell(dso, "echo hi; echo there") == "hi\nthere\n"       # the stored token is found and sent
    n = len(dso.sent)
    assert ownd_client.shell(dso, "echo again") == "again\n"
    assert [c for c, _ in dso.sent[n:]] == [0x52]                              # remembered: now one wrapped frame, no probing
    assert dso.sent[-1][1][16] == 0x11 and dso.sent[-1][1][17:] == b"echo again"
    ls = sc.pairings()
    assert [c["label"] for c in ls["clients"]] == ["py client"] and ls["clients"][0]["this_pc"]
    assert dev.info()["count"] == 1
    # an explicit token ("#<hex>\n<command>", what --shell-token gives) works without the store
    tok = TokenStore().get(r["devid"])
    dso2 = FakeDSO(dev.c)
    assert ownd_client.shell(dso2, f"#{tok.hex()}\necho explicit") == "explicit\n"
    # revoked at the scope (self revoke from another place): the stored token is refused with the hint to pair again
    assert dev.auth(tok, 0x51, bytes([3]))[1] == 0xD1
    dso3 = FakeDSO(dev.c)
    with pytest.raises(ownd_client.NotAuthorized) as e:
        ownd_client.shell(dso3, "echo x")
    assert "pair first" in str(e.value)
    # a scope whose check is off (the test hook of the host build, or ownd): plain, no lookup, no token needed
    off = spawn(auth=False)
    dso4 = FakeDSO(off.c)
    assert ownd_client.shell(dso4, "echo open") == "open\n" and [c for c, _ in dso4.sent] == [0x11]


def test_pair_denied_at_the_scope_and_unpair(spawn, cfg):
    dev = spawn()
    sc = Scope(HostTransport(FakeDSO(dev.c)))
    threading.Timer(1.0, lambda: dev.c.request(0x43, 0x67, struct.pack("<HH", 48, 49))).start()
    with pytest.raises(PairingError) as e:
        sc.pair("will be denied", timeout=10)
    assert e.value.status == pairing.DENIED and "denied at the scope" in str(e.value) and TokenStore().load() == {}
    time.sleep(10.2)                                                           # one question in 10 s
    t = press_later(dev)
    r = sc.pair("second try", timeout=10)
    t.join()
    assert sc.unpair() == {"devid": r["devid"], "revoked": True, "persistent": True}
    assert TokenStore().load() == {} and dev.info()["count"] == 0
    with pytest.raises(ownd_client.NotAuthorized):
        ownd_client.shell(FakeDSO(dev.c), "echo gone")


def test_a_firmware_without_pairing_says_so(cfg):
    class Old(SimTransport):
        def pair_request(self, cmd, payload, token=None):
            return b""                                                        # an old firmware answers an unknown command with an empty reply

    with pytest.raises(PairingError) as e:
        Scope(Old("sine")).pair("x")
    assert "does not know pairing" in str(e.value)


# command line
def test_cli_pair_pairings_and_exit_codes(cfg, capsys):
    assert cli_main(["--sim", "sine", "pair", "--label", "cli test"]) == 0
    out = capsys.readouterr()
    assert "paired: scope 53494d5041495200" in out.out and "blinks the MATH key" in out.err and "tokens.json" in out.out
    assert cli_main(["pairings", "--list"]) == 0
    assert "cli test" in capsys.readouterr().out
    assert cli_main(["--sim", "sine", "pairings", "--list", "--json"]) == 0
    raw = capsys.readouterr().out
    j = json.loads(raw)
    assert j["local"][0]["label"] == "cli test" and TokenStore().get("53494d5041495200").hex() not in raw      # no secret in any output
    assert cli_main(["pairings", "--forget", "--device-id", "53494d5041495200"]) == 0
    assert "removed" in capsys.readouterr().out and TokenStore().load() == {}
    assert cli_main(["--sim", "sine", "pairings", "--revoke"]) == 8                  # nothing to revoke with: pairing error, exit code 8
    assert "pair" in capsys.readouterr().err
    assert cli_main(["--sim", "sine", "pair", "--label", "x" * 30]) == 2             # a label that is too long is a usage error


# the support report without a token
class Locked(FakeDevice):
    def shell(self, command):
        self.sent.append(("shell", command))
        if command == "echo sync":                                                # the real transport echoes through the link (0x00), not the shell
            return "sync\n"
        raise ShellNotAuthorized()


def test_diag_degrades_without_a_token():
    dev = Locked()
    r = diag.collect_report(dev, hostnames=[])
    check_schema(r)                                                               # the report is complete and well formed
    d = r["device"]
    assert d["identity"]["kind"] == "otd" and d["processes"]["skipped"] == diag.SKIP_PAIR
    for k in ("uptime", "settings_cfg", "kernel_log", "df"):
        assert d[k]["skipped"] == diag.SKIP_PAIR and not d[k]["ok"], k
    assert sum(1 for s in dev.sent if s[0] == "shell" and s[1] == "ps") == 1       # one refusal ends the shell commands of the run
    assert d["status"]["ok"] and "length" in d["status"]                           # what does not need the shell is there
    assert any("pair for the full report" in n for n in r["notes"])
    rs = {t["name"]: t for t in r["selftest"]}
    assert rs["read_file"]["ok"] is None and rs["read_file"]["detail"] == diag.SKIP_PAIR and rs["echo"]["ok"] is None or rs["echo"]["ok"] in (True, False)
    assert not any(t["ok"] is False and t["name"] == "read_file" for t in r["selftest"])
    assert "markdown" not in r and diag.render_markdown(r)                         # the ticket renders


def test_installer_side_tools_know_the_refusal():
    import ownctl
    assert ownctl.classify_ps("\x00\x01not authorized (pair first)") == "otd"          # otd with a locked shell is still otd (ownctl.connect)
    assert ownctl.classify_ps("1 root /own/otd -t 14 -K") == "otd" and ownctl.classify_ps("1 root dso.exe") == "hantek"


def test_file_read_and_write_need_the_token_too(spawn, cfg):
    dev = spawn()
    (dev.d / "fz_data").write_bytes(b"file content")
    dso = FakeDSO(dev.c)
    with pytest.raises(ownd_client.NotAuthorized):
        ownd_client.read_file(dso, "fz_data")
    with pytest.raises(ownd_client.NotAuthorized):
        ownd_client.write_file(dso, "fz_new", b"abc")
    assert not (dev.d / "fz_new").exists()
    sc = Scope(HostTransport(dso))
    t = press_later(dev)
    sc.pair("files", timeout=10)
    t.join()
    assert bytes(ownd_client.read_file(dso, "fz_data")) == b"file content"           # head S, inside AUTH
    ownd_client.write_file(dso, "fz_new", b"abc" * 1000)
    assert (dev.d / "fz_new").read_bytes() == b"abc" * 1000
    assert bytes(ownd_client.read_file(FakeDSO(dev.c), "fz_new")) == b"abc" * 1000     # a new connection finds the token in the store
    tr = OwndTransport(dso=FakeDSO(dev.c))
    tr._mods = (hantek, ownd_client, None)
    assert tr.read_file("fz_data") == b"file content"
    dev.auth(TokenStore().get(sc._pairing().device_id()), 0x51, bytes([3]))              # revoked: the transport says so
    with pytest.raises(ShellNotAuthorized):
        OwndTransport(dso=FakeDSO(dev.c)).__class__.read_file(type("T", (), {"_dso": lambda s: FakeDSO(dev.c), "_load": lambda s: (hantek, ownd_client, None)})(), "fz_data")


def test_installer_offers_the_pairing_and_goes_on(spawn, cfg, capsys):
    import install
    dev = spawn()
    d = object.__new__(install.RealDevice)
    d.dso, d.kind = FakeDSO(dev.c), "otd"
    t = press_later(dev, 1.2)
    assert d.sh("echo update").strip() == "update"                                  # refused, paired, repeated
    t.join()
    out = capsys.readouterr().out
    assert "The scope needs your OK: press the blinking MATH key on the scope" in out and "Paired" in out
    assert d.sh("echo again").strip() == "again" and "OK:" not in capsys.readouterr().out      # later steps ask nothing
    d.put("fz_inst", b"payload")
    assert (dev.d / "fz_inst").read_bytes() == b"payload"
    # a refusal at the scope ends the installer with a clear message
    spawn.stop(dev)
    dev2 = spawn(d=dev.d.parent / "other2")
    d2 = object.__new__(install.RealDevice)
    d2.dso, d2.kind = FakeDSO(dev2.c), "otd"
    TokenStore().delete(dev2.status(bytes(16))["devid"])
    threading.Timer(1.2, lambda: dev2.c.request(0x43, 0x67, struct.pack("<HH", 48, 49))).start()
    with pytest.raises(install.InstallError) as e:
        d2.sh("echo x")
    assert "not paired" in str(e.value)

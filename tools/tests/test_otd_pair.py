"""Pairing for the shell command of the link (target/otd/pairing.c, docs/host_api.md section 11): the shell (0x11) is served only with a token that the user
allowed with a press of the blinking key at the scope. Host build of otd (the same C code as on the device) with the host test hooks (pairing ops 0xF0 .. 0xF5);
the ARM binary has none of them (test_arm_binary_has_no_test_hook). Not tried at the real scope: the press of the key at the panel and the blink of its LED are [open]."""
import hashlib
import os
import random
import re
import socket
import struct
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

import otd_fuzz
from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, OTD_DIR, Client, binary, frame, pytestmark  # noqa: F401  (fixtures)

MATH = 84                       # press code of VT-MATH-MENU (menu.c default_keys); the release is +1
AMBER = (0xF5 >> 3) << 11 | (0x9E >> 2) << 5 | (0x0B >> 3)      # COL_WAIT, the colour of the band of the question
PQ = (100, 64, 600, 352)        # x, y, w, h of the layer R_PAIR (pairing_ui.inc)
NONCE = bytes(range(16))
REFUSAL = b"\x00\x01not authorized (pair first)"      # the reply of a refused 0x11: code 01 and the text

# PAIR status codes (pairing.c)
OK, PENDING, DENIED, TIMEOUT, LOCKED, BUSY, FULL, STORE, NORAND, BAD, UNKNOWN, NOAUTH = range(12)


class Dev:
    """a client of one otd_host instance with the pairing calls"""

    def __init__(self, c, d, proc):
        self.c, self.d, self.proc = c, d, proc
        self.t_req = 0.0

    # raw link
    def raw(self, head, cmd, payload=b""):
        self.c.s.sendall(frame(head, cmd, payload))
        return self.c.recv()

    def pair(self, op, payload=b""):
        h, cmd, p = self.raw(0x43, 0x51, bytes([op]) + payload)
        assert (h, cmd) == (0x43, 0xD1)
        return p

    @staticmethod
    def parse(p):
        r = {"code": p[0], "devid": p[1:9].hex(), "secs": p[9] | p[10] << 8}
        if p[0] == OK and len(p) >= 27:
            r["token"] = p[11:27]
        else:
            r["msg"] = p[11:].decode()
        return r

    def request(self, nonce=NONCE, label=b"test client"):
        self.t_req = time.time()
        return self.parse(self.pair(0, nonce + label))

    def status(self, nonce=NONCE):
        return self.parse(self.pair(1, nonce))

    def info(self):
        p = self.pair(0xF5)
        v = struct.unpack("<6I", p[1:25])
        return {"ask_ms": v[0], "gap_ms": v[1], "lock_ms": v[2], "fails": v[3], "count": v[4], "mode": v[5] & 15, "locked": bool(v[5] & 16), "inject": bool(v[5] & 32)}

    def limits(self, ask=0, gap=0, lock=0):
        self.pair(0xF4, struct.pack("<III", ask, gap, lock))

    def forget(self, table=False):
        self.pair(0xF3, bytes([1 if table else 0]))

    def settle(self):
        """keys in the first 0.7 s after the question came are not for it"""
        dt = time.time() - self.t_req
        if dt < 0.85:
            time.sleep(0.85 - dt)

    def press(self, code=MATH):
        self.settle()
        self.c.request(0x43, 0x67, struct.pack("<HH", code, code + 1))
        time.sleep(0.25)

    def auth(self, token, cmd, payload=b""):
        return self.raw(0x43, 0x52, token + bytes([cmd]) + payload)

    def shell(self, token, line):
        h, cmd, p = self.auth(token, 0x11, line.encode())
        return cmd, p

    def pair_ok(self, label=b"test client", nonce=None, wait_gap=True):
        nonce = nonce or os.urandom(16)
        r = self.request(nonce, label)
        assert r["code"] == PENDING, r
        self.press()
        r = self.status(nonce)
        assert r["code"] == OK, r
        return r["token"]

    def screenshot_png_region(self):
        return self.c.screenshot()


@pytest.fixture
def spawn(binary, tmp_path):
    """spawn(args, env, d, auth=True, led=False) -> Dev: a fresh otd_host; auth=False sets the host hook that switches the check off"""
    started = []

    def stop(dev):
        try:
            dev.c.request(0x43, 0x7E)                                       # quit is locked too: without a token this is refused, then the process is ended from outside
        except Exception:
            pass
        try:
            dev.proc.wait(0.5)
        except subprocess.TimeoutExpired:
            dev.proc.terminate()
            try:
                dev.proc.wait(5)
            except subprocess.TimeoutExpired:
                dev.proc.kill()
        dev.c.close()
        if dev in started:
            started.remove(dev)

    def _spawn(args=("-t", "14"), env=None, d=None, auth=True, exe=None):
        d = d or tmp_path / f"p{len(started)}"
        d.mkdir(exist_ok=True)
        e = {k: v for k, v in os.environ.items() if k != "OTD_AUTH_DISABLE"}
        if not auth:
            e["OTD_AUTH_DISABLE"] = "1"
        e.update(env or {})
        p = subprocess.Popen([str(exe or binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        dev = Dev(Client(d / "otd.sock"), d, p)
        started.append(dev)
        return dev

    _spawn.stop = stop
    yield _spawn
    for dev in list(started):
        stop(dev)


def rgb_ratio(fb, color, rect):
    x, y, w, h = rect
    reg = fb[y:y + h, x:x + w].astype(int)
    d = ((((reg >> 11) & 31) - (color >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((color >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (color & 31)) ** 2 * 64)
    return float((d < 900).mean())


def wait_for(cond, timeout=8.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


# SHA-256
SHA_VECTORS = [
    (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
    (b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
     "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1"),
]


@pytest.fixture(scope="module")
def sha_host():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "sha256_host"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return OTD_DIR / "sha256_host"


def sha(host, data, chunk=0, rep=None):
    args = [str(host), str(chunk)] + ([f"rep:{rep}"] if rep else [])
    return subprocess.run(args, input=data, capture_output=True, check=True).stdout.decode().strip()


def test_sha256_standard_vectors(sha_host):
    for msg, want in SHA_VECTORS:
        assert hashlib.sha256(msg).hexdigest() == want            # the table itself is right
        assert sha(sha_host, msg) == want
    assert sha(sha_host, b"a" * 1000, rep=1000) == "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"       # one million 'a'


def test_sha256_block_boundaries_and_chunking(sha_host):
    rnd = random.Random(7)
    for n in list(range(0, 140)) + [191, 192, 255, 256, 1000, 4096]:
        data = bytes(rnd.randrange(256) for _ in range(n))
        want = hashlib.sha256(data).hexdigest()
        assert sha(sha_host, data) == want, n
        for chunk in (1, 3, 63, 64, 65):
            assert sha(sha_host, data, chunk) == want, (n, chunk)


# the gate
def test_unpaired_shell_is_refused_everything_else_is_open(spawn):
    dev = spawn()
    assert dev.raw(0x43, 0x11, b"echo should-not-run") == (0x43, 0x91, REFUSAL)       # the reply of the request itself: a client that knows no tokens shows the text
    assert not (dev.d / "otd.shell.out").exists() or b"should-not-run" not in (dev.d / "otd.shell.out").read_bytes()
    # measuring, trigger, keys, history, the vertical stage: no question, no token
    assert dev.c.echo(b"hi") == b"hi"
    assert dev.c.config(tb=14, slope=0, level=0, sens=0x5500, auto=1, mode=0) == 0
    info, c1, c2 = dev.c.acquire()
    assert info["ok"]
    assert dev.c.ui_key(K["TG-MENU"]) == 0
    assert dev.c.status()["menu_page"] == 1
    assert dev.c.request(0x43, 0x75, b"\x00")                       # history info
    assert dev.info()["mode"] == 0                                  # no question was started
    # the other locked requests of the pairing: LIST and REVOKE need a token
    for op in (2, 3):
        h, cmd, p = dev.raw(0x43, 0x51, bytes([op]))
        assert (cmd, p[0]) == (0xD1, NOAUTH) and p[11:] == b"not authorized (pair first)"


LOCKED_CMDS = ((0x53, 0x10, b"\x00fz_secret"), (0x43, 0x11, b"echo x"), (0x43, 0x50, b"\x00fz_new"), (0x43, 0x7D, bytes([0, 0x41, 0, 0])), (0x43, 0x7E, b""))


def test_every_locked_command_is_refused_without_a_token(spawn):
    dev = spawn()
    (dev.d / "fz_secret").write_bytes(b"secret")
    for head, cmd, pl in LOCKED_CMDS:
        h, c, p = dev.raw(head, cmd, pl)
        assert (h, c) == (head, cmd | 0x80), (cmd, c)
        assert p == (b"\x03\x01" if head == 0x53 else b"\x00\x01") + b"not authorized (pair first)", (hex(cmd), p)
    assert not (dev.d / "fz_new").exists() and dev.proc.poll() is None        # nothing written, the service did not quit
    assert dev.c.echo(b"alive") == b"alive"
    # the narrow commands stay open: no refusal text in their replies
    free = [(0x43, 0x61, bytes([0x13, 1])), (0x43, 0x71, b""), (0x43, 0x73, b"\x00\x00t\0a\0b\0"), (0x43, 0x74, b"\x01"), (0x43, 0x75, b"\x00"), (0x43, 0x76, b"\x00"),
            (0x43, 0x77, b"\x00"), (0x43, 0x78, b"\x00"), (0x43, 0x79, b"\x02"), (0x43, 0x7A, b"\x00\x00\x00"), (0x43, 0x7B, b"\x00"), (0x43, 0x7C, b"\x00"), (0x43, 0x6E, b"\x00"),
            (0x43, 0x72, struct.pack("<H", K["TG-MENU"])), (0x43, 0x70, bytes(19))]
    for head, cmd, pl in free:
        h, c, p = dev.raw(head, cmd, pl)
        assert (h, c) == (head, cmd | 0x80) and b"not authorized" not in p, hex(cmd)
    assert dev.c.acquire()[0]["ok"]


def test_locked_commands_work_with_a_token_file_roundtrip_and_quit(spawn):
    dev = spawn()
    tok = dev.pair_ok()
    data = bytes(range(256)) * 3
    h, c, p = dev.auth(tok, 0x50, b"\x00fz_up")                               # write a file (0x50 open / data / close with the sum)
    assert (c, p) == (0xD0, b"")
    assert dev.auth(tok, 0x50, b"\x01" + data)[2] == b""
    assert dev.auth(tok, 0x50, bytes([2, sum(data) & 255]))[2] == b""
    assert (dev.d / "fz_up").read_bytes() == data
    dev.c.s.sendall(frame(0x53, 0x52, tok + bytes([0x10]) + b"\x00fz_up"))    # read it back: AUTH with head S (the reply frames are the ones of 0x10)
    got, tag = b"", None
    while tag != 2:
        h, c, p = dev.c.recv()
        assert (h, c) == (0x53, 0x90)
        tag = p[0]
        if tag == 1:
            got += p[1:]
    assert got == data
    assert dev.auth(tok, 0x7E)[1] == 0xFE                                       # quit with a token: the service ends
    assert wait_for(lambda: dev.proc.poll() == 0, 5)


def test_classification_table_in_the_docs_matches_the_firmware():
    link = (OTD_DIR / "link.c").read_text()
    handle = link[link.index("static void handle("):link.index("void link_poll(")]
    cmds = {int(m, 16) for m in re.findall(r"cmd == (0x[0-9a-fA-F]{2})\)", handle)} | {0x52}
    docs = (OTD_DIR.parent.parent / "docs" / "host_api.md").read_text()
    sec = docs[docs.index("### 11.1"):docs.index("### 11.2")]
    rows = {}
    for ln in sec.splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if ln.startswith("| `0x") and len(cells) >= 4:
            for h in re.findall(r"`(0x[0-9a-fA-F]{2})`", cells[0]):
                rows[int(h, 16)] = cells[2]
    assert cmds <= set(rows), f"commands of link.c without a row in the table: {sorted(hex(c) for c in cmds - set(rows))}"
    locked = {c for c, v in rows.items() if v == "yes"}
    assert locked == {0x10, 0x11, 0x50, 0x7D, 0x7E}
    src = (OTD_DIR / "pairing.c").read_text()
    gate = src[src.index("int pair_gate("):src.index("return 0;", src.index("int pair_gate("))]
    assert {int(m, 16) for m in re.findall(r"cmd == (0x[0-9a-fA-F]{2})", gate)} >= {0x10, 0x11, 0x50, 0x7D, 0x7E}


def test_info_tells_the_device_id_and_that_the_check_is_on(spawn):
    dev = spawn()
    assert len(dev.c.request(0x43, 0x71)) == 318                             # STATUS: the device profile block at 312 is the last one
    h, cmd, p = dev.raw(0x43, 0x51, bytes([4]))                              # PAIR_INFO: [0][flags][count][device id 8]
    assert (h, cmd) == (0x43, 0xD1) and p[0] == 0
    flags, count, devid = p[1], p[2], p[3:11]
    assert flags & 1 and flags & 8 and count == 0 and devid != bytes(8)
    assert devid.hex() == dev.status(bytes(16))["devid"]            # the same id in PAIR_STATUS
    assert re.search(rb"devid=" + devid.hex().encode(), (dev.d / "paired.cfg").read_bytes())   # created on first use, kept in the file
    d2 = spawn(d=dev.d.parent / "other").status(bytes(16))["devid"]
    assert d2 != devid.hex()                                         # every device has its own


def test_malformed_requests(spawn):
    dev = spawn()
    for pl in (b"", NONCE, NONCE[:15] + b"x", NONCE + b"", NONCE + b"a" * 25, NONCE + b"bad\x01label", NONCE + b"   ", NONCE + "umlaut-ä".encode()):
        r = dev.parse(dev.pair(0, pl)) if pl else dev.parse(dev.pair(0))
        assert r["code"] == BAD, pl
    assert dev.info()["mode"] == 0
    assert dev.parse(dev.pair(9))["code"] == BAD
    h, cmd, p = dev.raw(0x43, 0x52, b"short")                       # AUTH without a whole token and command
    assert (cmd, p[0]) == (0xD2, 2)
    h, cmd, p = dev.raw(0x43, 0x52, bytes(16) + b"\x52" + bytes(20))  # nested AUTH
    assert (cmd, p[0]) == (0xD2, 2)


# the flow
def test_full_flow_question_key_token_shell(spawn):
    dev = spawn()
    c = dev.c
    assert c.ui_key(K["TG-MENU"]) == 0                                       # a menu is open: the question must lie over it
    time.sleep(0.4)
    before = c.screenshot()
    r = dev.request(NONCE, b"opentrace on laptop")
    assert r["code"] == PENDING and 25 <= r["secs"] <= 30
    assert dev.request(NONCE, b"opentrace on laptop")["code"] == PENDING     # the same frame again (a retry): the same answer, still one question
    assert dev.status(NONCE)["code"] == PENDING
    assert dev.status(b"x" * 16)["code"] == UNKNOWN                          # another page does not know the nonce: no token, no information
    time.sleep(0.9)
    fb = c.screenshot()
    x, y, w, h = PQ
    assert 0 <= x and x + w <= 800 and 0 <= y and y + h <= 480              # inside the picture
    assert rgb_ratio(fb, AMBER, (x + 6, y + 2, w - 12, 40)) > 0.8           # the amber title band, over the menu column that lies below it
    assert rgb_ratio(fb, AMBER, (x + 24, y + 112, 560, 44)) > 0.04          # the label is amber
    assert rgb_ratio(fb, AMBER, (x + w // 2 - 110, y + 214, 220, 58)) > 0.8  # and the key box with the name of the key
    strip = (slice(y + 60, y + 300), slice(x + w - 20, x + w - 8))           # a margin of the question that lies over the menu column: nothing of the menu shows through
    assert len(np.unique(fb[strip])) <= 2 and len(np.unique(before[strip])) > 2
    assert dev.info()["mode"] == 1
    dev.press()                                                              # the allowing key
    r = dev.status(NONCE)
    assert r["code"] == OK and len(r["token"]) == 16
    token = r["token"]
    assert dev.status(NONCE)["token"] == token                               # a lost reply can be asked again for a short time
    cmd, p = dev.shell(token, "echo hello; echo err 1>&2")
    assert cmd == 0x91 and p == b"hello\nerr\n"                              # the shell runs with the token
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 1
    time.sleep(0.4)
    after = c.screenshot()
    assert (after[y:y + h, 670:700] != before[y:y + h, 670:700]).mean() < 0.35          # the menu column is back after the question (its rows keep changing values only a little)
    assert dev.raw(0x43, 0x11, b"echo no token")[2] == REFUSAL               # without the token: still refused
    cfg = (dev.d / "paired.cfg").read_text()
    assert hashlib.sha256(token).hexdigest() in cfg and token.hex() not in cfg and "opentrace on laptop" in cfg


def test_wrong_token_and_flipped_bit_are_refused(spawn):
    dev = spawn()
    tok = dev.pair_ok()
    for bad in (os.urandom(16), bytes(16), bytes([tok[0] ^ 1]) + tok[1:], tok[:-1] + bytes([tok[-1] ^ 0x80])):
        assert dev.auth(bad, 0x11, b"echo no")[1:] == (0x91, REFUSAL)
    assert dev.shell(tok, "echo yes")[1] == b"yes\n"
    # a token only wraps: the wrapped inner request of an open command works with any token
    h, cmd, p = dev.auth(os.urandom(16), 0x00, b"")
    assert cmd == 0x80


def test_other_key_denies_and_the_key_does_nothing_else(spawn):
    dev = spawn()
    assert dev.request()["code"] == PENDING
    dev.press(48)                                                            # CT-RS: would stop the acquisition without the question
    assert dev.status()["code"] == DENIED
    assert dev.c.status()["mode"] == 0                                       # RUN: the key was only an answer
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 0 and dev.info()["fails"] == 1
    assert dev.status()["msg"] == "denied at the scope"


def test_knob_turns_and_releases_do_not_answer(spawn):
    dev = spawn()
    assert dev.request()["code"] == PENDING
    dev.settle()
    for code in (56, 60, 57, 61, 41, 45, 40, 44, 85):                       # V0 and the CH1 position knob turning, the release of MATH
        dev.c.request(0x43, 0x67, struct.pack("<H", code))
    time.sleep(0.3)
    assert dev.status()["code"] == PENDING and dev.info()["fails"] == 0


def test_keys_in_the_first_instant_are_not_for_the_question(spawn):
    dev = spawn()
    dev.request()
    dev.c.request(0x43, 0x67, struct.pack("<HH", MATH, MATH + 1))           # at once: a press meant for something else
    time.sleep(0.2)
    assert dev.status()["code"] == PENDING


def test_keys_over_the_link_never_answer(spawn):
    dev = spawn()
    dev.request()
    dev.settle()
    assert dev.c.ui_key(K["VT-MATH-MENU"]) == 0                              # 0x72 UI_KEY
    inj = dev.c.request(0x43, 0x6E, bytes([22]) + struct.pack("<H", MATH))   # 0x6e op 22: injected code
    time.sleep(0.4)
    assert dev.status()["code"] == PENDING and dev.info()["mode"] == 1       # a web page cannot press the key
    assert dev.info()["inject"] is False
    # the host build lets a test switch the injected code on (it has no finger): then op 22 counts, 0x72 still never does
    dev.pair(0xF2, b"\x01")
    assert dev.info()["inject"] is True
    assert dev.c.ui_key(K["VT-MATH-MENU"]) == 0
    time.sleep(0.2)
    assert dev.status()["code"] == PENDING
    dev.c.request(0x43, 0x6E, bytes([22]) + struct.pack("<H", MATH))
    assert wait_for(lambda: dev.status()["code"] == OK, 3)


def test_timeout_and_the_real_limits(spawn):
    dev = spawn()
    i = dev.info()
    assert (i["ask_ms"], i["gap_ms"], i["lock_ms"]) == (30000, 10000, 300000)      # the limits of the product
    dev.limits(ask=1200)
    assert dev.request()["code"] == PENDING
    time.sleep(1.5)
    r = dev.status()
    assert r["code"] == TIMEOUT and r["msg"] == "timed out"
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 0
    assert dev.raw(0x43, 0x11, b"echo x")[2] == REFUSAL


def test_the_thirty_seconds_are_real(spawn):
    dev = spawn()
    r = dev.request()
    assert r["code"] == PENDING and r["secs"] == 30
    time.sleep(29.0)
    assert dev.status()["code"] == PENDING                                   # still waiting at 29 s
    time.sleep(2.0)
    r = dev.status()
    assert r["code"] == TIMEOUT and r["msg"] == "timed out"
    assert dev.info()["mode"] == 0


def test_one_question_in_ten_seconds(spawn):
    dev = spawn()
    assert dev.request()["code"] == PENDING
    dev.press(48)                                                            # denied
    n2 = bytes(range(1, 17))
    r = dev.request(n2, b"second")
    assert r["code"] == BUSY and 1 <= r["secs"] <= 10 and r["msg"] == "too soon, try again later"
    assert dev.info()["mode"] == 0                                           # no second question on the screen
    other = bytes(range(2, 18))                                              # while one is open: busy
    dev.forget()
    assert dev.request(other, b"third")["code"] == PENDING
    r = dev.request(n2, b"fourth")
    assert r["code"] == BUSY and "busy" in r["msg"]


def test_three_unanswered_or_refused_in_a_row_lock_for_five_minutes(spawn):
    dev = spawn()
    dev.limits(ask=1000, gap=100, lock=3000)
    assert dev.request(os.urandom(16))["code"] == PENDING
    time.sleep(1.3)                                                          # 1: unanswered
    time.sleep(0.2)
    n = os.urandom(16)
    assert dev.request(n)["code"] == PENDING
    dev.press(48)                                                            # 2: refused
    time.sleep(0.2)
    assert dev.request(os.urandom(16))["code"] == PENDING
    time.sleep(1.3)                                                          # 3: unanswered
    assert dev.info()["locked"]
    r = dev.request(os.urandom(16))
    assert r["code"] == LOCKED and r["msg"] == "locked out, try later" and 1 <= r["secs"] <= 3
    assert dev.info()["mode"] == 0
    time.sleep(3.2)
    assert not dev.info()["locked"]
    assert dev.request(os.urandom(16))["code"] == PENDING                    # the lock is over
    # an answer in between ends the count: allow once, then refuse twice: no lock
    dev.press()
    dev.forget()
    dev.limits(ask=1000, gap=100)
    for _ in range(2):
        assert dev.request(os.urandom(16))["code"] == PENDING
        dev.press(48)
        time.sleep(0.2)
    assert dev.request(os.urandom(16))["code"] == PENDING


def test_lock_default_is_five_minutes_and_clients_with_a_token_are_not_locked(spawn):
    dev = spawn()
    tok = dev.pair_ok()
    dev.limits(ask=1000, gap=100)
    for _ in range(3):
        assert dev.request(os.urandom(16))["code"] == PENDING
        time.sleep(1.2)
    r = dev.request(os.urandom(16))
    assert r["code"] == LOCKED and 290 <= r["secs"] <= 300
    assert dev.shell(tok, "echo still")[1] == b"still\n"                     # the lock is for new questions only


def test_persistence_over_a_restart_and_the_token_is_not_on_the_disk(spawn):
    dev = spawn()
    tok = dev.pair_ok(b"persisting")
    devid = dev.status(bytes(16))["devid"]
    d = dev.d
    pid = dev.proc.pid
    spawn.stop(dev)
    out = dev.proc.stdout.read()
    dev2 = spawn(d=d)
    assert dev2.status(bytes(16))["devid"] == devid                          # the id is kept
    assert dev2.shell(tok, "echo again")[1] == b"again\n"                    # the token still works
    assert dev2.info()["count"] == 1
    # the token is nowhere on the disk, in the log of the process or in the files of the scope's directory
    blobs = [out] + [p.read_bytes() for p in d.rglob("*") if p.is_file() and p.name != "otd.sock"]
    for b in blobs:
        assert tok not in b and tok.hex().encode() not in b
    assert (d / "paired.cfg").stat().st_mode & 0o077 == 0                     # 0600 as far as the system lets
    assert not (d / "paired.cfg.tmp").exists()                               # written through a temporary file that was renamed
    assert hashlib.sha256(tok).hexdigest() in (d / "paired.cfg").read_text()


def test_token_is_not_in_the_ticker_or_the_logs(spawn):
    dev = spawn()
    tok = dev.pair_ok(b"ticker test")
    assert dev.shell(tok, "echo ok")[1] == b"ok\n"
    dev.auth(os.urandom(16), 0x11, b"echo no")
    dev.auth(tok, 0x51, bytes([2]))
    h, cmd, p = dev.raw(0x43, 0x51, bytes([0xF6]))                           # host hook: the lines of the remote ticker
    text = p[1:]
    assert b"SHELL echo ok" in text and b"PAIR allowed" in text              # the ticker shows what happened ...
    assert tok not in text and tok.hex().encode() not in text and b"AUTH" not in text and b"ticker test" not in text      # ... but not the token, not the label
    out = dev.proc.stdout
    spawn.stop(dev)
    assert tok.hex().encode() not in out.read()


def test_self_revoke_and_list(spawn):
    dev = spawn()
    t1 = dev.pair_ok(b"first")
    dev.forget()
    dev.limits(gap=100)
    t2 = dev.pair_ok(b"second")
    h, cmd, p = dev.auth(t1, 0x51, bytes([2]))                               # PAIR_LIST: labels and times, no token or hash
    assert cmd == 0xD1 and p[0] == 0 and p[1] == 2
    wall = struct.unpack("<I", p[2:6])[0]
    assert wall > 1_700_000_000
    rows, o = [], 6
    while o < len(p):
        created, last, me, ln = struct.unpack("<IIBB", p[o:o + 10])
        rows.append((created, last, me, p[o + 10:o + 10 + ln].decode()))
        o += 10 + ln
    assert [r[3] for r in rows] == ["first", "second"] and [r[2] for r in rows] == [1, 0]
    assert all(abs(r[0] - wall) < 60 for r in rows)
    assert t1 not in p and t2 not in p and hashlib.sha256(t1).digest() not in p
    h, cmd, p = dev.auth(t1, 0x51, bytes([3]))                               # PAIR_REVOKE: a token revokes itself
    assert cmd == 0xD1 and p == b"\x00"
    assert dev.auth(t1, 0x11, b"echo x")[2] == REFUSAL                      # gone at once
    assert dev.shell(t2, "echo y")[1] == b"y\n"                              # the other one is untouched
    assert "first" not in (dev.d / "paired.cfg").read_text() and "second" in (dev.d / "paired.cfg").read_text()
    h, cmd, p = dev.auth(t2, 0x51, bytes([2]))
    assert p[1] == 1
    # there is no operation that revokes all or another client over the link
    assert dev.parse(dev.pair(5))["code"] == BAD


def walk_to(dev, entry):
    c = dev.c
    assert c.ui_key(K["MENU-UTILITY"]) == 0
    for _ in range(entry + 1):
        assert c.ui_key(K["FN-MRIGHT"]) == 0
    time.sleep(0.2)


def click(dev):
    dev.c.request(0x43, 0x67, struct.pack("<HH", 58, 59))                    # the V0 knob pressed and released
    time.sleep(0.5)


def test_menu_lists_clients_and_revoke_all_asks_first(spawn, tmp_path):
    dev = spawn()
    dev.limits(gap=100)
    toks = []
    for i in range(3):
        toks.append(dev.pair_ok(f"client {i}".encode()))
        time.sleep(0.2)
    c = dev.c
    # the entries are on the System page
    walk_to(dev, 16)
    click(dev)
    assert dev.info()["mode"] == 2
    fb = c.screenshot()
    x, y, w, h = PQ
    assert rgb_ratio(fb, (0x60 >> 3) << 11 | (0xA5 >> 2) << 5 | (0xFA >> 3), (x + 6, y + 2, w - 12, 40)) > 0.3        # the list has the info colour band
    dev.c.request(0x43, 0x67, struct.pack("<HH", 48, 49))                    # any key closes the list (settle first: the picture is 0.7 s old)
    time.sleep(0.9)
    dev.c.request(0x43, 0x67, struct.pack("<HH", 48, 49))
    time.sleep(0.3)
    assert dev.info()["mode"] == 0 and dev.c.status()["mode"] == 0
    # REVOKE ALL: the key that is not the blinking one cancels
    c.ui_key(K["FN-MRIGHT"])
    click(dev)
    assert dev.info()["mode"] == 3
    time.sleep(0.9)
    dev.press(48)
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 3
    assert dev.shell(toks[0], "echo still")[1] == b"still\n"
    # a key over the link does not confirm either
    click(dev)
    assert dev.info()["mode"] == 3
    time.sleep(0.9)
    dev.c.ui_key(K["VT-MATH-MENU"])
    time.sleep(0.2)
    assert dev.info()["mode"] == 3 and dev.info()["count"] == 3
    dev.press(MATH)                                                          # the blinking key confirms
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 0
    for t in toks:
        assert dev.auth(t, 0x11, b"echo x")[2] == REFUSAL
    assert "p=" not in (dev.d / "paired.cfg").read_text()


def test_revoke_all_times_out_without_a_key(spawn):
    dev = spawn()
    dev.pair_ok()
    walk_to(dev, 17)
    click(dev)
    assert dev.info()["mode"] == 3
    time.sleep(15.5)
    assert dev.info()["mode"] == 0 and dev.info()["count"] == 1


def test_file_not_writable_fails_closed(spawn):
    dev = spawn()
    dev.status(bytes(16))                                                    # the device id exists
    (dev.d / "paired.cfg.tmp").mkdir()                                       # the temporary file cannot be made (works as root, too)
    r = dev.request()
    assert r["code"] == STORE and "not writable" in r["msg"]
    assert dev.info()["mode"] == 0                                           # no question for something that could not be kept
    (dev.d / "paired.cfg.tmp").rmdir()
    # the file fails at the moment of the key: nothing is allowed, no token goes out
    assert dev.request()["code"] == PENDING
    (dev.d / "paired.cfg.tmp").mkdir()
    dev.press()
    r = dev.status()
    assert r["code"] == STORE and "token" not in r and "nothing allowed" in r["msg"]
    assert dev.info()["count"] == 0 and not (dev.d / "paired.cfg").read_text().count("p=")
    assert dev.status()["code"] == STORE
    (dev.d / "paired.cfg.tmp").rmdir()


def test_no_random_source_fails_closed(spawn):
    dev = spawn()
    dev.status(bytes(16))
    for mode in (1, 2):                                                      # 1: /dev/urandom missing, 2: it gives too few bytes
        dev.pair(0xF1, bytes([mode]))
        r = dev.request(os.urandom(16))
        assert r["code"] == NORAND and "no random source" in r["msg"]
        assert dev.info()["mode"] == 0
        dev.forget()
    dev.pair(0xF1, b"\x00")
    assert dev.request(os.urandom(16))["code"] == PENDING                    # the source is back: it works, nothing was weaker in between
    assert dev.info()["count"] == 0
    # a fresh device without a source has no id and cannot pair
    dev2 = spawn()
    dev2.pair(0xF1, b"\x01")
    r = dev2.request()
    assert r["code"] == NORAND and r["devid"] == "0000000000000000"
    assert not (dev2.d / "paired.cfg").exists()


def test_full_list_refuses_a_new_question(spawn):
    dev = spawn()
    dev.limits(gap=100)
    toks = [dev.pair_ok(f"c{i}".encode()) for i in range(8)]
    assert dev.info()["count"] == 8
    r = dev.request(os.urandom(16), b"ninth")
    assert r["code"] == FULL and r["msg"] == "list full: revoke one on the scope"
    assert dev.info()["mode"] == 0
    assert dev.auth(toks[3], 0x51, bytes([3]))[1] == 0xD1                    # a token revokes itself: a place is free
    time.sleep(0.2)
    assert dev.request(os.urandom(16), b"ninth")["code"] == PENDING
    assert len({t for t in toks}) == 8


def test_measurement_goes_on_during_the_question(spawn):
    dev = spawn()
    dev.limits(ask=20000)
    f0 = dev.c.status()["frames"]
    assert dev.request()["code"] == PENDING
    time.sleep(1.0)
    st = dev.c.status()
    assert st["frames"] - f0 > 20 and st["mode"] == 0                        # records kept coming, the run mode is untouched
    fb = dev.c.screenshot()
    trace = fb[36:436, 14:100]                                               # the trace left of the question is still drawn
    r, g = (trace >> 11) & 31, (trace >> 5) & 63
    assert ((r > 24) & (g > 40)).sum() > 100
    info, c1, c2 = dev.c.acquire()
    assert info["ok"]                                                        # and the link answers acquisitions
    dev.press(48)


def test_last_used_is_written_once_a_day(spawn):
    dev = spawn()
    tok = dev.pair_ok()
    cfg = dev.d / "paired.cfg"
    m0 = cfg.stat().st_mtime_ns
    for _ in range(5):
        assert dev.shell(tok, "true")[0] == 0x91
    assert cfg.stat().st_mtime_ns == m0                                      # used within the day of its creation: no write
    dev.pair(0xF0, struct.pack("<i", 25 * 3600))                             # the clock jumps 25 hours
    for _ in range(5):
        assert dev.shell(tok, "true")[0] == 0x91
    m1 = cfg.stat().st_mtime_ns
    assert m1 != m0                                                          # one write
    created, last = (int(v) for v in re.search(r"p=\w+,(\d+),(\d+),", cfg.read_text()).groups())
    assert last - created >= 25 * 3600 - 5
    for _ in range(5):
        assert dev.shell(tok, "true")[0] == 0x91
    assert cfg.stat().st_mtime_ns == m1                                      # and not another one the same day


def test_age_in_the_list_follows_the_clock(spawn):
    dev = spawn()
    dev.pair_ok(b"old one")
    dev.pair(0xF0, struct.pack("<i", 3 * 86400 + 3600))
    walk_to(dev, 16)
    click(dev)
    fb = dev.c.screenshot()
    assert dev.info()["mode"] == 2
    x, y, w, h = PQ
    row = fb[y + 100:y + 135, x + w - 200:x + w - 20]
    assert (row != fb[y + 300:y + 335, x + w - 200:x + w - 20]).any()        # text on the right of the first row ("3 days")


def test_the_led_of_the_key_blinks_in_slow_steps(spawn):
    dev = spawn(env={"OTD_LED": "1"})
    time.sleep(2.4)                                                          # the boot animation of the LEDs (1.8 s) is over
    led = dev.d / "led.log"
    n0 = len(led.read_text().splitlines()) if led.exists() else 0
    dev.limits(ask=6000)
    dev.request()
    time.sleep(2.2)
    dev.press(48)
    time.sleep(0.6)
    log = [tuple(int(v) for v in ln.split()) for ln in led.read_text().splitlines()[n0:] if ln.strip()]
    math = [(t, bool(m & 0x20)) for t, m in log]
    assert math, "the LED mask was never written"
    changes = [t for (t, on), (_, prev) in zip(math[1:], math) if on != prev]
    gaps = [b - a for a, b in zip(changes, changes[1:])]
    blinks = sum(1 for (t, on), (_, prev) in zip(math[1:], math) if on and not prev)
    assert blinks >= 3, log                                                  # it blinked
    assert gaps[:-1] and min(gaps[:-1]) >= 250 and max(gaps[:-1]) <= 450, gaps     # steps of 300 ms: nothing faster than 250 ms, no PWM
    assert math[-1][1] is False                                              # after the answer the LED has its normal meaning again (M is off)


def test_the_screen_works_without_the_led(spawn):
    dev = spawn()                                                            # no OTD_LED: nothing drives the LEDs, the question is there, with the name of the key
    dev.request()
    time.sleep(0.9)
    fb = dev.c.screenshot()
    x, y, w, h = PQ
    assert rgb_ratio(fb, AMBER, (x + w // 2 - 110, y + 214, 220, 58)) > 0.8   # the key box with the name
    assert not (dev.d / "led.log").exists() or (dev.d / "led.log").read_text().strip() == ""
    dev.press()
    assert dev.status()["code"] == OK


def test_question_font_is_not_smaller_than_the_integrity_popup():
    ui = (OTD_DIR / "pairing_ui.inc").read_text()
    intg = (OTD_DIR / "integrity_ui.inc").read_text()
    assert "ex_font = F_XL" in intg                                           # the popup of the integrity page: 24 px
    for s in ("A PROGRAM WANTS SHELL ACCESS TO THIS SCOPE:", "This lets it run any command on the scope.", "Press the BLINKING key to ALLOW,", "any other key to DENY."):
        line = next(ln for ln in ui.splitlines() if s in ln)
        assert "F_XL" in line, s
    assert "F_XXL" in next(ln for ln in ui.splitlines() if "SHELL ACCESS REQUEST" in ln)


# the test hook
def test_auth_disable_is_a_host_hook(spawn):
    dev = spawn(auth=False)
    assert dev.raw(0x43, 0x11, b"echo open")[1:] == (0x91, b"open\n")
    assert dev.raw(0x43, 0x51, bytes([4]))[2][1] & 1 == 0                    # PAIR_INFO tells that the check is off
    assert dev.auth(os.urandom(16), 0x11, b"echo wrapped")[1:] == (0x91, b"wrapped\n")


def test_arm_binary_has_no_test_hook(binary):
    if subprocess.run(["which", "arm-linux-gnueabi-gcc"], capture_output=True).returncode:
        pytest.skip("no ARM cross compiler")
    r = subprocess.run(["make", "-C", str(OTD_DIR), "arm"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    arm = (OTD_DIR / "otd").read_bytes()
    elf = (OTD_DIR / "otd.elf").read_bytes()
    host = (OTD_DIR / "otd_host").read_bytes()
    assert b"OTD_AUTH_DISABLE" in host
    for blob in (arm, elf):
        assert b"OTD_AUTH_DISABLE" not in blob
        assert b"otd-urandom" not in blob                                    # the test source of the random hook is not there either
        assert b"/dev/urandom" in blob                                        # the one random source
    # the source: the switch and every test op are inside #ifdef HOST
    src = (OTD_DIR / "pairing.c").read_text()
    for needle in ("OTD_AUTH_DISABLE", "host_rnd_mode", "op_host("):
        first = src.index(needle)
        assert src.rfind("#ifdef HOST", 0, first) > src.rfind("#endif", 0, first) or src.rfind("#ifdef HOST", 0, first) > src.rfind("#else", 0, first), needle


# fuzz of the parsers
def test_asan_fuzz_of_auth_and_pair_parsers(tmp_path):
    exe = OTD_DIR / "otd_host_asan"
    r = subprocess.run(["make", "-C", str(OTD_DIR), "otd_host_asan"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    work = tmp_path
    rnd = random.Random(20261205)
    for auth_off in (False, True):
        d = work / ("off" if auth_off else "on")
        d.mkdir()
        env = {"PATH": "", "OTD_TMP": str(d), "ASAN_OPTIONS": "exitcode=77:detect_leaks=0", "UBSAN_OPTIONS": "exitcode=78:print_stacktrace=1"}
        if auth_off:
            env["OTD_AUTH_DISABLE"] = "1"
        err = open(d / "stderr.txt", "wb")
        p = subprocess.Popen([str(exe), "-a", str(ASSETS), "-l", "otd.sock", "-t", "14"], cwd=d, env=env, stdout=subprocess.DEVNULL, stderr=err)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(200):
            try:
                otd_fuzz.connect_unix(s, d / "otd.sock")
                break
            except OSError:
                time.sleep(0.05)
        s.settimeout(30)                                                     # only a guard against a hang: an ASAN build next to many parallel tests (coverage run) stalled for more than 5 s
        got = bytearray()

        def drain():                                                         # the replies are read all the time: the device blocks when nobody takes them
            while True:
                try:
                    b = s.recv(65536)
                except (OSError, socket.timeout):
                    if stop.is_set():
                        return
                    continue
                if not b:
                    return
                got.extend(b)
                del got[:-200000]

        import threading
        stop = threading.Event()
        th = threading.Thread(target=drain, daemon=True)
        th.start()

        def exchange(f):
            s.sendall(f)
            time.sleep(0.002)

        safe_inner = [0x00, 0x61, 0x71, 0x72, 0x73, 0x74, 0x77, 0x51, 0x52, 0x55]
        if not auth_off:                                                     # with the check on a random token never passes: the locked commands may be wrapped (head S and C)
            safe_inner += [0x10, 0x11, 0x50, 0x7D, 0x7E]
        for i in range(1500):
            k = rnd.randrange(6)
            if k == 0:
                body = bytes([0]) + os.urandom(rnd.choice([0, 1, 15, 16, 17, 40])) + bytes(rnd.choice(range(32, 127)) for _ in range(rnd.choice([0, 1, 24, 25, 60])))
                f = frame(0x43, 0x51, body)
            elif k == 1:
                f = frame(0x43, 0x51, bytes([rnd.choice([1, 2, 3, 4, 9, 255, 0xF3, 0xF5])]) + os.urandom(rnd.choice([0, 1, 15, 16, 17, 64])))
            elif k == 2:
                f = frame(rnd.choice([0x43, 0x53]), 0x52, os.urandom(rnd.choice([0, 1, 15, 16, 17, 40])) + bytes([rnd.choice(safe_inner)]) + os.urandom(rnd.choice([0, 1, 3, 20])))
            elif k == 3:
                f = frame(0x43, 0x52, os.urandom(rnd.choice([0, 5, 16])))
            elif k == 4:
                f = frame(0x43, 0x52, os.urandom(16) + bytes([0x51]) + bytes([rnd.choice([0, 1, 2, 3, 9])]) + os.urandom(rnd.choice([0, 16, 20])))
            else:
                f = frame(0x43, rnd.choice([0x51, 0x52]), os.urandom(rnd.randrange(0, 80)))
                f = f[:rnd.randrange(4, len(f) + 1)] if rnd.random() < 0.3 else f
            exchange(f)
            if i % 100 == 99:
                s.sendall(bytes(300))
                assert p.poll() is None, (auth_off, i, (d / "stderr.txt").read_text()[-2000:])
        s.sendall(bytes(70000))
        got.clear()
        exchange(frame(0x53, 0x00, b"alive"))
        assert wait_for(lambda: b"alive" in bytes(got), 30), (auth_off, (d / "stderr.txt").read_text()[-2000:])
        if auth_off:
            s.sendall(frame(0x43, 0x7E))                                     # quit is locked: only with the check off it ends the process
        else:
            p.terminate()
        p.wait(10)
        stop.set()
        err.close()
        txt = (d / "stderr.txt").read_bytes()
        assert p.returncode in ((0,) if auth_off else (0, -15)) and not any(m in txt for m in otd_fuzz.SAN_MARKERS), txt[-3000:]
        s.close()

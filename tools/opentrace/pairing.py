"""Client side of the firmware link commands PAIR (0x51) and AUTH (0x52): shell access (link command 0x11) works only for a paired client (docs/host_api.md section 11).

``Scope.pair()`` asks; the user presses the one blinking key (MATH) on the scope; the scope hands out a random 128 bit token only this client can collect.
The token is stored per scope in ``~/.config/opentrace/tokens.json`` (mode 0600, folder 0700), keyed by a non-secret device id. ``tools/ownd_client.shell`` reads it from there.
Measuring, trigger, keys and history need no token.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import tempfile
import time
from pathlib import Path

PAIR_CMD = 0x51
AUTH_CMD = 0x52
# status byte of the replies of PAIR_REQUEST / PAIR_STATUS (target/otd/pairing.c)
OK, PENDING, DENIED, TIMEOUT, LOCKED, BUSY, FULL, STORE, NORAND, BAD, UNKNOWN, NOAUTH = range(12)
STATUS_NAMES = ("ok", "pending", "denied", "timed out", "locked out", "busy", "list full", "storage error", "no random source", "bad request", "unknown request", "not authorized")
LABEL_MAX = 24
TOKEN_LEN = 16
NONCE_LEN = 16
HINT_NO_TOKEN = "run `opentrace pair` and press the blinking MATH key at the scope"


class PairingError(IOError):
    """The scope did not pair this client (or the call failed). ``status`` is the status byte, ``retry_s`` the time the scope names, if any."""

    def __init__(self, message, status=None, retry_s=0):
        super().__init__(message)
        self.status = status
        self.retry_s = retry_s


def config_dir():
    """``$OPENTRACE_CONFIG_DIR`` (tests), else ``$XDG_CONFIG_HOME/opentrace``, else ``~/.config/opentrace``"""
    d = os.environ.get("OPENTRACE_CONFIG_DIR")
    if d:
        return Path(d)
    base = os.environ.get("XDG_CONFIG_HOME")
    return Path(base) / "opentrace" if base else Path.home() / ".config" / "opentrace"


def tokens_path():
    return config_dir() / "tokens.json"


class TokenStore:
    """tokens.json: {"version": 1, "devices": {device id: {"token": hex, "label": text, "created": unix time}}}. Written through a temporary file with mode 0600."""

    def __init__(self, path=None):
        self.path = Path(path) if path else tokens_path()

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise PairingError(f"{self.path} cannot be read ({e}); move it away and pair again") from None
        dev = data.get("devices") if isinstance(data, dict) else None
        return dev if isinstance(dev, dict) else {}

    def get(self, devid):
        e = self.load().get(devid)
        if not isinstance(e, dict):
            return None
        try:
            tok = bytes.fromhex(e.get("token", ""))
        except ValueError:
            return None
        return tok if len(tok) == TOKEN_LEN else None

    def entry(self, devid):
        e = self.load().get(devid)
        return dict(e) if isinstance(e, dict) else None

    def put(self, devid, token, label):
        dev = self.load()
        dev[devid] = {"token": bytes(token).hex(), "label": label, "created": int(time.time())}
        self._write(dev)

    def delete(self, devid):
        dev = self.load()
        if devid in dev:
            del dev[devid]
            self._write(dev)
            return True
        return False

    def _write(self, devices):
        d = self.path.parent
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        fd, tmp = tempfile.mkstemp(prefix=".tokens-", dir=str(d))                 # mkstemp makes the file 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "devices": devices}, f, indent=2, sort_keys=True)
                f.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def default_label():
    """what the scope shows as the name of the program: ``opentrace@<host>``, printable ASCII, at most 24 characters"""
    host = "".join(c if 32 < ord(c) < 127 else "-" for c in socket.gethostname().split(".")[0]) or "pc"
    return ("opentrace@" + host)[:LABEL_MAX]


def check_label(label):
    if not isinstance(label, str) or not 1 <= len(label) <= LABEL_MAX or not all(32 <= ord(c) < 127 for c in label) or not label.strip():
        raise ValueError(f"the label must be 1 to {LABEL_MAX} printable ASCII characters")
    return label


def parse_reply(p):
    """reply of PAIR_REQUEST / PAIR_STATUS: [status][device id 8][seconds u16] then the token (status ok) or a text -> dict"""
    p = bytes(p)
    if len(p) < 11:
        raise PairingError("this scope does not know pairing (the reply is empty): its firmware is older, or it is not the OpenTrace firmware")
    r = {"status": p[0], "name": STATUS_NAMES[p[0]] if p[0] < len(STATUS_NAMES) else f"status {p[0]}",
         "devid": p[1:9].hex(), "secs": p[9] | p[10] << 8}
    if p[0] == OK and len(p) >= 11 + TOKEN_LEN:
        r["token"] = p[11:11 + TOKEN_LEN]
    else:
        r["message"] = p[11:].decode("latin-1")
    return r


class Pairing:
    """The calls of one scope. ``request(cmd, payload, token=None)`` -> reply payload of the link: ``Transport.pair_request``"""

    def __init__(self, request, store=None, sleep=time.sleep, now=time.monotonic):
        self.request, self.store, self.sleep, self.now = request, store or TokenStore(), sleep, now

    def _pair(self, op, payload=b"", token=None):
        return self.request(PAIR_CMD, bytes([op]) + bytes(payload), token)

    def device_id(self):
        """the id of the scope (made up at its first use, not secret): a status call with a nonce nobody sent"""
        return parse_reply(self._pair(1, bytes(NONCE_LEN)))["devid"]

    def pair(self, label=None, timeout=40.0, progress=None, poll=0.5):
        """Ask for shell access and wait for the answer at the scope. Returns {"devid", "label", "path"}; raises PairingError otherwise.
        ``progress(seconds_left, text)`` is called at every look at the scope. The token goes to the store only after the scope handed it over."""
        label = check_label(label if label is not None else default_label())
        nonce = os.urandom(NONCE_LEN)
        r = parse_reply(self._pair(0, nonce + label.encode("ascii")))
        t_end = self.now() + timeout
        while r["status"] == PENDING:
            if progress:
                progress(r["secs"], r.get("message", ""))
            if self.now() >= t_end:
                raise PairingError("no answer at the scope in time (the question stays up for 30 s)", PENDING)
            self.sleep(poll)
            r = parse_reply(self._pair(1, nonce))
        if r["status"] != OK:
            msg = r.get("message") or r["name"]
            if r["status"] in (LOCKED, BUSY) and r["secs"]:
                msg += f" ({r['secs']} s)"
            raise PairingError(f"the scope did not pair this PC: {msg}", r["status"], r["secs"])
        self.store.put(r["devid"], r["token"], label)
        return {"devid": r["devid"], "label": label, "path": str(self.store.path)}

    def token(self, devid=None):
        devid = devid or self.device_id()
        tok = self.store.get(devid)
        if tok is None:
            raise PairingError(f"this PC is not paired with this scope (id {devid}): {HINT_NO_TOKEN}", NOAUTH)
        return devid, tok

    def list(self):
        """the clients the scope knows (labels and times, never tokens), asked with this PC's token"""
        devid, tok = self.token()
        p = bytes(self.request(PAIR_CMD, bytes([2]), tok))
        if len(p) >= 11 and p[0] == NOAUTH:
            raise PairingError("the scope does not accept this PC's token (revoked at the scope?): pair again", NOAUTH)
        if len(p) < 6 or p[0] != OK:
            raise PairingError("unexpected reply to PAIR_LIST")
        count, wall = p[1], struct.unpack("<I", p[2:6])[0]
        rows, o = [], 6
        for _ in range(count):
            created, last, me, ln = struct.unpack("<IIBB", p[o:o + 10])
            rows.append({"label": p[o + 10:o + 10 + ln].decode("latin-1"), "created": created or None, "last_used": last or None, "this_pc": bool(me)})
            o += 10 + ln
        return {"devid": devid, "device_time": wall or None, "clients": rows}

    def revoke(self):
        """this PC's token revokes itself (and is dropped from the store). 'Revoke all' exists only in the menu at the scope."""
        devid, tok = self.token()
        p = bytes(self.request(PAIR_CMD, bytes([3]), tok))
        if len(p) >= 11 and p[0] == NOAUTH:
            self.store.delete(devid)                                           # it was not valid any more: the local copy is useless
            raise PairingError("the scope did not know this token any more; the local copy was removed", NOAUTH)
        if not p or p[0] not in (OK, STORE):
            raise PairingError("unexpected reply to PAIR_REVOKE")
        self.store.delete(devid)
        return {"devid": devid, "revoked": True, "persistent": p[0] == OK}


def stored_token_for(request, store=None):
    """The token this PC holds for the scope behind ``request`` (or None): used by tools/ownd_client.shell when the scope refuses an unwrapped shell command."""
    try:
        pr = Pairing(request, store)
        return pr.store.get(pr.device_id())
    except (PairingError, OSError, ValueError):
        return None

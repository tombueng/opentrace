"""Client for our ownd service (target/ownd.c): fast file upload with retry.
Everything else (echo, shell, read file) uses the same commands as the Hantek protocol (hantek.py)."""
import hashlib
import re
import time

import hantek

hantek.KICK = True      # our service needs the kick after every request
hantek.MIN_COMMAND_GAP = 0.0   # ownd does not need the 100 ms gap of the vendor protocol
CHUNK = 4000


def _request(dso, cmd, payload, retries=6, timeout=1200, token=None):
    """Send and wait for the reply; resend if a frame is lost.
    token (16 bytes): the request goes in the AUTH frame 0x52 [token][cmd][payload] (pairing, docs/host_api.md section 11); the reply is that of the inner request."""
    if token is not None:
        send_cmd, send_payload = 0x52, bytes(token) + bytes([cmd]) + bytes(payload)
    else:
        send_cmd, send_payload = cmd, payload
    for attempt in range(retries):
        dso._send(send_cmd, send_payload, debug=True)
        try:
            return bytes(dso._recv(cmd, debug=True, timeout=timeout))
        except Exception:
            dso._flush()
    raise IOError(f"no reply to 0x{cmd:02x} after {retries} attempts")


# Our firmware (otd) runs the shell (0x11) only for a paired client; without a valid token the reply is 00 01 "not authorized (pair first)".
REFUSAL = b"\x00\x01not authorized (pair first)"
_TOKEN_LINE = re.compile(r"#([0-9a-fA-F]{32})\n")      # "#<token>\n<command>": an explicit token (opentrace --shell-token, transport.shell_payload)


class NotAuthorized(IOError):
    """otd refuses shell and file read/write: this PC is not paired (or the token was revoked at the scope)."""
    otd_refusal = True


def _stored_token(dso):
    """The token this PC has for this scope (~/.config/opentrace/tokens.json), or None."""
    try:
        from opentrace import pairing
    except Exception:
        return None
    return pairing.stored_token_for(lambda cmd, payload, token=None: _request(dso, cmd, payload, retries=2, timeout=1500, token=token))


HINT = ("not authorized (pair first): this scope runs shell commands and file transfers only for a paired PC. Run `python3 -m opentrace --device pair` "
        "and press the blinking MATH key at the scope")
HINT_REVOKED = ("not authorized (pair first): the scope did not accept the stored token (revoked at the scope, or another scope?). "
                "Run `python3 -m opentrace --device pair` again")


def _gated(dso, cmd, payload, timeout=1200, retries=6, token=None):
    """A request that the firmware locks (0x11 shell, 0x50 write file): plain first; when the scope refuses (00 01 "not authorized (pair first)"), with the stored token
    inside an AUTH frame, remembered for this connection. NotAuthorized when there is no token or it is not accepted."""
    token = token or getattr(dso, "_otd_token", None)
    if token is None:
        out = _request(dso, cmd, payload, retries=retries, timeout=timeout)
        if out != REFUSAL:
            return out
        token = _stored_token(dso)
        if token is None:
            raise NotAuthorized(HINT)
        dso._otd_token = token
    out = _request(dso, cmd, payload, retries=retries, timeout=timeout, token=token)
    if out == REFUSAL:
        dso._otd_token = None
        raise NotAuthorized(HINT_REVOKED)
    return out


def shell(dso, command, timeout=3000):
    """Run a shell command on the device. ownd and the vendor program: directly. otd: locked until pairing (_gated); an explicit token as first line "#<hex>"."""
    token = None
    m = _TOKEN_LINE.match(command)
    if m:
        token, command = bytes.fromhex(m.group(1)), command[m.end():]
    return _gated(dso, 0x11, command.encode(), timeout=timeout, token=token).decode(errors="replace")


def read_file(dso, path):
    """Read a file from the device (0x10, header byte S): like shell(); hantek.HantekDSO.read_file with the token in the AUTH frame."""
    token = getattr(dso, "_otd_token", None)
    try:
        return dso.read_file(path, token=token) if token else dso.read_file(path)
    except hantek.ReadRefused:
        if token:
            dso._otd_token = None
            raise NotAuthorized(HINT_REVOKED) from None
    token = _stored_token(dso)
    if token is None:
        raise NotAuthorized(HINT)
    dso._otd_token = token
    try:
        return dso.read_file(path, token=token)
    except hantek.ReadRefused:
        dso._otd_token = None
        raise NotAuthorized(HINT_REVOKED) from None


def write_file(dso, remote, data, progress=False):
    """Upload a file. Returns (seconds, retries); verifies the md5 at the end."""
    hantek.MIN_COMMAND_GAP = 0.0
    for round_ in range(3):
        start = time.time()
        if _gated(dso, 0x50, b"\x00" + remote.encode()):
            raise IOError("creating the file failed")
        total = 0
        for pos in range(0, len(data), CHUNK):
            part = data[pos:pos + CHUNK]
            if _gated(dso, 0x50, b"\x01" + part):
                raise IOError("writing failed")
            total += sum(part)
            if progress and (pos // CHUNK) % 50 == 0:
                print(f"{pos + len(part)}/{len(data)} B", flush=True)
        if _gated(dso, 0x50, b"\x02" + bytes([total & 255])):
            continue                                   # checksum mismatch: start over
        secs = time.time() - start
        remote_md5 = shell(dso, f"md5sum {remote}").split()
        if remote_md5 and remote_md5[0] == hashlib.md5(data).hexdigest():
            return secs, round_
    raise IOError("upload not error-free after 3 passes")

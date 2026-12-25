"""USB frame format of the link protocol / ownd, without hardware (fake USB device)."""
import hashlib
import struct

import pytest

import hantek
import ownd_client


class FakeUsb:
    """Records writes; replays queued replies for read()."""

    def __init__(self):
        self.written, self.queue = [], []

    def write(self, ep, data):
        assert ep == hantek.EP_OUT
        self.written.append(bytes(data))

    def read(self, ep, size, timeout):
        assert ep == hantek.EP_IN
        if not self.queue:
            raise hantek.usb.core.USBError("timeout")
        return self.queue.pop(0)


def frame(head, cmd, payload=b""):
    body = bytes([head]) + struct.pack("<H", 1 + len(payload) + 1) + bytes([cmd]) + payload
    return body + bytes([sum(body) & 255])


@pytest.fixture
def dso(monkeypatch):
    monkeypatch.setattr(hantek, "KICK", False)
    monkeypatch.setattr(hantek, "MIN_COMMAND_GAP", 0.0)
    d = hantek.HantekDSO.__new__(hantek.HantekDSO)          # skip usb.core.find
    d.verbose, d.rbuf, d._last_io, d.dev = False, bytearray(), 0.0, FakeUsb()
    return d


def test_frame_layout(dso):
    dso._send(0x11, b"ls", debug=True)
    sent = dso.dev.written[0]
    assert sent[0] == hantek.HEAD_DEBUG == 0x43
    assert struct.unpack("<H", sent[1:3])[0] == 1 + 2 + 1          # cmd + payload + sum
    assert sent[3] == 0x11 and sent[4:6] == b"ls"
    assert sent[-1] == sum(sent[:-1]) & 255
    assert len(sent) == struct.unpack("<H", sent[1:3])[0] + 3


def test_normal_head_and_empty_payload(dso):
    dso._send(hantek.CMD_ECHO)
    assert dso.dev.written[0] == bytes([0x53, 2, 0, 0, (0x53 + 2) & 255])


def test_kick_frame_follows_every_request(dso, monkeypatch):
    monkeypatch.setattr(hantek, "KICK", True)
    dso._send(0x00, b"\x00x", debug=True)
    assert len(dso.dev.written) == 2
    assert dso.dev.written[1] == frame(0x43, 0x7f)


def test_recv_returns_payload_of_matching_reply(dso):
    dso.dev.queue.append(frame(0x53, 0x80, b"\x00hi"))
    assert dso._recv(0x00) == b"\x00hi"


def test_recv_skips_bad_checksum_and_wrong_command(dso):
    bad = bytearray(frame(0x53, 0x80, b"zz"))
    bad[-1] ^= 0xFF
    dso.dev.queue += [bytes(bad), frame(0x53, 0x91, b"other"), frame(0x53, 0x80, b"good")]
    assert dso._recv(0x00) == b"good"


def test_recv_reassembles_split_packets(dso):
    f = frame(0x43, 0x91, b"output of a command")
    dso.dev.queue += [f[:3], f[3:9], f[9:]]
    assert dso._recv(0x11, debug=True) == b"output of a command"


def test_echo_roundtrip(dso):
    dso.dev.queue.append(frame(0x53, 0x80, b"\x00abc"))
    assert dso.echo(b"abc") == b"abc"


# ownd upload protocol against a simulated ownd

class FakeOwnd(FakeUsb):
    """Understands 0x50 (write file) and 0x11 (shell: md5sum only), like target/ownd.c."""

    def __init__(self, lose_first_reply=False):
        super().__init__()
        self.files, self.cur, self.sum, self.lose = {}, None, 0, lose_first_reply

    def write(self, ep, data):
        super().write(ep, data)
        data = bytes(data)
        if data[3] == 0x7f:                       # kick frame, no reply of its own that matters
            return
        cmd, payload = data[3], data[4:-1]
        reply = b""
        if cmd == 0x50:
            tag, rest = payload[0], payload[1:]
            if tag == 0:
                self.cur, self.sum, self.files[rest.decode()] = rest.decode(), 0, b""
            elif tag == 1:
                self.files[self.cur] += rest
                self.sum += sum(rest)
            elif tag == 2:
                reply = b"" if (self.sum & 255) == rest[0] else b"\x01"
        elif cmd == 0x11:
            path = payload.decode().split()[1]
            reply = f"{hashlib.md5(self.files[path]).hexdigest()}  {path}\n".encode()
        if self.lose:
            self.lose = False
            return
        self.queue.append(frame(data[0], cmd | 0x80, reply))


@pytest.fixture
def ownd(monkeypatch):
    monkeypatch.setattr(hantek, "KICK", True)
    monkeypatch.setattr(hantek, "MIN_COMMAND_GAP", 0.0)
    d = hantek.HantekDSO.__new__(hantek.HantekDSO)
    d.verbose, d.rbuf, d._last_io, d.dev = False, bytearray(), 0.0, FakeOwnd()
    d._flush = lambda: setattr(d, "rbuf", bytearray())     # a flush must not read the fake
    return d


def test_write_file_chunks_and_verifies(ownd):
    data = bytes(range(256)) * 40                           # 10240 B: three chunks of at most 4000
    secs, rounds = ownd_client.write_file(ownd, "/own/x", data)
    assert ownd.dev.files["/own/x"] == data
    assert rounds == 0
    chunk_frames = [w for w in ownd.dev.written if w[3] == 0x50 and w[4] == 1]
    assert len(chunk_frames) == 3
    assert all(len(w) <= 4000 + 6 for w in chunk_frames)


def test_request_resends_after_a_lost_reply(ownd):
    ownd.dev.lose = True
    ownd.dev.files["/f"] = b"abc"
    assert ownd_client.shell(ownd, "md5sum /f").split()[0] == hashlib.md5(b"abc").hexdigest()

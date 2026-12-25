"""tools/afe.py: channels are called 1 and 2, output is labelled (no device needed: a fake link object answers the commands)."""
import struct

import pytest

afe = pytest.importorskip("afe")


class FakeDso:
    def __init__(self, vb=(5, 4), couple=(0, 1), bw=(0, 1), pos=(0, -50), probe=(1, 2), relay=3):
        st = bytes([1, *vb, *couple, *bw]) + struct.pack("<hh", *pos) + struct.pack("<HH", relay, 0)
        status = bytearray(301)
        for c in range(2):
            status[272 + 12 * c + 3] = probe[c]
        self.reply = {0x7C: st, 0x71: bytes(status)}
        self.sent = []

    def _send(self, cmd, payload, debug=False):
        self.sent.append((cmd, bytes(payload)))
        self.last = cmd

    def _recv(self, cmd, debug=False, timeout=0):
        return self.reply[cmd]


def test_describe_labels_channels_volts_coupling_bandwidth_position():
    txt = afe.describe(FakeDso())
    lines = txt.splitlines()
    assert lines[0].startswith("armed: yes")
    assert "CH1: VB 5 = 1 V/div as shown (100 mV at the input x probe 10x), coupling DC, bandwidth limit off (full), position +0 counts (+0.00 div)" in txt
    assert "CH2: VB 4 = 5 V/div as shown (50 mV at the input x probe 100x), coupling AC, bandwidth limit 20 MHz, position -50 counts (-2.00 div)" in txt
    assert "relay-bit changes in the last 10 minutes: 3 of 40 (left: 37)" in txt


def test_channel_numbers():
    assert afe.channel(["1"], 0, False) == 0 and afe.channel(["2"], 0, False) == 1
    with pytest.raises(SystemExit, match="channel 0 does not exist"):
        afe.channel(["0"], 0, False)
    with pytest.raises(SystemExit):
        afe.channel(["3"], 0, False)
    assert afe.channel(["0"], 0, True) == 0 and afe.channel(["1"], 0, True) == 1


def test_help_names_the_channels(capsys):
    assert afe.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "CHANNELS ARE CALLED 1 AND 2" in out and "--zero-based" in out


def test_channel_zero_is_refused_before_anything_is_sent(capsys):
    with pytest.raises(SystemExit, match="channel 0"):
        afe.main(["bw", "0", "on", "--i-understand"])

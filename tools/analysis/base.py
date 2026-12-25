"""Common result type of the bus decoders."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DecodeResult:
    protocol: str                       # "UART", "CAN", "WS2812", "DMX512", "I2C", "SPI", "1-Wire"
    confidence: float                   # ranking score 0..1 (not a probability)
    reasons: list = field(default_factory=list)
    params: dict = field(default_factory=dict)
    frames: list = field(default_factory=list)
    text: str = ""                      # one-line human readable decode (terminal text, ID list ...)
    partial: bool = False               # record starts or ends inside a message / telegram
    notes: list = field(default_factory=list)
    source: str = "ch1"                 # "ch1", "ch2" or "pair"
    variant: str = ""                   # e.g. "RS-232", "RS-485", "8N1"

    @property
    def bit_ns(self):
        return self.params.get("bit_ns")

    def label(self):
        return f"{self.protocol}{' ' + self.variant if self.variant else ''}"

    def __repr__(self):
        return (f"DecodeResult({self.label()!r}, conf={self.confidence:.2f}, partial={self.partial}, "
                f"params={self.params}, reasons={self.reasons})")


def fmt_rate(bps):
    if bps >= 1e6:
        return f"{bps / 1e6:.3g} Mbit/s"
    if bps >= 1e3:
        return f"{bps / 1e3:.6g} kbit/s"
    return f"{bps:.4g} bit/s"


PRINTABLE_ESC = {10: "\\n", 13: "\\r", 9: "\\t", 0: "\\0"}


def bytes_to_text(data):
    return "".join(chr(b) if 32 <= b < 127 else PRINTABLE_ESC.get(b, f"\\x{b:02X}") for b in data)

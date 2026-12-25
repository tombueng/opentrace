"""Record: one acquisition (up to two 8-bit channels of 4064 samples)."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import _tb


@dataclass
class Record:
    ch1: np.ndarray | None
    ch2: np.ndarray | None
    timebase: int
    period_ns: float
    trigger_index: int = _tb.TRIGGER_INDEX
    triggered: bool = True              # False: forced by auto trigger (no real trigger event)
    timestamp_s: float = 0.0            # device/simulator time of the end of the acquisition
    info: dict = field(default_factory=dict)
    raw1: np.ndarray | None = None      # data before spike removal (same object as ch1 if raw capture)
    raw2: np.ndarray | None = None
    vdiv: tuple = (1.0, 1.0)            # volts per division at the time of capture (probe included)
    index: int = 0                      # running number within a capture series
    probe: tuple | None = None          # probe factors of the scope at the time of capture (None: not readable, assumed 1x)
    vdiv_source: str = "software"       # 'device': vdiv was read from the scope; 'software': a number given by the user
    zero: tuple = (0.0, 0.0)            # the count that is 0 V per channel (vertical position at the time of capture)

    @property
    def n(self):
        return len(self.ch1 if self.ch1 is not None else self.ch2)

    def channel(self, ch=1):
        x = self.ch1 if ch in (1, "ch1") else self.ch2
        if x is None:
            raise ValueError(f"channel {ch} not in record")
        return x

    @property
    def record_ns(self):
        return self.n * self.period_ns

    def time_ns(self):
        """Time axis in ns relative to the trigger point."""
        return (np.arange(self.n) - self.trigger_index) * self.period_ns

    def volts(self, ch=1):
        v = self.vdiv[0 if ch in (1, "ch1") else 1]
        return (self.channel(ch).astype(float) - self.zero_of(ch)) / _tb.COUNTS_PER_DIV * v

    def zero_of(self, ch=1):
        """the count that is 0 V on this channel"""
        return self.zero[0 if ch in (1, "ch1") else 1]

    def counts_to_volts(self, counts, ch=1):
        """absolute level in volts of a count value (differences of counts: multiply by volts per count instead)"""
        return (counts - self.zero_of(ch)) / _tb.COUNTS_PER_DIV * self.vdiv[0 if ch in (1, "ch1") else 1]

    def to_dict(self, samples="full"):
        """JSON friendly dict.  samples: 'full' | 'none' | 'minmax:K' | 'edges' | 'lossless' (base64)."""
        from . import compress as cz
        d = {"index": self.index, "timebase": self.timebase, "period_ns": self.period_ns, "n": self.n,
             "trigger_index": self.trigger_index, "triggered": self.triggered, "timestamp_s": self.timestamp_s,
             "vdiv": list(self.vdiv), "vdiv_v": list(self.vdiv), "probe": list(self.probe) if self.probe else None, "vdiv_source": self.vdiv_source,
             "counts_per_div": _tb.COUNTS_PER_DIV, "time_per_div_s": _tb.time_per_div_s(self.timebase),
             "zero_counts": list(self.zero), "volts_per_count": [v / _tb.COUNTS_PER_DIV for v in self.vdiv],
             "units": "samples ch1/ch2 are raw ADC counts; volts = (count - zero_counts[ch]) * volts_per_count[ch]; time_s = (i - trigger_index) * period_ns * 1e-9"}
        for name in ("ch1", "ch2"):
            x = getattr(self, name)
            if x is None or samples == "none":
                continue
            if samples == "full":
                d[name] = x.astype(int).tolist()
            elif samples.startswith("minmax"):
                k = int(samples.split(":")[1]) if ":" in samples else 16
                mn, mx = cz.decimate_minmax(x, k)
                d[name + "_min"], d[name + "_max"], d["decimation"] = mn.tolist(), mx.tolist(), k
                c = int(name[2])
                for tag, a in (("_min_v", mn), ("_max_v", mx)):
                    d[name + tag] = [round(float(self.counts_to_volts(float(q), c)), 5) for q in a]
            elif samples == "edges":
                d[name + "_edges"] = cz.edge_list(x)
            elif samples == "lossless":
                import base64
                d[name + "_b64"] = base64.b64encode(cz.compress_lossless(x)).decode()
            else:
                raise ValueError(f"unknown samples mode {samples!r}")
        return d

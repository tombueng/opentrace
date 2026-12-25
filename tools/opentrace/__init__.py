"""OpenTrace host library: Scope API, simulator and device transport for the DSO5072P firmware.

    from opentrace import Scope
    sc = Scope.sim("sine", freq=2e3)       # no hardware needed
    rec = sc.grab(); print(sc.measure(rec)["freq_hz"])
"""
from .record import Record
from .scope import AcquisitionTimeout, AnalysisMissing, Scope, SearchResult, SweepResult
from .transport import OwndTransport, SimTransport, Transport, TransportError
from . import compress, sources

__all__ = ["Scope", "Record", "Transport", "OwndTransport", "SimTransport", "TransportError", "AcquisitionTimeout",
           "AnalysisMissing", "SweepResult", "SearchResult", "compress", "sources"]

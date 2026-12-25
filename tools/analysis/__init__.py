"""Hardware independent analysis of 8-bit scope records."""
from . import signal, classify, base, uart, dmx, can, ws2812, i2c, spi, onewire, buses, assist, autodet, stack, stitch  # noqa: F401
from .classify import analyze, SignalInfo, Candidate          # noqa: F401
from .buses import detect_buses                              # noqa: F401
from .assist import analyze_capture, build_insights, suggest_timebase      # noqa: F401
from .autodet import autodetect, AutodetectResult                  # noqa: F401
from .stitch import stitch_records, StitchResult                  # noqa: F401

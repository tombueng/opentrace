"""
Hantek DSO5000P (Tekway DST1000) USB driver, Python 3.

Protocol documentation and other clients:
  https://elinux.org/Das_Oszi_Protocol
  https://github.com/onnokort/dsoc              (py2)
  https://github.com/titos-carrasco/DSO5102P-Python

Wire format:
    [head][len_lo][len_hi][cmd][data ...][checksum]
    head     0x53 normal, 0x43 debug
    len      1 (cmd) + len(data) + 1 (checksum)
    checksum sum of all preceding bytes & 0xFF
    reply    same framing, reply_cmd == cmd | 0x80

Endpoints on the DSO5072P: bulk OUT 0x02, bulk IN 0x81, 512 byte max packet.
"""

import os
import statistics
import struct
import sys
import time

import usb.core
import usb.util

try:  # only needed on Windows; on Linux the system libusb is enough
    import libusb_package
except ImportError:
    libusb_package = None

VID, PID = 0x049F, 0x505A
EP_OUT, EP_IN = 0x02, 0x81

HEAD_NORMAL = 0x53
HEAD_DEBUG = 0x43

CMD_ECHO = 0x00
CMD_READ_SETTINGS = 0x01
CMD_READ_SAMPLES = 0x02
CMD_READ_FILE = 0x10
CMD_SHELL = 0x11  # debug head
CMD_CONTROL = 0x12  # [0x00,stop] acq  /  [0x01,lock] panel
CMD_KEY = 0x13
CMD_SCREENSHOT = 0x20
CMD_SYSTIME = 0x21

# Front panel keys, index = key number (0-based).
KEYS = [
    "FN-0", "FN-1", "FN-2", "FN-3", "FN-4", "FN-5", "FN-6", "FN-7",
    "FN-MLEFT", "FN-MRIGHT", "FN-MZERO",
    "MENU-SR", "MENU-MEASURE", "MENU-ACQUIRE", "MENU-UTILITY",
    "MENU-CURSOR", "MENU-DISPLAY",
    "CT-AUTOSET", "CT-SINGLESEQ", "CT-RS", "CT-HELP", "CT-DS", "CT-STU",
    "VT-MATH-MENU",
    "VT-CH1-MENU", "VT-CH1-PSUB", "VT-CH1-PADD", "VT-CH1-PZERO",
    "VT-CH1-VBSUB", "VT-CH1-VBADD",
    "VT-CH2-MENU", "VT-CH2-PSUB", "VT-CH2-PADD", "VT-CH2-PZERO",
    "VT-CH2-VBSUB", "VT-CH2-VBADD",
    "HZ-MENU", "HZ-PSUB", "HZ-PADD", "HZ-PZERO", "HZ-TBSUB", "HZ-TBADD",
    "TG-MENU", "TG-PSUB", "TG-PADD", "TG-PZERO", "TG-PHALF", "TG-FORCE",
    "TG-PROBECHECK",
]
KEY_INDEX = {name: i for i, name in enumerate(KEYS)}

# Enum decodings for the settings blob.
COUPLING = ["DC", "AC", "GND"]
TRIG_STATE = ["stop", "ready", "auto", "trig'd", "scan", "astop", "armed"]
TRIG_SOURCE = ["CH1", "CH2", "EXT", "EXT/5", "AC50"]
TRIG_TYPE = ["edge", "video", "pulse", "slope", "overtime", "alt"]
TRIG_MODE = ["auto", "normal"]
TRIG_COUPLING = ["DC", "AC", "noise-rej", "HF-rej", "LF-rej"]
TRIG_EDGE = ["rising", "falling"]
PHASE = ["non-inverted", "inverted"]

# volts/div ladder: 2/5/10 mV .. 20 V
VOLTS_DIV = [v * 10 ** d for d in range(4) for v in (0.002, 0.005, 0.010)]
# timebase ladder: 2/4/8 ns .. 40 s
TIME_DIV = [t * 10 ** d for d in range(11) for t in (2e-9, 4e-9, 8e-9)]

STRUCT_FOR_WIDTH = {1: "<B", 2: "<h", 8: "<Q"}

# Screen geometry of the sample record, measured against the scope's own readings of its 1 kHz probe-comp output:
#   horizontal  3200 samples span 16 divisions -> 200 samples/div. Only this value reproduces the 1.000 kHz the
#               instrument's own counter reports (18 / 19.2 / 20 divisions would give 889 / 833 / 800 Hz).
#               The frequency stays 1000.0 Hz across every menu state tried. Untested: a state with the menu
#               confirmed off; revisit if a wide-timebase reading looks off.
#   vertical    the int8 range (-128..127) spans 10 divisions -> 25.6 counts/div. Anchored on the scope's Mean
#               reading, not on Pk-Pk (probe overshoot inflates Pk-Pk); a fit against the mean gives 25.80 counts/div.
SAMPLES_PER_DIV = 200.0
COUNTS_PER_DIV = 25.6

# The scope silently drops commands that arrive back-to-back.
MIN_COMMAND_GAP = 0.1  # seconds
KICK = False           # True when talking to our own service ownd (see _send)
MAX_RETRIES = 4


class ReadRefused(IOError):
    """otd refused the file read: this PC is not paired (docs/host_api.md section 11); the text is the scope's"""


class ProtocolError(IOError):
    pass


class HantekDSO:
    def __init__(self, verbose=False):
        if os.environ.get("OPENTRACE_NO_DEVICE"):          # set by the test suite: no test may ever reach a scope that happens to be plugged in
            raise IOError("access to the scope is switched off (OPENTRACE_NO_DEVICE)")
        self.verbose = verbose
        self.rbuf = bytearray()
        self._last_io = 0.0
        # Windows/macOS: the libusb bundled with the libusb-package wheel; otherwise (Linux) pyusb finds the system libusb.
        backend = libusb_package.get_libusb1_backend() if libusb_package else None
        self.dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
        if self.dev is None:
            raise ProtocolError(
                f"No Hantek DSO found ({VID:04x}:{PID:04x}). "
                "Is it powered on and connected via the rear USB-B port?"
            )
        # Linux binds cdc_subset (USB network) to this ID: detach the driver. Windows (WinUSB) and macOS have no
        # kernel driver on this interface, so the step is skipped there.
        if sys.platform.startswith("linux"):
            try:
                active = self.dev.is_kernel_driver_active(0)
            except NotImplementedError:
                active = False
            if active:
                self.dev.detach_kernel_driver(0)
        # SET_CONFIGURATION only when needed, otherwise the next request is lost.
        try:
            self.dev.get_active_configuration()
        except usb.core.USBError:
            self.dev.set_configuration()
        self._flush()
        self.schema = None  # filled by load_schema()

    # transport

    def _log(self, *a):
        if self.verbose:
            print(*a)

    def _flush(self):
        """Drain anything the scope still has queued from a previous session."""
        self.rbuf = bytearray()
        while True:
            try:
                self.dev.read(EP_IN, 0x10000, 200)
            except usb.core.USBError:
                break

    def _pace(self):
        """The scope drops commands that arrive too close together."""
        gap = time.monotonic() - self._last_io
        if gap < MIN_COMMAND_GAP:
            time.sleep(MIN_COMMAND_GAP - gap)

    def _send(self, cmd, data=b"", debug=False):
        data = bytes(data)
        head = HEAD_DEBUG if debug else HEAD_NORMAL
        length = 1 + len(data) + 1
        pkt = bytearray([head]) + struct.pack("<H", length) + bytearray([cmd]) + data
        pkt.append(sum(pkt) & 0xFF)
        self._log(f"-> {pkt[:8].hex(' ')} ({len(pkt)} bytes)")
        self._pace()
        self.dev.write(EP_OUT, pkt)
        if KICK:
            # ownd: the scope's USB gadget holds an answer back until the next packet arrives. A tiny
            # frame with an unknown command (0x7f) pushes it out; its own empty answer is skipped later.
            kick = bytearray([head, 2, 0, 0x7f])
            kick.append(sum(kick) & 0xFF)
            self.dev.write(EP_OUT, kick)
        self._last_io = time.monotonic()

    def _recv(self, cmd, debug=False, timeout=2000):
        """Return the payload of the next reply packet for `cmd`."""
        head = HEAD_DEBUG if debug else HEAD_NORMAL
        want = cmd | 0x80
        while True:
            while len(self.rbuf) < 4:
                self.rbuf += bytearray(self.dev.read(EP_IN, 0x10000, timeout))
            # need the full packet in the buffer
            end = self.rbuf[1] + 256 * self.rbuf[2] + 2  # index of checksum byte
            while len(self.rbuf) <= end:
                self.rbuf += bytearray(self.dev.read(EP_IN, 0x10000, timeout))

            pkt_head, pkt_cmd = self.rbuf[0], self.rbuf[3]
            chk_ok = self.rbuf[end] == (sum(self.rbuf[:end]) & 0xFF)
            payload = bytes(self.rbuf[4:end])
            self.rbuf = self.rbuf[end + 1:]

            if pkt_head != head or pkt_cmd != want or not chk_ok:
                self._log(
                    f"<- skip head=0x{pkt_head:02x} cmd=0x{pkt_cmd:02x} chk_ok={chk_ok}"
                )
                continue
            self._log(f"<- 0x{pkt_cmd:02x} payload {len(payload)} bytes")
            self._last_io = time.monotonic()
            return payload

    def _xfer(self, cmd, data=b"", debug=False, timeout=2000):
        """Send and receive, retrying with a resync on a stalled transfer."""
        last = None
        for attempt in range(MAX_RETRIES):
            try:
                self._send(cmd, data, debug)
                return self._recv(cmd, debug, timeout)
            except (usb.core.USBError, ProtocolError) as e:
                last = e
                self._log(f"!! cmd 0x{cmd:02x} attempt {attempt + 1} failed: {e}; resyncing")
                self._flush()
        raise ProtocolError(f"cmd 0x{cmd:02x} failed after {MAX_RETRIES} attempts: {last}")

    def _bulk_in(self, cmd, sample_mode=False, channel=0):
        """Multi-packet transfer: 0x00 = header, 0x01 = chunk, 0x02 = end."""
        out = bytearray()
        while True:
            r = self._recv(cmd, timeout=5000)
            tag = r[0]
            if tag == 0x00:  # length announcement (sample transfers only)
                continue
            if tag == 0x01:
                out += r[2:] if sample_mode else r[1:]
            elif tag == 0x02:
                return bytes(out)
            elif tag == 0x03 and cmd == CMD_READ_FILE:           # 03 01 "not authorized (pair first)": our firmware's refusal of the file read
                raise ReadRefused(bytes(r[2:]).decode(errors="replace"))
            else:
                raise ProtocolError(f"bad bulk tag 0x{tag:02x}")

    # commands

    def echo(self, payload=b"sync"):
        # The scope mirrors the whole payload back, including the leading 0x00.
        sent = b"\x00" + bytes(payload)
        r = self._xfer(CMD_ECHO, sent)
        if bytes(r) != sent:
            raise ProtocolError(f"echo mismatch: sent {sent!r}, got {bytes(r)!r}")
        return bytes(r[1:])

    def read_file(self, path, token=None):
        """token (16 bytes): for a paired client of otd the request goes inside an AUTH frame (0x52, head S like the read itself)"""
        if token is not None:
            self._send(0x52, bytes(token) + bytes([CMD_READ_FILE]) + b"\x00" + path.encode())
        else:
            self._send(CMD_READ_FILE, b"\x00" + path.encode())
        return self._bulk_in(CMD_READ_FILE)

    def acquisition(self, run=True):
        self._xfer(CMD_CONTROL, bytes([0x00, 0x00 if run else 0x01]))

    def lock_panel(self, lock=True):
        self._xfer(CMD_CONTROL, bytes([0x01, 0x01 if lock else 0x00]))

    def key(self, name, value=1):
        if name not in KEY_INDEX:
            raise KeyError(f"unknown key {name!r}")
        self._xfer(CMD_KEY, bytes([KEY_INDEX[name], value]))

    def system_time(self):
        r = self._xfer(CMD_SYSTIME)
        year = r[1] * 0xFF + r[0] + 7
        return f"{year:04d}-{r[2]:02d}-{r[3]:02d} {r[4]:02d}:{r[5]:02d}:{r[6]:02d}"

    def shell(self, cmdline):
        """Runs on the scope's Linux. Read-only commands only, please."""
        return self._xfer(CMD_SHELL, cmdline.encode(), debug=True,
                          timeout=30000).decode(errors="replace")

    # settings

    def load_schema(self, path=None):
        """Load the settings schema from the saved /protocol.inf of this device (local only, no device access)."""
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                    "firmware", "device", "rootfs", "protocol.inf")
        with open(path) as fh:
            text = fh.read()
        self.schema_source = os.path.basename(path)
        self.schema = self._parse_schema(text)
        return self.schema

    def _parse_schema(self, text):
        fields = []
        for line in text.splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            name = parts[0].strip("[]")
            if name in ("TOTAL", "START", "END"):
                continue
            fields.append((name, int(parts[1])))
        self.schema = fields
        return fields

    def read_settings(self):
        if self.schema is None:
            self.load_schema()
        blob = self._xfer(CMD_READ_SETTINGS)
        raw, off = {}, 0
        for name, width in self.schema:
            if off + width > len(blob):
                break
            raw[name] = struct.unpack_from(STRUCT_FOR_WIDTH[width], blob, off)[0]
            off += width
        return raw, self._decode(raw)

    @staticmethod
    def _decode(raw):
        def pick(table, key):
            v = raw.get(key)
            return table[v] if v is not None and v < len(table) else v

        d = {
            "trig_state": pick(TRIG_STATE, "TRIG-STATE"),
            "trig_type": pick(TRIG_TYPE, "TRIG-TYPE"),
            "trig_source": pick(TRIG_SOURCE, "TRIG-SRC"),
            "trig_mode": pick(TRIG_MODE, "TRIG-MODE"),
            "trig_coupling": pick(TRIG_COUPLING, "TRIG-COUP"),
            "trig_slope": pick(TRIG_EDGE, "TRIG-EDGE-SLOPE"),
            "trig_vpos_raw": raw.get("TRIG-VPOS"),
            "trig_frequency_hz": raw.get("TRIG-FREQUENCY", 0) * 1e-3,
            "timebase_s_div": (
                TIME_DIV[raw["HORIZ-TB"]] if raw.get("HORIZ-TB", 99) < len(TIME_DIV) else None
            ),
        }
        for ch in (1, 2):
            vb = raw.get(f"VERT-CH{ch}-VB")
            d[f"ch{ch}"] = {
                "on": bool(raw.get(f"VERT-CH{ch}-DISP")),
                "volts_div": VOLTS_DIV[vb] if vb is not None and vb < len(VOLTS_DIV) else vb,
                "coupling": pick(COUPLING, f"VERT-CH{ch}-COUP"),
                "probe": 10 ** raw.get(f"VERT-CH{ch}-PROBE", 0),
                "bw_limit_20mhz": bool(raw.get(f"VERT-CH{ch}-20MHZ")),
                "pos_raw": raw.get(f"VERT-CH{ch}-POS"),
            }
        return d

    # write-then-verify servo
    # There is no "set timebase to X" command; the only way in is simulated front-panel keys. Every setting is
    # readable, so press a key, poll until the readback moves, repeat until on target.

    def _settle(self, field, previous, timeout=2.0):
        """Poll until `field` differs from `previous`. Returns the new value."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw, _ = self.read_settings()
            if raw.get(field) != previous:
                return raw.get(field)
        return previous  # never moved: we are at an end stop

    def set_field(self, field, target, key_down, key_up, max_steps=48):
        """Drive an indexed setting to `target` with keys, verifying each step."""
        raw, _ = self.read_settings()
        cur = raw.get(field)
        for _ in range(max_steps):
            if cur == target:
                return cur
            for _ in range(3):  # a lost key press is not an end stop
                self.key(key_up if target > cur else key_down)
                time.sleep(1.2)  # querying right after the press makes the key press get lost
                moved = self._settle(field, cur, timeout=3.0)
                if moved != cur:
                    break
            else:
                raise ProtocolError(
                    f"{field} stuck at {cur}, cannot reach {target} (end stop?)"
                )
            cur = moved
        raise ProtocolError(f"{field}: stopped at {cur}, never reached {target}")

    @staticmethod
    def _nearest(ladder, value):
        return min(range(len(ladder)), key=lambda i: abs(ladder[i] - value))

    def set_timebase(self, seconds_per_div):
        idx = self._nearest(TIME_DIV, seconds_per_div)
        self.set_field("HORIZ-TB", idx, "HZ-TBSUB", "HZ-TBADD")
        return TIME_DIV[idx]

    def set_volts_div(self, channel, volts_per_div):
        idx = self._nearest(VOLTS_DIV, volts_per_div)
        self.set_field(
            f"VERT-CH{channel}-VB", idx,
            f"VT-CH{channel}-VBSUB", f"VT-CH{channel}-VBADD",
        )
        return VOLTS_DIV[idx]

    def approach_field(self, field, target, key_down, key_up, max_steps=80):
        """Servo a *continuous* setting (step size is not 1 and varies with V/div).

        Walks toward the target and stops as soon as it stops improving, i.e. on
        overshoot or at an end stop. Returns whatever the scope actually landed
        on, which may not be the target. The caller checks; we never pretend.
        """
        raw, _ = self.read_settings()
        cur = raw.get(field)
        for _ in range(max_steps):
            if cur == target:
                return cur
            err = abs(cur - target)
            self.key(key_up if target > cur else key_down)
            new = self._settle(field, cur)
            if new == cur:
                return cur  # end stop, cannot get closer
            if abs(new - target) >= err:
                return new  # overshot; this is as close as the step size allows
            cur = new
        return cur

    def set_trigger_level_raw(self, vpos):
        return self.approach_field("TRIG-VPOS", vpos, "TG-PSUB", "TG-PADD")

    def trigger_level_to_signal_half(self):
        """TG-PHALF: put the trigger at 50% of the current signal. Very handy."""
        raw, _ = self.read_settings()
        self.key("TG-PHALF")
        return self._settle("TRIG-VPOS", raw["TRIG-VPOS"])

    DONE_STATES = ["stop", "trig'd", "astop"]

    def single_shot(self, force=True):
        """Arm a single acquisition and block until the scope reports it stopped.

        A flat DC signal (a power rail, an idle bus) never crosses the trigger
        level, so the scope never finishes a record and this would hang forever.
        With `force`, the trigger is forced after the arm times out, which is
        what makes rails measurable at all.
        """
        self.key("CT-SINGLESEQ")
        try:
            return self.wait_trig_state(self.DONE_STATES, timeout=2.0)
        except TimeoutError:
            if not force:
                raise
            self.key("TG-FORCE")
            return self.wait_trig_state(self.DONE_STATES, timeout=5.0)

    def force_acquire(self, timeout=5.0):
        """Complete one acquisition regardless of whether a trigger edge exists."""
        self.acquisition(run=True)
        self.key("CT-SINGLESEQ")
        self.key("TG-FORCE")
        return self.wait_trig_state(self.DONE_STATES, timeout=timeout)

    def ensure_record(self, timeout=5.0):
        """Guarantee there is a finished acquisition to read samples from.

        Without a finished record the scope answers a sample request with a bare
        `03 00` status packet, which surfaces as "bad bulk tag 0x03". Callers that
        want numbers (measure/capture) should go through this first.
        """
        _, s = self.read_settings()
        if s["trig_state"] in self.DONE_STATES:
            return s["trig_state"]
        return self.force_acquire(timeout)

    def wait_trig_state(self, states, timeout=10.0, poll=0.05):
        """Poll TRIG-STATE until it is one of `states`. This is the done-handshake."""
        if isinstance(states, str):
            states = [states]
        deadline = time.time() + timeout
        while time.time() < deadline:
            _, s = self.read_settings()
            if s["trig_state"] in states:
                return s["trig_state"]
            time.sleep(poll)
        raise TimeoutError(f"trig state never reached {states}")

    # data

    def read_samples(self, channel, retries=6):
        """Signed samples for channel 0 (CH1) or 1 (CH2), display-derived.

        Retries behind a flush: a leftover packet from an earlier command
        desynchronises the bulk endpoint and shows up as a bad tag.
        """
        for attempt in range(retries):
            try:
                self._send(CMD_READ_SAMPLES, bytes([0x01, channel & 0x01]))
                data = self._bulk_in(CMD_READ_SAMPLES, sample_mode=True,
                                     channel=channel)
                return [b - 256 if b > 127 else b for b in data]
            except ProtocolError:
                if attempt == retries - 1:
                    raise
                self._flush()
                time.sleep(0.3)

    def screenshot(self):
        """800x480. The scope sends 16 bits per pixel; the index is the low byte."""
        self._send(CMD_SCREENSHOT)
        return self._bulk_in(CMD_SCREENSHOT)

    # measurement

    def capture(self, channel=1):
        """One acquisition, returned in volts and seconds. This is the whole point."""
        raw, s = self.read_settings()
        ch = s[f"ch{channel}"]
        volts_per_count = ch["volts_div"] * ch["probe"] / COUNTS_PER_DIV
        dt = s["timebase_s_div"] / SAMPLES_PER_DIV

        samples = self.read_samples(channel - 1)
        return {
            "volts": [x * volts_per_count for x in samples],
            "dt": dt,
            "t": [i * dt for i in range(len(samples))],
            "raw": samples,
            "volts_div": ch["volts_div"] * ch["probe"],
            "time_div": s["timebase_s_div"],
            "settings": s,
        }

    def measure(self, channel=1):
        """Physical measurements computed from the record.

        Levels use the median of the high and low populations, not min/max, so
        overshoot and noise spikes do not contaminate them. `vpp_peak` is the
        naive extreme-to-extreme value, kept alongside so the difference between
        the two (i.e. the overshoot) stays visible instead of being hidden.
        """
        cap = self.capture(channel)
        v, dt = cap["volts"], cap["dt"]
        if not v:
            return None

        lo_x, hi_x = min(v), max(v)
        mid = (lo_x + hi_x) / 2.0
        highs = [x for x in v if x > mid]
        lows = [x for x in v if x <= mid]
        v_high = statistics.median(highs) if highs else mid
        v_low = statistics.median(lows) if lows else mid
        amplitude = v_high - v_low

        m = {
            "v_high": v_high,
            "v_low": v_low,
            "vpp_flat": amplitude,
            "vpp_peak": hi_x - lo_x,
            "overshoot_pct": ((hi_x - lo_x) / amplitude - 1) * 100 if amplitude else None,
            "v_mean": statistics.fmean(v),
            "v_rms": (statistics.fmean(x * x for x in v)) ** 0.5,
            "dt": dt,
            "record_s": len(v) * dt,
            "samples": len(v),
        }

        if amplitude < 4 * cap["volts_div"] / COUNTS_PER_DIV:
            m["warning"] = "signal spans only a few counts; scale it up before trusting this"

        # Timing, from mid-level crossings with hysteresis.
        level = (v_high + v_low) / 2.0
        hyst = amplitude * 0.2
        rising, armed = [], False
        for i in range(1, len(v)):
            if v[i] < level - hyst:
                armed = True
            elif armed and v[i - 1] < level <= v[i]:
                frac = (level - v[i - 1]) / (v[i] - v[i - 1])
                rising.append((i - 1 + frac) * dt)
                armed = False
        if len(rising) >= 2:
            periods = [b - a for a, b in zip(rising, rising[1:])]
            period = statistics.fmean(periods)
            m["period"] = period
            m["frequency"] = 1.0 / period if period else None
            m["period_jitter"] = statistics.pstdev(periods) if len(periods) > 1 else 0.0
            m["cycles"] = len(periods)
            m["duty"] = sum(1 for x in v if x > level) / len(v)
        return m

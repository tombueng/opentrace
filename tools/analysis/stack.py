"""Decoder stacking: meaning instead of hex, as small plug-ins on top of the bus decoders.

* I2C: names of well-known device addresses (table, extensible) and a few register readings.
* CAN: message and signal names from a loadable JSON list (``CanDb``).
* UART: AT command lines and Modbus RTU frames (function names, CRC16 check).

Everything here works on plain values (bytes, ints), never on samples, so it can be tested without a signal.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# I2C
I2C_DEVICES = {
    0x1E: "HMC5883L / QMC5883 magnetometer",
    0x20: "PCF8574 / MCP23008 I/O expander", 0x21: "PCF8574 / MCP23008 I/O expander",
    0x22: "PCF8574 / MCP23008 I/O expander", 0x23: "BH1750 light sensor / PCF8574",
    0x24: "PCF8574 / MCP23008 I/O expander", 0x25: "PCF8574 / MCP23008 I/O expander",
    0x26: "PCF8574 / MCP23008 I/O expander", 0x27: "PCF8574 LCD backpack",
    0x29: "VL53L0X / TSL2561 light or distance sensor",
    0x38: "FT6236 touch / PCF8574A", 0x39: "TSL2561 / APDS-9960", 0x3C: "SSD1306 OLED display",
    0x3D: "SSD1306 OLED display", 0x40: "INA219 / Si7021 / HTU21 / PCA9685",
    0x44: "SHT3x temperature + humidity sensor", 0x45: "SHT3x temperature + humidity sensor",
    0x48: "temperature sensor (LM75 / TMP102) or ADS1115 ADC", 0x49: "temperature sensor (LM75 / TMP102) or ADS1115 ADC",
    0x4A: "temperature sensor (LM75 / TMP102) or ADS1115 ADC", 0x4B: "temperature sensor (LM75 / TMP102) or ADS1115 ADC",
    0x4C: "temperature sensor (LM75)", 0x4D: "temperature sensor (LM75)", 0x4E: "temperature sensor (LM75)",
    0x4F: "temperature sensor (LM75)",
    0x50: "24Cxx EEPROM", 0x51: "24Cxx EEPROM", 0x52: "24Cxx EEPROM", 0x53: "24Cxx EEPROM / ADXL345",
    0x54: "24Cxx EEPROM", 0x55: "24Cxx EEPROM", 0x56: "24Cxx EEPROM", 0x57: "24Cxx EEPROM",
    0x5A: "CCS811 / MLX90614", 0x5C: "BH1750 (ADDR high) / AM2320", 0x60: "MCP4725 DAC / Si5351 / SI1145",
    0x62: "SCD30 / SCD4x CO2 sensor",
    0x68: "DS3231 / DS1307 RTC or MPU-6050 IMU", 0x69: "MPU-6050 IMU", 0x6B: "LSM6DS3 / BMI160",
    0x70: "TCA9548A I2C multiplexer / HT16K33", 0x76: "BME280 / BMP280 pressure sensor",
    0x77: "BME280 / BMP280 / BMP180 pressure sensor",
}
_I2C_USER: dict = {}


def register_i2c_device(addr, name):
    """Add or override a name (7 bit address)."""
    _I2C_USER[int(addr)] = str(name)


def i2c_name(addr):
    if addr is None:
        return None
    if addr in _I2C_USER:
        return _I2C_USER[addr]
    if addr == 0:
        return "general call"
    if addr <= 0x07 or addr >= 0x78:
        return "reserved address"
    return I2C_DEVICES.get(addr)


def i2c_annotate(addr, rw, data):
    """-> dict(name, note) for one transaction; ``data`` = list of bytes.  Registers are only interpreted for the
    LM75 / TMP102 family (0x48..0x4F, two bytes read = temperature) and always say that the type is assumed."""
    out = {"name": i2c_name(addr)}
    note = None
    if addr is not None and 0x48 <= addr <= 0x4F and rw == 1 and len(data) == 2:
        raw = ((data[0] << 8) | data[1]) >> 4
        if raw & 0x800:
            raw -= 0x1000
        note = f"if LM75/TMP102: {raw * 0.0625:.2f} C"
    out["note"] = note
    return out


# CAN signal names
def _to_id(k):
    if isinstance(k, int):
        return k, False
    s = str(k).strip().lower()
    ext = False
    if s.endswith("x"):
        s, ext = s[:-1], True
    return (int(s, 16) if s.startswith("0x") else int(s, 10)), ext


class CanDb:
    """Message / signal names for CAN.  JSON (all spellings below are accepted)::

        {"messages": {"0x123": {"name": "ENGINE", "signals": [
            {"name": "rpm", "start": 0, "length": 16, "byte_order": "little", "factor": 0.25, "offset": 0,
             "unit": "rpm", "signed": false}]}}}

    A key may carry an ``x`` suffix (``"0x18FF50E5x"``) or the message ``"extended": true`` for 29 bit identifiers;
    a list of messages with an ``"id"`` field works too.  ``byte_order`` ``little``: ``start`` is the bit number of the least
    significant bit (bit 0 = LSB of byte 0, Intel); ``big``: ``start`` is the bit number of the most significant bit counted
    from the MSB of byte 0 (bit 0 = MSB of byte 0, Motorola sequential numbering).  Optional ``values``: {"0": "off"}.
    """

    def __init__(self, messages=None):
        self.messages = {}
        for m in (messages or []):
            self.messages[(m["id"], bool(m.get("extended")))] = m

    @classmethod
    def from_obj(cls, obj):
        if isinstance(obj, dict) and "messages" in obj:
            obj = obj["messages"]
        msgs = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                ident, ext = _to_id(k)
                m = dict(v)
                m["id"] = ident
                m["extended"] = bool(m.get("extended", ext))
                msgs.append(m)
        else:
            for v in obj:
                m = dict(v)
                ident, ext = _to_id(m["id"])
                m["id"], m["extended"] = ident, bool(m.get("extended", ext))
                msgs.append(m)
        for m in msgs:
            m.setdefault("name", f"ID {m['id']:#x}")
            m.setdefault("signals", [])
        return cls(msgs)

    @classmethod
    def load(cls, path):
        return cls.from_obj(json.loads(Path(path).read_text()))

    def lookup(self, ident, extended=False):
        return self.messages.get((ident, bool(extended)))

    @staticmethod
    def _raw(data, sig):
        start, length = int(sig["start"]), int(sig["length"])
        nbits = 8 * len(data)
        if length <= 0 or start < 0:
            return None
        if sig.get("byte_order", "little") == "little":
            if start + length > nbits:
                return None
            v = (int.from_bytes(data, "little") >> start) & ((1 << length) - 1)
        else:
            if start + length > nbits:
                return None
            v = (int.from_bytes(data, "big") >> (nbits - start - length)) & ((1 << length) - 1)
        if sig.get("signed") and v & (1 << (length - 1)):
            v -= 1 << length
        return v

    def decode(self, ident, data, extended=False):
        """-> {"name", "signals": [{"name", "raw", "value", "unit", "label"}]} or None for an unknown id.  Signals that do not
        fit into the received bytes (short frame) are left out and listed in ``missing``."""
        m = self.lookup(ident, extended)
        if m is None:
            return None
        sigs, missing = [], []
        for s in m["signals"]:
            raw = self._raw(bytes(data), s)
            if raw is None:
                missing.append(s.get("name", "?"))
                continue
            val = raw * float(s.get("factor", 1)) + float(s.get("offset", 0))
            if val == int(val) and float(s.get("factor", 1)) == 1:
                val = int(val)
            lab = (s.get("values") or {}).get(str(raw))
            sigs.append({"name": s.get("name", "?"), "raw": raw, "value": val, "unit": s.get("unit", ""), "label": lab})
        return {"name": m["name"], "signals": sigs, "missing": missing}


def can_text(dec):
    if dec is None:
        return None
    parts = [f"{s['name']}={s['label'] or s['value']}{(' ' + s['unit']) if s['unit'] and not s['label'] else ''}" for s in dec["signals"]]
    return dec["name"] + (": " + ", ".join(parts) if parts else "")


# Modbus RTU
MODBUS_FUNCS = {1: "Read Coils", 2: "Read Discrete Inputs", 3: "Read Holding Registers", 4: "Read Input Registers",
                5: "Write Single Coil", 6: "Write Single Register", 7: "Read Exception Status", 8: "Diagnostics",
                11: "Get Comm Event Counter", 12: "Get Comm Event Log", 15: "Write Multiple Coils",
                16: "Write Multiple Registers", 17: "Report Server ID", 20: "Read File Record", 21: "Write File Record",
                22: "Mask Write Register", 23: "Read/Write Multiple Registers", 24: "Read FIFO Queue",
                43: "Encapsulated Interface Transport"}
MODBUS_EXC = {1: "illegal function", 2: "illegal data address", 3: "illegal data value", 4: "server device failure",
              5: "acknowledge", 6: "server device busy", 8: "memory parity error", 10: "gateway path unavailable",
              11: "gateway target failed to respond"}


def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _expected_len(func, frame):
    """Total frame length (incl. address, function, CRC) implied by the function code, as request, or None if open.
    Returns (request_len, response_len) where either may be None (depends on a byte count)."""
    base = func & 0x7F
    if base in (1, 2, 3, 4, 5, 6):
        req = 8
        resp = (5 + frame[2]) if base in (1, 2, 3, 4) and len(frame) > 2 else (8 if base in (5, 6) else None)
        return req, resp
    if base in (15, 16):
        req = (9 + frame[6]) if len(frame) > 6 else None
        return req, 8
    if base in (7, 11):
        return 4, 5 if base == 7 else 8
    return None, None


def parse_modbus(frame):
    """Interpret ``frame`` (bytes) as one Modbus RTU frame.  -> dict or None if it does not look like Modbus at all.

    Keys: ``crc`` ("ok" | "bad"), ``addr``, ``func``, ``name``, ``kind`` ("request" | "response" | "exception" | "?"), ``summary``.
    A frame is accepted when the CRC16 matches (any length >= 4) or when address and function are plausible, the length
    fits the function and the CRC is wrong (reported as ``crc: bad``, never as a good frame)."""
    frame = bytes(frame)
    if len(frame) < 4:
        return None
    addr, func = frame[0], frame[1]
    body, crc_rx = frame[:-2], frame[-2] | (frame[-1] << 8)
    ok = crc16_modbus(body) == crc_rx
    base = func & 0x7F
    known = base in MODBUS_FUNCS
    if not known and not ok:
        return None
    if not ok:
        req, resp = _expected_len(func, frame)
        if addr > 247 or func & 0x80 or len(frame) not in (req, resp):
            return None
    if ok and addr > 247:
        return None                                              # valid CRC by chance on a non-Modbus address
    name = MODBUS_FUNCS.get(base, f"function {base}")
    d = {"crc": "ok" if ok else "bad", "addr": addr, "func": base, "name": name, "kind": "?", "crc_rx": crc_rx,
         "crc_calc": crc16_modbus(body)}
    if func & 0x80:
        d["kind"] = "exception"
        code = frame[2] if len(frame) > 2 else None
        d["summary"] = f"slave {addr}: {name} -> exception {code} ({MODBUS_EXC.get(code, 'unknown')})"
        return d
    req, resp = _expected_len(func, frame)
    be = lambda i: (frame[i] << 8) | frame[i + 1]                # noqa: E731
    if base in (1, 2, 3, 4) and len(frame) == 8 and req == 8 and (resp is None or len(frame) != resp):
        d["kind"] = "request"
        d["summary"] = f"slave {addr}: {name}, start {be(2)}, quantity {be(4)}"
    elif base in (1, 2, 3, 4) and len(frame) >= 5 and len(frame) == 5 + frame[2]:
        d["kind"] = "response"
        pay = frame[3:3 + frame[2]]
        if base in (3, 4) and len(pay) % 2 == 0:
            regs = [(pay[i] << 8) | pay[i + 1] for i in range(0, len(pay), 2)]
            d["registers"] = regs
            d["summary"] = f"slave {addr}: {name} response, {len(regs)} register(s) {regs[:8]}{' ...' if len(regs) > 8 else ''}"
        else:
            d["summary"] = f"slave {addr}: {name} response, {len(pay)} byte(s) {pay.hex(' ')}"
    elif base in (5, 6) and len(frame) == 8:
        d["kind"] = "request/echo"
        d["summary"] = f"slave {addr}: {name}, address {be(2)}, value {be(4):#06x}"
    elif base in (15, 16) and len(frame) == 8:
        d["kind"] = "response"
        d["summary"] = f"slave {addr}: {name} response, start {be(2)}, quantity {be(4)}"
    elif base in (15, 16) and len(frame) >= 9 and len(frame) == 9 + frame[6]:
        d["kind"] = "request"
        d["summary"] = f"slave {addr}: {name}, start {be(2)}, quantity {be(4)}, {frame[6]} byte(s)"
    else:
        d["summary"] = f"slave {addr}: {name}, {len(frame) - 4} byte(s)"
    return d


# AT commands
_AT_RE = re.compile(r"^\s*AT(?:\s*([+&^$%#*!\\][A-Za-z0-9_]*|[A-Za-z]))?\s*(=\??|\?)?\s*(.*?)\s*$", re.I)
_AT_RESPONSES = {"OK": "ok", "ERROR": "error", "NO CARRIER": "no carrier", "BUSY": "busy", "RING": "ring", "READY": "ready",
                 "SEND OK": "send ok", "SEND FAIL": "send fail"}


def parse_at(line):
    """One text line -> dict(kind, command, form, args, summary) or None.  kind: ``command`` (AT...), ``response`` (OK / ERROR /
    +CMD: ...)."""
    s = line.strip()
    if not s:
        return None
    up = s.upper()
    if up in _AT_RESPONSES:
        return {"kind": "response", "command": None, "form": _AT_RESPONSES[up], "args": "",
                "summary": f"AT response: {s}"}
    m = re.match(r"^\+(CM[ES] ERROR|[A-Z0-9_]+)\s*:\s*(.*)$", s, re.I)
    if m:
        err = m.group(1).upper().endswith("ERROR")
        return {"kind": "response", "command": "+" + m.group(1).upper(), "form": "error" if err else "info",
                "args": m.group(2), "summary": f"AT {'error' if err else 'response'} +{m.group(1)}: {m.group(2)}"}
    if not up.startswith("AT"):
        return None
    m = _AT_RE.match(s)
    if not m:
        return None
    cmd, op, args = m.group(1), m.group(2), m.group(3)
    if up == "AT":
        return {"kind": "command", "command": "AT", "form": "attention", "args": "", "summary": "AT attention (is the modem there?)"}
    if cmd is None:
        return None
    if op == "=?":
        form = "test"
    elif op == "?":
        form = "query"
    elif op == "=":
        form = "set"
    else:
        form = "execute"
    return {"kind": "command", "command": "AT" + cmd.upper(), "form": form, "args": args,
            "summary": f"AT command {cmd.upper()} ({form}){' ' + args if args else ''}"}


def annotate_uart(data, text=None):
    """Layers for one UART message (bytes) -> list of dicts ``{"layer": "modbus" | "at", "summary", "check", ...}``."""
    layers = []
    mb = parse_modbus(data)
    if mb is not None:
        layers.append({"layer": "modbus", "summary": mb["summary"], "check": f"crc16 {mb['crc']}", "crc": mb["crc"],
                       "detail": {k: v for k, v in mb.items() if k not in ("summary",)}})
        return layers
    try:
        s = bytes(data).decode("ascii")
    except UnicodeDecodeError:
        return layers
    for line in re.split(r"[\r\n]+", s):
        at = parse_at(line)
        if at:
            layers.append({"layer": "at", "summary": at["summary"], "check": None, "detail": at})
    return layers

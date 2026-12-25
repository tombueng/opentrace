"""Console of the ESP32 signal generator (esp32/dac_demo)."""
import time

import serial

PORT = "/dev/ttyUSB0"


def send(cmd, wait=0.6):
    s = serial.Serial(PORT, 115200, timeout=0.5)   # DTR and RTS both set: no reset
    try:
        s.reset_input_buffer()
        s.write((cmd + "\n").encode()); time.sleep(wait)
        return s.read(300).decode(errors="replace").strip()
    finally:
        s.close()


def set_mode(mode, tries=3):
    """Set the mode: the chip stores it and restarts; wait for the restart message."""
    for _ in range(tries):
        ser = serial.Serial(PORT, 115200, timeout=0.5)
        try:
            ser.reset_input_buffer()
            ser.write((mode + "\n").encode())
            end = time.time() + 6
            text = ""
            while time.time() < end:
                text += ser.read(200).decode(errors="replace")
                if f"mode={mode} " in text:
                    time.sleep(0.8)
                    return text.strip().splitlines()[-1]
        finally:
            ser.close()
    raise RuntimeError(f"generator did not confirm {mode!r}")

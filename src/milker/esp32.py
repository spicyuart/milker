"""Drive a MicroPython ESP32 that runs esp32/main.py (the UART bridge) over its USB serial port.

The bridge owns the USB port, so the REPL is reached by resetting the board through RTS (EN) and
sending Ctrl-C during the 1.5 s window main.py leaves open at boot. mpremote does the file work."""
from __future__ import annotations
import subprocess
import sys
import time
from pathlib import Path

import serial

from .errors import MilkerError

BRIDGE = Path(__file__).resolve().parent.parent.parent / "esp32" / "main.py"


def _open(port: str) -> serial.Serial:
    s = serial.Serial(None, 115200, timeout=0.05)
    s.port = port
    s.dtr = False
    s.rts = False
    try:
        s.open()
    except (serial.SerialException, OSError) as e:
        raise MilkerError(f"cannot open {port}: {e}")
    return s


def reset(port: str, to_repl: bool, wait: float = 3.0) -> str:
    """Pulse EN with RTS. With to_repl, send Ctrl-C until the REPL prompt shows. Returns what was read."""
    s = _open(port)
    try:
        s.reset_input_buffer()
        s.rts = True
        time.sleep(0.15)
        s.rts = False
        got = b""
        end = time.time() + (wait if to_repl else 1.0)
        while time.time() < end:
            if to_repl:
                s.write(b"\x03")
            got += s.read(256)
            if to_repl and b">>>" in got:
                break
        text = got.decode("utf-8", "replace")
        if to_repl and ">>>" not in text:
            raise MilkerError("no REPL prompt after reset; hold BOOT, tap EN, release BOOT and retry. Got: " + repr(text[-200:]))
        return text
    finally:
        s.close()


def mpremote(port: str, *args: str) -> str:
    r = subprocess.run([sys.executable, "-m", "mpremote", "connect", port, *args], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise MilkerError(f"mpremote failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()

"""Serial port wrapper that detects a busy port and supports dry-run."""
from __future__ import annotations
import os
import subprocess

import serial
import serial.tools.list_ports

from .errors import PortError


def list_ports() -> list[dict]:
    out = []
    for p in sorted(serial.tools.list_ports.comports(), key=lambda x: x.device):
        out.append({
            "device": p.device,
            "vid": f"0x{p.vid:04x}" if p.vid is not None else None,
            "pid": f"0x{p.pid:04x}" if p.pid is not None else None,
            "description": p.description,
            "serial_number": p.serial_number,
        })
    return out


def port_holders(path: str) -> list[dict]:
    """PIDs (and command names) that have `path` open, via lsof."""
    try:
        r = subprocess.run(["lsof", "-F", "pc", "--", path], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    holders, cur = [], None
    for line in r.stdout.splitlines():
        if line.startswith("p"):
            cur = {"pid": int(line[1:]), "command": ""}
            holders.append(cur)
        elif line.startswith("c") and cur:
            cur["command"] = line[1:]
    return [h for h in holders if h["pid"] != os.getpid()]


class Port:
    def __init__(self, path: str, baud: int = 115200, dry_run: bool = False,
                 dtr: bool | None = None, rts: bool | None = None):
        self.path, self.baud, self.dry_run = path, baud, dry_run
        self.dtr, self.rts = dtr, rts
        self.ser: serial.Serial | None = None

    # -- lifecycle
    def open(self) -> "Port":
        if self.dry_run and not os.path.exists(self.path):
            return self
        if not os.path.exists(self.path):
            raise PortError(f"port not found: {self.path}")
        holders = port_holders(self.path)
        if holders:
            who = ", ".join(f"pid {h['pid']} ({h['command']})" for h in holders)
            raise PortError(f"port {self.path} is busy: held by {who}")
        try:
            ser = serial.Serial(None, self.baud, timeout=0.05, exclusive=True)
            ser.port = self.path
            if self.dtr is not None:
                ser.dtr = self.dtr  # set before open so a USB-serial bridge sees no reset pulse
            if self.rts is not None:
                ser.rts = self.rts
            ser.open()
            self.ser = ser
        except (serial.SerialException, OSError) as e:
            raise PortError(f"cannot open {self.path}: {e}")
        return self

    def close(self) -> None:
        if self.ser:
            self.ser.close()
            self.ser = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *a):
        self.close()

    # -- io
    def set_baud(self, baud: int) -> None:
        self.baud = baud
        if self.ser:
            try:
                self.ser.baudrate = baud
            except (OSError, serial.SerialException) as e:
                raise PortError(f"cannot set baud {baud}: {e}")

    def write(self, data: bytes) -> None:
        if self.dry_run:
            return
        assert self.ser, "port not open"
        self.ser.write(data)
        self.ser.flush()

    def write_line(self, line: str, eol: str = "\n") -> None:
        self.write((line + eol).encode("utf-8", "replace"))

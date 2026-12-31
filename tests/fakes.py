"""Fake serial U-Boot on a pty, and a fake power backend. No hardware."""
from __future__ import annotations
import os
import pty
import re
import threading
import time
import tty
import zlib

from milker import ymodem
from milker.power import Power


class FakeUBoot:
    def __init__(self):
        self.master, slave = pty.openpty()
        self.path = os.ttyname(slave)
        tty.setraw(self.master)
        os.set_blocking(self.master, False)
        self.slave = slave  # keep open so the master never sees EIO (macOS)
        self.mem: dict[int, bytes] = {}
        self.flash = bytearray(b"\xff" * 0x200000)
        self.rx = b""
        self.lines: list[str] = []
        self.alive = True
        self.autoboot_window = False
        self.booted = False
        self.env = {"bootcmd": "sf probe 0; sf read 0x42000000 0x50000 0x300000; bootm", "baudrate": "115200"}
        self.corrupt_loady = False
        self.md_flip_once = False
        self.drop_after_blocks = None  # leave YMODEM silently after N data blocks, once
        self.bauds = []
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def say(self, s: str):
        try:
            os.write(self.master, s.replace("\n", "\r\n").encode())
        except OSError:
            pass  # no reader attached yet

    def say_all(self, s: str):
        """Long output (md.b): wait for the reader instead of dropping bytes."""
        b = s.replace("\n", "\r\n").encode()
        while b:
            try:
                b = b[os.write(self.master, b):]
            except BlockingIOError:
                time.sleep(0.005)

    def reboot(self):
        self.say("\nU-Boot 2016.11 (fake)\nHit any key to stop autoboot:  0\n")
        self.autoboot_window = True
        self.booted = False

    def _rd(self, timeout=0.05):
        import select
        if not self.alive:
            raise SystemExit
        if select.select([self.master], [], [], timeout)[0]:
            try:
                return os.read(self.master, 4096)
            except OSError:
                time.sleep(timeout)
                return b""
        return b""

    def _run(self):
        self.say("=> ")
        buf = b""
        while self.alive:
            d = self._rd()
            if not d:
                continue
            if self.autoboot_window:
                if any(k in d for k in (b"\x03", b"\r", b"\n", b" ")):
                    self.autoboot_window = False
                    self.say("\n=> ")
                continue
            for ch in d:
                if ch in (10, 13):
                    line = buf.decode(errors="replace").strip()
                    buf = b""
                    self.say("\n")
                    if line:
                        self.lines.append(line)
                    self._cmd(line)
                    self.say("=> ")
                else:
                    buf += bytes([ch])
                    try:
                        os.write(self.master, bytes([ch]))  # echo; dropped when the reader is not reading, like a UART
                    except BlockingIOError:
                        pass

    def _cmd(self, line: str):
        t = line.split()
        if not t:
            return
        if t[0] == "printenv":
            self.say("\n".join(f"{k}={v}" for k, v in self.env.items()) + "\n")
        elif t[0] == "loady":
            addr = int(t[1], 16)
            baud = t[2] if len(t) > 2 else None
            if baud:
                self.say(f"## Switch baudrate to {baud} bps and press ENTER ...\n")
                while self._rd(0.1) == b"":
                    pass
                self.bauds.append(int(baud))
            self.say(f"## Ready for binary (ymodem) download to 0x{addr:08X} at 115200 bps...\n")
            self._ymodem_recv(addr)
            if baud:
                self.say("## Switch baudrate to 115200 bps and press ESC ...\n")
                while self._rd(0.1) == b"":
                    pass
        elif t[0] == "crc32":
            a, n = int(t[1], 16), int(t[2], 16)
            data = self._read(a, n)
            self.say(f"==> crc32 for {a:08x} ... {a+n-1:08x} ==> {zlib.crc32(data) & 0xffffffff:08x}\n")
        elif t[0] == "bootm":
            self.booted = True
            self.say("## Booting kernel\nStarting kernel ...\n")
        elif t[0] == "sf" and len(t) == 5 and t[1] == "read":
            a, o, n = (int(x, 16) for x in t[2:])
            self.mem[a] = bytes(self.flash[o:o + n])
            self.say(f"SF: {n} bytes @ {o:#x} Read: OK\n")
        elif t[0] == "md.b":
            a, n = int(t[1], 16), int(t[2], 16)
            d = self._read(a, n)
            if self.md_flip_once:  # one byte garbled on the line, as serial noise would give
                self.md_flip_once = False
                d = bytes([d[0] ^ 1]) + d[1:]
            for i in range(0, n, 16):
                row = d[i:i + 16]
                self.say_all(f"{a + i:08x}: " + "".join(f"{b:02x} " for b in row) + "   "
                         + "".join(chr(b) if 32 <= b < 127 else "." for b in row) + "\n")
        elif t[0] == "sf":
            self.say("ok\n")
        elif t[0] in ("setenv",):
            pass
        else:
            self.say(f"Unknown command '{t[0]}'\n")

    def _read(self, a, n):
        out = bytearray(n)
        for s0, d in self.mem.items():
            lo, hi = max(a, s0), min(a + n, s0 + len(d))
            if lo < hi:
                out[lo - a:hi - a] = d[lo - s0:hi - s0]
        return bytes(out)

    def _ymodem_recv(self, addr):
        buf = b""

        def need(n, t=5.0):
            nonlocal buf
            end = time.monotonic() + t
            while len(buf) < n and time.monotonic() < end:
                buf += self._rd(0.05)
            out, buf = buf[:n], buf[n:]
            return out

        os.write(self.master, b"C")
        blk = need(1)
        size = 128 if blk == b"\x01" else 1024
        need(2); hdr = need(size); need(2)
        os.write(self.master, b"\x06C")
        name, rest = hdr.split(b"\0", 1)
        total = int(rest.split(b"\0")[0])
        data = b""
        while True:
            c = need(1)
            if c == b"":
                return  # sender gave up
            if c == b"\x04":
                os.write(self.master, b"\x15")   # strict NAK on first EOT
                need(1)
                os.write(self.master, b"\x06C")
                need(1 + 2 + 128 + 2)            # empty batch header
                os.write(self.master, b"\x06")
                break
            size = 128 if c == b"\x01" else 1024
            seq = need(2)
            payload = need(size)
            crc = need(2)
            if int.from_bytes(crc, "big") != ymodem.crc16(payload):
                os.write(self.master, b"\x15")
                continue
            if self.drop_after_blocks is not None and len(data) // 1024 >= self.drop_after_blocks:
                self.drop_after_blocks = None
                return  # like the HiSilicon U-Boot: back to the shell, the rest is typed in
            data += payload
            os.write(self.master, b"\x06")
        data = data[:total]
        if self.corrupt_loady and data:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        self.mem[addr] = data
        self.say(f"\n## Total Size = 0x{len(data):08x} = {len(data)} Bytes\n")

    def close(self):
        self.alive = False
        self.t.join(1)
        for fd in (self.master, self.slave):
            try: os.close(fd)
            except OSError: pass


class FakePower(Power):
    name = "fake"
    device: FakeUBoot | None = None
    events: list = []

    def _on(self):
        FakePower.events.append("on")
        if FakePower.device:
            FakePower.device.reboot()

    def _off(self): FakePower.events.append("off")
    def _status(self): return "on"

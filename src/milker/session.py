"""One serial session: the open port, a reader thread, a rolling buffer with cursors, and the U-Boot flows."""
from __future__ import annotations
import re
import threading
import time
import zlib

from . import ymodem
from .config import Profile
from .errors import ExpectTimeout, MilkerError, VerifyError
from .paths import home
from .power import make_power
from .safety import Guard
from .serialio import Port

MAX_BUF = 4 * 1024 * 1024


class Session:
    def __init__(self, name: str, profile: Profile, dry_run: bool = False):
        self.name, self.profile, self.dry_run = name, profile, dry_run
        self.port = Port(profile.port, profile.baud, dry_run, profile.dtr, profile.rts)
        self.power = make_power(profile.power, dry_run)
        self.guard = Guard(profile)
        self.data = bytearray()
        self.base = 0                 # absolute offset of data[0]
        self.cond = threading.Condition()
        self.excl = threading.RLock()  # held by multi-step flows (loady, break, flash)
        self.rlock = threading.Lock()  # held while the reader touches the port
        self.raw_mode = False
        self.last_send = 0
        self.stop = False
        self.opened = time.time()
        logdir = home() / "logs"
        logdir.mkdir(exist_ok=True)
        self.log_path = logdir / f"{name.replace(':', '_')}.log"
        self.log = open(self.log_path, "ab")
        self.thread: threading.Thread | None = None

    # -- lifecycle
    def open(self) -> "Session":
        self.port.open()
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()
        return self

    def close(self) -> None:
        self.stop = True
        if self.thread:
            self.thread.join(2)
        self.port.close()
        self.log.close()

    def _append(self, d: bytes) -> None:
        with self.cond:
            self.data += d
            if len(self.data) > MAX_BUF:
                cut = len(self.data) - MAX_BUF
                del self.data[:cut]
                self.base += cut
            self.cond.notify_all()
        self.log.write(d)
        self.log.flush()

    def _reader(self) -> None:
        ser = self.port.ser
        while not self.stop:
            if ser is None:
                time.sleep(0.1)
                continue
            with self.rlock:
                if self.raw_mode:
                    d = b""
                else:
                    try:
                        d = ser.read(ser.in_waiting or 1)
                    except Exception as e:  # device unplugged
                        self._append(f"\n[milker: read error: {e}]\n".encode())
                        self.stop = True
                        return
            if d:
                self._append(d)
            elif self.raw_mode:
                time.sleep(0.01)

    # -- cursors
    def end(self) -> int:
        with self.cond:
            return self.base + len(self.data)

    def read(self, since: int | None = None, wait: float = 0.0, max_bytes: int = 1 << 20) -> dict:
        """Return bytes after cursor `since`. If `since` is None, return only the current cursor. Wait up to `wait` seconds for data."""
        if since is None:
            return {"data": "", "cursor": self.end(), "truncated": False}
        deadline = time.monotonic() + wait
        with self.cond:
            while self.base + len(self.data) <= since and time.monotonic() < deadline:
                self.cond.wait(0.05)
            trunc = since < self.base
            start = max(since, self.base) - self.base
            chunk = bytes(self.data[start:start + max_bytes])
            cur = self.base + start + len(chunk)
        return {"data": chunk.decode("utf-8", "replace"), "cursor": cur, "truncated": trunc}

    def _slice(self, since: int) -> bytes:
        with self.cond:
            return bytes(self.data[max(since, self.base) - self.base:])

    # -- io
    def send(self, text: str, eol: bool = True, raw: bool = False, i_understand: bool = False) -> dict:
        if not raw:
            self.guard.i_understand = i_understand
            self.guard.check(text)
        cur = self.end()
        self.last_send = cur
        if self.dry_run:
            self._append(f"[dry-run] would send: {text!r}\n".encode())
            return {"cursor": cur, "dry_run": True}
        payload = text.encode("utf-8", "replace") if raw else (text + (self.profile.eol if eol else "")).encode()
        self.port.write(payload)
        return {"cursor": cur}

    def expect(self, pattern: str, since: int | None = None, timeout: float = 10.0) -> dict:
        if since is None:
            since = self.last_send
        if self.dry_run:
            return {"match": "", "cursor": self.end(), "before": "", "dry_run": True}
        try:
            rx = re.compile(pattern.encode(), re.S)
        except re.error as e:
            raise MilkerError(f"bad regex: {e}")
        end = time.monotonic() + timeout
        while True:
            with self.cond:
                start = max(since, self.base)
                buf = bytes(self.data[start - self.base:])
                m = rx.search(buf)
                if m:
                    return {"match": m.group(0).decode("utf-8", "replace"),
                            "before": buf[:m.start()].decode("utf-8", "replace"),
                            "cursor": start + m.end()}
                if time.monotonic() >= end:
                    tail = buf[-200:].decode("utf-8", "replace")
                    raise ExpectTimeout(f"timeout {timeout}s waiting for {pattern!r}; tail={tail!r}")
                self.cond.wait(0.05)

    def set_baud(self, baud: int) -> None:
        self.port.set_baud(baud)
        self.profile.baud = baud

    def do_power(self, action: str, off_delay: float | None = None) -> dict:
        if action == "on": self.power.on()
        elif action == "off": self.power.off()
        elif action == "cycle": self.power.cycle(off_delay)
        elif action != "status":
            raise MilkerError(f"unknown power action {action!r}")
        return {"backend": self.power.name, "state": self.power.status() if action == "status" else action}

    # -- U-Boot
    def run(self, cmd: str, timeout: float = 10.0, i_understand: bool = False) -> dict:
        """Send a command and return its output up to the next prompt."""
        with self.excl:
            r = self.send(cmd, i_understand=i_understand)
            if self.dry_run:
                return {"output": "", "cursor": r["cursor"], "dry_run": True}
            t0 = time.monotonic()
            echo = self.expect(re.escape(cmd.strip()), since=r["cursor"], timeout=min(timeout, 5.0))  # skip stale prompts
            e = self.expect(self.profile.prompt_regex, since=echo["cursor"],
                            timeout=max(0.5, timeout - (time.monotonic() - t0)))
            lines = e["before"].replace("\r", "").split("\n")
            if lines and not lines[0].strip():
                lines = lines[1:]
            return {"output": "\n".join(lines).strip(), "cursor": e["cursor"]}

    def uboot_break(self, timeout: float = 60.0, interval: float = 0.05, do_power: bool = True) -> dict:
        with self.excl:
            cur = self.end()
            if do_power:
                self.do_power("cycle")
            if self.dry_run:
                self._append(b"[dry-run] would spam interrupt key until prompt\n")
                return {"prompt": True, "cursor": self.end(), "dry_run": True}
            key = self.profile.interrupt_key.encode()
            rx = re.compile(self.profile.prompt_regex.encode(), re.S)
            t0 = time.monotonic()
            sent = 0
            while time.monotonic() - t0 < timeout:
                self.port.write(key)
                sent += 1
                time.sleep(interval)
                if sent > 3 and rx.search(self._slice(cur).replace(key, b"")):  # drop echoed interrupt keys
                    # settle: stop sending, swallow late keystrokes
                    time.sleep(0.3)
                    return {"prompt": True, "keys_sent": sent, "seconds": round(time.monotonic() - t0, 2),
                            "cursor": self.end()}
            raise ExpectTimeout(f"no U-Boot prompt after {timeout}s ({sent} keys sent); "
                                f"tail={self._slice(cur)[-200:].decode('utf-8','replace')!r}")

    def crc32_remote(self, addr: int, length: int, timeout: float = 30.0) -> int:
        out = self.run(f"crc32 {addr:x} {length:x}", timeout)["output"]
        m = re.search(r"==>\s*([0-9a-fA-F]{8})\b", out)
        if not m:
            raise VerifyError(f"cannot parse crc32 output: {out!r}")
        return int(m.group(1), 16)

    def _loady_once(self, data: bytes, name: str, addr: int, baud: int | None) -> None:
        """One loady transfer of data to addr. Raises VerifyError if it breaks off."""
        with self.excl:
            old = self.port.baud
            ser = self.port.ser
            with self.rlock:
                self.raw_mode = True  # park the reader; from here we own the port
            try:
                with self.rlock:
                    text = bytearray()  # console text seen before/after the transfer, kept in the session log

                    def read1(t):
                        ser.timeout = t
                        b = ser.read(1)
                        if b:
                            if started[0]:  # protocol bytes: trace to the log file only
                                self.log.write(b"<%02x>" % b[0])
                            else:
                                self._append(b)
                        return b[0] if b else None

                    def write(b):
                        if started[0] and len(b) > 2:
                            self.log.write(b"[tx %d seq %d]" % (len(b), b[1]))
                        n = self.profile.tx_slice
                        if not n or len(b) <= n:
                            ser.write(b)
                            ser.flush()
                            return
                        # a slow bridge (e.g. a MicroPython UART bridge) drops bytes from a 1 KiB burst
                        gap = n * 10 / self.port.baud
                        for i in range(0, len(b), n):
                            ser.write(b[i:i + n])
                            ser.flush()
                            time.sleep(gap)

                    def wait_text(rx: bytes, t: float):
                        end = time.monotonic() + t
                        while time.monotonic() < end:
                            b = read1(0.1)
                            if b is not None:
                                text.append(b)
                                if re.search(rx, bytes(text)):
                                    return
                        raise VerifyError(f"loady: timeout waiting for {rx!r}")

                    started = [False]
                    cmd = f"loady {addr:x}" + (f" {baud}" if baud else "")
                    self.last_send = self.end()
                    write((cmd + self.profile.eol).encode())
                    if baud:  # U-Boot: "## Switch baudrate to N bps and press ENTER ..."
                        wait_text(rb"press ENTER", 5)
                        time.sleep(0.1)
                        self.port.set_baud(baud)
                        write(b"\r")

                    real_read1 = read1

                    def read1_proto(t):
                        b = real_read1(t)
                        if b == ymodem.CRC:
                            started[0] = True
                        return b
                    try:
                        ymodem.send_file(read1_proto, write, name, data)
                    except VerifyError:
                        # stop the receiver if it is still in YMODEM, then leave
                        # anything else at the prompt with Ctrl-C
                        started[0] = False
                        write(bytes([ymodem.CAN]) * 8)
                        time.sleep(1.0)
                        write(b"\x03")
                        raise
                    finally:
                        self.log.write(b"\n")
                        self.log.flush()
                        started[0] = False
                        if baud:  # "## Switch baudrate to 115200 bps and press ESC ..."
                            text.clear()
                            try:
                                wait_text(rb"press ESC", 5)
                            except VerifyError:
                                pass
                            time.sleep(0.1)
                            self.port.set_baud(old)
                            write(b"\x1b")
                        ser.timeout = 0.05
            finally:
                self.raw_mode = False
            self._wait_prompt(timeout=30)

    def loady(self, data: bytes, name: str, addr: int, baud: int | None = None, verify: bool = True,
              chunk: int = 0x40000, retries: int = 4) -> dict:
        """YMODEM data to addr in chunks of `chunk` bytes (0 = one transfer). Each chunk
        is crc32-checked on the device and resent up to `retries` times, so a receiver
        that drops out mid-transfer costs one chunk, not the whole file."""
        crc_local = zlib.crc32(data) & 0xFFFFFFFF
        info = {"addr": hex(addr), "size": len(data), "crc32_local": f"{crc_local:08x}"}
        if self.dry_run:
            self.send(f"loady {addr:x}" + (f" {baud}" if baud else ""))
            self.send(f"crc32 {addr:x} {len(data):x}")
            return {**info, "dry_run": True, "verified": False}
        step = chunk if chunk and chunk < len(data) else len(data)
        resent = 0
        with self.excl:
            old = self.port.baud
            for off in range(0, max(len(data), 1), max(step, 1)):
                part = data[off:off + step]
                for attempt in range(retries + 1):
                    err = None
                    try:
                        self._loady_once(part, f"{name}@{off:x}" if step < len(data) else name, addr + off, baud)
                        if verify:
                            remote = self.crc32_remote(addr + off, len(part))
                            if remote != zlib.crc32(part) & 0xFFFFFFFF:
                                err = f"crc32 mismatch in chunk at +0x{off:x}"
                    except VerifyError as e:
                        err = str(e)
                        if self.port.baud != old:
                            self.port.set_baud(old)
                        self._wait_prompt(timeout=30)
                    if err is None:
                        break
                    resent += 1
                    self._append(f"\n[milker: chunk +0x{off:x} try {attempt + 1}: {err}]\n".encode())
                else:
                    raise VerifyError(f"loady: chunk at +0x{off:x} failed {retries + 1} times: {err}")
            res = {**info, "baud": baud or old, "chunk": step, "chunks_resent": resent}
            if verify:
                remote = self.crc32_remote(addr, len(data))
                res["crc32_remote"] = f"{remote:08x}"
                if remote != crc_local:
                    raise VerifyError(f"crc32 mismatch at 0x{addr:x}: device {remote:08x} != local {crc_local:08x}")
                self.guard.mark_verified(addr, len(data))
                res["verified"] = True
            else:
                res["verified"] = False
            return res

    def _wait_prompt(self, timeout: float) -> None:
        """Wait for the line to go quiet, then send empty lines until the prompt shows.

        U-Boot's YMODEM cleanup drains input until the line has been idle for a
        while, so a nudge sent too early is eaten and keeps the drain going."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            last, quiet_since = self.end(), time.monotonic()
            while time.monotonic() - quiet_since < 2.5 and time.monotonic() < end:
                time.sleep(0.25)
                if self.end() != last:
                    last, quiet_since = self.end(), time.monotonic()
            cur = self.end()
            self.port.write(self.profile.eol.encode())
            try:
                self.expect(self.profile.prompt_regex, since=cur, timeout=1.5)
                time.sleep(0.2)  # let any extra prompt arrive
                return
            except ExpectTimeout:
                continue
        raise ExpectTimeout("no prompt after transfer")

    def bootram(self, data: bytes, name: str, addr: int, baud: int | None = None,
                bootargs: str | None = None, bootm_args: str = "", chunk: int = 0x40000) -> dict:
        res = self.loady(data, name, addr, baud, chunk=chunk)
        if bootargs:
            self.run(f"setenv bootargs {bootargs}")
        cmd = f"bootm {addr:x} {bootm_args}".strip()
        r = self.send(cmd)  # RAM boot only: no flash write
        res.update({"booted": cmd, "cursor": r["cursor"]})
        return res

    def flash(self, data: bytes, name: str, ram: int, offset: int, baud: int | None, i_understand: bool,
              chunk: int = 0x40000) -> dict:
        """loady and crc32 check, then erase and write. Every flash command goes through the Guard."""
        with self.excl:
            size = len(data)
            erase_len = (size + 0xFFFF) & ~0xFFFF
            cmds = [f"sf probe 0", f"sf erase {offset:x} {erase_len:x}", f"sf write {ram:x} {offset:x} {size:x}"]
            # refuse before moving any bytes if the target range is not allowed at all
            self.guard.i_understand = i_understand
            self.guard.verified.append((ram, size))
            try:
                for c in cmds:
                    self.guard.check(c)
            finally:
                self.guard.verified.pop()
            res = self.loady(data, name, ram, baud, verify=True, chunk=chunk)  # CRC verified before erase
            if self.dry_run:
                res["would_run"] = cmds
                return res
            outs = [self.run(c, timeout=120, i_understand=i_understand)["output"] for c in cmds]
            res["flash_output"] = outs
            res["flashed"] = True
            return res

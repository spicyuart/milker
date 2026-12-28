"""Minimal YMODEM sender (128/1024-byte blocks, CRC16) for U-Boot `loady`."""
from __future__ import annotations
import os
import time
from typing import Callable

from .errors import VerifyError

SOH, STX, EOT, ACK, NAK, CAN, CRC = 0x01, 0x02, 0x04, 0x06, 0x15, 0x18, 0x43


def crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _block(seq: int, payload: bytes, size: int) -> bytes:
    payload = payload.ljust(size, b"\x1a" if seq else b"\x00")
    hdr = bytes([STX if size == 1024 else SOH, seq & 0xFF, 0xFF - (seq & 0xFF)])
    return hdr + payload + crc16(payload).to_bytes(2, "big")


def send_file(read1: Callable[[float], int | None], write: Callable[[bytes], None],
              name: str, data: bytes, timeout: float = 15.0,
              progress: Callable[[int, int], None] | None = None,
              max_junk: int = 64) -> None:
    """read1(timeout) returns one byte value or None. Raises VerifyError on failure.

    More than max_junk non-protocol bytes from the receiver means it has left
    YMODEM (some U-Boot builds drop out mid-transfer and echo the rest as shell
    input), so the transfer stops instead of typing the file into the shell."""
    junk = [0]
    counting = [False]  # the console text before the first 'C' is not junk

    def wait_for(want: tuple, t: float) -> int:
        end = time.monotonic() + t
        while time.monotonic() < end:
            b = read1(0.1)
            if b is None:
                continue
            if b in want:
                return b
            if b == CAN:
                raise VerifyError("receiver cancelled the transfer")
            if counting[0] and b not in (ACK, NAK, CRC):
                junk[0] += 1
                if junk[0] > max_junk:
                    raise VerifyError("ymodem: receiver left the transfer (console text instead of ACK)")
        raise VerifyError(f"ymodem: timeout waiting for {[hex(w) for w in want]}")

    def send_block(blk: bytes) -> None:
        # A lost byte leaves the receiver waiting mid-block, a lost ACK leaves us
        # waiting: resend either way (receivers ACK a repeated seq).
        for _ in range(10):
            write(blk)
            try:
                r = wait_for((ACK, NAK), 5)
            except VerifyError as e:
                if "timeout" not in str(e):
                    raise
                continue
            if r == ACK:
                return
        raise VerifyError(f"ymodem: block {blk[1]} not acknowledged after 10 tries")

    wait_for((CRC,), timeout)
    counting[0] = True
    header = f"{os.path.basename(name)}\0{len(data)}\0".encode()
    send_block(_block(0, header, 128))
    wait_for((CRC,), 5)
    seq, off = 1, 0
    while off < len(data):
        chunk = data[off:off + 1024]
        send_block(_block(seq, chunk, 1024 if len(chunk) > 128 else 128))
        off += len(chunk)
        seq += 1
        if progress:
            progress(min(off, len(data)), len(data))
    write(bytes([EOT]))
    r = wait_for((ACK, NAK), 5)
    if r == NAK:  # strict receivers NAK the first EOT
        write(bytes([EOT]))
        wait_for((ACK,), 5)
    try:
        wait_for((CRC,), 3)
    except VerifyError:
        return  # U-Boot may not ask for the empty batch header
    send_block(_block(0, b"", 128))

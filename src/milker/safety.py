"""Flash-write guard. Pure functions, no I/O."""
from __future__ import annotations
import re
from dataclasses import dataclass, field

from .config import Profile
from .errors import SafetyError

_FLASH_WORDS = re.compile(r"^\s*(sf|nand|spi|mmc|nor)\s+(write|erase|update|protect)\b|^\s*(erase|cp\.b|flwrite)\b", re.I)


@dataclass
class Guard:
    profile: Profile
    i_understand: bool = False
    # RAM regions whose CRC was checked against the local file: (addr, length)
    verified: list = field(default_factory=list)

    def mark_verified(self, addr: int, length: int) -> None:
        self.verified.append((addr, length))

    def _in_verified(self, addr: int, length: int) -> bool:
        return any(a <= addr and addr + length <= a + l for a, l in self.verified)

    def check(self, cmd: str) -> None:
        """Raise SafetyError if cmd would write flash and is not allowed."""
        c = cmd.strip()
        toks = c.split()
        if not toks:
            return
        kind = self._classify(toks, c)
        if kind is None:
            return
        if not self.profile.allow_flash_write:
            raise SafetyError(f"refused: {c!r} writes flash; profile {self.profile.name!r} has allow_flash_write=false")
        if not self.i_understand:
            raise SafetyError(f"refused: {c!r} writes flash; pass --i-understand")
        if kind[0] == "unknown":
            raise SafetyError(f"refused: cannot parse flash command {c!r}")
        op, ram, off, length = kind
        if off is not None:
            for name, s, e in self.profile.protected_ranges:
                if off < e and off + length > s:
                    raise SafetyError(
                        f"refused: flash range 0x{off:x}+0x{length:x} overlaps protected {name} 0x{s:x}-0x{e:x}")
        if not self.verified:
            raise SafetyError("refused: no image CRC verified in this session (use `uboot flash` or a loady step first)")
        if ram is not None and not self._in_verified(ram, length):
            raise SafetyError(f"refused: RAM 0x{ram:x}+0x{length:x} is not inside a CRC-verified region")

    def _classify(self, toks, c):
        """Return None (not a flash write) or (op, ram_addr|None, flash_off|None, length) / ('unknown',)."""
        t0 = toks[0].lower()
        if t0 in ("mw", "mw.b", "mw.w", "mw.l", "mw.q", "cp", "cp.b", "cp.w", "cp.l", "mm", "nm"):
            # target address: mw/mm/nm arg1; cp arg2
            idx = 2 if t0.startswith("cp") else 1
            try:
                a = int(toks[idx], 16)
            except (IndexError, ValueError):
                return None
            for s, e in self.profile.flash_windows:
                if s <= a < e:
                    return ("mw", None, None, 0)
            return None
        if not _FLASH_WORDS.match(c):
            return None
        try:
            t1 = toks[1].lower() if len(toks) > 1 else ""
            args = [int(x, 16) for x in toks[2:] if re.fullmatch(r"(0x)?[0-9a-fA-F]+", x)]
            if t0 in ("sf", "spi", "nor", "nand") and t1 == "erase":
                if len(toks) >= 4 and toks[2] in ("bank",):
                    return ("unknown",)
                return ("erase", None, args[0], args[1])
            if t0 in ("sf", "spi", "nor", "nand") and t1 in ("write", "update"):
                return (t1, args[0], args[1], args[2])
            if t0 == "nand" and t1 == "erase.chip":
                return ("unknown",)
        except IndexError:
            return ("unknown",)
        return ("unknown",)


def is_flash_command(guard: Guard, cmd: str) -> bool:
    return guard._classify(cmd.split(), cmd.strip()) is not None

"""TOML config with named profiles."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # py3.10
    import tomli as tomllib

from .errors import ConfigError

DEFAULT_PATH = Path("~/.config/milker/config.toml").expanduser()
DEFAULT_PROMPT = r"(?m)^[^\n]{0,32}(=>|#|>) ?$"


def _int(v: Any) -> int:
    return v if isinstance(v, int) else int(str(v), 0)


@dataclass
class Profile:
    name: str = "default"
    port: str = "/dev/cu.usbserial-110"
    baud: int = 115200
    notes: str = ""
    eol: str = "\n"
    interrupt_key: str = "\x03"
    prompt_regex: str = DEFAULT_PROMPT
    power: dict = field(default_factory=lambda: {"backend": "none"})
    dtr: bool | None = None  # modem line level to set while opening; None leaves the OS default
    rts: bool | None = None
    tx_slice: int = 0  # loady: write at most this many bytes at a time, paced at the line rate (0 = whole block)
    allow_flash_write: bool = False
    flash_windows: list = field(default_factory=lambda: [(0x14000000, 0x18000000)])
    protected_ranges: list = field(default_factory=lambda: [("bootloader+env", 0x0, 0x50000)])

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "Profile":
        p = cls(name=name)
        for k in ("port", "notes", "eol", "interrupt_key", "prompt_regex"):
            if k in d:
                setattr(p, k, str(d[k]))
        if "baud" in d:
            p.baud = int(d["baud"])
        for k in ("dtr", "rts"):
            if k in d:
                setattr(p, k, bool(d[k]))
        if "tx_slice" in d:
            p.tx_slice = int(d["tx_slice"])
        if "power" in d:
            p.power = dict(d["power"])
        if "allow_flash_write" in d:
            p.allow_flash_write = bool(d["allow_flash_write"])
        try:
            if "flash_windows" in d:
                p.flash_windows = [(_int(a), _int(b)) for a, b in d["flash_windows"]]
            if "protected_ranges" in d:
                p.protected_ranges = [
                    (str(r.get("name", "protected")), _int(r["start"]), _int(r["end"]))
                    for r in d["protected_ranges"]
                ]
        except (KeyError, ValueError, TypeError) as e:
            raise ConfigError(f"profile {name}: bad range: {e}")
        return p

    def to_dict(self) -> dict:
        return {
            "name": self.name, "port": self.port, "baud": self.baud, "notes": self.notes,
            "eol": self.eol, "interrupt_key": self.interrupt_key, "prompt_regex": self.prompt_regex,
            "dtr": self.dtr, "rts": self.rts, "tx_slice": self.tx_slice,
            "power": self.power, "allow_flash_write": self.allow_flash_write,
            "flash_windows": [[hex(a), hex(b)] for a, b in self.flash_windows],
            "protected_ranges": [{"name": n, "start": hex(a), "end": hex(b)} for n, a, b in self.protected_ranges],
        }


def config_path(cli_path: str | None = None) -> Path:
    p = cli_path or os.environ.get("MILKER_CONFIG")
    return Path(p).expanduser() if p else DEFAULT_PATH


def load_profile(cli_path: str | None = None, profile: str | None = None) -> Profile:
    path = config_path(cli_path)
    if not path.exists():
        if cli_path or os.environ.get("MILKER_CONFIG"):
            raise ConfigError(f"config not found: {path}")
        return Profile(name=profile or "default")  # built-in defaults match the example
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")
    profiles = data.get("profiles", {})
    name = profile or os.environ.get("MILKER_PROFILE") or data.get("default_profile")
    if not name:
        if len(profiles) == 1:
            name = next(iter(profiles))
        else:
            raise ConfigError("no profile selected: use --profile or default_profile")
    if name not in profiles:
        raise ConfigError(f"profile {name!r} not in {path} (have: {', '.join(profiles) or 'none'})")
    return Profile.from_dict(name, profiles[name])

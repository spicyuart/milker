"""Power backends behind one interface."""
from __future__ import annotations
import subprocess
import time
import urllib.parse
import urllib.request
import json as _json

from .errors import PowerError


class Power:
    name = "base"

    def __init__(self, cfg: dict, dry_run: bool = False):
        self.cfg, self.dry_run = cfg, dry_run
        self.off_delay = float(cfg.get("off_delay", 3.0))

    def _on(self): raise NotImplementedError
    def _off(self): raise NotImplementedError
    def _status(self) -> str: return "unknown"

    def on(self):
        if self.dry_run:
            return self._say("on")
        self._on()

    def off(self):
        if self.dry_run:
            return self._say("off")
        self._off()

    def status(self) -> str:
        if self.dry_run:
            self._say("status")
            return "unknown"
        return self._status()

    def cycle(self, off_delay: float | None = None):
        d = self.off_delay if off_delay is None else off_delay
        if self.dry_run:
            return self._say(f"cycle (off, {d}s, on)")
        self._off()
        time.sleep(d)
        self._on()

    def _say(self, what):
        import sys
        print(f"[dry-run] power[{self.name}]: would {what}", file=sys.stderr)


class NonePower(Power):
    name = "none"
    def _on(self): pass
    def _off(self): pass
    def _status(self): return "unknown"


class ManualPower(Power):
    name = "manual"

    def __init__(self, cfg, dry_run=False, prompt=input):
        super().__init__(cfg, dry_run)
        self.prompt = prompt

    def _on(self): self.prompt("power ON now, then press Enter: ")
    def _off(self): self.prompt("power OFF now, then press Enter: ")
    def cycle(self, off_delay=None):
        if self.dry_run:
            return self._say("prompt for a manual power cycle")
        self.prompt("power cycle now (off, then on), then press Enter: ")


class TasmotaPower(Power):
    """Tasmota / OpenBeken: http://<host>/cm?cmnd=Power%20On"""
    name = "tasmota"

    def _cmd(self, c: str) -> str:
        host = self.cfg.get("host")
        if not host:
            raise PowerError("tasmota backend needs 'host'")
        url = f"http://{host}/cm?cmnd={urllib.parse.quote(c)}"
        if self.cfg.get("user"):
            url += f"&user={urllib.parse.quote(self.cfg['user'])}&password={urllib.parse.quote(self.cfg.get('password', ''))}"
        try:
            with urllib.request.urlopen(url, timeout=float(self.cfg.get("timeout", 5))) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            raise PowerError(f"tasmota request failed ({url}): {e}")

    def _on(self): self._cmd("Power On")
    def _off(self): self._cmd("Power Off")

    def _status(self):
        body = self._cmd("Power")
        try:
            v = str(_json.loads(body).get("POWER", "")).upper()
        except ValueError:
            v = body.upper()
        return "on" if "ON" in v else "off" if "OFF" in v else "unknown"


class TuyaPower(Power):
    name = "tuya"

    def _dev(self):
        try:
            import tinytuya
        except ImportError:
            raise PowerError("tinytuya not installed: pip install 'milker[tuya]'")
        c = self.cfg
        try:
            d = tinytuya.OutletDevice(c["device_id"], c["address"], c["local_key"])
        except KeyError as e:
            raise PowerError(f"tuya backend needs {e}")
        d.set_version(float(c.get("version", 3.3)))
        return d

    def _set(self, v: bool):
        r = self._dev().set_status(v, int(self.cfg.get("switch", 1)))
        if isinstance(r, dict) and r.get("Error"):
            raise PowerError(f"tuya: {r['Error']}")

    def _on(self): self._set(True)
    def _off(self): self._set(False)

    def _status(self):
        r = self._dev().status()
        if not isinstance(r, dict) or "dps" not in r:
            raise PowerError(f"tuya status failed: {r}")
        v = r["dps"].get(str(self.cfg.get("switch", 1)))
        return "on" if v else "off"


class KasaPower(Power):
    name = "kasa"

    def _run(self, action):
        try:
            import asyncio
            from kasa import Discover
        except ImportError:
            raise PowerError("python-kasa not installed: pip install 'milker[kasa]'")
        host = self.cfg.get("host")
        if not host:
            raise PowerError("kasa backend needs 'host'")

        async def go():
            dev = await Discover.discover_single(host)
            await dev.update()
            if action == "on": await dev.turn_on()
            elif action == "off": await dev.turn_off()
            await dev.update()
            return "on" if dev.is_on else "off"
        try:
            return asyncio.run(go())
        except Exception as e:
            raise PowerError(f"kasa: {e}")

    def _on(self): self._run("on")
    def _off(self): self._run("off")
    def _status(self): return self._run("status")


class ShellPower(Power):
    name = "shell"

    def _sh(self, key):
        cmd = self.cfg.get(key)
        if not cmd:
            raise PowerError(f"shell backend needs '{key}'")
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=float(self.cfg.get("timeout", 30)))
        if r.returncode != 0:
            raise PowerError(f"{key} command failed ({r.returncode}): {r.stderr.strip()}")
        return r.stdout.strip()

    def _on(self): self._sh("on")
    def _off(self): self._sh("off")

    def _status(self):
        if "status" not in self.cfg:
            return "unknown"
        out = self._sh("status").lower()
        return "on" if out in ("on", "1", "true") else "off" if out in ("off", "0", "false") else "unknown"


BACKENDS = {"none": NonePower, "manual": ManualPower, "tasmota": TasmotaPower, "openbeken": TasmotaPower,
            "tuya": TuyaPower, "tinytuya": TuyaPower, "kasa": KasaPower, "shell": ShellPower}


def make_power(cfg: dict, dry_run: bool = False) -> Power:
    b = str(cfg.get("backend", "none")).lower()
    if b not in BACKENDS:
        raise PowerError(f"unknown power backend {b!r} (have: {', '.join(sorted(BACKENDS))})")
    return BACKENDS[b](cfg, dry_run)

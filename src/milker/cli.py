"""`milk` command line. Talks to the milkd daemon; auto-starts it."""
from __future__ import annotations
import json
import os
import select
import sys
import time
from pathlib import Path

import click

from . import __version__
from .client import Client, daemon_running, start_daemon
from .config import Profile, config_path, load_profile
from .errors import MilkerError
from .paths import home
from .serialio import list_ports


class Ctx:
    def __init__(self, config, profile, as_json, dry_run):
        self.config, self.profile_name, self.json, self.dry_run = config, profile, as_json, dry_run
        self._p = None
        self._c = None

    @property
    def profile(self) -> Profile:
        if not self._p:
            self._p = load_profile(self.config, self.profile_name)
        return self._p

    @property
    def client(self) -> Client:
        if not self._c:
            self._c = Client().connect()
        return self._c

    def open(self) -> dict:
        return self.client.call(op="open", name=self.profile.name, profile=self.profile.to_dict(), dry_run=self.dry_run)

    def call(self, **req) -> dict:
        """Ensure the profile's session exists in the daemon, then call an op on it."""
        return self.client.call(session=self.open()["session"], **req)

    def out(self, data: dict, text: str | None = None) -> None:
        if self.json:
            click.echo(json.dumps({"ok": True, **data}))
        else:
            click.echo(text if text is not None else "\n".join(f"{k}: {v}" for k, v in data.items()))


COMMON = [
    click.Option(["--config"], envvar="MILKER_CONFIG", help="Config file (default ~/.config/milker/config.toml)."),
    click.Option(["--profile"], envvar="MILKER_PROFILE", help="Profile name."),
    click.Option(["--json", "as_json"], is_flag=True, help="Machine-readable output."),
    click.Option(["--dry-run"], is_flag=True, help="Print what would be sent; touch nothing."),
]


class Group(click.Group):
    """Maps errors to exit codes and JSON error objects."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except MilkerError as e:
            if ctx.meta.get("milker.json"):
                click.echo(json.dumps({"ok": False, "error": str(e), "code": e.code}))
            else:
                click.echo(f"error: {e}", err=True)
            ctx.exit(e.code)


def opt(*a, **k):
    def d(f):
        f.__click_params__ = getattr(f, "__click_params__", []) + [click.Option(a, **k)]
        return f
    return d


def arg(*a, **k):
    def d(f):
        f.__click_params__ = getattr(f, "__click_params__", []) + [click.Argument(a, **k)]
        return f
    return d


def command(group, name):
    """Subcommand that accepts the common options (before or after it) and receives a Ctx."""
    def deco(fn):
        @click.pass_context
        def wrapper(cctx, config, profile, as_json, dry_run, **kwargs):
            root = cctx.find_root().obj or {}
            c = Ctx(config or root.get("config"), profile or root.get("profile"),
                    as_json or root.get("json", False), dry_run or root.get("dry_run", False))
            cctx.meta["milker.json"] = c.json
            return fn(c, **kwargs)
        params = list(reversed(getattr(fn, "__click_params__", []))) + COMMON
        cmd = click.Command(name, callback=wrapper, params=params, help=fn.__doc__)
        group.add_command(cmd)
        return cmd
    return deco


@click.group(cls=Group)
@click.version_option(__version__, prog_name="milk")
@click.option("--config", envvar="MILKER_CONFIG")
@click.option("--profile", envvar="MILKER_PROFILE")
@click.option("--json", "as_json", is_flag=True)
@click.option("--dry-run", is_flag=True)
@click.pass_context
def cli(ctx, config, profile, as_json, dry_run):
    """milk: drive serial consoles and power for hardware reverse engineering."""
    ctx.obj = {"config": config, "profile": profile, "json": as_json, "dry_run": dry_run}
    ctx.meta["milker.json"] = as_json


# ---------------------------------------------------------------- config / ports
config_grp = click.Group("config", help="Config commands.")
cli.add_command(config_grp)


@command(config_grp, "show")
def config_show(c):
    """Show the resolved profile."""
    d = c.profile.to_dict()
    d["config_file"] = str(config_path(c.config))
    c.out({"profile": d}, json.dumps(d, indent=2))


@command(cli, "ports")
def ports(c):
    """List serial ports with VID/PID."""
    ps = list_ports()
    c.out({"ports": ps}, "\n".join(f"{p['device']}  {p['vid']}:{p['pid']}  {p['description']}" for p in ps) or "no ports")


# ---------------------------------------------------------------- daemon
daemon_grp = click.Group("daemon", help="Manage the background session daemon (milkd).")
cli.add_command(daemon_grp)


@command(daemon_grp, "start")
def daemon_start(c):
    """Start the daemon (no-op if running)."""
    was = daemon_running()
    start_daemon()
    c.out({"running": True, "already_running": was, "socket": str(home() / "d.sock")})


@command(daemon_grp, "stop")
def daemon_stop(c):
    """Stop the daemon and close all sessions."""
    if not daemon_running():
        return c.out({"running": False, "was_running": False}, "not running")
    try:
        Client(False).connect().call(op="shutdown")
    except MilkerError:
        pass
    for _ in range(50):
        if not daemon_running():
            break
        time.sleep(0.1)
    c.out({"running": False, "was_running": True}, "stopped")


@command(daemon_grp, "status")
def daemon_status(c):
    """Show daemon and sessions."""
    if not daemon_running():
        return c.out({"running": False, "sessions": []}, "not running")
    r = Client(False).connect().call(op="status")
    c.out({"running": True, **r}, f"running pid {r['pid']}, {len(r['sessions'])} session(s)\n" + "\n".join(
        f"  {s['name']}  {s['port']} @{s['baud']}  cursor={s['cursor']}  log={s['log']}" for s in r["sessions"]))


@command(cli, "open")
def open_(c):
    """Open this profile's session (also happens on first use)."""
    c.out(c.open())


@command(cli, "close")
def close_(c):
    """Close this profile's session (releases the port)."""
    r = c.client.call(op="close", name=c.profile.name)
    c.out(r, "closed" if r["closed"] else "no such session")


# ---------------------------------------------------------------- serial
@command(cli, "read")
@opt("--since", type=int, default=None, help="Cursor from an earlier call. Omit to just get the current cursor.")
@opt("--wait", type=float, default=0.0, help="Wait up to N seconds for new data.")
def read_(c, since, wait):
    """Read output after a cursor."""
    r = c.call(op="read", since=since, wait=wait)
    c.out(r, r["data"] if r["data"] else f"(no data) cursor={r['cursor']}")


@command(cli, "send")
@arg("text")
@opt("--raw", is_flag=True, help="Send bytes as given (escapes like \\x03 allowed; no EOL, no safety check).")
@opt("--no-eol", is_flag=True)
@opt("--i-understand", is_flag=True, help="Acknowledge a flash write.")
def send_(c, text, raw, no_eol, i_understand):
    """Send a line. Returns a cursor for `expect`/`read`."""
    if raw:
        text = text.encode().decode("unicode_escape")
    r = c.call(op="send", text=text, raw=raw, eol=not no_eol, i_understand=i_understand)
    c.out(r, f"sent; cursor={r['cursor']}")


@command(cli, "expect")
@arg("pattern")
@opt("--since", type=int, default=None, help="Search from this cursor (default: start of the last send).")
@opt("--timeout", type=float, default=10.0)
def expect_(c, pattern, since, timeout):
    """Wait for a regex. Exit 3 on timeout."""
    r = c.call(op="expect", pattern=pattern, since=since, timeout=timeout)
    c.out(r, r["before"] + r["match"])


@command(cli, "log")
@opt("--seconds", type=float, default=10.0)
@opt("--out", type=click.Path(), default=None, help="Output file (default: logs/ in the state dir).")
def log_(c, seconds, out):
    """Capture the boot log for N seconds."""
    start = c.call(op="read", since=None)["cursor"]
    if not c.dry_run:
        time.sleep(seconds)
    r = c.call(op="read", since=start)
    path = Path(out) if out else home() / "logs" / f"capture-{time.strftime('%Y%m%d-%H%M%S')}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = r["data"].replace("\r", "")
    path.write_text(f"# milker capture {time.strftime('%Y-%m-%dT%H:%M:%S%z')} profile={c.profile.name} seconds={seconds}\n{text}")
    c.out({"file": str(path), "bytes": len(r["data"]), "lines": len([l for l in text.split("\n") if l]),
           "cursor": r["cursor"], "data": r["data"]}, text or "(nothing received)")


@command(cli, "baud")
@arg("baud", type=int)
def baud_(c, baud):
    """Change baud mid-session."""
    c.out(c.call(op="baud", baud=baud))


@command(cli, "console")
def console(c):
    """Attach to the live session. Ctrl-] exits. Console input is not flash-guarded."""
    import termios
    import tty
    if not sys.stdin.isatty():
        raise MilkerError("console needs a terminal")
    cur = c.call(op="read", since=None)["cursor"]
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    click.echo("[attached; Ctrl-] to detach]", err=True)
    tty.setraw(fd)
    try:
        while True:
            r = c.call(op="read", since=cur, wait=0.05)
            cur = r["cursor"]
            if r["data"]:
                os.write(1, r["data"].replace("\r\n", "\n").replace("\n", "\r\n").encode())
            if select.select([fd], [], [], 0)[0]:
                b = os.read(fd, 256)
                if b"\x1d" in b:
                    break
                c.call(op="send", text=b.decode("utf-8", "replace"), raw=True)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        click.echo("\n[detached]", err=True)


# ---------------------------------------------------------------- power
def do_power(c: Ctx, action: str, off_delay=None) -> dict:
    """Manual backend prompts here (the daemon has no keyboard); others run in the daemon."""
    if c.profile.power.get("backend") == "manual" and not c.dry_run and action != "status":
        msg = {"on": "power ON", "off": "power OFF", "cycle": "power cycle"}[action]
        click.echo(f"{msg} now, then press Enter...", err=True)
        input()
        return {"backend": "manual", "state": action}
    return c.call(op="power", action=action, off_delay=off_delay)


@command(cli, "power")
@arg("action", type=click.Choice(["on", "off", "cycle", "status"]))
@opt("--off-delay", type=float, default=None)
def power_(c, action, off_delay):
    """Control the power backend."""
    r = do_power(c, action, off_delay)
    c.out(r, f"{r['backend']}: {r['state']}")


# ---------------------------------------------------------------- uboot
uboot_grp = click.Group("uboot", help="U-Boot helpers.")
cli.add_command(uboot_grp)


@command(uboot_grp, "break")
@opt("--timeout", type=float, default=60.0)
@opt("--no-power", is_flag=True, help="Do not power-cycle; the board is rebooted some other way.")
def uboot_break(c, timeout, no_power):
    """Power-cycle and spam the interrupt key until a prompt appears."""
    be = c.profile.power.get("backend", "none")
    if not no_power and be == "manual":
        do_power(c, "cycle")
    elif not no_power and be == "none":
        click.echo("power backend is 'none': power cycle the board yourself now", err=True)
    r = c.call(op="uboot_break", timeout=timeout, power=not no_power and be not in ("none", "manual"))
    c.out(r, f"prompt after {r.get('seconds')}s, {r.get('keys_sent')} keys")


@command(uboot_grp, "env")
def uboot_env(c):
    """printenv"""
    r = c.call(op="run", cmd="printenv")
    env = dict(l.split("=", 1) for l in r["output"].splitlines() if "=" in l)
    c.out({"env": env, "output": r["output"], "cursor": r["cursor"]}, r["output"])


@command(uboot_grp, "run")
@arg("cmd")
@opt("--timeout", type=float, default=10.0)
@opt("--i-understand", is_flag=True)
def uboot_run(c, cmd, timeout, i_understand):
    """Run one U-Boot command and print its output (flash writes are guarded)."""
    r = c.call(op="run", cmd=cmd, timeout=timeout, i_understand=i_understand)
    c.out(r, r["output"])


@command(uboot_grp, "loady")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@arg("addr")
@opt("--baud", type=int, default=None, help="Switch to this baud for the transfer (loady ADDR BAUD).")
def uboot_loady(c, file, addr, baud):
    """YMODEM upload FILE into RAM at ADDR, then verify with crc32."""
    r = c.call(op="loady", file=str(Path(file).resolve()), addr=addr, baud=baud)
    c.out(r, f"loaded {r['size']} bytes at {r['addr']}; crc32 {r.get('crc32_remote', 'not verified')} verified={r['verified']}")


@command(uboot_grp, "bootram")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@arg("addr")
@opt("--baud", type=int, default=None)
@opt("--bootargs", default=None)
@opt("--bootm-args", default="")
def uboot_bootram(c, file, addr, baud, bootargs, bootm_args):
    """Load a kernel to RAM and bootm. No flash write."""
    r = c.call(op="bootram", file=str(Path(file).resolve()), addr=addr, baud=baud, bootargs=bootargs, bootm_args=bootm_args)
    c.out(r, f"loaded; sent {r['booted']}; follow with `milk read --since {r['cursor']} --wait 5`")


@command(uboot_grp, "flash")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@opt("--ram", required=True, help="RAM address to stage the image.")
@opt("--offset", required=True, help="Flash offset to write.")
@opt("--baud", type=int, default=None)
@opt("--i-understand", is_flag=True)
def uboot_flash(c, file, ram, offset, baud, i_understand):
    """Stage in RAM, verify CRC, then sf erase + sf write (needs allow_flash_write and --i-understand)."""
    c.out(c.call(op="flash", file=str(Path(file).resolve()), addr=ram, offset=offset, baud=baud, i_understand=i_understand))


# ---------------------------------------------------------------- script
def load_script(path: Path) -> list:
    text = path.read_text()
    if path.suffix == ".toml":
        try:
            import tomllib
        except ModuleNotFoundError:
            import tomli as tomllib
        d = tomllib.loads(text)
    else:
        import yaml
        d = yaml.safe_load(text)
    steps = d if isinstance(d, list) else (d or {}).get("steps") or (d or {}).get("step")
    if not isinstance(steps, list):
        raise MilkerError(f"{path}: expected a list of steps")
    return steps


@command(cli, "script")
@arg("file", type=click.Path(exists=True, dir_okay=False))
def script_(c, file):
    """Run a YAML/TOML step list: send, expect, sleep, power, baud, run, break."""
    results = []
    for i, st in enumerate(load_script(Path(file)), 1):
        iu = bool(st.get("i_understand")) if isinstance(st, dict) else False
        if not isinstance(st, dict):
            raise MilkerError(f"step {i}: bad step {st!r}")
        if "send" in st:
            r = c.call(op="send", text=str(st["send"]), i_understand=iu)
        elif "expect" in st:
            r = c.call(op="expect", pattern=str(st["expect"]), timeout=float(st.get("timeout", 10)))
        elif "sleep" in st:
            if not c.dry_run:
                time.sleep(float(st["sleep"]))
            r = {}
        elif "power" in st:
            r = do_power(c, str(st["power"]))
        elif "baud" in st:
            r = c.call(op="baud", baud=int(st["baud"]))
        elif "run" in st:
            r = c.call(op="run", cmd=str(st["run"]), timeout=float(st.get("timeout", 10)), i_understand=iu)
        elif "break" in st:
            r = c.call(op="uboot_break", timeout=float(st.get("timeout", 60)), power=True)
        else:
            raise MilkerError(f"step {i}: unknown step {st!r}")
        results.append({"step": i, **st, "result": r})
        if not c.json:
            click.echo(f"step {i}: {st} ok", err=True)
    c.out({"steps": results}, f"{len(results)} steps ok")


def main():
    cli(prog_name="milk")


if __name__ == "__main__":
    main()

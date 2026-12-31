"""The `milk` command line. Sends requests to the milkd daemon and starts it if needed."""
from __future__ import annotations
import json
import os
import re
import select
import sys
import time
import zlib
from pathlib import Path

import click

from . import __version__
from .client import Client, daemon_running, start_daemon, stop_daemon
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
    click.Option(["--json", "as_json"], is_flag=True, help="Print one JSON object."),
    click.Option(["--dry-run"], is_flag=True, help="Show what would be sent. Send nothing."),
]


class Group(click.Group):
    """Turns MilkerError into an exit code and, with --json, a JSON error object."""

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
    """Register a subcommand that takes the common options before or after its name."""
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
    """milk: serial consoles and power control for hardware reverse engineering."""
    ctx.obj = {"config": config, "profile": profile, "json": as_json, "dry_run": dry_run}
    ctx.meta["milker.json"] = as_json


# ---------------------------------------------------------------- esp32 bridge board
esp32_grp = click.Group("esp32", help="Manage the MicroPython ESP32 UART bridge on the profile's port.")
cli.add_command(esp32_grp)


def esp32_port(c: Ctx) -> str:
    """Release the profile's port from milkd and return it."""
    if daemon_running():
        c.client.call(op="close", name=c.profile.name)
    return c.profile.port


@command(esp32_grp, "repl")
def esp32_repl(c):
    """Reset the board into the MicroPython REPL (stops the bridge). Then use `milk esp32 exec`, or mpremote."""
    from . import esp32
    esp32.reset(esp32_port(c), True)
    c.out({"repl": True}, "REPL ready.")


@command(esp32_grp, "exec")
@arg("code")
def esp32_exec(c, code):
    """Reset into the REPL, run one line of Python, print the result. The bridge stays off until `milk esp32 bridge`."""
    from . import esp32
    port = esp32_port(c)
    esp32.reset(port, True)
    out = esp32.mpremote(port, "exec", code)
    c.out({"output": out}, out)


@command(esp32_grp, "install")
@opt("--file", "file", default=None, help="MicroPython file to install as main.py (default: esp32/main.py).")
def esp32_install(c, file):
    """Reset into the REPL, copy main.py to the board and start the bridge."""
    from . import esp32
    src = Path(file) if file else esp32.BRIDGE
    if not src.is_file():
        raise MilkerError(f"no such file: {src}")
    port = esp32_port(c)
    esp32.reset(port, True)
    esp32.mpremote(port, "cp", str(src), ":main.py")
    esp32.reset(port, False)
    c.out({"installed": str(src)}, f"installed {src}; bridge starting")


@command(esp32_grp, "bridge")
def esp32_bridge(c):
    """Reset the board so it starts the bridge."""
    from . import esp32
    esp32.reset(esp32_port(c), False)
    c.out({"bridge": True}, "bridge starting")


# ---------------------------------------------------------------- config / ports
config_grp = click.Group("config", help="Inspect the config.")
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
daemon_grp = click.Group("daemon", help="Start, stop or inspect the daemon (milkd).")
cli.add_command(daemon_grp)


@command(daemon_grp, "start")
def daemon_start(c):
    """Start the daemon if it is not running."""
    was = daemon_running()
    start_daemon()
    c.out({"running": True, "already_running": was, "socket": str(home() / "d.sock")})


@command(daemon_grp, "stop")
@click.option("--force", is_flag=True, help="Also kill our stale daemons holding this profile's port.")
def daemon_stop(c, force):
    """Stop the daemon (SIGTERM, then SIGKILL) and confirm the process and port are free."""
    try:
        port = c.profile.port
    except MilkerError:
        port = None
    if force and not port:
        raise MilkerError("--force needs a profile with a port")
    pids = stop_daemon(port, force)
    c.out({"running": False, "was_running": bool(pids), "pids": pids}, f"stopped {pids}" if pids else "not running")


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
    """Open this profile's session. Other commands do this on first use."""
    c.out(c.open())


@command(cli, "close")
def close_(c):
    """Close this profile's session and release the port."""
    r = c.client.call(op="close", name=c.profile.name)
    c.out(r, "closed" if r["closed"] else "no such session")


# ---------------------------------------------------------------- serial
@command(cli, "read")
@opt("--since", type=int, default=None, help="Cursor from an earlier call. Without it, only the current cursor is returned.")
@opt("--wait", type=float, default=0.0, help="Wait up to this many seconds for new data.")
def read_(c, since, wait):
    """Read output after a cursor."""
    r = c.call(op="read", since=since, wait=wait)
    c.out(r, r["data"] if r["data"] else f"(no data) cursor={r['cursor']}")


@command(cli, "send")
@arg("text")
@opt("--raw", is_flag=True, help="Send the text as given. Escapes like \\x03 work. No line ending, no flash guard.")
@opt("--no-eol", is_flag=True)
@opt("--i-understand", is_flag=True, help="Acknowledge a flash write.")
def send_(c, text, raw, no_eol, i_understand):
    """Send a line and return a cursor for `expect` and `read`."""
    if raw:
        text = text.encode().decode("unicode_escape")
    r = c.call(op="send", text=text, raw=raw, eol=not no_eol, i_understand=i_understand)
    c.out(r, f"sent; cursor={r['cursor']}")


@command(cli, "expect")
@arg("pattern")
@opt("--since", type=int, default=None, help="Search from this cursor. Default: the last send.")
@opt("--timeout", type=float, default=10.0, help="Seconds to wait before exit 3.")
def expect_(c, pattern, since, timeout):
    """Wait for a regex to match. Exits 3 on timeout."""
    r = c.call(op="expect", pattern=pattern, since=since, timeout=timeout)
    c.out(r, r["before"] + r["match"])


@command(cli, "log")
@opt("--seconds", type=float, default=10.0, help="How long to capture.")
@opt("--out", type=click.Path(), default=None, help="Output file. Default: a new file in the state dir logs/.")
def log_(c, seconds, out):
    """Capture console output for N seconds and save it."""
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
    """Change the baud rate of the open session."""
    c.out(c.call(op="baud", baud=baud))


@command(cli, "console")
def console(c):
    """Attach to the live session; Ctrl-] detaches. Typed input skips the flash guard."""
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
    """Run a power action. The manual backend prompts here because the daemon has no keyboard."""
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
    """Switch power on or off, cycle it, or read its state."""
    r = do_power(c, action, off_delay)
    c.out(r, f"{r['backend']}: {r['state']}")


# ---------------------------------------------------------------- uboot
uboot_grp = click.Group("uboot", help="Talk to U-Boot.")
cli.add_command(uboot_grp)


@command(uboot_grp, "break")
@opt("--timeout", type=float, default=60.0)
@opt("--no-power", is_flag=True, help="Skip the power cycle. Reboot the board yourself.")
def uboot_break(c, timeout, no_power):
    """Power cycle, then send the interrupt key until the U-Boot prompt appears."""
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
    """Run one U-Boot command and print its output. Flash writes need the guard to allow them."""
    r = c.call(op="run", cmd=cmd, timeout=timeout, i_understand=i_understand)
    c.out(r, r["output"])


@command(uboot_grp, "loady")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@arg("addr")
@opt("--baud", type=int, default=None, help="Switch to this baud for the transfer.")
@opt("--chunk", default="0x40000", help="Send in chunks of this many bytes, each crc32-checked and resent on failure (0 = one transfer).")
def uboot_loady(c, file, addr, baud, chunk):
    """Upload FILE to RAM at ADDR over YMODEM, then check its crc32."""
    r = c.call(op="loady", file=str(Path(file).resolve()), addr=addr, baud=baud, chunk=chunk)
    c.out(r, f"loaded {r['size']} bytes at {r['addr']}; crc32 {r.get('crc32_remote', 'not verified')} verified={r['verified']}")


@command(uboot_grp, "bootram")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@arg("addr")
@opt("--baud", type=int, default=None)
@opt("--bootargs", default=None)
@opt("--bootm-args", default="")
@opt("--chunk", default="0x40000", help="Send in chunks of this many bytes, each crc32-checked and resent on failure (0 = one transfer).")
def uboot_bootram(c, file, addr, baud, bootargs, bootm_args, chunk):
    """Upload a kernel to RAM and run bootm. Writes no flash."""
    r = c.call(op="bootram", file=str(Path(file).resolve()), addr=addr, baud=baud, bootargs=bootargs, bootm_args=bootm_args, chunk=chunk)
    c.out(r, f"loaded; sent {r['booted']}; follow with `milk read --since {r['cursor']} --wait 5`")


@command(uboot_grp, "flash")
@arg("file", type=click.Path(exists=True, dir_okay=False))
@opt("--ram", required=True, help="RAM address to load the image to.")
@opt("--offset", required=True, help="Flash offset to write to.")
@opt("--baud", type=int, default=None)
@opt("--i-understand", is_flag=True)
@opt("--chunk", default="0x40000", help="Send in chunks of this many bytes, each crc32-checked and resent on failure (0 = one transfer).")
def uboot_flash(c, file, ram, offset, baud, i_understand, chunk):
    """Load FILE to RAM, check its crc32, then sf erase and sf write. Needs allow_flash_write and --i-understand."""
    c.out(c.call(op="flash", file=str(Path(file).resolve()), addr=ram, offset=offset, baud=baud, i_understand=i_understand, chunk=chunk))


MD_LINE = re.compile(r"^[0-9a-fA-F]{8}: ((?:[0-9a-fA-F]{2} ){16})", re.M)


@command(uboot_grp, "dump")
@arg("out", type=click.Path(dir_okay=False))
@opt("--offset", default="0x0", help="First flash offset to read.")
@opt("--size", default="0x1000000", help="Bytes to read.")
@opt("--ram", default="0x42000000", help="RAM address for sf read.")
@opt("--chunk", default="0x4000", help="Bytes per sf read / md.b round (keep the md.b text under the daemon's 4 MiB buffer).")
@opt("--retries", type=int, default=4)
@opt("--like", type=click.Path(exists=True, dir_okay=False), default=None,
     help="Reference image of the same flash (e.g. another unit's dump): a chunk whose crc32 matches it is copied from it, not sent.")
def uboot_dump(c, out, offset, size, ram, chunk, retries, like):
    """Read flash to OUT over the console: sf read, crc32, md.b, compare. Reads only.

    Chunks that are all 0xFF or all 0x00 (by the device's crc32) are filled in
    without md.b. OUT.csv lists each chunk's offset, crc32 and how it was got;
    a rerun skips the chunks already in it. With --like, only chunks whose
    crc32 differs from the reference image are sent."""
    off0, total, ramv, step = (int(x, 0) for x in (offset, size, ram, chunk))
    outp, csvp = Path(out), Path(out + ".csv")
    done = {}
    if csvp.exists():
        for line in csvp.read_text().splitlines():
            o, crc, how = line.split()
            done[int(o, 16)] = (int(crc, 16), how)
    if not outp.exists():
        outp.write_bytes(b"\xff" * total)
    fills = {zlib.crc32(b"\xff" * step) & 0xFFFFFFFF: b"\xff", zlib.crc32(b"\0" * step) & 0xFFFFFFFF: b"\0"}
    secs = step * 5 / (c.profile.baud / 10) + 30  # md.b prints about 4.7 chars per byte
    c.call(op="run", cmd="sf probe 0", timeout=10)
    ref = Path(like).read_bytes() if like else None
    stats = {"ok": 0, "filled": 0, "ref": 0, "resent": 0, "skipped": 0}
    with open(outp, "r+b") as f, open(csvp, "a") as log:
        for off in range(off0, off0 + total, step):
            if off in done:
                stats["skipped"] += 1
                continue
            for attempt in range(retries + 1):
                c.call(op="run", cmd=f"sf read {ramv:x} {off:x} {step:x}", timeout=30)
                r = c.call(op="run", cmd=f"crc32 {ramv:x} {step:x}", timeout=30)
                m = re.search(r"==>\s*([0-9a-fA-F]{8})\b", r["output"])
                if not m:
                    raise MilkerError(f"cannot parse crc32 output at 0x{off:x}: {r['output']!r}")
                want = int(m.group(1), 16)
                if want in fills:
                    blk, how = fills[want] * step, "fill-" + fills[want].hex()
                    stats["filled"] += 1
                    break
                rblk = ref[off:off + step] if ref is not None else b""
                if len(rblk) == step and zlib.crc32(rblk) & 0xFFFFFFFF == want:
                    blk, how = rblk, "ref"
                    stats["ref"] += 1
                    break
                txt = c.call(op="run", cmd=f"md.b {ramv:x} {step:x}", timeout=secs)["output"]
                blk = bytes.fromhex("".join(MD_LINE.findall(txt)))
                if len(blk) == step and zlib.crc32(blk) & 0xFFFFFFFF == want:
                    how = "ok"
                    stats["ok"] += 1
                    break
                stats["resent"] += 1
                click.echo(f"0x{off:x} bad read ({len(blk)} bytes), try {attempt + 1}", err=True)
            else:
                raise MilkerError(f"chunk 0x{off:x} failed {retries + 1} times")
            f.seek(off - off0)
            f.write(blk)
            f.flush()
            log.write(f"0x{off:x} {want:08x} {how}\n")
            log.flush()
            if not c.json:
                click.echo(f"0x{off:x} {want:08x} {how}")
    data = outp.read_bytes()
    c.out({"out": str(outp), "size": len(data), "crc32": f"{zlib.crc32(data) & 0xFFFFFFFF:08x}", **stats},
          f"{outp}: {len(data)} bytes, crc32 {zlib.crc32(data) & 0xFFFFFFFF:08x}, {stats}")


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
    """Run a YAML or TOML list of steps: send, expect, sleep, power, baud, run, break."""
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

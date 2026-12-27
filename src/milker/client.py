import json
import os
import signal
import socket
import subprocess
import sys
import time

from . import errors
from .paths import home, sock_path

_BY_CODE = {c.code: c for c in (errors.ConfigError, errors.ExpectTimeout, errors.PortError,
                                errors.SafetyError, errors.VerifyError, errors.PowerError)}


class Client:
    def __init__(self, autostart: bool = True):
        self.autostart = autostart
        self.sock = None

    def connect(self):
        try:
            self._connect()
        except OSError:
            if not self.autostart:
                raise errors.MilkerError("daemon not running (milk daemon start)")
            start_daemon()
            self._connect()
        return self

    def _connect(self):
        s = socket.socket(socket.AF_UNIX)
        s.connect(str(sock_path()))
        self.sock, self.f = s, s.makefile("rwb")

    def call(self, **req) -> dict:
        if not self.sock:
            self.connect()
        self.f.write((json.dumps(req) + "\n").encode())
        self.f.flush()
        line = self.f.readline()
        if not line:
            raise errors.MilkerError("daemon closed the connection")
        r = json.loads(line)
        if not r.pop("ok"):
            raise _BY_CODE.get(r.get("code"), errors.MilkerError)(r["error"])
        return r

    def close(self):
        if self.sock:
            self.sock.close()


def daemon_running() -> bool:
    try:
        Client(False).connect().call(op="ping")
        return True
    except (OSError, errors.MilkerError):
        return False


def start_daemon(timeout: float = 10.0) -> None:
    if daemon_running():
        return
    log = open(home() / "daemon.log", "ab")
    subprocess.Popen([sys.executable, "-m", "milker.daemon"], stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, start_new_session=True, env=os.environ.copy())
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if daemon_running():
            return
        time.sleep(0.1)
    raise errors.MilkerError(f"daemon did not start; see {home() / 'daemon.log'}")


def _is_daemon(pid: int) -> bool:
    """True only if pid is a live `milker.daemon` process (never kill anything else)."""
    r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    return "milker.daemon" in r.stdout


def port_holders(port: str) -> list[int]:
    """PIDs of our own daemons that have this serial device open."""
    r = subprocess.run(["lsof", "-t", "--", port], capture_output=True, text=True)
    return [int(p) for p in r.stdout.split() if int(p) != os.getpid() and _is_daemon(int(p))]


def daemon_pids(port: str | None = None) -> list[int]:
    """Our daemon's real pids: the one answering on the socket, the pidfile's, and (with port) the port holders."""
    pids: list[int] = []
    try:
        pids.append(Client(False).connect().call(op="ping")["pid"])
    except (OSError, errors.MilkerError):
        pass
    try:
        pids.append(int((home() / "d.pid").read_text()))
    except (OSError, ValueError):
        pass
    if port:
        pids += port_holders(port)
    return sorted({p for p in pids if _is_daemon(p)})


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    r = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")  # zombie = gone


def _wait_gone(pids: list[int], secs: float) -> list[int]:
    end = time.monotonic() + secs
    while time.monotonic() < end and any(_alive(p) for p in pids):
        time.sleep(0.1)
    return [p for p in pids if _alive(p)]


def stop_daemon(port: str | None = None, force: bool = False) -> list[int]:
    """Stop our daemon for real: ask nicely, then SIGTERM, then SIGKILL. Returns pids that were stopped.
    Without force only the daemon reachable via socket/pidfile is touched; force also takes any of our
    daemons holding `port` (orphans whose socket or pidfile was lost). Raises if something survives."""
    pids = daemon_pids(port if force else None)
    try:
        Client(False).connect().call(op="shutdown")
    except (OSError, errors.MilkerError):
        pass
    left = _wait_gone(pids, 5)
    for sig, secs in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        for p in left:
            try: os.kill(p, sig)
            except ProcessLookupError: pass
        left = _wait_gone(left, secs)
    if left:
        raise errors.MilkerError(f"could not stop daemon pid {left}")
    if port and not force and port_holders(port):
        raise errors.MilkerError(f"{port} is still held by a stale milker daemon; run: milk daemon stop --force")
    for f in (sock_path(), home() / "d.pid"):
        try: f.unlink()
        except OSError: pass
    return pids

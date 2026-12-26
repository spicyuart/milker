import json
import os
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

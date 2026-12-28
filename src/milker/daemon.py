"""milkd: holds the serial ports and power backends. The CLI talks to it over a Unix socket."""
from __future__ import annotations
import json
import os
import signal
import socketserver
import sys
import threading
import time
from pathlib import Path

from .config import Profile
from .errors import MilkerError
from .paths import home, sock_path
from .session import Session


class State:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()
        self.server = None
        self.started = time.time()

    def get(self, name: str) -> Session:
        s = self.sessions.get(name)
        if not s:
            raise MilkerError(f"no session {name!r}; open one first")
        return s

    def open(self, name: str, profile: dict, dry_run: bool) -> Session:
        key = f"{name}:dry" if dry_run else name
        with self.lock:
            s = self.sessions.get(key)
            if s and not s.stop:
                return s
            if s:
                s.close()
            s = Session(key, Profile.from_dict(name, profile), dry_run).open()
            self.sessions[key] = s
            return s


def handle(st: State, req: dict) -> dict:
    op = req.get("op")
    if op == "ping":
        return {"pid": os.getpid(), "uptime": round(time.time() - st.started, 1)}
    if op == "shutdown":
        threading.Thread(target=st.server.shutdown, daemon=True).start()
        return {}
    if op == "status":
        return {"pid": os.getpid(), "uptime": round(time.time() - st.started, 1),
                "sessions": [{"name": k, "port": s.profile.port, "baud": s.port.baud, "cursor": s.end(),
                              "dry_run": s.dry_run, "log": str(s.log_path), "alive": not s.stop}
                             for k, s in st.sessions.items()]}
    if op == "open":
        s = st.open(req["name"], req["profile"], bool(req.get("dry_run")))
        return {"session": s.name, "port": s.profile.port, "baud": s.port.baud, "cursor": s.end(), "log": str(s.log_path)}
    if op == "close":
        key = req["name"]
        with st.lock:
            s = st.sessions.pop(key, None) or st.sessions.pop(key + ":dry", None)
        if s:
            s.close()
        return {"closed": bool(s)}
    s = st.get(req["session"])
    if op == "read":
        return s.read(req.get("since"), float(req.get("wait", 0)))
    if op == "send":
        return s.send(req["text"], req.get("eol", True), req.get("raw", False), req.get("i_understand", False))
    if op == "expect":
        return s.expect(req["pattern"], req.get("since"), float(req.get("timeout", 10)))
    if op == "baud":
        s.set_baud(int(req["baud"]))
        return {"baud": s.port.baud}
    if op == "power":
        return s.do_power(req["action"], req.get("off_delay"))
    if op == "run":
        return s.run(req["cmd"], float(req.get("timeout", 10)), req.get("i_understand", False))
    if op == "uboot_break":
        return s.uboot_break(float(req.get("timeout", 60)), do_power=req.get("power", True))
    if op in ("loady", "bootram", "flash"):
        data = Path(req["file"]).read_bytes()
        name, addr, baud = req["file"], int(req["addr"], 0), req.get("baud")
        chunk = int(str(req.get("chunk", 0x40000)), 0)
        if op == "loady":
            return s.loady(data, name, addr, baud, chunk=chunk)
        if op == "bootram":
            return s.bootram(data, name, addr, baud, req.get("bootargs"), req.get("bootm_args", ""), chunk=chunk)
        return s.flash(data, name, addr, int(req["offset"], 0), baud, req.get("i_understand", False), chunk=chunk)
    raise MilkerError(f"unknown op {op!r}")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        st: State = self.server.state
        for line in self.rfile:
            try:
                req = json.loads(line)
                resp = {"ok": True, **handle(st, req)}
            except MilkerError as e:
                resp = {"ok": False, "error": str(e), "code": e.code}
            except Exception as e:  # keep the daemon alive
                resp = {"ok": False, "error": f"{type(e).__name__}: {e}", "code": 1}
            try:
                self.wfile.write((json.dumps(resp) + "\n").encode())
                self.wfile.flush()
            except OSError:
                return


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def make_server(path: Path | None = None) -> Server:
    path = path or sock_path()
    if path.exists():
        path.unlink()
    srv = Server(str(path), Handler)
    os.chmod(path, 0o600)
    srv.state = State()
    srv.state.server = srv
    return srv


def serve() -> None:
    srv = make_server()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # run the cleanup below
    (home() / "d.pid").write_text(str(os.getpid()))
    try:
        srv.serve_forever()
    finally:
        for s in list(srv.state.sessions.values()):
            s.close()
        srv.server_close()
        for f in (sock_path(), home() / "d.pid"):
            try: f.unlink()
            except OSError: pass


if __name__ == "__main__":
    serve()

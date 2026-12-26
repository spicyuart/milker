import os
import uuid
from pathlib import Path

import pytest

from milker import daemon, power
from fakes import FakePower, FakeUBoot

ROOT = Path(__file__).resolve().parent.parent


def pytest_configure(config):
    (ROOT / "scratch").mkdir(exist_ok=True)  # --basetemp lives here; keeps test files out of /tmp


@pytest.fixture
def dev():
    d = FakeUBoot()
    FakePower.device, FakePower.events = d, []
    yield d
    d.close()


@pytest.fixture
def home(monkeypatch):
    h = ROOT / "scratch" / "h" / uuid.uuid4().hex[:6]   # short: unix socket path limit
    h.mkdir(parents=True)
    monkeypatch.setenv("MILKER_HOME", str(h))
    monkeypatch.delenv("MILKER_CONFIG", raising=False)
    monkeypatch.delenv("MILKER_PROFILE", raising=False)
    return h


@pytest.fixture
def milkd(home, monkeypatch):
    """In-process daemon on a Unix socket (same code path as the real one)."""
    import threading
    monkeypatch.setitem(power.BACKENDS, "fake", FakePower)
    srv = daemon.make_server()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    for s in list(srv.state.sessions.values()):
        s.close()
    srv.server_close()


@pytest.fixture
def cfg(home, dev):
    p = home / "config.toml"
    p.write_text(f'''
default_profile = "t"
[profiles.t]
port = "{dev.path}"
baud = 115200
power = {{ backend = "fake" }}
allow_flash_write = false
[profiles.rw]
port = "{dev.path}"
power = {{ backend = "fake" }}
allow_flash_write = true
protected_ranges = [{{ name = "boot", start = "0x0", end = "0x50000" }}]
''')
    return str(p)

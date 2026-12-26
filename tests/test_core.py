import pytest

from milker.config import load_profile
from milker.errors import ConfigError, SafetyError
from milker.power import make_power
from milker.safety import Guard
from milker import ymodem


def test_config_profiles(tmp_path, monkeypatch):
    p = tmp_path / "c.toml"
    p.write_text('default_profile="a"\n[profiles.a]\nport="/dev/x"\nbaud=57600\n[profiles.b]\nport="/dev/y"\n')
    assert load_profile(str(p)).baud == 57600
    assert load_profile(str(p), "b").port == "/dev/y"
    monkeypatch.setenv("MILKER_PROFILE", "b")
    assert load_profile(str(p)).port == "/dev/y"
    with pytest.raises(ConfigError):
        load_profile(str(p), "nope")


def guard(allow=True, iu=True, verified=((0x42000000, 0x10000),)):
    from milker.config import Profile
    g = Guard(Profile(allow_flash_write=allow), i_understand=iu)
    g.verified = list(verified)
    return g


def test_guard_refusals():
    guard(allow=False).check("printenv")
    with pytest.raises(SafetyError, match="allow_flash_write"):
        guard(allow=False).check("sf erase 50000 10000")
    with pytest.raises(SafetyError, match="i-understand"):
        guard(iu=False).check("sf erase 50000 10000")
    with pytest.raises(SafetyError, match="protected"):
        guard().check("sf erase 40000 20000")           # overlaps 0-0x50000
    with pytest.raises(SafetyError, match="protected"):
        guard().check("sf write 42000000 0 1000")
    with pytest.raises(SafetyError, match="CRC"):
        guard(verified=()).check("sf erase 50000 10000")
    with pytest.raises(SafetyError, match="verified region"):
        guard().check("sf write 43000000 50000 1000")
    with pytest.raises(SafetyError):
        guard(allow=False).check("mw.l 14000000 0")     # memory-mapped flash
    guard().check("sf erase 50000 10000")
    guard().check("sf write 42000000 50000 1000")
    guard(allow=False).check("mw.l 80000000 0")          # plain RAM is fine


def test_power_none_manual_shell(tmp_path):
    assert make_power({"backend": "none"}).status() == "unknown"
    asked = []
    from milker.power import ManualPower
    ManualPower({}, prompt=asked.append).cycle()
    assert "power cycle now" in asked[0]
    f = tmp_path / "state"
    sh = make_power({"backend": "shell", "on": f"echo on > {f}", "off": f"echo off > {f}", "status": f"cat {f}"})
    sh.on(); assert sh.status() == "on"
    sh.off(); assert sh.status() == "off"


def test_power_tasmota_http():
    import http.server, threading
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"POWER":"ON"}')
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    p = make_power({"backend": "tasmota", "host": f"127.0.0.1:{srv.server_port}"})
    p.on(); assert p.status() == "on"
    assert seen[0] == "/cm?cmnd=Power%20On"
    srv.shutdown()


def test_dry_run_power(capsys):
    make_power({"backend": "shell", "on": "false", "off": "false"}, dry_run=True).cycle()
    assert "would" in capsys.readouterr().err


def test_crc16_known():
    assert ymodem.crc16(b"123456789") == 0x31C3

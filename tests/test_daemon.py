import json
import os
import zlib

import pytest
from click.testing import CliRunner

from milker.cli import cli
from milker.client import Client
from fakes import FakePower


def milk(cfg, *args, profile="t", ok=True):
    r = CliRunner().invoke(cli, ["--config", cfg, "--profile", profile, "--json", *args])
    if ok:
        assert r.exit_code == 0, r.output
    return r.exit_code, json.loads(r.output.strip().splitlines()[-1])


def test_cursor_send_expect_across_calls(milkd, cfg, dev):
    _, o = milk(cfg, "read")
    cur = o["cursor"]
    _, s = milk(cfg, "send", "printenv")                      # separate CLI call
    _, e = milk(cfg, "expect", "bootcmd=\\S+", "--since", str(s["cursor"]))  # and another
    assert e["match"].startswith("bootcmd=")
    milk(cfg, "expect", "=> ", "--since", str(e["cursor"]))     # rest of the output is in
    _, r = milk(cfg, "read", "--since", str(cur))
    assert "baudrate=115200" in r["data"] and r["cursor"] > cur
    _, r2 = milk(cfg, "read", "--since", str(r["cursor"]))
    assert r2["data"] == ""


def test_expect_timeout_exit_code(milkd, cfg):
    code, o = milk(cfg, "expect", "never-appears", "--timeout", "0.3", ok=False)
    assert code == 3 and not o["ok"]


def test_session_persists_between_clients(milkd, cfg):
    milk(cfg, "open")
    st = Client(False).connect().call(op="status")
    assert [s["name"] for s in st["sessions"]] == ["t"]
    milk(cfg, "send", "printenv")
    milk(cfg, "expect", "baudrate=")
    _, o = milk(cfg, "read", "--since", "0")
    assert "bootcmd" in o["data"]
    _, c = milk(cfg, "close")
    assert c["closed"]
    assert Client(False).connect().call(op="status")["sessions"] == []


def test_persistent_log(milkd, cfg, home):
    milk(cfg, "send", "printenv")
    milk(cfg, "expect", "baudrate")
    assert "baudrate=115200" in (home / "logs" / "t.log").read_text()


def test_uboot_env_and_run(milkd, cfg):
    _, o = milk(cfg, "uboot", "env")
    assert o["env"]["baudrate"] == "115200"


def test_uboot_break_power_cycles(milkd, cfg, dev):
    _, o = milk(cfg, "uboot", "break", "--timeout", "10")
    assert o["prompt"] and FakePower.events == ["off", "on"]
    assert dev.autoboot_window is False


def test_loady_verifies_crc(milkd, cfg, dev, tmp_path, home):
    f = home / "k.bin"
    blob = bytes(range(256)) * 13 + b"tail"
    f.write_bytes(blob)
    _, o = milk(cfg, "uboot", "loady", str(f), "0x42000000")
    assert o["verified"] and o["crc32_remote"] == f"{zlib.crc32(blob):08x}"
    assert dev.mem[0x42000000] == blob


def test_loady_crc_mismatch_exit_6(milkd, cfg, dev, home):
    dev.corrupt_loady = True
    f = home / "k.bin"
    f.write_bytes(b"A" * 3000)
    code, o = milk(cfg, "uboot", "loady", str(f), "0x42000000", ok=False)
    assert code == 6 and "mismatch" in o["error"]


def test_bootram_no_flash(milkd, cfg, dev, home):
    f = home / "k.bin"
    f.write_bytes(b"K" * 2000)
    milk(cfg, "uboot", "bootram", str(f), "0x42000000", "--bootargs", "console=ttyAMA0")
    milk(cfg, "expect", "Starting kernel", "--timeout", "5")
    assert dev.booted and not any(l.startswith("sf ") for l in dev.lines)


def test_flash_refused_by_default(milkd, cfg, dev):
    code, o = milk(cfg, "send", "sf erase 50000 10000", "--i-understand", ok=False)
    assert code == 5
    assert "sf erase 50000 10000" not in dev.lines


def test_flash_needs_iunderstand_and_protected(milkd, cfg, dev, home):
    f = home / "img.bin"
    f.write_bytes(b"I" * 5000)
    code, _ = milk(cfg, "uboot", "flash", str(f), "--ram", "0x42000000", "--offset", "0x50000", profile="rw", ok=False)
    assert code == 5
    code, o = milk(cfg, "uboot", "flash", str(f), "--ram", "0x42000000", "--offset", "0x10000", "--i-understand", profile="rw", ok=False)
    assert code == 5 and "protected" in o["error"]
    assert not any(l.startswith("loady") for l in dev.lines)   # refused before any transfer
    code, o = milk(cfg, "uboot", "flash", str(f), "--ram", "0x42000000", "--offset", "0x50000", "--i-understand", profile="rw")
    assert o["flashed"] and o["verified"]
    cmds = [l for l in dev.lines]
    assert cmds.index(next(l for l in cmds if l.startswith("crc32"))) < cmds.index(next(l for l in cmds if l.startswith("sf erase")))


def test_flash_not_run_when_crc_fails(milkd, cfg, dev, home):
    dev.corrupt_loady = True
    f = home / "img.bin"
    f.write_bytes(b"I" * 5000)
    code, _ = milk(cfg, "uboot", "flash", str(f), "--ram", "0x42000000", "--offset", "0x50000", "--i-understand", profile="rw", ok=False)
    assert code == 6 and not any(l.startswith("sf erase") for l in dev.lines)


def test_dry_run_sends_nothing(milkd, cfg, dev):
    _, o = milk(cfg, "--dry-run", "send", "reset")
    assert o["dry_run"] and "reset" not in dev.lines
    _, o = milk(cfg, "--dry-run", "uboot", "flash", "--help", ok=False) if False else (0, {})


def test_baud_and_script(milkd, cfg, dev, home):
    s = home / "s.yaml"
    s.write_text("- send: printenv\n- expect: bootcmd\n- sleep: 0.05\n- power: cycle\n- expect: autoboot\n- send: \"\"\n")
    _, o = milk(cfg, "script", str(s))
    assert len(o["steps"]) == 6 and FakePower.events[-2:] == ["off", "on"]
    t = home / "s.toml"
    t.write_text('[[step]]\nsend="printenv"\n[[step]]\nexpect="baudrate"\n')
    milk(cfg, "script", str(t))
    _, b = milk(cfg, "baud", "57600")
    assert b["baud"] == 57600


def test_busy_port_reports_pid(home, dev):
    import subprocess, sys
    p = subprocess.Popen([sys.executable, "-c", f"import time;f=open({dev.path!r});time.sleep(20)"])
    try:
        import time; time.sleep(0.5)
        from milker.serialio import Port
        from milker.errors import PortError
        with pytest.raises(PortError, match=f"pid {p.pid}"):
            Port(dev.path).open()
    finally:
        p.kill()


def test_real_daemon_autostart(home):
    """Spawns the actual milkd process via the CLI (auto-start), keeps state across calls, then stops it.
    Dry-run: the fake pty's slave fd is held by this test process, which the busy check would rightly flag."""
    cfg = str(home / "real.toml")
    (home / "real.toml").write_text('[profiles.p]\nport = "/dev/does-not-exist"\n')
    r = CliRunner()
    assert json.loads(r.invoke(cli, ["--json", "daemon", "status"]).output)["running"] is False
    out = r.invoke(cli, ["--config", cfg, "--json", "--dry-run", "send", "printenv"])   # auto-starts
    assert out.exit_code == 0, out.output
    out = r.invoke(cli, ["--config", cfg, "--json", "--dry-run", "read", "--since", "0"])
    assert "would send: 'printenv'" in json.loads(out.output)["data"]
    st = json.loads(r.invoke(cli, ["--json", "daemon", "status"]).output)
    assert st["running"] is True and st["sessions"][0]["name"] == "p:dry"
    out = r.invoke(cli, ["--config", cfg, "--json", "daemon", "stop"])
    assert json.loads(out.output)["was_running"] is True
    assert json.loads(r.invoke(cli, ["--json", "daemon", "status"]).output)["running"] is False


def test_loady_baud_switch(milkd, cfg, dev, home):
    f = home / "k.bin"
    f.write_bytes(b"Z" * 1500)
    _, o = milk(cfg, "uboot", "loady", str(f), "0x42000000", "--baud", "230400")
    assert o["verified"] and dev.bauds == [230400] and o["baud"] == 230400


def _real_cfg(home, dev):
    """Config for a real daemon subprocess. It refuses a port other processes hold, so drop the fake's own slave fd."""
    os.close(dev.slave)
    dev.slave = os.dup(dev.master)    # keep dev.close() happy
    p = home / "real.toml"
    p.write_text(f'[profiles.t]\nport = "{dev.path}"\nbaud = 115200\n')   # power backend "none": subprocess has no fake
    return str(p)


def _real_daemon(home):
    import subprocess, sys, time
    from milker.client import daemon_running
    p = subprocess.Popen([sys.executable, "-m", "milker.daemon"], env={**__import__("os").environ, "MILKER_HOME": str(home)})
    for _ in range(100):
        if daemon_running():
            return p
        time.sleep(0.1)
    p.kill()
    raise AssertionError("daemon did not start")


def test_stop_kills_real_daemon(home, dev):
    cfg = _real_cfg(home, dev)
    from milker.client import _alive
    p = _real_daemon(home)
    milk(cfg, "open")
    _, o = milk(cfg, "daemon", "stop")
    assert o["pids"] == [p.pid]
    p.wait(timeout=5)
    assert not _alive(p.pid)


def test_force_reclaims_port_from_orphaned_daemon(home, dev):
    cfg = _real_cfg(home, dev)
    """The live bug: socket and pidfile are gone, the daemon is alive and still holds the port."""
    from milker.client import _alive, daemon_running, port_holders
    p = _real_daemon(home)
    _, o = milk(cfg, "open")
    (home / "d.sock").unlink()
    (home / "d.pid").write_text("1")                        # stale pidfile pointing at someone else
    assert not daemon_running() and port_holders(o["port"]) == [p.pid]
    code, _ = milk(cfg, "daemon", "stop", ok=False)         # without --force: refuses, says why
    assert code != 0 and _alive(p.pid)
    _, o = milk(cfg, "daemon", "stop", "--force")
    assert o["pids"] == [p.pid]
    p.wait(timeout=5)
    assert not port_holders(dev.path)



def test_loady_chunked_resends_after_dropout(milkd, cfg, dev, home):
    dev.drop_after_blocks = 1          # the receiver leaves YMODEM inside the first chunk
    f = home / "k.bin"
    blob = os.urandom(5000)
    f.write_bytes(blob)
    _, o = milk(cfg, "uboot", "loady", str(f), "0x42000000", "--chunk", "2048")
    assert o["verified"] and o["chunk"] == 2048 and o["chunks_resent"] == 1
    assert dev._read(0x42000000, len(blob)) == blob


def test_uboot_dump_reads_flash_resends_and_resumes(milkd, cfg, dev, home):
    blob = bytes((i * 7 + 3) & 0xFF for i in range(0x800)) + b"#>\n=> " * 64
    dev.flash[0x1000:0x1000 + len(blob)] = blob
    dev.flash[0x2000:0x2800] = b"\0" * 0x800
    dev.md_flip_once = True
    out = home / "d.bin"
    _, o = milk(cfg, "uboot", "dump", str(out), "--offset", "0x0", "--size", "0x4000", "--chunk", "0x800")
    assert out.read_bytes() == bytes(dev.flash[:0x4000])
    assert o["resent"] == 1 and o["filled"] == 6 and o["ok"] == 2
    rows = (home / "d.bin.csv").read_text().split("\n")
    assert rows[0] == "0x0 %08x fill-ff" % (zlib.crc32(b"\xff" * 0x800))
    _, o = milk(cfg, "uboot", "dump", str(out), "--size", "0x4000", "--chunk", "0x800")
    assert o["skipped"] == 8 and o["ok"] == 0


def test_uboot_dump_like_sends_only_differing_chunks(milkd, cfg, dev, home):
    dev.flash[0:0x2000] = bytes((i * 5 + 1) & 0xFF for i in range(0x2000))
    ref = bytearray(dev.flash[:0x2000])
    ref[0x1000] ^= 0xFF                      # the reference differs in one chunk
    (home / "ref.bin").write_bytes(bytes(ref))
    out = home / "d.bin"
    _, o = milk(cfg, "uboot", "dump", str(out), "--size", "0x2000", "--chunk", "0x800", "--like", str(home / "ref.bin"))
    assert out.read_bytes() == bytes(dev.flash[:0x2000])
    assert o["ref"] == 3 and o["ok"] == 1
    assert sum(1 for l in dev.lines if l.startswith("md.b")) == 1

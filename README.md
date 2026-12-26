# milker

`milk` drives serial consoles and power sources for hardware reverse engineering
(IP cameras with HiSilicon/Ingenic U-Boot, OpenIPC flashing). A small background
daemon keeps the serial port open between CLI calls, so an AI assistant or a
person can `send`, `expect` and `read` across separate commands.

Agents: read [SKILL.md](SKILL.md).

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'           # add ,tuya or ,kasa for those power backends
mkdir -p ~/.config/milker && cp config.example.toml ~/.config/milker/config.toml
milk ports                         # find your adapter (VID/PID)
milk config show
```

State (socket, logs) lives in `~/.local/share/milker` (`MILKER_HOME` overrides). Nothing goes to /tmp.

## The ESP32 as a USB-UART trick

A Freenove ESP32-WROVER with **EN tied to GND** stays in reset, so its CH340
(VID 0x1a86, PID 0x7523) is just a USB-UART bridge wired to GPIO1 (TX0) and GPIO3 (RX0).

| Camera | ESP32 board |
|---|---|
| TX | GPIO3 (RX0) |
| RX | GPIO1 (TX0) |
| GND | GND |

Do not connect the camera's 3.3 V/5 V pin. Close any `screen` on the port first
(`milk` names the PID holding a busy port).

## Daemon and sessions

`milk daemon start|stop|status`. It also auto-starts on first use. One session
per profile; each has a 4 MB rolling buffer and a persistent log
(`~/.local/share/milker/logs/<profile>.log`). Every byte has an absolute
**cursor**: `send` returns one, `read --since N` and `expect --since N` use it.

```sh
milk send printenv            # -> cursor
milk expect 'bootcmd=\S+'     # searches from that send
milk read --since 1234 --wait 2
milk console                  # attach live, Ctrl-] to leave
milk log --seconds 10 --out boot.log
```

## Power

`milk power on|off|cycle|status`. Backends in `[profiles.X].power`:
`none`, `manual` (prompts "power cycle now" and waits for Enter), `tasmota`
(also OpenBeken: `http://<ip>/cm?cmnd=Power%20On`), `tuya` (tinytuya, local key),
`kasa` (python-kasa), `shell` (your own on/off/status commands).

**Arlec PC191HA** (BK7231T / WB2S): stock firmware is Tuya, so use the `tuya`
backend with the device id and local key (tinytuya wizard), or flash OpenBeken
and use `tasmota`. The default profile uses `none` until you set the IP.

## U-Boot

```sh
milk uboot break                                   # cycle power, spam ^C until prompt
milk uboot env --json
milk uboot loady kernel.uImage 0x42000000 --baud 921600   # YMODEM to RAM, crc32 verified
milk uboot bootram kernel.uImage 0x42000000 --bootargs 'console=ttyAMA0,115200'
milk --dry-run uboot loady kernel.uImage 0x42000000
```

## Flash safety

Flash writes (`sf erase|write|update`, `nand write|erase`, `mw`/`cp` into a
profile's `flash_windows`) are refused unless the profile has
`allow_flash_write = true` **and** the command passes `--i-understand`. Ranges
overlapping `protected_ranges` (bootloader/env) are always refused. The image
must be loaded and CRC-verified in the same session first; `milk uboot flash`
does loady, crc32, then erase and write, and refuses before any transfer if the
range is not allowed. `--dry-run` prints what would be sent.
`milk console` and `send --raw` bypass the guard (they are raw passthrough).

## Exit codes

0 ok, 1 error, 2 config, 3 timeout, 4 port, 5 safety refusal, 6 verify failed, 7 power.
With `--json`, errors print `{"ok": false, "error": ..., "code": N}`.

## Tests

`pytest` uses a pty-backed fake U-Boot and a fake power backend. No hardware needed.

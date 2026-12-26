# milker

`milk` is a command line tool for serial consoles and power control, built for reverse engineering IP cameras (HiSilicon and Ingenic U-Boot, OpenIPC flashing). A background daemon keeps the serial port open between commands, so a person or an AI agent can `send` in one command and `expect` or `read` in the next.

Agents should read [SKILL.md](SKILL.md).

## Install

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'     # add ,tuya or ,kasa for those power backends
mkdir -p ~/.config/milker && cp config.example.toml ~/.config/milker/config.toml
milk ports                  # find your adapter by VID/PID
milk config show
```

The daemon socket and logs live in `~/.local/share/milker`. Set `MILKER_HOME` to move them. milker never writes to /tmp.

## Using an ESP32 as a USB-UART adapter

Tie the EN pin of a Freenove ESP32-WROVER to GND. The chip stays in reset and its CH340 (VID 0x1a86, PID 0x7523) acts as a plain USB-UART bridge. The camera wires go straight through, so each camera pin meets the board pin with the same job:

| Camera | ESP32 board |
|---|---|
| TX | GPIO1 (TX pin) |
| RX | GPIO3 (RX pin) |
| GND | GND |

Leave the camera's 3.3 V and 5 V pins unconnected. Close any `screen` session on the port first; if something else holds it, `milk` names the PID.

## Quick start

```sh
milk send printenv                  # prints a cursor
milk expect 'bootcmd=\S+'           # searches from that send
milk read --since 1234 --wait 2     # everything after cursor 1234
milk console                        # live attach, Ctrl-] to leave
milk log --seconds 10 --out boot.log
```

The daemon starts on first use. Manage it with `milk daemon start|stop|status`. Each profile gets one session with a 4 MB rolling buffer and a log at `~/.local/share/milker/logs/<profile>.log`. Every byte has an absolute cursor: `send` returns one, and `read --since` and `expect --since` take one.

## Commands

| Command | What it does |
|---|---|
| `milk ports` | List serial ports with VID/PID |
| `milk config show` | Show the resolved profile |
| `milk send TEXT` | Send a line, return a cursor |
| `milk expect REGEX` | Wait for a regex (`--timeout`, default 10 s; exit 3 on timeout) |
| `milk read` | Read output after a cursor |
| `milk log` | Capture the console for N seconds to a file |
| `milk baud N` | Change baud mid-session |
| `milk console` | Interactive attach (needs a terminal) |
| `milk open` / `milk close` | Open or release the profile's port |
| `milk power on\|off\|cycle\|status` | Control power |
| `milk uboot break` | Cycle power, send the interrupt key until the U-Boot prompt |
| `milk uboot env` / `run CMD` | Run `printenv` / one U-Boot command |
| `milk uboot loady FILE ADDR` | YMODEM upload to RAM, crc32 verified |
| `milk uboot bootram FILE ADDR` | Upload to RAM and `bootm`, no flash write |
| `milk uboot flash FILE --ram ADDR --offset OFF` | Upload, verify, erase and write flash |
| `milk script FILE` | Run a YAML or TOML list of steps |

Global options: `--profile`, `--config`, `--json`, `--dry-run`. Every command also accepts them after its own name.

U-Boot examples:

```sh
milk uboot break
milk uboot loady kernel.uImage 0x42000000 --baud 921600
milk uboot bootram kernel.uImage 0x42000000 --bootargs 'console=ttyAMA0,115200'
milk --dry-run uboot loady kernel.uImage 0x42000000
```

## Power backends

Set one under `[profiles.NAME].power`:

- `none`: does nothing. Power cycle the board yourself.
- `manual`: asks you to switch power, then waits for Enter.
- `tasmota`: HTTP commands, also works with OpenBeken (`http://<ip>/cm?cmnd=Power%20On`).
- `tuya`: local control through tinytuya, needs the device id and local key.
- `kasa`: TP-Link plugs through python-kasa.
- `shell`: your own `on`, `off` and `status` commands.

The Arlec PC191HA (BK7231T/WB2S) ships with Tuya firmware. Use the `tuya` backend with its device id and local key (get both from the tinytuya wizard), or flash OpenBeken and use `tasmota`.

## Flash safety

The guard refuses a flash write unless the profile sets `allow_flash_write = true` and the command carries `--i-understand`. Flash writes are `sf erase|write|update`, `nand write|erase`, and `mw` or `cp` into a profile's `flash_windows`. Ranges that overlap `protected_ranges` (bootloader and env) are always refused.

`milk uboot flash` loads the image to RAM, checks its crc32 against the local file, then erases and writes. It checks the target range before it sends any bytes. `--dry-run` prints the commands without sending them.

`milk console` and `send --raw` bypass the guard.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | ok |
| 1 | error |
| 2 | config |
| 3 | timeout |
| 4 | port missing or busy |
| 5 | safety refusal |
| 6 | verify failed |
| 7 | power |

With `--json`, errors print `{"ok": false, "error": "...", "code": N}`.

## Tests

`pytest` runs against a pty-backed fake U-Boot and a fake power backend. No hardware needed.

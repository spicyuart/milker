---
name: milker
description: Drive serial consoles and power for hardware reverse engineering with the `milk` CLI (U-Boot break, loady, bootram, flashing, power cycling). Use for IP cameras (HiSilicon/Ingenic), OpenIPC, any UART target. No MCP server needed.
---

# milk: serial and power through the CLI

Always pass `--json`. Parse the single JSON object on the last stdout line: `{"ok": true, ...}` on success, `{"ok": false, "error": "...", "code": N}` on failure. This includes `milk daemon ...`, which prints plain text without `--json`.

Exit codes: 0 ok, 1 error, 2 config, 3 timeout, 4 port missing or busy, 5 safety refusal, 6 CRC or verify failed, 7 power.

## Setup

```sh
cd <milker repo> && . .venv/bin/activate
milk ports --json          # find the adapter; a Freenove ESP32 with EN tied to GND shows as 1a86:7523
milk config show --json    # the profile in use
```

Pick a profile with `--profile NAME` or `MILKER_PROFILE`, and a config file with `--config` or `MILKER_CONFIG`. The default config is `~/.config/milker/config.toml`; `config.example.toml` documents it. Profile keys: `port`, `baud`, `power = {backend=...}`, `interrupt_key`, `prompt_regex`, `allow_flash_write`, `flash_windows`, `protected_ranges`.

Power backends: none, manual, tasmota (also OpenBeken), tuya, kasa, shell. Do not set `allow_flash_write` in the config unless the user asked for flashing.

If the port is missing, the command exits 4 with `port not found: <path>`. Run `milk ports --json`, then ask the user to replug the adapter or fix `port` in the profile. If another process holds the port, the error names its PID. Do not kill it without asking.

## Daemon and cursors

The daemon (`milk daemon start|stop|status`, started automatically) owns the port, so session state survives between calls. Each profile has one session. A cursor is an absolute byte offset in the session's stream.

```sh
milk read --json                            # no --since: returns only the current cursor
milk send "printenv" --json                 # {"ok": true, "cursor": N}, N = stream position before the send
milk expect 'bootcmd=\S+' --since N --json  # {"match", "before", "cursor"}
milk read --since N --wait 2 --json         # {"data", "cursor", "truncated"}; pass the new cursor next time
```

`expect` waits up to `--timeout` seconds (default 10) and exits 3 if the pattern never shows. Without `--since` it searches from the last send. `truncated: true` means the 4 MB buffer rolled past your cursor; the full log is `~/.local/share/milker/logs/<profile>.log`.

`milk log --seconds 10 --json` captures a boot log. `milk baud N` changes baud mid-session. `milk close` releases the port. `milk console` needs a human at a terminal.

With `--dry-run`, `send` transmits nothing. It returns `{"cursor": N, "dry_run": true}`, where N is only the current end of the buffer, so do not pass it to a real `expect`.

## Power

`milk power on|off|cycle|status --json`

```json
{"ok": true, "backend": "tasmota", "state": "cycle"}
```

For `on`, `off` and `cycle`, `state` echoes the action. For `status` it is the backend's reading (`unknown` on `none` and `manual`). With backend `none` nothing happens, so ask the user to power cycle. With `manual` the terminal prompts for Enter, so ask the user to press it.

## U-Boot flow

```sh
milk uboot break --json                          # cycle power, send the interrupt key until the prompt (--no-power if the user reboots)
milk uboot env --json                            # {"env": {...}, "output", "cursor"}
milk uboot run "md.b 0x42000000 16" --json       # one command, output up to the prompt
milk uboot loady kernel.bin 0x42000000 --baud 921600 --json    # YMODEM to RAM, crc32 checked against the local file
milk uboot bootram kernel.bin 0x42000000 --bootargs 'console=ttyAMA0,115200' --json   # RAM boot, no flash write
milk read --since <cursor from bootram> --wait 10 --json       # watch the kernel boot
```

Run `--dry-run` first when unsure. It sends nothing.

`uboot break` returns the prompt time and the number of interrupt keys sent:

```json
{"ok": true, "prompt": true, "keys_sent": 4, "seconds": 0.52, "cursor": 126}
```

It exits 3 if no prompt appears within `--timeout` (default 60 s).

`loady`, `bootram` and `flash` send in `--chunk` pieces (default `0x40000`; `0` sends one transfer). Each chunk is crc32-checked on the device and resent up to 4 times, and `chunks_resent` in the result counts the resends. Some U-Boot builds leave YMODEM mid-transfer; milk sees console text instead of ACKs, cancels, gets the prompt back and resends that chunk. The YMODEM bytes are traced in the session log as `[tx N seq S]` and `<hex>`.

If `power cycle` does not reset the board (no boot banner after it), raise `off_delay` in the profile's `power` table. Some cameras need 15 s.

## Flashing

```sh
milk uboot flash FILE --ram 0x42000000 --offset 0x50000 --i-understand --json
```

It loads FILE to `--ram`, verifies crc32, then runs `sf probe 0`, `sf erase` and `sf write`. The erase length rounds up to a multiple of 64 KiB (0x10000), so the erase can reach past the end of the file. Check `protected_ranges` against the rounded length. Example output:

```json
{"ok": true, "addr": "0x42000000", "size": 70000, "crc32_local": "c5614828", "baud": 115200,
 "crc32_remote": "c5614828", "verified": true, "flash_output": ["...", "...", "..."], "flashed": true}
```

`flash_output` holds the output of the three commands. With `--dry-run` the result lists `would_run` instead and `flashed` is absent.

## Safety rules (enforced by the tool)

- A flash write is refused with exit 5 unless the profile has `allow_flash_write=true` and the command has `--i-understand`. Flash writes are `sf erase/write/update`, `nand write/erase`, and `mw` or `cp` into `flash_windows`.
- Ranges overlapping `protected_ranges` (bootloader, env) are always refused.
- The image must be crc32-verified in RAM in the same session before the erase. `milk uboot flash` does this and checks the target range before it sends any bytes.
- Do not use `send --raw` or `console` to get around the guard. Never flash without an explicit instruction from the user naming the file and offset.
- Prefer `bootram` to flashing.

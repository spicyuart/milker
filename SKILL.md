---
name: milker
description: Drive serial consoles and power for hardware reverse engineering with the `milk` CLI (U-Boot break, loady, bootram, flashing, power cycling). Use for IP cameras (HiSilicon/Ingenic), OpenIPC, any UART target. No MCP server needed.
---

# milk: serial + power through the CLI

Use `milk ... --json` always. Parse the one JSON object on the last stdout line.
`{"ok": true, ...}` on success; `{"ok": false, "error", "code"}` on failure.

Exit codes: 0 ok, 1 error, 2 config, 3 timeout, 4 port missing/busy, 5 safety refusal, 6 CRC/verify failed, 7 power.

## Setup (once)
```sh
cd <milker repo> && . .venv/bin/activate
milk ports --json                    # find the adapter; Freenove ESP32 (EN to GND) = 1a86:7523
milk config show --json              # profile in use (--profile NAME / MILKER_PROFILE, --config / MILKER_CONFIG)
```
Config: `~/.config/milker/config.toml` (see `config.example.toml`). Profile keys: `port`, `baud`,
`power = {backend=...}`, `interrupt_key`, `prompt_regex`, `allow_flash_write`, `flash_windows`, `protected_ranges`.
Power backends: none, manual, tasmota (OpenBeken), tuya, kasa, shell. Never edit the config to turn on
`allow_flash_write` unless the user asked for flashing.

## Daemon and cursors
The daemon (`milk daemon start|stop|status`, auto-starts) owns the port, so state survives between calls.
One session per profile. A **cursor** is an absolute byte offset in the session's stream.

```sh
milk read --json                           # no --since: just returns the current cursor
milk send "printenv" --json                # -> {"cursor": N}  (N = stream position before the send)
milk expect 'bootcmd=\S+' --since N --json # -> match, before, cursor; exit 3 on timeout
milk read --since N --wait 2 --json        # -> data, cursor (pass the new cursor next time)
```
`expect` without `--since` searches from the last send. `truncated: true` means the 4 MB buffer rolled past your cursor
(the full log is at `~/.local/share/milker/logs/<profile>.log`).
`milk log --seconds 10 --json` captures a boot log. `milk baud N` changes baud mid-session.
`milk console` is for humans (a tty). If the port is busy, the error names the PID; do not kill it without asking.
`milk close` releases the port.

## Power
`milk power on|off|cycle|status --json`. Backend `none`: nothing happens, ask the user to power cycle.
Backend `manual`: prompts on the terminal; ask the user to press Enter.

## U-Boot flow
```sh
milk uboot break --json                         # power cycle + spam interrupt key until the prompt (--no-power if user reboots)
milk uboot env --json                           # env dict
milk uboot run "md.b 0x42000000 16" --json      # any one command, output up to prompt
milk uboot loady kernel.bin 0x42000000 --baud 921600 --json   # YMODEM to RAM; verifies crc32 on device vs local
milk uboot bootram kernel.bin 0x42000000 --bootargs 'console=ttyAMA0,115200' --json   # RAM boot, no flash write
milk read --since <cursor from bootram> --wait 10 --json       # watch the kernel boot
```
Always preview with `--dry-run` first when unsure; it sends nothing.

## Safety rules (enforced by the tool)
- Flash writes (`sf erase/write/update`, `nand write/erase`, `mw`/`cp` into flash windows) are refused unless the profile
  has `allow_flash_write=true` AND the command has `--i-understand` (code 5).
- Ranges overlapping `protected_ranges` (bootloader/env) are always refused.
- The image must be CRC-verified in RAM in the same session before erase. Use `milk uboot flash FILE --ram ADDR --offset OFF --i-understand`.
- Do not use `send --raw` or `console` to get around the guard. Never flash without explicit user instruction naming the file and offset.
- Prefer RAM boot (`bootram`) over flashing.

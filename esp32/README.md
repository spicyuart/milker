# ESP32 UART bridge

`main.py` for MicroPython on an ESP32 dev board. It passes raw bytes both ways between the USB port and UART2.

| Target | ESP32 |
|---|---|
| console TX | GPIO32 (UART2 RX, no pull) |
| console RX | GPIO33 (UART2 TX) |
| GND | GND |

EN stays free. Do not tie it to GND.

In the milk profile for this port, set `dtr = false` and `rts = false` so opening the port does not reset the board.

| Command | Does |
|---|---|
| `milk esp32 install` | copy `main.py` to the board, start the bridge |
| `milk esp32 repl` | reset into the REPL (bridge stops) |
| `milk esp32 exec "code"` | run one line in the REPL |
| `milk esp32 bridge` | reset, start the bridge |

These need `pip install 'milker[esp32]'` (mpremote).

By hand: hold BOOT while the board resets to stay in the REPL.

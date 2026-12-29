# UART bridge: USB (MicroPython stdin/stdout, raw) <-> camera console (UART2: RX=GPIO32, TX=GPIO33).
# Back to the REPL: `milk esp32 repl` (EN reset, then Ctrl-C in the first 1.5 s),
# or hold BOOT (GPIO0) while the board resets.
import sys, time, select, micropython
from machine import Pin, UART

RX, TX, BAUD = 32, 33, 115200

# The camera RX pin must not hold DBG_TXD at power-on: plain input, no pull, before anything else.
Pin(RX, Pin.IN, pull=None)
# TX idles high once the UART owns it; until then it floats, so the camera sees no junk.

if Pin(0, Pin.IN, Pin.PULL_UP).value() == 0:
    raise SystemExit  # BOOT held: stay in the REPL

time.sleep_ms(1500)  # Ctrl-C window for `milk esp32 repl`

cam = UART(2, BAUD, tx=TX, rx=RX, rxbuf=4096, txbuf=1024, timeout=0)
# uart_set_pin turns on the RX pull-up; turn it off again. The pin stays routed to UART2.
Pin(RX, Pin.IN, pull=None)

micropython.kbd_intr(-1)  # Ctrl-C from the host now goes to the camera, not to Python
inp = sys.stdin.buffer
out = sys.stdout.buffer
p = select.poll()
p.register(inp, select.POLLIN)
buf = bytearray(1)

while True:
    while p.poll(0):
        inp.readinto(buf)
        cam.write(buf)
    n = cam.any()
    if n:
        out.write(cam.read(n))
    elif not p.poll(1):
        pass

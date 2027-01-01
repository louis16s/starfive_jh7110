#!/usr/bin/python3
"""Use the real login prompt and PAM. Never put the one-use password in argv or logs."""
import ctypes as c
import os
from pathlib import Path
import time

os.environ.update(DISPLAY=":0", XAUTHORITY="/run/lightdm/root/:0")
x11 = c.CDLL("libX11.so.6")
xtst = c.CDLL("libXtst.so.6")
x11.XOpenDisplay.restype = c.c_void_p
x11.XOpenDisplay.argtypes = [c.c_char_p]
x11.XKeysymToKeycode.restype = c.c_ubyte
x11.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
x11.XSync.argtypes = [c.c_void_p, c.c_int]
xtst.XTestFakeKeyEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
log = Path("/var/log/lightdm/lightdm.log")
deadline = time.monotonic() + 260
display = None
while time.monotonic() < deadline:
    # Open the connection before the setup wizard changes the hostname.
    if not display and Path("/tmp/.X11-unix/X0").exists():
        display = x11.XOpenDisplay(None)
    if display and Path("/run/ci/result/gui").exists() and log.is_file():
        history = log.read_text(errors="replace")
        if "Prompt greeter with 1 message" in history:
            break
    time.sleep(0.2)
else:
    raise SystemExit("LightDM did not prompt after graphical setup")
time.sleep(1)
for key in [ord(v) for v in Path("/run/ci/login").read_text().strip()] + [0xff0d]:
    code = x11.XKeysymToKeycode(display, key)
    assert code
    for pressed in (1, 0):
        assert xtst.XTestFakeKeyEvent(display, code, pressed, 0)
    x11.XSync(display, 0)

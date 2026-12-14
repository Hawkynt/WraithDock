"""Types on the wizard's passphrase fields with physical key codes, through XTest, on the X
display in DISPLAY, and writes what the stick's LUKS step would be fed to the file in argv[1].

argv[2] holds the key presses: one per line, an X key code, `+` before it for Shift held."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time
from pathlib import Path

from wraithdock.stick import build, cli, secrets, wizard

SHIFT = 50


def main() -> None:
    out, presses = Path(sys.argv[1]), Path(sys.argv[2]).read_text().split()
    x11, xtst = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XFlush.argtypes = [ctypes.c_void_p]
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    display = x11.XOpenDisplay(None)

    w = wizard.Wizard(wizard.DemoHost(), wizard.DEMO)
    w.a.show_all()
    w.a.set_current_page(wizard.PAGES.index("security"))
    gtk = w.Gtk

    def settle(seconds: float = 0.2) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while gtk.events_pending():
                gtk.main_iteration()
            time.sleep(0.01)

    def key(code: int, down: bool) -> None:
        xtst.XTestFakeKeyEvent(display, code, int(down), 0)
        x11.XFlush(display)
        settle(0.02)

    settle(1.0)
    for field in (w.passphrase, w.passphrase2):
        w.a.present()
        field.grab_focus()
        settle()
        for press in presses:
            shifted, code = press.startswith("+"), int(press.lstrip("+"))
            if shifted:
                key(SHIFT, True)
            key(code, True)
            key(code, False)
            if shifted:
                key(SHIFT, False)
        settle()

    config = w.read()
    read, write = os.pipe()
    os.write(write, secrets.stream(w.created(config)))
    os.close(write)
    args = argparse.Namespace(
        secrets_fd=read, generate_passphrase=False, passphrase_fd=None, dry_run=True,
        password_fd=[], wifi_fd=[],
    )  # fmt: skip
    held = cli.gather(config, args)
    out.write_bytes(build.feeds(config, held)["passphrase"]())
    same = w.passphrase.get_text() == w.passphrase2.get_text()
    print("both fields agree" if same else "the fields differ", file=sys.stderr)


if __name__ == "__main__":
    main()

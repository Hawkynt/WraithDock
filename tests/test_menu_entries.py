"""The packaged menu entries: names that say what each program is, found by what people type."""

from __future__ import annotations

import configparser
from pathlib import Path

ARCH = Path(__file__).resolve().parent.parent / "packaging/arch"


def entry(name: str) -> configparser.SectionProxy:
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str  # type: ignore[assignment,method-assign]
    ini.read(ARCH / name, encoding="utf-8")
    return ini["Desktop Entry"]


def test_the_manager_is_called_what_it_is_and_found_as_wd() -> None:
    e = entry("wraithdock-ui.desktop")
    assert e["Name"] == "WraithDock Manager"
    assert e["GenericName"] == "Remote Development Nodes"
    assert {"wd", "manager", "ssh", "node"} <= set(e["Keywords"].rstrip(";").split(";"))
    assert "Development" in e["Categories"].split(";")


def test_the_stick_creator_is_called_what_it_is() -> None:
    e = entry("wraithdock-stick.desktop")
    assert e["Name"] == "WraithDock Stick Creator"
    assert {"wd", "usb"} <= set(e["Keywords"].rstrip(";").split(";"))

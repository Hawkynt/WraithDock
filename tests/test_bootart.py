"""The boot screens: rEFInd's menu and Plymouth's passphrase prompt (IMG-03, IMG-33, IMG-44)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from wraithdock.stick import bootart, build


def decode(data: bytes) -> tuple[int, int, bytes]:
    """Width, height and RGBA rows of a PNG as `bootart.png` writes it, checked chunk by chunk."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        (size,) = struct.unpack(">I", data[pos : pos + 4])
        kind, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + size]
        (crc,) = struct.unpack(">I", data[pos + 8 + size : pos + 12 + size])
        assert crc == zlib.crc32(kind + body)
        chunks[kind] = body
        pos += 12 + size
    width, height, depth, kind, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert (depth, kind) == (8, 6) and b"IEND" in chunks
    raw = zlib.decompress(chunks[b"IDAT"])
    rows = [raw[y * (width * 4 + 1) : (y + 1) * (width * 4 + 1)] for y in range(height)]
    assert all(r[0] == 0 for r in rows)
    return width, height, b"".join(r[1:] for r in rows)


def pixel(img: tuple[int, int, bytes], x: int, y: int) -> tuple[int, ...]:
    i = (y * img[0] + x) * 4
    return tuple(img[2][i : i + 4])


def test_the_honeycomb_is_opaque_calm_in_the_middle_and_the_same_for_the_same_stick() -> None:
    a = bootart.honeycomb(192, 108, "wd-forge")
    img = decode(a)
    assert img[:2] == (192, 108)
    assert all(img[2][i + 3] == 255 for i in range(0, len(img[2]), 4))
    assert a == bootart.honeycomb(192, 108, "wd-forge")
    assert a != bootart.honeycomb(192, 108, "wd-other")  # each stick its own lit cells

    def light(x0: int, x1: int, y0: int, y1: int) -> float:
        return sum(sum(pixel(img, x, y)[:3]) for x in range(x0, x1) for y in range(y0, y1))

    centre, corner = light(76, 116, 34, 74), light(0, 40, 0, 40) + light(152, 192, 68, 108)
    assert corner / 2 > centre  # the entries sit on the quiet middle


def test_icons_are_hexagons_with_a_transparent_outside_and_a_lit_rim() -> None:
    img = decode(bootart.emblem(64))
    assert pixel(img, 0, 0)[3] == 0  # outside the hexagon: see-through to the banner
    assert pixel(img, 32, 32)[3] > 150  # inside: the dark plate
    rim = max(pixel(img, 32, y)[2] for y in range(0, 8))  # where the outline crosses the top
    assert rim > 200
    amber = decode(bootart.previous(64))
    assert max(pixel(amber, 32, y)[0] for y in range(8)) > 200  # the previous kernel is amber
    for name in ("func_shutdown", "func_reset", "func_firmware"):
        assert decode(bootart.tool(32, name))[:2] == (32, 32)


def test_refind_shows_only_its_entries_and_writes_nothing_to_nvram() -> None:
    entries = build.boot_entries("wd-forge", "linux-lts")
    conf = bootart.refind_conf(entries, "root=/dev/mapper/wd-forge rw quiet splash")
    lines = conf.splitlines()
    assert {"use_nvram false", "scanfor manual", "resolution max", "default_selection 1"} <= set(
        lines
    )  # IMG-03: no host NVRAM; the native resolution, so rEFInd's own HiDPI doubling applies
    assert 'menuentry "wd-forge" {' in lines
    tools = next(x for x in lines if x.startswith("showtools ")).split()[1].split(",")
    assert tools[:3] == ["shutdown", "reboot", "firmware"] and len(tools) >= 12
    assert not {"about", "hidden_tags", "shell"} & set(tools)
    assert 'menuentry "wd-forge (previous kernel)" {' in lines
    assert "    loader /vmlinuz-linux-lts" in lines
    assert "    initrd /initramfs-linux-lts-previous.img" in lines
    assert '    options "root=/dev/mapper/wd-forge rw quiet splash"' in lines
    assert '    options "root=/dev/mapper/wd-forge rw quiet splash noresume"' in lines
    for line in lines:  # every picture it names is one the theme ships
        key, _, value = line.strip().partition(" ")
        if key in {"banner", "selection_big", "selection_small"}:
            assert value.split("/")[-1] in bootart.esp_art("x", (16, 9))
        if key == "icon":
            assert value.split("/")[-1] in bootart.esp_art("x", (16, 9))


def test_the_plymouth_theme_names_its_script_and_every_picture_it_loads() -> None:
    files = bootart.plymouth_files()
    theme = files[f"{bootart.THEME}.plymouth"]().decode()
    assert "ModuleName=script" in theme
    assert f"ScriptFile=/{bootart.PLYMOUTH_DIR}/{bootart.THEME}.script" in theme
    script = files[f"{bootart.THEME}.script"]().decode()
    import re

    for name in re.findall(r'Image\("([^"]+)"\)', script):
        assert name in files, name
    assert "SetDisplayPasswordFunction" in script and "Window.GetHeight()" in script
    assert f"Theme={bootart.THEME}" in bootart.PLYMOUTHD_CONF


@pytest.mark.slow  # the 4K banner and the large icons: seconds of drawing in Python
def test_install_puts_refind_on_the_removable_path_and_the_theme_in_place(tmp_path: Path) -> None:
    efi = tmp_path / "usr/share/refind/refind_x64.efi"
    efi.parent.mkdir(parents=True)
    efi.write_bytes(b"MZ-refind")
    entries = build.boot_entries("wd-forge", "linux")
    bootart.install(tmp_path, "wd-forge", entries, "rw splash")
    esp = tmp_path / "boot" / bootart.ESP_DIR
    assert (esp / "BOOTX64.EFI").read_bytes() == b"MZ-refind"
    assert 'menuentry "wd-forge" {' in (esp / "refind.conf").read_text()
    assert decode((esp / bootart.THEME / "banner.png").read_bytes())[:2] == (3840, 2160)
    assert (tmp_path / bootart.PLYMOUTH_DIR / "wraithdock.script").exists()
    assert "Theme=wraithdock" in (tmp_path / "etc/plymouth/plymouthd.conf").read_text()

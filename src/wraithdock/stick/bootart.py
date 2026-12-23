"""The boot screens (PRD-02 IMG-03, IMG-33, IMG-44): rEFInd's menu and Plymouth's passphrase prompt.

Both draw in the screen's own resolution: rEFInd doubles its icons and text above 1920 pixels by
itself, and the Plymouth theme scales its pieces to the window it gets. The artwork is a honeycomb
in a dark, cyan-lit look, drawn here as PNG at build time - plain Python, so the builder needs
nothing it does not already have, and the same stick always gets the same pictures.
"""

from __future__ import annotations

import hashlib
import math
import re
import shutil
import struct
import subprocess
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

Color = tuple[int, int, int]
Point = tuple[float, float]

CYAN: Color = (25, 227, 255)
VIOLET: Color = (138, 92, 255)
AMBER: Color = (255, 178, 36)
TOP: Color = (2, 6, 13)
BOTTOM: Color = (7, 20, 38)
SQRT3 = math.sqrt(3.0)

THEME = "wraithdock"
ESP_DIR = "EFI/BOOT"  # rEFInd on the removable path, as systemd-boot was (IMG-03)
ART_DIR = f"{ESP_DIR}/{THEME}"
PLYMOUTH_DIR = f"usr/share/plymouth/themes/{THEME}"


# -- PNG and a small straight-alpha canvas ------------------------------------------------------


def png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """An 8-bit RGBA PNG (ISO/IEC 15948): signature, IHDR, one zlib IDAT, IEND."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    stride = width * 4
    raw = b"".join(b"\x00" + bytes(rgba[y * stride : (y + 1) * stride]) for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


class Canvas:
    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.px = bytearray(width * height * 4)

    def row(self, y: int, color: Color, alpha: int = 255) -> None:
        self.px[y * self.width * 4 : (y + 1) * self.width * 4] = bytes((*color, alpha)) * self.width

    def blend(self, x: int, y: int, color: Color, a: float) -> None:
        if a <= 0.002 or not (0 <= x < self.width and 0 <= y < self.height):
            return
        a = min(a, 1.0)
        i = (y * self.width + x) * 4
        da = self.px[i + 3] / 255.0
        out = a + da * (1.0 - a)
        keep = da * (1.0 - a)
        for k in range(3):
            self.px[i + k] = round((color[k] * a + self.px[i + k] * keep) / out)
        self.px[i + 3] = round(out * 255)

    def span(self, y: int, x0: int, x1: int, color: Color, a: float) -> None:
        """A horizontal run over an opaque row of one colour: one blend, copied."""
        x0, x1 = max(x0, 0), min(x1, self.width)
        if x1 <= x0 or not 0 <= y < self.height:
            return
        i = (y * self.width + x0) * 4
        under = self.px[i : i + 3]
        mixed = bytes(round(color[k] * a + under[k] * (1 - a)) for k in range(3)) + b"\xff"
        self.px[i : (y * self.width + x1) * 4] = mixed * (x1 - x0)

    def shape(
        self,
        sdf: Callable[[float, float], float],
        box: tuple[float, float, float, float],
        color: Color,
        fill: float = 0.0,
        stroke: float = 0.0,
        width: float = 0.0,
        glow: float = 0.0,
        reach: float = 0.0,
    ) -> None:
        """Fill (inside), a stroke `width` wide on the outline, and a glow around it, by the
        signed distance `sdf` (negative inside), within `box` (x0, y0, x1, y1)."""
        x0, y0 = max(int(box[0]), 0), max(int(box[1]), 0)
        x1, y1 = min(math.ceil(box[2]), self.width), min(math.ceil(box[3]), self.height)
        for y in range(y0, y1):
            for x in range(x0, x1):
                d = sdf(x + 0.5, y + 0.5)
                a = 0.0
                if fill:
                    a += fill * min(max(0.5 - d, 0.0), 1.0)
                if stroke:
                    a += stroke * min(max(width / 2 + 0.5 - abs(d), 0.0), 1.0)
                if glow and reach:
                    a += glow * math.exp(-((abs(d) / reach) ** 2))
                self.blend(x, y, color, a)

    def stroke(
        self, a: Point, b: Point, width: float, color: Color, alpha: float, glow: float = 0.0
    ) -> None:
        """An antialiased segment, visiting only the band around it."""
        reach = width / 2 + 1 + (glow * 2.5 if glow else 0)
        x0, x1 = min(a[0], b[0]) - reach, max(a[0], b[0]) + reach
        y0, y1 = min(a[1], b[1]) - reach, max(a[1], b[1]) + reach
        steep = abs(b[1] - a[1]) > abs(b[0] - a[0])
        lo, hi = (int(y0), math.ceil(y1)) if steep else (int(x0), math.ceil(x1))
        for major in range(max(lo, 0), min(hi, self.height if steep else self.width)):
            m = major + 0.5
            if steep:
                t = (m - a[1]) / (b[1] - a[1])
                centre = a[0] + (b[0] - a[0]) * min(max(t, 0.0), 1.0)
            else:
                t = (m - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0.0
                centre = a[1] + (b[1] - a[1]) * min(max(t, 0.0), 1.0)
            for minor in range(int(centre - reach), math.ceil(centre + reach)):
                x, y = (minor, major) if steep else (major, minor)
                d = segment(x + 0.5, y + 0.5, a, b)
                cover = min(max(width / 2 + 0.5 - d, 0.0), 1.0)
                halo = 0.35 * math.exp(-((d / glow) ** 2)) if glow else 0.0
                self.blend(x, y, color, alpha * (cover + halo))

    def png(self) -> bytes:
        return png(self.width, self.height, self.px)


# -- distances ------------------------------------------------------------------------------------


def segment(x: float, y: float, a: Point, b: Point) -> float:
    ex, ey = b[0] - a[0], b[1] - a[1]
    wx, wy = x - a[0], y - a[1]
    t = min(max((wx * ex + wy * ey) / (ex * ex + ey * ey or 1.0), 0.0), 1.0)
    return math.hypot(wx - ex * t, wy - ey * t)


def polygon(points: list[Point]) -> Callable[[float, float], float]:
    """Signed distance to a simple polygon: the nearest edge, negative inside (even-odd)."""

    def sdf(x: float, y: float) -> float:
        d, inside = math.inf, False
        for i, a in enumerate(points):
            b = points[i - 1]
            d = min(d, segment(x, y, a, b))
            if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
                inside = not inside
        return -d if inside else d

    return sdf


def hexagon(cx: float, cy: float, r: float, pointy: bool = True) -> list[Point]:
    start = 30.0 if pointy else 0.0
    return [
        (
            cx + r * math.cos(math.radians(start + 60 * k)),
            cy + r * math.sin(math.radians(start + 60 * k)),
        )
        for k in range(6)
    ]


def polyline(points: list[Point]) -> Callable[[float, float], float]:
    return lambda x, y: min(segment(x, y, points[i], points[i + 1]) for i in range(len(points) - 1))


def arc(
    cx: float, cy: float, r: float, gap_at: float, gap: float
) -> Callable[[float, float], float]:
    """Distance to a circle of radius r with a gap of `gap` degrees centred on `gap_at` degrees
    (screen angles: 0 is right, 90 is down)."""
    ends = [
        (cx + r * math.cos(math.radians(gap_at + s * gap / 2)),
         cy + r * math.sin(math.radians(gap_at + s * gap / 2)))
        for s in (-1, 1)
    ]  # fmt: skip

    def sdf(x: float, y: float) -> float:
        off = (math.degrees(math.atan2(y - cy, x - cx)) - gap_at + 540) % 360 - 180
        if abs(off) < gap / 2:
            return min(math.hypot(x - e[0], y - e[1]) for e in ends)
        return abs(math.hypot(x - cx, y - cy) - r)

    return sdf


def union(*parts: Callable[[float, float], float]) -> Callable[[float, float], float]:
    return lambda x, y: min(p(x, y) for p in parts)


def unit(seed: str, *key: int) -> float:
    """A fixed value in [0, 1) for one cell of one stick: the same stick, the same honeycomb."""
    digest = hashlib.blake2b(f"{seed}:{':'.join(map(str, key))}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64


def smooth(edge0: float, edge1: float, v: float) -> float:
    t = min(max((v - edge0) / (edge1 - edge0), 0.0), 1.0)
    return t * t * (3 - 2 * t)


# -- the pictures ---------------------------------------------------------------------------------


def honeycomb(width: int, height: int, seed: str) -> bytes:
    """The menu's backdrop: a dark gradient under a honeycomb that is quiet in the middle, where
    the entries sit, and lit towards the edges, with a few cells glowing."""
    c = Canvas(width, height)
    for y in range(height):
        t = y / max(height - 1, 1)
        c.row(y, tuple(round(TOP[k] + (BOTTOM[k] - TOP[k]) * t) for k in range(3)))  # type: ignore[arg-type]
    r = height / 9.0
    line = max(1.0, height / 1080.0)
    cells = []
    for row in range(-1, int(height / (1.5 * r)) + 2):
        for col in range(-1, int(width / (SQRT3 * r)) + 2):
            cx = col * SQRT3 * r + (SQRT3 * r / 2 if row % 2 else 0)
            cy = row * 1.5 * r
            edge = math.hypot((cx - width / 2) / (width / 2), (cy - height / 2) / (height / 2))
            cells.append((cx, cy, smooth(0.35, 1.1, edge), unit(seed, row, col)))
    for cx, cy, fade, u in cells:  # fills first, as spans over the opaque rows
        if u < 0.14 and fade > 0.05:
            color = VIOLET if u < 0.04 else CYAN
            inner = hexagon(cx, cy, r * 0.86)
            for y in range(int(cy - r), math.ceil(cy + r)):
                xs = _crossings(inner, y + 0.5)
                if len(xs) == 2:
                    c.span(y, round(xs[0]), round(xs[1]), color, (0.05 + 0.10 * u / 0.14) * fade)
    for cx, cy, fade, u in cells:  # then each cell's three own edges, so no edge is drawn twice
        pts = hexagon(cx, cy, r)
        lit = u < 0.05 and fade > 0.2
        for k in range(6) if lit else (0, 1, 2):
            alpha = (0.10 + 0.32 * fade) * (1.8 if lit else 1.0)
            thick, glow = (line * 1.6, line * 6) if lit else (line, 0.0)
            c.stroke(pts[k], pts[(k + 1) % 6], thick, CYAN, alpha, glow=glow)
    return c.png()


def _crossings(points: list[Point], y: float) -> list[float]:
    xs = []
    for i, a in enumerate(points):
        b = points[i - 1]
        if (a[1] > y) != (b[1] > y):
            xs.append(a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]))
    return sorted(xs)


def _badge(size: int, color: Color, glyph: Callable[[float, float], float] | None) -> Canvas:
    """A glowing hexagon tile with a glyph drawn in strokes; the shape every icon shares."""
    c = Canvas(size, size)
    m = size / 2
    box = (0.0, 0.0, float(size), float(size))
    outer, inner = polygon(hexagon(m, m, size * 0.44)), polygon(hexagon(m, m, size * 0.36))
    c.shape(outer, box, (6, 16, 30), fill=0.82)
    c.shape(outer, box, color, stroke=1.0, width=size * 0.022, glow=0.45, reach=size * 0.035)
    c.shape(inner, box, color, stroke=0.45, width=size * 0.008)
    if glyph:
        c.shape(glyph, box, color, stroke=1.0, width=size * 0.045, glow=0.5, reach=size * 0.04)
    return c


def emblem(size: int, color: Color = CYAN) -> bytes:
    """The node's mark: a W of strokes inside the hexagon."""
    s = size / 256
    w = polyline([(78 * s, 98 * s), (102 * s, 162 * s), (128 * s, 118 * s), (154 * s, 162 * s),
                  (178 * s, 98 * s)])  # fmt: skip
    return _badge(size, color, w).png()


def previous(size: int) -> bytes:
    """The previous kernel: the mark again, in amber, with a turning-back arrow under it."""
    s = size / 256
    back = union(
        arc(128 * s, 128 * s, 48 * s, 300, 80),
        polyline([(104 * s, 75 * s), (148 * s, 80 * s), (128 * s, 104 * s)]),
    )
    return _badge(size, AMBER, back).png()


def tool(size: int, kind: str) -> bytes:
    s = size / 96
    glyphs = {
        "func_shutdown": union(
            arc(48 * s, 50 * s, 17 * s, 270, 70), polyline([(48 * s, 26 * s), (48 * s, 48 * s)])
        ),  # fmt: skip
        "func_reset": union(
            arc(48 * s, 48 * s, 17 * s, 315, 60),
            polyline([(56 * s, 22 * s), (63 * s, 36 * s), (49 * s, 38 * s)]),
        ),  # fmt: skip
        "func_firmware": union(
            polygon([(36 * s, 36 * s), (60 * s, 36 * s), (60 * s, 60 * s), (36 * s, 60 * s)]),
            *(polyline([(p * s, 28 * s), (p * s, 36 * s)]) for p in (42, 54)),
            *(polyline([(p * s, 60 * s), (p * s, 68 * s)]) for p in (42, 54)),
        ),
    }
    glyph = glyphs[kind]
    return _badge(
        size, CYAN, lambda x, y: abs(glyph(x, y)) if kind == "func_firmware" else glyph(x, y)
    ).png()


def selection(size: int) -> bytes:
    """The ring around the chosen entry: a bright hexagon outline, open in the middle."""
    c = Canvas(size, size)
    m, box = size / 2, (0.0, 0.0, float(size), float(size))
    ring = polygon(hexagon(m, m, size * 0.47))
    c.shape(ring, box, CYAN, fill=0.10, stroke=1.0, width=size * 0.018, glow=0.6, reach=size * 0.04)
    return c.png()


def field(width: int, height: int) -> bytes:
    """Plymouth's passphrase field: a long hexagon, dark inside, outlined in cyan."""
    c = Canvas(width, height)
    h, p = height / 2, height * 0.42
    pts = [(p, 4.0), (width - p, 4.0), (width - 4.0, h), (width - p, height - 4.0),
           (p, height - 4.0), (4.0, h)]  # fmt: skip
    box = (0.0, 0.0, float(width), float(height))
    c.shape(polygon(pts), box, (4, 12, 24), fill=0.85)
    c.shape(polygon(pts), box, CYAN, stroke=1.0, width=height * 0.03, glow=0.4, reach=height * 0.05)
    return c.png()


def cell(size: int, lit: bool) -> bytes:
    """One honeycomb cell for Plymouth's backdrop, which it lays out to fit the screen."""
    c = Canvas(size, round(size * 2 / SQRT3))
    m, box = (size / 2, c.height / 2), (0.0, 0.0, float(size), float(c.height))
    sdf = polygon(hexagon(m[0], m[1], c.height / 2 - 1))
    if lit:
        c.shape(
            sdf, box, CYAN, fill=0.16, stroke=0.9, width=size * 0.02, glow=0.4, reach=size * 0.03
        )
    else:
        c.shape(sdf, box, CYAN, stroke=0.6, width=size * 0.012)
    return c.png()


def bullet(size: int) -> bytes:
    c = Canvas(size, size)
    m, box = size / 2, (0.0, 0.0, float(size), float(size))
    c.shape(polygon(hexagon(m, m, size * 0.32)), box, CYAN, fill=1.0, glow=0.5, reach=size * 0.12)
    return c.png()


# -- rEFInd ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    title: str
    kernel: str  # file name on the ESP
    initrd: str
    icon: str
    resume: bool = True


def swap_offset(root: Path) -> int:
    """The resume offset in pages, read by Btrfs after the encrypted swapfile exists (IMG-36)."""
    result = subprocess.run(
        ["btrfs", "inspect-internal", "map-swapfile", "-r", str(root / "swap/swapfile")],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout)


def resume_options(options: str, offset: int | None) -> str:
    """Resume only from the encrypted root mapper of this entry, or explicitly skip resume."""
    base = re.sub(r"(?<!\S)(?:noresume|resume=\S+|resume_offset=\S+)(?=\s|$)\s*", "", options)
    if offset is None:
        return f"{base.rstrip()} noresume"
    root = re.search(r"(?<!\S)root=(/dev/mapper/[a-z0-9-]+)(?=\s|$)", base)
    if root is None or offset <= 0:
        raise ValueError(
            "hibernation needs the stick's encrypted root mapper and Btrfs swap offset"
        )
    return f"{base.rstrip()} resume={root[1]} resume_offset={offset}"


# rEFInd 0.14 overwrites its default tool list only as far as `showtools` reaches and keeps the
# rest, so the line fills all twelve default places: ours first, then tools that need a program
# the stick does not carry and therefore show nothing (not `shell`: it offers the firmware's).
TOOLS = ("shutdown", "reboot", "firmware", "csr_rotate", "memtest", "gdisk", "apple_recovery",
         "windows_recovery", "mok_tool", "fwupdate", "netboot", "gptsync")  # fmt: skip


def refind_conf(entries: Iterable[Entry], options: str, timeout: int = 3) -> str:
    """Only these entries (`scanfor manual`), nothing in host NVRAM (`use_nvram false`, IMG-03),
    the screen's own resolution so rEFInd's HiDPI doubling applies, and the theme's pieces."""
    lines = [
        f"timeout {timeout}",
        "use_nvram false",
        "scanfor manual",
        "resolution max",
        "default_selection 1",
        f"banner {THEME}/banner.png",
        "banner_scale fillscreen",
        f"selection_big {THEME}/selection-big.png",
        f"selection_small {THEME}/selection-small.png",
        f"icons_dir {THEME}",
        "hideui hints,arrows,badges,editor,singleuser,safemode,hwtest",
        f"showtools {','.join(TOOLS)}",
        "",
    ]
    for e in entries:
        entry_options = (
            options if e.resume or "noresume" in options.split() else resume_options(options, None)
        )
        lines += [
            f'menuentry "{e.title}" {{',
            f"    icon /{ART_DIR}/{e.icon}",
            f"    loader /{e.kernel}",
            f"    initrd /{e.initrd}",
            f'    options "{entry_options}"',
            "}",
            "",
        ]
    return "\n".join(lines)


# -- Plymouth -------------------------------------------------------------------------------------

PLYMOUTH_THEME = f"""[Plymouth Theme]
Name=WraithDock
Description=Honeycomb passphrase prompt (WraithDock, IMG-33)
ModuleName=script

[script]
ImageDir=/{PLYMOUTH_DIR}
ScriptFile=/{PLYMOUTH_DIR}/{THEME}.script
"""

PLYMOUTHD_CONF = f"[Daemon]\nTheme={THEME}\nShowDelay=0\n"

# Plymouth's script language: everything is sized from the window, so a 4K panel gets the same
# layout as a 1080p one at twice the pixels, drawn from pictures made large enough for both.
PLYMOUTH_SCRIPT = """\
// WraithDock passphrase prompt: honeycomb, the stick's name, a hexagon field (IMG-33, IMG-44)
Window.SetBackgroundTopColor(0.008, 0.024, 0.051);
Window.SetBackgroundBottomColor(0.027, 0.078, 0.149);
W = Window.GetWidth(); H = Window.GetHeight();
X = Window.GetX(); Y = Window.GetY();
u = H / 1080;
if (W / 1920 < u) u = W / 1920;

r = H / 9;
cw = Math.Int(r * 1.7320508);
plain = Image("cell.png").Scale(cw, Math.Int(r * 2));
bright = Image("cell-lit.png").Scale(cw, Math.Int(r * 2));
n = 0;
for (row = -1; row * r * 1.5 < H + r; row++) {
  for (col = -1; col * cw < W + cw; col++) {
    cx = col * cw + (row % 2) * cw / 2;
    cy = row * r * 1.5;
    dx = (cx - W / 2) / (W / 2); dy = (cy - H / 2) / (H / 2);
    edge = Math.Sqrt(dx * dx + dy * dy);
    fade = (edge - 0.35) / 0.75;
    if (fade > 1) fade = 1;
    if (fade > 0) {
      lit = Math.Int(Math.Abs(Math.Sin(row * 12.9898 + col * 78.233) * 43758.5453)) % 13 == 0;
      if (lit) s = Sprite(bright); else s = Sprite(plain);
      s.SetPosition(X + cx - cw / 2, Y + cy - r, -10);
      s.SetOpacity(0.25 + 0.6 * fade);
      cells[n] = s; pulse[n] = lit; phase[n] = row * 0.7 + col * 1.3; base[n] = 0.25 + 0.6 * fade;
      n++;
    }
  }
}

mark = Sprite(Image("emblem.png").Scale(Math.Int(220 * u), Math.Int(220 * u)));
mark.SetPosition(X + W / 2 - 110 * u, Y + H / 2 - 300 * u, 1);

fn = Math.Int(22 * u); if (fn < 10) fn = 10;
title = Sprite();
note = Sprite();
fieldimg = Image("field.png").Scale(Math.Int(640 * u), Math.Int(86 * u));
box = Sprite(fieldimg);
box.SetPosition(X + W / 2 - 320 * u, Y + H / 2 + 20 * u, 2);
box.SetOpacity(0);
dot = Image("bullet.png").Scale(Math.Int(30 * u), Math.Int(30 * u));
dots = [];

fun say(text, sprite, y, size, red, green, blue) {
  img = Image.Text(text, red, green, blue, 1, "Sans Bold " + size);
  sprite.SetImage(img);
  sprite.SetPosition(X + W / 2 - img.GetWidth() / 2, Y + y, 3);
}

fun password(prompt, bullets) {
  box.SetOpacity(1);
  say(prompt, title, H / 2 - 40 * u, fn, 0.6, 0.93, 1);
  title.SetOpacity(1);  // the normal screen before this one hid it
  for (i = 0; dots[i]; i++) dots[i].SetOpacity(0);
  shown = bullets; if (shown > 16) shown = 16;
  for (i = 0; i < shown; i++) {
    if (!dots[i]) dots[i] = Sprite(dot);
    dots[i].SetPosition(X + W / 2 - (shown * 36 * u) / 2 + i * 36 * u, Y + H / 2 + 48 * u, 4);
    dots[i].SetOpacity(1);
  }
}
Plymouth.SetDisplayPasswordFunction(password);

fun normal() {
  box.SetOpacity(0);
  title.SetOpacity(0);
  for (i = 0; dots[i]; i++) dots[i].SetOpacity(0);
}
Plymouth.SetDisplayNormalFunction(normal);

fun message(text) { say(text, note, H / 2 + 140 * u, Math.Int(fn * 0.8), 0.55, 0.75, 0.85); }
Plymouth.SetMessageFunction(message);

t = 0;
fun refresh() {
  t++;
  for (i = 0; i < n; i++) {
    if (pulse[i]) cells[i].SetOpacity(base[i] * (0.6 + 0.4 * Math.Sin(t / 25 + phase[i])));
  }
}
Plymouth.SetRefreshFunction(refresh);
"""


Art = dict[str, Callable[[], bytes]]  # file name -> how to draw it, so names cost nothing


def plymouth_files() -> Art:
    """The theme directory: script, theme file and the pictures it scales (drawn for 4K)."""
    return {
        f"{THEME}.plymouth": PLYMOUTH_THEME.encode,
        f"{THEME}.script": PLYMOUTH_SCRIPT.encode,
        "cell.png": lambda: cell(256, lit=False),
        "cell-lit.png": lambda: cell(256, lit=True),
        "emblem.png": lambda: emblem(512),
        "field.png": lambda: field(1280, 172),
        "bullet.png": lambda: bullet(64),
    }


def esp_art(seed: str, banner: tuple[int, int] = (3840, 2160)) -> Art:
    """rEFInd's pictures, at its HiDPI sizes (256 big, 96 small icons); it scales them down on
    ordinary screens."""
    files: Art = {
        "banner.png": lambda: honeycomb(*banner, seed),
        "selection-big.png": lambda: selection(288),
        "selection-small.png": lambda: selection(128),
        "os_wraithdock.png": lambda: emblem(256),
        "os_previous.png": lambda: previous(256),
    }
    for name in ("func_shutdown", "func_reset", "func_firmware"):
        files[f"{name}.png"] = lambda name=name: tool(96, name)  # type: ignore[misc]
    return files


def install(root: Path, hostname: str, entries: Iterable[Entry], options: str) -> None:
    """Into the new root: rEFInd as the removable-path loader with its configuration and
    pictures on the ESP (/boot), and the Plymouth theme the initramfs build then picks up."""
    esp = root / "boot" / ESP_DIR
    art = root / "boot" / ART_DIR
    art.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / "usr/share/refind/refind_x64.efi", esp / "BOOTX64.EFI")
    for name, draw in esp_art(hostname).items():
        (art / name).write_bytes(draw())
    (esp / "refind.conf").write_text(refind_conf(entries, options))
    theme = root / PLYMOUTH_DIR
    theme.mkdir(parents=True, exist_ok=True)
    for name, draw in plymouth_files().items():
        (theme / name).write_bytes(draw())
    conf = root / "etc/plymouth/plymouthd.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(PLYMOUTHD_CONF)


# -- a PC that is no stick (IMG-51) ---------------------------------------------------------------
# rEFInd beside whatever boots the PC now: its own ESP folder and firmware entry, first in the
# boot order, finding the PC's kernels and unified kernel images by itself. Nothing of before goes.

PC_DIR = "EFI/wraithdock"
PC_LABEL = "WraithDock"
PC_LOADER = "\\EFI\\wraithdock\\refind_x64.efi"
BEFORE = ".wraithdock-before"  # the Plymouth configuration of before, for --remove
Run = Callable[..., "subprocess.CompletedProcess[str]"]


def pc_refind_conf(timeout: int = 3) -> str:
    """The stick's look over rEFInd's own scan, starting the entry booted last."""
    lines = [
        f"timeout {timeout}",
        "use_nvram false",  # its variables in its folder, not in the PC's NVRAM
        "scanfor internal,external",
        "dont_scan_dirs EFI/wraithdock",
        "resolution max",
        "default_selection +",
        f"banner {THEME}/banner.png",
        "banner_scale fillscreen",
        f"selection_big {THEME}/selection-big.png",
        f"selection_small {THEME}/selection-small.png",
        f"icons_dir {THEME}",
        "hideui hints,arrows,badges,editor,singleuser,safemode,hwtest",
        f"showtools {','.join(TOOLS)}",
        "",
    ]
    return "\n".join(lines)


def _ours(run: Run) -> list[str]:
    """The numbers of the firmware entries this module made."""
    listed = run(["efibootmgr"], capture_output=True, text=True, check=False).stdout
    pattern = rf"^Boot([0-9A-Fa-f]{{4}})\*? {re.escape(PC_LABEL)}\t"
    return re.findall(pattern, listed, re.M)


KERNEL_OPTIONS = "refind_linux.conf"
OURS = "# WraithDock: the options this PC booted with, for the plain kernels rEFInd lists\n"


def kernel_options(root: Path) -> str:
    """rEFInd's options file for /boot's plain kernels: those of the running boot, without the
    loader's own (IMG-51); without it rEFInd guesses them and misses an encrypted root."""
    words = (root / "proc/cmdline").read_text().split()
    kept = " ".join(w for w in words if not w.startswith(("BOOT_IMAGE=", "initrd=")))
    return f'{OURS}"Boot with standard options" "{kept}"\n'


def install_pc(esp: Path, root: Path = Path("/"), run: Run = subprocess.run) -> None:
    loader = root / "usr/share/refind/refind_x64.efi"
    if not loader.exists():
        raise RuntimeError("the boot menu needs rEFInd: pacman -S refind")
    own = esp / PC_DIR
    (own / THEME).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(loader, own / "refind_x64.efi")
    art = esp_art(PC_LABEL)
    for name in ("os_linux.png", "os_arch.png", "os_tilewin.png"):  # rEFInd's names by loader
        art[name] = art["os_wraithdock.png"]
    for name, draw in art.items():
        (own / THEME / name).write_bytes(draw())
    (own / "refind.conf").write_text(pc_refind_conf())
    theme = root / PLYMOUTH_DIR
    theme.mkdir(parents=True, exist_ok=True)
    for name, draw in plymouth_files().items():
        (theme / name).write_bytes(draw())
    conf = root / "etc/plymouth/plymouthd.conf"
    kept = conf.with_name(conf.name + BEFORE)
    conf.parent.mkdir(parents=True, exist_ok=True)
    if not kept.exists():
        kept.write_text(conf.read_text() if conf.exists() else "")
    conf.write_text(PLYMOUTHD_CONF)
    options = esp / KERNEL_OPTIONS
    plain = any(esp.glob("vmlinuz-*")) and (root / "proc/cmdline").exists()
    if plain and (not options.exists() or options.read_text().startswith(OURS)):
        options.write_text(kernel_options(root))
    if not _ours(run):
        source = run(
            ["findmnt", "-no", "SOURCE", str(esp)], capture_output=True, text=True, check=True
        ).stdout.strip()
        disk, part = run(
            ["lsblk", "-no", "PKNAME,PARTN", source], capture_output=True, text=True, check=True
        ).stdout.split()
        run(
            [
                "efibootmgr", "--create", "--disk", f"/dev/{disk}", "--part", part,
                "--label", PC_LABEL, "--loader", PC_LOADER,
            ],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
    run(["mkinitcpio", "-P"], check=True)


def remove_pc(esp: Path, root: Path = Path("/"), run: Run = subprocess.run) -> None:
    for number in _ours(run):
        run(
            ["efibootmgr", "--bootnum", number, "--delete-bootnum"], capture_output=True, check=True
        )
    shutil.rmtree(esp / PC_DIR, ignore_errors=True)
    options = esp / KERNEL_OPTIONS
    if options.exists() and options.read_text().startswith(OURS):
        options.unlink()
    conf = root / "etc/plymouth/plymouthd.conf"
    kept = conf.with_name(conf.name + BEFORE)
    if kept.exists():
        conf.write_text(kept.read_text())
        kept.unlink()
    run(["mkinitcpio", "-P"], check=True)

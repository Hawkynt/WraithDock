"""Countries, their locales, keymaps and timezones, for the wizard's locale page (IMG-29).

Nothing here is a hand-kept table. The build host already carries the authoritative lists: tzdata
(`zone.tab`, `iso3166.tab`: countries, their timezones and where those are), glibc (`SUPPORTED`:
the locales it can generate), systemd (`kbd-model-map`: which console keymap goes with a language
and country, the table `localectl` uses) and, when installed, iso-codes (language names).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

ZONEINFO = Path("/usr/share/zoneinfo")
SUPPORTED = Path("/usr/share/i18n/SUPPORTED")
KBD_MODEL_MAP = Path("/usr/share/systemd/kbd-model-map")
LANGUAGES = Path("/usr/share/iso-codes/json/iso_639-3.json")
KEYMAPS = Path("/usr/share/kbd/keymaps")


@dataclass(frozen=True)
class Zone:
    country: str  # ISO 3166 alpha-2
    lat: float
    lon: float
    name: str  # e.g. Europe/Berlin
    comment: str = ""  # which part of the country, when it has several zones


@dataclass(frozen=True)
class Region:
    locale: str
    keymap: str
    timezone: str


@dataclass(frozen=True)
class Keyboard:
    """An X11 keyboard (XKB rule names): what Xorg, localed and wlroots read (IMG-43)."""

    layout: str
    model: str
    variant: str
    options: str


def _lines(path: Path) -> list[str]:
    """The file's data lines; none when the host lacks it (the page then offers less)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip() and not line.startswith("#")]


def _degrees(text: str, whole: int) -> float:
    """tzdata's ±DDMM[SS] / ±DDDMM[SS] (ISO 6709) as decimal degrees."""
    sign = -1.0 if text[0] == "-" else 1.0
    digits = text[1:]
    deg, rest = int(digits[:whole]), digits[whole:]
    minutes = int(rest[:2])
    seconds = int(rest[2:4]) if len(rest) > 2 else 0
    return sign * (deg + minutes / 60 + seconds / 3600)


def _coordinates(text: str) -> tuple[float, float]:
    split = max(text.rfind("+"), text.rfind("-"))
    return _degrees(text[:split], 2), _degrees(text[split:], 3)


def countries(path: Path = ZONEINFO / "iso3166.tab") -> dict[str, str]:
    """Country code -> name, sorted by name."""
    out = {}
    for line in _lines(path):
        code, name = line.split("\t", 1)
        out[code] = name.strip()
    return dict(sorted(out.items(), key=lambda item: item[1]))


def zones(path: Path = ZONEINFO / "zone.tab") -> list[Zone]:
    """Every timezone with its country and place, in tzdata's order (the main zone first)."""
    out = []
    for line in _lines(path):
        code, where, name, *rest = line.split("\t")
        lat, lon = _coordinates(where)
        out.append(Zone(code, lat, lon, name, rest[0] if rest else ""))
    return out


def locales(path: Path = SUPPORTED) -> dict[str, list[str]]:
    """Country code -> the UTF-8 locales glibc supports for it, e.g. CH -> [de_CH.UTF-8, ...]."""
    out: dict[str, list[str]] = {}
    for line in _lines(path):
        name, _, charset = line.partition(" ")
        if charset.strip() != "UTF-8" or "@" in name or "_" not in name.split(".")[0]:
            continue
        country = name.split(".")[0].split("_")[1]
        out.setdefault(country, []).append(name)
    return out


def _kbd_rows(path: Path) -> list[list[str]]:
    return [line.split() for line in _lines(path)]


def keymap(locale: str, path: Path = KBD_MODEL_MAP) -> str:
    """The console keymap systemd pairs with `locale`'s language and country, else the first one
    for the country's X layout, else `us`."""
    lang, _, country = locale.split(".")[0].partition("_")
    rows = _kbd_rows(path)
    tag = f"{lang}-{country}".lower()
    for row in rows:
        if tag in row[-1].lower().split(","):
            return row[0]
    layout = {"GB": "gb"}.get(country, country.lower())
    for row in rows:
        if row[1] == layout:
            return row[0]
    return "us"


def x11_keyboard(console: str, path: Path | None = None) -> Keyboard:
    """The X11 layout systemd pairs with the console keymap: the row `localectl` converts with.
    A keymap the table lacks gives plain US."""
    for row in _kbd_rows(path or KBD_MODEL_MAP):
        if len(row) >= 5 and row[0] == console:
            variant, options = ("" if v == "-" else v for v in row[3:5])
            return Keyboard(row[1], row[2], variant, options)
    return Keyboard("us", "pc105", "", "")


def _main_languages(country: str, path: Path) -> list[str]:
    """The languages systemd's keymap table pairs with `country` (en for US, pt for BR)."""
    suffix = f"-{country}".lower()
    tags = [t for row in _kbd_rows(path) for t in row[-1].lower().split(",")]
    return [t.removesuffix(suffix) for t in tags if t.endswith(suffix)]


def keymaps(root: Path = KEYMAPS) -> list[str]:
    """The console keymaps kbd ships (de-latin1, uk, ...), for completing the keymap field."""
    names = {p.name.split(".map")[0] for p in root.rglob("*.map*")} if root.is_dir() else set()
    return sorted(names)


def language_names(path: Path = LANGUAGES) -> dict[str, str]:
    """Language code (two letters, else three, as glibc's locales use them) -> English name;
    empty when iso-codes is not installed."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for entry in data.get("639-3", []):
        out[entry["alpha_3"]] = entry["name"]
        if "alpha_2" in entry:
            out[entry["alpha_2"]] = entry["name"]
    return out


def country_of(timezone: str, found: list[Zone]) -> str:
    return next((z.country for z in found if z.name == timezone), "")


def region(
    country: str,
    current_locale: str,
    found_locales: dict[str, list[str]],
    found_zones: list[Zone],
    kbd: Path = KBD_MODEL_MAP,
    current_timezone: str = "",
) -> Region:
    """What choosing `country` sets: the language already chosen if the country has it, else
    its main language; the keymap that goes with that locale; the country's main timezone."""
    choices = found_locales.get(country, [])
    by_language = {c.split("_")[0]: c for c in reversed(choices)}  # the first per language
    ranked = [
        current_locale.split("_")[0],
        *_main_languages(country, kbd),
        country.lower(),
        *(lang for lang in by_language if len(lang) == 2),
    ]
    language = next((lang for lang in ranked if lang in by_language), "")
    locale = by_language[language] if language else (choices[0] if choices else current_locale)
    return Region(locale, keymap(locale, kbd), main_zone(country, found_zones, current_timezone))


def main_zone(country: str, found: list[Zone], current: str = "") -> str:
    """This machine's zone if it is in `country`; else the one tzdata calls "most" of it; else
    the first that is not on islands; "UTC" for a country without one."""
    own = [z for z in found if z.country == country]
    for pick in (
        lambda z: z.name == current,
        lambda z: z.comment.lower().startswith("most"),
        lambda z: "island" not in z.comment.lower(),
    ):
        if hit := next((z for z in own if pick(z)), None):
            return hit.name
    return own[0].name if own else "UTC"


def nearest(found: list[Zone], lat: float, lon: float) -> Zone:
    """The timezone whose place is closest to the point, along the globe."""

    def distance(z: Zone) -> float:
        p1, p2 = math.radians(lat), math.radians(z.lat)
        dl = math.radians(z.lon - lon)
        return math.acos(
            max(
                -1.0,
                min(1.0, math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)),
            )
        )

    return min(found, key=distance)


def coastlines() -> list[list[tuple[float, float]]]:
    """The land outlines the timezone map draws, as (lon, lat) rings (Natural Earth 1:110m)."""
    data = json.loads((files("wraithdock.stick") / "world.json").read_text(encoding="utf-8"))
    scale = data["scale"]
    return [
        [(ring[i] / scale, ring[i + 1] / scale) for i in range(0, len(ring), 2)]
        for ring in data["rings"]
    ]

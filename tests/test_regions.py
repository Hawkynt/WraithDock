"""The locale page's country data (IMG-29), over excerpts of the host files it reads."""

from __future__ import annotations

from pathlib import Path

import pytest

from wraithdock.stick import regions

ZONE_TAB = """\
# tzdb timezone descriptions
CH\t+4723+00832\tEurope/Zurich
DE\t+5230+01322\tEurope/Berlin\tmost of Germany
DE\t+4742+00841\tEurope/Busingen\tBusingen
GB\t+513030-0000731\tEurope/London
US\t+404251-0740023\tAmerica/New_York\tEastern (most areas)
US\t+340308-1181434\tAmerica/Los_Angeles\tPacific
"""
ISO3166 = "# ISO 3166 alpha-2 country codes\nCH\tSwitzerland\nDE\tGermany\nGB\tBritain (UK)\n"
SUPPORTED = """\
de_CH.UTF-8 UTF-8
de_CH ISO-8859-1
de_DE.UTF-8 UTF-8
de_DE@euro ISO-8859-15
en_GB.UTF-8 UTF-8
fr_CH.UTF-8 UTF-8
it_CH.UTF-8 UTF-8
C.UTF-8 UTF-8
"""
KBD = """\
# Generated
sg\t\t\tch\tpc105\t\tde_nodeadkeys\tterminate:ctrl_alt_bksp\t\t\t\tde-CH
uk\t\t\tgb\tpc105\t\t-\tterminate:ctrl_alt_bksp\t\t\t\ten-GB
de\t\t\tde\tpc105\t\t-\tterminate:ctrl_alt_bksp\t\t\t\tde-DE,de-AT,de
de-latin1-nodeadkeys\tde\tpc105\t\tnodeadkeys\tterminate:ctrl_alt_bksp\t\t\t\t-
us\t\t\tus\tpc105+inet\t-\tterminate:ctrl_alt_bksp\t\t\t\ten-US,en
fr_CH\t\t\tch\tpc105\t\tfr\tterminate:ctrl_alt_bksp\t\t\t\tfr-CH
"""


@pytest.fixture
def host(tmp_path: Path) -> dict[str, Path]:
    out = {}
    for name, text in {
        "zone.tab": ZONE_TAB,
        "iso3166.tab": ISO3166,
        "SUPPORTED": SUPPORTED,
        "kbd-model-map": KBD,
    }.items():
        out[name] = tmp_path / name
        out[name].write_text(text, encoding="utf-8")
    return out


def test_countries_and_their_zones_come_from_tzdata(host: dict[str, Path]) -> None:
    assert list(regions.countries(host["iso3166.tab"])) == ["GB", "DE", "CH"]  # by name
    found = regions.zones(host["zone.tab"])
    london = next(z for z in found if z.name == "Europe/London")
    assert london.lat == pytest.approx(51.508, abs=1e-3)
    assert london.lon == pytest.approx(-0.125, abs=1e-3)
    assert regions.country_of("America/Los_Angeles", found) == "US"


def test_a_country_sets_locale_keymap_and_timezone(host: dict[str, Path]) -> None:
    found = regions.locales(host["SUPPORTED"])
    assert found["CH"] == ["de_CH.UTF-8", "fr_CH.UTF-8", "it_CH.UTF-8"]  # UTF-8, no modifiers
    zones = regions.zones(host["zone.tab"])
    kbd = host["kbd-model-map"]
    assert regions.region("DE", "en_US.UTF-8", found, zones, kbd) == regions.Region(
        "de_DE.UTF-8", "de", "Europe/Berlin"
    )
    # the language already chosen stays when the country has it
    assert regions.region("CH", "fr_FR.UTF-8", found, zones, kbd).locale == "fr_CH.UTF-8"
    assert regions.region("CH", "fr_FR.UTF-8", found, zones, kbd).keymap == "fr_CH"
    assert regions.region("GB", "de_DE.UTF-8", found, zones, kbd).keymap == "uk"


def test_keymaps_fall_back_to_the_country_layout_then_us(host: dict[str, Path]) -> None:
    kbd = host["kbd-model-map"]
    assert regions.keymap("it_CH.UTF-8", kbd) == "sg"  # no it-CH row: the first ch layout
    assert regions.keymap("eo_XX.UTF-8", kbd) == "us"


def test_the_console_keymap_gives_the_x11_layout_localectl_would(host: dict[str, Path]) -> None:
    kbd = host["kbd-model-map"]
    assert regions.x11_keyboard("de", kbd) == regions.Keyboard(
        "de", "pc105", "", "terminate:ctrl_alt_bksp"
    )
    assert regions.x11_keyboard("de-latin1-nodeadkeys", kbd).variant == "nodeadkeys"
    assert regions.x11_keyboard("sg", kbd).variant == "de_nodeadkeys"
    assert regions.x11_keyboard("no-such-map", kbd) == regions.Keyboard("us", "pc105", "", "")
    assert regions.x11_keyboard("de", host["zone.tab"].parent / "missing").layout == "us"


def test_a_click_on_the_map_picks_the_nearest_timezone(host: dict[str, Path]) -> None:
    zones = regions.zones(host["zone.tab"])
    assert regions.nearest(zones, 47.4, 8.6).name == "Europe/Zurich"  # Kloten, by Zurich
    assert regions.nearest(zones, 37.8, -122.4).name == "America/Los_Angeles"  # San Francisco
    assert regions.nearest(zones, 53.5, 10.0).name == "Europe/Berlin"  # Hamburg


def test_the_map_has_the_continents() -> None:
    rings = regions.coastlines()
    assert len(rings) > 100
    points = [p for ring in rings for p in ring]
    assert all(-180 <= lon <= 180 and -90 <= lat <= 90 for lon, lat in points)
    assert any(lat < -60 for _, lat in points)  # Antarctica
    assert any(lon > 150 and lat < -30 for lon, lat in points)  # Australia


def test_the_default_language_and_zone_are_the_country_s_main_ones(tmp_path: Path) -> None:
    supported = tmp_path / "SUPPORTED"
    supported.write_text(
        "chr_US UTF-8\nen_US.UTF-8 UTF-8\nes_US.UTF-8 UTF-8\nbr_FR.UTF-8 UTF-8\n"
        "fr_FR.UTF-8 UTF-8\nhrx_BR.UTF-8 UTF-8\npt_BR.UTF-8 UTF-8\n",
        encoding="utf-8",
    )
    kbd = tmp_path / "kbd"
    kbd.write_text(KBD + "br-abnt2\tbr\tabnt2\t-\tterminate:ctrl_alt_bksp\tpt-BR\n")
    zone_tab = tmp_path / "zone.tab"
    zone_tab.write_text(
        ZONE_TAB
        + "BR\t-0351-03225\tAmerica/Noronha\tAtlantic islands\n"
        + "BR\t-2332-04637\tAmerica/Sao_Paulo\tBrazil (southeast)\n",
        encoding="utf-8",
    )
    found, zones = regions.locales(supported), regions.zones(zone_tab)
    us = regions.region("US", "de_DE.UTF-8", found, zones, kbd)
    assert us.locale == "en_US.UTF-8"  # systemd pairs en with US; not Cherokee, the first
    assert regions.region("FR", "de_DE.UTF-8", found, zones, kbd).locale == "fr_FR.UTF-8"
    brazil = regions.region("BR", "de_DE.UTF-8", found, zones, kbd)
    assert (brazil.locale, brazil.timezone) == ("pt_BR.UTF-8", "America/Sao_Paulo")
    assert regions.main_zone("US", zones, "America/Los_Angeles") == "America/Los_Angeles"
    assert regions.main_zone("DE", zones) == "Europe/Berlin"  # "most of Germany"

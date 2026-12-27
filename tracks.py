"""Suomen raviratojen koordinaatit, aliakset ja ratakohtaiset lähtörataprofiilit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List


@dataclass(frozen=True)
class TrackProfile:
    """Raviradan maantieteelliset ja tilastolliset perustiedot."""

    name: str
    code: str
    city: str
    latitude: float
    longitude: float
    aliases: tuple[str, ...]
    # Autolähdön ratapainot (radat 1-12). 1.0 = neutraali, >1.0 = etu, <1.0 = haitta
    auto_post_weights: Dict[int, float]
    # Volttilähdön ratapainot (radat 1-16). Suomessa juoksuradat 1, 6, 7 korostuvat.
    volt_post_weights: Dict[int, float]


# Yleinen suomalainen autolähdön rataprofiili (sisäradat 1-5 ja erityisesti 2-4 vahvoja, takarivi 9-12 hieman heikompi)
DEFAULT_AUTO_WEIGHTS: Dict[int, float] = {
    1: 1.06,
    2: 1.12,
    3: 1.14,
    4: 1.12,
    5: 1.07,
    6: 0.98,
    7: 0.91,
    8: 0.85,
    9: 0.93,
    10: 0.91,
    11: 0.88,
    12: 0.84,
}

# Yleinen suomalainen volttilähdön rataprofiili (juoksuradat 1, 6, 7 edullisia; radat 4, 5, 8 usein vaikeampia)
DEFAULT_VOLT_WEIGHTS: Dict[int, float] = {
    1: 1.12,
    2: 1.02,
    3: 0.97,
    4: 0.90,
    5: 0.88,
    6: 1.10,
    7: 1.11,
    8: 0.86,
    9: 0.95,
    10: 0.94,
    11: 0.91,
    12: 0.88,
}


TRACKS: Dict[str, TrackProfile] = {
    "vermo": TrackProfile(
        name="Vermo",
        code="H",
        city="Espoo",
        latitude=60.2147,
        longitude=24.8414,
        aliases=("vermo", "vermo arena", "espoo", "helsinki", "h"),
        auto_post_weights={**DEFAULT_AUTO_WEIGHTS, 1: 1.05, 4: 1.15, 5: 1.10},
        volt_post_weights={**DEFAULT_VOLT_WEIGHTS, 1: 1.14, 6: 1.11, 7: 1.12},
    ),
    "teivo": TrackProfile(
        name="Teivo",
        code="T",
        city="Tampere",
        latitude=61.5197,
        longitude=23.6353,
        aliases=("teivo", "tampere", "ylöjärvi", "t"),
        auto_post_weights={**DEFAULT_AUTO_WEIGHTS, 2: 1.13, 3: 1.15, 4: 1.13},
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "jokimaa": TrackProfile(
        name="Jokimaa",
        code="L",
        city="Lahti",
        latitude=60.9564,
        longitude=25.6306,
        aliases=("jokimaa", "lahti", "l"),
        auto_post_weights={**DEFAULT_AUTO_WEIGHTS, 3: 1.16, 4: 1.14},
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "metsamaki": TrackProfile(
        name="Metsämäki",
        code="TK",
        city="Turku",
        latitude=60.5067,
        longitude=22.3408,
        aliases=("metsämäki", "metsamaki", "turku", "tk"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "killeri": TrackProfile(
        name="Killeri",
        code="J",
        city="Jyväskylä",
        latitude=62.2386,
        longitude=25.6761,
        aliases=("killeri", "killerjärvi", "jyväskylä", "j"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "pori": TrackProfile(
        name="Pori",
        code="P",
        city="Pori",
        latitude=61.4667,
        longitude=21.7778,
        aliases=("pori", "p"),
        auto_post_weights={**DEFAULT_AUTO_WEIGHTS, 1: 1.11, 2: 1.14},
        volt_post_weights={**DEFAULT_VOLT_WEIGHTS, 1: 1.15, 6: 1.10, 7: 1.08},
    ),
    "kouvola": TrackProfile(
        name="Kouvola",
        code="K",
        city="Kouvola",
        latitude=60.8719,
        longitude=26.7278,
        aliases=("kouvola", "k"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "mikkeli": TrackProfile(
        name="Mikkeli",
        code="M",
        city="Mikkeli",
        latitude=61.6939,
        longitude=27.2533,
        aliases=("mikkeli", "m"),
        auto_post_weights={**DEFAULT_AUTO_WEIGHTS, 1: 1.12, 2: 1.15, 3: 1.14},
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "kuopio": TrackProfile(
        name="Kuopio",
        code="KU",
        city="Kuopio",
        latitude=62.8781,
        longitude=27.6414,
        aliases=("kuopio", "sorsasalo", "ku"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "oulu": TrackProfile(
        name="Oulu",
        code="O",
        city="Oulu",
        latitude=64.9964,
        longitude=25.4939,
        aliases=("oulu", "äimärautio", "o"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "seinajoki": TrackProfile(
        name="Seinäjoki",
        code="S",
        city="Seinäjoki",
        latitude=62.7717,
        longitude=22.8456,
        aliases=("seinäjoki", "seinajoki", "s"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "joensuu": TrackProfile(
        name="Joensuu",
        code="JO",
        city="Joensuu",
        latitude=62.6175,
        longitude=29.7406,
        aliases=("joensuu", "linnunlahti", "jo"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "rovaniemi": TrackProfile(
        name="Rovaniemi",
        code="RO",
        city="Rovaniemi",
        latitude=66.4944,
        longitude=25.7922,
        aliases=("rovaniemi", "mäntyvaara", "ro"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "lappeenranta": TrackProfile(
        name="Lappeenranta",
        code="LA",
        city="Lappeenranta",
        latitude=61.0456,
        longitude=28.1511,
        aliases=("lappeenranta", "la"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "kaustinen": TrackProfile(
        name="Kaustinen",
        code="KA",
        city="Kaustinen",
        latitude=63.5503,
        longitude=23.6947,
        aliases=("kaustinen", "nikula", "ka"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "forssa": TrackProfile(
        name="Forssa",
        code="FO",
        city="Forssa",
        latitude=60.8183,
        longitude=23.6494,
        aliases=("forssa", "pilvenmäki", "fo"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "ylivieska": TrackProfile(
        name="Ylivieska",
        code="YL",
        city="Ylivieska",
        latitude=64.0628,
        longitude=24.5572,
        aliases=("ylivieska", "keskinen", "yl"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "kajaani": TrackProfile(
        name="Kajaani",
        code="KJ",
        city="Kajaani",
        latitude=64.2439,
        longitude=27.7164,
        aliases=("kajaani", "kajaanin ravirata", "kj"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "tornio": TrackProfile(
        name="Tornio",
        code="TO",
        city="Tornio",
        latitude=65.8481,
        longitude=24.1467,
        aliases=("tornio", "laivakangas", "to"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
    "hankasalmi": TrackProfile(
        name="Hankasalmi",
        code="HK",
        city="Hankasalmi",
        latitude=62.3878,
        longitude=26.4358,
        aliases=("hankasalmi", "hk"),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    ),
}

# Vakituiset suomalaiset pää- ja maakuntaraviradat
MAJOR_TRACK_NAMES = {
    "Vermo",
    "Teivo",
    "Jokimaa",
    "Metsämäki",
    "Kuopio",
    "Killeri",
    "Oulu",
    "Seinäjoki",
    "Forssa",
    "Kouvola",
    "Mikkeli",
    "Pori",
    "Joensuu",
    "Lappeenranta",
    "Kaustinen",
    "Rovaniemi",
    "Ylivieska",
    "Tornio",
}

CONDITIONAL_T_TRACKS = {"Kajaani", "Hankasalmi"}


def is_major_track(track_name_or_code: str, has_t_pools: bool = False) -> bool:
    """Tarkista kuuluuko ravirata vakituisiin pää- ja maakuntaratoihin (ohittaa pienet kesäradat)."""
    profile = resolve_track(track_name_or_code)
    if profile.name in MAJOR_TRACK_NAMES:
        return True
    if profile.name in CONDITIONAL_T_TRACKS and has_t_pools:
        return True
    return False


def resolve_track(name_or_code: str) -> TrackProfile:
    """Etsi raviradan profiili nimen, kaupungin tai ratakoodin perusteella."""
    key = (name_or_code or "").strip().lower()
    for profile in TRACKS.values():
        if key == profile.name.lower() or key == profile.code.lower() or key in profile.aliases:
            return profile
    for profile in TRACKS.values():
        if any(alias in key for alias in profile.aliases if len(alias) >= 3):
            return profile
    # Oletuspalautus tuntemattomalle kotimaiselle radalle (Vermo-koordinaatit varalla)
    return TrackProfile(
        name=name_or_code.strip() or "Tuntematon rata",
        code=key[:2].upper() or "FI",
        city=name_or_code.strip() or "Suomi",
        latitude=60.2147,
        longitude=24.8414,
        aliases=(),
        auto_post_weights=DEFAULT_AUTO_WEIGHTS,
        volt_post_weights=DEFAULT_VOLT_WEIGHTS,
    )


def list_track_names() -> List[str]:
    """Palauta tunnetut suomalaiset raviradat aakkosjärjestyksessä."""
    return sorted(profile.name for profile in TRACKS.values())

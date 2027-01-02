"""Analyysi- ja pisteytysmoottori suomalaisiin ravilähtöihin."""

from __future__ import annotations

import math
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from models import (
    FactorDetail,
    HorseAnalysis,
    HorseEntry,
    KaksariPairAnalysis,
    PastStart,
    Race,
    RaceAnalysis,
    RaceCard,
    WeatherInfo,
)
from tracks import TrackProfile, resolve_track

WINTER_SHOE_MONTHS = {12, 1, 2}
WINTER_SEASON_MONTHS = {11, 12, 1, 2, 3}
SUMMER_SEASON_MONTHS = {5, 6, 7, 8, 9}

MODEL_WEIGHTS_PATH = Path(__file__).resolve().parent / "model_weights.json"
DEFAULT_FACTOR_WEIGHTS: Dict[str, float] = {
    "form": 1.0,
    "layoff": 1.0,
    "shoeing": 1.0,
    "home_driver": 1.0,
    "post_position": 1.0,
    "weather_season": 1.0,
}

BREED_LABELS: Dict[str, str] = {
    "coldblood": "Suomenhevoset",
    "warmblood": "Lämminveriset",
}

TIER_LABELS: Dict[str, str] = {
    "novice": "Aloittelijat",
    "mid": "Keskitaso",
    "experienced": "Kokeneet/Avoin",
}

NOVICE_WARNING_TEXT = "Aloittelijoiden lähtö – korkea epävarmuus"
NOVICE_BOMB_TITLE = "💣 Yllätys-Kaksari (pieni panos, iso kerroin)"
OFFICIAL_KAKSARI_TIERS: set[str] = {"strong", "neutral"}
_ARCHIVE_DRIVER_CACHE: Dict[str, Any] = {"mtime": -1.0, "stats": {}}


def is_official_kaksari_tier(tier_key: str) -> bool:
    """Palauta True vain tilastollisesti voitollisille virallisille Kaksari-sarjoille."""
    return tier_key in OFFICIAL_KAKSARI_TIERS


def _load_archive_driver_track_stats(archive_dir: Optional[Path] = None) -> Dict[Tuple[str, str], Tuple[int, int, int]]:
    """
    Laske ohjastajien ratakohtaiset saldot (startit, voitot, top3-sijat) kertyvästä
    race_archive/-arkistosta, koska Veikkauksen API ei lähetä driverTrackStarts-tietoa.
    """
    arch_dir = archive_dir or (Path(__file__).resolve().parent / "race_archive")
    if not arch_dir.is_dir():
        return {}
    files = sorted(arch_dir.glob("*.json"))
    if not files:
        return {}
    max_mtime = max(f.stat().st_mtime for f in files)
    if _ARCHIVE_DRIVER_CACHE["mtime"] == max_mtime and isinstance(_ARCHIVE_DRIVER_CACHE["stats"], dict):
        return _ARCHIVE_DRIVER_CACHE["stats"]

    counts: Dict[Tuple[str, str], list[int]] = {}
    for fp in files:
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        t_low = str(payload.get("track_name") or "").strip().lower()
        if not t_low:
            continue
        for race in payload.get("races") or []:
            out = race.get("outcome")
            if not isinstance(out, dict) or not out.get("placements"):
                continue
            placements = {str(k): int(v) for k, v in (out.get("placements") or {}).items() if str(k).isdigit()}
            for hr in race.get("runners") or []:
                if hr.get("scratched"):
                    continue
                d_name = str((hr.get("driver") or {}).get("name") or "").strip().lower()
                if not d_name:
                    continue
                pn = str(hr.get("program_number") or "")
                pos = placements.get(pn)
                rec = counts.setdefault((d_name, t_low), [0, 0, 0])
                rec[0] += 1
                if pos == 1:
                    rec[1] += 1
                if pos is not None and pos <= 3:
                    rec[2] += 1

    final_stats = {k: (v[0], v[1], v[2]) for k, v in counts.items()}
    _ARCHIVE_DRIVER_CACHE["mtime"] = max_mtime
    _ARCHIVE_DRIVER_CACHE["stats"] = final_stats
    return final_stats


def get_kaksari_recommendation_tier(breed_code: str, tier_code: str) -> Tuple[str, str]:
    """Palauta 365 pv backtest-tulosten mukainen Kaksarin suositustaso ja tyyliavain."""
    if tier_code == "experienced":
        return "⭐ Vahva pelikohde", "strong"
    if breed_code == "coldblood" and tier_code == "novice":
        return "💣 Yllätys-Kaksari (pieni panos)", "bomb"
    if breed_code == "warmblood" and tier_code == "mid":
        return "⚖️ Harkiten / Neutraali", "neutral"
    return "⚠️ Ohita Kaksari (käytä V-pelissä)", "skip"


def get_kaksari_anchor_min_pct(breed_code: str, tier_code: str) -> float:
    """Palauta segmenttikohtainen Kaksari-ankkuriraja: SH Kokeneet >= 35 %, muut >= 29 %."""
    if breed_code == "coldblood" and tier_code == "experienced":
        return 35.0
    return 29.0

# 365 pv segmenttianalyysin kärki aloittelevilla suomenhevosilla (min 10 starttia, Top-2 >= 27 % & voittoetu)
NOVICE_COLDBLOOD_SPECIALIST_DRIVERS: Dict[str, float] = {
    "teemu okkolin": 0.18,       # 50.0 % Top-2, 31.8 % Voitto (+21.9 %-yks. vs yleinen)
    "jani ruotsalainen": 0.16,   # 45.0 % Top-2, 30.0 % Voitto (+17.5 %-yks.)
    "hannu torvinen": 0.16,      # 46.9 % Top-2, 21.9 % Voitto (+7.8 %-yks.)
    "niko riekkinen": 0.16,      # 44.4 % Top-2, 22.2 % Voitto (+16.4 %-yks.)
    "ville koivisto": 0.15,      # 41.9 % Top-2, 19.4 % Voitto (+9.7 %-yks.)
    "henri bollström": 0.15,     # 40.0 % Top-2, 23.3 % Voitto (+12.8 %-yks.)
    "santtu raitala": 0.12,      # 37.5 % Top-2, 18.8 % Voitto
    "olli koivunen": 0.12,       # 38.9 % Top-2, 16.7 % Voitto
    "jere kiveinen": 0.12,       # 30.8 % Top-2, 15.4 % Voitto
    "tapio perttunen": 0.10,     # 35.5 % Top-2
    "ari moilanen": 0.10,        # 33.3 % Top-2, 19.4 % Voitto
    "tino keväänranta": 0.10,    # 26.9 % Top-2, 19.2 % Voitto
}

# Kotialueen radat spesialisteille (365 pv: kotialueella voitto-% +8.0 %-yks. suurempi kuin vieraissa)
NOVICE_COLDBLOOD_HOME_REGIONS: Dict[str, set[str]] = {
    "tuomas pakkanen": {"Kuopio", "Ylivieska", "Joensuu", "Mikkeli", "Kaustinen", "Kajaani", "Killeri"},
    "teemu okkolin": {"Jokimaa", "Kouvola", "Lappeenranta", "Mikkeli", "Vermo"},
    "hannu torvinen": {"Jokimaa", "Vermo", "Forssa", "Teivo", "Kouvola"},
    "jani ruotsalainen": {"Kuopio", "Joensuu", "Mikkeli", "Killeri", "Kajaani"},
    "niko riekkinen": {"Kuopio", "Joensuu", "Mikkeli", "Killeri", "Kajaani"},
    "ville koivisto": {"Seinäjoki", "Pori", "Teivo", "Forssa", "Metsämäki"},
    "henri bollström": {"Vermo", "Jokimaa", "Kouvola", "Forssa", "Teivo", "Killeri"},
    "jere kiveinen": {"Metsämäki", "Forssa", "Pori", "Teivo"},
    "santtu raitala": {"Oulu", "Ylivieska", "Kaustinen", "Seinäjoki", "Killeri"},
    "olli koivunen": {"Metsämäki", "Forssa", "Pori", "Teivo"},
    "tapio perttunen": {"Jokimaa", "Kouvola", "Mikkeli", "Lappeenranta", "Vermo"},
    "ari moilanen": {"Vermo", "Jokimaa", "Forssa", "Kouvola", "Teivo"},
    "tino keväänranta": {"Vermo", "Forssa", "Jokimaa", "Kouvola", "Teivo"},
}


def classify_race_segment(race_name: str) -> Tuple[str, str]:
    """Luokittele lähtö rodun (coldblood/warmblood) ja sarjatason (novice/mid/experienced) mukaan."""
    nml = (race_name or "").lower()
    breed = (
        "coldblood"
        if any(k in nml for k in ("kylmäver", "suomenhev", "kaltbl", "suomen cup", "kuningatar", "kunink"))
        else "warmblood"
    )

    m_max = re.search(r"enint(?:ään|\.)\s*([\d\s]+)\s*e\b", nml)
    max_eur = int(re.sub(r"\s+", "", m_max.group(1))) if m_max else None
    all_eur = [
        int(re.sub(r"\s+", "", x))
        for x in re.findall(r"(\d[\d\s]*)\s*e\b", nml)
        if re.sub(r"\s+", "", x).isdigit()
    ]
    m_p = re.search(r"\bp\.\s*([\d\s]+)\s*e\b", nml)
    base_eur = int(re.sub(r"\s+", "", m_p.group(1))) if m_p else None

    if any(k in nml for k in ("aloittel", "opetus", "koelähtö", "ensimm", "nuorten lähtö")):
        tier = "novice"
    elif max_eur is not None and max_eur <= 3500:
        tier = "novice"
    elif max_eur is None and base_eur is not None and base_eur <= 3500 and (max(all_eur) <= 5000 if all_eur else True):
        tier = "novice"
    elif max_eur is not None and max_eur <= 25000:
        tier = "mid"
    elif base_eur is not None and base_eur < 3000:
        tier = "mid"
    elif max_eur is None and all_eur and (
        max(all_eur) <= 25000 or (base_eur is not None and base_eur <= 15000 and max(all_eur) <= 35000)
    ):
        tier = "mid"
    elif (max_eur is not None and max_eur > 25000) or (all_eur and max(all_eur) > 25000) or any(
        k in nml
        for k in (
            "avoin",
            "divisioona",
            "kriterium",
            "derby",
            "mestaruus",
            "valio",
            "finlandia",
            "st leger",
            "villimieh",
            "tammatähti",
        )
    ):
        tier = "experienced"
    else:
        tier = "mid"

    return breed, tier


def get_segment_factor_weights(breed: str, tier: str) -> Dict[str, float]:
    """
    Palauta 365 pv segmenttianalyysiin perustuvat tekijäkertoimet:
    - Aloittelijoilla ohjastaja (r=+0.211) ja valmentajakommentit painavat selvästi enemmän kuin historia/tauot.
    - Suomenhevosilla lähtöradan painoa lasketaan (+0.064 vs LV +0.112) ja kuntoa/kuskia painotetaan.
    - Kokeneilla/keskitason lämminverisillä kengitys, perusvire ja lähtörata korostuvat.
    """
    if tier == "novice":
        return {
            "form": 0.85,
            "home_driver": 1.28,
            "shoeing": 0.72,
            "layoff": 0.65,
            "post_position": 0.82 if breed == "coldblood" else 1.00,
            "weather_season": 0.90,
            "comment": 1.35,
        }
    if breed == "coldblood":
        return {
            "form": 1.05,
            "home_driver": 1.08,
            "shoeing": 0.90,
            "layoff": 1.05,
            "post_position": 0.72,
            "weather_season": 1.05,
            "comment": 1.05,
        }
    return {
        "form": 1.06,
        "home_driver": 1.00,
        "shoeing": 1.12,
        "layoff": 1.00,
        "post_position": 1.12,
        "weather_season": 1.00,
        "comment": 1.00,
    }


def load_factor_weights(weights_path: Optional[Path] = None) -> Dict[str, float]:
    """Lue kalibroidut tekijäpainot model_weights.json-tiedostosta (turvarajat 0.50–2.00)."""
    weights = dict(DEFAULT_FACTOR_WEIGHTS)
    path = weights_path or MODEL_WEIGHTS_PATH
    if not path.is_file():
        return weights
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        raw = loaded.get("weights", loaded) if isinstance(loaded, dict) else {}
        if isinstance(raw, dict):
            for k in weights:
                if k in raw:
                    weights[k] = max(0.50, min(2.00, float(raw[k])))
    except Exception:
        pass
    return weights


def _parse_date(date_str: str) -> Optional[datetime]:
    try:
        return datetime.strptime(date_str[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def _adjusted_km_time(ps: PastStart) -> Optional[float]:
    """Suhteuta kilometriaika matkaan, lähtötapaan ja radan kuntoon (vertailukelpoiseksi 2100m auto hyvällä radalla)."""
    if ps.km_time_sec is None:
        return None
    adj = ps.km_time_sec
    # Pidemmät matkat ovat luonnostaan hitaampia, pikamatkat nopeampia
    adj -= (ps.distance_m - 2100) / 500.0 * 0.45
    # Volttilähtö on keskimäärin ~0.8 s/km hitaampi kuin autolähtö
    if ps.start_method == "volt":
        adj -= 0.80
    # Radan kunto vaikuttaa päivän vauhtitasoon
    if ps.track_condition == "raskas":
        adj -= 1.40
    elif ps.track_condition == "kostea":
        adj -= 0.55
    elif ps.track_condition == "talvirata":
        adj -= 0.75
    return adj


def _analyze_form(
    horse: HorseEntry,
    race_median_km: Optional[float],
) -> Tuple[FactorDetail, Optional[str]]:
    """Arvioi perusvire ja kunto viimeisten 3-5 startin, km-aikojen ja laukka-alttiuden perusteella."""
    recent = horse.past_starts[:5]
    if not recent:
        detail = FactorDetail(
            key="form",
            title="Perusvire ja kunto",
            score=-0.20,
            summary="Ei tuoreita tilastostartteja saatavilla.",
        )
        return detail, None

    weights = [1.0, 0.85, 0.70, 0.55, 0.40]
    place_score_sum = 0.0
    weight_sum = 0.0
    wins = 0
    top3 = 0
    gallops = 0
    adj_times: List[float] = []

    for idx, ps in enumerate(recent):
        w = weights[idx]
        weight_sum += w
        if ps.is_gallop:
            gallops += 1
        if ps.is_dq or ps.placement is None:
            pts = 0.05
        else:
            if ps.placement == 1:
                wins += 1
                top3 += 1
                pts = 1.0
            elif ps.placement == 2:
                top3 += 1
                pts = 0.78
            elif ps.placement == 3:
                top3 += 1
                pts = 0.62
            elif ps.placement <= 5:
                pts = 0.40
            else:
                pts = 0.18
        place_score_sum += pts * w

        adj = _adjusted_km_time(ps)
        if adj is not None:
            adj_times.append(adj)

    avg_place_score = place_score_sum / weight_sum if weight_sum > 0 else 0.35
    form_score = (avg_place_score - 0.45) * 1.78

    # Kilometriajan vertailu lähdön mediaanitasoon
    km_note = "ei km-aikoja"
    if adj_times and race_median_km is not None:
        best_or_avg_km = sum(sorted(adj_times)[:2]) / min(2, len(adj_times))
        km_diff = race_median_km - best_or_avg_km  # positiivinen = nopeampi kuin mediaani
        form_score += max(-0.45, min(0.55, km_diff * 0.22))
        km_note = f"suht. km-aika {best_or_avg_km - 60:.1f} ({km_diff:+.1f}s vs. lähtö)"

    gallop_rate = gallops / len(recent)
    latest_won = bool(recent[0].placement == 1)
    gallop_note = ""
    if gallop_rate >= 0.4:
        if latest_won:
            form_score -= 0.20
            gallop_note = " (tuore voitto keventää laukkarangaistusta -0.20)"
        else:
            form_score -= 0.40
    elif gallop_rate > 0:
        form_score -= 0.15 * gallop_rate

    recent_str = "-".join(
        ("x" if ps.is_gallop and ps.placement is None else ("hyl" if ps.is_dq else str(ps.placement or "-")))
        for ps in recent
    )
    summary = (
        f"Viim. {len(recent)} starttia: [{recent_str}] ({wins} voittoa, {top3} sijaa), "
        f"{km_note}, laukat {gallops}/{len(recent)}{gallop_note}."
    )
    signal = "vahva perusvire" if (top3 >= 2 and gallop_rate == 0 and form_score >= 0.28) else None
    return FactorDetail("form", "Perusvire ja kunto", round(form_score, 3), summary), signal


def _analyze_layoff(horse: HorseEntry, race_date: datetime) -> Tuple[FactorDetail, Optional[str]]:
    """Laske tauon pituus ja tarkista urahistoriasta aiemmat yli 30 pv tauolta paluut."""
    if not horse.past_starts:
        return FactorDetail("layoff", "Tauot ja paluuhistoria", -0.05, "Ei aiempia startteja."), None

    last_dt = _parse_date(horse.past_starts[0].date)
    if last_dt is None:
        return FactorDetail("layoff", "Tauot ja paluuhistoria", 0.0, "Edellisen startin päivämäärä puuttuu."), None

    days_since = max(0, (race_date - last_dt).days)
    if days_since <= 30:
        score = 0.04 if 7 <= days_since <= 21 else 0.01
        return (
            FactorDetail(
                "layoff",
                "Tauot ja paluuhistoria",
                score,
                f"Normaali starttiväli ({days_since} pv edellisestä startista).",
            ),
            None,
        )

    # Etsi kaikki > 30 pv tauolta paluut koko urahistoriasta
    # past_starts on aikajärjestyksessä uusimmasta vanhimpaan
    return_placements: List[Optional[int]] = []
    second_up_placements: List[Optional[int]] = []

    for i in range(len(horse.past_starts) - 1):
        curr_dt = _parse_date(horse.past_starts[i].date)
        prev_dt = _parse_date(horse.past_starts[i + 1].date)
        if curr_dt and prev_dt and (curr_dt - prev_dt).days > 30:
            return_placements.append(horse.past_starts[i].placement)
            if i > 0:
                second_up_placements.append(horse.past_starts[i - 1].placement)

    if not return_placements:
        score = -0.18 if days_since > 60 else -0.08
        return (
            FactorDetail(
                "layoff",
                "Tauot ja paluuhistoria",
                score,
                f"Tauko {days_since} pv; ei aiempaa dataa yli 30 pv tauolta paluista.",
            ),
            None,
        )

    n_ret = len(return_placements)
    ret_wins = sum(1 for p in return_placements if p == 1)
    ret_places = sum(1 for p in return_placements if p is not None and p <= 3)
    ret_win_pct = ret_wins / n_ret * 100.0
    ret_place_pct = ret_places / n_ret * 100.0

    # Arvioi "startti alle" -tarve vertaamalla 1. ja 2. startin sijoituksia tauon jälkeen
    valid_ret = [p if p is not None else 10 for p in return_placements]
    valid_sec = [p if p is not None else 10 for p in second_up_placements]
    needs_run = False
    if valid_sec and (sum(valid_ret) / len(valid_ret)) - (sum(valid_sec) / len(valid_sec)) >= 2.0 and ret_place_pct < 35.0:
        needs_run = True

    sample_scale = min(1.0, n_ret / 3.0)
    if ret_place_pct >= 50.0 or ret_win_pct >= 25.0:
        score = 0.28 * sample_scale
        signal = "hyvä tauolta paluu" if n_ret >= 2 else None
        verdict = "Palaa historiallisesti vahvasti suoraan tauolta"
    elif needs_run:
        score = -0.32 * sample_scale
        signal = None
        verdict = "Tarvitsee usein startin alle tauon jälkeen"
    else:
        score = -0.06 * sample_scale
        signal = None
        verdict = "Kohtalainen tauolta paluuhistoria"

    summary = (
        f"Tauko {days_since} pv. Aiemmat >30 pv paluut ({n_ret} kpl): "
        f"voitto-{ret_win_pct:.0f} %, sija-{ret_place_pct:.0f} %. {verdict}."
    )
    return FactorDetail("layoff", "Tauot ja paluuhistoria", round(score, 3), summary), signal


def _shoe_label(code: str) -> str:
    labels = {
        "CC": "kaikki kengät (CC)",
        "C/": "ilman takakenkiä (C/)",
        "/C": "ilman etukenkiä (/C)",
        "//": "ilman kenkiä (//)",
    }
    return labels.get(code, code)


def _analyze_shoeing_and_equipment(
    horse: HorseEntry,
    race_date: datetime,
) -> Tuple[FactorDetail, Optional[str]]:
    """Tunnista kengitys- ja varustemuutokset sekä huomioi Suomen talvikenkäpakko."""
    cur = horse.current_shoeing or "CC"
    prev = horse.prev_shoeing or cur
    in_winter_rule = race_date.month in WINTER_SHOE_MONTHS

    same_shoe_starts = [ps for ps in horse.past_starts if ps.shoeing == cur]
    shoe_wins = sum(1 for ps in same_shoe_starts if ps.placement == 1)
    shoe_places = sum(1 for ps in same_shoe_starts if ps.placement is not None and ps.placement <= 3)
    shoe_rate_str = (
        f"{shoe_wins}v / {shoe_places}s ({len(same_shoe_starts)} st.)"
        if same_shoe_starts
        else "ei aiempaa tilastoa"
    )

    removed_shoes = prev.count("C") - cur.count("C")
    added_eq = [eq for eq in horse.current_equipment if eq not in horse.prev_equipment]

    score = 0.0
    notes: List[str] = [f"Kengitys: {_shoe_label(cur)} (edellinen: {_shoe_label(prev)})"]
    signal: Optional[str] = None

    shoe_sample_scale = min(1.0, len(same_shoe_starts) / 3.0) if same_shoe_starts else 0.0
    if removed_shoes > 0:
        if in_winter_rule:
            notes.append(
                "HUOM: Talvikenkäpakko (joulu–helmikuu) rajoittaa kengittä ajoa Suomessa; tarkista radan poikkeuslupa"
            )
            score += 0.06
        else:
            bonus = 0.28 if cur == "//" else 0.18
            if same_shoe_starts and (shoe_places / len(same_shoe_starts)) >= 0.45:
                bonus += 0.14 * shoe_sample_scale
            score += bonus
            signal = "kengät pois"
            notes.append(f"Kenkiä kevennetään (+), aiempi saldo tällä balanssilla {shoe_rate_str}")
    elif removed_shoes < 0:
        score -= 0.10
        notes.append(f"Kenkiä lisätään (-), saldo tällä balanssilla {shoe_rate_str}")
    else:
        if same_shoe_starts and (shoe_places / len(same_shoe_starts)) >= 0.45 and len(same_shoe_starts) >= 2:
            score += 0.08 * shoe_sample_scale
        notes.append(f"Sama kengitys kuin viimeksi, saldo {shoe_rate_str}")

    if in_winter_rule and cur == "CC" and removed_shoes == 0:
        notes.append("Talvikenkäpakko voimassa (CC pakollinen)")

    if added_eq:
        score += 0.06
        if signal is None:
            signal = "varustemuutos"
        notes.append(f"Uudet varusteet: {', '.join(added_eq)}")

    return FactorDetail("shoeing", "Kengitys ja varusteet", round(score, 3), ". ".join(notes) + "."), signal


def _analyze_home_and_driver(
    horse: HorseEntry,
    track: TrackProfile,
) -> Tuple[FactorDetail, List[str]]:
    """Arvioi kotirataetu sekä ohjastajan ratakohtainen tilasto vs. yleinen taso."""
    home_profile = resolve_track(horse.home_track)
    is_home = home_profile.name.lower() == track.name.lower()

    d = horse.driver
    overall_w = d.overall_win_pct
    has_track_sample = d.track_starts >= 10
    track_w = d.track_win_pct if has_track_sample else overall_w
    track_p = d.track_place_pct if has_track_sample else d.overall_place_pct
    delta_w = (track_w - overall_w) if has_track_sample else 0.0

    score = 0.0
    signals: List[str] = []

    # 365 pv otannassa pelkkä kotirataetu toi 16.3 % Top-2 (-2.9 %-yks. alle perustason),
    # joten kotirataetu-bonus pidetään nollassa (0.00) ja pääpaino pidetään ohjastajan tasossa.

    # Kuskin peruslaatu + mahdollinen ratakohtainen poikkeama (kun arkisto/data >= 10 starttia)
    score += max(-0.20, min(0.35, (track_w - 11.0) * 0.025))
    if d.track_starts >= 15 and delta_w >= 2.0:
        score += min(0.22, delta_w * 0.035)
        signals.append("kuskin ratakohtainen etu")
    elif has_track_sample and track_w >= 18.0 and d.track_starts >= 20:
        signals.append("huippuohjastaja radalla")

    home_txt = f"Kotirata ({track.name}, ei pitkää kuljetusta)" if is_home else f"Vierailija (kotirata {home_profile.name})"
    if has_track_sample:
        drv_txt = (
            f"Ohjastaja {d.name}: radalla {track_w:.1f} % voitto / {track_p:.1f} % sija "
            f"({d.track_starts} st., ero yleiseen {delta_w:+.1f} %-yks., yleinen voitto-{overall_w:.1f} %)."
        )
    else:
        drv_txt = (
            f"Ohjastaja {d.name}: yleinen voitto-{overall_w:.1f} % / sija-{d.overall_place_pct:.1f} % "
            f"({d.overall_starts} st.)."
        )
    summary = f"{home_txt}. {drv_txt}"
    return FactorDetail("home_driver", "Kotirata ja ohjastaja", round(score, 3), summary), signals


def _effective_post_position(horse: HorseEntry, race: Race) -> Tuple[int, int]:
    """
    Laske efektiivinen lähtörata huomioiden sisäradan poisjäännit.

    - Autolähdössä samalla rivillä (1-8 tai 9-12) olevat sisemmät poisjäännit siirtävät ulompia
      hevosia pykälän lähemmäs sisärataa.
    - Volttilähdössä saman paalun/takamatkan sisemmät poisjäännit avaavat sujuvamman kiihdytyslinjan.
    """
    post = horse.post_position
    if race.start_method == "auto":
        row_min = 1 if post <= 8 else 9
        row_max = 8 if post <= 8 else 16
        inner_scratched = sum(
            1
            for r in race.runners
            if r.scratched and row_min <= r.post_position < post <= row_max
        )
        return max(row_min, post - inner_scratched), inner_scratched

    inner_scratched = sum(
        1
        for r in race.runners
        if r.scratched and r.handicap_m == horse.handicap_m and r.post_position < post
    )
    return max(1, post - inner_scratched), inner_scratched


def _analyze_post_and_start_method(
    horse: HorseEntry,
    race: Race,
    track: TrackProfile,
) -> Tuple[FactorDetail, Optional[str]]:
    """Käsittele autolähtö ja tasoitusajo erikseen ratakohtaisilla lähtöratapainoilla ja laukka-%:lla."""
    post = horse.post_position
    eff_post, inner_scratched = _effective_post_position(horse, race)

    if race.start_method == "auto":
        orig_weight = track.auto_post_weights.get(post, 0.90)
        weight = track.auto_post_weights.get(eff_post, 0.90)
        score = (weight - 1.0) * 2.2
        if inner_scratched > 0 and weight > orig_weight:
            score += 0.04
        method_label = "Autolähtö"
        lane_note = (
            "edullinen sisä-/keskirata"
            if weight >= 1.06
            else ("ulkona/takarivissä" if weight <= 0.92 else "neutraali lähtörata")
        )
        shift_note = (
            f" → efektiivinen rata {eff_post} (sisäradan poisjäänti siirtää lähemmäs sisärataa)"
            if eff_post < post
            else ""
        )
        signal = "lähtörataetu" if weight >= 1.10 else None
        summary = f"{method_label}, rata {post}{shift_note} ({lane_note}, ratakerroin {weight:.2f})."
        return FactorDetail("post_position", "Lähtörata ja lähtötapa", round(score, 3), summary), signal

    # Volttilähtö / tasoitusajo
    orig_weight = track.volt_post_weights.get(post, 0.92)
    weight = track.volt_post_weights.get(eff_post, 0.92)
    # Volttilähdössä sisäradan poisjäänti helpottaa kiihdytystä hieman, vaikka numero säilyy
    effective_weight = (orig_weight + weight) / 2.0 if inner_scratched > 0 else orig_weight
    score = (effective_weight - 1.0) * 2.1
    if inner_scratched > 0:
        score += 0.04 * min(2, inner_scratched)
    juoksurata_note = " (juoksurata)" if post in {1, 6, 7} else ""

    # Takamatkan vaikutus (20m, 40m, 60m)
    if horse.handicap_m > 0:
        score -= (horse.handicap_m / 20.0) * 0.14

    # Hevosen laukka-% volttilähdöissä (Bayesilainen vaimennus kun volt_starts < 3)
    volt_starts = [ps for ps in horse.past_starts if ps.start_method == "volt"]
    volt_gallops = sum(1 for ps in volt_starts if ps.is_gallop)
    volt_gallop_pct = (volt_gallops / len(volt_starts) * 100.0) if volt_starts else 0.0
    volt_scale = min(1.0, len(volt_starts) / 3.0) if volt_starts else 0.0
    if volt_starts and volt_gallop_pct >= 30.0:
        score -= 0.30 * volt_scale
    elif volt_starts and volt_gallop_pct > 0:
        score -= 0.10 * volt_scale

    signal = "juoksurataetu voltissa" if (post in {1, 6, 7} and horse.handicap_m == 0 and volt_gallop_pct < 20.0) else None
    handicap_str = f", takamatka +{horse.handicap_m} m" if horse.handicap_m > 0 else ", paalulta"
    shift_note = (
        f" (sisäradan poisjäänti {inner_scratched} kpl siirtää lähtölinjaa sisemmäksi)"
        if inner_scratched > 0
        else ""
    )
    summary = (
        f"Volttilähtö, rata {post}{juoksurata_note}{handicap_str}{shift_note} (ratakerroin {effective_weight:.2f}). "
        f"Laukka-% voltissa: {volt_gallop_pct:.0f} % ({volt_gallops}/{len(volt_starts)})."
    )
    return FactorDetail("post_position", "Lähtörata ja lähtötapa", round(score, 3), summary), signal


def _analyze_weather_and_season(
    horse: HorseEntry,
    weather: WeatherInfo,
    race_date: datetime,
) -> Tuple[FactorDetail, Optional[str]]:
    """Huomioi raskaan/kostean radan vaikutus sekä hevosen vuodenaikaprofiili."""
    score = 0.0
    signal: Optional[str] = None
    notes: List[str] = []

    # 1. Radan kunto / raskas keli
    heavy_starts = [ps for ps in horse.past_starts if ps.track_condition in {"raskas", "kostea"}]
    heavy_places = sum(1 for ps in heavy_starts if ps.placement is not None and ps.placement <= 3)

    if weather.track_condition in {"raskas", "kostea"}:
        if heavy_starts:
            heavy_scale = min(1.0, len(heavy_starts) / 3.0)
            heavy_place_pct = heavy_places / len(heavy_starts) * 100.0
            if heavy_place_pct >= 50.0:
                score += 0.24 * heavy_scale
                if len(heavy_starts) >= 2:
                    signal = "raskaan kelin erikoisosaaja"
                notes.append(f"Menestyy raskaalla/kostealla radalla ({heavy_places}/{len(heavy_starts)} sijaa)")
            elif heavy_place_pct < 20.0 and len(heavy_starts) >= 2:
                score -= 0.18 * heavy_scale
                notes.append(f"Heikko tilasto raskaalta radalta ({heavy_places}/{len(heavy_starts)} sijaa)")
            else:
                notes.append(f"Kohtalainen raskaalla radalla ({heavy_places}/{len(heavy_starts)} sijaa)")
        else:
            notes.append(f"Rata {weather.track_condition}, ei aiempaa dataa raskaalta radalta")
    else:
        notes.append(f"Rata {weather.track_condition} ({weather.temp_c:.1f} °C)")

    # 2. Vuodenaikaprofiili (talvihevonen vs. kesähevonen)
    winter_starts: List[PastStart] = []
    summer_starts: List[PastStart] = []
    for ps in horse.past_starts:
        dt = _parse_date(ps.date)
        if dt is None:
            continue
        if dt.month in WINTER_SEASON_MONTHS or ps.track_condition == "talvirata":
            winter_starts.append(ps)
        elif dt.month in SUMMER_SEASON_MONTHS:
            summer_starts.append(ps)

    w_pct = (
        sum(1 for ps in winter_starts if ps.placement is not None and ps.placement <= 3) / len(winter_starts) * 100.0
        if winter_starts
        else None
    )
    s_pct = (
        sum(1 for ps in summer_starts if ps.placement is not None and ps.placement <= 3) / len(summer_starts) * 100.0
        if summer_starts
        else None
    )

    is_winter_now = race_date.month in WINTER_SEASON_MONTHS
    is_summer_now = race_date.month in SUMMER_SEASON_MONTHS

    if w_pct is not None and s_pct is not None:
        season_scale = min(1.0, min(len(winter_starts), len(summer_starts)) / 3.0)
        if w_pct - s_pct >= 20.0:
            profile_label = "Talvihevonen"
            if is_winter_now:
                score += 0.16 * season_scale
                if len(winter_starts) >= 2:
                    signal = signal or "talvihevonen talvikelissä"
        elif s_pct - w_pct >= 20.0:
            profile_label = "Kesähevonen"
            if is_summer_now:
                score += 0.14 * season_scale
                if len(summer_starts) >= 2:
                    signal = signal or "kesähevonen kesäkaudella"
            elif is_winter_now:
                score -= 0.10 * season_scale
        else:
            profile_label = "Tasainen ympäri vuoden"
        notes.append(f"Vuodenaikaprofiili: {profile_label} (talvi sija-{w_pct:.0f} % vs. kesä sija-{s_pct:.0f} %)")
    elif is_winter_now and w_pct is not None and w_pct >= 50.0 and len(winter_starts) >= 2:
        score += 0.14 * min(1.0, len(winter_starts) / 3.0)
        signal = signal or "vahva talvirekordi"
        notes.append(f"Vahva talvikausi (sija-{w_pct:.0f} %, {len(winter_starts)} st.)")
    else:
        notes.append("Vuodenaikaprofiili: neutraali")

    return FactorDetail("weather_season", "Sää ja vuodenaika", round(score, 3), ". ".join(notes) + "."), signal


def _softmax_percentages(scores: List[float], temperature: float = 0.84) -> List[float]:
    """Muunna raakapisteet todennäköisyysprosenteiksi (summa = 100.0 %)."""
    if not scores:
        return []
    max_s = max(scores)
    exps = [math.exp((s - max_s) / temperature) for s in scores]
    total = sum(exps)
    raw_pcts = [e / total * 100.0 for e in exps]
    rounded = [round(p, 1) for p in raw_pcts]
    diff = round(100.0 - sum(rounded), 1)
    if diff != 0.0 and rounded:
        top_idx = max(range(len(rounded)), key=lambda i: rounded[i])
        rounded[top_idx] = round(rounded[top_idx] + diff, 1)
    return rounded


def _runner_market_pct(h: HorseAnalysis) -> float:
    if h.toto_pool_pct is not None and h.toto_pool_pct > 0:
        return h.toto_pool_pct
    if h.betting_share_pct > 0:
        return h.betting_share_pct
    if h.win_odds and h.win_odds > 0:
        return 100.0 / h.win_odds
    return 50.0


def compute_kaksari_value_picks(
    analyses: List[HorseAnalysis],
    market_odds_map: Optional[Dict[str, float]] = None,
    min_prob_pct: float = 10.0,
    max_odds_limit: float = 10.0,
    min_ev: float = 1.10,
    max_picks: int = 2,
    anchor_min_pct: float = 29.0,
    novice_bomb_mode: bool = False,
    bomb_max_bet_pct: float = 12.0,
) -> List[KaksariPairAnalysis]:
    """
    Laske Harvillen kaavalla Kaksari-parien (i, j) todennäköisyydet ja kerroinrajat
    vain mukana oleville hevosille, ja suodata parhaat parit:
    - Vakiosarjoissa: Ankkuri + Haastaja (ankkuri >= 29 %, P >= 10 %, EV >= 1.10, max 2)
    - Aloittelijalähdöissä (novice_bomb_mode): Yllätys-Kaksari Y1
      (ei ankkurivaatimusta, väh. toinen alipelattu < 12 %, ravivarma <= 25 % laukka,
      segmenttietu mukana, P >= 2.0 %, EV >= 1.60, max 2).
    """
    active = [h for h in analyses if not h.scratched and h.forecast_pct > 0]
    total_pct = sum(h.forecast_pct for h in active)
    if len(active) < 2 or total_pct <= 0:
        return []

    eff_min_prob = 2.0 if (novice_bomb_mode and min_prob_pct == 10.0) else min_prob_pct
    eff_max_limit = 200.0 if (novice_bomb_mode and max_odds_limit == 10.0) else max_odds_limit
    eff_min_ev = 1.60 if (novice_bomb_mode and min_ev == 1.10) else min_ev

    odds_map = market_odds_map or {}
    picks: List[KaksariPairAnalysis] = []

    for idx_a in range(len(active)):
        ha = active[idx_a]
        if novice_bomb_mode and ha.gallop_rate > 0.25:
            continue
        pa = ha.forecast_pct / total_pct
        if pa <= 0 or pa >= 1.0:
            continue
        mkt_a = _runner_market_pct(ha)
        for idx_b in range(idx_a + 1, len(active)):
            hb = active[idx_b]
            if novice_bomb_mode and hb.gallop_rate > 0.25:
                continue
            pb = hb.forecast_pct / total_pct
            if pb <= 0 or pb >= 1.0:
                continue

            if novice_bomb_mode:
                mkt_b = _runner_market_pct(hb)
                if mkt_a >= bomb_max_bet_pct and mkt_b >= bomb_max_bet_pct:
                    continue
                if not (ha.has_novice_segment_edge or hb.has_novice_segment_edge):
                    continue
            else:
                if max(pa * 100.0, pb * 100.0) < anchor_min_pct:
                    continue

            # Harvillen kaava: P(i, j) = P(i)*(P(j)/(1-P(i))) + P(j)*(P(i)/(1-P(j)))
            p_ij = pa * (pb / (1.0 - pa)) + pb * (pa / (1.0 - pb))
            if p_ij <= 0:
                continue

            prob_pct = p_ij * 100.0
            odds_limit = 1.0 / p_ij
            if prob_pct < eff_min_prob or odds_limit > eff_max_limit:
                continue

            r1, r2 = sorted((ha.program_number, hb.program_number))
            n1, n2 = (ha.horse_name, hb.horse_name) if ha.program_number == r1 else (hb.horse_name, ha.horse_name)
            market_odds = odds_map.get(f"{r1}-{r2}") or odds_map.get(f"{r2}-{r1}")
            if not market_odds or market_odds <= 0:
                continue

            ev = market_odds / odds_limit
            if ev < eff_min_ev:
                continue

            edge_pct = (ev - 1.0) * 100.0
            picks.append(
                KaksariPairAnalysis(
                    runner1=r1,
                    runner2=r2,
                    name1=n1,
                    name2=n2,
                    prob_pct=round(prob_pct, 1),
                    odds_limit=round(odds_limit, 2),
                    market_odds=round(market_odds, 2),
                    expected_value=round(ev, 3),
                    edge_pct=round(edge_pct, 0),
                )
            )

    picks.sort(key=lambda p: p.expected_value or 0.0, reverse=True)
    return picks[:max_picks]


def analyze_race(
    race: Race,
    race_card: RaceCard,
    comment_map: Optional[Dict[Tuple[int, int], Any]] = None,
    trainer_records: Optional[List[Dict[str, Any]]] = None,
    factor_weights: Optional[Dict[str, float]] = None,
) -> RaceAnalysis:
    """Analysoi kaikki yhden lähdön hevoset ja laske Ennuste-%."""
    from trainer_tracker import compute_broadcast_multiplier, compute_trainer_reliability

    active_weights = factor_weights if factor_weights is not None else load_factor_weights()
    breed_code, tier_code = classify_race_segment(race.name)
    segment_weights = get_segment_factor_weights(breed_code, tier_code)
    track = resolve_track(race_card.track_name)
    race_date = _parse_date(race_card.date_str) or datetime.now()
    archive_driver_stats = _load_archive_driver_track_stats()

    # Laske lähdön suhteutettu mediaanikilometriaika vertailupohjaksi
    horse_adj_kms: List[float] = []
    for h in race.runners:
        if h.scratched:
            continue
        kms = [km for ps in h.past_starts[:5] if (km := _adjusted_km_time(ps)) is not None]
        if kms:
            horse_adj_kms.append(sum(sorted(kms)[:2]) / min(2, len(kms)))
    horse_adj_kms.sort()
    median_km = horse_adj_kms[len(horse_adj_kms) // 2] if horse_adj_kms else None

    active_analyses: List[HorseAnalysis] = []
    scratched_analyses: List[HorseAnalysis] = []

    for horse in race.runners:
        if horse.scratched:
            scratched_analyses.append(
                HorseAnalysis(
                    race_number=race.race_number,
                    program_number=horse.program_number,
                    horse_name=horse.name,
                    driver_name=horse.driver.name,
                    post_position=horse.post_position,
                    distance_m=horse.distance_m,
                    handicap_m=horse.handicap_m,
                    betting_share_pct=0.0,
                    win_odds=None,
                    raw_score=-99.0,
                    forecast_pct=0.0,
                    scratched=True,
                )
            )
            continue

        f_form, s_form = _analyze_form(horse, median_km)
        f_layoff, s_layoff = _analyze_layoff(horse, race_date)
        f_shoe, s_shoe = _analyze_shoeing_and_equipment(horse, race_date)
        eff_horse = horse
        if horse.driver.track_starts == 0 and archive_driver_stats:
            drv_k = (re.sub(r"\s+", " ", (horse.driver.name or "").strip().lower()), track.name.lower())
            arch_vals = archive_driver_stats.get(drv_k)
            if arch_vals and arch_vals[0] >= 10:
                from dataclasses import replace as _dc_replace
                eff_driver = _dc_replace(
                    horse.driver,
                    track_starts=arch_vals[0],
                    track_wins=arch_vals[1],
                    track_places=arch_vals[2],
                )
                eff_horse = _dc_replace(horse, driver=eff_driver)
        f_home_drv, s_home_drv = _analyze_home_and_driver(eff_horse, track)
        f_post, s_post = _analyze_post_and_start_method(horse, race, track)
        f_weather, s_weather = _analyze_weather_and_season(horse, race_card.weather, race_date)

        factors = {
            "form": f_form,
            "layoff": f_layoff,
            "shoeing": f_shoe,
            "home_driver": f_home_drv,
            "post_position": f_post,
            "weather_season": f_weather,
        }

        signals: List[str] = []
        for s in (s_form, s_layoff, s_shoe, s_post, s_weather):
            if s:
                signals.append(s)
        signals.extend(s_home_drv)

        trainer_name = horse.trainer or horse.driver.name
        ca = (comment_map or {}).get((race.race_number, horse.program_number))
        rel = compute_trainer_reliability(trainer_records or [], ca.trainer_name if ca else trainer_name)
        b_mult, b_cat = compute_broadcast_multiplier(rel)
        comment_summary = ""
        comment_score: Optional[int] = None

        if ca is not None:
            comment_summary = ca.summary
            comment_score = ca.score
            base_map = {-2: -0.28, -1: -0.10, 0: 0.0, 1: 0.14, 2: 0.30}
            base_impact = base_map.get(ca.score, 0.0)
            if ca.score > 0:
                c_factor_score = round(base_impact * rel.reliability_multiplier, 3)
            else:
                c_factor_score = round(base_impact, 3)

            # Piilevä juoksunkulkusignaali (+0.12..+0.18 tai -0.12..-0.18) vihje-/juoksuselostuksesta
            run_sig = getattr(ca, "running_signal", "")
            run_imp = getattr(ca, "running_impact", None)
            run_note = ""
            if run_sig == "positive" and run_imp is not None:
                bounded_pos = max(0.12, min(0.18, float(run_imp)))
                c_factor_score = round(max(c_factor_score, bounded_pos), 3)
                signals.append("piilevä juoksunkulkusignaali")
                run_note = f"; juoksukulkubonus +{bounded_pos:.2f}"
            elif run_sig == "negative" and run_imp is not None:
                bounded_neg = min(-0.12, max(-0.18, float(run_imp)))
                c_factor_score = round(min(c_factor_score, bounded_neg), 3) if c_factor_score < -0.18 else round(bounded_neg, 3)
                run_note = f"; juoksukulkumiinus {bounded_neg:.2f}"

            rel_txt = rel.format_badge_text()
            factors["comment"] = FactorDetail(
                "comment",
                "Vihje/Juoksu & Tallikommentti",
                c_factor_score,
                f"{ca.summary} (Arvio: {ca.score:+d}{run_note}; {ca.trainer_name}: {rel_txt}).",
            )
            if ca.score == 2 and rel.is_reliable:
                signals.append("luotettavan valmentajan +2 kuntoarvio")
            elif ca.score == 2 and rel.positive_calls == 0:
                signals.append("vahva +2 tallikommentti")

        for f_key, f_obj in factors.items():
            combined_mult = active_weights.get(f_key, 1.0) * segment_weights.get(f_key, 1.0)
            if combined_mult != 1.0:
                f_obj.score = round(f_obj.score * combined_mult, 3)

        # Aloittelevien suomenhevosten & aloittelijalähtöjen lisäsäädöt (365 pv syväanalyysi)
        recent_starts = horse.past_starts[:5]
        gallop_cnt = sum(1 for ps in recent_starts if ps.is_gallop)
        gallop_rate = (gallop_cnt / len(recent_starts)) if recent_starts else 0.0
        drv_norm = re.sub(r"\s+", " ", (horse.driver.name or "").strip().lower())
        sh_spec_bonus = NOVICE_COLDBLOOD_SPECIALIST_DRIVERS.get(drv_norm, 0.0) if (tier_code == "novice" and breed_code == "coldblood") else 0.0
        sh_home_region_bonus = (
            0.06
            if (
                tier_code == "novice"
                and breed_code == "coldblood"
                and track.name in NOVICE_COLDBLOOD_HOME_REGIONS.get(drv_norm, set())
            )
            else 0.0
        )

        if tier_code == "novice":
            if sh_spec_bonus > 0:
                f_home_drv.score = round(f_home_drv.score + sh_spec_bonus, 3)
                f_home_drv.summary += f" SH-aloittelijaspesialisti ({sh_spec_bonus:+.2f})."
                signals.append("SH-aloittelijaspesialisti")
            elif f_home_drv.score >= 0.12:
                f_home_drv.score = round(f_home_drv.score + 0.05, 3)

            if sh_home_region_bonus > 0:
                f_home_drv.score = round(f_home_drv.score + sh_home_region_bonus, 3)
                f_home_drv.summary += f" Kotialueen etu ({track.name}, {sh_home_region_bonus:+.2f})."

            has_api_km = any(ps.km_time_sec is not None for ps in recent_starts)
            if breed_code == "coldblood":
                if recent_starts and gallop_cnt == 0 and has_api_km:
                    f_form.score = round(f_form.score + 0.14, 3)
                    f_form.summary += " Puhdas ravaaja (0 % laukka API-historiassa, +0.14)."
                    signals.append("puhdas ravaaja")
                elif not horse.past_starts:
                    f_form.score = round(f_form.score + 0.14, 3)
                    f_form.summary += " Debyytti/koelähtö: SH-debytanttien voittotaso korkea (+0.14)."

            if horse.trainer.strip() and re.sub(r"\s+", " ", horse.trainer.strip().lower()) != drv_norm:
                f_home_drv.score = round(f_home_drv.score + 0.04, 3)
                f_home_drv.summary += " Lainakuskietu aloittelijassa (+0.04)."

        has_novice_edge = (
            f_home_drv.score > 0.05
            or sh_spec_bonus > 0
            or sh_home_region_bonus > 0
            or (comment_score is not None and comment_score >= 1)
        )
        raw_score = sum(f.score for f in factors.values())

        active_analyses.append(
            HorseAnalysis(
                race_number=race.race_number,
                program_number=horse.program_number,
                horse_name=horse.name,
                driver_name=horse.driver.name,
                post_position=horse.post_position,
                distance_m=horse.distance_m,
                handicap_m=horse.handicap_m,
                betting_share_pct=horse.betting_share_pct,
                win_odds=horse.win_odds,
                raw_score=round(raw_score, 3),
                forecast_pct=0.0,
                scratched=False,
                toto_pool_name=horse.toto_pool_name,
                toto_pool_pct=horse.toto_pool_pct,
                trainer_name=trainer_name,
                comment_summary=comment_summary,
                comment_score=comment_score,
                trainer_reliability_text=rel.format_badge_text(),
                trainer_is_reliable=rel.is_reliable,
                trainer_broadcast_multiplier=b_mult,
                trainer_category=b_cat,
                factors=factors,
                positive_signals=signals,
                gallop_rate=round(gallop_rate, 3),
                has_novice_segment_edge=has_novice_edge,
            )
        )

    pcts = _softmax_percentages([a.raw_score for a in active_analyses])
    for analysis, pct in zip(active_analyses, pcts):
        analysis.forecast_pct = pct

    combined = sorted(active_analyses + scratched_analyses, key=lambda a: a.program_number)
    is_novice = tier_code == "novice"
    kak_tier_label, kak_tier_key = get_kaksari_recommendation_tier(breed_code, tier_code)
    eff_anchor_min = get_kaksari_anchor_min_pct(breed_code, tier_code)
    kaksari_picks = compute_kaksari_value_picks(
        combined,
        race.kaksari_odds,
        anchor_min_pct=eff_anchor_min,
        novice_bomb_mode=is_novice,
    )
    return RaceAnalysis(
        race=race,
        analyses=combined,
        kaksari_value_picks=kaksari_picks,
        segment_breed=BREED_LABELS.get(breed_code, ""),
        segment_tier=TIER_LABELS.get(tier_code, ""),
        is_novice_race=is_novice,
        uncertainty_warning=NOVICE_WARNING_TEXT if is_novice else "",
        kaksari_tier_label=kak_tier_label,
        kaksari_tier_key=kak_tier_key,
    )


def analyze_race_card(
    race_card: RaceCard,
    comment_map: Optional[Dict[Tuple[int, int], Any]] = None,
    trainer_records: Optional[List[Dict[str, Any]]] = None,
) -> List[RaceAnalysis]:
    """Analysoi kaikki ravipäivän lähdöt."""
    return [
        analyze_race(race, race_card, comment_map=comment_map, trainer_records=trainer_records)
        for race in race_card.races
    ]

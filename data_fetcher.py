"""Datan haku Veikkauksen Toto-rajapinnasta, Open-Meteo-sääpalvelusta sekä demo/JSON-lähteistä."""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover - toimii myös ilman kolmannen osapuolen paketteja
    requests = None

from models import (
    DriverStats,
    HorseEntry,
    PastStart,
    Race,
    RaceCard,
    WeatherInfo,
)
from tracks import TrackProfile, resolve_track

logger = logging.getLogger(__name__)

VEIKKAUS_BASE = "https://www.veikkaus.fi/api/toto-info/v1"
VEIKKAUS_TIPS_BASE = "https://cproxy.vlfi.veikkaus.fi/content/fi/toto/tips/date"
OPEN_METEO_BASE = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE_BASE = "https://archive-api.open-meteo.com/v1/archive"

DEFAULT_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Raviavustaja/1.0 (+https://github.com/raviavustaja)",
    "X-ESA-API-Key": "ROBOT",
}

WMO_LABELS_FI: Dict[int, str] = {
    0: "Selkeää",
    1: "Melko selkeää",
    2: "Puolipilvistä",
    3: "Pilvistä",
    45: "Sumua",
    48: "Huurteista sumua",
    51: "Heikkoa tihkusadetta",
    53: "Tihkusadetta",
    55: "Tiheää tihkusadetta",
    61: "Heikkoa vesisadetta",
    63: "Vesisadetta",
    65: "Voimakasta vesisadetta",
    66: "Jäätävää sadetta",
    67: "Voimakasta jäätävää sadetta",
    71: "Heikkoa lumisadetta",
    73: "Lumisadetta",
    75: "Voimakasta lumisadetta",
    77: "Lumijyväsiä",
    80: "Heikkoja sadekuuroja",
    81: "Sadekuuroja",
    82: "Rankkoja sadekuuroja",
    85: "Lumikuuroja",
    86: "Voimakkaita lumikuuroja",
    95: "Ukkosta",
}


def estimate_track_condition(
    temp_c: float,
    temp_24h_avg_c: float,
    precip_24h_mm: float,
    forecast_precip_mm: float,
) -> str:
    """Arvioi raviradan kunnon lämpötilan ja sademäärän perusteella."""
    if temp_c <= -2.0 and temp_24h_avg_c <= -1.0:
        return "talvirata"
    if precip_24h_mm >= 10.0 or (precip_24h_mm >= 5.0 and forecast_precip_mm >= 2.0):
        return "raskas"
    if precip_24h_mm >= 2.0 or forecast_precip_mm >= 1.5:
        return "kostea"
    return "hyvä"


def fetch_weather(
    track_name: str,
    target_date: Optional[str] = None,
    timeout_sec: float = 10.0,
) -> WeatherInfo:
    """Hae raviradan ajantasainen tai historiallinen sääennuste ja edellisen 24 h sademäärä Open-Meteo API:sta."""
    track: TrackProfile = resolve_track(track_name)
    ref_day_str = target_date or date.today().isoformat()
    try:
        ref_day = datetime.strptime(ref_day_str, "%Y-%m-%d").date()
    except ValueError:
        ref_day = date.today()

    days_ago = (date.today() - ref_day).days
    if days_ago > 2:
        # Käytetään historiallisille päiville Open-Meteo Archive API:a
        start_d = (ref_day - timedelta(days=1)).isoformat()
        end_d = ref_day.isoformat()
        endpoint = OPEN_METEO_ARCHIVE_BASE
        params = {
            "latitude": track.latitude,
            "longitude": track.longitude,
            "start_date": start_d,
            "end_date": end_d,
            "hourly": "temperature_2m,precipitation,rain,snowfall,wind_speed_10m,weather_code",
            "wind_speed_unit": "ms",
            "timezone": "Europe/Helsinki",
        }
    else:
        endpoint = OPEN_METEO_BASE
        params = {
            "latitude": track.latitude,
            "longitude": track.longitude,
            "hourly": "temperature_2m,precipitation,rain,snowfall,wind_speed_10m,weather_code",
            "wind_speed_unit": "ms",
            "past_days": 1,
            "forecast_days": 2,
            "timezone": "Europe/Helsinki",
        }

    try:
        if requests is not None:
            resp = requests.get(endpoint, params=params, timeout=timeout_sec)
            resp.raise_for_status()
            payload = resp.json()
        else:
            qs = urllib.parse.urlencode(params)
            req = urllib.request.Request(f"{endpoint}?{qs}", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        return _parse_open_meteo(track, payload, ref_day_str)
    except Exception as exc:
        logger.warning("Säähaun virhe radalle %s (%s). Käytetään oletusarviota.", track.name, exc)
        return _fallback_weather(track, ref_day_str)


def _parse_open_meteo(
    track: TrackProfile,
    payload: Dict[str, Any],
    target_date: Optional[str] = None,
) -> WeatherInfo:
    """Muunna Open-Meteon tuntisarja WeatherInfo-olioksi."""
    hourly = payload.get("hourly", {})
    times: List[str] = hourly.get("time", [])
    temps: List[Optional[float]] = hourly.get("temperature_2m", [])
    precips: List[Optional[float]] = hourly.get("precipitation", [])
    winds: List[Optional[float]] = hourly.get("wind_speed_10m", [])
    codes: List[Optional[int]] = hourly.get("weather_code", [])

    if not times:
        return _fallback_weather(track, target_date)

    # Etsi ravipäivän klo 18:00 (tyypillinen iltaraviaika) tai nykyhetki
    ref_day = target_date or date.today().isoformat()
    target_prefix = f"{ref_day}T18:00"
    if target_prefix in times:
        idx = times.index(target_prefix)
    else:
        now_prefix = datetime.now().strftime("%Y-%m-%dT%H:00")
        idx = times.index(now_prefix) if now_prefix in times else min(len(times) - 1, 24)

    past_start = max(0, idx - 24)
    past_temps = [t for t in temps[past_start:idx] if t is not None]
    past_precips = [p for p in precips[past_start:idx] if p is not None]
    future_end = min(len(times), idx + 4)
    future_precips = [p for p in precips[idx:future_end] if p is not None]

    temp_c = float(temps[idx]) if idx < len(temps) and temps[idx] is not None else 0.0
    temp_24h_avg_c = sum(past_temps) / len(past_temps) if past_temps else temp_c
    precip_24h_mm = sum(past_precips)
    forecast_precip_mm = sum(future_precips)
    wind_ms = float(winds[idx]) if idx < len(winds) and winds[idx] is not None else 3.0
    wmo_code = int(codes[idx]) if idx < len(codes) and codes[idx] is not None else 2
    condition_label = WMO_LABELS_FI.get(wmo_code, "Vaihteleva")

    track_condition = estimate_track_condition(
        temp_c=temp_c,
        temp_24h_avg_c=temp_24h_avg_c,
        precip_24h_mm=precip_24h_mm,
        forecast_precip_mm=forecast_precip_mm,
    )
    summary = (
        f"{condition_label}, {temp_c:.1f} °C (24h ka {temp_24h_avg_c:.1f} °C), "
        f"24h sade {precip_24h_mm:.1f} mm, tuuli {wind_ms:.1f} m/s → Rata: {track_condition}"
    )
    return WeatherInfo(
        track_name=track.name,
        latitude=track.latitude,
        longitude=track.longitude,
        temp_c=round(temp_c, 1),
        precipitation_24h_mm=round(precip_24h_mm, 1),
        temp_24h_avg_c=round(temp_24h_avg_c, 1),
        forecast_temp_c=round(temp_c, 1),
        forecast_precip_mm=round(forecast_precip_mm, 1),
        wind_ms=round(wind_ms, 1),
        condition_label=condition_label,
        track_condition=track_condition,
        summary=summary,
    )


def _fallback_weather(track: TrackProfile, target_date: Optional[str]) -> WeatherInfo:
    """Vuodenaikaan perustuva varasääennuste, jos verkkohaku ei onnistu."""
    month = int((target_date or date.today().isoformat()).split("-")[1])
    if month in (12, 1, 2):
        temp_c, precip_24h, cond, track_cond = -4.0, 1.2, "Pouta / pakkanen (arvio)", "talvirata"
    elif month in (10, 11, 3, 4):
        temp_c, precip_24h, cond, track_cond = 4.5, 6.4, "Kosteaa / vesisadetta (arvio)", "raskas"
    else:
        temp_c, precip_24h, cond, track_cond = 16.0, 0.4, "Puolipilvistä (arvio)", "hyvä"

    return WeatherInfo(
        track_name=track.name,
        latitude=track.latitude,
        longitude=track.longitude,
        temp_c=temp_c,
        precipitation_24h_mm=precip_24h,
        temp_24h_avg_c=temp_c,
        forecast_temp_c=temp_c,
        forecast_precip_mm=0.2,
        wind_ms=3.5,
        condition_label=cond,
        track_condition=track_cond,
        summary=f"{cond}, {temp_c:.1f} °C, 24h sade {precip_24h:.1f} mm → Rata: {track_cond}",
    )


def _normalize_shoeing(raw_front: Any, raw_rear: Any, raw_combined: Any = None) -> str:
    """Muunna Veikkauksen/Heppan kengityskoodit muotoon CC, C/, /C tai //."""
    if isinstance(raw_combined, str) and raw_combined.strip() in {"CC", "C/", "/C", "//"}:
        return raw_combined.strip()
    if isinstance(raw_combined, str):
        s = raw_combined.upper().strip()
        if "ILMAN" in s and "KAIKKI" in s:
            return "//"
        if "ETU" in s and "POIS" in s:
            return "/C"
        if "TAKA" in s and "POIS" in s:
            return "C/"

    def _has_shoe(val: Any) -> Optional[bool]:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            v = val.strip().upper()
            if v in {"C", "SHOE", "SHOED", "HAS_SHOES", "YES", "TRUE", "1", "KENGÄT"}:
                return True
            if v in {"/", "₵", "NO", "NONE", "NO_SHOES", "BAREFOOT", "FALSE", "0", "ILMAN"}:
                return False
        return None

    f = _has_shoe(raw_front)
    r = _has_shoe(raw_rear)
    if f is None or r is None:
        return "CC"
    return f"{'C' if f else '/'}{'C' if r else '/'}"


def _parse_km_time_seconds(raw_time: Any) -> Optional[float]:
    """Muunna kilometriaika (esim. '14,2a' tai 74.2) sekunneiksi per km."""
    if raw_time is None:
        return None
    if isinstance(raw_time, (int, float)):
        val = float(raw_time)
        return val if val >= 50.0 else 60.0 + val
    s = str(raw_time).strip().lower().replace(",", ".")
    cleaned = "".join(ch for ch in s if ch.isdigit() or ch in {".", ":"})
    if not cleaned:
        return None
    try:
        if ":" in cleaned:
            parts = cleaned.split(":")
            return float(parts[0]) * 60.0 + float(parts[1])
        val = float(cleaned)
        return val if val >= 50.0 else 60.0 + val
    except ValueError:
        return None


def _is_runner_scratched(raw: Dict[str, Any]) -> bool:
    """Tunnista Veikkauksen rajapinnasta poisjäänyt hevonen (scratched / nonRunner / status)."""
    if raw.get("scratched") or raw.get("nonRunner"):
        return True
    status = str(raw.get("status") or raw.get("runnerStatus") or "").strip().upper()
    return status in {"SCRATCHED", "NON_RUNNER", "NONRUNNER", "POISSA", "WITHDRAWN"}


def _parse_driver_stats_text(name: str, raw_stats: Any) -> DriverStats:
    """Jäsennä Veikkauksen driverStats-merkkijono (esim. '9196 975-930-976 3208817 €')."""
    if isinstance(raw_stats, str):
        m = re.match(r"^\s*(\d+)\s+(\d+)-(\d+)-(\d+)", raw_stats.strip())
        if m:
            starts = int(m.group(1))
            w1, w2, w3 = int(m.group(2)), int(m.group(3)), int(m.group(4))
            return DriverStats(
                name=name,
                overall_starts=starts,
                overall_wins=w1,
                overall_places=w1 + w2 + w3,
            )
    return DriverStats(name=name, overall_starts=120, overall_wins=14, overall_places=38)


def _format_start_time(raw_start_time: Any) -> str:
    """Muunna epoch-millisekunnit tai ISO-aika muotoon HH:MM (Suomen aika)."""
    if isinstance(raw_start_time, (int, float)) and raw_start_time > 1_000_000_000:
        ts = float(raw_start_time) / (1000.0 if raw_start_time > 10_000_000_000 else 1.0)
        try:
            from zoneinfo import ZoneInfo

            return datetime.fromtimestamp(ts, tz=ZoneInfo("Europe/Helsinki")).strftime("%H:%M")
        except Exception:
            return datetime.fromtimestamp(ts).strftime("%H:%M")
    s = str(raw_start_time or "18:00")
    if "T" in s:
        return s.split("T")[1][:5]
    return s[-5:]


def _parse_short_meet_date(raw_short: Any, raw_iso: Any) -> str:
    """Muunna Veikkauksen shortMeetDate ('05.06.26') tai ISO-päivä muotoon YYYY-MM-DD."""
    if isinstance(raw_short, str) and re.match(r"^\d{2}\.\d{2}\.\d{2}$", raw_short.strip()):
        dd, mm, yy = raw_short.strip().split(".")
        return f"20{yy}-{mm}-{dd}"
    return str(raw_iso or "")[:10]


def _clean_tip_html(raw_html: str) -> str:
    """Muunna Veikkauksen vihjetekstin HTML-kappaleet riveiksi."""
    text = re.sub(r"</(?:p|div|li|h\d)>", "\n", raw_html or "", flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = []
    for line in text.splitlines():
        cleaned = re.sub(r"\s+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def parse_veikkaus_tips_payload(
    payload: Any,
    card_id: Optional[int] = None,
    track_name: str = "",
) -> Dict[tuple[int, int], str]:
    """
    Jäsennä Veikkauksen Toto-vihjerajapinnan (textTip / stableComment) vastaus
    hevoskohtaisiksi vihjeteksteiksi {(race_number, program_number): text}.
    """
    if not isinstance(payload, list):
        return {}

    matched_items: List[Dict[str, Any]] = []
    if card_id is not None:
        matched_items = [
            it for it in payload
            if isinstance(it, dict) and str(it.get("cardId") or "") == str(card_id)
        ]

    if not matched_items and track_name:
        norm_track = track_name.strip().lower()
        track_aliases = {
            "turku": ("turku", "metsämäki"),
            "oulu": ("oulu", "äimärautio"),
            "lahti": ("lahti", "jokimaa"),
            "tampere": ("tampere", "teivo"),
            "helsinki": ("helsinki", "vermo"),
        }
        needles = track_aliases.get(norm_track, (norm_track,))
        matched_items = [
            it for it in payload
            if isinstance(it, dict)
            and any(n in str(it.get("title") or "").lower() for n in needles)
        ]

    # Jos kortti täsmäsi, asetetaan rikassisältöiset tekstivihjeet ensin, tallikommentit perään
    ordered_items = sorted(
        matched_items,
        key=lambda it: 0 if str(it.get("type") or "") == "textTip" else 1,
    )

    tips_by_runner: Dict[tuple[int, int], List[str]] = {}
    runner_line_re = re.compile(
        r"^[^\w\d]{0,5}\s*(\d{1,2})\s+([^:(]{2,}?)(?:\s*\([^)]*\))?\s*:\s*(.+)$"
    )

    for item in ordered_items:
        item_type = str(item.get("type") or "")
        for race_obj in item.get("races") or []:
            if not isinstance(race_obj, dict):
                continue
            rnum_raw = race_obj.get("number")
            if not rnum_raw:
                continue
            try:
                race_num = int(rnum_raw)
            except (TypeError, ValueError):
                continue

            cleaned_block = _clean_tip_html(str(race_obj.get("textTip") or ""))
            for line in cleaned_block.splitlines():
                m = runner_line_re.match(line)
                if not m:
                    continue
                prog_no = int(m.group(1))
                prefix_part = line[: m.start(1)]
                has_flame = "🔥" in prefix_part
                body = re.sub(r"\s+", " ", m.group(3)).strip()
                if not body or body in {"-", "–", "—"} or len(body) < 4:
                    continue
                if "vain ranking" in body.lower():
                    continue
                if has_flame and not body.startswith("🔥"):
                    body = f"🔥 {body}"
                if item_type == "stableComment":
                    body = f"[Tallikommentti] {body}"
                key = (race_num, prog_no)
                bucket = tips_by_runner.setdefault(key, [])
                if body not in bucket:
                    bucket.append(body)

    return {k: " ".join(v)[:1200] for k, v in tips_by_runner.items()}


def fetch_veikkaus_tips(
    date_str: str,
    card_id: Optional[int] = None,
    track_name: str = "",
    timeout_sec: float = 10.0,
) -> Dict[tuple[int, int], str]:
    """Hae Veikkauksen julkiset Toto-vihjeet ja juoksukulkukommentit kyseiselle päivälle."""
    url = f"{VEIKKAUS_TIPS_BASE}/{date_str}"
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
        "Origin": "https://vedot-icasino.veikkaus.fi",
        "Referer": "https://vedot-icasino.veikkaus.fi/fi/toto/vihjeet",
    }
    try:
        if requests is not None:
            resp = requests.get(url, headers=headers, timeout=timeout_sec)
            if resp.status_code != 200:
                return {}
            payload = resp.json()
        else:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        return parse_veikkaus_tips_payload(payload, card_id=card_id, track_name=track_name)
    except Exception as exc:
        logger.debug("Veikkauksen vihjetekstien haku ohitettiin (%s): %s", url, exc)
        return {}


class VeikkausTotoClient:
    """Asiakas Veikkauksen Toto-info v1 -rajapinnan lukemiseen."""

    def __init__(self, timeout_sec: float = 12.0) -> None:
        self.timeout_sec = timeout_sec
        self.session = requests.Session() if requests is not None else None
        if self.session is not None:
            self.session.headers.update(DEFAULT_HEADERS)

    def _get_json(self, path: str) -> Any:
        url = f"{VEIKKAUS_BASE}{path}"
        if self.session is not None:
            resp = self.session.get(url, timeout=self.timeout_sec)
            resp.raise_for_status()
            return resp.json()
        req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_veikkaus_tips(
        self,
        date_str: str,
        card_id: Optional[int] = None,
        track_name: str = "",
    ) -> Dict[tuple[int, int], str]:
        """Hae Veikkauksen julkiset Toto-vihjetekstit ravipäivälle."""
        return fetch_veikkaus_tips(
            date_str=date_str,
            card_id=card_id,
            track_name=track_name,
            timeout_sec=self.timeout_sec,
        )

    def fetch_cards_for_date(self, date_str: str) -> List[Dict[str, Any]]:
        """Hae tietyn päivän ravitapahtumat."""
        try:
            data = self._get_json(f"/cards/date/{date_str}")
        except Exception:
            data = self._get_json("/cards/today")
        if isinstance(data, dict):
            return data.get("collection", []) or data.get("cards", []) or []
        return data if isinstance(data, list) else []

    def fetch_race_card(
        self,
        target_date: Optional[str] = None,
        preferred_track: Optional[str] = None,
        preferred_card_id: Optional[Any] = None,
    ) -> Optional[RaceCard]:
        """Hae päivän suomalainen ravitapahtuma lähtöineen, historia- ja pelijakaumatietoineen."""
        date_str = target_date or date.today().isoformat()
        cards = self.fetch_cards_for_date(date_str)
        fi_cards = [
            c
            for c in cards
            if not c.get("cancelled", False)
            and str(c.get("country", "")).upper() in {"FI", "FIN", ""}
            and str(c.get("raceType", "TROTTING")).upper() != "GALLOP"
        ]
        if not fi_cards:
            return None

        chosen = fi_cards[0]
        if preferred_card_id is not None:
            for c in fi_cards:
                if str(c.get("cardId") or c.get("id")) == str(preferred_card_id):
                    chosen = c
                    break
        elif preferred_track:
            pref_lower = preferred_track.strip().lower()
            for c in fi_cards:
                track_label = str(c.get("trackName") or c.get("name") or "").lower()
                if pref_lower in track_label:
                    chosen = c
                    break

        card_id = chosen.get("cardId") or chosen.get("id")
        track_name = str(chosen.get("trackName") or chosen.get("name") or "Vermo")
        track_profile = resolve_track(track_name)
        weather = fetch_weather(track_profile.name, date_str)

        toto_by_race, win_pools_by_race, kak_pools_by_race = self._fetch_card_pools(card_id)
        races_raw = self._get_json(f"/card/{card_id}/races")
        race_items = races_raw.get("collection", races_raw) if isinstance(races_raw, dict) else races_raw

        def _build_single_race(idx_and_raw: tuple[int, Dict[str, Any]]) -> Race:
            idx, r_raw = idx_and_raw
            race_id = r_raw.get("raceId") or r_raw.get("id")
            race_num = int(r_raw.get("number") or r_raw.get("raceNumber") or idx + 1)
            start_method_raw = str(r_raw.get("startType") or r_raw.get("startMethod") or "AUTO").upper()
            start_method = (
                "auto"
                if any(k in start_method_raw for k in ("AUTO", "CAR", "RYHM"))
                else "volt"
            )
            distance_m = int(r_raw.get("distance") or 2100)
            start_time = _format_start_time(r_raw.get("startTime"))
            raw_start_ts = r_raw.get("startTime")
            start_timestamp_ms = (
                int(raw_start_ts)
                if isinstance(raw_start_ts, (int, float)) and raw_start_ts > 1_000_000_000
                else None
            )
            race_status = str(r_raw.get("raceStatus") or r_raw.get("status") or "OPEN").upper()
            raw_prize = int(r_raw.get("firstPrize") or 200000)
            prize_eur = raw_prize // 100 if raw_prize >= 20000 else raw_prize

            runners_raw = self._get_json(f"/race/{race_id}/runners")
            runner_items = (
                runners_raw.get("collection", runners_raw)
                if isinstance(runners_raw, dict)
                else runners_raw
            )

            win_shares, win_odds_map, win_pool_id, win_scratched = self._fetch_win_distribution(
                race_id, known_win_pool_id=win_pools_by_race.get(race_num)
            )
            kak_pool_id = kak_pools_by_race.get(race_num)
            kaksari_odds = self._fetch_kaksari_odds(kak_pool_id) if kak_pool_id else {}
            race_toto = toto_by_race.get(race_num, {})
            toto_pool_name = race_toto.get("pool_name")
            toto_pool_id = race_toto.get("pool_id")
            toto_jackpot_eur = float(race_toto.get("jackpot_eur") or 0.0)
            has_jackpot = bool(race_toto.get("has_jackpot") or toto_jackpot_eur > 0)
            toto_pcts: Dict[int, float] = race_toto.get("percentages", {})
            toto_scratched: set[int] = race_toto.get("scratched_runners", set())

            runners: List[HorseEntry] = []
            for h_raw in runner_items or []:
                prog_no = int(h_raw.get("startNumber") or h_raw.get("runnerNumber") or len(runners) + 1)
                horse_name = str(h_raw.get("horseName") or h_raw.get("name") or f"Hevonen {prog_no}")
                driver_name = str(
                    h_raw.get("driverName")
                    or (h_raw.get("driver", {}).get("name") if isinstance(h_raw.get("driver"), dict) else "")
                    or "Tuntematon"
                )
                trainer_name = str(h_raw.get("coachName") or h_raw.get("trainerName") or "")
                home_track = str(
                    h_raw.get("homeTrack")
                    or h_raw.get("trainerHomeTrack")
                    or h_raw.get("ownerHomeTown")
                    or track_profile.name
                )
                h_dist = int(h_raw.get("distance") or distance_m)
                handicap_m = max(0, h_dist - distance_m)

                shoe_info = h_raw.get("shoeInfo") or h_raw.get("shoes") or {}
                cur_shoes = _normalize_shoeing(
                    shoe_info.get("front") if isinstance(shoe_info, dict) else (h_raw.get("frontShoes") or h_raw.get("frontShoe")),
                    shoe_info.get("rear") if isinstance(shoe_info, dict) else (h_raw.get("rearShoes") or h_raw.get("rearShoe")),
                    h_raw.get("shoeing"),
                )
                prev_starts = self._parse_past_starts(h_raw.get("prevStarts") or h_raw.get("lastStarts") or [])
                prev_shoes = prev_starts[0].shoeing if prev_starts else cur_shoes

                cur_eq = list(h_raw.get("equipment") or [])
                if str(h_raw.get("specialCart", "")).upper() == "YES" and "jenkkikärryt" not in cur_eq:
                    cur_eq.append("jenkkikärryt")
                prev_eq = list(prev_starts[0].equipment) if prev_starts else list(h_raw.get("prevEquipment") or [])

                if isinstance(h_raw.get("driverStats"), str):
                    driver_stats = _parse_driver_stats_text(driver_name, h_raw["driverStats"])
                else:
                    driver_stats = DriverStats(
                        name=driver_name,
                        overall_starts=int(h_raw.get("driverStarts") or 120),
                        overall_wins=int(h_raw.get("driverWins") or 14),
                        overall_places=int(h_raw.get("driverPlaces") or 38),
                        track_starts=int(h_raw.get("driverTrackStarts") or 0),
                        track_wins=int(h_raw.get("driverTrackWins") or 0),
                        track_places=int(h_raw.get("driverTrackPlaces") or 0),
                    )

                is_scratched = (
                    _is_runner_scratched(h_raw)
                    or (prog_no in win_scratched)
                    or (prog_no in toto_scratched)
                )
                toto_pct = toto_pcts.get(prog_no)
                win_odds_val = None if is_scratched else win_odds_map.get(prog_no)
                bet_pct = win_shares.get(prog_no, 0.0)
                if bet_pct == 0.0 and win_odds_val and win_odds_val > 0:
                    bet_pct = round(100.0 / win_odds_val, 2)
                if bet_pct == 0.0 and isinstance(h_raw.get("betPercentages"), dict):
                    bp = h_raw["betPercentages"]
                    for pool_k in ("VOI", "WIN", "T76", "T75", "T65", "T5", "T4", "KAK"):
                        if pool_k in bp and isinstance(bp[pool_k], dict) and bp[pool_k].get("percentage"):
                            bet_pct = round(float(bp[pool_k]["percentage"]) / 100.0, 2)
                            break
                if toto_pct is not None and bet_pct == 0.0:
                    bet_pct = toto_pct
                runners.append(
                    HorseEntry(
                        program_number=prog_no,
                        name=horse_name,
                        age=int(h_raw.get("horseAge") or 5),
                        home_track=home_track,
                        driver=driver_stats,
                        trainer=trainer_name,
                        post_position=int(h_raw.get("startTrack") or h_raw.get("track") or h_raw.get("postPosition") or prog_no),
                        distance_m=h_dist,
                        handicap_m=handicap_m,
                        current_shoeing=cur_shoes,
                        prev_shoeing=prev_shoes,
                        current_equipment=cur_eq,
                        prev_equipment=prev_eq,
                        betting_share_pct=0.0 if is_scratched else bet_pct,
                        win_odds=win_odds_val,
                        toto_pool_name=toto_pool_name if toto_pct is not None else None,
                        toto_pool_pct=0.0 if (is_scratched and toto_pct is not None) else toto_pct,
                        past_starts=prev_starts,
                        scratched=is_scratched,
                        raw_comment=str(
                            h_raw.get("trainerComment")
                            or h_raw.get("driverComment")
                            or h_raw.get("comment")
                            or ""
                        ).strip(),
                    )
                )

            race_title = str(
                r_raw.get("name")
                or (r_raw.get("seriesSpecification", "").split(" P.")[0] if r_raw.get("seriesSpecification") else "")
                or f"Lähtö {race_num}"
            )
            return Race(
                race_number=race_num,
                name=race_title,
                start_time=start_time,
                distance_m=distance_m,
                start_method=start_method,
                prize_eur=prize_eur,
                track_name=track_profile.name,
                race_id=int(race_id) if race_id is not None else None,
                win_pool_id=win_pool_id,
                kaksari_pool_id=kak_pool_id,
                kaksari_odds=kaksari_odds,
                toto_pool_name=toto_pool_name,
                toto_pool_id=toto_pool_id,
                toto_jackpot_eur=toto_jackpot_eur,
                has_jackpot=has_jackpot,
                race_status=race_status,
                start_timestamp_ms=start_timestamp_ms,
                runners=runners,
            )

        items_list = list(enumerate(race_items or []))
        with ThreadPoolExecutor(max_workers=6) as pool:
            races = list(pool.map(_build_single_race, items_list))
        races.sort(key=lambda r: r.race_number)

        card_int_id = int(card_id) if card_id is not None else None
        tips_map = self.fetch_veikkaus_tips(
            date_str=date_str,
            card_id=card_int_id,
            track_name=track_profile.name,
        )
        if tips_map:
            for race_obj in races:
                for runner in race_obj.runners:
                    if runner.scratched:
                        continue
                    tip_txt = tips_map.get((race_obj.race_number, runner.program_number))
                    if tip_txt:
                        if runner.raw_comment:
                            if tip_txt not in runner.raw_comment:
                                runner.raw_comment = f"{runner.raw_comment} | {tip_txt}".strip()
                        else:
                            runner.raw_comment = tip_txt

        return RaceCard(
            date_str=date_str,
            track_name=track_profile.name,
            track_code=track_profile.code,
            weather=weather,
            races=races,
            source="veikkaus",
            card_id=card_int_id,
        )

    @staticmethod
    def _extract_jackpot_eur(pool_obj: Any) -> float:
        """Poimi Veikkauksen pooliobjektista mahdollinen jackpot / lisäraha euroina."""
        if not isinstance(pool_obj, dict):
            return 0.0
        if pool_obj.get("jackpot_eur") is not None:
            try:
                val_eur = float(pool_obj["jackpot_eur"])
                return round(val_eur, 2) if val_eur > 0 else 0.0
            except (TypeError, ValueError):
                pass
        for field_name in ("jackpot", "bonusAmount", "extraAmount", "jackpotAmount", "carryOverAmount"):
            raw_val = pool_obj.get(field_name)
            if raw_val is None:
                continue
            try:
                num = float(raw_val)
            except (TypeError, ValueError):
                continue
            if num > 0:
                return round(num / 100.0, 2)
        return 0.0

    def _fetch_card_pools(self, card_id: Any) -> tuple[Dict[int, Dict[str, Any]], Dict[int, int], Dict[int, int]]:
        """Hae kortin Toto4/5/65/75/76-peliprosentit sekä kaikkien lähtöjen Voittaja (VOI/WIN) ja Kaksari (KAK/QUINELLA) poolId:t."""
        priority = {"T76": 5, "T75": 4, "T65": 3, "T5": 2, "T4": 1}
        label_map = {
            "T76": "Toto76",
            "T75": "Toto75",
            "T65": "Toto65",
            "T5": "Toto5",
            "T4": "Toto4",
        }
        toto_by_race: Dict[int, Dict[str, Any]] = {}
        win_pools_by_race: Dict[int, int] = {}
        kak_pools_by_race: Dict[int, int] = {}
        try:
            pools_raw = self._get_json(f"/card/{card_id}/pools")
            pool_items = pools_raw.get("collection", pools_raw) if isinstance(pools_raw, dict) else pools_raw

            # 1. Poimi kaikkien lähtöjen Voittaja (VOI / WIN) ja Kaksari (KAK / QUINELLA) poolId:t
            for p in pool_items or []:
                ptype = str(p.get("poolType", "")).upper()
                btypes = {str(bt).upper() for bt in (p.get("betTypes") or [])}
                pid = p.get("poolId") or p.get("id")
                if pid is None:
                    continue
                if ptype in {"VOI", "WIN"} or "WIN" in btypes or "VOI" in btypes:
                    for r_ref in p.get("races") or []:
                        rnum = int(r_ref.get("raceNumber") or 0)
                        if rnum > 0:
                            win_pools_by_race[rnum] = int(pid)
                if ptype in {"KAK", "QUINELLA", "QUI"} or "KAK" in btypes or "QUINELLA" in btypes or str(p.get("poolName", "")).strip().lower() == "kaksari":
                    for r_ref in p.get("races") or []:
                        rnum = int(r_ref.get("raceNumber") or 0)
                        if rnum > 0:
                            kak_pools_by_race[rnum] = int(pid)

            # 2. Poimi monilähtöpelit (Toto4/5/65/75/76)
            t_pools = [
                p
                for p in (pool_items or [])
                if str(p.get("poolType", "")).upper() in priority
            ]
            t_pools.sort(key=lambda p: priority.get(str(p.get("poolType", "")).upper(), 0))
            for p in t_pools:
                ptype = str(p.get("poolType", "")).upper()
                pname = label_map.get(ptype, str(p.get("poolName") or ptype))
                pid = int(p.get("poolId") or p.get("id"))
                jackpot_eur = self._extract_jackpot_eur(p)
                odds_raw = self._get_json(f"/pool/{pid}/odds")
                if isinstance(odds_raw, dict):
                    jackpot_eur = max(jackpot_eur, self._extract_jackpot_eur(odds_raw))
                odds_items = odds_raw.get("odds", odds_raw.get("collection", [])) if isinstance(odds_raw, dict) else []
                race_pcts: Dict[int, Dict[int, float]] = {}
                race_scratched: Dict[int, set[int]] = {}
                for item in odds_items or []:
                    rnum = int(item.get("runnerNumber") or 0)
                    racenum = int(item.get("raceNumber") or 0)
                    pct_bp = item.get("percentage")
                    if racenum > 0 and rnum > 0:
                        if _is_runner_scratched(item):
                            race_scratched.setdefault(racenum, set()).add(rnum)
                        if pct_bp is not None:
                            race_pcts.setdefault(racenum, {})[rnum] = round(float(pct_bp) / 100.0, 2)
                for racenum, pct_map in race_pcts.items():
                    toto_by_race[racenum] = {
                        "pool_type": ptype,
                        "pool_name": pname,
                        "pool_id": pid,
                        "jackpot_eur": jackpot_eur,
                        "has_jackpot": jackpot_eur > 0,
                        "percentages": pct_map,
                        "scratched_runners": race_scratched.get(racenum, set()),
                    }
        except Exception as exc:
            logger.debug("Kortin poolien haku epäonnistui kortille %s: %s", card_id, exc)
        return toto_by_race, win_pools_by_race, kak_pools_by_race

    def _fetch_kaksari_odds(self, kak_pool_id: Any) -> Dict[str, float]:
        """Hae Kaksari-pelin (KAK / QUINELLA) tarkat yhdistelmäkertoimet muodossa {'1-10': 4.11}."""
        kaksari_map: Dict[str, float] = {}
        try:
            odds_raw = self._get_json(f"/pool/{kak_pool_id}/odds")
            odds_items = odds_raw.get("odds", odds_raw.get("collection", [])) if isinstance(odds_raw, dict) else []
            for item in odds_items or []:
                if _is_runner_scratched(item):
                    continue
                if item.get("amount") is not None and float(item.get("amount")) <= 0:
                    continue
                r1 = int(item.get("runnerNumber1") or 0)
                r2 = int(item.get("runnerNumber2") or 0)
                if (r1 == 0 or r2 == 0) and isinstance(item.get("combination"), str) and "-" in item["combination"]:
                    parts = item["combination"].split("-", 1)
                    if parts[0].strip().isdigit() and parts[1].strip().isdigit():
                        r1, r2 = int(parts[0].strip()), int(parts[1].strip())
                raw_odd = item.get("probableOdds") or item.get("probable") or item.get("odds")
                if r1 > 0 and r2 > 0 and raw_odd and float(raw_odd) > 0:
                    a, b = min(r1, r2), max(r1, r2)
                    o_val = float(raw_odd) / 100.0 if float(raw_odd) >= 100 else float(raw_odd)
                    kaksari_map[f"{a}-{b}"] = round(o_val, 2)
        except Exception as exc:
            logger.debug("Kaksari-kertoimien haku epäonnistui poolille %s: %s", kak_pool_id, exc)
        return kaksari_map

    def _fetch_win_distribution(
        self,
        race_id: Any,
        known_win_pool_id: Optional[int] = None,
    ) -> tuple[Dict[int, float], Dict[int, float], Optional[int], set[int]]:
        """Hae Voittaja-pelin kertoimet, pelijakauma (%), poolId ja poolin poisjäännit."""
        shares: Dict[int, float] = {}
        odds_map: Dict[int, float] = {}
        win_pool_id: Optional[int] = known_win_pool_id
        scratched_set: set[int] = set()
        try:
            if win_pool_id is None:
                pools_raw = self._get_json(f"/race/{race_id}/pools")
                pool_items = pools_raw.get("collection", pools_raw) if isinstance(pools_raw, dict) else pools_raw
                win_pool = next(
                    (
                        p
                        for p in (pool_items or [])
                        if str(p.get("poolType", "")).upper() in {"VOI", "WIN"}
                    ),
                    None,
                )
                if not win_pool:
                    return shares, odds_map, None, scratched_set
                pool_id = win_pool.get("poolId") or win_pool.get("id")
                win_pool_id = int(pool_id) if pool_id is not None else None

            if win_pool_id is None:
                return shares, odds_map, None, scratched_set

            odds_raw = self._get_json(f"/pool/{win_pool_id}/odds")
            odds_items = odds_raw.get("odds", odds_raw.get("collection", [])) if isinstance(odds_raw, dict) else []
            inv_sum = 0.0
            amounts: Dict[int, float] = {}
            for item in odds_items or []:
                num = int(item.get("runnerNumber") or item.get("startNumber") or 0)
                if num > 0 and _is_runner_scratched(item):
                    scratched_set.add(num)
                    continue
                prob_odds = item.get("probableOdds") or item.get("probable") or item.get("odds")
                amt = float(item.get("amount") or 0.0)
                if num > 0 and amt > 0:
                    amounts[num] = amt
                if num > 0 and prob_odds and float(prob_odds) > 0:
                    o_val = float(prob_odds) / 100.0 if float(prob_odds) >= 100 else float(prob_odds)
                    odds_map[num] = round(o_val, 2)
                    inv_sum += 1.0 / o_val
            total_amt = sum(amounts.values())
            if total_amt > 0:
                for num, amt in amounts.items():
                    shares[num] = round(amt / total_amt * 100.0, 2)
            elif inv_sum > 0:
                for num, o_val in odds_map.items():
                    shares[num] = round((1.0 / o_val) / inv_sum * 100.0, 2)
        except Exception as exc:
            logger.debug("Pelijakauman haku epäonnistui lähdölle %s: %s", race_id, exc)
        return shares, odds_map, win_pool_id, scratched_set

    def _parse_past_starts(self, items: List[Dict[str, Any]]) -> List[PastStart]:
        """Muunna aiempien starttien lista PastStart-olioksi (uusimmasta vanhimpaan)."""
        parsed: List[PastStart] = []
        for s in items:
            raw_res = str(s.get("result") or s.get("placement") or "").lower()
            raw_km = str(s.get("kmTime") or s.get("time") or "").lower()
            is_gallop = (
                "x" in raw_res
                or "x" in raw_km
                or "hpl" in raw_res
                or bool(s.get("gallop", False))
            )
            is_dq = any(tag in raw_res for tag in ("hyl", "hll", "hpl", "dq"))
            placement: Optional[int] = None
            digits = "".join(ch for ch in raw_res if ch.isdigit())
            if digits and not is_dq and "kl" not in raw_res:
                placement = int(digits)

            start_type_raw = str(s.get("raceStartType") or s.get("startType") or s.get("startMethod") or "").lower()
            if "auto" in start_type_raw or "car" in start_type_raw or "a" in raw_km:
                start_method = "auto"
            else:
                start_method = "volt"

            eq = list(s.get("equipment") or [])
            if str(s.get("specialCart", "")).upper() == "YES" and "jenkkikärryt" not in eq:
                eq.append("jenkkikärryt")

            shoeing = _normalize_shoeing(
                s.get("frontShoes"),
                s.get("rearShoes"),
                s.get("shoeing"),
            )
            parsed.append(
                PastStart(
                    date=_parse_short_meet_date(s.get("shortMeetDate"), s.get("meetDate") or s.get("date")),
                    track=str(s.get("trackName") or s.get("track") or s.get("trackCode") or ""),
                    distance_m=int(s.get("distance") or 2100),
                    start_method=start_method,
                    post_position=int(s.get("startTrack") or s.get("postPosition") or s.get("track") or 1),
                    placement=placement,
                    is_gallop=is_gallop,
                    is_dq=is_dq,
                    km_time_sec=_parse_km_time_seconds(s.get("kmTime") or s.get("time")),
                    track_condition=str(s.get("trackCondition") or "hyvä").lower(),
                    shoeing=shoeing,
                    equipment=eq,
                    field_size=int(s.get("fieldSize") or 12),
                )
            )
        parsed.sort(key=lambda ps: ps.date, reverse=True)
        return parsed


def load_race_card_from_json(path: str | Path) -> RaceCard:
    """Lataa lähtölista ja kilpailuhistoriat paikallisesta JSON-tiedostosta (esim. Heppa-vienti)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    track_profile = resolve_track(raw.get("track_name", "Vermo"))
    date_str = raw.get("date_str") or date.today().isoformat()
    weather_raw = raw.get("weather")
    if isinstance(weather_raw, dict):
        weather = WeatherInfo(**weather_raw)
    else:
        weather = fetch_weather(track_profile.name, date_str)

    races: List[Race] = []
    for r in raw.get("races", []):
        runners: List[HorseEntry] = []
        for h in r.get("runners", []):
            d_raw = h.get("driver", {})
            driver = DriverStats(**d_raw) if isinstance(d_raw, dict) else DriverStats(name=str(d_raw))
            starts = [PastStart(**ps) for ps in h.get("past_starts", [])]
            h_copy = {k: v for k, v in h.items() if k not in {"driver", "past_starts"}}
            runners.append(HorseEntry(driver=driver, past_starts=starts, **h_copy))
        r_copy = {k: v for k, v in r.items() if k != "runners"}
        races.append(Race(runners=runners, **r_copy))

    return RaceCard(
        date_str=date_str,
        track_name=track_profile.name,
        track_code=track_profile.code,
        weather=weather,
        races=races,
        source=raw.get("source", "json"),
    )


def build_demo_race_card(
    target_date: Optional[str] = None,
    track_name: str = "Vermo",
    use_live_weather: bool = True,
) -> RaceCard:
    """Luo realistinen suomalainen demoravikortti testausta ja esittelyä varten."""
    ref_date_str = target_date or date.today().isoformat()
    ref_dt = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
    track_profile = resolve_track(track_name)
    weather = (
        fetch_weather(track_profile.name, ref_date_str)
        if use_live_weather
        else _fallback_weather(track_profile, ref_date_str)
    )

    def d_ago(days: int) -> str:
        return (ref_dt - timedelta(days=days)).isoformat()

    # Lähtö 1: 2120 m Ryhmäajo (autolähtö) - Kengät riisutaan / talvikenkäpakko & kotirataetu
    race1 = Race(
        race_number=1,
        name="Lämminveristen ryhmäajo 2120 m",
        start_time="18:10",
        distance_m=2120,
        start_method="auto",
        prize_eur=3500,
        track_name=track_profile.name,
        runners=[
            HorseEntry(
                program_number=1,
                name="Vauhti-Valtteri",
                age=6,
                home_track="Teivo",
                driver=DriverStats("Santtu Raitala", 1400, 290, 640, 210, 48, 95),
                trainer="Tapio Mäki-Tulokas",
                post_position=1,
                distance_m=2120,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=34.0,
                win_odds=2.6,
                past_starts=[
                    PastStart(d_ago(14), "Teivo", 2100, "auto", 3, 1, False, False, 73.8, "hyvä", "CC"),
                    PastStart(d_ago(28), "Vermo", 2120, "auto", 5, 2, False, False, 74.1, "hyvä", "CC"),
                    PastStart(d_ago(45), "Teivo", 2100, "auto", 2, 1, False, False, 73.5, "kostea", "CC"),
                    PastStart(d_ago(62), "Jokimaa", 2140, "auto", 7, 4, False, False, 74.9, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=2,
                name="Pohjolan Myrsky",
                age=5,
                home_track=track_profile.name,
                driver=DriverStats("Hannu Torvinen", 1100, 145, 380, 320, 64, 145),
                trainer="Markku Nieminen",
                post_position=2,
                distance_m=2120,
                current_shoeing="//",
                prev_shoeing="CC",
                current_equipment=["jenkkikärryt"],
                prev_equipment=[],
                betting_share_pct=4.8,
                win_odds=17.5,
                raw_comment="Hevonen on huippukunnossa ja viimeistely sujui loistavasti, tänään haetaan voittoa.",
                past_starts=[
                    PastStart(d_ago(42), track_profile.name, 2120, "auto", 9, 4, False, False, 74.3, "hyvä", "CC"),
                    PastStart(d_ago(110), "Kouvola", 2100, "auto", 4, 1, False, False, 73.2, "kostea", "//"),
                    PastStart(d_ago(148), track_profile.name, 2120, "auto", 2, 1, False, False, 73.4, "raskas", "//"),
                    PastStart(d_ago(215), "Teivo", 2100, "auto", 6, 2, False, False, 73.7, "talvirata", "CC"),
                    PastStart(d_ago(280), track_profile.name, 2120, "auto", 3, 1, False, False, 73.9, "talvirata", "CC"),
                ],
            ),
            HorseEntry(
                program_number=3,
                name="Kultasäde",
                age=7,
                home_track="Jokimaa",
                driver=DriverStats("Ari Moilanen", 980, 120, 310, 290, 42, 102),
                trainer="Pertti Puikkonen",
                post_position=3,
                distance_m=2120,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=24.0,
                win_odds=3.7,
                past_starts=[
                    PastStart(d_ago(10), "Jokimaa", 2140, "auto", 4, 2, False, False, 74.2, "hyvä", "CC"),
                    PastStart(d_ago(24), "Vermo", 2120, "auto", 2, 3, False, False, 74.4, "kostea", "CC"),
                    PastStart(d_ago(39), "Kouvola", 2100, "auto", 6, 3, False, False, 74.8, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=4,
                name="Salamanisku",
                age=5,
                home_track="Pori",
                driver=DriverStats("Olli Koivunen", 820, 95, 240, 110, 11, 29),
                trainer="Harri Koivunen",
                post_position=4,
                distance_m=2120,
                current_shoeing="C/",
                prev_shoeing="CC",
                betting_share_pct=19.0,
                win_odds=4.6,
                past_starts=[
                    PastStart(d_ago(18), "Metsämäki", 2100, "auto", 1, 2, False, False, 74.0, "hyvä", "CC"),
                    PastStart(d_ago(33), "Pori", 2100, "auto", 5, 5, False, False, 75.1, "raskas", "CC"),
                    PastStart(d_ago(52), "Teivo", 2100, "auto", 8, 3, False, False, 74.6, "hyvä", "C/"),
                ],
            ),
            HorseEntry(
                program_number=5,
                name="Iltatuuli",
                age=6,
                home_track="Mikkeli",
                driver=DriverStats("Iikka Nurmonen", 760, 82, 210, 90, 9, 25),
                trainer="Matti Mikkola",
                post_position=5,
                distance_m=2120,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=11.2,
                win_odds=7.8,
                past_starts=[
                    PastStart(d_ago(12), "Mikkeli", 2100, "auto", 3, 3, False, False, 74.7, "hyvä", "CC"),
                    PastStart(d_ago(29), "Kuopio", 2100, "auto", 10, 6, False, False, 75.4, "kostea", "CC"),
                    PastStart(d_ago(44), "Lappeenranta", 2100, "auto", 4, 2, False, False, 74.9, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=6,
                name="Hile-Hermann",
                age=8,
                home_track="Kouvola",
                driver=DriverStats("Esa Holopainen", 690, 55, 180, 140, 10, 34),
                trainer="Esa Holopainen",
                post_position=6,
                distance_m=2120,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=7.0,
                win_odds=12.4,
                past_starts=[
                    PastStart(d_ago(20), "Kouvola", 2100, "auto", 8, None, True, True, None, "raskas", "CC"),
                    PastStart(d_ago(38), "Jokimaa", 2140, "auto", 7, 5, False, False, 75.8, "hyvä", "CC"),
                    PastStart(d_ago(55), "Vermo", 2120, "auto", 11, 7, False, False, 75.9, "hyvä", "CC"),
                ],
            ),
        ],
    )

    # Lähtö 2: 2100 m Tasoitusajo (voltti) - Suomenhevoset, juoksuradat 1/6/7 & raskaan kelin erikoismies
    race2 = Race(
        race_number=2,
        name="Suomenhevosten tasoitusajo 2100 m",
        start_time="18:35",
        distance_m=2100,
        start_method="volt",
        prize_eur=4000,
        track_name=track_profile.name,
        runners=[
            HorseEntry(
                program_number=1,
                name="Sisu-Poika",
                age=7,
                home_track=track_profile.name,
                driver=DriverStats("Jorma Kontio", 1600, 310, 720, 260, 62, 130),
                trainer="Timo Nurmos",
                post_position=1,
                distance_m=2100,
                handicap_m=0,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=5.2,
                win_odds=16.0,
                past_starts=[
                    PastStart(d_ago(36), track_profile.name, 2100, "volt", 1, 2, False, False, 86.4, "raskas", "CC"),
                    PastStart(d_ago(95), "Teivo", 2100, "volt", 6, 1, False, False, 85.9, "talvirata", "CC"),
                    PastStart(d_ago(160), track_profile.name, 2100, "volt", 7, 1, False, False, 86.2, "raskas", "CC"),
                    PastStart(d_ago(240), "Forssa", 2140, "volt", 2, 3, False, False, 87.0, "kostea", "CC"),
                ],
            ),
            HorseEntry(
                program_number=2,
                name="Riemu-Tähti",
                age=8,
                home_track="Forssa",
                driver=DriverStats("Tommi Kylliäinen", 920, 118, 295, 190, 26, 68),
                trainer="Antti Ojanperä",
                post_position=4,
                distance_m=2100,
                handicap_m=0,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=31.0,
                win_odds=2.8,
                past_starts=[
                    PastStart(d_ago(11), "Forssa", 2140, "volt", 3, 1, False, False, 86.1, "hyvä", "CC"),
                    PastStart(d_ago(25), "Teivo", 2100, "volt", 5, None, True, True, None, "kostea", "CC"),
                    PastStart(d_ago(41), "Jokimaa", 2140, "volt", 2, 2, False, False, 86.5, "hyvä", "CC"),
                    PastStart(d_ago(58), "Vermo", 2100, "volt", 4, None, True, False, 88.2, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=3,
                name="Tunturituisku",
                age=9,
                home_track="Seinäjoki",
                driver=DriverStats("Jukka Torvinen", 1050, 130, 340, 210, 30, 74),
                trainer="Tapio Perttunen",
                post_position=6,
                distance_m=2120,
                handicap_m=20,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=26.5,
                win_odds=3.3,
                past_starts=[
                    PastStart(d_ago(15), "Seinäjoki", 2100, "volt", 7, 2, False, False, 85.4, "talvirata", "CC"),
                    PastStart(d_ago(30), "Kaustinen", 2120, "volt", 6, 1, False, False, 85.8, "hyvä", "CC"),
                    PastStart(d_ago(48), "Oulu", 2120, "volt", 1, 3, False, False, 86.0, "kostea", "CC"),
                ],
            ),
            HorseEntry(
                program_number=4,
                name="Korpikuiskaus",
                age=6,
                home_track="Killeri",
                driver=DriverStats("Henri Bollström", 780, 88, 225, 165, 19, 52),
                trainer="Jani Ruotsalainen",
                post_position=7,
                distance_m=2120,
                handicap_m=20,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=19.3,
                win_odds=4.5,
                past_starts=[
                    PastStart(d_ago(9), "Killeri", 2140, "volt", 6, 2, False, False, 86.3, "hyvä", "CC"),
                    PastStart(d_ago(22), "Kuopio", 2100, "volt", 2, 4, False, False, 86.9, "hyvä", "CC"),
                    PastStart(d_ago(37), "Mikkeli", 2100, "volt", 7, 1, False, False, 86.2, "kostea", "CC"),
                ],
            ),
            HorseEntry(
                program_number=5,
                name="Metsän-Mahti",
                age=10,
                home_track="Kouvola",
                driver=DriverStats("Teemu Okkolin", 640, 58, 175, 110, 9, 28),
                trainer="Teemu Okkolin",
                post_position=8,
                distance_m=2140,
                handicap_m=40,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=18.0,
                win_odds=4.9,
                past_starts=[
                    PastStart(d_ago(19), "Kouvola", 2140, "volt", 9, 5, False, False, 87.2, "hyvä", "CC"),
                    PastStart(d_ago(34), "Lappeenranta", 2140, "volt", 8, 4, False, False, 87.5, "hyvä", "CC"),
                    PastStart(d_ago(50), "Jokimaa", 2140, "volt", 3, 6, False, False, 88.1, "raskas", "CC"),
                ],
            ),
        ],
    )

    # Lähtö 3: 1620 m Pikamatka autolähtö - Tauolta palaaja "startti alle" -tarve vs tasaisen varma yllättäjä
    race3 = Race(
        race_number=3,
        name="Sprintterien pikamatka 1620 m",
        start_time="19:00",
        distance_m=1620,
        start_method="auto",
        prize_eur=5000,
        track_name=track_profile.name,
        runners=[
            HorseEntry(
                program_number=1,
                name="Raketti-Reiska",
                age=6,
                home_track="Teivo",
                driver=DriverStats("Pekka Korpi", 950, 175, 420, 310, 58, 140),
                trainer="Pekka Korpi",
                post_position=1,
                distance_m=1620,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=42.0,
                win_odds=2.1,
                raw_comment="Ollaan tauon jäljiltä hieman varovaisia, haetaan ehjää juoksua ja rahasijaa.",
                past_starts=[
                    PastStart(d_ago(75), "Teivo", 2100, "auto", 2, 1, False, False, 72.8, "hyvä", "CC"),
                    PastStart(d_ago(92), "Vermo", 1620, "auto", 3, 1, False, False, 72.4, "hyvä", "CC"),
                    PastStart(d_ago(160), "Mikkeli", 1609, "auto", 4, 7, False, False, 74.9, "hyvä", "CC"),
                    PastStart(d_ago(245), "Vermo", 2120, "auto", 5, 6, False, False, 74.6, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=2,
                name="Tuulenpesä",
                age=5,
                home_track=track_profile.name,
                driver=DriverStats("Antti Teivainen", 1300, 165, 440, 390, 74, 175),
                trainer="Christa Packalén",
                post_position=3,
                distance_m=1620,
                current_shoeing="/C",
                prev_shoeing="CC",
                current_equipment=["silmälaput"],
                prev_equipment=[],
                betting_share_pct=5.4,
                win_odds=15.8,
                past_starts=[
                    PastStart(d_ago(12), track_profile.name, 2120, "auto", 10, 3, False, False, 72.9, "hyvä", "CC"),
                    PastStart(d_ago(27), "Jokimaa", 1640, "auto", 4, 1, False, False, 72.3, "hyvä", "/C"),
                    PastStart(d_ago(44), track_profile.name, 1620, "auto", 2, 2, False, False, 72.5, "talvirata", "/C"),
                    PastStart(d_ago(61), "Teivo", 1600, "auto", 3, 1, False, False, 72.1, "talvirata", "CC"),
                ],
            ),
            HorseEntry(
                program_number=3,
                name="Hopeanuoli",
                age=7,
                home_track="Metsämäki",
                driver=DriverStats("Mika Forss", 1250, 195, 480, 240, 36, 98),
                trainer="Petri Salmela",
                post_position=4,
                distance_m=1620,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=28.0,
                win_odds=3.1,
                past_starts=[
                    PastStart(d_ago(14), "Metsämäki", 1609, "auto", 5, 2, False, False, 72.6, "hyvä", "CC"),
                    PastStart(d_ago(30), "Vermo", 1620, "auto", 7, 4, False, False, 73.1, "hyvä", "CC"),
                    PastStart(d_ago(48), "Pori", 1609, "auto", 2, 2, False, False, 72.7, "kostea", "CC"),
                ],
            ),
            HorseEntry(
                program_number=4,
                name="Revontuli Express",
                age=6,
                home_track="Oulu",
                driver=DriverStats("Niko Jokela", 720, 74, 195, 65, 5, 16),
                trainer="Mauri Jaara",
                post_position=8,
                distance_m=1620,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=15.6,
                win_odds=5.6,
                past_starts=[
                    PastStart(d_ago(17), "Oulu", 1609, "auto", 3, 2, False, False, 73.0, "talvirata", "CC"),
                    PastStart(d_ago(34), "Rovaniemi", 1609, "auto", 6, 3, False, False, 73.4, "talvirata", "CC"),
                    PastStart(d_ago(55), "Ylivieska", 2100, "auto", 4, 4, False, False, 74.2, "hyvä", "CC"),
                ],
            ),
            HorseEntry(
                program_number=5,
                name="Sydäntalven Tähti",
                age=8,
                home_track="Kuopio",
                driver=DriverStats("Tapio Perttunen", 890, 102, 275, 130, 15, 42),
                trainer="Tapio Perttunen",
                post_position=9,
                distance_m=1620,
                current_shoeing="CC",
                prev_shoeing="CC",
                betting_share_pct=9.0,
                win_odds=9.5,
                past_starts=[
                    PastStart(d_ago(21), "Kuopio", 2100, "auto", 11, 5, False, False, 74.0, "talvirata", "CC"),
                    PastStart(d_ago(38), "Mikkeli", 1609, "auto", 7, 3, False, False, 73.3, "hyvä", "CC"),
                    PastStart(d_ago(54), "Joensuu", 2140, "auto", 5, 4, False, False, 74.1, "kostea", "CC"),
                ],
            ),
        ],
    )

    return RaceCard(
        date_str=ref_date_str,
        track_name=track_profile.name,
        track_code=track_profile.code,
        weather=weather,
        races=[race1, race2, race3],
        source="demo",
    )


HIPPOS_BACKEND_BASE = "https://heppa.hippos.fi/heppa2_backend"
HIPPOS_GALLOP_DQ_CODES: set[str] = {"hpl", "hll", "hlö", "hlo", "hml", "hl", "l"}
HIPPOS_TRACK_ALIASES: Dict[str, str] = {
    "metsämäki": "turku",
    "teivo": "tampere",
    "jokimaa": "lahti",
    "vermo": "helsinki",
    "äimärautio": "oulu",
    "killeri": "jyväskylä",
    "pilvenmäki": "forssa",
    "mäntyvaara": "rovaniemi",
    "nikula": "kaustinen",
    "keskinen": "ylivieska",
    "kajaanin ravirata": "kajaani",
}


def _hippos_get_json(url: str, timeout_sec: float = 8.0) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "Raviavustaja/1.0"}
    if requests is not None:
        resp = requests.get(url, headers=headers, timeout=timeout_sec)
        resp.raise_for_status()
        return resp.json()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_hippos_track_code(
    date_str: str,
    track_name: str,
    timeout_sec: float = 8.0,
) -> Optional[str]:
    """Selvitä Suomen Hippoksen ratakoodi (esim. 'O', 'KU', 'TK') päivän tapahtumahausta."""
    if not date_str or not track_name:
        return None
    try:
        cal = _hippos_get_json(f"{HIPPOS_BACKEND_BASE}/race/search/{date_str}/{date_str}/", timeout_sec=timeout_sec)
    except Exception as exc:
        logger.debug("Hippos-tapahtumahaku ohitettiin (%s %s): %s", date_str, track_name, exc)
        return None

    t_low = track_name.strip().lower()
    alias = HIPPOS_TRACK_ALIASES.get(t_low, t_low)
    for day in cal if isinstance(cal, list) else []:
        for ev in day.get("events") or []:
            if not ev.get("finnishTrack") or ev.get("canceled"):
                continue
            tc = str(ev.get("trackCode") or "").strip()
            candidates = {
                str(ev.get("trackCity") or "").strip().lower(),
                str(ev.get("trackShortname") or "").strip().lower(),
                tc.lower(),
            }
            if t_low in candidates or alias in candidates:
                return tc
            if any(c and (t_low in c or c in t_low or alias in c) for c in candidates):
                return tc
    return None


def fetch_hippos_race_results(
    date_str: str,
    hippos_track_code: str,
    race_number: int,
    timeout_sec: float = 8.0,
) -> List[Dict[str, Any]]:
    """Hae yhden lähdön täydelliset tulokset, km-ajat, kengitykset ja laukat Hippoksen rajapinnasta."""
    if not date_str or not hippos_track_code or race_number <= 0:
        return []
    try:
        rows = _hippos_get_json(
            f"{HIPPOS_BACKEND_BASE}/race/{date_str}/{hippos_track_code}/start/{race_number}",
            timeout_sec=timeout_sec,
        )
    except Exception as exc:
        logger.debug("Hippos-lähtötulosten haku ohitettiin (%s %s L%d): %s", date_str, hippos_track_code, race_number, exc)
        return []

    if not isinstance(rows, list):
        return []

    parsed: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pn_raw = str(row.get("programNumber") or "").strip()
        pn = int(pn_raw) if pn_raw.isdigit() else 0
        pl_raw = str(row.get("placing") or "").strip()
        placement = int(pl_raw) if (pl_raw.isdigit() and int(pl_raw) > 0) else None
        dq_code = str(row.get("disqualifiedCode") or "").strip().lower()
        absent = bool(row.get("absent"))
        is_dq = (not absent) and (bool(dq_code) or pl_raw == "0")
        is_gallop = (not absent) and (
            bool(row.get("gallop"))
            or (dq_code in HIPPOS_GALLOP_DQ_CODES)
            or any(dq_code.startswith(pfx) for pfx in ("hpl", "hll", "hl", "hml"))
        )
        km_sec = _parse_km_time_seconds(row.get("shortKilometerTime") or row.get("kilometerTime"))
        sf = str(row.get("shoesFront") or "").strip().upper()
        sb = str(row.get("shoesBack") or "").strip().upper()
        shoeing = f"{'C' if sf != 'E' else '/'}{'C' if sb != 'E' else '/'}" if (sf or sb) else ""
        odds_raw = row.get("winOdds")
        try:
            win_odds = float(str(odds_raw).replace(",", ".")) if odds_raw else None
        except ValueError:
            win_odds = None

        parsed.append(
            {
                "program_number": pn,
                "horse_name": str(row.get("horseName") or "").strip(),
                "placement": placement,
                "placing_raw": pl_raw,
                "is_gallop": is_gallop,
                "is_dq": is_dq,
                "disqualified_code": dq_code,
                "absent": absent,
                "km_time_sec": km_sec,
                "shoeing": shoeing,
                "win_odds": win_odds,
            }
        )
    return parsed

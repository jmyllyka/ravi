"""Historiallinen backtest-työkalu Suomen raveihin Veikkauksen Toto-rajapinnasta."""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analyzer import (
    analyze_race,
    classify_race_segment,
    compute_kaksari_value_picks,
    get_kaksari_anchor_min_pct,
)
from comment_analyzer import (
    CommentAnalysis,
    _call_gemini_batch,
    _fetch_feed_articles,
    _heuristic_comment_analysis,
    _strip_html,
)
from data_fetcher import VeikkausTotoClient
from models import (
    DriverStats,
    HorseAnalysis,
    HorseEntry,
    PastStart,
    Race,
    RaceCard,
    WeatherInfo,
)
from tracks import is_major_track
from trainer_tracker import (
    compute_trainer_reliability,
    load_trainer_comments,
    save_trainer_comments,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("backtest")

FACTOR_LABELS: Dict[str, str] = {
    "form": "Perusvire ja kunto",
    "layoff": "Tauot ja paluuhistoria",
    "shoeing": "Kengitys ja varusteet",
    "home_driver": "Kotirata ja ohjastaja",
    "post_position": "Lähtörata ja lähtötapa",
    "weather_season": "Sää ja vuodenaika",
}

SEASONS: Dict[str, set[int]] = {
    "Talvi (joulu–helmi)": {12, 1, 2},
    "Kevät (maalis–touko)": {3, 4, 5},
    "Kesä (kesä–elo)": {6, 7, 8},
    "Syksy (syys–marras)": {9, 10, 11},
}


@dataclass
class RaceOutcome:
    """Ajetun lähdön virallinen lopputulos (1. ja 2./3. sija sekä Kaksari-kerroin)."""

    race_number: int
    race_id: int
    top2_pair: Optional[Tuple[int, int]] = None
    top2_set: set[int] = field(default_factory=set)
    kaksari_payout: Optional[float] = None
    top3_set: set[int] = field(default_factory=set)
    placements: Dict[int, int] = field(default_factory=dict)


@dataclass
class BacktestRaceRecord:
    """Yhden ajetun lähdön ennakkoanalyysi ja todellinen lopputulos."""

    date_str: str
    track_name: str
    race: Race
    analyses: List[HorseAnalysis]
    outcome: RaceOutcome
    kaksari_picks: List[Any]


def _pearson_corr(xs: List[float], ys: List[float]) -> float:
    """Laske Pearsonin korrelaatiokerroin kahden listan välille."""
    n = len(xs)
    if n < 3:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if den_x == 0 or den_y == 0:
        return 0.0
    return num / (den_x * den_y)


def fetch_race_outcome(
    client: VeikkausTotoClient,
    race: Race,
    tote_result_string: str = "",
) -> RaceOutcome:
    """Hae lähdön virallinen 1.–3. sija sekä toteutunut Kaksari-kerroin."""
    outcome = RaceOutcome(race_number=race.race_number, race_id=race.race_id or 0)
    if not race.race_id:
        return outcome

    p1: Optional[int] = None
    p2: Optional[int] = None
    p3: Optional[int] = None
    placements: Dict[int, int] = {}

    try:
        res_raw = client._get_json(f"/race/{race.race_id}/results")
        for item in res_raw.get("results", []) or []:
            pos = item.get("position")
            sn = item.get("startNumber")
            if pos and sn:
                pos_i, sn_i = int(pos), int(sn)
                if sn_i not in placements:
                    placements[sn_i] = pos_i
                if pos_i == 1 and p1 is None:
                    p1 = sn_i
                elif pos_i == 2 and p2 is None:
                    p2 = sn_i
                elif pos_i == 3 and p3 is None:
                    p3 = sn_i
    except Exception:
        pass

    if (p1 is None or p2 is None) and tote_result_string:
        parts = [p.strip() for p in tote_result_string.split("-") if p.strip().isdigit()]
        if len(parts) >= 2:
            p1, p2 = int(parts[0]), int(parts[1])
            placements.setdefault(p1, 1)
            placements.setdefault(p2, 2)
        if len(parts) >= 3:
            p3 = int(parts[2])
            placements.setdefault(p3, 3)

    if p1 is not None and p2 is not None:
        a, b = min(p1, p2), max(p1, p2)
        outcome.top2_pair = (a, b)
        outcome.top2_set = {a, b}
    outcome.top3_set = {sn for sn, pos in placements.items() if pos <= 3}
    outcome.placements = placements

    if race.kaksari_pool_id:
        try:
            kres = client._get_json(f"/pool/{race.kaksari_pool_id}/results")
            for item in kres.get("results", []) or []:
                if item.get("refund"):
                    continue
                prob = item.get("probable") or item.get("probableOdds")
                if prob and float(prob) > 0:
                    outcome.kaksari_payout = round(
                        float(prob) / 100.0 if float(prob) >= 100 else float(prob), 2
                    )
                comb = str(item.get("combination") or "")
                if "-" in comb and outcome.top2_pair is None:
                    cparts = [x.strip() for x in comb.split("-") if x.strip().isdigit()]
                    if len(cparts) == 2:
                        a, b = sorted((int(cparts[0]), int(cparts[1])))
                        outcome.top2_pair = (a, b)
                        outcome.top2_set = {a, b}
                        outcome.top3_set |= {a, b}
                break
        except Exception:
            pass

    if outcome.kaksari_payout is None and outcome.top2_pair is not None:
        key = f"{outcome.top2_pair[0]}-{outcome.top2_pair[1]}"
        outcome.kaksari_payout = race.kaksari_odds.get(key)

    return outcome


def _strip_future_starts(race: Race, race_date_str: str) -> None:
    """Varmista tietovuodottomuus poistamalla mahdolliset lähtöpäivää uudemmat tai saman päivän startit."""
    for runner in race.runners:
        runner.past_starts = [
            ps for ps in runner.past_starts if ps.date and ps.date < race_date_str
        ]


def fetch_historical_records(
    days: int = 21,
    end_date_str: Optional[str] = None,
    min_prob_pct: float = 10.0,
    min_ev: float = 1.10,
    max_picks: int = 2,
    use_cache: bool = True,
    cache_dir: str = ".backtest_cache",
    major_tracks_only: bool = True,
    delay_sec: float = 0.12,
    trainer_records: Optional[List[Dict[str, Any]]] = None,
    anchor_min_pct: Optional[float] = None,
) -> List[BacktestRaceRecord]:
    """Hae ja analysoi viimeisten `days` päivän aikana ajetut suomalaiset ravilähdöt."""
    client = VeikkausTotoClient(timeout_sec=15.0)
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d").date() if end_date_str else date.today()
    cache_root = Path(__file__).resolve().parent / cache_dir
    empty_dates_file = cache_root / "_empty_dates.json"
    empty_dates: set[str] = set()

    if use_cache:
        cache_root.mkdir(parents=True, exist_ok=True)
        if empty_dates_file.is_file():
            try:
                empty_dates = set(json.loads(empty_dates_file.read_text(encoding="utf-8")))
            except Exception:
                empty_dates = set()

    card_bundles: List[Tuple[RaceCard, List[Race], List[RaceOutcome]]] = []
    finished_statuses = {"OFFICIAL", "FINISHED", "RESULTS"}
    skipped_small_tracks: set[str] = set()

    for offset in range(days):
        d_str = (end_dt - timedelta(days=offset)).isoformat()

        # Tarkistetaan löytyykö päivältä jo välimuistitettuja kortteja ennen verkko-ohitusta
        cached_day_files = sorted(cache_root.glob(f"{d_str}_*.json")) if use_cache else []
        if cached_day_files:
            loaded_any = False
            for cf in cached_day_files:
                try:
                    cached = json.loads(cf.read_text(encoding="utf-8"))
                    t_name = str(cached.get("track_name") or "")
                    has_t = any(r.get("race", {}).get("toto_pool_name") for r in cached.get("races", []))
                    if major_tracks_only and not is_major_track(t_name, has_t_pools=has_t):
                        skipped_small_tracks.add(t_name)
                        continue
                    card_bundles.append(_load_cached_card(cached))
                    loaded_any = True
                except Exception:
                    pass
            if loaded_any:
                continue

        if use_cache and offset > 0 and d_str in empty_dates:
            continue

        try:
            cards = client.fetch_cards_for_date(d_str)
        except Exception as exc:
            logger.debug("Päivän %s korttien haku epäonnistui: %s", d_str, exc)
            time.sleep(delay_sec)
            continue

        fi_cards = [
            c
            for c in cards
            if not c.get("cancelled", False)
            and str(c.get("country", "")).upper() in {"FI", "FIN", ""}
            and str(c.get("raceType", "TROTTING")).upper() != "GALLOP"
        ]

        major_fi_cards = []
        for c_meta in fi_cards:
            t_name = str(c_meta.get("trackName") or c_meta.get("name") or "")
            has_t = bool(c_meta.get("totoPools"))
            if major_tracks_only and not is_major_track(t_name, has_t_pools=has_t):
                skipped_small_tracks.add(t_name)
                continue
            major_fi_cards.append(c_meta)

        if not major_fi_cards:
            if use_cache and offset > 0:
                empty_dates.add(d_str)
                empty_dates_file.write_text(json.dumps(sorted(empty_dates)), encoding="utf-8")
            time.sleep(delay_sec)
            continue

        for c_meta in major_fi_cards:
            card_id = c_meta.get("cardId") or c_meta.get("id")
            track_name = str(c_meta.get("trackName") or c_meta.get("name") or "")
            cache_file = cache_root / f"{d_str}_{card_id}.json"

            if use_cache and cache_file.is_file():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    card_bundles.append(_load_cached_card(cached))
                    continue
                except Exception:
                    pass

            logger.info("[%d/%d] Haetaan historiadata: %s %s (cardId %s)...", offset + 1, days, d_str, track_name, card_id)
            try:
                races_raw = client._get_json(f"/card/{card_id}/races").get("collection", [])
                tote_res_by_race = {
                    int(r.get("number") or r.get("raceNumber") or 0): str(r.get("toteResultString") or "")
                    for r in races_raw
                }
                race_card = client.fetch_race_card(
                    target_date=d_str,
                    preferred_track=track_name,
                    preferred_card_id=card_id,
                )
                if not race_card:
                    continue
            except Exception as exc:
                logger.warning("Kortin %s (%s) haku epäonnistui: %s", track_name, d_str, exc)
                time.sleep(delay_sec)
                continue

            finished_races = [
                race
                for race in race_card.races
                if str(race.race_status or "").upper() in finished_statuses
            ]
            with ThreadPoolExecutor(max_workers=6) as pool:
                outcomes = list(
                    pool.map(
                        lambda rc: fetch_race_outcome(
                            client, rc, tote_result_string=tote_res_by_race.get(rc.race_number, "")
                        ),
                        finished_races,
                    )
                )

            valid_pairs = [
                (race, outcome)
                for race, outcome in zip(finished_races, outcomes)
                if outcome.top2_pair
            ]
            if valid_pairs:
                valid_races = [rp[0] for rp in valid_pairs]
                valid_outcomes = [rp[1] for rp in valid_pairs]
                if use_cache:
                    _save_card_cache(cache_file, race_card, valid_races, valid_outcomes)
                card_bundles.append((race_card, valid_races, valid_outcomes))
            time.sleep(delay_sec)

    if skipped_small_tracks:
        logger.info("Ohitetut pienet kesä-/paikallisradat: %s", ", ".join(sorted(skipped_small_tracks)))
    return reconstruct_and_analyze_chronologically(
        card_bundles,
        min_prob_pct=min_prob_pct,
        min_ev=min_ev,
        max_picks=max_picks,
        trainer_records=trainer_records,
        anchor_min_pct=anchor_min_pct,
    )


def _norm_horse_key(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().upper())


def _save_card_cache(
    cache_file: Path,
    race_card: RaceCard,
    races: List[Race],
    outcomes: List[RaceOutcome],
) -> None:
    """Tallenna kortin raakakilpailut ja lopputulokset välimuistiin nopeaa uusinta-ajoa varten."""
    payload = {
        "date_str": race_card.date_str,
        "track_name": race_card.track_name,
        "track_code": race_card.track_code,
        "card_id": race_card.card_id,
        "weather": race_card.weather.__dict__,
        "races": [
            {
                "race": {
                    "race_number": race.race_number,
                    "name": race.name,
                    "start_time": race.start_time,
                    "distance_m": race.distance_m,
                    "start_method": race.start_method,
                    "prize_eur": race.prize_eur,
                    "track_name": race.track_name,
                    "race_id": race.race_id,
                    "win_pool_id": race.win_pool_id,
                    "kaksari_pool_id": race.kaksari_pool_id,
                    "kaksari_odds": race.kaksari_odds,
                    "toto_pool_name": race.toto_pool_name,
                    "toto_pool_id": race.toto_pool_id,
                    "race_status": race.race_status,
                    "start_timestamp_ms": race.start_timestamp_ms,
                },
                "runners": [
                    {
                        **{
                            k: v
                            for k, v in h.__dict__.items()
                            if k not in {"driver", "past_starts"}
                        },
                        "driver": h.driver.__dict__,
                        "past_starts": [ps.__dict__ for ps in h.past_starts],
                    }
                    for h in race.runners
                ],
                "outcome": {
                    "top2_pair": list(outcome.top2_pair) if outcome.top2_pair else None,
                    "placements": {str(k): v for k, v in outcome.placements.items()},
                    "kaksari_payout": outcome.kaksari_payout,
                },
            }
            for race, outcome in zip(races, outcomes)
        ],
    }
    cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _load_cached_card(cached: Dict[str, Any]) -> Tuple[RaceCard, List[Race], List[RaceOutcome]]:
    """Lue yhden kortin raakakilpailut ja lopputulokset välimuistista."""
    weather = WeatherInfo(**cached["weather"])
    race_objs: List[Race] = []
    outcomes: List[RaceOutcome] = []

    for item in cached.get("races", []):
        r_raw = item["race"]
        runners: List[HorseEntry] = []
        for h_raw in item["runners"]:
            drv = DriverStats(**h_raw["driver"])
            starts = [PastStart(**ps) for ps in h_raw["past_starts"]]
            h_fields = {k: v for k, v in h_raw.items() if k not in {"driver", "past_starts"}}
            runners.append(HorseEntry(driver=drv, past_starts=starts, **h_fields))
        r_obj = Race(runners=runners, **r_raw)
        race_objs.append(r_obj)

        o_raw = item["outcome"]
        t2 = tuple(o_raw["top2_pair"]) if o_raw.get("top2_pair") else None
        placements = {int(k): int(v) for k, v in (o_raw.get("placements") or {}).items()}
        if not placements and t2:
            placements = {t2[0]: 1, t2[1]: 2}
        top3 = {sn for sn, pos in placements.items() if pos <= 3} | (set(t2) if t2 else set())
        outcomes.append(
            RaceOutcome(
                race_number=r_obj.race_number,
                race_id=r_obj.race_id or 0,
                top2_pair=t2,
                top2_set=set(t2) if t2 else set(),
                top3_set=top3,
                placements=placements,
                kaksari_payout=o_raw.get("kaksari_payout"),
            )
        )

    card = RaceCard(
        date_str=cached["date_str"],
        track_name=cached["track_name"],
        track_code=cached["track_code"],
        weather=weather,
        races=race_objs,
        source="veikkaus-cache",
        card_id=cached.get("card_id"),
    )
    return card, race_objs, outcomes


def reconstruct_and_analyze_chronologically(
    card_bundles: List[Tuple[RaceCard, List[Race], List[RaceOutcome]]],
    min_prob_pct: float = 10.0,
    min_ev: float = 1.10,
    max_picks: int = 2,
    trainer_records: Optional[List[Dict[str, Any]]] = None,
    anchor_min_pct: Optional[float] = None,
) -> List[BacktestRaceRecord]:
    """
    Rekonstruoi jokaisen hevosen kilpailuhistoria aikajärjestyksessä välimuistikorteista
    ennen kunkin lähdön pisteytystä (täysin ilman tulevaisuustietovuotoa).
    """
    ordered_bundles = sorted(card_bundles, key=lambda b: (b[0].date_str, b[0].card_id or 0))
    history_by_horse: Dict[str, List[PastStart]] = {}
    records: List[BacktestRaceRecord] = []
    runners_enriched = 0

    for card, race_objs, outcomes in ordered_bundles:
        paired = sorted(
            zip(race_objs, outcomes),
            key=lambda ro: (ro[0].start_timestamp_ms or 0, ro[0].race_number),
        )
        pending_history_updates: List[Tuple[str, PastStart]] = []

        for race, outcome in paired:
            _strip_future_starts(race, card.date_str)

            for runner in race.runners:
                h_key = _norm_horse_key(runner.name)
                had_api_starts = bool(runner.past_starts)
                recon_starts = [
                    ps for ps in history_by_horse.get(h_key, []) if ps.date < card.date_str
                ]

                if recon_starts:
                    by_date: Dict[str, PastStart] = {ps.date: ps for ps in recon_starts}
                    for api_ps in runner.past_starts:
                        by_date[api_ps.date] = api_ps
                    merged = sorted(by_date.values(), key=lambda ps: ps.date, reverse=True)[:25]
                    runner.past_starts = merged
                    runners_enriched += 1

                    if not had_api_starts and merged:
                        runner.prev_shoeing = merged[0].shoeing or runner.current_shoeing
                        runner.prev_equipment = list(merged[0].equipment)

            ra = analyze_race(race, card, trainer_records=trainer_records)
            breed_c, tier_c = classify_race_segment(race.name)
            eff_anchor = get_kaksari_anchor_min_pct(breed_c, tier_c) if anchor_min_pct is None else anchor_min_pct
            if ra.is_novice_race:
                picks = compute_kaksari_value_picks(
                    ra.analyses,
                    race.kaksari_odds,
                    novice_bomb_mode=True,
                )
            else:
                picks = compute_kaksari_value_picks(
                    ra.analyses,
                    race.kaksari_odds,
                    min_prob_pct=min_prob_pct,
                    max_odds_limit=10.0 if min_prob_pct >= 10.0 else 20.0,
                    min_ev=min_ev,
                    max_picks=max_picks,
                    anchor_min_pct=eff_anchor,
                )
            records.append(
                BacktestRaceRecord(
                    date_str=card.date_str,
                    track_name=card.track_name,
                    race=race,
                    analyses=ra.analyses,
                    outcome=outcome,
                    kaksari_picks=picks,
                )
            )

            active_field = sum(1 for r in race.runners if not r.scratched)
            for runner in race.runners:
                if runner.scratched:
                    continue
                h_key = _norm_horse_key(runner.name)
                pos = outcome.placements.get(runner.program_number)
                if pos is None and outcome.placements:
                    pos = 6
                pending_history_updates.append(
                    (
                        h_key,
                        PastStart(
                            date=card.date_str,
                            track=card.track_name,
                            distance_m=runner.distance_m,
                            start_method=race.start_method,
                            post_position=runner.post_position,
                            placement=pos,
                            is_gallop=False,
                            is_dq=False,
                            km_time_sec=None,
                            track_condition=card.weather.track_condition,
                            shoeing=runner.current_shoeing,
                            equipment=list(runner.current_equipment),
                            field_size=active_field or len(race.runners),
                        ),
                    )
                )

        for h_key, ps in pending_history_updates:
            history_by_horse.setdefault(h_key, []).append(ps)

    logger.info(
        "Rekonstruoitu historia %d hevosen ja %d starttimerkinnän osalta aikajärjestyksessä.",
        len(history_by_horse),
        runners_enriched,
    )
    records.sort(key=lambda r: (r.date_str, r.race.race_number), reverse=True)
    return records


def _fetch_historical_preview_articles() -> List[Dict[str, str]]:
    """Hae julkisia ennakko- ja uutisartikkeleita RSS-syötteistä ja raviratojen WP-rajapinnoista."""
    articles = _fetch_feed_articles(timeout_sec=5.0)
    wp_sites = (
        "https://www.teivo.fi",
        "https://www.jokimaanravit.fi",
        "https://www.mikkelinravirata.fi",
        "https://www.turunhippos.fi",
    )
    for site in wp_sites:
        try:
            req = urllib.request.Request(
                f"{site}/wp-json/wp/v2/posts?per_page=30",
                headers={"User-Agent": "Raviavustaja/1.0"},
            )
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                posts = json.loads(resp.read().decode("utf-8", errors="ignore"))
            for p in posts or []:
                title = _strip_html(p.get("title", {}).get("rendered", ""))
                content = _strip_html(p.get("content", {}).get("rendered", ""))
                pub_date = str(p.get("date") or "")[:10]
                if content:
                    articles.append(
                        {"title": title, "text": f"{title}. {content}"[:4500], "date": pub_date, "url": site}
                    )
        except Exception:
            continue
    return articles


def harvest_historical_trainer_comments(
    records: List[BacktestRaceRecord],
    trainer_comments_path: Path,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Kerää ja analysoi historiallisista raveista saatavilla olevat valmentajakommentit
    erissä (Gemini API:lla jos GEMINI_API_KEY asetettu, muuten varamallilla) ja
    päivitä toteutuneet sijoitukset tiedostoon trainer_comments.json.
    """
    import os

    existing = load_trainer_comments(trainer_comments_path)
    existing_keys = {
        (r.get("date"), r.get("track"), r.get("race_number"), r.get("program_number"))
        for r in existing
    }

    articles = _fetch_historical_preview_articles()
    # Kartoitetaan artikkeleista hevosmaininnat lähellä artikkelin julkaisupäivää
    pending_items: List[Dict[str, Any]] = []
    rec_by_key: Dict[Tuple[str, str, int, int], BacktestRaceRecord] = {}

    for rec in records:
        rec_dt = datetime.strptime(rec.date_str, "%Y-%m-%d").date()
        matching_arts = []
        for art in articles:
            art_date = art.get("date")
            if art_date:
                try:
                    ad = datetime.strptime(art_date, "%Y-%m-%d").date()
                    if abs((rec_dt - ad).days) > 4:
                        continue
                except ValueError:
                    pass
            matching_arts.append(art)

        for horse in rec.race.runners:
            if horse.scratched:
                continue
            key = (rec.date_str, rec.track_name, rec.race.race_number, horse.program_number)
            if key in existing_keys:
                continue

            snippet = horse.raw_comment.strip()
            if not snippet and matching_arts:
                base_name = re.sub(r"\s*\([A-Z]{2,3}\)\s*$", "", horse.name).strip()
                if len(base_name) >= 5:
                    pat = re.compile(re.escape(base_name), re.IGNORECASE)
                    for art in matching_arts:
                        txt = art.get("text", "")
                        if pat.search(txt):
                            sents = re.split(r"(?<=[.!?])\s+", txt)
                            for idx, s in enumerate(sents):
                                if pat.search(s):
                                    snippet = " ".join(sents[max(0, idx - 1) : min(len(sents), idx + 2)])[:500]
                                    break
                            if snippet:
                                break
            if snippet:
                trainer = horse.trainer or horse.driver.name
                pending_items.append(
                    {
                        "key": key,
                        "race_number": rec.race.race_number,
                        "program_number": horse.program_number,
                        "horse_name": horse.name,
                        "trainer_name": trainer,
                        "comment": snippet,
                    }
                )
                rec_by_key[key] = rec

    added = 0
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    analyzed_map: Dict[Tuple[str, str, int, int], CommentAnalysis] = {}

    if pending_items and api_key:
        # Eräajo Gemini API:lle (25 kpl/erä ja 1 s viive API-rajojen kunnioittamiseksi)
        for i in range(0, len(pending_items), 25):
            chunk = pending_items[i : i + 25]
            payload_chunk = [
                {
                    "race_number": idx,
                    "program_number": it["program_number"],
                    "horse_name": it["horse_name"],
                    "trainer_name": it["trainer_name"],
                    "comment": it["comment"],
                }
                for idx, it in enumerate(chunk)
            ]
            try:
                rows = _call_gemini_batch(payload_chunk, api_key)
                for r in rows:
                    idx = int(r["race_number"])
                    if 0 <= idx < len(chunk):
                        it = chunk[idx]
                        analyzed_map[it["key"]] = CommentAnalysis(
                            race_number=it["key"][2],
                            program_number=it["program_number"],
                            horse_name=it["horse_name"],
                            trainer_name=it["trainer_name"],
                            raw_comment=it["comment"],
                            summary=str(r["summary"]).strip(),
                            score=max(-2, min(2, int(r["score"]))),
                            source="gemini",
                        )
            except Exception as exc:
                logger.warning("Gemini-eräanalyysi epäonnistui (%s), käytetään varamallia.", exc)
            time.sleep(1.0)

    for it in pending_items:
        key = it["key"]
        ca = analyzed_map.get(key) or _heuristic_comment_analysis(
            it["race_number"],
            it["program_number"],
            it["horse_name"],
            it["trainer_name"],
            it["comment"],
        )
        rec = rec_by_key[key]
        place = rec.outcome.placements.get(ca.program_number)
        if place is None and ca.program_number in rec.outcome.top2_set:
            place = 2
        existing.append(
            {
                "date": rec.date_str,
                "track": rec.track_name,
                "race_number": rec.race.race_number,
                "race_id": rec.race.race_id,
                "program_number": ca.program_number,
                "horse": ca.horse_name,
                "trainer": ca.trainer_name,
                "score": ca.score,
                "summary": ca.summary,
                "source": ca.source,
                "evaluated": True,
                "placement": place,
                "top2_hit": bool(ca.program_number in rec.outcome.top2_set),
                "top3_hit": bool(ca.program_number in rec.outcome.top3_set),
            }
        )
        added += 1

    save_trainer_comments(trainer_comments_path, existing)
    return existing, added


def _month_to_season(date_str: str) -> str:
    try:
        m = int(date_str.split("-")[1])
    except Exception:
        return "Tuntematon"
    for label, months in SEASONS.items():
        if m in months:
            return label
    return "Tuntematon"


def evaluate_backtest(
    records: List[BacktestRaceRecord],
    trainer_records: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Laske Kaksari-osumat, ROI %, kausittainen attribuuttien teho sekä luotettavimmat valmentajat."""
    total_races = len(records)
    races_with_picks = 0
    races_hit = 0
    total_bets = 0
    winning_bets = 0
    total_return = 0.0

    filter_grid = [
        ("D: Ankkuri >= 29% / SH >= 35%, P >= 10%, EV >= 1.10 (oletus, max 2)", None, 10.0, 1.10, 2),
        ("B: Ankkuri >= 25%, P >= 10%, EV >= 1.10 (vanha, max 2)", 25.0, 10.0, 1.10, 2),
        ("A: Ankkuri >= 22%, P >= 8%, EV >= 1.15 (max 2)", 22.0, 8.0, 1.15, 2),
        ("C: Ankkuri >= 20%, P >= 7%, EV >= 1.20 (max 2)", 20.0, 7.0, 1.20, 2),
        ("Vanha ilman ankkuria (EV >= 1.50, P >= 5%, max 3)", 0.0, 5.0, 1.50, 3),
    ]
    filter_stats: Dict[str, Dict[str, float]] = {
        label: {"bets": 0, "wins": 0, "ret": 0.0, "races_with_bets": 0, "races_hit": 0}
        for label, _, _, _, _ in filter_grid
    }

    factor_xs: Dict[str, List[float]] = {k: [] for k in FACTOR_LABELS}
    top2_ys: List[float] = []
    factor_pos_total: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}
    factor_pos_top2: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}

    # Kausittainen erittely
    season_data: Dict[str, Dict[str, Any]] = {
        s: {
            "races": 0,
            "bets": 0,
            "wins": 0,
            "ret": 0.0,
            "top2_ys": [],
            "factor_xs": {k: [] for k in FACTOR_LABELS},
        }
        for s in SEASONS
    }

    # Segmenttikohtainen tilastointi (rotu ja sarjataso)
    segment_data: Dict[str, Dict[str, Any]] = {}

    # Empiirinen valmentajatilasto kaikista 365 pv lähdöistä (kuka tuo hevoset useimmin Top-2/Top-3)
    emp_trainer: Dict[str, Dict[str, int]] = {}

    surprise_total = 0
    surprise_factor_pos: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}
    signal_top2_counts: Dict[str, int] = {}
    signal_total_counts: Dict[str, int] = {}

    for rec in records:
        win_pair = rec.outcome.top2_pair
        payout = rec.outcome.kaksari_payout or 0.0
        breed_code, tier_code = classify_race_segment(rec.race.name)
        seg_keys = [
            f"Rotu: {'Suomenhevoset' if breed_code == 'coldblood' else 'Lämminveriset'}",
            f"Sarja: {'Aloittelijat (<3k €)' if tier_code == 'novice' else ('Keskitaso (3-25k €)' if tier_code == 'mid' else 'Kokeneet (>25k €)')}",
        ]
        active_with_odds = [r for r in rec.race.runners if not r.scratched and r.win_odds and r.win_odds > 0]
        fav_top2 = 0
        has_fav = 0
        if active_with_odds:
            has_fav = 1
            fav_num = min(active_with_odds, key=lambda r: r.win_odds or 9999.0).program_number
            if fav_num in rec.outcome.top2_set:
                fav_top2 = 1

        for sk in seg_keys:
            sd = segment_data.setdefault(
                sk,
                {"races": 0, "fav_n": 0, "fav_top2": 0, "bets": 0, "wins": 0, "ret": 0.0},
            )
            sd["races"] += 1
            sd["fav_n"] += has_fav
            sd["fav_top2"] += fav_top2
            for p in rec.kaksari_picks:
                sd["bets"] += 1
                if win_pair and (p.runner1, p.runner2) == win_pair:
                    sd["wins"] += 1
                    sd["ret"] += payout

        season = _month_to_season(rec.date_str)
        if season in season_data:
            season_data[season]["races"] += 1

        if rec.kaksari_picks:
            races_with_picks += 1
            race_got_hit = False
            for p in rec.kaksari_picks:
                total_bets += 1
                if season in season_data:
                    season_data[season]["bets"] += 1
                if win_pair and (p.runner1, p.runner2) == win_pair:
                    winning_bets += 1
                    total_return += payout
                    race_got_hit = True
                    if season in season_data:
                        season_data[season]["wins"] += 1
                        season_data[season]["ret"] += payout
            if race_got_hit:
                races_hit += 1

        breed_rec, tier_rec = classify_race_segment(rec.race.name)
        for label, m_anch, m_prob, m_ev, m_max in filter_grid:
            grid_anchor = get_kaksari_anchor_min_pct(breed_rec, tier_rec) if m_anch is None else m_anch
            alt_picks = compute_kaksari_value_picks(
                rec.analyses,
                rec.race.kaksari_odds,
                min_prob_pct=m_prob,
                max_odds_limit=100.0 / m_prob if m_prob > 0 else 20.0,
                min_ev=m_ev,
                max_picks=m_max,
                anchor_min_pct=grid_anchor,
            )
            if alt_picks:
                st = filter_stats[label]
                st["races_with_bets"] += 1
                hit_here = False
                for p in alt_picks:
                    st["bets"] += 1
                    if win_pair and (p.runner1, p.runner2) == win_pair:
                        st["wins"] += 1
                        st["ret"] += payout
                        hit_here = True
                if hit_here:
                    st["races_hit"] += 1

        runner_trainer_map = {h.program_number: (h.trainer or h.driver.name) for h in rec.race.runners}
        for h in rec.analyses:
            if h.scratched:
                continue
            in_top2 = 1.0 if h.program_number in rec.outcome.top2_set else 0.0
            in_top3 = 1.0 if h.program_number in rec.outcome.top3_set else 0.0
            top2_ys.append(in_top2)
            if season in season_data:
                season_data[season]["top2_ys"].append(in_top2)

            t_name = runner_trainer_map.get(h.program_number, h.trainer_name or h.driver_name)
            if t_name:
                et = emp_trainer.setdefault(t_name, {"starts": 0, "top2": 0, "top3": 0})
                et["starts"] += 1
                et["top2"] += int(in_top2)
                et["top3"] += int(in_top3)

            for k in FACTOR_LABELS:
                sc = h.factors[k].score if k in h.factors else 0.0
                factor_xs[k].append(sc)
                if season in season_data:
                    season_data[season]["factor_xs"][k].append(sc)
                if sc > 0.05:
                    factor_pos_total[k] += 1
                    if in_top2 == 1.0:
                        factor_pos_top2[k] += 1

            for sig in h.positive_signals:
                signal_total_counts[sig] = signal_total_counts.get(sig, 0) + 1
                if in_top2 == 1.0:
                    signal_top2_counts[sig] = signal_top2_counts.get(sig, 0) + 1

            market_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            is_underbet = (0 < market_pct < 10.0) or (h.win_odds is not None and h.win_odds > 10.0)
            if in_top2 == 1.0 and is_underbet:
                surprise_total += 1
                for k in FACTOR_LABELS:
                    sc = h.factors[k].score if k in h.factors else 0.0
                    if sc > 0.05:
                        surprise_factor_pos[k] += 1

    base_top2_rate = (sum(top2_ys) / len(top2_ys) * 100.0) if top2_ys else 0.0
    factor_metrics: List[Dict[str, Any]] = []
    for k, label in FACTOR_LABELS.items():
        corr = _pearson_corr(factor_xs[k], top2_ys)
        pos_n = factor_pos_total[k]
        pos_rate = (factor_pos_top2[k] / pos_n * 100.0) if pos_n > 0 else 0.0
        factor_metrics.append(
            {
                "key": k,
                "label": label,
                "corr": corr,
                "pos_count": pos_n,
                "pos_top2_rate": pos_rate,
                "lift_pp": pos_rate - base_top2_rate,
                "surprise_pos_pct": (surprise_factor_pos[k] / surprise_total * 100.0) if surprise_total > 0 else 0.0,
            }
        )
    factor_metrics.sort(key=lambda m: m["corr"], reverse=True)

    seasonal_metrics: Dict[str, Dict[str, Any]] = {}
    for s_label, sd in season_data.items():
        if sd["races"] == 0:
            continue
        b = sd["bets"]
        r_sum = sd["ret"]
        roi = ((r_sum - b) / b * 100.0) if b > 0 else 0.0
        f_corrs = {
            k: _pearson_corr(sd["factor_xs"][k], sd["top2_ys"])
            for k in FACTOR_LABELS
        }
        seasonal_metrics[s_label] = {
            "races": sd["races"],
            "bets": b,
            "wins": sd["wins"],
            "roi_pct": roi,
            "factor_corrs": f_corrs,
        }

    signal_metrics: List[Dict[str, Any]] = []
    for sig, cnt in signal_total_counts.items():
        if cnt < 10:
            continue
        hits = signal_top2_counts.get(sig, 0)
        rate = hits / cnt * 100.0
        signal_metrics.append(
            {"signal": sig, "count": cnt, "top2_hits": hits, "top2_rate": rate, "lift_pp": rate - base_top2_rate}
        )
    signal_metrics.sort(key=lambda s: s["top2_rate"], reverse=True)

    # Luotettavimmat valmentajat kommenttihistoriasta
    comment_trainers: List[Dict[str, Any]] = []
    if trainer_records:
        unique_t = {str(r.get("trainer", "")).strip() for r in trainer_records if r.get("trainer")}
        for tn in unique_t:
            rel = compute_trainer_reliability(trainer_records, tn)
            if rel.positive_calls >= 1:
                comment_trainers.append(
                    {
                        "trainer": rel.trainer_name,
                        "calls": rel.positive_calls,
                        "top3_pct": rel.top3_pct,
                        "top2_pct": rel.top2_pct,
                        "multiplier": rel.reliability_multiplier,
                    }
                )
        comment_trainers.sort(key=lambda x: (x["top3_pct"], x["calls"]), reverse=True)

    # Empiirisesti menestyneimmät valmentajat (min 20 starttia 365 pv otoksessa)
    empirical_top_trainers: List[Dict[str, Any]] = []
    for tn, st in emp_trainer.items():
        if st["starts"] >= 20:
            empirical_top_trainers.append(
                {
                    "trainer": tn,
                    "starts": st["starts"],
                    "top2_pct": st["top2"] / st["starts"] * 100.0,
                    "top3_pct": st["top3"] / st["starts"] * 100.0,
                }
            )
    empirical_top_trainers.sort(key=lambda x: (x["top3_pct"], x["starts"]), reverse=True)

    roi_pct = ((total_return - total_bets) / total_bets * 100.0) if total_bets > 0 else 0.0
    return_pct = (total_return / total_bets * 100.0) if total_bets > 0 else 0.0
    bet_hit_rate = (winning_bets / total_bets * 100.0) if total_bets > 0 else 0.0
    race_hit_rate = (races_hit / races_with_picks * 100.0) if races_with_picks > 0 else 0.0

    return {
        "total_races": total_races,
        "total_runners": len(top2_ys),
        "base_top2_rate": base_top2_rate,
        "races_with_picks": races_with_picks,
        "races_hit": races_hit,
        "race_hit_rate": race_hit_rate,
        "total_bets": total_bets,
        "winning_bets": winning_bets,
        "bet_hit_rate": bet_hit_rate,
        "total_return": total_return,
        "return_pct": return_pct,
        "roi_pct": roi_pct,
        "surprise_total": surprise_total,
        "factor_metrics": factor_metrics,
        "seasonal_metrics": seasonal_metrics,
        "signal_metrics": signal_metrics,
        "filter_stats": filter_stats,
        "comment_trainers": comment_trainers[:10],
        "empirical_top_trainers": empirical_top_trainers[:10],
        "segment_metrics": segment_data,
    }


def print_backtest_report(summary: Dict[str, Any], days: int) -> None:
    """Tulosta selkeä yhteenveto terminaaliin."""
    print("\n" + "=" * 82)
    print(f"RAVIAVUSTAJA – LAAJA {days} PÄIVÄN BACKTEST (VAIN VAKITUISET MAAKUNTARADAT)")
    print("=" * 82)
    print(
        f"Aineisto: {summary['total_races']} ajettua lähtöä | "
        f"{summary['total_runners']} aktiivista hevosta | "
        f"Perustaso Top-2: {summary['base_top2_rate']:.1f} %"
    )
    print("-" * 82)
    print("1. KAKSARI-YLIKERTOIMIEN OSUMATARKKUUS JA PALAUTUS (ROI)")
    print(
        f"  Suosituksia: {summary['total_bets']} paria ({summary['races_with_picks']} lähdössä) | "
        f"Osumat: {summary['winning_bets']} kpl ({summary['bet_hit_rate']:.2f} % / pari, "
        f"{summary['race_hit_rate']:.1f} % / pelattu lähtö)"
    )
    print(
        f"  Panos: {summary['total_bets']:.0f} yks. | Palautus: {summary['total_return']:.2f} yks. | "
        f"Palautus-%: {summary['return_pct']:.1f} % | ROI: {summary['roi_pct']:+.1f} %"
    )
    print("\n  Kynnysarvojen herkkyysvertailu:")
    for label, st in summary["filter_stats"].items():
        b, w, r = int(st["bets"]), int(st["wins"]), st["ret"]
        roi = ((r - b) / b * 100.0) if b > 0 else 0.0
        hr = (w / b * 100.0) if b > 0 else 0.0
        print(f"    - {label:<36} | Parit: {b:>5} | Osumat: {w:>3} ({hr:>5.1f} %) | ROI: {roi:+6.1f} %")

    print("-" * 82)
    print(f"2. ATTRIBUUTTIEN TEHO KOKO VUODEN OTANNASSA (yllättäjiä {summary['surprise_total']} kpl)")
    print(
        f"  {'Attribuutti':<26} | {'Korr. r':>7} | {'Top-2 (>0.05)':>13} | "
        f"{'Etu vs ka':>9} | {'Yllättäjissä':>12}"
    )
    print("  " + "-" * 76)
    for m in summary["factor_metrics"]:
        print(
            f"  {m['label']:<26} | {m['corr']:>+7.3f} | "
            f"{m['pos_top2_rate']:>11.1f} % | {m['lift_pp']:>+7.1f} %-y | "
            f"{m['surprise_pos_pct']:>10.1f} %"
        )

    if summary["seasonal_metrics"]:
        print("\n3. VUODENAIKOJEN VÄLINEN VERTAILU (Kaksari-ROI ja vahvin/heikoin attribuutti)")
        for s_label, sm in summary["seasonal_metrics"].items():
            sorted_fc = sorted(sm["factor_corrs"].items(), key=lambda kv: kv[1], reverse=True)
            best_k, best_r = sorted_fc[0]
            worst_k, worst_r = sorted_fc[-1]
            print(
                f"  - {s_label:<22} | Lähdöt: {sm['races']:>4} | Parit: {sm['bets']:>3} "
                f"(osumat {sm['wins']:>2}) | ROI: {sm['roi_pct']:+6.1f} % | "
                f"Vahvin: {FACTOR_LABELS[best_k]} ({best_r:+.3f}), Heikoin: {FACTOR_LABELS[worst_k]} ({worst_r:+.3f})"
            )

    if summary["signal_metrics"]:
        print("\n4. YKSITTÄISTEN SIGNAALIEN TOP-2 OSUMATARKKUUS (min. 10 esiintymää)")
        for s in summary["signal_metrics"]:
            print(
                f"  - {s['signal']:<30} | {s['top2_hits']:>4}/{s['count']:<4} "
                f"({s['top2_rate']:>5.1f} %, {s['lift_pp']:>+5.1f} %-yks.)"
            )

    print("\n5. LUOTETTAVIMMAT VALMENTAJAT")
    if summary["comment_trainers"]:
        print("  Kommenttihistorian (+1/+2) osumatarkkuus:")
        for ct in summary["comment_trainers"]:
            print(
                f"    - {ct['trainer']:<24} | Top-3: {ct['top3_pct']:>5.1f} % | "
                f"Top-2: {ct['top2_pct']:>5.1f} % ({ct['calls']} arviota, kerroin {ct['multiplier']:.2f}x)"
            )
    else:
        print("  Kommenttihistoriassa ei vielä arvioituja julkisia kommentteja; näytetään 365 pv tallien kärki (min. 20 starttia):")
    for et in summary["empirical_top_trainers"][:8]:
        print(
            f"    - {et['trainer']:<24} | Startit: {et['starts']:>3} | "
            f"Top-3: {et['top3_pct']:>5.1f} % | Top-2: {et['top2_pct']:>5.1f} %"
        )

    if summary.get("segment_metrics"):
        print("\n5B. SEGMENTTIKOHTAINEN VERTAILU (ROTU & SARJATASO)")
        for sk, sd in summary["segment_metrics"].items():
            b = int(sd["bets"])
            w = int(sd["wins"])
            r_sum = sd["ret"]
            roi = ((r_sum - b) / b * 100.0) if b > 0 else 0.0
            hr = (w / b * 100.0) if b > 0 else 0.0
            fav_r = (sd["fav_top2"] / sd["fav_n"] * 100.0) if sd["fav_n"] > 0 else 0.0
            print(
                f"  - {sk:<28} | Lähdöt: {sd['races']:>4} | Suosikki Top-2: {fav_r:>5.1f} % | "
                f"Kaksari: {w:>2}/{b:<4} ({hr:>5.2f} %) | ROI: {roi:+6.1f} %"
            )

    print("-" * 82)
    print("6. LOPULLINEN PAINOEHDOTUS analyzer.py-TIEDOSTOON:")
    strongest = [m for m in summary["factor_metrics"] if m["corr"] >= 0.08]
    weakest = [m for m in summary["factor_metrics"] if m["corr"] <= 0.04]
    if strongest:
        print("  + Vahvimmat koko vuoden muuttujat: " + ", ".join(f"{m['label']} (r={m['corr']:+.3f})" for m in strongest))
    if weakest:
        print("  - Matalimman korrelaation muuttujat: " + ", ".join(f"{m['label']} (r={m['corr']:+.3f})" for m in weakest))
    print("=" * 82 + "\n")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Raviavustajan historiallinen Kaksari-backtest")
    parser.add_argument("--days", type=int, default=21, help="Montako päivää taaksepäin haetaan (esim. 365)")
    parser.add_argument("--end-date", help="Päättymispäivä YYYY-MM-DD (oletus: tänään)")
    parser.add_argument("--min-prob", type=float, default=10.0, help="Kaksarin minimi osumistodennäköisyys %% (oletus 10.0)")
    parser.add_argument("--min-ev", type=float, default=1.10, help="Kaksarin minimi odotusarvo EV (oletus 1.10)")
    parser.add_argument("--max-picks", type=int, default=2, help="Maksimiparit per lähtö (oletus 2)")
    parser.add_argument("--anchor-min", type=float, default=None, help="Ohita segmenttikohtainen ankkuriraja (oletus: LV 29.0 / SH Kokeneet 35.0)")
    parser.add_argument("--delay", type=float, default=0.12, help="Polite-viive sekunneissa ravikorttien välillä")
    parser.add_argument("--include-all-tracks", action="store_true", help="Sisällytä myös pienet kesäradat")
    parser.add_argument("--skip-comments", action="store_true", help="Ohita tallikommenttien eräanalyysi")
    parser.add_argument("--no-cache", action="store_true", help="Älä käytä paikallista .backtest_cache-välimuistia")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    trainer_path = Path(__file__).resolve().parent / "trainer_comments.json"
    trainer_records = load_trainer_comments(trainer_path)

    records = fetch_historical_records(
        days=args.days,
        end_date_str=args.end_date,
        min_prob_pct=args.min_prob,
        min_ev=args.min_ev,
        max_picks=args.max_picks,
        use_cache=not args.no_cache,
        major_tracks_only=not args.include_all_tracks,
        delay_sec=args.delay,
        trainer_records=trainer_records,
        anchor_min_pct=args.anchor_min,
    )

    if not args.skip_comments and records:
        trainer_records, added_comments = harvest_historical_trainer_comments(records, trainer_path)
        if added_comments > 0:
            logger.info("Tallennettiin %d historiallista kommenttiarviota tiedostoon %s.", added_comments, trainer_path)

    summary = evaluate_backtest(records, trainer_records=trainer_records)
    print_backtest_report(summary, days=args.days)

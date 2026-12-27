"""Historiallinen backtest-työkalu Suomen raveihin Veikkauksen Toto-rajapinnasta."""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analyzer import analyze_race, compute_kaksari_value_picks
from data_fetcher import VeikkausTotoClient
from models import HorseAnalysis, Race, RaceCard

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


@dataclass
class RaceOutcome:
    """Ajetun lähdön virallinen lopputulos (1. ja 2. sija sekä Kaksari-kerroin)."""

    race_number: int
    race_id: int
    top2_pair: Optional[Tuple[int, int]] = None  # järjestetty pari (a, b)
    top2_set: set[int] = field(default_factory=set)
    kaksari_payout: Optional[float] = None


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
    """Hae lähdön virallinen 1. ja 2. sija sekä toteutunut Kaksari-kerroin."""
    outcome = RaceOutcome(race_number=race.race_number, race_id=race.race_id or 0)
    if not race.race_id:
        return outcome

    # 1. Virallinen järjestys /race/{raceId}/results -rajapinnasta
    p1: Optional[int] = None
    p2: Optional[int] = None
    try:
        res_raw = client._get_json(f"/race/{race.race_id}/results")
        for item in res_raw.get("results", []) or []:
            pos = item.get("position")
            sn = item.get("startNumber")
            if pos == 1 and sn and p1 is None:
                p1 = int(sn)
            elif pos == 2 and sn and p2 is None:
                p2 = int(sn)
    except Exception:
        pass

    # Varalla toteResultString (esim. "6-9-10")
    if (p1 is None or p2 is None) and tote_result_string:
        parts = [p.strip() for p in tote_result_string.split("-") if p.strip().isdigit()]
        if len(parts) >= 2:
            p1 = int(parts[0])
            p2 = int(parts[1])

    if p1 is not None and p2 is not None:
        a, b = min(p1, p2), max(p1, p2)
        outcome.top2_pair = (a, b)
        outcome.top2_set = {a, b}

    # 2. Toteutunut Kaksari-kerroin /pool/{kakPoolId}/results -rajapinnasta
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
    min_prob_pct: float = 5.0,
    min_ev: float = 1.50,
    max_picks: int = 3,
    use_cache: bool = True,
    cache_dir: str = ".backtest_cache",
) -> List[BacktestRaceRecord]:
    """Hae ja analysoi viimeisten `days` päivän aikana ajetut suomalaiset ravilähdöt."""
    client = VeikkausTotoClient(timeout_sec=15.0)
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d").date() if end_date_str else date.today()
    cache_root = Path(__file__).resolve().parent / cache_dir
    if use_cache:
        cache_root.mkdir(parents=True, exist_ok=True)

    records: List[BacktestRaceRecord] = []
    finished_statuses = {"OFFICIAL", "FINISHED", "RESULTS"}

    for offset in range(days):
        d_str = (end_dt - timedelta(days=offset)).isoformat()
        try:
            cards = client.fetch_cards_for_date(d_str)
        except Exception as exc:
            logger.debug("Päivän %s korttien haku epäonnistui: %s", d_str, exc)
            continue

        fi_cards = [
            c
            for c in cards
            if not c.get("cancelled", False)
            and str(c.get("country", "")).upper() in {"FI", "FIN", ""}
            and str(c.get("raceType", "TROTTING")).upper() != "GALLOP"
        ]
        if not fi_cards:
            continue

        for c_meta in fi_cards:
            card_id = c_meta.get("cardId") or c_meta.get("id")
            track_name = str(c_meta.get("trackName") or c_meta.get("name") or "")
            cache_file = cache_root / f"{d_str}_{card_id}.json"

            # Tarkistetaan ensin välimuisti
            if use_cache and cache_file.is_file():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    records.extend(_deserialize_card_records(cached, min_prob_pct, min_ev, max_picks))
                    continue
                except Exception:
                    pass

            logger.info("Haetaan historiadata: %s %s (cardId %s)...", d_str, track_name, card_id)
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
                continue

            card_records: List[BacktestRaceRecord] = []
            for race in race_card.races:
                if str(race.race_status or "").upper() not in finished_statuses:
                    continue
                outcome = fetch_race_outcome(
                    client,
                    race,
                    tote_result_string=tote_res_by_race.get(race.race_number, ""),
                )
                if not outcome.top2_pair:
                    continue

                _strip_future_starts(race, d_str)
                ra = analyze_race(race, race_card)
                picks = compute_kaksari_value_picks(
                    ra.analyses,
                    race.kaksari_odds,
                    min_prob_pct=min_prob_pct,
                    max_odds_limit=20.0,
                    min_ev=min_ev,
                    max_picks=max_picks,
                )
                card_records.append(
                    BacktestRaceRecord(
                        date_str=d_str,
                        track_name=race_card.track_name,
                        race=race,
                        analyses=ra.analyses,
                        outcome=outcome,
                        kaksari_picks=picks,
                    )
                )

            if use_cache and card_records:
                _save_card_cache(cache_file, race_card, card_records)
            records.extend(card_records)
            time.sleep(0.15)

    return records


def _save_card_cache(cache_file: Path, race_card: RaceCard, records: List[BacktestRaceRecord]) -> None:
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
                    "race_number": rec.race.race_number,
                    "name": rec.race.name,
                    "start_time": rec.race.start_time,
                    "distance_m": rec.race.distance_m,
                    "start_method": rec.race.start_method,
                    "prize_eur": rec.race.prize_eur,
                    "track_name": rec.race.track_name,
                    "race_id": rec.race.race_id,
                    "win_pool_id": rec.race.win_pool_id,
                    "kaksari_pool_id": rec.race.kaksari_pool_id,
                    "kaksari_odds": rec.race.kaksari_odds,
                    "toto_pool_name": rec.race.toto_pool_name,
                    "toto_pool_id": rec.race.toto_pool_id,
                    "race_status": rec.race.race_status,
                    "start_timestamp_ms": rec.race.start_timestamp_ms,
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
                    for h in rec.race.runners
                ],
                "outcome": {
                    "top2_pair": list(rec.outcome.top2_pair) if rec.outcome.top2_pair else None,
                    "kaksari_payout": rec.outcome.kaksari_payout,
                },
            }
            for rec in records
        ],
    }
    cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _deserialize_card_records(
    cached: Dict[str, Any],
    min_prob_pct: float,
    min_ev: float,
    max_picks: int,
) -> List[BacktestRaceRecord]:
    from models import DriverStats, HorseEntry, PastStart, WeatherInfo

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
        outcomes.append(
            RaceOutcome(
                race_number=r_obj.race_number,
                race_id=r_obj.race_id or 0,
                top2_pair=t2,
                top2_set=set(t2) if t2 else set(),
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

    records: List[BacktestRaceRecord] = []
    for race, outcome in zip(race_objs, outcomes):
        _strip_future_starts(race, card.date_str)
        ra = analyze_race(race, card)
        picks = compute_kaksari_value_picks(
            ra.analyses,
            race.kaksari_odds,
            min_prob_pct=min_prob_pct,
            max_odds_limit=20.0,
            min_ev=min_ev,
            max_picks=max_picks,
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
    return records


def evaluate_backtest(records: List[BacktestRaceRecord]) -> Dict[str, Any]:
    """Laske Kaksari-osumat, ROI %, sekä attribuuttien teho kaikissa lähdöissä ja yllättäjissä."""
    total_races = len(records)
    races_with_picks = 0
    races_hit = 0
    total_bets = 0
    winning_bets = 0
    total_return = 0.0

    # Suodatusherkkyys eri EV- ja tod.näk.-rajoilla
    filter_grid = [
        ("EV >= 1.50, P >= 5% (uusi oletus, top 3)", 5.0, 1.50, 3),
        ("EV >= 1.40, P >= 5% (top 3)", 5.0, 1.40, 3),
        ("EV >= 1.25, P >= 5%", 5.0, 1.25, 5),
        ("EV >= 1.10, P >= 4% (vanha)", 4.0, 1.10, 5),
        ("EV >= 1.30, P >= 6% (top 3)", 6.0, 1.30, 3),
    ]
    filter_stats: Dict[str, Dict[str, float]] = {
        label: {"bets": 0, "wins": 0, "ret": 0.0, "races_with_bets": 0, "races_hit": 0}
        for label, _, _, _ in filter_grid
    }

    # Attribuuttiseuranta kaikille aktiivisille hevosille
    factor_xs: Dict[str, List[float]] = {k: [] for k in FACTOR_LABELS}
    top2_ys: List[float] = []
    factor_pos_total: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}
    factor_pos_top2: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}

    # Alipelattujen Kaksari-yllättäjien seuranta (pelattu < 10 % tai kerroin > 10)
    surprise_total = 0
    surprise_factor_sum: Dict[str, float] = {k: 0.0 for k in FACTOR_LABELS}
    surprise_factor_pos: Dict[str, int] = {k: 0 for k in FACTOR_LABELS}
    signal_top2_counts: Dict[str, int] = {}
    signal_total_counts: Dict[str, int] = {}

    for rec in records:
        win_pair = rec.outcome.top2_pair
        payout = rec.outcome.kaksari_payout or 0.0

        if rec.kaksari_picks:
            races_with_picks += 1
            race_got_hit = False
            for p in rec.kaksari_picks:
                total_bets += 1
                if win_pair and (p.runner1, p.runner2) == win_pair:
                    winning_bets += 1
                    total_return += payout
                    race_got_hit = True
            if race_got_hit:
                races_hit += 1

        # Herkkyysanalyysi muille suodatuskynnyksille
        for label, m_prob, m_ev, m_max in filter_grid:
            alt_picks = compute_kaksari_value_picks(
                rec.analyses,
                rec.race.kaksari_odds,
                min_prob_pct=m_prob,
                max_odds_limit=20.0 if m_prob >= 5.0 else 25.0,
                min_ev=m_ev,
                max_picks=m_max,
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

        # Hevoskohtaiset attribuutit
        for h in rec.analyses:
            if h.scratched:
                continue
            in_top2 = 1.0 if h.program_number in rec.outcome.top2_set else 0.0
            top2_ys.append(in_top2)

            for k in FACTOR_LABELS:
                sc = h.factors[k].score if k in h.factors else 0.0
                factor_xs[k].append(sc)
                if sc > 0.05:
                    factor_pos_total[k] += 1
                    if in_top2 == 1.0:
                        factor_pos_top2[k] += 1

            for sig in h.positive_signals:
                signal_total_counts[sig] = signal_total_counts.get(sig, 0) + 1
                if in_top2 == 1.0:
                    signal_top2_counts[sig] = signal_top2_counts.get(sig, 0) + 1

            # Alipelattu Kaksari-yllättäjä (pelattu < 10 % tai voittajakerroin > 10)
            market_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            is_underbet = (0 < market_pct < 10.0) or (h.win_odds is not None and h.win_odds > 10.0)
            if in_top2 == 1.0 and is_underbet:
                surprise_total += 1
                for k in FACTOR_LABELS:
                    sc = h.factors[k].score if k in h.factors else 0.0
                    surprise_factor_sum[k] += sc
                    if sc > 0.05:
                        surprise_factor_pos[k] += 1

    base_top2_rate = (sum(top2_ys) / len(top2_ys) * 100.0) if top2_ys else 0.0
    factor_metrics: List[Dict[str, Any]] = []
    for k, label in FACTOR_LABELS.items():
        corr = _pearson_corr(factor_xs[k], top2_ys)
        pos_n = factor_pos_total[k]
        pos_rate = (factor_pos_top2[k] / pos_n * 100.0) if pos_n > 0 else 0.0
        lift = pos_rate - base_top2_rate
        surp_pct = (surprise_factor_pos[k] / surprise_total * 100.0) if surprise_total > 0 else 0.0
        surp_avg = (surprise_factor_sum[k] / surprise_total) if surprise_total > 0 else 0.0
        factor_metrics.append(
            {
                "key": k,
                "label": label,
                "corr": corr,
                "pos_count": pos_n,
                "pos_top2_rate": pos_rate,
                "lift_pp": lift,
                "surprise_pos_pct": surp_pct,
                "surprise_avg_score": surp_avg,
            }
        )
    factor_metrics.sort(key=lambda m: m["corr"], reverse=True)

    signal_metrics: List[Dict[str, Any]] = []
    for sig, cnt in signal_total_counts.items():
        if cnt < 5:
            continue
        hits = signal_top2_counts.get(sig, 0)
        rate = hits / cnt * 100.0
        signal_metrics.append(
            {
                "signal": sig,
                "count": cnt,
                "top2_hits": hits,
                "top2_rate": rate,
                "lift_pp": rate - base_top2_rate,
            }
        )
    signal_metrics.sort(key=lambda s: s["top2_rate"], reverse=True)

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
        "signal_metrics": signal_metrics,
        "filter_stats": filter_stats,
    }


def print_backtest_report(summary: Dict[str, Any], days: int) -> None:
    """Tulosta selkeä yhteenveto terminaaliin."""
    print("\n" + "=" * 78)
    print(f"RAVIAVUSTAJA – HISTORIALLINEN KAKSARI-BACKTEST (viimeiset {days} pv)")
    print("=" * 78)
    print(
        f"Aineisto: {summary['total_races']} ajettua lähtöä | "
        f"{summary['total_runners']} aktiivista hevosta | "
        f"Perustaso Top-2: {summary['base_top2_rate']:.1f} %"
    )
    print("-" * 78)
    print("1. KAKSARI-YLIKERTOIMIEN OSUMATARKKUUS JA TEOREETTINEN PALAUTUS (ROI)")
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
        b = int(st["bets"])
        w = int(st["wins"])
        r = st["ret"]
        roi = ((r - b) / b * 100.0) if b > 0 else 0.0
        hr = (w / b * 100.0) if b > 0 else 0.0
        print(f"    - {label:<30} | Parit: {b:>4} | Osumat: {w:>2} ({hr:>5.1f} %) | ROI: {roi:+6.1f} %")

    print("-" * 78)
    print(f"2. ATTRIBUUTTIEN TEHO JA KORRELAATIO TOP-2 SIJOITUKSIIN (yllättäjiä {summary['surprise_total']} kpl)")
    print(
        f"  {'Attribuutti':<26} | {'Korr. r':>7} | {'Top-2 (>0.05)':>13} | "
        f"{'Etu vs ka':>9} | {'Yllättäjissä':>12}"
    )
    print("  " + "-" * 74)
    for m in summary["factor_metrics"]:
        print(
            f"  {m['label']:<26} | {m['corr']:>+7.3f} | "
            f"{m['pos_top2_rate']:>11.1f} % | {m['lift_pp']:>+7.1f} %-y | "
            f"{m['surprise_pos_pct']:>10.1f} %"
        )

    if summary["signal_metrics"]:
        print("\n  Yksittäisten positiivisten signaalien Top-2 osumatarkkuus (min. 5 esiintymää):")
        for s in summary["signal_metrics"]:
            print(
                f"    - {s['signal']:<30} | {s['top2_hits']:>3}/{s['count']:<3} "
                f"({s['top2_rate']:>5.1f} %, {s['lift_pp']:>+5.1f} %-yks.)"
            )

    print("-" * 78)
    print("3. KONKREETTISET SÄÄTÖEHDOTUKSET:")
    strongest = [m for m in summary["factor_metrics"] if m["corr"] >= 0.05]
    weakest = [m for m in summary["factor_metrics"] if m["corr"] <= 0.01]
    if strongest:
        top_names = ", ".join(f"{m['label']} (r={m['corr']:+.3f})" for m in strongest[:3])
        print(f"  + Vahvimmat ennustajat: {top_names} → nosta painoa analyzer.py:ssä (+15–25 %).")
    if weakest:
        weak_names = ", ".join(f"{m['label']} (r={m['corr']:+.3f})" for m in weakest)
        print(f"  - Heikoimmat / kohinaiset muuttujat: {weak_names} → laske painoa tai tiukenna kynnystä.")

    best_filter = max(
        summary["filter_stats"].items(),
        key=lambda kv: (((kv[1]["ret"] - kv[1]["bets"]) / kv[1]["bets"] * 100.0) if kv[1]["bets"] >= 10 else -999.0),
    )
    bf_b = int(best_filter[1]["bets"])
    bf_roi = ((best_filter[1]["ret"] - bf_b) / bf_b * 100.0) if bf_b > 0 else 0.0
    print(f"  * Paras Kaksari-suodatus tässä otoksessa: '{best_filter[0]}' (ROI {bf_roi:+.1f} %, {bf_b} paria).")
    print("=" * 78 + "\n")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Raviavustajan historiallinen Kaksari-backtest")
    parser.add_argument("--days", type=int, default=21, help="Montako päivää taaksepäin haetaan (oletus 21)")
    parser.add_argument("--end-date", help="Päättymispäivä YYYY-MM-DD (oletus: tänään)")
    parser.add_argument("--min-prob", type=float, default=5.0, help="Kaksarin minimi osumistodennäköisyys %% (oletus 5.0)")
    parser.add_argument("--min-ev", type=float, default=1.50, help="Kaksarin minimi odotusarvo EV (oletus 1.50)")
    parser.add_argument("--max-picks", type=int, default=3, help="Maksimiparit per lähtö (oletus 3)")
    parser.add_argument("--no-cache", action="store_true", help="Älä käytä paikallista .backtest_cache-välimuistia")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    records = fetch_historical_records(
        days=args.days,
        end_date_str=args.end_date,
        min_prob_pct=args.min_prob,
        min_ev=args.min_ev,
        max_picks=args.max_picks,
        use_cache=not args.no_cache,
    )
    summary = evaluate_backtest(records)
    print_backtest_report(summary, days=args.days)

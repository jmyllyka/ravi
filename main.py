"""Raviavustajan pääohjelma: datan haku, analyysi, yllättäjät, HTML-raportti ja Gmail-ilmoitus."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional


def _load_dotenv(env_path: Path) -> None:
    """Lataa valinnainen .env-tiedosto ympäristömuuttujiin (ilman ulkoisia kirjastoja)."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val

from analyzer import analyze_race_card
from comment_analyzer import analyze_card_comments
from data_fetcher import (
    VeikkausTotoClient,
    build_demo_race_card,
    load_race_card_from_json,
)
from mailer import send_summary_email
from trainer_tracker import (
    load_trainer_comments,
    record_card_comments,
    save_trainer_comments,
    update_historical_outcomes,
)
from upset_detector import build_daily_report
from web_generator import generate_web_report

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("raviavustaja")


def _apply_opening_odds(report: Any, opening_path: Path, drop_threshold_pct: float = 25.0) -> None:
    """
    Lue tai tallenna päivän ensimmäiset voittajakertoimet tiedostoon opening_odds.json
    ja merkitse yli 25 % pudonneet kertoimet tägillä KERROIN LASKUSSA.
    """
    card = report.race_card
    existing: Dict[str, Any] = {}
    if opening_path.is_file():
        try:
            loaded = json.loads(opening_path.read_text(encoding="utf-8"))
            if (
                loaded.get("date_str") == card.date_str
                and str(loaded.get("track_name", "")).lower() == card.track_name.lower()
            ):
                existing = loaded
        except Exception as exc:
            logger.warning("Avauskerrointen luku epäonnistui (%s), luodaan uusi.", exc)

    races_map: Dict[str, Dict[str, float]] = dict(existing.get("races") or {})

    for ra in report.race_analyses:
        r_key = str(ra.race.race_number)
        race_openings = dict(races_map.get(r_key) or {})
        for h in ra.analyses:
            if h.scratched:
                continue
            h_key = str(h.program_number)
            if h_key not in race_openings and h.win_odds and h.win_odds > 0:
                race_openings[h_key] = round(float(h.win_odds), 2)

            opening = race_openings.get(h_key)
            if opening and opening > 0:
                h.opening_win_odds = float(opening)
                if h.win_odds and h.win_odds > 0:
                    drop_pct = (opening - h.win_odds) / opening * 100.0
                    h.odds_drop_pct = round(drop_pct, 1)
                    if drop_pct > drop_threshold_pct:
                        h.is_odds_dropping = True
        races_map[r_key] = race_openings

    payload = {
        "date_str": card.date_str,
        "track_name": card.track_name,
        "card_id": card.card_id,
        "updated_at": existing.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "races": races_map,
    }
    opening_path.parent.mkdir(parents=True, exist_ok=True)
    opening_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_toto_odds_json(report: Any, target_path: Path) -> None:
    """Tallenna tuoreimmat Toto-peliprosentit ja kertoimet kevyeen JSON-tiedostoon selainta varten."""
    card = report.race_card
    races_payload: Dict[str, Any] = {}
    for ra in report.race_analyses:
        r = ra.race
        runners_payload: Dict[str, Any] = {}
        for h in ra.analyses:
            runners_payload[str(h.program_number)] = {
                "betting_share_pct": h.betting_share_pct,
                "win_odds": h.win_odds,
                "opening_win_odds": h.opening_win_odds,
                "odds_drop_pct": h.odds_drop_pct,
                "is_odds_dropping": h.is_odds_dropping,
                "toto_pool_name": h.toto_pool_name,
                "toto_pool_pct": h.toto_pool_pct,
                "scratched": h.scratched,
            }
        races_payload[str(r.race_number)] = {
            "race_id": r.race_id,
            "win_pool_id": r.win_pool_id,
            "kaksari_pool_id": r.kaksari_pool_id,
            "kaksari_odds": r.kaksari_odds,
            "toto_pool_name": r.toto_pool_name,
            "toto_pool_id": r.toto_pool_id,
            "race_status": r.race_status,
            "start_timestamp_ms": r.start_timestamp_ms,
            "runners": runners_payload,
        }

    payload = {
        "date_str": card.date_str,
        "track_name": card.track_name,
        "card_id": card.card_id,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "races": races_payload,
    }
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _settle_prediction_race_outcome(race_dict: Dict[str, Any], client: VeikkausTotoClient) -> bool:
    """Täydennä aiemmin tallennetun lähdön viralliset 1.–3. sijat ja Kaksari-kerroin."""
    race_id = race_dict.get("race_id")
    if not race_id:
        return False
    try:
        res_raw = client._get_json(f"/race/{race_id}/results")
    except Exception:
        return False

    placements: Dict[str, int] = {}
    p1 = p2 = None
    for item in res_raw.get("results", []) or []:
        pos = item.get("position")
        sn = item.get("startNumber")
        if pos and sn:
            pos_i, sn_i = int(pos), int(sn)
            placements.setdefault(str(sn_i), pos_i)
            if pos_i == 1 and p1 is None:
                p1 = sn_i
            elif pos_i == 2 and p2 is None:
                p2 = sn_i

    if p1 is None or p2 is None:
        return False

    kaksari_payout = None
    k_pool_id = race_dict.get("kaksari_pool_id")
    if k_pool_id:
        try:
            kres = client._get_json(f"/pool/{k_pool_id}/results")
            for item in kres.get("results", []) or []:
                if item.get("refund"):
                    continue
                prob = item.get("probable") or item.get("probableOdds")
                if prob and float(prob) > 0:
                    val = float(prob)
                    kaksari_payout = round(val / 100.0 if val >= 100 else val, 2)
                    break
        except Exception:
            pass

    race_dict["outcome"] = {
        "winner": p1,
        "top2_pair": sorted([p1, p2]),
        "placements": placements,
        "kaksari_payout": kaksari_payout,
    }
    return True


def compute_live_tracking_stats(history_path: Path) -> Dict[str, Any]:
    """Laske toteutunut ROI ja osumatarkkuus kertyneestä predictions_history.json-kirjanpidosta."""
    stats: Dict[str, Any] = {
        "updated_at": "",
        "settled_cards": 0,
        "settled_races": 0,
        "all_kaksari": {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "return_units": 0.0, "roi_pct": 0.0},
        "strong_kaksari": {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "return_units": 0.0, "roi_pct": 0.0},
        "kaksari": {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "return_units": 0.0, "roi_pct": 0.0},
        "surprise_kaksari": {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "return_units": 0.0, "roi_pct": 0.0},
        "v_game": {
            "banker_bets": 0,
            "banker_wins": 0,
            "banker_win_pct": 0.0,
            "idea_bets": 0,
            "idea_wins": 0,
            "idea_win_pct": 0.0,
            "idea_avg_bet_pct": 0.0,
        },
        "settled_outcomes": {},
    }
    if not history_path.is_file():
        return stats
    try:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
        cards = raw.get("cards", []) if isinstance(raw, dict) else []
        stats["updated_at"] = str(raw.get("updated_at") or "") if isinstance(raw, dict) else ""
    except Exception:
        return stats

    idea_v_pct_sum = 0.0
    settled_card_keys: set[str] = set()

    for card in cards:
        c_date = str(card.get("date_str") or "")
        c_track = str(card.get("track_name") or "")
        c_key = f"{c_date}_{c_track}"
        for race in card.get("races", []) or []:
            outcome = race.get("outcome")
            if not isinstance(outcome, dict) or not outcome.get("top2_pair"):
                continue

            settled_card_keys.add(c_key)
            stats["settled_races"] += 1

            win_pair = tuple(sorted(int(x) for x in outcome["top2_pair"]))
            payout = float(outcome.get("kaksari_payout") or 0.0)
            race_num = race.get("race_number")
            if c_date and c_track and race_num is not None:
                stats["settled_outcomes"][f"{c_date}_{c_track}_L{race_num}"] = {
                    "top2_pair": list(win_pair),
                    "kaksari_payout": payout,
                }

            placements = outcome.get("placements") or {}
            winner_num = outcome.get("winner")
            if winner_num is None and isinstance(placements, dict):
                for sn_k, pos_v in placements.items():
                    if pos_v == 1 and str(sn_k).isdigit():
                        winner_num = int(sn_k)
                        break

            bucket = stats["surprise_kaksari"] if race.get("is_novice") else stats["kaksari"]
            is_strong = race.get("kaksari_tier_key") == "strong"
            for p in race.get("kaksari_picks") or []:
                pair_parts = [int(x) for x in str(p.get("pair") or "").split("-") if x.strip().isdigit()]
                won = len(pair_parts) == 2 and tuple(sorted(pair_parts)) == win_pair and payout > 0
                for tgt in (bucket, stats["all_kaksari"]):
                    tgt["bets"] += 1
                    if won:
                        tgt["wins"] += 1
                        tgt["return_units"] += payout
                if is_strong:
                    stats["strong_kaksari"]["bets"] += 1
                    if won:
                        stats["strong_kaksari"]["wins"] += 1
                        stats["strong_kaksari"]["return_units"] += payout

            if winner_num is not None:
                for bn in race.get("v_bankers") or []:
                    stats["v_game"]["banker_bets"] += 1
                    if int(bn) == int(winner_num):
                        stats["v_game"]["banker_wins"] += 1

                for idea in race.get("v_ideas") or []:
                    prog = int(idea.get("program_number") or 0)
                    if prog <= 0:
                        continue
                    stats["v_game"]["idea_bets"] += 1
                    idea_v_pct_sum += float(idea.get("v_pct") or 0.0)
                    if prog == int(winner_num):
                        stats["v_game"]["idea_wins"] += 1

    stats["settled_cards"] = len(settled_card_keys)
    for bkey in ("all_kaksari", "strong_kaksari", "kaksari", "surprise_kaksari"):
        b = stats[bkey]
        if b["bets"] > 0:
            b["hit_rate_pct"] = round(b["wins"] / b["bets"] * 100.0, 1)
            b["return_units"] = round(b["return_units"], 2)
            b["roi_pct"] = round((b["return_units"] - b["bets"]) / b["bets"] * 100.0, 1)

    vg = stats["v_game"]
    if vg["banker_bets"] > 0:
        vg["banker_win_pct"] = round(vg["banker_wins"] / vg["banker_bets"] * 100.0, 1)
    if vg["idea_bets"] > 0:
        vg["idea_win_pct"] = round(vg["idea_wins"] / vg["idea_bets"] * 100.0, 1)
        vg["idea_avg_bet_pct"] = round(idea_v_pct_sum / vg["idea_bets"], 1)
    return stats


def _update_predictions_history(
    report: Any,
    history_path: Path,
    client: Optional[VeikkausTotoClient] = None,
    settle_past: bool = True,
) -> Dict[str, Any]:
    """
    Tallenna päivän lasketut ennusteet ja kertoimet tiedostoon predictions_history.json.
    Säilyttää lähdön viimeisen OPEN-hetken ennusteen lukittuna lähdön sulkeuduttua
    ja päivittää aiempien päivien toteutuneet tulokset.
    """
    data: Dict[str, Any] = {"updated_at": "", "cards": []}
    if history_path.is_file():
        try:
            loaded = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("cards"), list):
                data = loaded
            elif isinstance(loaded, list):
                data = {"updated_at": "", "cards": loaded}
        except Exception as exc:
            logger.warning("Ennustehistorian luku epäonnistui (%s), alustetaan uusi.", exc)

    cards: list[Dict[str, Any]] = list(data.get("cards") or [])
    card = report.race_card
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    finished_statuses = {"OFFICIAL", "FINISHED", "RESULTS"}

    if settle_past and client is not None:
        for past_card in cards:
            for past_race in past_card.get("races", []) or []:
                if past_race.get("outcome") is None and past_race.get("race_id"):
                    _settle_prediction_race_outcome(past_race, client)

    existing_card: Optional[Dict[str, Any]] = None
    for c_item in cards:
        same_date = c_item.get("date_str") == card.date_str
        same_id = card.card_id is not None and c_item.get("card_id") == card.card_id
        same_track = str(c_item.get("track_name", "")).lower() == card.track_name.lower()
        if same_date and (same_id or same_track):
            existing_card = c_item
            break

    existing_races = {
        int(r.get("race_number")): r
        for r in (existing_card.get("races", []) if existing_card else [])
        if r.get("race_number") is not None
    }

    new_races_list = []
    for ra in report.race_analyses:
        r = ra.race
        status_upper = str(r.race_status or "OPEN").upper()
        prev_r = existing_races.get(r.race_number)

        should_freeze = bool(
            prev_r
            and prev_r.get("runners")
            and (prev_r.get("prediction_locked") or status_upper != "OPEN")
        )

        if should_freeze and prev_r is not None:
            race_entry = dict(prev_r)
            race_entry["race_status"] = status_upper
            race_entry["prediction_locked"] = True
            race_entry["start_time"] = r.start_time
        else:
            race_entry = {
                "race_number": r.race_number,
                "race_id": r.race_id,
                "start_time": r.start_time,
                "distance_m": r.distance_m,
                "start_method": r.start_method,
                "race_status": status_upper,
                "prediction_locked": status_upper != "OPEN",
                "predicted_at": now_str,
                "is_novice": bool(ra.is_novice_race),
                "kaksari_tier_key": ra.kaksari_tier_key,
                "toto_pool_name": r.toto_pool_name,
                "v_bankers": [h.program_number for h in ra.analyses if not h.scratched and h.is_v_banker],
                "v_ideas": [
                    {
                        "program_number": h.program_number,
                        "forecast_pct": h.forecast_pct,
                        "v_pct": round(h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct, 1),
                    }
                    for h in ra.analyses
                    if not h.scratched and h.is_v_idea
                ],
                "v_overbets": [h.program_number for h in ra.analyses if not h.scratched and h.is_v_overbet],
                "kaksari_pool_id": r.kaksari_pool_id,
                "kaksari_picks": [
                    {
                        "pair": f"{p.runner1}-{p.runner2}",
                        "prob_pct": p.prob_pct,
                        "odds_limit": p.odds_limit,
                        "market_odds": p.market_odds,
                        "ev": p.expected_value,
                    }
                    for p in ra.kaksari_value_picks
                ],
                "runners": [
                    {
                        "program_number": h.program_number,
                        "horse_name": h.horse_name,
                        "driver_name": h.driver_name,
                        "forecast_pct": h.forecast_pct,
                        "betting_share_pct": h.betting_share_pct,
                        "toto_pool_name": h.toto_pool_name,
                        "toto_pool_pct": h.toto_pool_pct,
                        "win_odds": h.win_odds,
                        "opening_win_odds": h.opening_win_odds,
                        "scratched": h.scratched,
                        "is_upset": h.is_upset,
                        "comment_score": h.comment_score,
                        "positive_signals": list(h.positive_signals),
                        "factor_scores": {k: round(f.score, 3) for k, f in h.factors.items()},
                    }
                    for h in ra.analyses
                ],
                "outcome": prev_r.get("outcome") if prev_r else None,
            }

        if status_upper in finished_statuses and race_entry.get("outcome") is None and client is not None:
            _settle_prediction_race_outcome(race_entry, client)

        new_races_list.append(race_entry)

    card_payload = {
        "date_str": card.date_str,
        "track_name": card.track_name,
        "card_id": card.card_id,
        "track_condition": card.weather.track_condition,
        "updated_at": now_str,
        "races": new_races_list,
    }

    if existing_card is not None:
        idx = cards.index(existing_card)
        cards[idx] = card_payload
    else:
        cards.append(card_payload)

    cards.sort(key=lambda c: (str(c.get("date_str") or ""), str(c.get("track_name") or "")), reverse=True)
    out_data = {"updated_at": now_str, "cards": cards}
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(json.dumps(out_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_data


def _select_active_race_card(
    client: VeikkausTotoClient,
    target_date: Optional[str],
    track_name: Optional[str],
) -> tuple[Optional[Any], str]:
    """
    Hae ensisijaisesti pyydetyn tai kuluvan päivän ravikortti.
    Jos target_date on automaattinen (None) ja kuluvan päivän kaikki lähdöt ovat jo päättyneet,
    siirrytään automaattisesti seuraavan päivän ravikorttiin, jos se on jo julkaistu.
    """
    finished_statuses = {"OFFICIAL", "FINISHED", "CLOSED", "RESULTS", "CANCELLED"}
    today_dt = date.today()
    date_str = target_date or today_dt.isoformat()

    logger.info("Haetaan päivän ravikortti Veikkauksen rajapinnasta (%s)...", date_str)
    race_card = None
    try:
        race_card = client.fetch_race_card(target_date=date_str, preferred_track=track_name)
    except Exception as exc:
        logger.warning("Veikkaus-haku epäonnistui (%s): %s", date_str, exc)

    if target_date is None:
        all_finished = (
            race_card is None
            or not race_card.races
            or all(str(r.race_status or "").upper() in finished_statuses for r in race_card.races)
        )
        if all_finished:
            tomorrow_str = (today_dt + timedelta(days=1)).isoformat()
            try:
                tomorrow_card = client.fetch_race_card(target_date=tomorrow_str, preferred_track=track_name)
                if tomorrow_card and tomorrow_card.races:
                    logger.info(
                        "Kuluvan päivän (%s) kaikki lähdöt ovat päättyneet – siirrytään huomisen ravikorttiin (%s %s).",
                        date_str,
                        tomorrow_card.track_name,
                        tomorrow_str,
                    )
                    return tomorrow_card, tomorrow_str
            except Exception as exc:
                logger.debug("Huomisen ravikorttia (%s) ei vielä saatavilla: %s", tomorrow_str, exc)

    return race_card, date_str


def run_pipeline(
    target_date: Optional[str] = None,
    track_name: Optional[str] = None,
    input_json: Optional[str] = None,
    demo: bool = False,
    allow_demo_fallback: bool = True,
    output_html: str = "output/index.html",
    report_url: Optional[str] = None,
    send_email: bool = False,
    dry_run_email: bool = False,
    min_forecast_pct: float = 15.0,
    max_betting_pct: float = 6.0,
) -> Path:
    """Suorita koko raviavustajan analyysi- ja raportointiputki."""
    date_str = target_date or date.today().isoformat()

    if input_json:
        logger.info("Luetaan lähtölistat JSON-tiedostosta: %s", input_json)
        race_card = load_race_card_from_json(input_json)
    elif demo:
        logger.info("Käytetään demoravikorttia (%s, %s).", track_name or "Vermo", date_str)
        race_card = build_demo_race_card(target_date=date_str, track_name=track_name or "Vermo")
    else:
        client = VeikkausTotoClient()
        race_card, date_str = _select_active_race_card(client, target_date=target_date, track_name=track_name)

        if race_card is None:
            if not allow_demo_fallback:
                raise RuntimeError("Päivän suomalaisia raveja ei löytynyt eikä demo-varatila ole käytössä.")
            logger.info("Suomalaisia raveja ei saatu rajapinnasta – siirrytään demo-varatilaan.")
            race_card = build_demo_race_card(target_date=date_str, track_name=track_name or "Vermo")

    live_client = None if (demo or input_json or race_card.source == "demo") else VeikkausTotoClient()

    root_dir = Path(__file__).resolve().parent
    trainer_path = root_dir / "trainer_comments.json"
    trainer_records = load_trainer_comments(trainer_path)
    if not demo:
        try:
            settled = update_historical_outcomes(trainer_records, date_str)
            if settled > 0:
                logger.info("Päivitetty %d aiemman valmentajakommentin toteutunut tulos.", settled)
        except Exception as exc:
            logger.warning("Aiempien kommenttitulosten päivitys ohitettiin: %s", exc)

    comment_map = analyze_card_comments(race_card, fetch_feeds=not demo)
    if comment_map:
        logger.info("Analysoitu %d valmentaja-/ennakkokommenttia.", len(comment_map))
        record_card_comments(trainer_records, race_card, comment_map)
    save_trainer_comments(trainer_path, trainer_records)

    race_analyses = analyze_race_card(
        race_card,
        comment_map=comment_map,
        trainer_records=trainer_records,
    )
    report = build_daily_report(
        race_card=race_card,
        race_analyses=race_analyses,
        min_forecast_pct=min_forecast_pct,
        max_betting_pct=max_betting_pct,
    )

    out_path = Path(output_html)
    opening_path = root_dir / "opening_odds.json" if (root_dir / "opening_odds.json").exists() or out_path.parent == Path(".") else (out_path.parent / "opening_odds.json")
    _apply_opening_odds(report, opening_path)
    # Päivitä myös tilastopoikkeamat avauskerrointen laskutiedon jälkeen
    from upset_detector import extract_statistical_highlights
    report.statistical_highlights = extract_statistical_highlights(report.race_analyses, report.upsets)

    history_path = root_dir / "predictions_history.json"
    if live_client is not None:
        _update_predictions_history(report, history_path, client=live_client)
        logger.info("Ennustehistoria päivitetty: %s", history_path)
    report.live_tracking = compute_live_tracking_stats(history_path)

    out_path = generate_web_report(report, output_html)
    _write_toto_odds_json(report, out_path.parent / "toto_odds.json")
    root_index = root_dir / "index.html"
    if out_path.resolve() != root_index.resolve():
        generate_web_report(report, root_index)
        _write_toto_odds_json(report, root_dir / "toto_odds.json")
        if opening_path.resolve() != (root_dir / "opening_odds.json").resolve():
            _apply_opening_odds(report, root_dir / "opening_odds.json")
        logger.info("Web-raportti, toto_odds.json ja opening_odds.json päivitetty myös juureen: %s", root_index)
    logger.info("Web-raportti luotu: %s", out_path.resolve())
    logger.info("Tunnistettu %d yllättäjää.", len(report.upsets))
    for u in report.upsets:
        logger.info("  YLLÄTTÄJÄ L%d #%d %s: %s", u.race_number, u.program_number, u.horse_name, u.upset_reason)

    if send_email or dry_run_email:
        email_res = send_summary_email(
            report=report,
            report_url=report_url,
            dry_run=dry_run_email,
        )
        logger.info(email_res.message)
        if dry_run_email:
            print("\n--- SÄHKÖPOSTIN ESIKATSELU ---")
            print(f"Otsikko: {email_res.subject}")
            print(email_res.text_body)
            print("------------------------------\n")

    return out_path


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Suomen raviavustaja-järjestelmä")
    parser.add_argument("--date", help="Ravipäivä muodossa YYYY-MM-DD (oletus: tänään)")
    parser.add_argument("--track", help="Raviradan nimi, esim. Vermo, Teivo, Jokimaa")
    parser.add_argument("--input-json", help="Lue lähtölistat paikallisesta JSON-tiedostosta")
    parser.add_argument("--demo", action="store_true", help="Käytä valmista suomalaista demoaineistoa")
    parser.add_argument("--no-demo-fallback", action="store_true", help="Älä käytä demo-varatilaa jos API epäonnistuu")
    parser.add_argument("--output", default="output/index.html", help="Web-raportin tallennuspolku")
    parser.add_argument("--report-url", help="Sähköpostiin liitettävä julkinen linkki nettisivulle")
    parser.add_argument("--send-email", action="store_true", help="Lähetä tiivistelmä Gmailiin")
    parser.add_argument("--dry-run-email", action="store_true", help="Tulosta sähköpostitiivistelmä lähettämättä")
    parser.add_argument("--min-forecast", type=float, default=15.0, help="Yllättäjän minimi ennuste-%% (oletus 15.0)")
    parser.add_argument("--max-betting", type=float, default=6.0, help="Yllättäjän maksimi pelattu-%% (oletus 6.0)")
    return parser.parse_args(argv)


if __name__ == "__main__":
    _load_dotenv(Path(__file__).resolve().parent / ".env")
    args = parse_args()
    try:
        run_pipeline(
            target_date=args.date,
            track_name=args.track,
            input_json=args.input_json,
            demo=args.demo,
            allow_demo_fallback=not args.no_demo_fallback,
            output_html=args.output,
            report_url=args.report_url,
            send_email=args.send_email,
            dry_run_email=args.dry_run_email,
            min_forecast_pct=args.min_forecast,
            max_betting_pct=args.max_betting,
        )
    except Exception as exc:
        logger.error("Suoritus epäonnistui: %s", exc)
        sys.exit(1)

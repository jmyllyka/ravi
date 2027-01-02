"""Raviavustajan pääohjelma: datan haku, analyysi, yllättäjät, HTML-raportti ja Gmail-ilmoitus."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

try:
    from zoneinfo import ZoneInfo

    _HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
except Exception:
    _HELSINKI_TZ = None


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
    fetch_hippos_race_results,
    load_race_card_from_json,
    resolve_hippos_track_code,
)
from mailer import send_summary_email
from trainer_tracker import (
    build_trainer_stats_payload,
    load_trainer_comments,
    load_trainer_stats,
    record_card_comments,
    save_trainer_comments,
    save_trainer_stats,
    sync_broadcast_interviews_into_history,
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
    neutraalina avauskerroin-infona (ilman KERROIN LASKUSSA -hälytystä).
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
            h.is_odds_dropping = False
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
    prev_races_outcomes: Dict[str, Any] = {}
    if target_path.is_file():
        try:
            prev_raw = json.loads(target_path.read_text(encoding="utf-8"))
            if isinstance(prev_raw, dict) and prev_raw.get("date_str") == card.date_str:
                for rk, r_obj in (prev_raw.get("races") or {}).items():
                    if isinstance(r_obj, dict) and r_obj.get("outcome"):
                        prev_races_outcomes[str(rk)] = r_obj["outcome"]
        except Exception:
            prev_races_outcomes = {}

    races_payload: Dict[str, Any] = {}
    for ra in report.race_analyses:
        r = ra.race
        runners_payload: Dict[str, Any] = {}
        for h in ra.analyses:
            v_pct_val = round(float(h.toto_pool_pct), 2) if h.toto_pool_pct is not None else None
            runners_payload[str(h.program_number)] = {
                "betting_share_pct": h.betting_share_pct,
                "win_odds": h.win_odds,
                "opening_win_odds": h.opening_win_odds,
                "odds_drop_pct": h.odds_drop_pct,
                "is_odds_dropping": h.is_odds_dropping,
                "toto_pool_name": h.toto_pool_name,
                "toto_pool_pct": v_pct_val,
                "v_pct": v_pct_val,
                "scratched": h.scratched,
            }
        races_payload[str(r.race_number)] = {
            "race_id": r.race_id,
            "win_pool_id": r.win_pool_id,
            "kaksari_pool_id": r.kaksari_pool_id,
            "kaksari_odds": r.kaksari_odds,
            "toto_pool_name": r.toto_pool_name,
            "toto_pool_id": r.toto_pool_id,
            "toto_jackpot_eur": round(float(r.toto_jackpot_eur or 0.0), 2),
            "has_jackpot": bool(r.has_jackpot or (r.toto_jackpot_eur or 0.0) > 0),
            "race_status": r.race_status,
            "start_timestamp_ms": r.start_timestamp_ms,
            "runners": runners_payload,
            "outcome": prev_races_outcomes.get(str(r.race_number)),
        }

    v_pools_map: Dict[str, Dict[str, Any]] = {}
    for rnum_key, r_obj in races_payload.items():
        pid = r_obj.get("toto_pool_id")
        pname = r_obj.get("toto_pool_name")
        if pid and pname:
            pk = str(pid)
            if pk not in v_pools_map:
                v_pools_map[pk] = {
                    "pool_id": int(pid),
                    "pool_name": pname,
                    "has_jackpot": bool(r_obj.get("has_jackpot") or float(r_obj.get("toto_jackpot_eur") or 0.0) > 0),
                    "jackpot_eur": round(float(r_obj.get("toto_jackpot_eur") or 0.0), 2),
                    "races": [],
                }
            v_pools_map[pk]["races"].append(int(rnum_key))
            jp = float(r_obj.get("toto_jackpot_eur") or 0.0)
            if jp > 0 or r_obj.get("has_jackpot"):
                v_pools_map[pk]["has_jackpot"] = True
                v_pools_map[pk]["jackpot_eur"] = max(float(v_pools_map[pk]["jackpot_eur"]), round(jp, 2))
    v_pools_list = list(v_pools_map.values())

    now_fi = datetime.now(_HELSINKI_TZ) if _HELSINKI_TZ is not None else datetime.now().astimezone()
    payload = {
        "date_str": card.date_str,
        "track_name": card.track_name,
        "card_id": card.card_id,
        "updated_at": now_fi.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_iso": now_fi.isoformat(),
        "updated_epoch_ms": int(time.time() * 1000),
        "v_pools": v_pools_list,
        "toto_pools": v_pools_list,
        "races": races_payload,
    }
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _settle_prediction_race_outcome(
    race_dict: Dict[str, Any],
    client: VeikkausTotoClient,
    date_str: str = "",
    track_name: str = "",
    hippos_tc: Optional[str] = None,
) -> bool:
    """Täydennä aiemmin tallennetun lähdön viralliset sijat, laukat (Hippos) ja Kaksari-kerroin."""
    race_id = race_dict.get("race_id")
    if not race_id and not (date_str and hippos_tc):
        return False

    placements: Dict[str, int] = {}
    gallops: Dict[str, bool] = {}
    dq_codes: Dict[str, str] = {}
    p1 = p2 = None
    hippos_enriched = False

    if date_str and hippos_tc and race_dict.get("race_number"):
        h_rows = fetch_hippos_race_results(date_str, hippos_tc, int(race_dict["race_number"]))
        if h_rows:
            for row in h_rows:
                pn = int(row.get("program_number") or 0)
                if pn <= 0 or row.get("absent"):
                    continue
                pos = row.get("placement")
                if pos is not None:
                    placements[str(pn)] = int(pos)
                    if pos == 1 and p1 is None:
                        p1 = pn
                    elif pos == 2 and p2 is None:
                        p2 = pn
                if row.get("is_gallop"):
                    gallops[str(pn)] = True
                if row.get("disqualified_code"):
                    dq_codes[str(pn)] = str(row["disqualified_code"])
            if p1 is not None and p2 is not None:
                hippos_enriched = True

    if race_id and (p1 is None or p2 is None):
        try:
            res_raw = client._get_json(f"/race/{race_id}/results")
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
        except Exception:
            if p1 is None or p2 is None:
                return False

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
        "gallops": gallops,
        "dq_codes": dq_codes,
        "kaksari_payout": kaksari_payout,
        "hippos_enriched": hippos_enriched,
    }
    return True


def _save_race_archive(
    race_card: Any,
    report: Any,
    archive_dir: Path,
    client: Optional[VeikkausTotoClient] = None,
) -> Path:
    """
    Tallenna päivän ravikortin täydelliset tiedot (prevStarts, vihjetekstit, kengitykset,
    Kaksari-kertoimet, Toto-pelijakaumat ja tulokset) tiedostoon race_archive/{date}_{track}.json
    ylikirjoittamatta koskaan aiemmin talteen saatua ei-tyhjää dataa tyhjällä.
    """
    archive_dir.mkdir(parents=True, exist_ok=True)
    safe_track = "".join(ch if ch.isalnum() else "_" for ch in race_card.track_name).strip("_") or race_card.track_code
    archive_path = archive_dir / f"{race_card.date_str}_{safe_track}.json"

    existing: Dict[str, Any] = {}
    if archive_path.is_file():
        try:
            loaded = json.loads(archive_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    prev_races_map: Dict[int, Dict[str, Any]] = {
        int(r["race_number"]): r
        for r in (existing.get("races") or [])
        if isinstance(r, dict) and r.get("race_number") is not None
    }

    analysis_by_race = {ra.race.race_number: ra for ra in report.race_analyses}
    today_str = datetime.now().strftime("%Y-%m-%d")
    hippos_tc = None
    if client is not None and race_card.date_str <= today_str:
        has_finished = any(
            str(r.race_status or "").upper() in {"OFFICIAL", "FINISHED", "RESULTS"}
            for r in race_card.races
        )
        if has_finished:
            hippos_tc = resolve_hippos_track_code(race_card.date_str, race_card.track_name)

    archived_races = []
    for race in race_card.races:
        prev_r = prev_races_map.get(race.race_number) or {}
        prev_runners_map: Dict[int, Dict[str, Any]] = {
            int(hr["program_number"]): hr
            for hr in (prev_r.get("runners") or [])
            if isinstance(hr, dict) and hr.get("program_number") is not None
        }
        ra = analysis_by_race.get(race.race_number)
        ha_map = {h.program_number: h for h in (ra.analyses if ra else [])}

        # Säilytä ei-tyhjä kaksari_odds jos uusi haku palautti tyhjän
        merged_kaksari = dict(prev_r.get("kaksari_odds") or {})
        if race.kaksari_odds:
            merged_kaksari.update({k: v for k, v in race.kaksari_odds.items() if v and v > 0})

        merged_runners = []
        for h in race.runners:
            prev_h = prev_runners_map.get(h.program_number) or {}
            ha = ha_map.get(h.program_number)

            # prevStarts: säilytä olemassa oleva jos uusi on tyhjä
            new_ps = [ps.__dict__ for ps in (h.past_starts or [])]
            kept_ps = new_ps if new_ps else list(prev_h.get("past_starts") or [])

            # vihje- ja tallikommentit: säilytä ei-tyhjä
            raw_comment = h.raw_comment or str(prev_h.get("raw_comment") or "")
            c_summary = (ha.comment_summary if ha else "") or str(prev_h.get("comment_summary") or "")
            c_score = ha.comment_score if (ha and ha.comment_score is not None) else prev_h.get("comment_score")

            # kengitykset ja varusteet: säilytä ei-tyhjä
            cur_shoes = h.current_shoeing or str(prev_h.get("current_shoeing") or "")
            prev_shoes = h.prev_shoeing or str(prev_h.get("prev_shoeing") or "")
            cur_eq = list(h.current_equipment) if h.current_equipment else list(prev_h.get("current_equipment") or [])
            prev_eq = list(h.prev_equipment) if h.prev_equipment else list(prev_h.get("prev_equipment") or [])

            # kertoimet ja toto-osuudet: älä ylikirjoita nollalla / tyhjällä
            win_odds = h.win_odds if (h.win_odds and h.win_odds > 0) else prev_h.get("win_odds")
            toto_name = h.toto_pool_name or prev_h.get("toto_pool_name")
            toto_pct = h.toto_pool_pct if (h.toto_pool_pct is not None and h.toto_pool_pct > 0) else prev_h.get("toto_pool_pct")
            bet_pct = h.betting_share_pct if h.betting_share_pct > 0 else float(prev_h.get("betting_share_pct") or 0.0)

            merged_runners.append(
                {
                    "program_number": h.program_number,
                    "name": h.name,
                    "age": h.age,
                    "home_track": h.home_track,
                    "driver": h.driver.__dict__,
                    "trainer": h.trainer,
                    "post_position": h.post_position,
                    "distance_m": h.distance_m,
                    "handicap_m": h.handicap_m,
                    "current_shoeing": cur_shoes,
                    "prev_shoeing": prev_shoes,
                    "current_equipment": cur_eq,
                    "prev_equipment": prev_eq,
                    "betting_share_pct": bet_pct,
                    "win_odds": win_odds,
                    "toto_pool_name": toto_name,
                    "toto_pool_pct": toto_pct,
                    "scratched": h.scratched,
                    "raw_comment": raw_comment,
                    "comment_summary": c_summary,
                    "comment_score": c_score,
                    "past_starts": kept_ps,
                }
            )

        race_dict: Dict[str, Any] = {
            "race_number": race.race_number,
            "race_id": race.race_id,
            "name": race.name,
            "start_time": race.start_time,
            "distance_m": race.distance_m,
            "start_method": race.start_method,
            "prize_eur": race.prize_eur,
            "race_status": str(race.race_status or "OPEN").upper(),
            "toto_pool_name": race.toto_pool_name,
            "toto_pool_id": race.toto_pool_id,
            "kaksari_pool_id": race.kaksari_pool_id,
            "kaksari_odds": merged_kaksari,
            "runners": merged_runners,
            "outcome": prev_r.get("outcome"),
        }
        status_upper = race_dict["race_status"]
        if (
            client is not None
            and status_upper in {"OFFICIAL", "FINISHED", "RESULTS"}
            and (not isinstance(race_dict.get("outcome"), dict) or not race_dict["outcome"].get("top2_pair"))
        ):
            _settle_prediction_race_outcome(
                race_dict,
                client,
                date_str=race_card.date_str,
                track_name=race_card.track_name,
                hippos_tc=hippos_tc,
            )
        archived_races.append(race_dict)

    payload = {
        "date_str": race_card.date_str,
        "track_name": race_card.track_name,
        "track_code": race_card.track_code,
        "card_id": race_card.card_id,
        "weather": race_card.weather.__dict__,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "races": archived_races,
    }
    archive_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return archive_path


def load_selected_bets(selected_bets_path: Path) -> Dict[str, Any]:
    """Lue käyttäjän GitHubiin / paikallisesti tallentamat pelatut Kaksari-kohteet (selected_bets.json)."""
    if not selected_bets_path.is_file():
        return {}
    try:
        loaded = json.loads(selected_bets_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def extract_selected_bet_index(
    selected_map: Dict[str, Any],
) -> tuple[set[tuple[str, int]], Dict[tuple[str, int, str], Dict[str, Any]]]:
    """Poimi selected_bets.jsonista pelatut lähdöt ja (pvm, lähtö, pari) -indeksi."""
    selected_races: set[tuple[str, int]] = set()
    selected_pairs: Dict[tuple[str, int, str], Dict[str, Any]] = {}
    for date_str, day_obj in (selected_map or {}).items():
        if not isinstance(day_obj, dict):
            continue
        for bet in day_obj.get("bets") or []:
            if not isinstance(bet, dict):
                continue
            rn = int(bet.get("race_number") or 0)
            parts = [int(x) for x in str(bet.get("pair") or "").split("-") if x.strip().isdigit()]
            if rn <= 0 or len(parts) != 2:
                continue
            pair_norm = f"{min(parts)}-{max(parts)}"
            selected_races.add((str(date_str), rn))
            selected_pairs[(str(date_str), rn, pair_norm)] = bet
    return selected_races, selected_pairs


def compute_live_tracking_stats(
    history_path: Path,
    selected_bets_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Laske toteutunut ROI ja osumatarkkuus vain ruksatuille kohteille (selected_bets.json) kun se on olemassa."""
    stats: Dict[str, Any] = {
        "updated_at": "",
        "settled_cards": 0,
        "settled_races": 0,
        "selected_bets_only": False,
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
    sel_path = selected_bets_path or (history_path.parent / "selected_bets.json")
    has_selected_file = sel_path.is_file()
    sel_map = load_selected_bets(sel_path) if has_selected_file else {}
    sel_races, sel_pairs = extract_selected_bet_index(sel_map) if has_selected_file else (set(), {})
    stats["selected_bets_only"] = has_selected_file

    cards: list[Dict[str, Any]] = []
    if history_path.is_file():
        try:
            raw = json.loads(history_path.read_text(encoding="utf-8"))
            cards = raw.get("cards", []) if isinstance(raw, dict) else []
            stats["updated_at"] = str(raw.get("updated_at") or "") if isinstance(raw, dict) else ""
        except Exception:
            cards = []

    idea_v_pct_sum = 0.0
    settled_card_keys: set[str] = set()
    counted_sel_keys: set[tuple[str, int, str]] = set()

    for card in cards:
        c_date = str(card.get("date_str") or "")
        c_track = str(card.get("track_name") or "")
        c_key = f"{c_date}_{c_track}"
        for race in card.get("races", []) or []:
            outcome = race.get("outcome")
            if not isinstance(outcome, dict) or not outcome.get("top2_pair"):
                continue

            race_num = int(race.get("race_number") or 0)
            if has_selected_file and (c_date, race_num) not in sel_races:
                continue

            settled_card_keys.add(c_key)
            stats["settled_races"] += 1

            win_pair = tuple(sorted(int(x) for x in outcome["top2_pair"]))
            payout = float(outcome.get("kaksari_payout") or 0.0)
            if c_date and c_track and race_num > 0:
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

            tier_key = str(race.get("kaksari_tier_key") or ("bomb" if race.get("is_novice") else "neutral"))
            is_official = (not race.get("is_novice")) and tier_key in {"strong", "neutral"}
            bucket = stats["surprise_kaksari"] if race.get("is_novice") else stats["kaksari"]
            is_strong = tier_key == "strong"
            for p in race.get("kaksari_picks") or []:
                pair_parts = [int(x) for x in str(p.get("pair") or "").split("-") if x.strip().isdigit()]
                if len(pair_parts) != 2:
                    continue
                pair_norm = f"{min(pair_parts)}-{max(pair_parts)}"
                if has_selected_file:
                    if (c_date, race_num, pair_norm) not in sel_pairs:
                        continue
                    counted_sel_keys.add((c_date, race_num, pair_norm))
                won = tuple(sorted(pair_parts)) == win_pair and payout > 0
                if is_official:
                    for tgt in (bucket, stats["all_kaksari"]):
                        tgt["bets"] += 1
                        if won:
                            tgt["wins"] += 1
                            tgt["return_units"] += payout
                elif race.get("is_novice"):
                    bucket["bets"] += 1
                    if won:
                        bucket["wins"] += 1
                        bucket["return_units"] += payout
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

    # Mukaan myös ne selected_bets.json-vedot, joiden tulos on ratkaistu suoraan selected_betsiin
    if has_selected_file:
        for (c_date, rn, pair_norm), bet in sel_pairs.items():
            if (c_date, rn, pair_norm) in counted_sel_keys:
                continue
            out = bet.get("outcome")
            if not isinstance(out, dict) or not out.get("top2_pair"):
                continue
            day_obj = sel_map.get(c_date) or {}
            c_track = str(day_obj.get("track_name") or bet.get("track") or "")
            win_pair = tuple(sorted(int(x) for x in out["top2_pair"]))
            payout = float(out.get("kaksari_payout") or 0.0)
            if c_date and c_track:
                stats["settled_outcomes"][f"{c_date}_{c_track}_L{rn}"] = {
                    "top2_pair": list(win_pair),
                    "kaksari_payout": payout,
                }
            settled_card_keys.add(f"{c_date}_{c_track}")
            stats["settled_races"] += 1
            parts = [int(x) for x in pair_norm.split("-")]
            won = tuple(sorted(parts)) == win_pair and payout > 0
            tier_key = str(bet.get("tier") or "neutral")
            is_official = bet.get("official", tier_key in {"strong", "neutral"})
            if is_official:
                for tgt in (stats["kaksari"], stats["all_kaksari"]):
                    tgt["bets"] += 1
                    if won:
                        tgt["wins"] += 1
                        tgt["return_units"] += payout
            else:
                stats["surprise_kaksari"]["bets"] += 1
                if won:
                    stats["surprise_kaksari"]["wins"] += 1
                    stats["surprise_kaksari"]["return_units"] += payout
            if tier_key == "strong":
                stats["strong_kaksari"]["bets"] += 1
                if won:
                    stats["strong_kaksari"]["wins"] += 1
                    stats["strong_kaksari"]["return_units"] += payout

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


def settle_selected_bets_outcomes(
    selected_bets_path: Path,
    history_path: Optional[Path] = None,
    client: Optional[VeikkausTotoClient] = None,
) -> int:
    """Tarkista ja tallenna toteutuneet tulokset vain tiedostoon selected_bets.json ruksatuille kohteille."""
    sel_map = load_selected_bets(selected_bets_path)
    if not sel_map:
        return 0

    hist_outcomes: Dict[tuple[str, int], Dict[str, Any]] = {}
    if history_path and history_path.is_file():
        try:
            h_raw = json.loads(history_path.read_text(encoding="utf-8"))
            for c in h_raw.get("cards", []) or []:
                c_date = str(c.get("date_str") or "")
                for r in c.get("races", []) or []:
                    out = r.get("outcome")
                    rn = int(r.get("race_number") or 0)
                    if c_date and rn > 0 and isinstance(out, dict) and out.get("top2_pair"):
                        hist_outcomes[(c_date, rn)] = out
        except Exception:
            pass

    arch_dir = (history_path.parent if history_path else selected_bets_path.parent) / "race_archive"
    if arch_dir.is_dir():
        for arch_file in arch_dir.glob("*.json"):
            try:
                a_raw = json.loads(arch_file.read_text(encoding="utf-8"))
                a_date = str(a_raw.get("date_str") or "")
                for r in a_raw.get("races", []) or []:
                    out = r.get("outcome")
                    rn = int(r.get("race_number") or 0)
                    if a_date and rn > 0 and (a_date, rn) not in hist_outcomes and isinstance(out, dict) and out.get("top2_pair"):
                        hist_outcomes[(a_date, rn)] = out
            except Exception:
                pass

    today_str = datetime.now().strftime("%Y-%m-%d")
    updated_count = 0
    card_races_cache: Dict[str, Dict[int, Dict[str, Any]]] = {}

    for date_str, day_obj in sel_map.items():
        if not isinstance(day_obj, dict) or str(date_str) > today_str:
            continue
        track_name = str(day_obj.get("track_name") or "")
        card_id = day_obj.get("card_id")
        htc: Optional[str] = None
        for bet in day_obj.get("bets") or []:
            if not isinstance(bet, dict):
                continue
            if isinstance(bet.get("outcome"), dict) and bet["outcome"].get("top2_pair"):
                continue
            rn = int(bet.get("race_number") or 0)
            if rn <= 0:
                continue
            out = hist_outcomes.get((str(date_str), rn))
            if out is None and client is not None:
                # Hae tulos vain tälle ruksatuille lähdölle
                race_info: Dict[str, Any] = {"race_number": rn, "race_id": None, "kaksari_pool_id": None}
                if card_id:
                    ckey = str(card_id)
                    if ckey not in card_races_cache:
                        try:
                            raw_r = client._get_json(f"/card/{card_id}/races")
                            items_r = raw_r.get("collection", raw_r) if isinstance(raw_r, dict) else raw_r
                            _, _, kak_map = client._fetch_card_pools(int(card_id))
                            card_races_cache[ckey] = {
                                int(it.get("number") or it.get("raceNumber") or 0): {
                                    "race_number": int(it.get("number") or it.get("raceNumber") or 0),
                                    "race_id": it.get("raceId"),
                                    "kaksari_pool_id": kak_map.get(int(it.get("number") or it.get("raceNumber") or 0)),
                                }
                                for it in (items_r or [])
                                if (it.get("number") or it.get("raceNumber"))
                            }
                        except Exception:
                            card_races_cache[ckey] = {}
                    race_info = card_races_cache[ckey].get(rn, race_info)
                if htc is None and track_name:
                    htc = resolve_hippos_track_code(str(date_str), track_name)
                if _settle_prediction_race_outcome(
                    race_info,
                    client,
                    date_str=str(date_str),
                    track_name=track_name,
                    hippos_tc=htc,
                ):
                    out = race_info.get("outcome")

            if isinstance(out, dict) and out.get("top2_pair"):
                win_pair = tuple(sorted(int(x) for x in out["top2_pair"]))
                payout = float(out.get("kaksari_payout") or 0.0)
                parts = [int(x) for x in str(bet.get("pair") or "").split("-") if x.strip().isdigit()]
                won = len(parts) == 2 and tuple(sorted(parts)) == win_pair and payout > 0
                stake = float(bet.get("stake") or (10.0 if bet.get("tier") == "strong" else 2.0))
                ret_eur = round(stake * payout, 2) if won else 0.0
                bet["outcome"] = {
                    "top2_pair": list(win_pair),
                    "kaksari_payout": payout,
                    "won": won,
                    "return_eur": ret_eur,
                    "net_eur": round(ret_eur - stake, 2),
                }
                updated_count += 1

    if updated_count > 0:
        selected_bets_path.write_text(json.dumps(sel_map, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("Päivitettiin toteutunut tulos %d ruksatulle kohteelle (%s).", updated_count, selected_bets_path.name)
    return updated_count


def _enrich_kaksari_picks_with_outcome(race_entry: Dict[str, Any]) -> None:
    """Merkitse lähdön Kaksari-suosituksiin toteutunut osumatieto, kerroin ja 1.0 yksikön panos."""
    out = race_entry.get("outcome")
    if not isinstance(out, dict) or not out.get("top2_pair"):
        return
    win_pair = tuple(sorted(int(x) for x in out["top2_pair"]))
    payout = float(out.get("kaksari_payout") or 0.0)
    for pick in race_entry.get("kaksari_picks") or []:
        if not isinstance(pick, dict):
            continue
        parts = [int(x) for x in str(pick.get("pair") or "").split("-") if x.strip().isdigit()]
        won = len(parts) == 2 and tuple(sorted(parts)) == win_pair and payout > 0
        pick["stake_units"] = float(pick.get("stake_units") or 1.0)
        pick["payout"] = round(payout, 2)
        pick["top2_pair"] = list(win_pair)
        pick["hit"] = won
        pick["return_units"] = round(payout * pick["stake_units"], 2) if won else 0.0


def _update_predictions_history(
    report: Any,
    history_path: Path,
    client: Optional[VeikkausTotoClient] = None,
    settle_past: bool = True,
    selected_bets_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Tallenna päivän lasketut ennusteet ja kertoimet tiedostoon predictions_history.json.
    Säilyttää lähdön viimeisen OPEN-hetken ennusteen lukittuna lähdön sulkeuduttua
    ja tarkistaa tulokset vain tiedostoon selected_bets.json ruksatuille kohteille (kun tiedosto on käytössä).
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

    sel_path = selected_bets_path or (history_path.parent / "selected_bets.json")
    has_selected_file = sel_path.is_file()
    sel_races, _ = extract_selected_bet_index(load_selected_bets(sel_path)) if has_selected_file else (set(), {})

    cards: list[Dict[str, Any]] = list(data.get("cards") or [])
    card = report.race_card
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    finished_statuses = {"OFFICIAL", "FINISHED", "RESULTS"}

    if settle_past and client is not None:
        hippos_tc_map: Dict[tuple[str, str], Optional[str]] = {}
        today_str = datetime.now().strftime("%Y-%m-%d")
        for past_card in cards:
            p_date = str(past_card.get("date_str") or "")
            p_track = str(past_card.get("track_name") or "")
            if p_date > today_str:
                continue
            for past_race in past_card.get("races", []) or []:
                p_rn = int(past_race.get("race_number") or 0)
                if has_selected_file and (p_date, p_rn) not in sel_races:
                    continue
                if past_race.get("outcome") is None and past_race.get("race_id"):
                    ck = (p_date, p_track.lower())
                    if ck not in hippos_tc_map:
                        hippos_tc_map[ck] = resolve_hippos_track_code(p_date, p_track)
                    _settle_prediction_race_outcome(
                        past_race,
                        client,
                        date_str=p_date,
                        track_name=p_track,
                        hippos_tc=hippos_tc_map[ck],
                    )
                _enrich_kaksari_picks_with_outcome(past_race)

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

        if (
            status_upper in finished_statuses
            and race_entry.get("outcome") is None
            and client is not None
            and (not has_selected_file or (card.date_str, r.race_number) in sel_races)
        ):
            htc = resolve_hippos_track_code(card.date_str, card.track_name)
            _settle_prediction_race_outcome(
                race_entry,
                client,
                date_str=card.date_str,
                track_name=card.track_name,
                hippos_tc=htc,
            )
        _enrich_kaksari_picks_with_outcome(race_entry)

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
    trainer_stats_path = root_dir / "trainer_stats.json"
    trainer_records = load_trainer_comments(trainer_path)
    trainer_stats_data = load_trainer_stats(trainer_stats_path)
    if not demo:
        try:
            b_synced = sync_broadcast_interviews_into_history(
                trainer_records, trainer_stats_data, date_str, client=live_client
            )
            settled = update_historical_outcomes(trainer_records, date_str, client=live_client)
            if settled > 0 or b_synced > 0:
                logger.info(
                    "Päivitetty %d aiemman valmentajakommentin toteutunut tulos (lähetyspalautteita: %d).",
                    settled,
                    b_synced,
                )
        except Exception as exc:
            logger.warning("Aiempien kommenttitulosten päivitys ohitettiin: %s", exc)

    comment_map = analyze_card_comments(race_card, fetch_feeds=not demo)
    if comment_map:
        logger.info("Analysoitu %d valmentaja-/ennakkokommenttia.", len(comment_map))
        record_card_comments(trainer_records, race_card, comment_map)
    save_trainer_comments(trainer_path, trainer_records)
    card_trainers = [
        (h.trainer or h.driver.name)
        for r in race_card.races
        for h in r.runners
        if (h.trainer or h.driver.name)
    ]
    trainer_stats_payload = build_trainer_stats_payload(
        trainer_records,
        existing_stats=trainer_stats_data,
        extra_trainers=card_trainers,
        updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    save_trainer_stats(trainer_stats_path, trainer_stats_payload)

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
    selected_bets_path = root_dir / "selected_bets.json"
    if live_client is not None:
        _update_predictions_history(
            report,
            history_path,
            client=live_client,
            selected_bets_path=selected_bets_path,
        )
        logger.info("Ennustehistoria päivitetty: %s", history_path)
        settle_selected_bets_outcomes(selected_bets_path, history_path=history_path, client=live_client)
        archive_path = _save_race_archive(race_card, report, root_dir / "race_archive", client=live_client)
        logger.info("Täydellinen päiväarkisto tallennettu: %s", archive_path)
    report.live_tracking = compute_live_tracking_stats(history_path, selected_bets_path=selected_bets_path)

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

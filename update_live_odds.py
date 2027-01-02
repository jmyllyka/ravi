"""Kevyt skripti päivän avointen lähtöjen kertoimien, peliprosenttien, poisjääntien ja tulosten päivitykseen."""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
try:
    from zoneinfo import ZoneInfo

    HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
except Exception:
    HELSINKI_TZ = None


def _now_fi() -> datetime:
    return datetime.now(HELSINKI_TZ) if HELSINKI_TZ is not None else datetime.now().astimezone()

from data_fetcher import VeikkausTotoClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("update_live_odds")

FINISHED_STATUSES = {"OFFICIAL", "FINISHED", "CLOSED", "RESULTS", "CANCELLED"}


def _to_decimal_odds(raw_val: Any) -> Optional[float]:
    if raw_val is None:
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return round(val / 100.0 if val >= 100 else val, 2)


def _format_hhmm(raw_start_time: Any) -> str:
    if not raw_start_time:
        return ""
    if isinstance(raw_start_time, (int, float)) or (isinstance(raw_start_time, str) and raw_start_time.isdigit()):
        ms = int(raw_start_time)
        ts = ms / 1000.0 if ms > 10_000_000_000 else float(ms)
        if HELSINKI_TZ is not None:
            return datetime.fromtimestamp(ts, tz=HELSINKI_TZ).strftime("%H:%M")
        return datetime.fromtimestamp(ts).strftime("%H:%M")
    txt = str(raw_start_time)
    if "T" in txt:
        return txt.split("T", 1)[1][:5]
    return txt[:5]


def _load_json_safe(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def update_live_odds_snapshot(
    output_path: Path,
    opening_path: Optional[Path] = None,
    target_date: Optional[str] = None,
    client: Optional[VeikkausTotoClient] = None,
) -> Optional[Dict[str, Any]]:
    """
    Hae päivän ravikortin avointen lähtöjen ajantasaiset voittaja- ja Kaksari-kertoimet,
    Toto-peliprosentit, poisjäännit sekä valmistuneiden lähtöjen tulokset tiedostoon toto_odds.json.
    """
    api = client or VeikkausTotoClient(timeout_sec=10.0)
    now_fi = _now_fi()
    date_str = target_date or now_fi.strftime("%Y-%m-%d")

    existing = _load_json_safe(output_path)
    opening_data = _load_json_safe(opening_path) if opening_path else {}
    opening_races = (
        opening_data.get("races") or {}
        if opening_data.get("date_str") == date_str
        else {}
    )

    card_id: Optional[int] = None
    track_name = ""
    if existing.get("date_str") == date_str and existing.get("card_id"):
        card_id = int(existing["card_id"])
        track_name = str(existing.get("track_name") or "")

    if not card_id:
        cards = api.fetch_cards_for_date(date_str)
        fi_cards = [
            c
            for c in cards
            if not c.get("cancelled", False)
            and str(c.get("country", "")).upper() in {"FI", "FIN", ""}
            and str(c.get("raceType", "TROTTING")).upper() != "GALLOP"
        ]
        if not fi_cards:
            logger.info("Ei suomalaista ravikorttia päivälle %s.", date_str)
            return None
        card_meta = fi_cards[0]
        card_id = int(card_meta.get("cardId") or card_meta.get("id") or 0)
        track_name = str(card_meta.get("trackName") or card_meta.get("name") or track_name or "Ravikortti")

    if not card_id:
        return None

    races_raw = api._get_json(f"/card/{card_id}/races")
    race_items = races_raw.get("collection", races_raw) if isinstance(races_raw, dict) else races_raw
    if not isinstance(race_items, list) or not race_items:
        logger.warning("Kortille %s (%s) ei löytynyt lähtölistaa.", card_id, track_name)
        return None

    toto_by_race, win_pools_by_race, kak_pools_by_race = api._fetch_card_pools(card_id)

    prev_races = (
        existing.get("races") or {}
        if existing.get("date_str") == date_str and int(existing.get("card_id") or 0) == card_id
        else {}
    )

    races_payload: Dict[str, Any] = {}
    open_count = 0
    finished_count = 0

    for item in sorted(race_items, key=lambda x: int(x.get("number") or x.get("raceNumber") or 0)):
        rnum = int(item.get("number") or item.get("raceNumber") or 0)
        race_id = int(item.get("raceId") or 0)
        if rnum <= 0 or race_id <= 0:
            continue
        rkey = str(rnum)
        prev_race = prev_races.get(rkey) if isinstance(prev_races.get(rkey), dict) else {}
        status = str(item.get("raceStatus") or item.get("status") or "OPEN").upper()
        is_finished = status in FINISHED_STATUSES
        if is_finished:
            finished_count += 1
        else:
            open_count += 1

        start_ms = item.get("startTime")
        win_pool_id = win_pools_by_race.get(rnum) or prev_race.get("win_pool_id")
        kak_pool_id = kak_pools_by_race.get(rnum) or prev_race.get("kaksari_pool_id")
        toto_info = toto_by_race.get(rnum) or {}
        toto_pool_id = toto_info.get("pool_id") or prev_race.get("toto_pool_id")
        toto_pool_name = toto_info.get("pool_name") or prev_race.get("toto_pool_name")
        toto_jackpot_eur = float(toto_info.get("jackpot_eur") or prev_race.get("toto_jackpot_eur") or 0.0)
        has_jackpot = bool(toto_info.get("has_jackpot") or toto_jackpot_eur > 0 or prev_race.get("has_jackpot"))
        toto_shares: Dict[int, float] = toto_info.get("percentages") or toto_info.get("shares") or {}
        toto_scratched: set[int] = set(toto_info.get("scratched_runners") or toto_info.get("scratched") or set())

        prev_runners = prev_race.get("runners") if isinstance(prev_race.get("runners"), dict) else {}
        prev_openings = opening_races.get(rkey) if isinstance(opening_races.get(rkey), dict) else {}

        # Päivitetään kertoimet ja poisjäännit avoimille lähdöille tai jos aiempi snapshot puuttuu
        if not is_finished or not prev_runners:
            win_shares, win_odds_map, fetched_wpid, win_scratched = api._fetch_win_distribution(
                race_id, known_win_pool_id=int(win_pool_id) if win_pool_id else None
            )
            if fetched_wpid:
                win_pool_id = fetched_wpid
            if kak_pool_id is None:
                try:
                    pools_raw = api._get_json(f"/race/{race_id}/pools")
                    p_items = pools_raw.get("collection", pools_raw) if isinstance(pools_raw, dict) else pools_raw
                    for p in p_items or []:
                        pt = str(p.get("poolType", "")).upper()
                        bts = {str(x).upper() for x in (p.get("betTypes") or [])}
                        if pt in {"KAK", "QUINELLA", "QUI"} or "KAK" in bts or "QUINELLA" in bts or str(p.get("poolName", "")).strip().lower() == "kaksari":
                            pid_val = p.get("poolId") or p.get("id")
                            if pid_val is not None:
                                kak_pool_id = int(pid_val)
                                break
                except Exception:
                    pass
            kak_odds = api._fetch_kaksari_odds(int(kak_pool_id)) if kak_pool_id else {}

            runners_raw = api._get_json(f"/race/{race_id}/runners")
            runner_items = runners_raw.get("collection", runners_raw) if isinstance(runners_raw, dict) else runners_raw
            runners_payload: Dict[str, Any] = {}
            for r_obj in runner_items or []:
                pn = int(r_obj.get("startNumber") or 0)
                if pn <= 0:
                    continue
                pn_key = str(pn)
                prev_r_runner = prev_runners.get(pn_key) if isinstance(prev_runners.get(pn_key), dict) else {}
                scratched = bool(
                    r_obj.get("scratched")
                    or r_obj.get("nonRunner")
                    or str(r_obj.get("status") or "").upper() in {"SCRATCHED", "NON_RUNNER"}
                    or pn in win_scratched
                    or pn in toto_scratched
                )
                w_odd = win_odds_map.get(pn) or _to_decimal_odds(r_obj.get("winOdds") or r_obj.get("odds"))
                if not w_odd and prev_r_runner.get("win_odds"):
                    w_odd = float(prev_r_runner["win_odds"])

                open_odd = (
                    prev_openings.get(pn_key)
                    or prev_r_runner.get("opening_win_odds")
                    or (w_odd if not scratched else None)
                )
                drop_pct = None
                if open_odd and w_odd and float(open_odd) > 0:
                    drop_pct = round((float(open_odd) - float(w_odd)) / float(open_odd) * 100.0, 1)

                t_pct = toto_shares.get(pn)
                if t_pct is None and toto_pool_name:
                    prev_tp = prev_r_runner.get("v_pct")
                    if prev_tp is None:
                        prev_tp = prev_r_runner.get("toto_pool_pct")
                    if prev_tp is not None:
                        t_pct = float(prev_tp)

                b_share = win_shares.get(pn)
                if b_share is None:
                    b_share = round(100.0 / w_odd, 1) if w_odd and w_odd > 0 else float(prev_r_runner.get("betting_share_pct") or 0.0)

                v_pct_rounded = round(float(t_pct), 2) if t_pct is not None else None
                runners_payload[pn_key] = {
                    "betting_share_pct": round(float(b_share), 1),
                    "win_odds": round(float(w_odd), 2) if w_odd else None,
                    "opening_win_odds": round(float(open_odd), 2) if open_odd else None,
                    "odds_drop_pct": drop_pct,
                    "is_odds_dropping": False,
                    "toto_pool_name": toto_pool_name,
                    "toto_pool_pct": v_pct_rounded,
                    "v_pct": v_pct_rounded,
                    "scratched": scratched,
                }
        else:
            runners_payload = dict(prev_runners)
            # Päivitetään pelijakaumat toto_poolista jos ne on juuri saatu, vaikka lähtö olisi jo sulkeutunut
            for pn, t_pct in toto_shares.items():
                if str(pn) in runners_payload:
                    v_pct_rounded = round(float(t_pct), 2)
                    runners_payload[str(pn)]["toto_pool_pct"] = v_pct_rounded
                    runners_payload[str(pn)]["v_pct"] = v_pct_rounded
                    if toto_pool_name:
                        runners_payload[str(pn)]["toto_pool_name"] = toto_pool_name
            kak_odds = dict(prev_race.get("kaksari_odds") or {})

        # Haetaan tulos valmistuneelle lähdölle jos sitä ei vielä ole
        outcome = prev_race.get("outcome")
        if is_finished and (not isinstance(outcome, dict) or not outcome.get("top2_pair")):
            try:
                res_raw = api._get_json(f"/race/{race_id}/results")
                placements: Dict[str, int] = {}
                p1 = p2 = None
                for res_item in res_raw.get("results", []) or []:
                    pos = res_item.get("position")
                    sn = res_item.get("startNumber")
                    if pos and sn:
                        pos_i, sn_i = int(pos), int(sn)
                        placements[str(sn_i)] = pos_i
                        if pos_i == 1 and p1 is None:
                            p1 = sn_i
                        elif pos_i == 2 and p2 is None:
                            p2 = sn_i
                if p1 is not None and p2 is not None:
                    kak_payout = None
                    if kak_pool_id:
                        try:
                            kres = api._get_json(f"/pool/{kak_pool_id}/results")
                            for k_item in kres.get("results", []) or []:
                                if k_item.get("refund"):
                                    continue
                                raw_p = k_item.get("probable") or k_item.get("probableOdds")
                                dec_p = _to_decimal_odds(raw_p)
                                if dec_p:
                                    kak_payout = dec_p
                                    break
                        except Exception:
                            pass
                    outcome = {
                        "winner": p1,
                        "top2_pair": sorted([p1, p2]),
                        "placements": placements,
                        "kaksari_payout": kak_payout,
                    }
            except Exception:
                pass

        races_payload[rkey] = {
            "race_id": race_id,
            "win_pool_id": int(win_pool_id) if win_pool_id else None,
            "kaksari_pool_id": int(kak_pool_id) if kak_pool_id else None,
            "kaksari_odds": kak_odds if kak_odds else dict(prev_race.get("kaksari_odds") or {}),
            "toto_pool_name": toto_pool_name,
            "toto_pool_id": int(toto_pool_id) if toto_pool_id else None,
            "toto_jackpot_eur": round(toto_jackpot_eur, 2),
            "has_jackpot": has_jackpot,
            "race_status": status,
            "start_time": _format_hhmm(start_ms) or prev_race.get("start_time") or "",
            "start_timestamp_ms": int(start_ms) if start_ms else prev_race.get("start_timestamp_ms"),
            "runners": runners_payload,
            "outcome": outcome,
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

    now_fi = _now_fi()
    payload = {
        "date_str": date_str,
        "track_name": track_name,
        "card_id": card_id,
        "updated_at": now_fi.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_iso": now_fi.isoformat(),
        "updated_epoch_ms": int(time.time() * 1000),
        "v_pools": v_pools_list,
        "toto_pools": v_pools_list,
        "races": races_payload,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "Päivitetty %s (%s %s): %d avointa, %d päättynyttä lähtöä.",
        output_path.name,
        track_name,
        date_str,
        open_count,
        finished_count,
    )
    return payload


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Hae päivän tuoreet kertoimet tiedostoon toto_odds.json")
    parser.add_argument("--output", default="toto_odds.json", help="Kohdetiedosto (oletus: toto_odds.json)")
    parser.add_argument("--opening", default="opening_odds.json", help="Avauskerrointiedosto")
    parser.add_argument("--date", help="Kohdepäivämäärä YYYY-MM-DD (oletus: tämä päivä Suomessa)")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    root = Path(__file__).resolve().parent
    out_p = Path(args.output)
    if not out_p.is_absolute():
        out_p = root / out_p
    open_p = Path(args.opening)
    if not open_p.is_absolute():
        open_p = root / open_p
    update_live_odds_snapshot(out_p, opening_path=open_p, target_date=args.date)

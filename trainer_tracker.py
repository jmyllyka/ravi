"""Valmentajien tallikommenttien historiallinen tallennus ja luotettavuusseuranta."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from comment_analyzer import CommentAnalysis
from data_fetcher import VeikkausTotoClient
from models import RaceCard

logger = logging.getLogger(__name__)


@dataclass
class TrainerReliability:
    """Valmentajan historiallinen osumatarkkuus positiivisille (+1/+2) kommenteille."""

    trainer_name: str
    total_evaluated: int
    positive_calls: int
    top2_hits: int
    top3_hits: int
    top2_pct: float
    top3_pct: float
    reliability_multiplier: float  # 0.25 .. 1.35
    is_reliable: bool

    def format_badge_text(self) -> str:
        if self.positive_calls == 0:
            return "Ei vielä arviohistoriaa"
        return (
            f"Top-3 {self.top3_pct:.0f} % / Top-2 {self.top2_pct:.0f} % "
            f"({self.positive_calls} pos. arviota)"
        )


def load_trainer_comments(path: str | Path) -> List[Dict[str, Any]]:
    """Lue tallennetut valmentajakommentit tiedostosta trainer_comments.json."""
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return list(data.get("comments") or [])
        if isinstance(data, list):
            return data
    except Exception as exc:
        logger.warning("Tiedoston %s luku epäonnistui (%s).", p, exc)
    return []


def save_trainer_comments(path: str | Path, records: List[Dict[str, Any]]) -> None:
    """Tallenna valmentajakommentit tiedostoon trainer_comments.json."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "comments": records}
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def update_historical_outcomes(
    records: List[Dict[str, Any]],
    today_str: str,
    client: Optional[VeikkausTotoClient] = None,
) -> int:
    """
    Tarkista aiempien ajojen arvioimattomille kommenteille toteutuneet sijoitukset
    Veikkauksen rajapinnasta (1. ja 2./3. sija).
    """
    pending = [
        r
        for r in records
        if not r.get("evaluated", False) and r.get("race_id") and str(r.get("date", "")) <= today_str
    ]
    if not pending:
        return 0

    api = client or VeikkausTotoClient(timeout_sec=10.0)
    race_cache: Dict[int, Dict[int, int]] = {}
    updated_count = 0

    for rec in pending:
        rid = int(rec["race_id"])
        if rid not in race_cache:
            placements: Dict[int, int] = {}
            try:
                res_raw = api._get_json(f"/race/{rid}/results")
                if str(res_raw.get("raceStatus", "")).upper() in {"OFFICIAL", "FINISHED", "RESULTS"}:
                    for item in res_raw.get("results", []) or []:
                        pos = item.get("position")
                        sn = item.get("startNumber")
                        if pos and sn and int(sn) not in placements:
                            placements[int(sn)] = int(pos)
                    # Merkitään tyhjäksi sanakirjaksi jos virallinen mutta ei kärkisijaa
                    race_cache[rid] = placements if placements else {-1: -1}
            except Exception as exc:
                logger.debug("Tulosten tarkistus lähdölle %s epäonnistui: %s", rid, exc)
                continue

        if rid not in race_cache:
            continue

        pos_map = race_cache[rid]
        sn = int(rec.get("program_number") or 0)
        place = pos_map.get(sn)
        rec["evaluated"] = True
        rec["placement"] = place
        rec["top2_hit"] = bool(place is not None and place <= 2)
        rec["top3_hit"] = bool(place is not None and place <= 3)
        updated_count += 1

    return updated_count


def compute_trainer_reliability(
    records: List[Dict[str, Any]],
    trainer_name: str,
) -> TrainerReliability:
    """Laske valmentajakohtainen historiallinen osumatarkkuus ja painokerroin."""
    key = (trainer_name or "").strip().lower()
    evaluated = [
        r
        for r in records
        if r.get("evaluated") and str(r.get("trainer", "")).strip().lower() == key
    ]
    positive = [r for r in evaluated if int(r.get("score", 0)) >= 1]
    pos_n = len(positive)
    top2_hits = sum(1 for r in positive if r.get("top2_hit"))
    top3_hits = sum(1 for r in positive if r.get("top3_hit"))

    top2_pct = (top2_hits / pos_n * 100.0) if pos_n > 0 else 0.0
    top3_pct = (top3_hits / pos_n * 100.0) if pos_n > 0 else 0.0

    # Bayesilaisesti tasoitettu luotettavuuskerroin (alkupriori 30 % Top-3)
    if pos_n == 0:
        multiplier = 0.70
        is_reliable = False
    else:
        smoothed_top3 = (top3_hits + 0.9) / (pos_n + 3.0)
        selectivity = (pos_n / len(evaluated)) if evaluated else 1.0
        # Harvoin kehuva ja hyvin osuva valmentaja saa korkeamman kertoimen (jopa 1.35)
        multiplier = max(0.25, min(1.35, 0.35 + smoothed_top3 * 1.45))
        if pos_n >= 3 and selectivity <= 0.55 and top3_pct >= 50.0:
            multiplier = min(1.35, multiplier + 0.12)
        is_reliable = (pos_n >= 3 and (top3_pct >= 45.0 or top2_pct >= 30.0))

    return TrainerReliability(
        trainer_name=trainer_name,
        total_evaluated=len(evaluated),
        positive_calls=pos_n,
        top2_hits=top2_hits,
        top3_hits=top3_hits,
        top2_pct=round(top2_pct, 1),
        top3_pct=round(top3_pct, 1),
        reliability_multiplier=round(multiplier, 3),
        is_reliable=is_reliable,
    )


def record_card_comments(
    records: List[Dict[str, Any]],
    race_card: RaceCard,
    analyses_by_runner: Dict[tuple[int, int], CommentAnalysis],
) -> None:
    """Lisää tai päivitä päivän analysoidut kommentit listaan duplikaatteja välttäen."""
    race_id_map = {r.race_number: r.race_id for r in race_card.races}
    existing_idx = {
        (r.get("date"), r.get("track"), r.get("race_number"), r.get("program_number")): idx
        for idx, r in enumerate(records)
    }

    for (rn, pn), ca in analyses_by_runner.items():
        key = (race_card.date_str, race_card.track_name, rn, pn)
        entry = {
            "date": race_card.date_str,
            "track": race_card.track_name,
            "race_number": rn,
            "race_id": race_id_map.get(rn),
            "program_number": pn,
            "horse": ca.horse_name,
            "trainer": ca.trainer_name,
            "score": ca.score,
            "summary": ca.summary,
            "source": ca.source,
            "evaluated": False,
            "placement": None,
            "top2_hit": None,
            "top3_hit": None,
        }
        if key in existing_idx:
            old = records[existing_idx[key]]
            if not old.get("evaluated"):
                records[existing_idx[key]] = entry
        else:
            records.append(entry)

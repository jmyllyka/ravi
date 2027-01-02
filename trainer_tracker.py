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
    broadcast_multiplier: float = 1.18
    category: str = "Neutraali"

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


def compute_broadcast_multiplier(rel: TrainerReliability) -> tuple[float, str]:
    """
    Palauta suoran ravilähetyksen haastatteluvalitsimen (+2 Valmentaja kehui) kerroin
    ja luotettavuuskategoria:
    - Kokenut / luotettava valmentaja: 1.25x
    - Neutraali / ei vielä tarpeeksi dataa: 1.18x
    - Yltiöoptimistinen (kehuu usein ilman tulosta): 1.10x
    """
    if rel.is_reliable or (rel.positive_calls >= 2 and rel.top3_pct >= 50.0):
        return 1.25, "Luotettava"
    selectivity = (rel.positive_calls / rel.total_evaluated) if rel.total_evaluated > 0 else 0.0
    if rel.positive_calls >= 3 and (
        rel.top3_pct < 30.0 or (rel.total_evaluated >= 4 and selectivity >= 0.70 and rel.top3_pct < 45.0)
    ):
        return 1.10, "Yltiöoptimistinen"
    return 1.18, "Neutraali"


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

    rel = TrainerReliability(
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
    b_mult, b_cat = compute_broadcast_multiplier(rel)
    rel.broadcast_multiplier = b_mult
    rel.category = b_cat
    return rel


def load_trainer_stats(path: str | Path) -> Dict[str, Any]:
    """Lue trainer_stats.json-tilastot ja tallennetut lähetyskommentit."""
    p = Path(path)
    if not p.is_file():
        return {"version": 1, "updated_at": "", "trainers": {}, "broadcast_interviews": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("version", 1)
            data.setdefault("trainers", {})
            data.setdefault("broadcast_interviews", [])
            return data
    except Exception as exc:
        logger.warning("Tiedoston %s luku epäonnistui (%s).", p, exc)
    return {"version": 1, "updated_at": "", "trainers": {}, "broadcast_interviews": []}


def save_trainer_stats(path: str | Path, payload: Dict[str, Any]) -> None:
    """Tallenna trainer_stats.json-tiedosto."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sync_broadcast_interviews_into_history(
    trainer_records: List[Dict[str, Any]],
    stats_payload: Dict[str, Any],
    today_str: str,
    client: Optional[VeikkausTotoClient] = None,
) -> int:
    """
    Tarkista tulokset lähetyksessä annetuille arvioille ja synkronoi ne valmentajan
    arviohistoriaan (trainer_comments / trainer_records), jotta järjestelmä oppii niistä.
    """
    interviews = list(stats_payload.get("broadcast_interviews") or [])
    if not interviews:
        return 0

    existing_keys = {
        (
            str(r.get("date") or ""),
            str(r.get("track") or ""),
            int(r.get("race_number") or 0),
            int(r.get("program_number") or 0),
            str(r.get("source") or ""),
        ): idx
        for idx, r in enumerate(trainer_records)
    }

    added_or_updated = 0
    pending_to_eval: List[Dict[str, Any]] = []
    for item in interviews:
        if not isinstance(item, dict):
            continue
        score = int(item.get("score") or 0)
        if score == 0:
            continue
        d_str = str(item.get("date") or "")
        t_str = str(item.get("track") or "")
        rn = int(item.get("race_number") or 0)
        pn = int(item.get("program_number") or 0)
        trainer = str(item.get("trainer") or "").strip()
        if not d_str or rn <= 0 or pn <= 0 or not trainer:
            continue

        b_key = (d_str, t_str, rn, pn, "broadcast")
        rec = {
            "date": d_str,
            "track": t_str,
            "race_number": rn,
            "race_id": item.get("race_id"),
            "program_number": pn,
            "horse": str(item.get("horse") or f"#{pn}"),
            "trainer": trainer,
            "score": score,
            "summary": f"Lähetyskommentti ({score:+d})",
            "source": "broadcast",
            "evaluated": bool(item.get("evaluated", False)),
            "placement": item.get("placement"),
            "top2_hit": item.get("top2_hit"),
            "top3_hit": item.get("top3_hit"),
        }
        if b_key not in existing_keys:
            trainer_records.append(rec)
            existing_keys[b_key] = len(trainer_records) - 1
            added_or_updated += 1
        elif not trainer_records[existing_keys[b_key]].get("evaluated"):
            trainer_records[existing_keys[b_key]].update(
                {"score": score, "race_id": item.get("race_id") or trainer_records[existing_keys[b_key]].get("race_id")}
            )

        if not item.get("evaluated") and item.get("race_id") and d_str <= today_str:
            pending_to_eval.append(item)

    if pending_to_eval:
        api = client or VeikkausTotoClient(timeout_sec=10.0)
        update_historical_outcomes(trainer_records, today_str, client=api)
        # Kopioi ratkaistut tulokset takaisin broadcast_interviews-listaan
        rec_by_key = {
            (
                str(r.get("date") or ""),
                str(r.get("track") or ""),
                int(r.get("race_number") or 0),
                int(r.get("program_number") or 0),
                str(r.get("source") or ""),
            ): r
            for r in trainer_records
        }
        for item in interviews:
            b_key = (
                str(item.get("date") or ""),
                str(item.get("track") or ""),
                int(item.get("race_number") or 0),
                int(item.get("program_number") or 0),
                "broadcast",
            )
            matched = rec_by_key.get(b_key)
            if matched and matched.get("evaluated"):
                item["evaluated"] = True
                item["placement"] = matched.get("placement")
                item["top2_hit"] = matched.get("top2_hit")
                item["top3_hit"] = matched.get("top3_hit")
                added_or_updated += 1

    return added_or_updated


def build_trainer_stats_payload(
    records: List[Dict[str, Any]],
    existing_stats: Optional[Dict[str, Any]] = None,
    extra_trainers: Optional[List[str]] = None,
    updated_at: str = "",
) -> Dict[str, Any]:
    """Rakenna valmentajakohtainen tilasto- ja kerroinhakemisto (trainer_stats.json)."""
    names_set = {
        str(r.get("trainer") or "").strip()
        for r in records
        if str(r.get("trainer") or "").strip()
    }
    if existing_stats and isinstance(existing_stats.get("trainers"), dict):
        names_set.update(k.strip() for k in existing_stats["trainers"].keys() if str(k).strip())
    for item in (existing_stats or {}).get("broadcast_interviews") or []:
        if isinstance(item, dict) and str(item.get("trainer") or "").strip():
            names_set.add(str(item["trainer"]).strip())
    for extra in extra_trainers or []:
        if str(extra or "").strip():
            names_set.add(str(extra).strip())

    trainers_map: Dict[str, Dict[str, Any]] = {}
    for t_name in sorted(names_set):
        rel = compute_trainer_reliability(records, t_name)
        b_mult, b_cat = compute_broadcast_multiplier(rel)
        b_evals = [
            r
            for r in records
            if r.get("evaluated")
            and str(r.get("source") or "") == "broadcast"
            and str(r.get("trainer") or "").strip().lower() == t_name.lower()
            and int(r.get("score") or 0) >= 1
        ]
        trainers_map[t_name] = {
            "trainer": t_name,
            "total_evaluated": rel.total_evaluated,
            "positive_calls": rel.positive_calls,
            "top2_hits": rel.top2_hits,
            "top3_hits": rel.top3_hits,
            "top2_pct": rel.top2_pct,
            "top3_pct": rel.top3_pct,
            "reliability_multiplier": rel.reliability_multiplier,
            "broadcast_multiplier": b_mult,
            "category": b_cat,
            "is_reliable": rel.is_reliable,
            "broadcast_positive_calls": len(b_evals),
            "broadcast_top3_hits": sum(1 for r in b_evals if r.get("top3_hit")),
        }

    return {
        "version": 1,
        "updated_at": updated_at,
        "trainers": trainers_map,
        "broadcast_interviews": list((existing_stats or {}).get("broadcast_interviews") or []),
    }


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

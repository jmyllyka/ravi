"""Kuukausittainen automaattikalibrointi live-ennustekirjanpidon (predictions_history.json) pohjalta."""

from __future__ import annotations

import argparse
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from analyzer import DEFAULT_FACTOR_WEIGHTS, MODEL_WEIGHTS_PATH
from data_fetcher import (
    VeikkausTotoClient,
    fetch_hippos_race_results,
    resolve_hippos_track_code,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("auto_calibrate")

CALIBRATABLE_FACTORS = tuple(DEFAULT_FACTOR_WEIGHTS.keys())
MAX_STEP_PCT = 0.10  # Turvaraja: enintään +/- 10 % muutos per kalibrointikerta
MIN_WEIGHT = 0.50
MAX_WEIGHT = 2.00


@dataclass
class CalibrationResult:
    """Yhteenveto automaattisen kalibroinnin tuloksista ja muutoksista."""

    updated: bool
    reason: str
    settled_races: int
    settled_runners: int
    kaksari_bets: int
    kaksari_wins: int
    kaksari_roi_pct: float
    old_weights: Dict[str, float]
    new_weights: Dict[str, float]
    factor_corrs: Dict[str, float]


def _pearson_corr(xs: List[float], ys: List[float]) -> float:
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


def _load_weights_payload(weights_path: Path) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "version": 1,
        "last_calibrated_month": "",
        "updated_at": "",
        "weights": dict(DEFAULT_FACTOR_WEIGHTS),
        "history": [],
    }
    if weights_path.is_file():
        try:
            loaded = json.loads(weights_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload.update(loaded)
                merged_w = dict(DEFAULT_FACTOR_WEIGHTS)
                for k, v in (loaded.get("weights") or {}).items():
                    if k in merged_w:
                        merged_w[k] = round(max(MIN_WEIGHT, min(MAX_WEIGHT, float(v))), 4)
                payload["weights"] = merged_w
                if not isinstance(payload.get("history"), list):
                    payload["history"] = []
        except Exception as exc:
            logger.warning("Tiedoston %s luku epäonnistui (%s), käytetään oletuspainoja.", weights_path, exc)
    return payload


def enrich_history_outcomes_from_hippos(
    history_path: Path,
    client: Optional[VeikkausTotoClient] = None,
    selected_bets_path: Optional[Path] = None,
) -> int:
    """
    Täydennä predictions_history.json-tiedoston ratkaisemattomat (menneet) lähdöt
    Suomen Hippoksen heppa2_backend-rajapinnan ja Veikkauksen Kaksari-tulosten avulla.
    Kun selected_bets.json on olemassa, tulokset tarkistetaan vain ruksatuille lähdöille.
    """
    if not history_path.is_file():
        return 0
    try:
        raw_history = json.loads(history_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    cards = raw_history.get("cards", []) if isinstance(raw_history, dict) else []
    if not cards:
        return 0

    sel_path = selected_bets_path or (history_path.parent / "selected_bets.json")
    has_selected_file = sel_path.is_file()
    sel_races: set[tuple[str, int]] = set()
    if has_selected_file:
        try:
            sel_raw = json.loads(sel_path.read_text(encoding="utf-8"))
            if isinstance(sel_raw, dict):
                for d_str, d_obj in sel_raw.items():
                    if not isinstance(d_obj, dict):
                        continue
                    for bet in d_obj.get("bets") or []:
                        if isinstance(bet, dict) and bet.get("race_number"):
                            sel_races.add((str(d_str), int(bet["race_number"])))
        except Exception:
            sel_races = set()

    today_str = datetime.now().strftime("%Y-%m-%d")
    updated = 0
    track_code_cache: Dict[Tuple[str, str], Optional[str]] = {}
    api_client: Optional[VeikkausTotoClient] = client

    for card in cards:
        c_date = str(card.get("date_str") or "")
        c_track = str(card.get("track_name") or "")
        if not c_date or not c_track or c_date > today_str:
            continue
        races = card.get("races") or []
        need_enrich = [
            r for r in races
            if r.get("race_id")
            and (not has_selected_file or (c_date, int(r.get("race_number") or 0)) in sel_races)
            and (
                not isinstance(r.get("outcome"), dict)
                or not r["outcome"].get("top2_pair")
            )
        ]
        if not need_enrich:
            continue

        tc_key = (c_date, c_track.lower())
        if tc_key not in track_code_cache:
            track_code_cache[tc_key] = resolve_hippos_track_code(c_date, c_track)
        htc = track_code_cache[tc_key]
        if not htc:
            continue

        for race in need_enrich:
            rn = int(race.get("race_number") or 0)
            if rn <= 0:
                continue
            h_rows = fetch_hippos_race_results(c_date, htc, rn)
            if not h_rows:
                continue
            placements: Dict[str, int] = {}
            gallops: Dict[str, bool] = {}
            dq_codes: Dict[str, str] = {}
            p1 = p2 = None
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

            if p1 is None or p2 is None:
                continue

            kaksari_payout = None
            k_pool_id = race.get("kaksari_pool_id")
            if k_pool_id:
                try:
                    api_client = api_client or VeikkausTotoClient(timeout_sec=8.0)
                    kres = api_client._get_json(f"/pool/{k_pool_id}/results")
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

            race["outcome"] = {
                "winner": p1,
                "top2_pair": sorted([p1, p2]),
                "placements": placements,
                "gallops": gallops,
                "dq_codes": dq_codes,
                "kaksari_payout": kaksari_payout,
                "hippos_enriched": True,
            }
            updated += 1

    if updated > 0 and isinstance(raw_history, dict):
        raw_history["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        history_path.write_text(json.dumps(raw_history, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("Hippos-tulosrikastus täydensi %d lähtöä tiedostoon %s.", updated, history_path)
    return updated


def run_monthly_calibration(
    history_path: Optional[Path] = None,
    weights_path: Optional[Path] = None,
    min_races: int = 20,
    monthly_once: bool = True,
    force: bool = False,
    dry_run: bool = False,
    sync_hippos: bool = True,
) -> CalibrationResult:
    """
    Analysoi predictions_history.json-tiedoston toteutuneet lähdöt ja säädä
    analyzer.py:n tekijäpainoja turvarajojen (+/- 10 % per ajo) sisällä.
    """
    root_dir = Path(__file__).resolve().parent
    h_path = history_path or (root_dir / "predictions_history.json")
    w_path = weights_path or MODEL_WEIGHTS_PATH

    weights_payload = _load_weights_payload(w_path)
    old_weights = dict(weights_payload["weights"])
    now = datetime.now()
    current_month = now.strftime("%Y-%m")

    if monthly_once and not force and weights_payload.get("last_calibrated_month") == current_month:
        return CalibrationResult(
            updated=False,
            reason=f"Kuukauden {current_month} kalibrointi on jo suoritettu.",
            settled_races=0,
            settled_runners=0,
            kaksari_bets=0,
            kaksari_wins=0,
            kaksari_roi_pct=0.0,
            old_weights=old_weights,
            new_weights=dict(old_weights),
            factor_corrs={k: 0.0 for k in CALIBRATABLE_FACTORS},
        )

    if not h_path.is_file():
        return CalibrationResult(
            updated=False,
            reason=f"Ennustehistoriaa ei löytynyt ({h_path}).",
            settled_races=0,
            settled_runners=0,
            kaksari_bets=0,
            kaksari_wins=0,
            kaksari_roi_pct=0.0,
            old_weights=old_weights,
            new_weights=dict(old_weights),
            factor_corrs={k: 0.0 for k in CALIBRATABLE_FACTORS},
        )

    if sync_hippos:
        try:
            enrich_history_outcomes_from_hippos(h_path, selected_bets_path=(h_path.parent / "selected_bets.json"))
        except Exception as exc:
            logger.debug("Hippos-tulosrikastus ohitettiin (%s).", exc)

    raw_history = json.loads(h_path.read_text(encoding="utf-8"))
    cards = raw_history.get("cards", []) if isinstance(raw_history, dict) else []

    sel_path = h_path.parent / "selected_bets.json"
    has_selected_file = sel_path.is_file()
    sel_pairs: set[tuple[str, int, str]] = set()
    if has_selected_file:
        try:
            sel_raw = json.loads(sel_path.read_text(encoding="utf-8"))
            if isinstance(sel_raw, dict):
                for d_str, d_obj in sel_raw.items():
                    if not isinstance(d_obj, dict):
                        continue
                    for bet in d_obj.get("bets") or []:
                        if not isinstance(bet, dict):
                            continue
                        rn_i = int(bet.get("race_number") or 0)
                        parts = [int(x) for x in str(bet.get("pair") or "").split("-") if x.strip().isdigit()]
                        if rn_i > 0 and len(parts) == 2:
                            sel_pairs.add((str(d_str), rn_i, f"{min(parts)}-{max(parts)}"))
        except Exception:
            sel_pairs = set()

    settled_races = 0
    settled_runners = 0
    kaksari_bets = 0
    kaksari_wins = 0
    kaksari_return = 0.0
    factor_xs: Dict[str, List[float]] = {k: [] for k in CALIBRATABLE_FACTORS}
    top2_ys: List[float] = []

    for card in cards:
        c_date = str(card.get("date_str") or "")
        for race in card.get("races", []) or []:
            outcome = race.get("outcome")
            if not isinstance(outcome, dict) or not outcome.get("top2_pair"):
                continue

            rn_i = int(race.get("race_number") or 0)
            win_pair = tuple(sorted(int(x) for x in outcome["top2_pair"]))
            payout = float(outcome.get("kaksari_payout") or 0.0)
            tier_key = str(race.get("kaksari_tier_key") or "")
            is_official_kak = (not race.get("is_novice")) and (tier_key in {"strong", "neutral", ""})
            picks = race.get("kaksari_picks") or []
            if is_official_kak:
                for p in picks:
                    pair_parts = [int(x) for x in str(p.get("pair") or "").split("-") if x.strip().isdigit()]
                    if len(pair_parts) != 2:
                        continue
                    pair_norm = f"{min(pair_parts)}-{max(pair_parts)}"
                    if has_selected_file and (c_date, rn_i, pair_norm) not in sel_pairs:
                        continue
                    kaksari_bets += 1
                    if tuple(sorted(pair_parts)) == win_pair and payout > 0:
                        kaksari_wins += 1
                        kaksari_return += payout

            runners = race.get("runners") or []
            runners_with_factors = [
                r for r in runners if not r.get("scratched") and isinstance(r.get("factor_scores"), dict)
            ]
            if not runners_with_factors:
                continue

            settled_races += 1
            win_set = set(win_pair)
            for r in runners_with_factors:
                prog = int(r.get("program_number") or 0)
                in_top2 = 1.0 if prog in win_set else 0.0
                top2_ys.append(in_top2)
                settled_runners += 1
                fscores = r["factor_scores"]
                for k in CALIBRATABLE_FACTORS:
                    factor_xs[k].append(float(fscores.get(k, 0.0)))

    k_roi = ((kaksari_return - kaksari_bets) / kaksari_bets * 100.0) if kaksari_bets > 0 else 0.0
    factor_corrs = {k: round(_pearson_corr(factor_xs[k], top2_ys), 4) for k in CALIBRATABLE_FACTORS}

    if settled_races < min_races:
        return CalibrationResult(
            updated=False,
            reason=(
                f"Toteutuneita factor_scores-lähtöjä vasta {settled_races}/{min_races}; "
                "painoja ei vielä muutettu."
            ),
            settled_races=settled_races,
            settled_runners=settled_runners,
            kaksari_bets=kaksari_bets,
            kaksari_wins=kaksari_wins,
            kaksari_roi_pct=round(k_roi, 1),
            old_weights=old_weights,
            new_weights=dict(old_weights),
            factor_corrs=factor_corrs,
        )

    # Lasketaan hillitty muutosaskel: vertaa kunkin muuttujan korrelaatiota muihin
    mean_corr = sum(factor_corrs.values()) / len(CALIBRATABLE_FACTORS)
    new_weights: Dict[str, float] = {}
    for k, old_w in old_weights.items():
        c = factor_corrs[k]
        if c < 0.0:
            # Negatiivinen ennustekorrelaatio live-datassa -> vaimenna turvarajan puitteissa
            raw_mult = max(1.0 - MAX_STEP_PCT, 1.0 + c * 0.5)
        else:
            # Suhteutettu askel keskiarvokorrelaatioon (+/- 10 % raja)
            rel_delta = (c - mean_corr) * 0.45
            raw_mult = max(1.0 - MAX_STEP_PCT, min(1.0 + MAX_STEP_PCT, 1.0 + rel_delta))

        step_bounded = max(old_w * (1.0 - MAX_STEP_PCT), min(old_w * (1.0 + MAX_STEP_PCT), old_w * raw_mult))
        clamped = max(MIN_WEIGHT, min(MAX_WEIGHT, step_bounded))
        new_weights[k] = round(clamped, 4)

    if not dry_run:
        weights_payload["last_calibrated_month"] = current_month
        weights_payload["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        weights_payload["weights"] = new_weights
        history_entries = list(weights_payload.get("history") or [])
        history_entries.append(
            {
                "calibrated_at": weights_payload["updated_at"],
                "month": current_month,
                "settled_races": settled_races,
                "kaksari_bets": kaksari_bets,
                "kaksari_wins": kaksari_wins,
                "kaksari_roi_pct": round(k_roi, 1),
                "factor_corrs": factor_corrs,
                "old_weights": old_weights,
                "new_weights": new_weights,
            }
        )
        weights_payload["history"] = history_entries[-24:]
        w_path.parent.mkdir(parents=True, exist_ok=True)
        w_path.write_text(json.dumps(weights_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return CalibrationResult(
        updated=not dry_run,
        reason="Painot kalibroitu live-kirjanpidon perusteella (+/- 10 % turvarajalla).",
        settled_races=settled_races,
        settled_runners=settled_runners,
        kaksari_bets=kaksari_bets,
        kaksari_wins=kaksari_wins,
        kaksari_roi_pct=round(k_roi, 1),
        old_weights=old_weights,
        new_weights=new_weights,
        factor_corrs=factor_corrs,
    )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Kuukausittainen automaattikalibrointi live-ennustehistoriasta")
    parser.add_argument("--min-races", type=int, default=20, help="Minimi toteutuneiden lähtöjen määrä (oletus 20)")
    parser.add_argument("--monthly", action="store_true", help="Aja enintään kerran kalenterikuukaudessa")
    parser.add_argument("--force", action="store_true", help="Pakota kalibrointi vaikka kuukausi olisi jo ajettu")
    parser.add_argument("--dry-run", action="store_true", help="Tulosta ehdotetut muutokset tallentamatta")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    res = run_monthly_calibration(
        min_races=args.min_races,
        monthly_once=args.monthly and not args.force,
        force=args.force,
        dry_run=args.dry_run,
    )
    logger.info("Auto-kalibrointi: %s", res.reason)
    logger.info(
        "Otanta: %d lähtöä, %d hevosta | Live Kaksari: %d/%d osumaa (ROI %+.1f %%)",
        res.settled_races,
        res.settled_runners,
        res.kaksari_wins,
        res.kaksari_bets,
        res.kaksari_roi_pct,
    )
    for k in CALIBRATABLE_FACTORS:
        logger.info(
            "  %-15s | r=%+.4f | paino: %.4f -> %.4f",
            k,
            res.factor_corrs[k],
            res.old_weights[k],
            res.new_weights[k],
        )

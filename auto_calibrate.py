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


def run_monthly_calibration(
    history_path: Optional[Path] = None,
    weights_path: Optional[Path] = None,
    min_races: int = 20,
    monthly_once: bool = True,
    force: bool = False,
    dry_run: bool = False,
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

    raw_history = json.loads(h_path.read_text(encoding="utf-8"))
    cards = raw_history.get("cards", []) if isinstance(raw_history, dict) else []

    settled_races = 0
    settled_runners = 0
    kaksari_bets = 0
    kaksari_wins = 0
    kaksari_return = 0.0
    factor_xs: Dict[str, List[float]] = {k: [] for k in CALIBRATABLE_FACTORS}
    top2_ys: List[float] = []

    for card in cards:
        for race in card.get("races", []) or []:
            outcome = race.get("outcome")
            if not isinstance(outcome, dict) or not outcome.get("top2_pair"):
                continue

            win_pair = tuple(sorted(int(x) for x in outcome["top2_pair"]))
            payout = float(outcome.get("kaksari_payout") or 0.0)
            picks = race.get("kaksari_picks") or []
            for p in picks:
                kaksari_bets += 1
                pair_parts = [int(x) for x in str(p.get("pair") or "").split("-") if x.strip().isdigit()]
                if len(pair_parts) == 2 and tuple(sorted(pair_parts)) == win_pair and payout > 0:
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

"""Yllättäjien tunnistus ja päivän parhaiden tilastopoikkeamien koonti."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from models import (
    DailyReport,
    HorseAnalysis,
    RaceAnalysis,
    RaceCard,
    VGameLeg,
    VGameSystem,
)

V_POOL_PRIORITY: Dict[str, int] = {
    "Toto75": 5,
    "Toto76": 4,
    "Toto65": 3,
    "Toto5": 2,
    "Toto4": 1,
}


def classify_v_game_runners(race_analyses: List[RaceAnalysis]) -> None:
    """
    Merkitse V-pelien (Toto4/5/65/75/76) osalähtöjen hevosille roolit:
    - 🔒 VARMA-EHDOKAS: Ennuste >= 35 % ja Ennuste >= Pelattu * 0.90
    - ⚠️ YLIPELATTU SUOSIKKI: Pelattu >= 40 % ja Pelattu - Ennuste >= 12 %-yks.
    - 💎 IDEAMERKKI: Ennuste >= 14 % ja Ennuste >= Pelattu * 1.60
    """
    for ra in race_analyses:
        pool_name = ra.race.toto_pool_name
        for h in ra.analyses:
            h.is_v_banker = False
            h.is_v_overbet = False
            h.is_v_idea = False
            h.v_tag_label = ""
            if h.scratched or not pool_name:
                continue

            v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            if h.forecast_pct >= 35.0 and h.forecast_pct >= v_pct * 0.90:
                h.is_v_banker = True
            if v_pct >= 40.0 and (v_pct - h.forecast_pct) >= 12.0:
                h.is_v_overbet = True
            if h.forecast_pct >= 14.0 and v_pct > 0.0 and h.forecast_pct >= v_pct * 1.60:
                h.is_v_idea = True

            if h.is_v_banker:
                h.v_tag_label = "🔒 VARMA-EHDOKAS"
            elif h.is_v_idea:
                h.v_tag_label = "💎 IDEAMERKKI"
            elif h.is_v_overbet:
                h.v_tag_label = "⚠️ YLIPELATTU SUOSIKKI"


def build_v_game_system(race_analyses: List[RaceAnalysis]) -> Optional[VGameSystem]:
    """Muodosta päivän pää-V-peliin ehdotettu systeemirunko (1–2 varmaa + 2–5 merkkiä muille kohteille)."""
    classify_v_game_runners(race_analyses)

    by_pool: Dict[str, List[RaceAnalysis]] = {}
    for ra in race_analyses:
        pname = ra.race.toto_pool_name
        if pname:
            by_pool.setdefault(pname, []).append(ra)

    if not by_pool:
        return None

    primary_pool = max(
        by_pool.keys(),
        key=lambda p: (V_POOL_PRIORITY.get(p, 0), len(by_pool[p])),
    )
    pool_races = sorted(by_pool[primary_pool], key=lambda ra: ra.race.race_number)
    max_bankers = 1 if len(pool_races) <= 4 else 2

    banker_candidates: List[Tuple[float, int, HorseAnalysis]] = []
    idea_candidates: List[Tuple[float, HorseAnalysis]] = []
    overbet_candidates: List[Tuple[float, HorseAnalysis]] = []

    for ra in pool_races:
        for h in ra.analyses:
            if h.scratched:
                continue
            v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            if h.is_v_banker:
                score = h.forecast_pct + max(0.0, h.forecast_pct - v_pct) * 0.4
                banker_candidates.append((score, ra.race.race_number, h))
            if h.is_v_idea:
                ratio = h.forecast_pct / max(0.5, v_pct)
                idea_candidates.append((ratio * 10.0 + (h.forecast_pct - v_pct), h))
            if h.is_v_overbet:
                overbet_candidates.append((v_pct - h.forecast_pct, h))

    banker_candidates.sort(key=lambda x: x[0], reverse=True)
    banker_race_nums: Dict[int, HorseAnalysis] = {}
    for _, rnum, bh in banker_candidates:
        if rnum not in banker_race_nums:
            banker_race_nums[rnum] = bh
            if len(banker_race_nums) >= max_bankers:
                break

    legs: List[VGameLeg] = []
    for idx, ra in enumerate(pool_races, start=1):
        active = [h for h in ra.analyses if not h.scratched and h.forecast_pct > 0]
        if not active:
            continue
        rnum = ra.race.race_number
        if rnum in banker_race_nums:
            bh = banker_race_nums[rnum]
            legs.append(
                VGameLeg(
                    leg_number=idx,
                    race_number=rnum,
                    pool_name=primary_pool,
                    selections=[bh.program_number],
                    banker_nums=[bh.program_number],
                    idea_nums=[h.program_number for h in active if h.is_v_idea],
                    overbet_nums=[h.program_number for h in active if h.is_v_overbet],
                    is_banker_leg=True,
                    runner_labels=[f"#{bh.program_number} {bh.horse_name} 🔒"],
                )
            )
            continue

        # Muut kohteet: 2–5 merkkiä (priorisoidaan korkea ennuste-% + ideamerkit, vältetään ylipelattuja)
        scored = []
        for h in active:
            pri = h.forecast_pct + (8.0 if h.is_v_idea else 0.0) - (10.0 if h.is_v_overbet else 0.0)
            scored.append((pri, h))
        scored.sort(key=lambda x: x[0], reverse=True)

        picked: List[HorseAnalysis] = []
        cum_pct = 0.0
        for _, h in scored:
            picked.append(h)
            cum_pct += h.forecast_pct
            if len(picked) >= 2 and (cum_pct >= 84.0 or len(picked) >= 5):
                break
        if len(picked) < 2 and len(scored) >= 2:
            picked = [x[1] for x in scored[:2]]

        picked.sort(key=lambda h: h.program_number)
        labels = []
        for h in picked:
            tag = " 💎" if h.is_v_idea else (" ⚠️" if h.is_v_overbet else "")
            labels.append(f"#{h.program_number} {h.horse_name}{tag}")

        legs.append(
            VGameLeg(
                leg_number=idx,
                race_number=rnum,
                pool_name=primary_pool,
                selections=[h.program_number for h in picked],
                banker_nums=[h.program_number for h in active if h.is_v_banker],
                idea_nums=[h.program_number for h in active if h.is_v_idea],
                overbet_nums=[h.program_number for h in active if h.is_v_overbet],
                is_banker_leg=False,
                runner_labels=labels,
            )
        )

    total_rows = math.prod(len(leg.selections) for leg in legs) if legs else 0
    idea_candidates.sort(key=lambda x: x[0], reverse=True)
    overbet_candidates.sort(key=lambda x: x[0], reverse=True)

    t75_only7_mode: Optional[bool] = None
    t75_tip = ""
    if primary_pool.upper() in {"TOTO75", "T75"} and pool_races:
        top1_pcts = [
            max((h.forecast_pct for h in ra.analyses if not h.scratched), default=0.0)
            for ra in pool_races
        ]
        avg_top1_pct = sum(top1_pcts) / len(top1_pcts) if top1_pcts else 0.0
        banker_leg_count = sum(
            1 for ra in pool_races if any(h.is_v_banker for h in ra.analyses if not h.scratched)
        )
        if banker_leg_count >= 2 or avg_top1_pct >= 34.0:
            t75_only7_mode = True
            t75_tip = "💡 T75-vinkki: Valitse VAIN 7 OIKEIN (2,5x voitto) – suosikkipainotteinen kierros"
        else:
            t75_only7_mode = False
            t75_tip = "💡 T75-vinkki: Pelaa KAIKKI VOITTOLUOKAT (7, 6 ja 5 oikein) – alavoitot suojaavat yllätyskierroksella"

    return VGameSystem(
        pool_name=primary_pool,
        legs=legs,
        total_rows=total_rows,
        best_banker=banker_candidates[0][2] if banker_candidates else None,
        best_idea=idea_candidates[0][1] if idea_candidates else None,
        top_overbet=overbet_candidates[0][1] if overbet_candidates else None,
        t75_only7_mode=t75_only7_mode,
        t75_tip=t75_tip,
    )


def detect_upsets(
    race_analyses: List[RaceAnalysis],
    min_forecast_pct: float = 15.0,
    max_betting_pct: float = 6.0,
    min_positive_signals: int = 2,
) -> List[HorseAnalysis]:
    """
    Tunnista yllättäjät vertaamalla Ennuste-%:a pelijakaumaan (Kannatus-%).

    Kriteerit (oletus):
    - Hevonen ei ole poissa
    - Ennuste-% > 15.0 % (tai >= min_forecast_pct)
    - Pelijakauma < 6.0 % (tai <= max_betting_pct)
    - Vähintään 2 vahvaa positiivista signaalia
    """
    upsets: List[HorseAnalysis] = []

    for ra in race_analyses:
        for h in ra.analyses:
            if h.scratched:
                continue

            market_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            market_label = f"{h.toto_pool_name} " if h.toto_pool_name else ""
            has_reliable_plus2 = (h.comment_score == 2 and h.trainer_is_reliable)
            has_prob_edge = (
                h.forecast_pct > min_forecast_pct
                and 0.0 <= market_pct < max_betting_pct
            )
            has_signals = (len(h.positive_signals) >= min_positive_signals) or has_reliable_plus2

            if has_prob_edge and has_signals:
                edge = h.forecast_pct - market_pct
                signals_txt = ", ".join(h.positive_signals)
                h.is_upset = True
                h.upset_reason = (
                    f"Ennuste {h.forecast_pct:.1f} % vs. {market_label}pelattu {market_pct:.1f} % "
                    f"(+{edge:.1f} %-yks. arvoetu). Positiiviset signaalit: {signals_txt}."
                )
                upsets.append(h)

    upsets.sort(
        key=lambda u: (u.forecast_pct - (u.toto_pool_pct if u.toto_pool_pct is not None else u.betting_share_pct)),
        reverse=True,
    )
    return upsets


def extract_statistical_highlights(
    race_analyses: List[RaceAnalysis],
    upsets: List[HorseAnalysis],
    limit: int = 6,
) -> List[str]:
    """Poimi päivän keskeisimmät tilastopoikkeamat tiivistelmää varten."""
    highlights: List[str] = []

    for u in upsets[:3]:
        u_pct = u.toto_pool_pct if u.toto_pool_pct is not None else u.betting_share_pct
        u_lbl = f"{u.toto_pool_name} " if u.toto_pool_name else ""
        highlights.append(
            f"L{u.race_number} #{u.program_number} {u.horse_name} ({u.driver_name}): "
            f"Ennuste {u.forecast_pct:.1f} % vs. {u_lbl}pelattu {u_pct:.1f} % — "
            f"{', '.join(u.positive_signals)}."
        )

    candidates: List[tuple[float, str]] = []
    for ra in race_analyses:
        for h in ra.analyses:
            if h.scratched:
                continue
            if h.is_odds_dropping and h.opening_win_odds and h.win_odds:
                candidates.append(
                    (
                        (h.odds_drop_pct or 25.0) + 10.0,
                        f"L{h.race_number} #{h.program_number} {h.horse_name}: KERROIN LASKUSSA "
                        f"({h.opening_win_odds:.2f} → {h.win_odds:.2f}, -{h.odds_drop_pct:.1f} %).",
                    )
                )
            if h.comment_score == 2 and h.trainer_is_reliable and h.comment_summary:
                candidates.append(
                    (
                        22.0,
                        f"L{h.race_number} #{h.program_number} {h.horse_name} (valm. {h.trainer_name}, {h.trainer_reliability_text}): "
                        f"+2 kuntoarvio – \"{h.comment_summary}\"",
                    )
                )
            if h.is_upset:
                continue
            edge = h.forecast_pct - h.betting_share_pct
            if edge >= 6.0 and h.positive_signals:
                candidates.append(
                    (
                        edge,
                        f"L{h.race_number} #{h.program_number} {h.horse_name}: alipelattu "
                        f"(Ennuste {h.forecast_pct:.1f} % vs. {h.betting_share_pct:.1f} %, "
                        f"signaalit: {', '.join(h.positive_signals)}).",
                    )
                )
            elif edge <= -10.0 and h.betting_share_pct >= 25.0:
                layoff_txt = h.factors.get("layoff")
                reason = layoff_txt.summary if layoff_txt and layoff_txt.score < -0.15 else "korkea kannatus suhteessa statistiikkaan"
                candidates.append(
                    (
                        abs(edge),
                        f"L{h.race_number} #{h.program_number} {h.horse_name}: ylipelattu suosikki "
                        f"(Pelattu {h.betting_share_pct:.1f} % vs. ennuste {h.forecast_pct:.1f} %; {reason}).",
                    )
                )

    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, text in candidates:
        if len(highlights) >= limit:
            break
        highlights.append(text)

    return highlights


def build_daily_report(
    race_card: RaceCard,
    race_analyses: List[RaceAnalysis],
    min_forecast_pct: float = 15.0,
    max_betting_pct: float = 6.0,
) -> DailyReport:
    """Kokoa valmis päivän raportti analyyseistä, V-pelirungosta, yllättäjistä ja tilastopoikkeamista."""
    v_game_system = build_v_game_system(race_analyses)
    upsets = detect_upsets(
        race_analyses,
        min_forecast_pct=min_forecast_pct,
        max_betting_pct=max_betting_pct,
    )
    highlights = extract_statistical_highlights(race_analyses, upsets)
    return DailyReport(
        race_card=race_card,
        race_analyses=race_analyses,
        upsets=upsets,
        statistical_highlights=highlights,
        v_game_system=v_game_system,
    )

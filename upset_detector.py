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
    - 🔒 VARMA-EHDOKAS:
      * Autolähtö: Ennuste >= 35 % ja Ennuste >= Pelattu * 0.90
      * Volttilähtö: Ennuste >= 40 %, Ennuste >= Pelattu * 0.90 ja gallop_rate == 0
    - ⚠️ YLIPELATTU SUOSIKKI: Pelattu >= 40 % ja Pelattu - Ennuste >= 12 %-yks.
    - 💎 IDEAMERKKI: Ennuste >= 15 % ja Ennuste >= Pelattu * 1.60
    """
    for ra in race_analyses:
        pool_name = ra.race.toto_pool_name
        is_volt = ra.race.start_method == "volt"
        for h in ra.analyses:
            h.is_v_banker = False
            h.is_v_overbet = False
            h.is_v_idea = False
            h.v_tag_label = ""
            if h.scratched or not pool_name:
                continue

            v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            if is_volt:
                if h.forecast_pct >= 40.0 and h.forecast_pct >= v_pct * 0.90 and h.gallop_rate == 0.0:
                    h.is_v_banker = True
            else:
                if h.forecast_pct >= 35.0 and h.forecast_pct >= v_pct * 0.90:
                    h.is_v_banker = True
            if v_pct >= 40.0 and (v_pct - h.forecast_pct) >= 12.0:
                h.is_v_overbet = True
            if h.forecast_pct >= 15.0 and v_pct > 0.0 and h.forecast_pct >= v_pct * 1.60:
                h.is_v_idea = True

            if h.is_v_banker:
                h.v_tag_label = "🔒 VARMA-EHDOKAS"
            elif h.is_v_idea:
                h.v_tag_label = "💎 IDEAMERKKI"
            elif h.is_v_overbet:
                h.v_tag_label = "⚠️ YLIPELATTU SUOSIKKI"


def build_v_game_system(race_analyses: List[RaceAnalysis], max_total_rows: Optional[int] = None) -> Optional[VGameSystem]:
    """
    Muodosta päivän pää-V-peliin ehdotettu systeemirunko:
    - Jos >= 35 % varmoja löytyy: 1–2 varmaa + 2–4 merkkiä muihin kohteisiin.
    - Jos >= 35 % varmaa ei löydy: valitse korkeimman positiivisen edun kärkihevonen (>= 24 %)
      "🔑 Tukipilari / Ideavarma" -lähdöksi (1–2 merkkiä) ja rajoita muut kohteet 2–4 merkkiin.
    - Mitoitus pelimuodon mukaan:
      * Toto75 (0,05 €/rivi): tavoitebudjetti 15,00–20,00 € (300–400 riviä) täydentämällä
        alipelatuilla arvo-haastajilla (ennuste >= 9.0 % ja Ennuste-% > Pelattu-%).
      * Toto65 (0,10 €/rivi): max 150 riviä (~10–15 €).
      * Toto5 / Toto4 (0,10 €/rivi): max 120 riviä (~6–12 €).
    """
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
    p_upper = primary_pool.upper()
    is_t75_pool = p_upper in {"TOTO75", "T75"}
    if p_upper in {"TOTO75", "T75"}:
        row_price = 0.05
        default_max_rows = 400
        target_min_rows = 300 if max_total_rows is None else 0
    elif p_upper in {"TOTO76", "T76"}:
        row_price = 0.05
        default_max_rows = 240
        target_min_rows = 0
    elif p_upper in {"TOTO65", "T65"}:
        row_price = 0.10
        default_max_rows = 150
        target_min_rows = 0
    else:
        row_price = 0.10
        default_max_rows = 120
        target_min_rows = 0

    eff_max_rows = max_total_rows if max_total_rows is not None else default_max_rows
    max_bankers = 1 if len(pool_races) <= 4 else 2

    banker_candidates: List[Tuple[float, int, HorseAnalysis]] = []
    pillar_candidates: List[Tuple[float, int, HorseAnalysis]] = []
    idea_candidates: List[Tuple[float, HorseAnalysis]] = []
    overbet_candidates: List[Tuple[float, HorseAnalysis]] = []

    for ra in pool_races:
        for h in ra.analyses:
            if h.scratched:
                continue
            v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
            edge = h.forecast_pct - v_pct
            if h.is_v_banker:
                score = h.forecast_pct + max(0.0, edge) * 0.4
                banker_candidates.append((score, ra.race.race_number, h))
            elif not h.is_v_overbet and h.forecast_pct >= 24.0 and edge > 0.0:
                pillar_candidates.append((edge + h.forecast_pct * 0.25, ra.race.race_number, h))
            if h.is_v_idea:
                ratio = h.forecast_pct / max(0.5, v_pct)
                idea_candidates.append((ratio * 10.0 + edge, h))
            if h.is_v_overbet:
                overbet_candidates.append((v_pct - h.forecast_pct, h))

    banker_candidates.sort(key=lambda x: x[0], reverse=True)
    banker_race_nums: Dict[int, HorseAnalysis] = {}
    for _, rnum, bh in banker_candidates:
        if rnum not in banker_race_nums:
            banker_race_nums[rnum] = bh
            if len(banker_race_nums) >= max_bankers:
                break

    pillar_race_nums: Dict[int, HorseAnalysis] = {}
    if not banker_race_nums:
        if not pillar_candidates:
            # Varamalli: korkein >= 24 % ennuste (ei ylipelattu) vaikkei v_pct-etua olisi suurta
            for ra in pool_races:
                for h in ra.analyses:
                    if not h.scratched and not h.is_v_overbet and h.forecast_pct >= 24.0:
                        v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
                        pillar_candidates.append(((h.forecast_pct - v_pct) + h.forecast_pct * 0.25, ra.race.race_number, h))
        pillar_candidates.sort(key=lambda x: x[0], reverse=True)
        if pillar_candidates:
            _, prnum, ph = pillar_candidates[0]
            pillar_race_nums[prnum] = ph

    max_leg_marks = 4
    leg_scored_lists: List[List[HorseAnalysis]] = []
    leg_picks: List[List[HorseAnalysis]] = []
    leg_meta: List[Tuple[int, int, List[HorseAnalysis], bool, bool]] = []  # (idx, rnum, active, is_banker, is_pillar)

    for idx, ra in enumerate(pool_races, start=1):
        active = [h for h in ra.analyses if not h.scratched and h.forecast_pct > 0]
        if not active:
            continue
        rnum = ra.race.race_number
        if rnum in banker_race_nums:
            bh = banker_race_nums[rnum]
            leg_scored_lists.append([bh])
            leg_picks.append([bh])
            leg_meta.append((idx, rnum, active, True, False))
            continue

        if rnum in pillar_race_nums:
            ph = pillar_race_nums[rnum]
            rest = sorted([h for h in active if h.program_number != ph.program_number], key=lambda h: h.forecast_pct, reverse=True)
            p_limit = 1 if (ph.forecast_pct >= 29.0 or len(pool_races) >= 6 or not rest) else 2
            picked_p = [ph] + (rest[:1] if p_limit == 2 else [])
            leg_scored_lists.append([ph] + rest)
            leg_picks.append(picked_p)
            leg_meta.append((idx, rnum, active, False, True))
            continue

        scored = []
        for h in active:
            pri = h.forecast_pct + (8.0 if h.is_v_idea else 0.0) - (10.0 if h.is_v_overbet else 0.0)
            scored.append((pri, h))
        scored.sort(key=lambda x: x[0], reverse=True)
        ordered_active = [x[1] for x in scored]

        picked: List[HorseAnalysis] = []
        cum_pct = 0.0
        for h in ordered_active:
            picked.append(h)
            cum_pct += h.forecast_pct
            if len(picked) >= 2 and (cum_pct >= 78.0 or len(picked) >= max_leg_marks):
                break
        if len(picked) < 2 and len(ordered_active) >= 2:
            picked = ordered_active[:2]

        leg_scored_lists.append(ordered_active)
        leg_picks.append(picked)
        leg_meta.append((idx, rnum, active, False, False))

    # Varmista ettei kokonaisrivimäärä koskaan ylitä eff_max_rows
    while leg_picks and math.prod(len(p) for p in leg_picks) > eff_max_rows:
        trim_idx: Optional[int] = None
        trim_score = float("inf")
        for i, picked in enumerate(leg_picks):
            _, _, _, is_banker, is_pillar = leg_meta[i]
            min_len = 1 if (is_banker or is_pillar) else 2
            if len(picked) <= min_len:
                continue
            # Karsitaan ensin siitä kohteesta, jossa viimeisen merkin todennäköisyys on pienin
            drop_pct = picked[-1].forecast_pct
            if drop_pct < trim_score:
                trim_score = drop_pct
                trim_idx = i
        if trim_idx is None:
            break
        leg_picks[trim_idx].pop()

    # Toto75-budjetin täyttö (15,00 – 20,00 € = 300 – 400 riviä 0,05 € rivihinnalla)
    added_value_nums_by_leg: List[set[int]] = [set() for _ in leg_picks]
    if is_t75_pool and target_min_rows > 0 and leg_picks:
        true_banker_count = len(banker_race_nums)
        while True:
            cur_rows = math.prod(len(p) for p in leg_picks)
            if cur_rows >= target_min_rows:
                break

            def _pick_best_extra(allow_single_anchor: bool) -> Optional[Tuple[int, HorseAnalysis]]:
                best_rank: Optional[Tuple[float, float, float]] = None
                best_cand: Optional[Tuple[int, HorseAnalysis]] = None
                for i, picked in enumerate(leg_picks):
                    _, _, active, is_banker, is_pillar = leg_meta[i]
                    if len(picked) >= 6:
                        continue
                    if is_banker or is_pillar:
                        # Lukittuihin huippuvarmoihin ei lisätä jos kierroksella >= 2 varmaa;
                        # jos 0–1 varmaa, laajennetaan tukipilari-/varmakohde vasta toissijaisena
                        if not allow_single_anchor or (is_banker and true_banker_count >= 2):
                            continue
                    cur_len = len(picked)
                    new_rows = (cur_rows // max(1, cur_len)) * (cur_len + 1)
                    if new_rows > eff_max_rows:
                        continue
                    used_nums = {h.program_number for h in picked}
                    for h in active:
                        if h.program_number in used_nums or h.is_v_overbet:
                            continue
                        v_pct = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
                        if h.forecast_pct < 9.0 or h.forecast_pct <= v_pct:
                            continue
                        ev_ratio = h.forecast_pct / max(0.5, v_pct)
                        edge = h.forecast_pct - v_pct
                        rank = (ev_ratio, edge, h.forecast_pct)
                        if best_rank is None or rank > best_rank:
                            best_rank = rank
                            best_cand = (i, h)
                return best_cand

            chosen = _pick_best_extra(allow_single_anchor=False)
            if chosen is None and true_banker_count <= 1:
                chosen = _pick_best_extra(allow_single_anchor=True)
            if chosen is None:
                break
            c_idx, c_horse = chosen
            leg_picks[c_idx].append(c_horse)
            added_value_nums_by_leg[c_idx].add(c_horse.program_number)

    legs: List[VGameLeg] = []
    for i, picked in enumerate(leg_picks):
        idx, rnum, active, is_banker, is_pillar = leg_meta[i]
        added_nums = added_value_nums_by_leg[i]
        sorted_p = sorted(picked, key=lambda h: h.program_number)
        labels = []
        for h in sorted_p:
            if h.program_number in added_nums:
                tag = (" 💎" if h.is_v_idea else "") + " +Haastaja (arvo)"
            elif is_banker and h.program_number == banker_race_nums[rnum].program_number:
                tag = " 🔒"
            elif is_pillar and h.program_number == pillar_race_nums[rnum].program_number:
                tag = " 🔑"
            elif h.is_v_idea:
                tag = " 💎"
            elif h.is_v_overbet:
                tag = " ⚠️"
            else:
                tag = ""
            labels.append(f"#{h.program_number} {h.horse_name}{tag}")

        legs.append(
            VGameLeg(
                leg_number=idx,
                race_number=rnum,
                pool_name=primary_pool,
                selections=[h.program_number for h in sorted_p],
                banker_nums=[h.program_number for h in active if h.is_v_banker],
                idea_nums=[h.program_number for h in active if h.is_v_idea],
                overbet_nums=[h.program_number for h in active if h.is_v_overbet],
                added_value_nums=sorted(added_nums),
                is_banker_leg=bool((is_banker or is_pillar) and len(sorted_p) == 1),
                runner_labels=labels,
            )
        )

    total_rows = math.prod(len(leg.selections) for leg in legs) if legs else 0
    total_cost_eur = round(total_rows * row_price, 2)
    idea_candidates.sort(key=lambda x: x[0], reverse=True)
    overbet_candidates.sort(key=lambda x: x[0], reverse=True)
    best_banker_obj: Optional[HorseAnalysis] = None
    if banker_candidates:
        best_banker_obj = banker_candidates[0][2]
    elif pillar_candidates:
        best_banker_obj = pillar_candidates[0][2]

    t75_only7_mode: Optional[bool] = None
    t75_tip = ""
    jackpot_eur = max((float(ra.race.toto_jackpot_eur or 0.0) for ra in pool_races), default=0.0)
    has_jackpot = any(bool(ra.race.has_jackpot) or float(ra.race.toto_jackpot_eur or 0.0) > 0.0 for ra in pool_races)
    p_upper = primary_pool.upper()
    if p_upper in {"TOTO75", "T75", "TOTO65", "T65"} and pool_races:
        is_t75 = p_upper in {"TOTO75", "T75"}
        top1_pcts = [
            max((h.forecast_pct for h in ra.analyses if not h.scratched), default=0.0)
            for ra in pool_races
        ]
        avg_top1_pct = sum(top1_pcts) / len(top1_pcts) if top1_pcts else 0.0
        banker_leg_count = sum(
            1 for ra in pool_races if any(h.is_v_banker for h in ra.analyses if not h.scratched)
        )
        weak_fav_legs = sum(
            1
            for ra in pool_races
            if (
                max((h.forecast_pct for h in ra.analyses if not h.scratched), default=0.0) < 20.0
                or max(
                    (
                        (h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct)
                        for h in ra.analyses
                        if not h.scratched
                    ),
                    default=0.0,
                ) < 15.0
            )
        )
        is_extreme_upset = (banker_leg_count == 0) and (weak_fav_legs >= 2) and (avg_top1_pct < 26.0)
        p_tag = "T75" if is_t75 else "T65"
        jp_str = f" ({jackpot_eur:,.0f} €)".replace(",", " ") if jackpot_eur > 0 else ""

        if has_jackpot:
            if not is_extreme_upset:
                t75_only7_mode = True
                top_mode_lbl = "Vain 7 oikein (2,5x)" if is_t75 else "Vain ylin voittoluokka (2,5x)"
                t75_tip = (
                    f"💡 {p_tag} JACKPOT{jp_str}: {top_mode_lbl} – "
                    "Jackpot maksetaan kokonaisuudessaan ylimpään voittoluokkaan – 2,5x-kerroin maksimoi jackpot-osuuden"
                )
            else:
                t75_only7_mode = False
                t75_tip = (
                    f"💡 {p_tag} JACKPOT{jp_str}, poikkeuksellisen vaikea yllätyskierros (0 varmaa): "
                    "Pelaa KAIKKI VOITTOLUOKAT (7-6-5) – 6 oikein -tuloksetkin maksavat merkittävästi"
                )
        elif is_t75:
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
        row_price=row_price,
        total_cost_eur=total_cost_eur,
        best_banker=best_banker_obj,
        best_idea=idea_candidates[0][1] if idea_candidates else None,
        top_overbet=overbet_candidates[0][1] if overbet_candidates else None,
        t75_only7_mode=t75_only7_mode,
        t75_tip=t75_tip,
        has_jackpot=has_jackpot,
        jackpot_eur=round(jackpot_eur, 2),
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

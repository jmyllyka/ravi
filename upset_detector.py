"""Yllättäjien tunnistus ja päivän parhaiden tilastopoikkeamien koonti."""

from __future__ import annotations

from typing import List

from models import DailyReport, HorseAnalysis, RaceAnalysis, RaceCard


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
    """Kokoa valmis päivän raportti analyyseistä, yllättäjistä ja tilastopoikkeamista."""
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
    )

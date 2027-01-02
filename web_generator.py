"""Kevyen, mobiiliystävällisen HTML/CSS/JS-raviraportin generointi reaaliaikaisella Toto-peliprosenttien ja kerroinlaskujen seurannalla."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List

from analyzer import classify_race_segment, get_kaksari_anchor_min_pct
from models import DailyReport, HorseAnalysis, RaceAnalysis

TRACK_COND_BADGES = {
    "hyvä": ("Hyvä / nopea rata", "cond-good"),
    "kostea": ("Kostea rata", "cond-damp"),
    "raskas": ("Raskas / kurainen rata", "cond-heavy"),
    "talvirata": ("Talvirata / polanne", "cond-winter"),
}


def _esc(val: object) -> str:
    return html.escape(str(val), quote=True)


def _format_share_text(h: HorseAnalysis) -> str:
    """Muotoile rivillä näkyvä Ennuste-%, Toto-peliprosentti (tai 100/kerroin) ja voittajakerroin."""
    odds_txt = f"{h.win_odds:.2f}" if h.win_odds else "–"
    if h.toto_pool_name and h.toto_pool_pct is not None:
        return (
            f"Ennuste: {h.forecast_pct:.1f} % | "
            f"Pelattu: {h.toto_pool_pct:.1f} % ({h.toto_pool_name}) | "
            f"Kerroin: {odds_txt}"
        )
    if h.win_odds and h.win_odds > 0:
        implied_pct = 100.0 / h.win_odds
        return f"Ennuste: {h.forecast_pct:.1f} % | Kerroin: {odds_txt} (impl. {implied_pct:.1f} %)"
    return f"Ennuste: {h.forecast_pct:.1f} % | Kerroin: {odds_txt}"


def _render_badges_html(h: HorseAnalysis) -> str:
    badges: List[str] = []
    if h.is_upset:
        badges.append('<span class="badge-upset">YLLÄTTÄJÄ</span>')
    if h.is_v_banker:
        badges.append('<span class="badge-v-banker">🔒 VARMA-EHDOKAS</span>')
    if h.is_v_idea:
        badges.append('<span class="badge-v-idea">💎 IDEAMERKKI</span>')
    if h.is_v_overbet:
        badges.append('<span class="badge-v-overbet">⚠️ YLIPELATTU</span>')
    return " ".join(badges)


def _render_factor_rows(h: HorseAnalysis) -> str:
    """Muodosta haitarivalikon sisällä näytettävät analyysirivit."""
    ordered_keys = [
        ("layoff", "Taukoanalyysi"),
        ("shoeing", "Kengitys & varusteet"),
        ("home_driver", "Kuskin ratatilasto & kotirata"),
        ("post_position", "Lähtörataetu & lähtötapa"),
        ("weather_season", "Sää & vuodenaika"),
        ("form", "Perusvire & kilometriaika"),
    ]
    items: List[str] = []
    for key, label in ordered_keys:
        detail = h.factors.get(key)
        if not detail:
            continue
        score_cls = "pos" if detail.score > 0.05 else ("neg" if detail.score < -0.05 else "neu")
        items.append(
            f"""
            <div class="factor-item">
              <div class="factor-head">
                <span class="factor-title">{_esc(label)}</span>
                <span class="factor-score {score_cls}">{detail.score:+.2f}</span>
              </div>
              <p class="factor-desc">{_esc(detail.summary)}</p>
            </div>
            """
        )

    odds_str = f"{h.win_odds:.2f}" if h.win_odds else "–"
    open_str = f"{h.opening_win_odds:.2f}" if h.opening_win_odds else "–"
    drop_str = f" ({-h.odds_drop_pct:+.1f} %)" if h.odds_drop_pct is not None else ""
    if h.toto_pool_name and h.toto_pool_pct is not None:
        active_share = h.toto_pool_pct
        share_desc = f"Pelijakauma ({_esc(h.toto_pool_name)})"
    elif h.win_odds and h.win_odds > 0:
        active_share = 100.0 / h.win_odds
        share_desc = "Implisiittinen tn (100/kerroin)"
    else:
        active_share = h.betting_share_pct
        share_desc = "Voittaja-osuus"
    market_edge = h.forecast_pct - active_share

    upset_box = (
        f'<div class="upset-callout"><strong>YLLÄTTÄJÄ:</strong> {_esc(h.upset_reason)}</div>'
        if h.is_upset
        else '<div class="upset-callout" hidden></div>'
    )
    score_badge_map = {
        2: ("+2 Huippukunto", "cscore-pos2"),
        1: ("+1 Toiveikas", "cscore-pos1"),
        0: ("0 Neutraali", "cscore-neu"),
        -1: ("-1 Varovainen", "cscore-neg1"),
        -2: ("-2 Vaikeuksia", "cscore-neg2"),
    }
    if h.comment_summary:
        c_label, c_cls = score_badge_map.get(h.comment_score or 0, ("0 Neutraali", "cscore-neu"))
        rel_badge = f" · Valmentaja {_esc(h.trainer_name)}: {_esc(h.trainer_reliability_text)}"
        comment_box = (
            f'<div class="comment-callout">'
            f'<div class="comment-head"><strong>Tallikommentti &amp; Kuntoarvio</strong> '
            f'<span class="cscore-pill {c_cls}">{_esc(c_label)}</span></div>'
            f'<p class="comment-text">{_esc(h.comment_summary)}</p>'
            f'<div class="comment-rel">{rel_badge.lstrip(" · ")}</div>'
            f'</div>'
        )
    else:
        rel_txt = h.trainer_reliability_text or "Ei vielä arviohistoriaa"
        comment_box = (
            f'<div class="comment-callout is-empty">'
            f'<div class="comment-head"><strong>Tallikommentti &amp; Kuntoarvio</strong></div>'
            f'<div class="comment-rel">Ei tuoretta vihje- tai tallikommenttia tälle lähdölle · Valmentaja {_esc(h.trainer_name or h.driver_name)}: {_esc(rel_txt)}</div>'
            f'</div>'
        )

    b_trainer = h.trainer_name or h.driver_name
    b_mult = float(getattr(h, "trainer_broadcast_multiplier", 1.18) or 1.18)
    b_cat = getattr(h, "trainer_category", "Neutraali") or "Neutraali"
    broadcast_box = (
        f'<div class="broadcast-bar" data-race="{h.race_number}" data-runner="{h.program_number}" '
        f'data-trainer="{_esc(b_trainer)}" data-trainer-mult="{b_mult:.2f}">'
        f'<div class="broadcast-head">'
        f'<span>🎙️ <strong>Lähetyskommentti:</strong> '
        f'<span class="broadcast-trainer-meta" id="bcast-meta-r{h.race_number}-h{h.program_number}">Valm. {_esc(b_trainer)} · {_esc(b_cat)} {b_mult:.2f}x</span></span>'
        f'<span id="bcast-status-r{h.race_number}-h{h.program_number}" class="bcast-status"></span>'
        f'</div>'
        f'<div class="broadcast-btns" role="group" aria-label="Suoran lähetyksen valmentajahaastattelu">'
        f'<button type="button" class="bcast-btn is-active" data-bcast-score="0" onclick="onBroadcastCommentSelect(this, 0)">0 Ei merkintää</button>'
        f'<button type="button" class="bcast-btn" data-bcast-score="1" onclick="onBroadcastCommentSelect(this, 1)">+1 Positiivinen</button>'
        f'<button type="button" class="bcast-btn" data-bcast-score="2" onclick="onBroadcastCommentSelect(this, 2)">+2 Valmentaja kehui</button>'
        f'<button type="button" class="bcast-btn" data-bcast-score="-1" onclick="onBroadcastCommentSelect(this, -1)">-1 Varovainen</button>'
        f'</div>'
        f'</div>'
    )

    return f"""
      {upset_box}
      {comment_box}
      {broadcast_box}
      <div class="meta-strip">
        <span>Lähtörata: <strong>{h.post_position}</strong> ({h.distance_m} m{f', +{h.handicap_m}m' if h.handicap_m else ''})</span>
        <span class="meta-share">{share_desc}: <strong>{active_share:.1f} %</strong></span>
        <span class="meta-odds">Kerroin: <strong>{odds_str}</strong> (avaus {open_str}{drop_str})</span>
        <span class="meta-edge">Arvoero: <strong>{market_edge:+.1f} %-yks.</strong></span>
      </div>
      <div class="factor-grid">
        {''.join(items)}
      </div>
    """


def _render_horse_row(h: HorseAnalysis, start_method: str) -> str:
    """
    Muodosta yksittäinen hevosrivi.

    Oletusnäkymässä näytetään:
    - Lähtönumero
    - Hevosen nimi
    - Ohjastaja
    - Ennuste-% | Pelattu-% (Toto4/5/65/75/76 tai Voittaja) | Kerroin
    - Mahdolliset YLLÄTTÄJÄ- ja POISSA-korostusmerkit
    """
    row_id = f"r{h.race_number}-h{h.program_number}"
    signals_joined = ", ".join(h.positive_signals)
    open_attr = f"{h.opening_win_odds:.2f}" if h.opening_win_odds else ""
    mkt_pct_val = h.toto_pool_pct if (h.toto_pool_pct is not None and h.toto_pool_pct > 0) else (
        h.betting_share_pct if h.betting_share_pct > 0 else (100.0 / h.win_odds if h.win_odds and h.win_odds > 0 else 50.0)
    )
    v_pct_val = h.toto_pool_pct if h.toto_pool_pct is not None else h.betting_share_pct
    base_attrs = (
        f'data-race="{h.race_number}" '
        f'data-runner="{h.program_number}" '
        f'data-forecast="{h.forecast_pct:.1f}" '
        f'data-market-pct="{mkt_pct_val:.1f}" '
        f'data-toto-pool="{_esc(h.toto_pool_name or "")}" '
        f'data-v-pct="{v_pct_val:.1f}" '
        f'data-v-banker="{"1" if h.is_v_banker else "0"}" '
        f'data-v-idea="{"1" if h.is_v_idea else "0"}" '
        f'data-v-overbet="{"1" if h.is_v_overbet else "0"}" '
        f'data-gallop-rate="{h.gallop_rate:.3f}" '
        f'data-novice-edge="{"1" if h.has_novice_segment_edge else "0"}" '
        f'data-raw-score="{h.raw_score:.4f}" '
        f'data-post="{h.post_position}" '
        f'data-handicap="{h.handicap_m}" '
        f'data-start-method="{_esc(start_method)}" '
        f'data-signals-count="{len(h.positive_signals)}" '
        f'data-signals="{_esc(signals_joined)}" '
        f'data-reliable-plus2="{"1" if (h.comment_score == 2 and h.trainer_is_reliable) else "0"}" '
        f'data-trainer="{_esc(h.trainer_name or h.driver_name)}" '
        f'data-trainer-mult="{getattr(h, "trainer_broadcast_multiplier", 1.18):.2f}" '
        f'data-trainer-cat="{_esc(getattr(h, "trainer_category", "Neutraali"))}" '
        f'data-broadcast-score="0" '
        f'data-win-odds="{f"{h.win_odds:.2f}" if h.win_odds else ""}" '
        f'data-opening-odds="{open_attr}"'
    )

    if h.scratched:
        return f"""
        <div class="horse-card scratched" {base_attrs}>
          <div class="horse-row" aria-disabled="true">
            <span class="col-num">{h.program_number}</span>
            <span class="col-name">{_esc(h.horse_name)}</span>
            <span class="col-driver">{_esc(h.driver_name)}</span>
            <span class="col-badge"><span class="badge-scratched">POISSA</span></span>
            <span class="col-pct">Ennuste: 0.0 % | POISSA</span>
          </div>
        </div>
        """

    badges_html = _render_badges_html(h)
    card_classes = ["horse-card"]
    if h.is_upset:
        card_classes.append("is-upset")
    share_text = _format_share_text(h)
    tip_preview = (
        f'<div class="horse-tip-line">💬 Vihje/Juoksu: {_esc(h.comment_summary)}</div>'
        if h.comment_summary
        else ""
    )

    return f"""
    <div
      class="{' '.join(card_classes)}"
      {base_attrs}
    >
      <button
        type="button"
        class="horse-row"
        aria-expanded="false"
        aria-controls="panel-{row_id}"
        onclick="toggleAccordion(this)"
      >
        <span class="col-num">{h.program_number}</span>
        <span class="col-name">{_esc(h.horse_name)}</span>
        <span class="col-driver">{_esc(h.driver_name)}</span>
        <span class="col-badge">{badges_html}</span>
        <span class="col-pct">{_esc(share_text)}</span>
      </button>
      {tip_preview}
      <div id="panel-{row_id}" class="accordion-panel" hidden>
        {_render_factor_rows(h)}
      </div>
    </div>
    """


def _render_v_system_box(report: DailyReport) -> str:
    """Muodosta Ehdotettu V-pelirunko -laatikko monilähtöpelille."""
    v_sys = report.v_game_system
    if not v_sys or not v_sys.legs:
        return '<section class="v-system-box" id="v-system-panel" hidden></section>'

    highlights: List[str] = []
    if v_sys.best_banker:
        bh = v_sys.best_banker
        bv = bh.toto_pool_pct if bh.toto_pool_pct is not None else bh.betting_share_pct
        b_label = "🔒 Paras varma" if bh.is_v_banker else "🔑 Tukipilari / Ideavarma"
        highlights.append(
            f'<span class="v-hl-chip v-hl-banker">{b_label}: L{bh.race_number} #{bh.program_number} {_esc(bh.horse_name)} ({bh.forecast_pct:.0f}% vs {bv:.0f}%)</span>'
        )
    if v_sys.best_idea:
        ih = v_sys.best_idea
        iv = ih.toto_pool_pct if ih.toto_pool_pct is not None else ih.betting_share_pct
        highlights.append(
            f'<span class="v-hl-chip v-hl-idea">💎 Ideamerkki: L{ih.race_number} #{ih.program_number} {_esc(ih.horse_name)} ({ih.forecast_pct:.0f}% vs {iv:.0f}%)</span>'
        )
    if v_sys.top_overbet:
        oh = v_sys.top_overbet
        ov = oh.toto_pool_pct if oh.toto_pool_pct is not None else oh.betting_share_pct
        highlights.append(
            f'<span class="v-hl-chip v-hl-over">⚠️ Ylipelattu: L{oh.race_number} #{oh.program_number} {_esc(oh.horse_name)} (pel. {ov:.0f}% vs enn. {oh.forecast_pct:.0f}%)</span>'
        )

    legs_html = "\n".join(
        f'<div class="v-leg-card{" is-banker" if leg.is_banker_leg else ""}">'
        f'<div class="v-leg-head"><span>Kohde {leg.leg_number} (L{leg.race_number})</span>'
        f'<span class="v-leg-cnt">{ ("VARMA" if (leg.banker_nums and leg.is_banker_leg) else "TUKIPILARI") if leg.is_banker_leg else f"{len(leg.selections)} merkkiä" }</span></div>'
        f'<div class="v-leg-picks">{", ".join(_esc(lbl) for lbl in leg.runner_labels)}</div>'
        f'</div>'
        for leg in v_sys.legs
    )

    t75_tip_html = ""
    if v_sys.t75_tip:
        tip_cls = "t75-only7" if v_sys.t75_only7_mode else "t75-all"
        t75_tip_html = f'<div id="v-system-t75-tip" class="t75-tip-banner {tip_cls}">{_esc(v_sys.t75_tip)}</div>'
    else:
        t75_tip_html = '<div id="v-system-t75-tip" class="t75-tip-banner" hidden></div>'

    jp_badge_html = ""
    if v_sys.has_jackpot:
        jp_amt = f" {v_sys.jackpot_eur:,.0f} €".replace(",", " ") if v_sys.jackpot_eur > 0 else ""
        jp_badge_html = f' <span class="badge-upset" style="background:#b45309;margin-left:0.35rem;">JACKPOT{jp_amt}</span>'

    p_up = v_sys.pool_name.upper()
    row_price = v_sys.row_price if v_sys.row_price > 0 else (0.05 if p_up in {"TOTO75", "T75", "TOTO76", "T76"} else 0.10)
    cost_eur = v_sys.total_cost_eur if v_sys.total_cost_eur > 0 else round(v_sys.total_rows * row_price, 2)
    cost_txt = f"{cost_eur:.2f}".replace(".", ",")
    if p_up in {"TOTO75", "T75"}:
        sub_txt = "1–2 varmaa/tukipilaria + alipelatut arvo-haastajat (tavoite 15,00–20,00 € / 300–400 riviä)"
    elif p_up in {"TOTO65", "T65"}:
        sub_txt = "1–2 varmaa/tukipilaria + 2–4 merkkiä (max 150 riviä / ~10–15 €)"
    else:
        sub_txt = "1–2 varmaa/tukipilaria + 2–4 merkkiä (max 120 riviä / ~6–12 €)"

    return f"""
    <section class="v-system-box" id="v-system-panel">
      <div class="v-system-head">
        <div>
          <span class="v-pool-title">Ehdotettu V-pelirunko ({_esc(v_sys.pool_name)}){jp_badge_html}</span>
          <span id="v-system-sub" class="v-system-sub">{_esc(sub_txt)}</span>
        </div>
        <span id="v-system-rows" class="v-rows-pill">Kokonaisrivimäärä: {v_sys.total_rows} riviä ({cost_txt} €)</span>
      </div>
      {t75_tip_html}
      <div id="v-system-highlights" class="v-hl-strip">{"".join(highlights)}</div>
      <div id="v-system-legs" class="v-legs-grid">{legs_html}</div>
    </section>
    """


def _render_live_tracker_box(report: DailyReport) -> str:
    """Muodosta sivun alareunaan sijoitettava Live-seuranta & Toteutunut tuotto -laatikko."""
    lt = report.live_tracking or {}
    all_k = lt.get("all_kaksari") or lt.get("kaksari") or {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "roi_pct": 0.0}
    strong_k = lt.get("strong_kaksari") or {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "roi_pct": 0.0}
    kak = lt.get("kaksari") or {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "roi_pct": 0.0}
    sur = lt.get("surprise_kaksari") or {"bets": 0, "wins": 0, "hit_rate_pct": 0.0, "roi_pct": 0.0}
    vg = lt.get("v_game") or {
        "banker_bets": 0,
        "banker_wins": 0,
        "banker_win_pct": 0.0,
        "idea_bets": 0,
        "idea_wins": 0,
        "idea_win_pct": 0.0,
        "idea_avg_bet_pct": 0.0,
    }
    settled_races = int(lt.get("settled_races") or 0)
    settled_cards = int(lt.get("settled_cards") or 0)

    def _roi_cls(val: float, bets: int) -> str:
        if bets <= 0:
            return "neu"
        return "pos" if val >= 0 else "neg"

    all_roi_str = f"{all_k['roi_pct']:+.1f} %" if all_k["bets"] > 0 else "–"
    strong_roi_str = f"{strong_k['roi_pct']:+.1f} %" if strong_k["bets"] > 0 else "–"
    kak_roi_str = f"{kak['roi_pct']:+.1f} %" if kak["bets"] > 0 else "–"
    sur_roi_str = f"{sur['roi_pct']:+.1f} %" if sur["bets"] > 0 else "–"
    banker_str = (
        f"{vg['banker_wins']}/{vg['banker_bets']} ({vg['banker_win_pct']:.1f} %)"
        if vg["banker_bets"] > 0
        else "0/0 (–)"
    )
    idea_str = (
        f"{vg['idea_wins']}/{vg['idea_bets']} ({vg['idea_win_pct']:.1f} % vs. pel. {vg['idea_avg_bet_pct']:.1f} %)"
        if vg["idea_bets"] > 0
        else "0/0 (–)"
    )
    sub_note = (
        f"Kertynyt live-seuranta: {settled_cards} ravipäivää, {settled_races} toteutunutta lähtöä."
        if settled_races > 0
        else "Odotetaan ensimmäisten live-lähtöjen tulosten valmistumista (predictions_history.json)."
    )

    return f"""
    <section class="live-tracker-box" id="live-tracker-panel">
      <div class="live-tracker-head">
        <div>
          <h2>📊 Live-seuranta &amp; Toteutunut tuotto</h2>
          <span class="live-tracker-sub" id="live-tracker-sub">{_esc(sub_note)}</span>
        </div>
        <div class="export-bar">
          <button type="button" id="export-bets-btn" class="export-bets-btn" onclick="exportPlayedBetsJson()">Vie valinnat (JSON)</button>
          <span id="export-bets-status" class="export-status"></span>
        </div>
      </div>
      <div class="tracker-grid">
        <div class="tracker-card tracker-user-card" id="tracker-user-bets">
          <div class="tracker-title">OMAT PELATUT KAKSARIT (Rastitetut)</div>
          <div class="tracker-metric" id="user-bets-summary">Rastitetut viralliset parit: <strong>0</strong> (ratkaistu 0) · Osumat: <strong>0</strong> (0.0 %)</div>
          <div class="tracker-metric" id="user-bets-stake">Panos yht: <strong>0,00 €</strong> · Palautus: <strong>0,00 €</strong></div>
          <div class="tracker-roi neu" id="user-bets-roi">Toteutunut ROI: <strong>–</strong> · Nettotulos: <strong>0,00 €</strong></div>
        </div>
        <div class="tracker-card" id="tracker-system-bets">
          <div class="tracker-title">KAIKKI SUOSITUKSET (Järjestelmä)</div>
          <div class="tracker-metric" id="sys-all-summary">Viralliset parit: <strong>{all_k['bets']}</strong> · Osumat: <strong>{all_k['wins']}</strong> ({all_k['hit_rate_pct']:.1f} %) · ROI: <strong class="{_roi_cls(all_k['roi_pct'], all_k['bets'])}">{all_roi_str}</strong></div>
          <div class="tracker-metric" id="sys-strong-summary">⭐ Vahva pelikohde: <strong>{strong_k['wins']}/{strong_k['bets']}</strong> ({strong_k['hit_rate_pct']:.1f} %) · ROI: <strong class="{_roi_cls(strong_k['roi_pct'], strong_k['bets'])}">{strong_roi_str}</strong></div>
          <div class="tracker-metric">Virallinen Ankkuri: {kak['wins']}/{kak['bets']} ({kak_roi_str}) · 🎲 Hupipeli Y1 (ei tilastoissa): {sur['wins']}/{sur['bets']} ({sur_roi_str})</div>
        </div>
        <div class="tracker-card">
          <div class="tracker-title">V-pelit (Toto4 / 5 / 65 / 75 / 76)</div>
          <div class="tracker-metric">Varmojen osuma-%: <strong>{banker_str}</strong></div>
          <div class="tracker-metric">Ideamerkit: <strong>{idea_str}</strong></div>
        </div>
      </div>
    </section>
    """


def _render_kaksari_item_html(
    date_str: str,
    track_name: str,
    race_num: int,
    tier_key: str,
    r1: int,
    r2: int,
    n1: str,
    n2: str,
    market_odds: float,
    odds_limit: float,
    prob_pct: float,
    edge_pct: float,
) -> str:
    pair_str = f"{r1}-{r2}"
    bet_key = f"{date_str}_{track_name}_L{race_num}_{pair_str}"
    is_official = tier_key in {"strong", "neutral"}
    def_stake = 10 if tier_key == "strong" else 2
    return (
        f'<li class="kaksari-item">'
        f'<div class="kaksari-item-main">'
        f'<strong>Pari {r1}–{r2}</strong> | '
        f'Kerroin: <strong>{market_odds:.2f}</strong> '
        f'(Raja: {odds_limit:.2f}, Tod.näk: {prob_pct:.1f} %, '
        f'<span class="kaksari-edge">Etu: +{edge_pct:.0f} %</span>)'
        f' <span class="kaksari-names">({ _esc(n1) } – { _esc(n2) })</span>'
        f'</div>'
        f'<div class="kaksari-bet-controls">'
        f'<label class="bet-check-lbl">'
        f'<input type="checkbox" class="bet-played-cb" '
        f'data-bet-key="{_esc(bet_key)}" data-race="{race_num}" data-pair="{pair_str}" '
        f'data-odds="{market_odds:.2f}" data-tier="{_esc(tier_key)}" data-official="{"1" if is_official else "0"}" '
        f'data-default-stake="{def_stake}" '
        f'onchange="onBetCheckboxToggle(this)" /> '
        f'<span>Pelattu</span></label>'
        f'<label class="bet-stake-lbl">Panos €: '
        f'<input type="number" class="bet-stake-input" min="0.5" step="0.5" value="" '
        f'placeholder="{def_stake} €" title="Valinnainen panos euroina (oletus {def_stake} €)" '
        f'data-bet-key="{_esc(bet_key)}" data-tier="{_esc(tier_key)}" data-default-stake="{def_stake}" '
        f'onchange="onBetStakeChange(this)" />'
        f'</label>'
        f'</div>'
        f'</li>'
    )


def _render_kaksari_box(ra: RaceAnalysis, date_str: str = "", track_name: str = "") -> str:
    """Muodosta lähdön Kaksari-ylikertoimet-laatikko suositustasolla ja pelivalintaruuduilla."""
    picks = ra.kaksari_value_picks
    tier_label = ra.kaksari_tier_label or (
        "💣 Yllätys-Kaksari (pieni panos)" if ra.is_novice_race else "⚖️ Harkiten / Neutraali"
    )
    tier_key = ra.kaksari_tier_key or ("bomb" if ra.is_novice_race else "neutral")

    if picks:
        items_html = "\n".join(
            _render_kaksari_item_html(
                date_str=date_str,
                track_name=track_name or ra.race.track_name,
                race_num=ra.race.race_number,
                tier_key=tier_key,
                r1=p.runner1,
                r2=p.runner2,
                n1=p.name1,
                n2=p.name2,
                market_odds=p.market_odds or 0.0,
                odds_limit=p.odds_limit,
                prob_pct=p.prob_pct,
                edge_pct=p.edge_pct or 0.0,
            )
            for p in picks
        )
        body = f'<ul class="kaksari-list">{items_html}</ul>'
    else:
        empty_msg = (
            "Ei selviä Yllätys-Kaksari-hakuja tällä hetkellä"
            if ra.is_novice_race
            else "Ei selviä Kaksari-ylikertoimia tällä hetkellä"
        )
        body = f'<p class="kaksari-empty">{empty_msg}</p>'

    is_sh_exp = (ra.segment_breed == "Suomenhevoset" and ra.segment_tier == "Kokeneet / Avoin")
    if ra.is_novice_race:
        box_cls = "kaksari-box novice-bomb"
        title_html = '💣 Yllätys-Kaksari (pieni panos, iso kerroin) <span class="kaksari-names">(Alipelattu &lt; 12 %, ravivarma, Tod.näk ≥ 2.0 %, EV ≥ 1.60, max 2)</span>'
    elif is_sh_exp:
        box_cls = "kaksari-box"
        title_html = 'Kaksari-ylikertoimet <span class="kaksari-names">(Ankkuri ≥ 35 % [SH ≥ 35 % / LV ≥ 29 %], Tod.näk ≥ 10 %, EV ≥ 1.10, max 2)</span>'
    else:
        box_cls = "kaksari-box"
        title_html = 'Kaksari-ylikertoimet <span class="kaksari-names">(Ankkuri ≥ 29 % / SH ≥ 35 %, Tod.näk ≥ 10 %, EV ≥ 1.10, max 2)</span>'

    is_official = tier_key in {"strong", "neutral"}
    tier_badge = f'<span class="kak-tier-pill kak-tier-{_esc(tier_key)}">{_esc(tier_label)}</span>'
    cat_pill = (
        '<span class="kak-cat-pill official">Virallinen pelikohde</span>'
        if is_official
        else '<span class="kak-cat-pill fun">🎲 Hupipeli / Kokeilukohde (ei tilastoissa)</span>'
    )
    warn_banner = (
        f'<div class="novice-warning">⚠ {_esc(ra.uncertainty_warning)} (painotettu ohjastajaa, laukattomuutta ja tallikommentteja)</div>'
        if ra.is_novice_race and ra.uncertainty_warning
        else ""
    )
    return f"""
      <div class="{box_cls}" id="kaksari-panel-{ra.race.race_number}">
        <div class="kaksari-title">{title_html} {tier_badge} {cat_pill} <span class="kaksari-ts" id="kaksari-ts-{ra.race.race_number}"></span></div>
        {warn_banner}
        <div class="kaksari-content">{body}</div>
      </div>
    """


FINISHED_RACE_STATUSES = {"OFFICIAL", "FINISHED", "CLOSED", "RESULTS", "CANCELLED"}


def _render_race_section(ra: RaceAnalysis, date_str: str = "", track_name: str = "") -> str:
    race = ra.race
    method_fi = "Autolähtö" if race.start_method == "auto" else "Volttilähtö"
    toto_tag = f'<span class="race-toto-pill">{_esc(race.toto_pool_name)}</span>' if race.toto_pool_name else ""
    is_finished = str(race.race_status or "OPEN").upper() in FINISHED_RACE_STATUSES
    finished_cls = " race-finished" if is_finished else ""
    status_pill = (
        '<span class="race-status-pill finished">Ajettu</span>'
        if is_finished
        else '<span class="race-status-pill open" hidden></span>'
    )
    refresh_btn = (
        ""
        if is_finished
        else (
            f'<button type="button" class="race-refresh-btn" '
            f'title="Päivitä vain lähtö {race.race_number}" '
            f'aria-label="Päivitä lähtö {race.race_number}" '
            f'onclick="refreshSingleRace({race.race_number}, this)">↻</button>'
        )
    )
    collapse_btn = (
        f'<button type="button" class="race-toggle-btn" id="race-toggle-{race.race_number}" '
        f'title="Piilota tai näytä lähtö {race.race_number}" '
        f'aria-expanded="true" '
        f'onclick="toggleRaceCollapsed({race.race_number})">Piilota</button>'
    )
    start_ms_attr = str(race.start_timestamp_ms) if race.start_timestamp_ms else ""
    ordered_runners = sorted(ra.analyses, key=lambda x: x.program_number)
    rows_html = "\n".join(_render_horse_row(h, race.start_method) for h in ordered_runners)
    kaksari_html = _render_kaksari_box(ra, date_str=date_str, track_name=track_name)

    novice_pill = (
        f'<span class="badge-novice-warn">⚠ {_esc(ra.uncertainty_warning)}</span>'
        if ra.is_novice_race and ra.uncertainty_warning
        else ""
    )
    seg_pill = (
        f'<span class="segment-pill">{_esc(ra.segment_breed)} · {_esc(ra.segment_tier)}</span>'
        if ra.segment_breed and ra.segment_tier
        else ""
    )
    return f"""
    <section class="race-section{finished_cls}" id="race-{race.race_number}" data-race="{race.race_number}" data-status="{_esc(race.race_status)}" data-start-ms="{start_ms_attr}">
      <header class="race-header">
        <div>
          <span class="race-tag">Lähtö {race.race_number}</span> {toto_tag} {status_pill} {seg_pill} {novice_pill}
          <h2>{_esc(race.name)}</h2>
        </div>
        <div class="race-meta">
          <span class="race-start-time" data-initial-time="{_esc(race.start_time)}">klo {_esc(race.start_time)}</span>
          <span class="race-odds-ts" id="race-ts-{race.race_number}"></span>
          <span>{race.distance_m} m</span>
          <span>{method_fi}</span>
          {refresh_btn}
          {collapse_btn}
        </div>
      </header>
      <div class="list-header" aria-hidden="true">
        <span class="col-num">#</span>
        <span class="col-name">Hevonen</span>
        <span class="col-driver">Ohjastaja</span>
        <span class="col-badge"></span>
        <span class="col-pct">Ennuste | Pelattu | Kerroin</span>
      </div>
      <div class="horse-list">
        {rows_html}
      </div>
      {kaksari_html}
    </section>
    """


def _build_live_config(report: DailyReport) -> Dict[str, Any]:
    """Muodosta JavaScriptille upotettava Veikkaus-poolien ja rataprofiilin konfiguraatio."""
    from tracks import resolve_track

    track_profile = resolve_track(report.race_card.track_name)
    toto_pools: Dict[str, Dict[str, Any]] = {}
    win_pools: Dict[str, int] = {}
    kaksari_pools: Dict[str, int] = {}
    race_ids: Dict[str, int] = {}
    races_meta: Dict[str, Dict[str, Any]] = {}

    for ra in report.race_analyses:
        r = ra.race
        rkey = str(r.race_number)
        if r.race_id:
            race_ids[rkey] = r.race_id
        if r.win_pool_id:
            win_pools[rkey] = r.win_pool_id
        if r.kaksari_pool_id:
            kaksari_pools[rkey] = r.kaksari_pool_id
        breed_code, tier_code = classify_race_segment(r.name)
        races_meta[rkey] = {
            "race_number": r.race_number,
            "race_id": r.race_id,
            "win_pool_id": r.win_pool_id,
            "kaksari_pool_id": r.kaksari_pool_id,
            "toto_pool_id": r.toto_pool_id,
            "toto_pool_name": r.toto_pool_name,
            "has_jackpot": bool(r.has_jackpot or (r.toto_jackpot_eur or 0.0) > 0),
            "jackpot_eur": round(float(r.toto_jackpot_eur or 0.0), 2),
            "status": r.race_status,
            "start_ms": r.start_timestamp_ms,
            "is_novice": ra.is_novice_race,
            "anchor_min_pct": get_kaksari_anchor_min_pct(breed_code, tier_code),
            "kaksari_tier_key": ra.kaksari_tier_key,
            "kaksari_tier_label": ra.kaksari_tier_label,
        }
        if r.toto_pool_id and r.toto_pool_name:
            pid = str(r.toto_pool_id)
            if pid not in toto_pools:
                toto_pools[pid] = {
                    "pool_id": r.toto_pool_id,
                    "pool_name": r.toto_pool_name,
                    "has_jackpot": bool(r.has_jackpot or (r.toto_jackpot_eur or 0.0) > 0),
                    "jackpot_eur": round(float(r.toto_jackpot_eur or 0.0), 2),
                    "races": [],
                }
            toto_pools[pid]["races"].append(r.race_number)
            if r.has_jackpot or (r.toto_jackpot_eur or 0.0) > 0:
                toto_pools[pid]["has_jackpot"] = True
                toto_pools[pid]["jackpot_eur"] = max(
                    float(toto_pools[pid].get("jackpot_eur") or 0.0),
                    round(float(r.toto_jackpot_eur or 0.0), 2),
                )

    initial_kaksari_odds = {
        str(ra.race.race_number): dict(ra.race.kaksari_odds or {})
        for ra in report.race_analyses
        if ra.race.kaksari_odds
    }
    trainer_stats_map: Dict[str, Dict[str, Any]] = {}
    for ra in report.race_analyses:
        for h in ra.analyses:
            t_nm = (h.trainer_name or h.driver_name or "").strip()
            if t_nm and t_nm not in trainer_stats_map:
                trainer_stats_map[t_nm] = {
                    "mult": round(float(getattr(h, "trainer_broadcast_multiplier", 1.18) or 1.18), 2),
                    "category": getattr(h, "trainer_category", "Neutraali") or "Neutraali",
                    "text": h.trainer_reliability_text or "Ei vielä arviohistoriaa",
                }

    return {
        "card_id": report.race_card.card_id,
        "date_str": report.race_card.date_str,
        "track_name": report.race_card.track_name,
        "race_ids": race_ids,
        "races_meta": races_meta,
        "toto_pools": list(toto_pools.values()),
        "win_pools": win_pools,
        "kaksari_pools": kaksari_pools,
        "initial_kaksari_odds": initial_kaksari_odds,
        "trainer_stats": trainer_stats_map,
        "trainer_stats_raw_url": "https://raw.githubusercontent.com/jmyllyka/ravi/main/trainer_stats.json",
        "trainer_stats_path": "trainer_stats.json",
        "auto_post_weights": {str(k): v for k, v in track_profile.auto_post_weights.items()},
        "volt_post_weights": {str(k): v for k, v in track_profile.volt_post_weights.items()},
        "upset_min_forecast": 15.0,
        "upset_max_betting": 6.0,
        "upset_min_signals": 2,
        "odds_drop_threshold_pct": 25.0,
        "kaksari_anchor_min_pct": 29.0,
        "kaksari_sh_exp_anchor_min_pct": 35.0,
        "kaksari_min_prob_pct": 10.0,
        "kaksari_max_odds_limit": 10.0,
        "kaksari_min_ev": 1.10,
        "kaksari_max_picks": 2,
        "kaksari_bomb_min_prob_pct": 2.0,
        "kaksari_bomb_max_odds_limit": 200.0,
        "kaksari_bomb_min_ev": 1.60,
        "kaksari_bomb_max_picks": 2,
        "kaksari_bomb_max_bet_pct": 12.0,
        "github_repo": "jmyllyka/ravi",
        "github_branch": "main",
        "toto_odds_raw_url": "https://raw.githubusercontent.com/jmyllyka/ravi/main/toto_odds.json",
        "selected_bets_raw_url": "https://raw.githubusercontent.com/jmyllyka/ravi/main/selected_bets.json",
        "selected_bets_path": "selected_bets.json",
        "live_tracking": report.live_tracking or {},
    }


def generate_web_report(report: DailyReport, output_path: str | Path) -> Path:
    """Luo täydellinen itsenäinen HTML-raportti annettuun tiedostopolkuun."""
    card = report.race_card
    w = card.weather
    cond_label, cond_cls = TRACK_COND_BADGES.get(w.track_condition, (w.track_condition, "cond-good"))

    race_nav = "\n".join(
        f'<a class="nav-pill" href="#race-{ra.race.race_number}">L{ra.race.race_number}</a>'
        for ra in report.race_analyses
    )
    races_html = "\n".join(_render_race_section(ra, card.date_str, card.track_name) for ra in report.race_analyses)
    v_system_html = _render_v_system_box(report)
    live_tracker_html = _render_live_tracker_box(report)
    upset_count = len(report.upsets)
    live_config_json = json.dumps(_build_live_config(report), ensure_ascii=False)

    html_doc = f"""<!DOCTYPE html>
<html lang="fi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Raviavustaja – {_esc(card.track_name)} {_esc(card.date_str)}</title>
  <style>
    :root {{
      --bg: #f4f6f9;
      --surface: #ffffff;
      --surface-alt: #f9fafb;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --accent: #0f766e;
      --accent-soft: #ccfbf1;
      --upset-bg: #fff7ed;
      --upset-border: #fb923c;
      --drop-bg: #eff6ff;
      --drop-border: #3b82f6;
      --pos: #15803d;
      --neg: #b91c1c;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }}
    .top-bar {{
      background: linear-gradient(135deg, #0f172a, #1e293b);
      color: #f8fafc;
      padding: 1rem 1.25rem 1.1rem;
      position: sticky;
      top: 0;
      z-index: 20;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.18);
    }}
    .top-inner {{
      max-width: 1040px;
      margin: 0 auto;
    }}
    .top-row {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem 1rem;
    }}
    .brand {{
      font-size: 1.25rem;
      font-weight: 700;
      letter-spacing: -0.01em;
    }}
    .date-source {{
      font-size: 0.85rem;
      color: #cbd5e1;
    }}
    .weather-bar {{
      margin-top: 0.6rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem 0.9rem;
      font-size: 0.88rem;
      color: #e2e8f0;
    }}
    .cond-pill {{
      display: inline-block;
      padding: 0.2rem 0.6rem;
      border-radius: 999px;
      font-weight: 600;
      font-size: 0.8rem;
    }}
    .cond-good {{ background: #dcfce7; color: #166534; }}
    .cond-damp {{ background: #dbeafe; color: #1e40af; }}
    .cond-heavy {{ background: #fee2e2; color: #991b1b; }}
    .cond-winter {{ background: #e0f2fe; color: #075985; }}

    .controls-bar {{
      margin-top: 0.65rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem 0.75rem;
    }}
    .refresh-btn {{
      background: #0d9488;
      color: #ffffff;
      border: none;
      border-radius: 8px;
      padding: 0.42rem 0.85rem;
      font-size: 0.84rem;
      font-weight: 600;
      cursor: pointer;
      flex-shrink: 0;
      white-space: nowrap;
      max-width: 100%;
      transition: background 0.15s ease;
    }}
    .refresh-btn:hover {{ background: #0f766e; }}
    .refresh-btn:disabled {{ opacity: 0.65; cursor: wait; }}
    .toggle-finished-btn {{
      background: rgba(255, 255, 255, 0.18);
      color: #f8fafc;
      border: 1px solid rgba(255, 255, 255, 0.34);
      border-radius: 8px;
      padding: 0.42rem 0.85rem;
      font-size: 0.84rem;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      white-space: nowrap;
      max-width: 100%;
      transition: background 0.15s ease, border-color 0.15s ease;
    }}
    .toggle-finished-btn:hover {{ background: rgba(255, 255, 255, 0.24); }}
    .toggle-finished-btn.is-active {{
      background: #475569;
      border-color: #cbd5e1;
      color: #ffffff;
    }}
    .bets-save-status {{
      font-size: 0.78rem;
      font-weight: 600;
      color: #cbd5e1;
    }}
    .bets-save-status.ok {{ color: #86efac; }}
    .bets-save-status.warn {{ color: #fde68a; }}
    .bets-save-status.err {{ color: #fca5a5; }}
    .github-token-panel {{
      margin-top: 0.55rem;
      padding: 0.55rem 0.75rem;
      background: rgba(15, 23, 42, 0.75);
      border: 1px solid rgba(255, 255, 255, 0.22);
      border-radius: 8px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.45rem 0.65rem;
      font-size: 0.8rem;
    }}
    .github-token-panel[hidden] {{ display: none; }}
    .token-panel-lbl {{ font-weight: 600; color: #e2e8f0; }}
    .token-input {{
      width: 14rem;
      max-width: 100%;
      padding: 0.3rem 0.5rem;
      border: 1px solid rgba(255, 255, 255, 0.3);
      border-radius: 6px;
      background: #0f172a;
      color: #f8fafc;
      font-size: 0.8rem;
    }}
    .token-save-btn, .token-clear-btn {{
      padding: 0.32rem 0.65rem;
      border-radius: 6px;
      border: none;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .token-save-btn {{ background: #0d9488; color: #fff; }}
    .token-clear-btn {{ background: #475569; color: #f8fafc; }}
    .token-hint {{ font-size: 0.74rem; color: #94a3b8; }}
    .refresh-status {{
      font-size: 0.8rem;
      color: #cbd5e1;
    }}
    .refresh-status.ok {{ color: #86efac; }}
    .refresh-status.warn {{ color: #fde68a; }}
    .refresh-status.err {{ color: #fca5a5; font-weight: 600; }}

    .nav-strip {{
      margin-top: 0.65rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.4rem;
    }}
    .nav-pill {{
      text-decoration: none;
      color: #e2e8f0;
      background: rgba(255, 255, 255, 0.12);
      padding: 0.25rem 0.6rem;
      border-radius: 6px;
      font-size: 0.8rem;
      font-weight: 600;
    }}
    .nav-pill:hover {{ background: rgba(255, 255, 255, 0.24); }}
    .upset-summary-pill {{
      margin-left: auto;
      font-size: 0.8rem;
      background: #ea580c;
      color: #fff;
      padding: 0.22rem 0.65rem;
      border-radius: 999px;
      font-weight: 700;
    }}

    main {{
      max-width: 1040px;
      margin: 1rem auto 2.5rem;
      padding: 0 0.75rem;
    }}
    .race-section {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      margin-bottom: 1.25rem;
      overflow: hidden;
      box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04);
    }}
    .race-header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      padding: 0.85rem 1rem;
      background: var(--surface-alt);
      border-bottom: 1px solid var(--border);
    }}
    .race-tag {{
      font-size: 0.75rem;
      font-weight: 700;
      text-transform: uppercase;
      color: var(--accent);
      letter-spacing: 0.04em;
    }}
    .race-toto-pill {{
      display: inline-block;
      margin-left: 0.4rem;
      background: #e0f2fe;
      color: #0369a1;
      font-size: 0.7rem;
      font-weight: 700;
      padding: 0.12rem 0.45rem;
      border-radius: 999px;
    }}
    .race-header h2 {{
      margin: 0.15rem 0 0;
      font-size: 1.02rem;
    }}
    .race-meta {{
      display: flex;
      flex-wrap: wrap;
      justify-content: flex-end;
      align-items: center;
      gap: 0.45rem 0.6rem;
      font-size: 0.82rem;
      color: var(--muted);
      font-weight: 500;
      max-width: 100%;
    }}
    .race-status-pill.finished {{
      display: inline-block;
      margin-left: 0.35rem;
      background: #e5e7eb;
      color: #4b5563;
      font-size: 0.7rem;
      font-weight: 700;
      padding: 0.12rem 0.5rem;
      border-radius: 999px;
      text-transform: uppercase;
    }}
    .race-section.race-finished {{
      opacity: 0.74;
    }}
    .race-refresh-btn {{
      border: 1px solid var(--border);
      background: #ffffff;
      color: var(--accent);
      border-radius: 6px;
      padding: 0.18rem 0.5rem;
      font-size: 0.9rem;
      font-weight: 700;
      cursor: pointer;
      line-height: 1.1;
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      transition: background 0.12s ease, transform 0.2s ease;
    }}
    .race-refresh-btn:hover {{ background: var(--accent-soft); }}
    .race-refresh-btn:disabled {{ opacity: 0.5; cursor: wait; }}
    .race-toggle-btn {{
      border: 1px solid var(--border);
      background: #ffffff;
      color: #475569;
      border-radius: 6px;
      padding: 0.22rem 0.58rem;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      line-height: 1.15;
      flex-shrink: 0;
      white-space: nowrap;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      transition: background 0.12s ease, color 0.12s ease;
    }}
    .race-toggle-btn:hover {{ background: #f1f5f9; color: #0f172a; }}
    .race-section.is-collapsed .list-header,
    .race-section.is-collapsed .horse-list,
    .race-section.is-collapsed .kaksari-box {{
      display: none;
    }}
    .race-section.is-collapsed .race-header {{
      border-bottom: none;
      padding: 0.62rem 1rem;
    }}
    .nav-pill.is-dimmed {{ opacity: 0.52; }}
    .race-odds-ts, .kaksari-ts {{
      font-size: 0.74rem;
      font-weight: 600;
      padding: 0.1rem 0.45rem;
      border-radius: 999px;
      background: #e2e8f0;
      color: #475569;
      display: none;
    }}
    .race-odds-ts.is-fresh, .kaksari-ts.is-fresh {{
      display: inline-block;
      background: #dcfce7;
      color: #166534;
    }}
    .race-odds-ts.is-warn, .kaksari-ts.is-warn {{
      display: inline-block;
      background: #fef3c7;
      color: #92400e;
    }}
    .race-odds-ts.is-err, .kaksari-ts.is-err {{
      display: inline-block;
      background: #fee2e2;
      color: #991b1b;
    }}
    .list-header {{
      display: grid;
      grid-template-columns: 2.2rem 1.15fr 0.95fr auto minmax(19rem, auto);
      gap: 0.5rem;
      padding: 0.45rem 1rem;
      font-size: 0.72rem;
      font-weight: 600;
      text-transform: uppercase;
      color: var(--muted);
      border-bottom: 1px solid var(--border);
      background: #fcfcfd;
    }}
    .horse-card {{
      border-bottom: 1px solid var(--border);
    }}
    .horse-card:last-child {{ border-bottom: none; }}
    .horse-card.is-dropping {{
      background: var(--drop-bg);
      border-left: 4px solid var(--drop-border);
    }}
    .horse-card.is-upset {{
      background: var(--upset-bg);
      border-left: 4px solid var(--upset-border);
    }}
    .horse-tip-line {{
      padding: 0 1rem 0.55rem 3.7rem;
      margin-top: -0.25rem;
      font-size: 0.78rem;
      color: #0f766e;
      line-height: 1.35;
    }}
    .horse-card.scratched {{
      opacity: 0.55;
      background: #f3f4f6;
    }}
    .horse-card.scratched .col-name,
    .horse-card.scratched .col-driver {{
      text-decoration: line-through;
      color: var(--muted);
    }}
    .horse-card.scratched .col-pct {{
      color: var(--muted);
    }}
    .horse-row {{
      width: 100%;
      border: none;
      background: transparent;
      color: inherit;
      font: inherit;
      text-align: left;
      cursor: pointer;
      display: grid;
      grid-template-columns: 2.2rem 1.15fr 0.95fr auto minmax(19rem, auto);
      align-items: center;
      gap: 0.5rem;
      padding: 0.75rem 1rem;
      transition: background 0.12s ease;
    }}
    .horse-row:hover {{ background: rgba(15, 118, 110, 0.05); }}
    .horse-row[aria-expanded="true"] {{ background: rgba(15, 118, 110, 0.08); }}
    .col-num {{
      font-weight: 700;
      color: var(--muted);
    }}
    .col-name {{
      font-weight: 600;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .col-driver {{
      font-size: 0.9rem;
      color: #374151;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .col-badge {{
      display: flex;
      flex-wrap: wrap;
      justify-content: flex-end;
      gap: 0.25rem;
    }}
    .col-pct {{
      text-align: right;
      font-size: 0.85rem;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      color: var(--accent);
      white-space: nowrap;
    }}
    .badge-upset {{
      display: inline-block;
      background: #ea580c;
      color: #fff;
      font-size: 0.68rem;
      font-weight: 800;
      padding: 0.18rem 0.48rem;
      border-radius: 999px;
      letter-spacing: 0.03em;
    }}
    .badge-scratched {{
      display: inline-block;
      background: #9ca3af;
      color: #fff;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.15rem 0.45rem;
      border-radius: 4px;
    }}

    .accordion-panel {{
      padding: 0.75rem 1rem 1rem;
      background: #ffffff;
      border-top: 1px dashed var(--border);
    }}
    .upset-callout {{
      background: #ffedd5;
      border: 1px solid #fdba74;
      color: #9a3412;
      padding: 0.55rem 0.75rem;
      border-radius: 8px;
      font-size: 0.86rem;
      margin-bottom: 0.6rem;
    }}
    .drop-callout {{
      background: #dbeafe;
      border: 1px solid #93c5fd;
      color: #1e40af;
      padding: 0.55rem 0.75rem;
      border-radius: 8px;
      font-size: 0.86rem;
      margin-bottom: 0.6rem;
    }}
    .comment-callout {{
      background: #f0fdfa;
      border: 1px solid #99f6e4;
      color: #115e59;
      padding: 0.55rem 0.75rem;
      border-radius: 8px;
      font-size: 0.84rem;
      margin-bottom: 0.6rem;
    }}
    .comment-callout.is-empty {{
      background: #f8fafc;
      border-color: #e2e8f0;
      color: #475569;
    }}
    .comment-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      margin-bottom: 0.2rem;
    }}
    .comment-text {{ margin: 0.15rem 0 0.25rem; color: #0f172a; }}
    .comment-rel {{ font-size: 0.78rem; color: #475569; }}
    .cscore-pill {{
      font-size: 0.72rem;
      font-weight: 700;
      padding: 0.12rem 0.5rem;
      border-radius: 999px;
    }}
    .cscore-pos2 {{ background: #dcfce7; color: #166534; }}
    .cscore-pos1 {{ background: #d1fae5; color: #065f46; }}
    .cscore-neu {{ background: #e5e7eb; color: #374151; }}
    .cscore-neg1 {{ background: #fef3c7; color: #92400e; }}
    .cscore-neg2 {{ background: #fee2e2; color: #991b1b; }}
    .broadcast-bar {{
      background: #eff6ff;
      border: 1px solid #bfdbfe;
      border-radius: 8px;
      padding: 0.55rem 0.75rem;
      margin-bottom: 0.6rem;
      font-size: 0.82rem;
      color: #1e3a8a;
    }}
    .broadcast-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.35rem 0.7rem;
      margin-bottom: 0.4rem;
    }}
    .broadcast-trainer-meta {{
      font-size: 0.77rem;
      color: #3b82f6;
      font-weight: 600;
    }}
    .broadcast-btns {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.35rem;
    }}
    .bcast-btn {{
      appearance: none;
      border: 1px solid #cbd5e1;
      background: #ffffff;
      color: #334155;
      border-radius: 6px;
      padding: 0.25rem 0.55rem;
      font-size: 0.76rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .bcast-btn:hover {{
      border-color: #60a5fa;
      background: #f8fafc;
    }}
    .bcast-btn.is-active[data-bcast-score="0"] {{
      background: #334155;
      color: #ffffff;
      border-color: #334155;
    }}
    .bcast-btn.is-active[data-bcast-score="1"] {{
      background: #0d9488;
      color: #ffffff;
      border-color: #0d9488;
    }}
    .bcast-btn.is-active[data-bcast-score="2"] {{
      background: #15803d;
      color: #ffffff;
      border-color: #15803d;
    }}
    .bcast-btn.is-active[data-bcast-score="-1"] {{
      background: #b45309;
      color: #ffffff;
      border-color: #b45309;
    }}
    .bcast-status {{
      font-size: 0.74rem;
      color: #475569;
    }}
    .badge-bcast {{
      display: inline-block;
      background: #1d4ed8;
      color: #ffffff;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.12rem 0.42rem;
      border-radius: 999px;
      margin-left: 0.2rem;
    }}
    .meta-strip {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem 1.1rem;
      font-size: 0.82rem;
      color: #374151;
      padding-bottom: 0.6rem;
      margin-bottom: 0.6rem;
      border-bottom: 1px solid var(--border);
    }}
    .factor-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
      gap: 0.6rem;
    }}
    .factor-item {{
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.55rem 0.7rem;
    }}
    .factor-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 0.2rem;
    }}
    .factor-title {{
      font-size: 0.8rem;
      font-weight: 700;
      color: #1f2937;
    }}
    .factor-score {{
      font-size: 0.78rem;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
    }}
    .factor-score.pos {{ color: var(--pos); }}
    .factor-score.neg {{ color: var(--neg); }}
    .factor-score.neu {{ color: var(--muted); }}
    .factor-desc {{
      margin: 0;
      font-size: 0.8rem;
      color: #4b5563;
    }}

    .kaksari-box {{
      background: #f8fafc;
      border-top: 1px solid var(--border);
      padding: 0.75rem 1rem 0.9rem;
    }}
    .kaksari-title {{
      font-size: 0.78rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: #0f766e;
      margin-bottom: 0.4rem;
    }}
    .kaksari-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
    }}
    .kaksari-item {{
      font-size: 0.84rem;
      color: #1f2937;
      background: #ffffff;
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.38rem 0.65rem;
    }}
    .kaksari-edge {{
      color: var(--pos);
      font-weight: 700;
    }}
    .kaksari-names {{
      color: var(--muted);
      font-size: 0.78rem;
    }}
    .kaksari-empty {{
      margin: 0;
      font-size: 0.82rem;
      color: var(--muted);
    }}
    .segment-pill {{
      display: inline-block;
      background: #e2e8f0;
      color: #334155;
      font-size: 0.68rem;
      font-weight: 600;
      padding: 0.14rem 0.45rem;
      border-radius: 999px;
      margin-left: 0.25rem;
    }}
    .badge-novice-warn {{
      display: inline-block;
      background: #fef3c7;
      color: #92400e;
      border: 1px solid #f59e0b;
      font-size: 0.7rem;
      font-weight: 700;
      padding: 0.14rem 0.5rem;
      border-radius: 999px;
      margin-left: 0.25rem;
    }}
    .novice-warning {{
      background: #fffbeb;
      border: 1px solid #f59e0b;
      color: #92400e;
      border-radius: 6px;
      padding: 0.38rem 0.6rem;
      font-size: 0.78rem;
      font-weight: 600;
      margin-bottom: 0.45rem;
    }}
    .kak-cat-pill {{
      display: inline-block;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.12rem 0.48rem;
      border-radius: 999px;
      margin-left: 0.3rem;
      text-transform: none;
      letter-spacing: 0;
    }}
    .kak-cat-pill.official {{ background: #dcfce7; color: #166534; }}
    .kak-cat-pill.fun {{ background: #ede9fe; color: #5b21b6; }}
    .badge-v-banker {{
      display: inline-block;
      background: #0f766e;
      color: #ffffff;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.14rem 0.45rem;
      border-radius: 999px;
    }}
    .badge-v-idea {{
      display: inline-block;
      background: #4f46e5;
      color: #ffffff;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.14rem 0.45rem;
      border-radius: 999px;
    }}
    .badge-v-overbet {{
      display: inline-block;
      background: #fef3c7;
      color: #b45309;
      border: 1px solid #f59e0b;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 0.12rem 0.42rem;
      border-radius: 999px;
    }}
    .v-system-box, .live-tracker-box {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.9rem 1rem 1rem;
      margin-bottom: 1.25rem;
      box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04);
    }}
    .v-system-head, .live-tracker-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      margin-bottom: 0.6rem;
    }}
    .v-pool-title, .live-tracker-head h2 {{
      font-size: 1rem;
      font-weight: 700;
      color: #0f172a;
      margin: 0;
    }}
    .v-system-sub, .live-tracker-sub {{
      font-size: 0.78rem;
      color: var(--muted);
      margin-left: 0.45rem;
    }}
    .v-rows-pill {{
      background: #0f766e;
      color: #ffffff;
      font-size: 0.78rem;
      font-weight: 700;
      padding: 0.24rem 0.65rem;
      border-radius: 999px;
    }}
    .v-hl-strip {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      margin-bottom: 0.65rem;
    }}
    .v-hl-chip {{
      font-size: 0.76rem;
      font-weight: 600;
      padding: 0.22rem 0.55rem;
      border-radius: 6px;
    }}
    .v-hl-banker {{ background: #ccfbf1; color: #115e59; }}
    .v-hl-idea {{ background: #e0e7ff; color: #3730a3; }}
    .v-hl-over {{ background: #fef3c7; color: #92400e; }}
    .t75-tip-banner {{
      border-radius: 8px;
      padding: 0.42rem 0.7rem;
      font-size: 0.82rem;
      font-weight: 700;
      margin-bottom: 0.55rem;
    }}
    .t75-only7 {{ background: #ecfdf5; border: 1px solid #10b981; color: #065f46; }}
    .t75-all {{ background: #eff6ff; border: 1px solid #3b82f6; color: #1e40af; }}
    .v-legs-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 0.5rem;
    }}
    .v-leg-card {{
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.5rem 0.65rem;
    }}
    .v-leg-card.is-banker {{
      background: #f0fdfa;
      border-color: #14b8a6;
    }}
    .v-leg-head {{
      display: flex;
      justify-content: space-between;
      font-size: 0.74rem;
      font-weight: 700;
      color: var(--muted);
      margin-bottom: 0.22rem;
    }}
    .v-leg-picks {{
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--text);
    }}
    .tracker-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 0.65rem;
    }}
    .tracker-card {{
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.65rem 0.8rem;
    }}
    .tracker-title {{
      font-size: 0.82rem;
      font-weight: 700;
      color: #0f172a;
      margin-bottom: 0.25rem;
    }}
    .tracker-metric {{
      font-size: 0.8rem;
      color: #374151;
    }}
    .tracker-roi {{
      font-size: 0.84rem;
      margin-top: 0.2rem;
    }}
    .tracker-roi.pos {{ color: var(--pos); }}
    .tracker-roi.neg {{ color: var(--neg); }}
    .tracker-roi.neu {{ color: var(--muted); }}
    .tracker-user-card {{
      border-color: #0d9488;
      background: #f0fdfa;
    }}
    .export-bar {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
    }}
    .export-bets-btn {{
      border: 1px solid #0f766e;
      background: #ffffff;
      color: #0f766e;
      border-radius: 6px;
      padding: 0.28rem 0.65rem;
      font-size: 0.78rem;
      font-weight: 700;
      cursor: pointer;
    }}
    .export-bets-btn:hover {{ background: #ccfbf1; }}
    .export-status {{
      font-size: 0.75rem;
      color: var(--pos);
      font-weight: 600;
    }}
    .kak-tier-pill {{
      display: inline-block;
      font-size: 0.7rem;
      font-weight: 700;
      padding: 0.14rem 0.5rem;
      border-radius: 999px;
      margin-left: 0.4rem;
      text-transform: none;
      letter-spacing: 0;
    }}
    .kak-tier-strong {{ background: #dcfce7; color: #166534; border: 1px solid #22c55e; }}
    .kak-tier-bomb {{ background: #fef3c7; color: #92400e; border: 1px solid #f59e0b; }}
    .kak-tier-neutral {{ background: #e2e8f0; color: #334155; }}
    .kak-tier-skip {{ background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }}
    .kaksari-item {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.4rem;
    }}
    .kaksari-bet-controls {{
      display: flex;
      align-items: center;
      gap: 0.55rem;
      font-size: 0.78rem;
    }}
    .bet-check-lbl {{
      display: inline-flex;
      align-items: center;
      gap: 0.28rem;
      font-weight: 600;
      color: #0f172a;
      cursor: pointer;
    }}
    .bet-stake-lbl {{
      display: inline-flex;
      align-items: center;
      gap: 0.25rem;
      color: var(--muted);
    }}
    .bet-stake-input {{
      width: 3.6rem;
      padding: 0.14rem 0.3rem;
      border: 1px solid var(--border);
      border-radius: 5px;
      font-size: 0.78rem;
    }}

    @media (max-width: 960px) {{
      .race-header {{
        align-items: flex-start;
      }}
      .race-meta {{
        width: 100%;
        justify-content: flex-start;
      }}
      .race-toggle-btn {{
        margin-left: auto;
      }}
    }}

    @media (max-width: 780px) {{
      .top-bar {{
        position: static;
        padding: 0.8rem 0.9rem 0.9rem;
      }}
      .controls-bar {{
        gap: 0.45rem 0.55rem;
      }}
      .refresh-btn, .toggle-finished-btn {{
        font-size: 0.82rem;
        padding: 0.44rem 0.78rem;
        min-height: 36px;
      }}
      .race-toggle-btn {{
        min-height: 30px;
        padding: 0.24rem 0.65rem;
      }}
      .list-header {{ display: none; }}
      .horse-row {{
        grid-template-columns: 1.8rem 1fr auto;
        grid-template-areas:
          "num name badge"
          "num driver badge"
          "num pct pct";
        row-gap: 0.15rem;
        padding: 0.65rem 0.75rem;
      }}
      .col-num {{ grid-area: num; }}
      .col-name {{ grid-area: name; font-size: 0.96rem; }}
      .col-driver {{ grid-area: driver; font-size: 0.82rem; color: var(--muted); }}
      .col-badge {{ grid-area: badge; }}
      .col-pct {{ grid-area: pct; text-align: left; font-size: 0.82rem; margin-top: 0.1rem; white-space: normal; }}
    }}
  </style>
</head>
<body>
  <header class="top-bar">
    <div class="top-inner">
      <div class="top-row">
        <div class="brand">Raviavustaja – {_esc(card.track_name)}</div>
        <div class="date-source">{_esc(card.date_str)} · Lähde: {_esc(card.source)}</div>
      </div>
      <div class="weather-bar">
        <span class="cond-pill {cond_cls}">{_esc(cond_label)}</span>
        <span>Sää: {_esc(w.condition_label)}, {w.temp_c:.1f} °C (24h ka {w.temp_24h_avg_c:.1f} °C)</span>
        <span>24h sade: {w.precipitation_24h_mm:.1f} mm · Tuuli: {w.wind_ms:.1f} m/s</span>
      </div>
      <div class="controls-bar">
        <button id="refresh-odds-btn" type="button" class="refresh-btn" onclick="refreshLiveOdds()">
          Päivitä kertoimet ja peliprosentit
        </button>
        <button id="toggle-finished-btn" type="button" class="toggle-finished-btn" onclick="toggleAllFinishedRaces()">
          Piilota ajetut lähdöt
        </button>
        <button id="github-token-btn" type="button" class="toggle-finished-btn" onclick="toggleGithubTokenPanel()">
          ⚙️ GitHub-avain
        </button>
        <span id="bets-save-status" class="bets-save-status"></span>
        <span id="refresh-status" class="refresh-status">Haetaan tuoreita peliprosentteja ja kertoimia...</span>
      </div>
      <div id="github-token-panel" class="github-token-panel" hidden>
        <label for="github-token-input" class="token-panel-lbl">GitHub-avain (<code>selected_bets.json</code>):</label>
        <input type="password" id="github-token-input" class="token-input" placeholder="github_pat_... / ghp_..." autocomplete="off" />
        <button type="button" class="token-save-btn" onclick="saveGithubTokenFromInput()">Tallenna</button>
        <button type="button" class="token-clear-btn" onclick="clearGithubToken()">Poista</button>
        <span class="token-hint">Tallentuu vain selaimesi localStorageen (Contents Read &amp; Write).</span>
      </div>
      <nav class="nav-strip" aria-label="Lähdöt">
        {race_nav}
        <span id="upset-summary-pill" class="upset-summary-pill">Yllättäjiä: {upset_count}</span>
      </nav>
    </div>
  </header>

  <main>
    {v_system_html}
    {races_html}
    {live_tracker_html}
  </main>

  <script>
    const RAVI_CONFIG = {live_config_json};

    function toggleAccordion(btn) {{
      const expanded = btn.getAttribute("aria-expanded") === "true";
      const panelId = btn.getAttribute("aria-controls");
      const panel = document.getElementById(panelId);
      if (!panel) return;
      btn.setAttribute("aria-expanded", String(!expanded));
      panel.hidden = expanded;
    }}

    const CORS_PROXY_COOLDOWN_ROUTES = new Set();
    let directCorsBlocked = false;
    let preferredCorsRouteId = null;
    let nextExternalFetchAt = 0;
    let proxySerialTail = Promise.resolve();

    function sleepMs(ms) {{
      return new Promise(resolve => setTimeout(resolve, ms));
    }}

    function runWithProxyLock(taskFn) {{
      const next = proxySerialTail.then(() => taskFn(), () => taskFn());
      proxySerialTail = next.catch(() => undefined);
      return next;
    }}

    async function paceExternalFetch(minGapMs = 180) {{
      const now = Date.now();
      const waitMs = Math.max(0, nextExternalFetchAt - now);
      nextExternalFetchAt = Math.max(now, nextExternalFetchAt) + minGapMs;
      if (waitMs > 0) await sleepMs(waitMs);
    }}

    function summarizeFetchError(err) {{
      if (!err) return "Tuntematon virhe";
      if (err.shortReason) return String(err.shortReason);
      if (err.name === "AbortError") return "Aikakatkaisu";
      const msg = String(err.message || err);
      const mStatus = msg.match(/HTTP\\s*(\\d{{3}})/i);
      if (mStatus) return `HTTP ${{mStatus[1]}}`;
      if (/cors|failed to fetch|networkerror|load failed/i.test(msg)) return "CORS / Verkkoyhteys";
      if (/timeout|aikakatkaisu/i.test(msg)) return "Aikakatkaisu";
      return "Yhteysvirhe";
    }}

    function buildCorsCandidateRoutes(freshUrl) {{
      const enc = encodeURIComponent(freshUrl);
      const baseRoutes = [
        {{ id: "direct", label: "Suora", url: freshUrl, timeoutMs: 4000, isProxy: false, wrapper: "raw" }},
        {{ id: "allorigins_raw", label: "AllOrigins Raw", url: `https://api.allorigins.win/raw?url=${{enc}}`, timeoutMs: 6000, isProxy: true, wrapper: "raw" }},
        {{ id: "allorigins_get", label: "AllOrigins JSON", url: `https://api.allorigins.win/get?url=${{enc}}`, timeoutMs: 6000, isProxy: true, wrapper: "allorigins_get" }},
        {{ id: "codetabs", label: "CodeTabs", url: `https://api.codetabs.com/v1/proxy?quest=${{enc}}`, timeoutMs: 6000, isProxy: true, wrapper: "raw" }},
        {{ id: "corsproxy_io", label: "CorsProxy.io", url: `https://corsproxy.io/?url=${{enc}}`, timeoutMs: 5000, isProxy: true, wrapper: "raw" }},
      ];
      let customProxy = "";
      try {{
        customProxy = String(RAVI_CONFIG.custom_cors_proxy || localStorage.getItem("ravi_custom_cors_proxy") || "").trim();
      }} catch (_) {{}}
      if (customProxy) {{
        const proxyUrl = customProxy.includes("{{url}}")
          ? customProxy.replace("{{url}}", enc)
          : `${{customProxy}}${{customProxy.endsWith("=") || customProxy.endsWith("/") || customProxy.endsWith("?") ? "" : "?url="}}${{enc}}`;
        baseRoutes.splice(1, 0, {{ id: "custom", label: "Oma proxy", url: proxyUrl, timeoutMs: 6000, isProxy: true, wrapper: "raw" }});
      }}
      const isHttpOrigin = typeof window !== "undefined" && /^https?:/i.test(window.location?.protocol || "");
      const isLocalHost = typeof window !== "undefined" && /^(localhost|127\\.0\\.0\\.1)$/i.test(window.location?.hostname || "");
      const filtered = baseRoutes.filter(r => {{
        if (r.id === "direct" && directCorsBlocked && isHttpOrigin && !isLocalHost) return false;
        if (CORS_PROXY_COOLDOWN_ROUTES.has(r.id)) return false;
        return true;
      }});
      if (preferredCorsRouteId) {{
        const prefIdx = filtered.findIndex(r => r.id === preferredCorsRouteId);
        if (prefIdx > 1) {{
          const [prefRoute] = filtered.splice(prefIdx, 1);
          const insertIdx = filtered[0]?.id === "direct" ? 1 : 0;
          filtered.splice(insertIdx, 0, prefRoute);
        }}
      }}
      return filtered;
    }}

    async function fetchJsonWithCorsFallback(targetUrl) {{
      return await runWithProxyLock(async () => {{
        const sep = targetUrl.includes("?") ? "&" : "?";
        const freshUrl = `${{targetUrl}}${{sep}}_=${{Date.now()}}`;
        const candidates = buildCorsCandidateRoutes(freshUrl);
        const attemptLogs = [];
        let sawDirectCors = false;
        let sawProxy403 = false;
        let saw429 = false;
        let sawTimeout = false;
        let lastUpstreamStatus = null;

        for (const route of candidates) {{
          if (route.isProxy) {{
            await paceExternalFetch(200);
          }}
          const ctrl = new AbortController();
          const tid = setTimeout(() => ctrl.abort(), Math.min(6000, route.timeoutMs || 6000));
          try {{
            const resp = await fetch(route.url, {{ cache: "no-store", signal: ctrl.signal }});
          if (!resp.ok) {{
            const code = resp.status;
            attemptLogs.push(`${{route.label}}: HTTP ${{code}}`);
            if (code === 429) saw429 = true;
            if (route.isProxy && (code === 401 || code === 403)) {{
              sawProxy403 = true;
              CORS_PROXY_COOLDOWN_ROUTES.add(route.id);
            }}
            if (!route.isProxy || (code !== 401 && code !== 403)) {{
              lastUpstreamStatus = code;
            }}
            continue;
          }}

          const rawText = await resp.text();
          let parsed;
          try {{
            parsed = JSON.parse(rawText);
          }} catch (_) {{
            const isHtml = /^\\s*</.test(rawText);
            attemptLogs.push(`${{route.label}}: ${{isHtml ? "HTML-vastaus (ei JSON)" : "Virheellinen JSON"}}`);
            continue;
          }}

          if (route.wrapper === "allorigins_get") {{
            const upCode = Number(parsed?.status?.http_code || 0);
            if (upCode >= 400) {{
              attemptLogs.push(`${{route.label}}: HTTP ${{upCode}}`);
              if (upCode === 429) saw429 = true;
              lastUpstreamStatus = upCode;
              continue;
            }}
            if (typeof parsed?.contents !== "string") {{
              attemptLogs.push(`${{route.label}}: Tyhjä sisältö`);
              continue;
            }}
            try {{
              parsed = JSON.parse(parsed.contents);
            }} catch (_) {{
              attemptLogs.push(`${{route.label}}: Sisältö ei ole JSON`);
              continue;
            }}
          }}

          if (parsed && parsed.error && !parsed.collection && !parsed.odds && !parsed.results) {{
            attemptLogs.push(`${{route.label}}: Proxy-virhe (${{String(parsed.error).slice(0, 40)}})`);
            if (route.isProxy && /key|auth|forbidden/i.test(String(parsed.error))) {{
              CORS_PROXY_COOLDOWN_ROUTES.add(route.id);
              sawProxy403 = true;
            }}
            continue;
          }}

      if (route.isProxy) preferredCorsRouteId = route.id;
            return parsed;
          }} catch (err) {{
            if (err && err.name === "AbortError") {{
              sawTimeout = true;
              attemptLogs.push(`${{route.label}}: Aikakatkaisu`);
            }} else if (!route.isProxy) {{
              directCorsBlocked = true;
              sawDirectCors = true;
              attemptLogs.push(`${{route.label}}: CORS-esto`);
            }} else {{
              attemptLogs.push(`${{route.label}}: ${{err?.message || "Verkkovirhe"}}`);
            }}
          }} finally {{
            clearTimeout(tid);
          }}
        }}

        let shortReason = "Yhteysvirhe";
        if (lastUpstreamStatus === 404 || lastUpstreamStatus === 410) {{
          shortReason = `Suljettu / HTTP ${{lastUpstreamStatus}}`;
        }} else if (saw429 || lastUpstreamStatus === 429) {{
          shortReason = "HTTP 429 (ruuhka)";
        }} else if (sawDirectCors && sawProxy403) {{
          shortReason = "HTTP 403 / CORS";
        }} else if (lastUpstreamStatus) {{
          shortReason = `HTTP ${{lastUpstreamStatus}}`;
        }} else if (sawTimeout) {{
          shortReason = "Aikakatkaisu";
        }} else if (sawDirectCors) {{
          shortReason = "CORS-esto";
        }}

        const finalErr = new Error(`Rajapintahaku epäonnistui (${{shortReason}}): ${{attemptLogs.join(" | ")}}`);
        finalErr.shortReason = shortReason;
        finalErr.httpStatus = lastUpstreamStatus;
        finalErr.isClosedPool = (lastUpstreamStatus === 404 || lastUpstreamStatus === 410);
        finalErr.details = attemptLogs.join(" | ");
        throw finalErr;
      }});
    }}

    function applyRunnerUpdate(cardEl, marketPct, poolLabel, winOdds, openingOdds, isScratched) {{
      if (isScratched) {{
        cardEl.classList.add("scratched");
        cardEl.classList.remove("is-upset");
        cardEl.dataset.forecast = "0.0";
        const pctEl = cardEl.querySelector(".col-pct");
        const badgeEl = cardEl.querySelector(".col-badge");
        const upsetEl = cardEl.querySelector(".upset-callout");
        if (pctEl) pctEl.textContent = "Ennuste: 0.0 % | POISSA";
        if (badgeEl) badgeEl.innerHTML = '<span class="badge-scratched">POISSA</span>';
        if (upsetEl) upsetEl.hidden = true;
        return false;
      }}
      cardEl.classList.remove("scratched");

      const forecast = parseFloat(cardEl.dataset.forecast || "0");
      const signalsCount = parseInt(cardEl.dataset.signalsCount || "0", 10);
      const signalsText = cardEl.dataset.signals || "";
      const effOpening = openingOdds || parseFloat(cardEl.dataset.openingOdds || "0") || null;
      if (effOpening && !cardEl.dataset.openingOdds) {{
        cardEl.dataset.openingOdds = Number(effOpening).toFixed(2);
      }}

      const oddsTxt = winOdds ? Number(winOdds).toFixed(2) : "–";
      const pctEl = cardEl.querySelector(".col-pct");
      const hasMultiPool = Boolean(poolLabel && poolLabel !== "Voittaja" && marketPct !== null && !Number.isNaN(marketPct));
      const impliedPct = (winOdds && winOdds > 0) ? (100.0 / Number(winOdds)) : null;
      const effectiveMarketPct = hasMultiPool ? Number(marketPct) : impliedPct;
      if (effectiveMarketPct !== null && !Number.isNaN(effectiveMarketPct)) {{
        cardEl.dataset.marketPct = effectiveMarketPct.toFixed(1);
      }}
      const hasVPool = Boolean(hasMultiPool || cardEl.dataset.totoPool);
      const vPct = (hasMultiPool && marketPct !== null && !Number.isNaN(marketPct))
        ? Number(marketPct)
        : (effectiveMarketPct !== null ? Number(effectiveMarketPct) : 0.0);
      if (hasVPool && !Number.isNaN(vPct)) {{
        cardEl.dataset.vPct = vPct.toFixed(1);
      }}

      if (pctEl) {{
        if (hasMultiPool) {{
          pctEl.textContent = `Ennuste: ${{forecast.toFixed(1)}} % | Pelattu: ${{Number(marketPct).toFixed(1)}} % (${{poolLabel}}) | Kerroin: ${{oddsTxt}}`;
        }} else if (impliedPct !== null) {{
          pctEl.textContent = `Ennuste: ${{forecast.toFixed(1)}} % | Kerroin: ${{oddsTxt}} (impl. ${{impliedPct.toFixed(1)}} %)`;
        }} else {{
          pctEl.textContent = `Ennuste: ${{forecast.toFixed(1)}} % | Kerroin: ${{oddsTxt}}`;
        }}
      }}

      let dropPct = null;
      if (effOpening && winOdds && winOdds > 0) {{
        dropPct = (effOpening - winOdds) / effOpening * 100.0;
      }}

      const metaShare = cardEl.querySelector(".meta-share");
      if (metaShare && effectiveMarketPct !== null && !Number.isNaN(effectiveMarketPct)) {{
        const lbl = hasMultiPool ? `Pelijakauma (${{poolLabel}})` : "Implisiittinen tn (100/kerroin)";
        metaShare.innerHTML = `${{lbl}}: <strong>${{effectiveMarketPct.toFixed(1)}} %</strong>`;
      }}
      const metaOdds = cardEl.querySelector(".meta-odds");
      if (metaOdds) {{
        const openTxt = effOpening ? Number(effOpening).toFixed(2) : "–";
        const deltaTxt = dropPct !== null ? ` (${{(-dropPct) >= 0 ? "+" : ""}}${{(-dropPct).toFixed(1)}} %)` : "";
        metaOdds.innerHTML = `Kerroin: <strong>${{oddsTxt}}</strong> (avaus ${{openTxt}}${{deltaTxt}})`;
      }}
      const metaEdge = cardEl.querySelector(".meta-edge");
      if (metaEdge && effectiveMarketPct !== null && !Number.isNaN(effectiveMarketPct)) {{
        const edge = forecast - effectiveMarketPct;
        metaEdge.innerHTML = `Arvoero: <strong>${{edge >= 0 ? "+" : ""}}${{edge.toFixed(1)}} %-yks.</strong>`;
      }}

      const reliablePlus2 = cardEl.dataset.reliablePlus2 === "1";
      const isUpset = (
        effectiveMarketPct !== null &&
        forecast > RAVI_CONFIG.upset_min_forecast &&
        effectiveMarketPct < RAVI_CONFIG.upset_max_betting &&
        (signalsCount >= RAVI_CONFIG.upset_min_signals || reliablePlus2)
      );

      const badgeParts = [];
      const calloutEl = cardEl.querySelector(".upset-callout");
      if (isUpset) {{
        cardEl.classList.add("is-upset");
        badgeParts.push('<span class="badge-upset">YLLÄTTÄJÄ</span>');
        if (calloutEl) {{
          const edge = forecast - effectiveMarketPct;
          const mLabel = hasMultiPool ? `${{poolLabel}} pelattu` : "impl. tn";
          calloutEl.hidden = false;
          calloutEl.innerHTML = `<strong>YLLÄTTÄJÄ:</strong> Ennuste ${{forecast.toFixed(1)}} % vs. ${{mLabel}} ${{effectiveMarketPct.toFixed(1)}} % (+${{edge.toFixed(1)}} %-yks. arvoetu). Positiiviset signaalit: ${{signalsText}}.`;
        }}
      }} else {{
        cardEl.classList.remove("is-upset");
        if (calloutEl) calloutEl.hidden = true;
      }}

      const badgeEl = cardEl.querySelector(".col-badge");
      if (hasVPool) {{
        const isVolt = cardEl.dataset.startMethod === "volt";
        const gRate = parseFloat(cardEl.dataset.gallopRate || "0");
        const isVBanker = isVolt
          ? (forecast >= 40.0 && forecast >= vPct * 0.90 && gRate === 0.0)
          : (forecast >= 35.0 && forecast >= vPct * 0.90);
        const isVOverbet = vPct >= 40.0 && (vPct - forecast) >= 12.0;
        const isVIdea = vPct > 0.0 && forecast >= 15.0 && forecast >= vPct * 1.60;
        cardEl.dataset.vBanker = isVBanker ? "1" : "0";
        cardEl.dataset.vOverbet = isVOverbet ? "1" : "0";
        cardEl.dataset.vIdea = isVIdea ? "1" : "0";
        if (isVBanker) badgeParts.push('<span class="badge-v-banker">🔒 VARMA-EHDOKAS</span>');
        if (isVIdea) badgeParts.push('<span class="badge-v-idea">💎 IDEAMERKKI</span>');
        if (isVOverbet) badgeParts.push('<span class="badge-v-overbet">⚠️ YLIPELATTU</span>');
      }}
      const bcastScoreVal = parseInt(cardEl.dataset.broadcastScore || "0", 10);
      if (bcastScoreVal === 2) badgeParts.push('<span class="badge-bcast">🎙️ +2 Kehuttu</span>');
      else if (bcastScoreVal === 1) badgeParts.push('<span class="badge-bcast" style="background:#0d9488;">🎙️ +1 Posit.</span>');
      else if (bcastScoreVal === -1) badgeParts.push('<span class="badge-bcast" style="background:#b45309;">🎙️ -1 Varov.</span>');
      if (badgeEl) badgeEl.innerHTML = badgeParts.join(" ");

      return isUpset;
    }}

    function rescaleRaceForecasts(raceNum, raceRunnerData) {{
      const cards = Array.from(document.querySelectorAll(`.horse-card[data-race="${{raceNum}}"][data-runner]`));
      if (!cards.length) return;

      const scratchedList = [];
      cards.forEach(c => {{
        const key = `${{raceNum}}-${{c.dataset.runner}}`;
        const upd = raceRunnerData[key];
        const isScr = upd ? Boolean(upd.scratched) : c.classList.contains("scratched");
        if (isScr) {{
          scratchedList.push({{
            runner: parseInt(c.dataset.runner, 10),
            post: parseInt(c.dataset.post || "1", 10),
            handicap: parseInt(c.dataset.handicap || "0", 10)
          }});
        }}
      }});

      const activeCards = [];
      const activeScores = [];
      cards.forEach(c => {{
        const key = `${{raceNum}}-${{c.dataset.runner}}`;
        const upd = raceRunnerData[key];
        const isScr = upd ? Boolean(upd.scratched) : c.classList.contains("scratched");
        if (isScr) {{
          c.dataset.forecast = "0.0";
          return;
        }}
        let score = parseFloat(c.dataset.rawScore || "0");
        const post = parseInt(c.dataset.post || "1", 10);
        const handicap = parseInt(c.dataset.handicap || "0", 10);
        const method = c.dataset.startMethod || "auto";

        if (method === "auto") {{
          const rowMin = post <= 8 ? 1 : 9;
          const rowMax = post <= 8 ? 8 : 16;
          const innerScr = scratchedList.filter(s => s.post >= rowMin && s.post < post && post <= rowMax).length;
          if (innerScr > 0) {{
            const effPost = Math.max(rowMin, post - innerScr);
            const origW = (RAVI_CONFIG.auto_post_weights || {{}})[String(post)] || 0.90;
            const effW = (RAVI_CONFIG.auto_post_weights || {{}})[String(effPost)] || 0.90;
            score += (effW - origW) * 2.2 + (effW > origW ? 0.04 : 0);
          }}
        }} else {{
          const innerScr = scratchedList.filter(s => s.handicap === handicap && s.post < post).length;
          if (innerScr > 0) {{
            const effPost = Math.max(1, post - innerScr);
            const origW = (RAVI_CONFIG.volt_post_weights || {{}})[String(post)] || 0.92;
            const effW = (RAVI_CONFIG.volt_post_weights || {{}})[String(effPost)] || 0.92;
            score += ((effW - origW) / 2.0) * 2.1 + 0.04 * Math.min(2, innerScr);
          }}
        }}
        activeCards.push(c);
        activeScores.push(score);
      }});

      if (!activeCards.length) return;
      const maxS = Math.max(...activeScores);
      const exps = activeScores.map((s, idx) => {{
        let weight = Math.exp((s - maxS) / 0.84);
        const c = activeCards[idx];
        const bScore = parseInt(c.dataset.broadcastScore || "0", 10);
        const tMult = parseFloat(c.dataset.trainerMult || "1.18") || 1.18;
        if (bScore === 2) weight *= tMult;
        else if (bScore === 1) weight *= (1.0 + Math.max(0.05, tMult - 1.0) * 0.55);
        else if (bScore === -1) weight *= 0.85;
        return weight;
      }});
      const totalExp = exps.reduce((a, b) => a + b, 0);
      const rounded = exps.map(e => Math.round((e / totalExp) * 1000) / 10);
      const sumRounded = rounded.reduce((a, b) => a + b, 0);
      const diff = Math.round((100.0 - sumRounded) * 10) / 10;
      if (diff !== 0) {{
        let topIdx = 0;
        for (let i = 1; i < rounded.length; i++) {{
          if (rounded[i] > rounded[topIdx]) topIdx = i;
        }}
        rounded[topIdx] = Math.round((rounded[topIdx] + diff) * 10) / 10;
      }}
      activeCards.forEach((c, idx) => {{
        c.dataset.forecast = rounded[idx].toFixed(1);
      }});
    }}

    function escHtml(str) {{
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }}

    function updateRaceKaksari(raceNum, kakOddsMap) {{
      const panel = document.getElementById(`kaksari-panel-${{raceNum}}`);
      if (!panel) return;
      const contentEl = panel.querySelector(".kaksari-content");
      if (!contentEl) return;

      const raceMeta = (RAVI_CONFIG.races_meta || {{}})[String(raceNum)] || {{}};
      const isNoviceBomb = Boolean(raceMeta.is_novice);
      const hasKakOdds = kakOddsMap && Object.keys(kakOddsMap).length > 0;
      const emptyMsg = !hasKakOdds
        ? "Odottaa Kaksari-kertoimia (ei pelattuja yhdistelmiä vielä)"
        : (isNoviceBomb
          ? "Ei selviä Yllätys-Kaksari-hakuja tällä hetkellä"
          : "Ei selviä Kaksari-ylikertoimia tällä hetkellä");

      const cards = Array.from(document.querySelectorAll(`.horse-card[data-race="${{raceNum}}"][data-runner]`));
      const active = [];
      cards.forEach(c => {{
        if (c.classList.contains("scratched")) return;
        const pct = parseFloat(c.dataset.forecast || "0");
        if (pct > 0) {{
          const nameEl = c.querySelector(".col-name");
          active.push({{
            num: parseInt(c.dataset.runner, 10),
            name: nameEl ? nameEl.textContent.trim() : `#${{c.dataset.runner}}`,
            pct,
            marketPct: parseFloat(c.dataset.marketPct || "50"),
            gallopRate: parseFloat(c.dataset.gallopRate || "0"),
            noviceEdge: c.dataset.noviceEdge === "1"
          }});
        }}
      }});

      const totalPct = active.reduce((s, h) => s + h.pct, 0);
      if (active.length < 2 || totalPct <= 0) {{
        contentEl.innerHTML = `<p class="kaksari-empty">${{emptyMsg}}</p>`;
        return;
      }}

      const anchorMin = (raceMeta.anchor_min_pct != null)
        ? Number(raceMeta.anchor_min_pct)
        : (RAVI_CONFIG.kaksari_anchor_min_pct ?? 29.0);
      const minProb = isNoviceBomb ? (RAVI_CONFIG.kaksari_bomb_min_prob_pct ?? 2.0) : (RAVI_CONFIG.kaksari_min_prob_pct ?? 10.0);
      const maxLimit = isNoviceBomb ? (RAVI_CONFIG.kaksari_bomb_max_odds_limit ?? 200.0) : (RAVI_CONFIG.kaksari_max_odds_limit ?? 10.0);
      const minEv = isNoviceBomb ? (RAVI_CONFIG.kaksari_bomb_min_ev ?? 1.60) : (RAVI_CONFIG.kaksari_min_ev ?? 1.10);
      const maxPicks = isNoviceBomb ? (RAVI_CONFIG.kaksari_bomb_max_picks ?? 2) : (RAVI_CONFIG.kaksari_max_picks ?? 2);
      const bombMaxBet = RAVI_CONFIG.kaksari_bomb_max_bet_pct ?? 12.0;
      const picks = [];

      for (let i = 0; i < active.length; i++) {{
        const a = active[i];
        if (isNoviceBomb && a.gallopRate > 0.25) continue;
        const pa = a.pct / totalPct;
        if (pa <= 0 || pa >= 1) continue;
        for (let j = i + 1; j < active.length; j++) {{
          const b = active[j];
          if (isNoviceBomb && b.gallopRate > 0.25) continue;
          const pb = b.pct / totalPct;
          if (pb <= 0 || pb >= 1) continue;

          if (isNoviceBomb) {{
            if (a.marketPct >= bombMaxBet && b.marketPct >= bombMaxBet) continue;
            if (!a.noviceEdge && !b.noviceEdge) continue;
          }} else {{
            if (Math.max(pa * 100.0, pb * 100.0) < anchorMin) continue;
          }}

          // Harvillen kaava: P(i, j) = P(i)*(P(j)/(1-P(i))) + P(j)*(P(i)/(1-P(j)))
          const pIJ = pa * (pb / (1 - pa)) + pb * (pa / (1 - pb));
          if (pIJ <= 0) continue;

          const probPct = pIJ * 100.0;
          const oddsLimit = 1.0 / pIJ;
          if (probPct < minProb || oddsLimit > maxLimit) continue;

          const r1 = Math.min(a.num, b.num);
          const r2 = Math.max(a.num, b.num);
          const n1 = a.num === r1 ? a.name : b.name;
          const n2 = a.num === r1 ? b.name : a.name;
          const marketOdds = kakOddsMap[`${{r1}}-${{r2}}`] || kakOddsMap[`${{r2}}-${{r1}}`];
          if (!marketOdds || marketOdds <= 0) continue;

          const ev = marketOdds / oddsLimit;
          if (ev < minEv) continue;

          const edgePct = (ev - 1.0) * 100.0;
          picks.push({{
            r1,
            r2,
            n1,
            n2,
            probPct,
            oddsLimit,
            marketOdds,
            ev,
            edgePct
          }});
        }}
      }}

      picks.sort((x, y) => y.ev - x.ev);
      const top = picks.slice(0, maxPicks);
      if (top.length === 0) {{
        contentEl.innerHTML = `<p class="kaksari-empty">${{emptyMsg}}</p>`;
        return;
      }}

      const tierKey = (RAVI_CONFIG.races_meta || {{}})[String(raceNum)]?.kaksari_tier_key || "neutral";
      const isOfficial = tierKey === "strong" || tierKey === "neutral";
      const defStake = defaultStakeForTier(tierKey);
      const itemsHtml = top.map(p => {{
        const pairStr = `${{p.r1}}-${{p.r2}}`;
        const betKey = `${{RAVI_CONFIG.date_str}}_${{RAVI_CONFIG.track_name}}_L${{raceNum}}_${{pairStr}}`;
        return (
          `<li class="kaksari-item">` +
          `<div class="kaksari-item-main">` +
          `<strong>Pari ${{p.r1}}–${{p.r2}}</strong> | ` +
          `Kerroin: <strong>${{p.marketOdds.toFixed(2)}}</strong> ` +
          `(Raja: ${{p.oddsLimit.toFixed(2)}}, Tod.näk: ${{p.probPct.toFixed(1)}} %, ` +
          `<span class="kaksari-edge">Etu: +${{Math.round(p.edgePct)}} %</span>) ` +
          `<span class="kaksari-names">(${{escHtml(p.n1)}} – ${{escHtml(p.n2)}})</span>` +
          `</div>` +
          `<div class="kaksari-bet-controls">` +
          `<label class="bet-check-lbl">` +
          `<input type="checkbox" class="bet-played-cb" data-bet-key="${{escHtml(betKey)}}" ` +
          `data-race="${{raceNum}}" data-pair="${{pairStr}}" data-odds="${{p.marketOdds.toFixed(2)}}" ` +
          `data-tier="${{escHtml(tierKey)}}" data-official="${{isOfficial ? "1" : "0"}}" data-default-stake="${{defStake}}" onchange="onBetCheckboxToggle(this)" /> <span>Pelattu</span></label>` +
          `<label class="bet-stake-lbl">Panos €: ` +
          `<input type="number" class="bet-stake-input" min="0.5" step="0.5" value="" ` +
          `placeholder="${{defStake}} €" title="Valinnainen panos euroina (oletus ${{defStake}} €)" ` +
          `data-bet-key="${{escHtml(betKey)}}" data-tier="${{escHtml(tierKey)}}" data-default-stake="${{defStake}}" ` +
          `onchange="onBetStakeChange(this)" /></label>` +
          `</div>` +
          `</li>`
        );
      }}).join("");
      contentEl.innerHTML = `<ul class="kaksari-list">${{itemsHtml}}</ul>`;
      syncBetCheckboxesFromStorage();
    }}

    const PLAYED_BETS_STORAGE_KEY = "raviavustaja_played_bets_v1";
    const GITHUB_TOKEN_STORAGE_KEY = "ravi_github_token";
    const runtimeSettledOutcomes = Object.assign({{}}, (RAVI_CONFIG.live_tracking || {{}}).settled_outcomes || {{}});
    let runtimeSystemStats = RAVI_CONFIG.live_tracking || {{}};
    let githubSyncDebounceTimer = null;

    function defaultStakeForTier(tierKey) {{
      return tierKey === "strong" ? 10.0 : 2.0;
    }}

    function formatEurSigned(val) {{
      const num = Number(val || 0);
      const sign = num >= 0 ? "+" : "-";
      return `${{sign}}${{Math.abs(num).toFixed(2).replace(".", ",")}} €`;
    }}

    function formatEurPlain(val) {{
      return `${{Number(val || 0).toFixed(2).replace(".", ",")}} €`;
    }}

    function getGithubToken() {{
      try {{
        return String(localStorage.getItem(GITHUB_TOKEN_STORAGE_KEY) || "").trim();
      }} catch (_) {{
        return "";
      }}
    }}

    function updateGithubTokenButtonUI() {{
      const btn = document.getElementById("github-token-btn");
      if (!btn) return;
      const hasTok = Boolean(getGithubToken());
      btn.textContent = hasTok ? "⚙️ GitHub-avain ✓" : "⚙️ GitHub-avain";
      btn.classList.toggle("is-active", hasTok);
    }}

    function setBetsSaveStatus(text, cls = "") {{
      const el = document.getElementById("bets-save-status");
      if (!el) return;
      el.className = `bets-save-status${{cls ? " " + cls : ""}}`;
      el.textContent = text;
    }}

    function toggleGithubTokenPanel() {{
      const panel = document.getElementById("github-token-panel");
      if (!panel) return;
      const willOpen = panel.hidden;
      panel.hidden = !willOpen;
      if (willOpen) {{
        const inp = document.getElementById("github-token-input");
        if (inp) inp.value = getGithubToken();
      }}
    }}

    function saveGithubTokenFromInput() {{
      const inp = document.getElementById("github-token-input");
      if (!inp) return;
      const val = inp.value.trim();
      try {{
        if (val) localStorage.setItem(GITHUB_TOKEN_STORAGE_KEY, val);
        else localStorage.removeItem(GITHUB_TOKEN_STORAGE_KEY);
      }} catch (_) {{}}
      updateGithubTokenButtonUI();
      const panel = document.getElementById("github-token-panel");
      if (panel) panel.hidden = true;
      if (val) {{
        setBetsSaveStatus("GitHub-avain asetettu ✓", "ok");
        syncSelectedBetsToGitHub();
      }} else {{
        setBetsSaveStatus("GitHub-avain poistettu", "warn");
      }}
    }}

    function clearGithubToken() {{
      try {{ localStorage.removeItem(GITHUB_TOKEN_STORAGE_KEY); }} catch (_) {{}}
      const inp = document.getElementById("github-token-input");
      if (inp) inp.value = "";
      updateGithubTokenButtonUI();
      setBetsSaveStatus("GitHub-avain poistettu", "warn");
    }}

    function encodeUtf8Base64(str) {{
      const bytes = new TextEncoder().encode(str);
      let bin = "";
      for (const b of bytes) bin += String.fromCharCode(b);
      return btoa(bin);
    }}

    function decodeUtf8Base64(b64) {{
      const bin = atob(String(b64 || "").replace(/\\s+/g, ""));
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new TextDecoder().decode(bytes);
    }}

    function loadPlayedBetsMap() {{
      try {{
        const raw = localStorage.getItem(PLAYED_BETS_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : {{}};
        return (parsed && typeof parsed === "object") ? parsed : {{}};
      }} catch (_) {{
        return {{}};
      }}
    }}

    function savePlayedBetsMap(mapObj) {{
      try {{
        localStorage.setItem(PLAYED_BETS_STORAGE_KEY, JSON.stringify(mapObj));
      }} catch (_) {{}}
    }}

    function syncBetCheckboxesFromStorage() {{
      const betsMap = loadPlayedBetsMap();
      document.querySelectorAll(".bet-played-cb").forEach(cb => {{
        const key = cb.dataset.betKey;
        const rec = betsMap[key];
        // Oletuksena kaikki Pelattu-ruudut ovat tyhjiä (checked = false) kunnes käyttäjä itse ruksaa ne
        cb.checked = Boolean(rec && rec.checked);
        const stakeEl = document.querySelector(`.bet-stake-input[data-bet-key="${{CSS.escape(key)}}"]`);
        if (stakeEl) {{
          stakeEl.value = (rec && rec.custom_stake && rec.stake) ? String(rec.stake) : "";
        }}
      }});
    }}

    async function syncSelectedBetsToGitHub(retryOnConflict = true) {{
      const token = getGithubToken();
      if (!token) {{
        setBetsSaveStatus("Tallennettu selaimeen (aseta ⚙️ GitHub-avain pilvitallennukseen)", "warn");
        return false;
      }}
      const repo = RAVI_CONFIG.github_repo || "jmyllyka/ravi";
      const branch = RAVI_CONFIG.github_branch || "main";
      const filePath = RAVI_CONFIG.selected_bets_path || "selected_bets.json";
      const apiUrl = `https://api.github.com/repos/${{repo}}/contents/${{filePath}}`;
      setBetsSaveStatus("Tallennetaan GitHubiin...", "");
      try {{
        let existingDoc = {{}};
        let fileSha = null;
        const getResp = await fetch(`${{apiUrl}}?ref=${{encodeURIComponent(branch)}}&t=${{Date.now()}}`, {{
          cache: "no-store",
          headers: {{
            "Accept": "application/vnd.github+json",
            "Authorization": `Bearer ${{token}}`
          }}
        }});
        if (getResp.ok) {{
          const metaJson = await getResp.json();
          fileSha = metaJson.sha || null;
          if (metaJson.content) {{
            try {{
              const parsedDoc = JSON.parse(decodeUtf8Base64(metaJson.content));
              if (parsedDoc && typeof parsedDoc === "object") existingDoc = parsedDoc;
            }} catch (_) {{}}
          }}
        }} else if (getResp.status !== 404) {{
          throw new Error(`HTTP ${{getResp.status}}`);
        }}

        const dateStr = String(RAVI_CONFIG.date_str || "");
        const betsMap = loadPlayedBetsMap();
        const todaysBets = Object.values(betsMap)
          .filter(b => b && b.checked && b.date === dateStr)
          .sort((a, b) => (Number(a.race_number || 0) - Number(b.race_number || 0)) || String(a.pair).localeCompare(String(b.pair)));

        if (todaysBets.length > 0) {{
          existingDoc[dateStr] = {{
            track_name: RAVI_CONFIG.track_name,
            card_id: RAVI_CONFIG.card_id || null,
            updated_at: new Date().toISOString(),
            bets: todaysBets.map(b => ({{
              key: b.key,
              race_number: b.race_number,
              pair: b.pair,
              odds: b.odds,
              stake: b.stake,
              custom_stake: Boolean(b.custom_stake),
              tier: b.tier,
              official: Boolean(b.official),
              saved_at: b.saved_at || new Date().toISOString()
            }}))
          }};
        }} else {{
          delete existingDoc[dateStr];
        }}

        const nextContentStr = JSON.stringify(existingDoc, null, 2) + "\\n";
        const putBody = {{
          message: todaysBets.length > 0
            ? `Tallenna pelatut kohteet (${{dateStr}} ${{RAVI_CONFIG.track_name}})`
            : `Poista päivän valinnat (${{dateStr}})`,
          content: encodeUtf8Base64(nextContentStr),
          branch
        }};
        if (fileSha) putBody.sha = fileSha;

        const putResp = await fetch(apiUrl, {{
          method: "PUT",
          headers: {{
            "Accept": "application/vnd.github+json",
            "Authorization": `Bearer ${{token}}`,
            "Content-Type": "application/json"
          }},
          body: JSON.stringify(putBody)
        }});
        if (putResp.status === 409 && retryOnConflict) {{
          return await syncSelectedBetsToGitHub(false);
        }}
        if (!putResp.ok) {{
          throw new Error(`HTTP ${{putResp.status}}`);
        }}
        setBetsSaveStatus("Tallennettu GitHubiin ✓", "ok");
        return true;
      }} catch (err) {{
        const reason = summarizeFetchError(err);
        console.error("GitHub selected_bets.json tallennus epäonnistui:", err);
        setBetsSaveStatus(`GitHub-tallennusvirhe (${{reason}})`, "err");
        return false;
      }}
    }}

    function scheduleSelectedBetsGitHubSync() {{
      if (githubSyncDebounceTimer) clearTimeout(githubSyncDebounceTimer);
      if (getGithubToken()) {{
        setBetsSaveStatus("Tallennetaan...", "");
      }}
      githubSyncDebounceTimer = setTimeout(() => {{
        syncSelectedBetsToGitHub();
      }}, 1500);
    }}

    async function loadRemoteSelectedBetsOnStart() {{
      const urls = [
        RAVI_CONFIG.selected_bets_raw_url ? `${{RAVI_CONFIG.selected_bets_raw_url}}?t=${{Date.now()}}` : "",
        `./selected_bets.json?t=${{Date.now()}}`
      ].filter(Boolean);
      for (const u of urls) {{
        try {{
          const resp = await fetch(u, {{ cache: "no-store" }});
          if (!resp.ok) continue;
          const doc = await resp.json();
          if (doc && typeof doc === "object") {{
            const betsMap = loadPlayedBetsMap();
            let changed = false;
            for (const [dKey, dayObj] of Object.entries(doc)) {{
              if (!dayObj || !Array.isArray(dayObj.bets)) continue;
              for (const b of dayObj.bets) {{
                if (b && b.key && !betsMap[b.key]) {{
                  betsMap[b.key] = Object.assign({{ date: dKey, track: dayObj.track_name || RAVI_CONFIG.track_name, checked: true }}, b);
                  changed = true;
                }}
                if (b && b.outcome && Array.isArray(b.outcome.top2_pair) && b.race_number) {{
                  const rk = `${{dKey}}_${{dayObj.track_name || b.track || RAVI_CONFIG.track_name}}_L${{b.race_number}}`;
                  if (!runtimeSettledOutcomes[rk]) {{
                    runtimeSettledOutcomes[rk] = b.outcome;
                  }}
                }}
              }}
            }}
            if (changed) savePlayedBetsMap(betsMap);
          }}
          return true;
        }} catch (_) {{}}
      }}
      return false;
    }}

    function onBetCheckboxToggle(cbEl) {{
      const key = cbEl.dataset.betKey;
      const tierKey = cbEl.dataset.tier || "neutral";
      const isOfficial = cbEl.dataset.official === "1" || tierKey === "strong" || tierKey === "neutral";
      const defStake = defaultStakeForTier(tierKey);
      const betsMap = loadPlayedBetsMap();
      const stakeEl = document.querySelector(`.bet-stake-input[data-bet-key="${{CSS.escape(key)}}"]`);
      const rawStake = stakeEl ? stakeEl.value.trim() : "";
      const parsedStake = rawStake !== "" ? parseFloat(rawStake) : NaN;
      const hasCustom = !Number.isNaN(parsedStake) && parsedStake > 0;
      const stakeVal = hasCustom ? parsedStake : defStake;
      if (cbEl.checked) {{
        const entry = {{
          key,
          date: RAVI_CONFIG.date_str,
          track: RAVI_CONFIG.track_name,
          race_number: parseInt(cbEl.dataset.race || "0", 10),
          pair: cbEl.dataset.pair || "",
          odds: parseFloat(cbEl.dataset.odds || "0") || 0,
          stake: stakeVal,
          custom_stake: hasCustom,
          tier: tierKey,
          official: isOfficial,
          checked: true,
          saved_at: new Date().toISOString()
        }};
        betsMap[key] = entry;
        try {{ localStorage.setItem(key, JSON.stringify(entry)); }} catch (_) {{}}
      }} else {{
        delete betsMap[key];
        try {{ localStorage.removeItem(key); }} catch (_) {{}}
      }}
      savePlayedBetsMap(betsMap);
      updateLiveTrackerUI();
      scheduleSelectedBetsGitHubSync();
    }}

    function onBetStakeChange(stakeEl) {{
      const key = stakeEl.dataset.betKey;
      const tierKey = stakeEl.dataset.tier || "neutral";
      const defStake = defaultStakeForTier(tierKey);
      const rawVal = stakeEl.value.trim();
      const parsed = rawVal !== "" ? parseFloat(rawVal) : NaN;
      const hasCustom = !Number.isNaN(parsed) && parsed > 0;
      if (rawVal !== "" && !hasCustom) {{
        stakeEl.value = "";
      }}
      const betsMap = loadPlayedBetsMap();
      if (betsMap[key]) {{
        betsMap[key].stake = hasCustom ? parsed : defStake;
        betsMap[key].custom_stake = hasCustom;
        savePlayedBetsMap(betsMap);
        try {{ localStorage.setItem(key, JSON.stringify(betsMap[key])); }} catch (_) {{}}
        updateLiveTrackerUI();
        scheduleSelectedBetsGitHubSync();
      }}
    }}

    function updateLiveTrackerUI() {{
      const betsMap = loadPlayedBetsMap();
      const isEntryOfficial = b => (b.official !== undefined ? Boolean(b.official) : (b.tier === "strong" || b.tier === "neutral" || !b.tier));
      const played = Object.values(betsMap).filter(b => b && b.checked && isEntryOfficial(b));
      const funCount = Object.values(betsMap).filter(b => b && b.checked && !isEntryOfficial(b)).length;
      let totalBets = played.length;
      let resolvedBets = 0;
      let wins = 0;
      let resolvedStake = 0.0;
      let totalStake = 0.0;
      let totalReturn = 0.0;

      for (const b of played) {{
        const stake = Number(b.stake || defaultStakeForTier(b.tier || "neutral")) || 2.0;
        totalStake += stake;
        const raceKey = `${{b.date}}_${{b.track}}_L${{b.race_number}}`;
        const out = runtimeSettledOutcomes[raceKey];
        if (!out || !Array.isArray(out.top2_pair) || out.top2_pair.length < 2) continue;
        resolvedBets += 1;
        resolvedStake += stake;
        const winPairStr = `${{Math.min(out.top2_pair[0], out.top2_pair[1])}}-${{Math.max(out.top2_pair[0], out.top2_pair[1])}}`;
        if (String(b.pair) === winPairStr && Number(out.kaksari_payout || 0) > 0) {{
          wins += 1;
          totalReturn += stake * Number(out.kaksari_payout);
        }}
      }}

      const hitPct = resolvedBets > 0 ? (wins / resolvedBets * 100.0) : 0.0;
      const roiPct = resolvedStake > 0 ? ((totalReturn - resolvedStake) / resolvedStake * 100.0) : null;
      const netEur = totalReturn - resolvedStake;
      const sumEl = document.getElementById("user-bets-summary");
      const stkEl = document.getElementById("user-bets-stake");
      const roiEl = document.getElementById("user-bets-roi");
      if (sumEl) {{
        const funNote = funCount > 0 ? ` · 🎲 Hupivedot (ei tilastoissa): ${{funCount}}` : "";
        sumEl.innerHTML = `Rastitetut viralliset parit: <strong>${{totalBets}}</strong> (ratkaistu ${{resolvedBets}}) · Osumat: <strong>${{wins}}</strong> (${{hitPct.toFixed(1)}} %)${{funNote}}`;
      }}
      if (stkEl) {{
        stkEl.innerHTML = `Panos yht: <strong>${{formatEurPlain(totalStake)}}</strong> (ratkaistu ${{formatEurPlain(resolvedStake)}}) · Palautus: <strong>${{formatEurPlain(totalReturn)}}</strong>`;
      }}
      if (roiEl) {{
        if (roiPct === null) {{
          roiEl.className = "tracker-roi neu";
          roiEl.innerHTML = `Toteutunut ROI: <strong>–</strong> · Nettotulos: <strong>0,00 €</strong>`;
        }} else {{
          roiEl.className = `tracker-roi ${{roiPct >= 0 ? "pos" : "neg"}}`;
          roiEl.innerHTML = `Toteutunut ROI: <strong>${{roiPct >= 0 ? "+" : ""}}${{roiPct.toFixed(1)}} %</strong> · Nettotulos: <strong>${{formatEurSigned(netEur)}}</strong>`;
        }}
      }}
    }}

    async function refreshSettledOutcomesForTracker() {{
      try {{
        const resp = await fetch("./predictions_history.json?t=" + Date.now(), {{ cache: "no-store" }});
        if (resp.ok) {{
          const hist = await resp.json();
          for (const c of hist.cards || []) {{
            for (const r of c.races || []) {{
              if (r.outcome && Array.isArray(r.outcome.top2_pair)) {{
                runtimeSettledOutcomes[`${{c.date_str}}_${{c.track_name}}_L${{r.race_number}}`] = r.outcome;
              }}
            }}
          }}
        }}
      }} catch (_) {{}}

      // Jos käyttäjällä on rastitettuja vetoja tämän päivän juuri päättyneisiin lähtöihin, haetaan virallinen Kaksari-tulos
      const betsMap = loadPlayedBetsMap();
      const neededRaces = new Set(
        Object.values(betsMap)
          .filter(b => b && b.checked && b.date === RAVI_CONFIG.date_str && b.track === RAVI_CONFIG.track_name)
          .map(b => String(b.race_number))
      );
      const racesMeta = RAVI_CONFIG.races_meta || {{}};
      for (const rkey of neededRaces) {{
        const rk = `${{RAVI_CONFIG.date_str}}_${{RAVI_CONFIG.track_name}}_L${{rkey}}`;
        if (runtimeSettledOutcomes[rk]) continue;
        const meta = racesMeta[rkey];
        if (!meta || !isRaceFinished(rkey) || !meta.race_id) continue;
        try {{
          const resData = await fetchJsonWithCorsFallback(`https://www.veikkaus.fi/api/toto-info/v1/race/${{meta.race_id}}/results`);
          let p1 = null, p2 = null;
          for (const it of resData.results || []) {{
            if (it.position === 1) p1 = Number(it.startNumber);
            if (it.position === 2) p2 = Number(it.startNumber);
          }}
          if (p1 && p2 && meta.kaksari_pool_id) {{
            const kData = await fetchJsonWithCorsFallback(`https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.kaksari_pool_id}}/results`);
            let payout = 0;
            for (const it of kData.results || []) {{
              if (it.refund) continue;
              const rawP = it.probableOdds ?? it.probable;
              if (rawP && Number(rawP) > 0) {{
                payout = Number(rawP) >= 100 ? Number(rawP) / 100.0 : Number(rawP);
                break;
              }}
            }}
            runtimeSettledOutcomes[rk] = {{ top2_pair: [Math.min(p1, p2), Math.max(p1, p2)], kaksari_payout: payout }};
          }}
        }} catch (_) {{}}
      }}
      updateLiveTrackerUI();
    }}

    async function exportPlayedBetsJson() {{
      const betsMap = loadPlayedBetsMap();
      const jsonStr = JSON.stringify(betsMap, null, 2);
      const statusEl = document.getElementById("export-bets-status");
      try {{
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          await navigator.clipboard.writeText(jsonStr);
          if (statusEl) statusEl.textContent = "Kopioitu leikepöydälle!";
          return;
        }}
      }} catch (_) {{}}
      const blob = new Blob([jsonStr], {{ type: "application/json" }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `ravi_pelatut_${{RAVI_CONFIG.date_str}}.json`;
      a.click();
      URL.revokeObjectURL(url);
      if (statusEl) statusEl.textContent = "Tallennettu JSON-tiedostona.";
    }}

    const FINISHED_STATUSES = new Set(["OFFICIAL", "FINISHED", "CLOSED", "RESULTS", "CANCELLED"]);
    const globalRunnerData = {{}};
    const globalKaksariByRace = {{}};
    const totoPoolCache = {{}};
    const openingMap = {{}};
    let openingLoaded = false;

    function formatHelsinkiTime(rawStartTime) {{
      if (!rawStartTime) return null;
      const ms = Number(rawStartTime);
      if (!Number.isNaN(ms) && ms > 1000000000) {{
        const ts = ms > 10000000000 ? ms : ms * 1000;
        try {{
          return new Intl.DateTimeFormat("fi-FI", {{
            timeZone: "Europe/Helsinki",
            hour: "2-digit",
            minute: "2-digit"
          }}).format(new Date(ts)).replace(".", ":");
        }} catch (_) {{
          const d = new Date(ts);
          return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
        }}
      }}
      const s = String(rawStartTime);
      if (s.includes("T")) return s.split("T")[1].slice(0, 5);
      return s.slice(-5);
    }}

    function updateRaceStartTimeDisplay(raceNum, newStartTimeRaw) {{
      const sec = document.getElementById(`race-${{raceNum}}`);
      if (!sec) return;
      const formatted = formatHelsinkiTime(newStartTimeRaw);
      if (!formatted) return;
      const timeEl = sec.querySelector(".race-start-time");
      if (!timeEl) return;
      const initial = timeEl.dataset.initialTime || "";
      if (initial && formatted !== initial) {{
        timeEl.textContent = `klo ${{formatted}} (siirretty, alk. ${{initial}})`;
        timeEl.style.color = "#b45309";
        timeEl.style.fontWeight = "700";
      }} else {{
        timeEl.textContent = `klo ${{formatted}}`;
      }}
    }}

    function isRaceFinished(raceNum) {{
      const meta = (RAVI_CONFIG.races_meta || {{}})[String(raceNum)] || {{}};
      const sec = document.getElementById(`race-${{raceNum}}`);
      const status = String(meta.status || sec?.dataset.status || "OPEN").toUpperCase();
      // Tarkistetaan AINOASTAAN Veikkauksen virallinen lähdön/pelikohteen tila – ei koskaan kellonaikaa!
      return FINISHED_STATUSES.has(status);
    }}

    function markRaceFinished(raceNum) {{
      const sec = document.getElementById(`race-${{raceNum}}`);
      if (!sec) return;
      sec.classList.add("race-finished");
      sec.dataset.status = "FINISHED";
      const headerDiv = sec.querySelector(".race-header > div");
      if (headerDiv) {{
        let pill = headerDiv.querySelector(".race-status-pill.finished");
        if (!pill) {{
          pill = document.createElement("span");
          pill.className = "race-status-pill finished";
          pill.textContent = "Ajettu";
          const h2 = headerDiv.querySelector("h2");
          if (h2) headerDiv.insertBefore(pill, h2);
          else headerDiv.appendChild(pill);
        }}
      }}
      const btn = sec.querySelector(".race-refresh-btn");
      if (btn) btn.remove();
      const state = loadHiddenRacesState();
      if (state.hideFinished) {{
        setRaceCollapsedState(raceNum, true, false);
        state.collapsed[String(raceNum)] = true;
        saveHiddenRacesState(state);
      }}
      updateToggleFinishedButtonUI();
    }}

    function hiddenRacesStorageKey() {{
      const d = String(RAVI_CONFIG.date_str || "");
      const t = String(RAVI_CONFIG.track_name || "").trim();
      return `ravi_hidden_races_${{d}}_${{t}}`;
    }}

    function loadHiddenRacesState() {{
      try {{
        const raw = localStorage.getItem(hiddenRacesStorageKey());
        if (raw) {{
          const obj = JSON.parse(raw);
          if (obj && typeof obj === "object") {{
            return {{
              hideFinished: Boolean(obj.hideFinished),
              collapsed: (obj.collapsed && typeof obj.collapsed === "object") ? obj.collapsed : {{}}
            }};
          }}
        }}
      }} catch (_) {{}}
      return {{ hideFinished: false, collapsed: {{}} }};
    }}

    function saveHiddenRacesState(state) {{
      try {{
        localStorage.setItem(hiddenRacesStorageKey(), JSON.stringify({{
          hideFinished: Boolean(state?.hideFinished),
          collapsed: state?.collapsed || {{}}
        }}));
      }} catch (_) {{}}
    }}

    function isRaceDoneOrHasResult(raceNum) {{
      if (isRaceFinished(raceNum)) return true;
      const sec = document.getElementById(`race-${{raceNum}}`);
      if (sec && sec.classList.contains("race-finished")) return true;
      const rk = `${{RAVI_CONFIG.date_str}}_${{RAVI_CONFIG.track_name}}_L${{raceNum}}`;
      const out = runtimeSettledOutcomes[rk];
      if (out && Array.isArray(out.top2_pair) && out.top2_pair.length >= 2) return true;
      return false;
    }}

    function setRaceCollapsedState(raceNum, collapsed, persist = true) {{
      const rkey = String(raceNum);
      const sec = document.getElementById(`race-${{rkey}}`);
      const btn = document.getElementById(`race-toggle-${{rkey}}`);
      if (sec) {{
        sec.classList.toggle("is-collapsed", Boolean(collapsed));
      }}
      if (btn) {{
        btn.textContent = collapsed ? "Näytä" : "Piilota";
        btn.setAttribute("aria-expanded", String(!collapsed));
      }}
      const navPill = document.querySelector(`.nav-pill[href="#race-${{rkey}}"]`);
      if (navPill) {{
        navPill.classList.toggle("is-dimmed", Boolean(collapsed));
      }}
      if (persist) {{
        const state = loadHiddenRacesState();
        if (collapsed) state.collapsed[rkey] = true;
        else delete state.collapsed[rkey];
        saveHiddenRacesState(state);
        updateToggleFinishedButtonUI();
      }}
    }}

    function toggleRaceCollapsed(raceNum) {{
      const sec = document.getElementById(`race-${{raceNum}}`);
      const nextCollapsed = !(sec && sec.classList.contains("is-collapsed"));
      setRaceCollapsedState(raceNum, nextCollapsed, true);
    }}

    function updateToggleFinishedButtonUI() {{
      const btn = document.getElementById("toggle-finished-btn");
      if (!btn) return;
      const state = loadHiddenRacesState();
      const finishedNums = Array.from(document.querySelectorAll(".race-section[data-race]"))
        .map(el => el.dataset.race)
        .filter(rn => rn && isRaceDoneOrHasResult(rn));
      const allFinishedCollapsed = finishedNums.length > 0 && finishedNums.every(rn => {{
        const s = document.getElementById(`race-${{rn}}`);
        return Boolean(s && s.classList.contains("is-collapsed"));
      }});
      const showExpand = Boolean(state.hideFinished || allFinishedCollapsed);
      btn.textContent = showExpand ? "Näytä kaikki lähdöt" : "Piilota ajetut lähdöt";
      btn.classList.toggle("is-active", showExpand);
    }}

    function toggleAllFinishedRaces() {{
      const btn = document.getElementById("toggle-finished-btn");
      const statusEl = document.getElementById("refresh-status");
      const state = loadHiddenRacesState();
      const allRaceEls = Array.from(document.querySelectorAll(".race-section[data-race]"));
      const finishedNums = allRaceEls
        .map(el => el.dataset.race)
        .filter(rn => rn && isRaceDoneOrHasResult(rn));
      const isShowingAllTrigger = Boolean(btn && btn.classList.contains("is-active"));

      if (isShowingAllTrigger) {{
        state.hideFinished = false;
        state.collapsed = {{}};
        for (const el of allRaceEls) {{
          setRaceCollapsedState(el.dataset.race, false, false);
        }}
        saveHiddenRacesState(state);
        updateToggleFinishedButtonUI();
      }} else {{
        state.hideFinished = true;
        for (const rn of finishedNums) {{
          state.collapsed[String(rn)] = true;
          setRaceCollapsedState(rn, true, false);
        }}
        saveHiddenRacesState(state);
        updateToggleFinishedButtonUI();
        if (finishedNums.length === 0 && statusEl) {{
          statusEl.className = "refresh-status warn";
          statusEl.textContent = "Ei vielä ajettuja lähtöjä – ne piilotetaan automaattisesti valmistuttuaan.";
        }}
      }}
    }}

    function applySavedRaceVisibility() {{
      const state = loadHiddenRacesState();
      const allRaceEls = Array.from(document.querySelectorAll(".race-section[data-race]"));
      let changed = false;
      for (const el of allRaceEls) {{
        const rn = String(el.dataset.race || "");
        if (!rn) continue;
        let shouldCollapse = Boolean(state.collapsed[rn]);
        if (state.hideFinished && isRaceDoneOrHasResult(rn)) {{
          shouldCollapse = true;
          if (!state.collapsed[rn]) {{
            state.collapsed[rn] = true;
            changed = true;
          }}
        }}
        setRaceCollapsedState(rn, shouldCollapse, false);
      }}
      if (changed) saveHiddenRacesState(state);
      updateToggleFinishedButtonUI();
    }}

    async function ensureOpeningOddsLoaded() {{
      if (openingLoaded) return;
      openingLoaded = true;
      try {{
        const openResp = await fetch("./opening_odds.json?t=" + Date.now(), {{ cache: "no-store" }});
        if (openResp.ok) {{
          const openJson = await openResp.json();
          if (openJson.date_str === RAVI_CONFIG.date_str) {{
            Object.assign(openingMap, openJson.races || {{}});
          }}
        }}
      }} catch (_) {{}}
    }}

    function extractJackpotEurFromPool(poolObj) {{
      if (!poolObj || typeof poolObj !== "object") return 0.0;
      if (poolObj.toto_jackpot_eur !== undefined && Number(poolObj.toto_jackpot_eur) > 0) {{
        return Math.round(Number(poolObj.toto_jackpot_eur) * 100) / 100;
      }}
      if (poolObj.jackpot_eur !== undefined && Number(poolObj.jackpot_eur) > 0) {{
        return Math.round(Number(poolObj.jackpot_eur) * 100) / 100;
      }}
      for (const k of ["jackpot", "bonusAmount", "extraAmount", "jackpotAmount", "carryOverAmount"]) {{
        const v = Number(poolObj[k] || 0);
        if (v > 0) return Math.round(v) / 100.0;
      }}
      return 0.0;
    }}

    function updatePoolJackpotMeta(poolId, jpEur, hasJp) {{
      if (!poolId) return;
      const effJp = Number(jpEur || 0);
      const effHas = Boolean(hasJp || effJp > 0);
      if (!effHas) return;
      for (const tp of RAVI_CONFIG.toto_pools || []) {{
        if (String(tp.pool_id) === String(poolId)) {{
          tp.has_jackpot = true;
          tp.jackpot_eur = Math.max(Number(tp.jackpot_eur || 0), effJp);
        }}
      }}
    }}

    async function ensurePoolIdsDiscovered() {{
      const racesMeta = RAVI_CONFIG.races_meta || {{}};
      const missingPools = Object.values(racesMeta).some(m => !m.win_pool_id || !m.kaksari_pool_id);
      if (!RAVI_CONFIG.card_id || !missingPools) return;
      try {{
        const cardPools = await fetchJsonWithCorsFallback(
          `https://www.veikkaus.fi/api/toto-info/v1/card/${{RAVI_CONFIG.card_id}}/pools`
        );
        const tLabel = {{ T76: "Toto76", T75: "Toto75", T65: "Toto65", T5: "Toto5", T4: "Toto4" }};
        const priority = {{ T76: 5, T75: 4, T65: 3, T5: 2, T4: 1 }};
        for (const p of cardPools.collection || []) {{
          const pt = String(p.poolType || "").toUpperCase();
          const bts = (p.betTypes || []).map(x => String(x).toUpperCase());
          const pid = p.poolId;
          if (!pid) continue;
          const jpEur = extractJackpotEurFromPool(p);
          if (jpEur > 0) updatePoolJackpotMeta(pid, jpEur, true);
          for (const rr of p.races || []) {{
            const rkey = String(rr.raceNumber || "");
            if (!rkey || !racesMeta[rkey]) continue;
            if (pt === "VOI" || pt === "WIN" || bts.includes("WIN") || bts.includes("VOI")) {{
              racesMeta[rkey].win_pool_id = pid;
            }}
            if (pt === "KAK" || pt === "QUINELLA" || pt === "QUI" || bts.includes("KAK") || bts.includes("QUINELLA") || String(p.poolName || "").trim().toLowerCase() === "kaksari") {{
              racesMeta[rkey].kaksari_pool_id = pid;
            }}
            if (tLabel[pt]) {{
              const curPri = racesMeta[rkey]._toto_pri || 0;
              if (priority[pt] >= curPri) {{
                racesMeta[rkey]._toto_pri = priority[pt];
                racesMeta[rkey].toto_pool_id = pid;
                racesMeta[rkey].toto_pool_name = tLabel[pt];
                if (jpEur > 0) {{
                  racesMeta[rkey].has_jackpot = true;
                  racesMeta[rkey].jackpot_eur = jpEur;
                }}
              }}
            }}
          }}
        }}
      }} catch (_) {{}}
    }}

    function updateVGameSystem() {{
      const panel = document.getElementById("v-system-panel");
      if (!panel) return;
      const pools = RAVI_CONFIG.toto_pools || [];
      if (!pools.length) {{
        panel.hidden = true;
        return;
      }}
      const prio = {{ Toto75: 5, Toto76: 4, Toto65: 3, Toto5: 2, Toto4: 1 }};
      const primaryPool = [...pools].sort((a, b) => (
        ((prio[b.pool_name] || 0) - (prio[a.pool_name] || 0)) || ((b.races || []).length - (a.races || []).length)
      ))[0];
      if (!primaryPool || !(primaryPool.races || []).length) return;

      const legRaces = [...primaryPool.races].sort((a, b) => a - b);
      const pNameUp = String(primaryPool.pool_name || "").toUpperCase();
      const isT75Pool = (pNameUp === "TOTO75" || pNameUp === "T75");
      const isT76Pool = (pNameUp === "TOTO76" || pNameUp === "T76");
      const isT65Pool = (pNameUp === "TOTO65" || pNameUp === "T65");
      const rowPrice = (isT75Pool || isT76Pool) ? 0.05 : 0.10;
      const maxTotalRows = isT75Pool ? 400 : (isT76Pool ? 240 : (isT65Pool ? 150 : 120));
      const targetMinRows = isT75Pool ? 300 : 0;
      const maxBankers = legRaces.length <= 4 ? 1 : 2;
      const bankerCandidates = [];
      const pillarCandidates = [];
      const ideaCandidates = [];
      const overbetCandidates = [];
      const activeByRace = {{}};

      for (const rn of legRaces) {{
        const cards = Array.from(document.querySelectorAll(`.horse-card[data-race="${{rn}}"][data-runner]`));
        const active = [];
        for (const c of cards) {{
          if (c.classList.contains("scratched")) continue;
          const forecast = parseFloat(c.dataset.forecast || "0");
          if (forecast <= 0) continue;
          const vPct = parseFloat(c.dataset.vPct || c.dataset.marketPct || "0");
          const edge = forecast - vPct;
          const isVolt = c.dataset.startMethod === "volt";
          const gRate = parseFloat(c.dataset.gallopRate || "0");
          const isBanker = isVolt
            ? (forecast >= 40.0 && forecast >= vPct * 0.90 && gRate === 0.0)
            : (forecast >= 35.0 && forecast >= vPct * 0.90);
          const isOverbet = vPct >= 40.0 && (vPct - forecast) >= 12.0;
          const isIdea = vPct > 0.0 && forecast >= 15.0 && forecast >= vPct * 1.60;
          const nameEl = c.querySelector(".col-name");
          const obj = {{
            raceNum: rn,
            num: parseInt(c.dataset.runner, 10),
            name: nameEl ? nameEl.textContent.trim() : `#${{c.dataset.runner}}`,
            forecast,
            vPct,
            isBanker,
            isOverbet,
            isIdea,
          }};
          active.push(obj);
          if (isBanker) bankerCandidates.push({{ score: forecast + Math.max(0, edge) * 0.4, h: obj }});
          else if (!isOverbet && forecast >= 24.0 && edge > 0.0) pillarCandidates.push({{ score: edge + forecast * 0.25, h: obj }});
          if (isIdea) ideaCandidates.push({{ score: (forecast / Math.max(0.5, vPct)) * 10 + edge, h: obj }});
          if (isOverbet) overbetCandidates.push({{ score: vPct - forecast, h: obj }});
        }}
        activeByRace[rn] = active;
      }}

      bankerCandidates.sort((a, b) => b.score - a.score);
      const bankerMap = {{}};
      for (const bc of bankerCandidates) {{
        if (!bankerMap[bc.h.raceNum]) {{
          bankerMap[bc.h.raceNum] = bc.h;
          if (Object.keys(bankerMap).length >= maxBankers) break;
        }}
      }}

      const pillarMap = {{}};
      if (Object.keys(bankerMap).length === 0) {{
        if (!pillarCandidates.length) {{
          for (const rn of legRaces) {{
            for (const h of activeByRace[rn] || []) {{
              if (!h.isOverbet && h.forecast >= 24.0) {{
                pillarCandidates.push({{ score: (h.forecast - h.vPct) + h.forecast * 0.25, h }});
              }}
            }}
          }}
        }}
        pillarCandidates.sort((a, b) => b.score - a.score);
        if (pillarCandidates.length) {{
          pillarMap[pillarCandidates[0].h.raceNum] = pillarCandidates[0].h;
        }}
      }}

      const legModels = [];
      for (let idx = 0; idx < legRaces.length; idx++) {{
        const rn = legRaces[idx];
        const active = activeByRace[rn] || [];
        if (!active.length) continue;
        if (bankerMap[rn]) {{
          legModels.push({{ idx, rn, picked: [bankerMap[rn]], isBanker: true, isPillar: false }});
          continue;
        }}
        if (pillarMap[rn]) {{
          const ph = pillarMap[rn];
          const rest = active.filter(h => h.num !== ph.num).sort((a, b) => b.forecast - a.forecast);
          const pLimit = (ph.forecast >= 29.0 || legRaces.length >= 6 || !rest.length) ? 1 : 2;
          const pickedP = pLimit === 2 ? [ph, rest[0]] : [ph];
          legModels.push({{ idx, rn, picked: pickedP, isBanker: false, isPillar: true }});
          continue;
        }}
        const scored = active.map(h => ({{
          pri: h.forecast + (h.isIdea ? 8.0 : 0.0) - (h.isOverbet ? 10.0 : 0.0),
          h
        }})).sort((a, b) => b.pri - a.pri);
        const picked = [];
        let cum = 0;
        for (const item of scored) {{
          picked.push(item.h);
          cum += item.h.forecast;
          if (picked.length >= 2 && (cum >= 78.0 || picked.length >= 4)) break;
        }}
        if (picked.length < 2 && scored.length >= 2) {{
          picked.length = 0;
          picked.push(scored[0].h, scored[1].h);
        }}
        legModels.push({{ idx, rn, picked, isBanker: false, isPillar: false }});
      }}

      while (legModels.length && legModels.reduce((acc, m) => acc * Math.max(1, m.picked.length), 1) > maxTotalRows) {{
        let trimTarget = null;
        let minLastPct = Infinity;
        for (const m of legModels) {{
          const minLen = (m.isBanker || m.isPillar) ? 1 : 2;
          if (m.picked.length <= minLen) continue;
          const lastPct = m.picked[m.picked.length - 1].forecast;
          if (lastPct < minLastPct) {{
            minLastPct = lastPct;
            trimTarget = m;
          }}
        }}
        if (!trimTarget) break;
        trimTarget.picked.pop();
      }}

      // Toto75-budjetin täyttö (15,00 – 20,00 € = 300 – 400 riviä 0,05 € rivihinnalla)
      const addedValueByRace = {{}};
      if (isT75Pool && targetMinRows > 0 && legModels.length) {{
        const trueBankerCount = Object.keys(bankerMap).length;
        const pickBestExtra = (allowSingleAnchor) => {{
          const curRows = legModels.reduce((acc, m) => acc * Math.max(1, m.picked.length), 1);
          let best = null;
          for (const m of legModels) {{
            if (m.picked.length >= 6) continue;
            if (m.isBanker || m.isPillar) {{
              if (!allowSingleAnchor || (m.isBanker && trueBankerCount >= 2)) continue;
            }}
            const curLen = Math.max(1, m.picked.length);
            const newRows = Math.floor(curRows / curLen) * (curLen + 1);
            if (newRows > maxTotalRows) continue;
            const usedNums = new Set(m.picked.map(x => x.num));
            for (const h of (activeByRace[m.rn] || [])) {{
              if (usedNums.has(h.num) || h.isOverbet) continue;
              if (h.forecast < 9.0 || h.forecast <= h.vPct) continue;
              const evRatio = h.forecast / Math.max(0.5, h.vPct);
              const edge = h.forecast - h.vPct;
              if (
                !best ||
                evRatio > best.evRatio + 1e-9 ||
                (Math.abs(evRatio - best.evRatio) <= 1e-9 && (edge > best.edge + 1e-9 || (Math.abs(edge - best.edge) <= 1e-9 && h.forecast > best.h.forecast)))
              ) {{
                best = {{ m, h, evRatio, edge }};
              }}
            }}
          }}
          return best;
        }};
        while (legModels.reduce((acc, m) => acc * Math.max(1, m.picked.length), 1) < targetMinRows) {{
          let chosen = pickBestExtra(false);
          if (!chosen && trueBankerCount <= 1) chosen = pickBestExtra(true);
          if (!chosen) break;
          chosen.m.picked.push(chosen.h);
          if (!addedValueByRace[chosen.m.rn]) addedValueByRace[chosen.m.rn] = new Set();
          addedValueByRace[chosen.m.rn].add(chosen.h.num);
        }}
      }}

      let totalRows = 1;
      const legsHtml = legModels.map(m => {{
        const sortedP = [...m.picked].sort((a, b) => a.num - b.num);
        totalRows *= Math.max(1, sortedP.length);
        const addedSet = addedValueByRace[m.rn] || new Set();
        const labels = sortedP.map(h => {{
          let tag = "";
          if (addedSet.has(h.num)) tag = (h.isIdea ? " 💎" : "") + " +Haastaja (arvo)";
          else if (m.isBanker && bankerMap[m.rn] && h.num === bankerMap[m.rn].num) tag = " 🔒";
          else if (m.isPillar && pillarMap[m.rn] && h.num === pillarMap[m.rn].num) tag = " 🔑";
          else if (h.isIdea) tag = " 💎";
          else if (h.isOverbet) tag = " ⚠️";
          return `#${{h.num}} ${{escHtml(h.name)}}${{tag}}`;
        }});
        const isSingleAnchor = (m.isBanker || m.isPillar) && sortedP.length === 1;
        const cls = isSingleAnchor ? "v-leg-card is-banker" : "v-leg-card";
        const cntTxt = isSingleAnchor ? (m.isBanker ? "VARMA" : "TUKIPILARI") : `${{sortedP.length}} merkkiä`;
        return (
          `<div class="${{cls}}">` +
          `<div class="v-leg-head"><span>Kohde ${{m.idx + 1}} (L${{m.rn}})</span><span class="v-leg-cnt">${{cntTxt}}</span></div>` +
          `<div class="v-leg-picks">${{labels.join(", ")}}</div></div>`
        );
      }}).join("");

      const rowsEl = document.getElementById("v-system-rows");
      const subEl = document.getElementById("v-system-sub");
      const hlEl = document.getElementById("v-system-highlights");
      const legsEl = document.getElementById("v-system-legs");
      const t75El = document.getElementById("v-system-t75-tip");
      const costStr = (totalRows * rowPrice).toFixed(2).replace(".", ",");
      if (rowsEl) rowsEl.textContent = `Kokonaisrivimäärä: ${{totalRows}} riviä (${{costStr}} €)`;
      if (subEl) {{
        subEl.textContent = isT75Pool
          ? "1–2 varmaa/tukipilaria + alipelatut arvo-haastajat (tavoite 15,00–20,00 € / 300–400 riviä)"
          : (isT65Pool
            ? "1–2 varmaa/tukipilaria + 2–4 merkkiä (max 150 riviä / ~10–15 €)"
            : "1–2 varmaa/tukipilaria + 2–4 merkkiä (max 120 riviä / ~6–12 €)");
      }}
      if (legsEl) legsEl.innerHTML = legsHtml;
      if (t75El) {{
        const pUpper = String(primaryPool.pool_name || "").toUpperCase();
        const isT75 = (pUpper === "TOTO75" || pUpper === "T75");
        const isT65 = (pUpper === "TOTO65" || pUpper === "T65");
        const racesMetaMap = RAVI_CONFIG.races_meta || {{}};
        const hasJackpot = Boolean(
          primaryPool.has_jackpot ||
          Number(primaryPool.jackpot_eur || 0) > 0 ||
          legRaces.some(rn => {{
            const rm = racesMetaMap[String(rn)];
            return Boolean(rm && (rm.has_jackpot || Number(rm.jackpot_eur || 0) > 0));
          }})
        );
        const jpEur = Math.max(
          Number(primaryPool.jackpot_eur || 0),
          ...legRaces.map(rn => Number((racesMetaMap[String(rn)] || {{}}).jackpot_eur || 0))
        );
        const jpStr = jpEur > 0 ? ` (${{Math.round(jpEur).toLocaleString("fi-FI")}} €)` : "";

        if ((isT75 || isT65) && legRaces.length) {{
          const top1Pcts = legRaces.map(rn => Math.max(0, ...(activeByRace[rn] || []).map(h => h.forecast)));
          const avgTop1 = top1Pcts.reduce((s, v) => s + v, 0) / top1Pcts.length;
          const bankerLegCnt = legRaces.filter(rn => (activeByRace[rn] || []).some(h => h.isBanker)).length;
          const weakFavLegs = legRaces.filter(rn => {{
            const arr = activeByRace[rn] || [];
            const maxF = Math.max(0, ...arr.map(h => h.forecast));
            const maxM = Math.max(0, ...arr.map(h => h.vPct));
            return maxF < 20.0 || maxM < 15.0;
          }}).length;
          const isExtremeUpset = (bankerLegCnt === 0) && (weakFavLegs >= 2) && (avgTop1 < 26.0);
          const pTag = isT75 ? "T75" : "T65";

          if (hasJackpot) {{
            t75El.hidden = false;
            if (!isExtremeUpset) {{
              t75El.className = "t75-tip-banner t75-only7";
              const topModeLbl = isT75 ? "Vain 7 oikein (2,5x)" : "Vain ylin voittoluokka (2,5x)";
              t75El.textContent = `💡 ${{pTag}} JACKPOT${{jpStr}}: ${{topModeLbl}} – Jackpot maksetaan kokonaisuudessaan ylimpään voittoluokkaan – 2,5x-kerroin maksimoi jackpot-osuuden`;
            }} else {{
              t75El.className = "t75-tip-banner t75-all";
              t75El.textContent = `💡 ${{pTag}} JACKPOT${{jpStr}}, poikkeuksellisen vaikea yllätyskierros (0 varmaa): Pelaa KAIKKI VOITTOLUOKAT (7-6-5) – 6 oikein -tuloksetkin maksavat merkittävästi`;
            }}
          }} else if (isT75) {{
            t75El.hidden = false;
            if (bankerLegCnt >= 2 || avgTop1 >= 34.0) {{
              t75El.className = "t75-tip-banner t75-only7";
              t75El.textContent = "💡 T75-vinkki: Valitse VAIN 7 OIKEIN (2,5x voitto) – suosikkipainotteinen kierros";
            }} else {{
              t75El.className = "t75-tip-banner t75-all";
              t75El.textContent = "💡 T75-vinkki: Pelaa KAIKKI VOITTOLUOKAT (7, 6 ja 5 oikein) – alavoitot suojaavat yllätyskierroksella";
            }}
          }} else {{
            t75El.hidden = true;
          }}
        }} else {{
          t75El.hidden = true;
        }}
      }}
      if (hlEl) {{
        ideaCandidates.sort((a, b) => b.score - a.score);
        overbetCandidates.sort((a, b) => b.score - a.score);
        const chips = [];
        if (bankerCandidates.length) {{
          const bh = bankerCandidates[0].h;
          chips.push(`<span class="v-hl-chip v-hl-banker">🔒 Paras varma: L${{bh.raceNum}} #${{bh.num}} ${{escHtml(bh.name)}} (${{bh.forecast.toFixed(0)}}% vs ${{bh.vPct.toFixed(0)}}%)</span>`);
        }} else if (pillarCandidates.length) {{
          const ph = pillarCandidates[0].h;
          chips.push(`<span class="v-hl-chip v-hl-banker">🔑 Tukipilari / Ideavarma: L${{ph.raceNum}} #${{ph.num}} ${{escHtml(ph.name)}} (${{ph.forecast.toFixed(0)}}% vs ${{ph.vPct.toFixed(0)}}%)</span>`);
        }}
        if (ideaCandidates.length) {{
          const ih = ideaCandidates[0].h;
          chips.push(`<span class="v-hl-chip v-hl-idea">💎 Ideamerkki: L${{ih.raceNum}} #${{ih.num}} ${{escHtml(ih.name)}} (${{ih.forecast.toFixed(0)}}% vs ${{ih.vPct.toFixed(0)}}%)</span>`);
        }}
        if (overbetCandidates.length) {{
          const oh = overbetCandidates[0].h;
          chips.push(`<span class="v-hl-chip v-hl-over">⚠️ Ylipelattu: L${{oh.raceNum}} #${{oh.num}} ${{escHtml(oh.name)}} (pel. ${{oh.vPct.toFixed(0)}}% vs enn. ${{oh.forecast.toFixed(0)}}%)</span>`);
        }}
        hlEl.innerHTML = chips.join("");
      }}
    }}

    function updateUpsetCounter() {{
      let upsetCount = 0;
      document.querySelectorAll(".horse-card.is-upset:not(.scratched)").forEach(() => {{
        upsetCount += 1;
      }});
      const pill = document.getElementById("upset-summary-pill");
      if (pill) pill.textContent = `Yllättäjiä: ${{upsetCount}}`;
    }}

    function setRaceUpdatedTimestamp(raceNum, state = "live", labelOverride = "", targetId = "", titleTooltip = "") {{
      const timeStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
      const text = labelOverride || (
        state === "error"
          ? `Päivitysvirhe (${{timeStr}})`
          : state === "finished"
            ? `Ajettu (${{timeStr}})`
            : state === "waiting"
              ? `Odottaa kertoimia (${{timeStr}})`
              : state === "cache"
                ? `Välimuisti (${{timeStr}})`
                : `Kertoimet päivitetty ${{timeStr}}`
      );
      const clsState = state === "error"
        ? "is-err"
        : (state === "finished"
          ? "is-warn"
          : ((state === "cache" || state === "waiting") ? "is-warn" : "is-fresh"));
      const targets = targetId ? [targetId] : [`race-ts-${{raceNum}}`, `kaksari-ts-${{raceNum}}`];
      for (const id of targets) {{
        const el = document.getElementById(id);
        if (!el) continue;
        el.classList.remove("is-fresh", "is-warn", "is-err");
        el.classList.add(clsState);
        el.textContent = text;
        if (titleTooltip) el.title = titleTooltip;
        else el.removeAttribute("title");
      }}
    }}

    let cachedOddsJsonPromise = null;

    function getSnapshotAgeMs(cached) {{
      if (!cached || typeof cached !== "object") return Infinity;
      const epochMs = Number(cached.updated_epoch_ms || 0);
      if (epochMs > 1000000000000) {{
        return Math.max(0, Date.now() - epochMs);
      }}
      if (cached.updated_iso) {{
        const pIso = Date.parse(cached.updated_iso);
        if (!Number.isNaN(pIso)) return Math.max(0, Date.now() - pIso);
      }}
      if (cached.updated_at) {{
        const s = String(cached.updated_at).trim().replace(" ", "T");
        const pLocal = Date.parse(s);
        if (!Number.isNaN(pLocal)) return Math.max(0, Date.now() - pLocal);
      }}
      return Infinity;
    }}

    function isSnapshotFresh(cached, maxAgeMs = 10 * 60 * 1000) {{
      if (!cached || !cached.races) return false;
      if (RAVI_CONFIG.date_str && cached.date_str && cached.date_str !== RAVI_CONFIG.date_str) return false;
      if (RAVI_CONFIG.card_id && cached.card_id && Number(cached.card_id) !== Number(RAVI_CONFIG.card_id)) return false;
      return getSnapshotAgeMs(cached) <= maxAgeMs;
    }}

    async function loadCachedOddsJson(forceReload = false) {{
      if (forceReload || !cachedOddsJsonPromise) {{
        cachedOddsJsonPromise = (async () => {{
          const urls = [
            RAVI_CONFIG.toto_odds_raw_url ? `${{RAVI_CONFIG.toto_odds_raw_url}}?t=${{Date.now()}}` : "",
            "./toto_odds.json?t=" + Date.now()
          ].filter(Boolean);
          for (const u of urls) {{
            const ctrl = new AbortController();
            const tid = setTimeout(() => ctrl.abort(), 5000);
            try {{
              const resp = await fetch(u, {{ cache: "no-store", signal: ctrl.signal }});
              if (!resp.ok) continue;
              const data = await resp.json();
              if (data && data.races) return data;
            }} catch (_) {{
            }} finally {{
              clearTimeout(tid);
            }}
          }}
          return null;
        }})();
      }}
      return await cachedOddsJsonPromise;
    }}

    function syncSnapshotVPools(cached) {{
      const snapPools = cached?.v_pools || cached?.toto_pools || [];
      if (!Array.isArray(snapPools) || !snapPools.length) return;
      if (!Array.isArray(RAVI_CONFIG.toto_pools)) RAVI_CONFIG.toto_pools = [];
      for (const sp of snapPools) {{
        if (!sp || !sp.pool_id || !sp.pool_name) continue;
        let existing = RAVI_CONFIG.toto_pools.find(tp => String(tp.pool_id) === String(sp.pool_id));
        if (!existing) {{
          existing = {{
            pool_id: Number(sp.pool_id),
            pool_name: sp.pool_name,
            has_jackpot: Boolean(sp.has_jackpot || Number(sp.jackpot_eur || 0) > 0),
            jackpot_eur: Number(sp.jackpot_eur || 0),
            races: Array.isArray(sp.races) ? [...sp.races] : []
          }};
          RAVI_CONFIG.toto_pools.push(existing);
        }} else {{
          if (sp.has_jackpot || Number(sp.jackpot_eur || 0) > 0) {{
            existing.has_jackpot = true;
            existing.jackpot_eur = Math.max(Number(existing.jackpot_eur || 0), Number(sp.jackpot_eur || 0));
          }}
          if (Array.isArray(sp.races) && sp.races.length && (!existing.races || !existing.races.length)) {{
            existing.races = [...sp.races];
          }}
        }}
      }}
    }}

    function applySnapshotRace(rn, cached, mode = "github", errReason = "") {{
      if (!cached || !cached.races) return false;
      syncSnapshotVPools(cached);
      const rkey = String(rn);
      const rObj = cached.races[rkey];
      if (!rObj) return false;
      const racesMeta = RAVI_CONFIG.races_meta || {{}};
      if (racesMeta[rkey]) {{
        if (rObj.race_status) {{
          const liveSt = String(rObj.race_status).toUpperCase();
          racesMeta[rkey].status = liveSt;
          const sec = document.getElementById(`race-${{rkey}}`);
          if (sec) sec.dataset.status = liveSt;
        }}
        if (rObj.start_timestamp_ms) {{
          racesMeta[rkey].start_ms = Number(rObj.start_timestamp_ms);
          updateRaceStartTimeDisplay(rkey, rObj.start_timestamp_ms);
        }}
        if (rObj.toto_pool_id && rObj.toto_pool_name) {{
          racesMeta[rkey].toto_pool_id = rObj.toto_pool_id;
          racesMeta[rkey].toto_pool_name = rObj.toto_pool_name;
        }}
        if (rObj.has_jackpot || Number(rObj.toto_jackpot_eur || 0) > 0) {{
          const jp = Number(rObj.toto_jackpot_eur || 0);
          racesMeta[rkey].has_jackpot = true;
          racesMeta[rkey].jackpot_eur = Math.max(Number(racesMeta[rkey].jackpot_eur || 0), jp);
          if (racesMeta[rkey].toto_pool_id) {{
            updatePoolJackpotMeta(racesMeta[rkey].toto_pool_id, jp, true);
          }}
        }}
      }}

      if (rObj.outcome && Array.isArray(rObj.outcome.top2_pair) && rObj.outcome.top2_pair.length >= 2) {{
        const rk = `${{RAVI_CONFIG.date_str}}_${{RAVI_CONFIG.track_name}}_L${{rkey}}`;
        runtimeSettledOutcomes[rk] = rObj.outcome;
      }}

      if (rObj.kaksari_odds) globalKaksariByRace[rkey] = rObj.kaksari_odds;
      for (const [runnerNum, runner] of Object.entries(rObj.runners || {{}})) {{
        const key = `${{rkey}}-${{runnerNum}}`;
        const rawVPct = (runner.v_pct !== null && runner.v_pct !== undefined)
          ? runner.v_pct
          : runner.toto_pool_pct;
        const tPoolName = runner.toto_pool_name || rObj.toto_pool_name || racesMeta[rkey]?.toto_pool_name || null;
        const hasToto = Boolean(tPoolName && rawVPct !== null && rawVPct !== undefined);
        const winOdds = runner.win_odds || null;
        const impliedPct = winOdds && winOdds > 0 ? (100.0 / Number(winOdds)) : Number(runner.betting_share_pct || 0);
        globalRunnerData[key] = {{
          pct: hasToto ? Number(rawVPct) : impliedPct,
          label: hasToto ? tPoolName : "Voittaja",
          odds: winOdds,
          openingOdds: runner.opening_win_odds || null,
          scratched: Boolean(runner.scratched)
        }};
      }}
      rescaleRaceForecasts(rkey, globalRunnerData);
      document.querySelectorAll(`.horse-card[data-race="${{rkey}}"][data-runner]`).forEach(cardEl => {{
        const upd = globalRunnerData[`${{rkey}}-${{cardEl.dataset.runner}}`];
        if (upd) {{
          if (upd.label && upd.label !== "Voittaja" && !cardEl.dataset.totoPool) {{
            cardEl.dataset.totoPool = upd.label;
          }}
          applyRunnerUpdate(cardEl, upd.pct, upd.label, upd.odds, upd.openingOdds, upd.scratched);
        }}
      }});
      updateRaceKaksari(rkey, globalKaksariByRace[rkey] || {{}});

      const cTime = cached.updated_at ? String(cached.updated_at).slice(11, 16) : "";
      if (isRaceFinished(rkey)) {{
        markRaceFinished(rkey);
        setRaceUpdatedTimestamp(rkey, "finished", cTime ? `Ajettu (${{cTime}})` : "");
        return true;
      }}
      if (mode === "github") {{
        setRaceUpdatedTimestamp(rkey, "live", cTime ? `GitHub Live (${{cTime}})` : "");
      }} else {{
        const fullTime = cached.updated_at || "";
        const note = errReason ? ` · live: ${{errReason}}` : "";
        const lbl = fullTime ? `Välimuisti (${{fullTime}}${{note}})` : `Välimuisti${{errReason ? ` (${{errReason}})` : ""}}`;
        setRaceUpdatedTimestamp(rkey, "cache", lbl);
      }}
      return true;
    }}

    function applyCachedRaceFallback(rn, cached, errReason = "") {{
      return applySnapshotRace(rn, cached, "cache", errReason);
    }}

    async function syncCardRaceStatuses() {{
      const racesMeta = RAVI_CONFIG.races_meta || {{}};
      if (!RAVI_CONFIG.card_id) return {{ ok: false, errReason: "", errDetails: "" }};
      try {{
        const racesResp = await fetchJsonWithCorsFallback(
          `https://www.veikkaus.fi/api/toto-info/v1/card/${{RAVI_CONFIG.card_id}}/races`
        );
        for (const r of racesResp.collection || []) {{
          const rkey = String(r.number || r.raceNumber || "");
          if (rkey && racesMeta[rkey]) {{
            const liveStatus = String(r.raceStatus || r.status || racesMeta[rkey].status || "OPEN").toUpperCase();
            racesMeta[rkey].status = liveStatus;
            const sec = document.getElementById(`race-${{rkey}}`);
            if (sec) sec.dataset.status = liveStatus;
            if (r.startTime) {{
              racesMeta[rkey].start_ms = Number(r.startTime);
              if (sec) sec.dataset.startMs = String(r.startTime);
              updateRaceStartTimeDisplay(rkey, r.startTime);
            }}
          }}
        }}
        return {{ ok: true, errReason: "", errDetails: "" }};
      }} catch (err) {{
        const reason = summarizeFetchError(err);
        console.warn(`Lähtötilojen tarkistus epäonnistui (${{reason}}):`, err);
        return {{ ok: false, errReason: reason, errDetails: err?.details || "" }};
      }}
    }}

    async function fetchAndRenderRace(raceNum, forceFreshToto = false) {{
      const rkey = String(raceNum);
      try {{
        const meta = (RAVI_CONFIG.races_meta || {{}})[rkey] || {{}};
        if (isRaceFinished(rkey)) {{
          markRaceFinished(rkey);
          setRaceUpdatedTimestamp(rkey, "finished");
          return {{ ok: true, finished: true, errReason: "" }};
        }}

        let anyLiveOk = false;
        let hadNetworkError = false;
        let closedPoolDetected = false;
        let lastErrReason = "";
        let lastErrDetails = "";
        let hasWinOrTotoValues = false;
        let hasKaksariValues = false;

        // Varareitillä suoritetaan kutsut tiukasti 1 kutsu kerrallaan jonossa (ei rinnakkaistulvaa)
        const poolSteps = [];

        if (meta.toto_pool_id) {{
          poolSteps.push(async () => {{
            try {{
              if (forceFreshToto || !totoPoolCache[meta.toto_pool_id]) {{
                const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.toto_pool_id}}/odds`;
                totoPoolCache[meta.toto_pool_id] = await fetchJsonWithCorsFallback(apiUrl);
              }}
              const data = totoPoolCache[meta.toto_pool_id];
              const jpPool = extractJackpotEurFromPool(data);
              if (jpPool > 0) {{
                meta.has_jackpot = true;
                meta.jackpot_eur = Math.max(Number(meta.jackpot_eur || 0), jpPool);
                updatePoolJackpotMeta(meta.toto_pool_id, jpPool, true);
              }}
              for (const item of data.odds || []) {{
                if (String(item.raceNumber) !== rkey) continue;
                hasWinOrTotoValues = true;
                const key = `${{rkey}}-${{item.runnerNumber}}`;
                const pct = item.percentage !== undefined ? Number(item.percentage) / 100.0 : null;
                const rawWin = item.winProbable ?? item.probableOdds ?? item.probable;
                const winOdds = rawWin ? (Number(rawWin) >= 100 ? Number(rawWin) / 100.0 : Number(rawWin)) : null;
                const openVal = openingMap[rkey]?.[String(item.runnerNumber)] || null;
                const prev = globalRunnerData[key] || {{}};
                globalRunnerData[key] = {{
                  pct,
                  label: meta.toto_pool_name || "Toto",
                  odds: prev.odds || winOdds,
                  openingOdds: openVal || prev.openingOdds || null,
                  scratched: Boolean(prev.scratched || item.scratched || item.nonRunner || item.status === "SCRATCHED" || item.status === "NON_RUNNER")
                }};
              }}
              anyLiveOk = true;
            }} catch (err) {{
              delete totoPoolCache[meta.toto_pool_id];
              hadNetworkError = true;
              lastErrReason = summarizeFetchError(err);
              lastErrDetails = err?.details || String(err);
              if (err?.isClosedPool) closedPoolDetected = true;
              console.error(`Lähdön L${{rkey}} monilähtöpelin haku epäonnistui (${{lastErrReason}}):`, err);
            }}
          }});
        }}

        if (meta.win_pool_id) {{
          poolSteps.push(async () => {{
            try {{
              const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.win_pool_id}}/odds`;
              const data = await fetchJsonWithCorsFallback(apiUrl);
              const poolStatus = String(data.poolStatus || data.status || "").toUpperCase();
              if (poolStatus === "FINAL" || poolStatus === "CLOSED" || poolStatus === "CANCELLED") {{
                closedPoolDetected = true;
              }}
              for (const item of data.odds || []) {{
                const key = `${{rkey}}-${{item.runnerNumber}}`;
                const rawOdd = item.probableOdds ?? item.probable ?? item.odds;
                const odds = rawOdd && Number(rawOdd) > 0
                  ? (Number(rawOdd) >= 100 ? Number(rawOdd) / 100.0 : Number(rawOdd))
                  : null;
                if (odds) hasWinOrTotoValues = true;
                const openVal = openingMap[rkey]?.[String(item.runnerNumber)] || null;
                const isScr = Boolean(item.scratched || item.nonRunner || item.status === "SCRATCHED" || item.status === "NON_RUNNER");
                if (globalRunnerData[key]) {{
                  if (odds) globalRunnerData[key].odds = odds;
                  if (openVal) globalRunnerData[key].openingOdds = openVal;
                  if (isScr) globalRunnerData[key].scratched = true;
                }} else {{
                  const impliedPct = odds && odds > 0 ? (100.0 / odds) : null;
                  globalRunnerData[key] = {{
                    pct: impliedPct,
                    label: "Voittaja",
                    odds,
                    openingOdds: openVal,
                    scratched: isScr
                  }};
                }}
              }}
              anyLiveOk = true;
            }} catch (err) {{
              hadNetworkError = true;
              lastErrReason = summarizeFetchError(err);
              lastErrDetails = err?.details || String(err);
              if (err?.isClosedPool) closedPoolDetected = true;
              console.error(`Lähdön L${{rkey}} voittajakertoimien haku epäonnistui (${{lastErrReason}}):`, err);
            }}
          }});
        }}

        if (meta.kaksari_pool_id) {{
          poolSteps.push(async () => {{
            try {{
              const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.kaksari_pool_id}}/odds`;
              const data = await fetchJsonWithCorsFallback(apiUrl);
              const poolStatus = String(data.poolStatus || data.status || "").toUpperCase();
              if (poolStatus === "FINAL" || poolStatus === "CLOSED" || poolStatus === "CANCELLED") {{
                closedPoolDetected = true;
              }}
              const pairMap = {{}};
              for (const item of data.odds || []) {{
                if (item.scratched || item.nonRunner || item.status === "SCRATCHED" || item.status === "NON_RUNNER") continue;
                if (item.amount !== undefined && Number(item.amount) <= 0) continue;
                let r1 = parseInt(item.runnerNumber1 || 0, 10);
                let r2 = parseInt(item.runnerNumber2 || 0, 10);
                if ((!r1 || !r2) && typeof item.combination === "string" && item.combination.includes("-")) {{
                  const parts = item.combination.split("-");
                  r1 = parseInt(parts[0], 10) || 0;
                  r2 = parseInt(parts[1], 10) || 0;
                }}
                const rawOdd = item.probableOdds ?? item.probable ?? item.odds;
                if (r1 > 0 && r2 > 0 && rawOdd && Number(rawOdd) > 0) {{
                  const a = Math.min(r1, r2);
                  const b = Math.max(r1, r2);
                  pairMap[`${{a}}-${{b}}`] = Number(rawOdd) >= 100 ? Number(rawOdd) / 100.0 : Number(rawOdd);
                }}
              }}
              globalKaksariByRace[rkey] = pairMap;
              if (Object.keys(pairMap).length > 0) hasKaksariValues = true;
              anyLiveOk = true;
            }} catch (err) {{
              if (err?.isClosedPool) closedPoolDetected = true;
              if (!lastErrReason) {{
                lastErrReason = summarizeFetchError(err);
                lastErrDetails = err?.details || String(err);
              }}
              console.warn(`Lähdön L${{rkey}} kaksarikertoimia ei saatavilla (${{summarizeFetchError(err)}}):`, err);
            }}
          }});
        }}

        for (const stepFn of poolSteps) {{
          await Promise.allSettled([stepFn()]);
        }}

        const hasRaceData = Object.keys(globalRunnerData).some(k => k.startsWith(`${{rkey}}-`));
        if (hasRaceData) {{
          try {{
            rescaleRaceForecasts(rkey, globalRunnerData);
            document.querySelectorAll(`.horse-card[data-race="${{rkey}}"][data-runner]`).forEach(cardEl => {{
              try {{
                const upd = globalRunnerData[`${{rkey}}-${{cardEl.dataset.runner}}`];
                if (upd) {{
                  applyRunnerUpdate(cardEl, upd.pct, upd.label, upd.odds, upd.openingOdds, upd.scratched);
                }}
              }} catch (runnerErr) {{
                console.error(`Virhe lähdön L${{rkey}} hevosen #${{cardEl.dataset.runner}} päivityksessä:`, runnerErr);
              }}
            }});
            updateRaceKaksari(rkey, globalKaksariByRace[rkey] || {{}});
            updateUpsetCounter();
            updateVGameSystem();
          }} catch (domErr) {{
            console.error(`Virhe lähdön L${{rkey}} laskennassa/näkymässä:`, domErr);
          }}
        }}

        if (closedPoolDetected && (!anyLiveOk || isRaceFinished(rkey))) {{
          meta.status = "FINISHED";
          markRaceFinished(rkey);
          setRaceUpdatedTimestamp(rkey, "finished");
          return {{ ok: true, finished: true, errReason: "" }};
        }}

        if (anyLiveOk) {{
          if (!hasWinOrTotoValues && !hasKaksariValues) {{
            setRaceUpdatedTimestamp(rkey, "waiting");
          }} else {{
            setRaceUpdatedTimestamp(rkey, "live", "", `race-ts-${{rkey}}`);
            if (hasKaksariValues) {{
              setRaceUpdatedTimestamp(rkey, "live", "", `kaksari-ts-${{rkey}}`);
            }} else {{
              setRaceUpdatedTimestamp(rkey, "waiting", "", `kaksari-ts-${{rkey}}`);
            }}
          }}
          return {{ ok: true, finished: false, errReason: "" }};
        }}

        if (!hadNetworkError || poolSteps.length === 0) {{
          setRaceUpdatedTimestamp(rkey, "waiting");
          return {{ ok: true, finished: false, errReason: "" }};
        }}

        const reasonTxt = lastErrReason || "Yhteysvirhe";
        const timeStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
        setRaceUpdatedTimestamp(rkey, "error", `Päivitysvirhe (${{reasonTxt}}) (${{timeStr}})`, "", lastErrDetails);
        return {{ ok: false, finished: false, errReason: reasonTxt, errDetails: lastErrDetails }};
      }} catch (raceErr) {{
        const reasonTxt = summarizeFetchError(raceErr);
        const timeStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
        console.error(`Lähdön L${{rkey}} päivitys keskeytyi virheeseen (${{reasonTxt}}):`, raceErr);
        setRaceUpdatedTimestamp(rkey, "error", `Päivitysvirhe (${{reasonTxt}}) (${{timeStr}})`, "", raceErr?.details || String(raceErr));
        return {{ ok: false, finished: false, errReason: reasonTxt }};
      }}
    }}

    async function refreshSingleRace(raceNum, btnEl) {{
      const statusEl = document.getElementById("refresh-status");
      if (btnEl) btnEl.disabled = true;
      if (statusEl) {{
        statusEl.className = "refresh-status";
        statusEl.textContent = `Haetaan lähdön L${{raceNum}} reaaliaikaiset live-kertoimet...`;
      }}
      let res = {{ ok: false, finished: false, errReason: "" }};
      try {{
        await ensureOpeningOddsLoaded();
        // Yksittäisen lähdön ↻-nappi ohittaa toto_odds.json-välimuistin ja hakee aina suoraan live-datan CORS-proxyketjulla
        await syncCardRaceStatuses();
        if (isRaceFinished(raceNum)) {{
          markRaceFinished(raceNum);
          setRaceUpdatedTimestamp(raceNum, "finished");
          if (statusEl) {{
            statusEl.className = "refresh-status warn";
            statusEl.textContent = `Lähtö L${{raceNum}} on jo ajettu.`;
          }}
          return;
        }}
        await ensurePoolIdsDiscovered();
        res = await fetchAndRenderRace(raceNum, true);
        if (!res.ok && !res.finished) {{
          // Varareitti vain jos live-haku epäonnistui: toto_odds.json
          const ghSnap = await loadCachedOddsJson(true);
          if (ghSnap && applySnapshotRace(raceNum, ghSnap, "cache", res.errReason)) {{
            updateUpsetCounter();
            updateVGameSystem();
            updateLiveTrackerUI();
            res.usedCache = true;
            res.cacheTime = ghSnap?.updated_at ? String(ghSnap.updated_at).slice(11, 16) : "";
          }}
        }}
      }} catch (err) {{
        const rsn = summarizeFetchError(err);
        const timeStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
        console.error(`Lähdön L${{raceNum}} yksittäispäivitys epäonnistui (${{rsn}}):`, err);
        let usedFallback = false;
        let cacheTime = "";
        try {{
          const ghSnap = await loadCachedOddsJson(true);
          if (ghSnap && applySnapshotRace(raceNum, ghSnap, "cache", rsn)) {{
            updateUpsetCounter();
            updateVGameSystem();
            updateLiveTrackerUI();
            usedFallback = true;
            cacheTime = ghSnap?.updated_at ? String(ghSnap.updated_at).slice(11, 16) : "";
          }}
        }} catch (_cacheErr) {{}}
        if (!usedFallback) {{
          setRaceUpdatedTimestamp(raceNum, "error", `Päivitysvirhe (${{rsn}}) (${{timeStr}})`, "", err?.details || String(err));
        }}
        res = {{ ok: false, finished: false, errReason: rsn, usedCache: usedFallback, cacheTime }};
      }} finally {{
        if (btnEl) btnEl.disabled = false;
      }}
      if (statusEl) {{
        const nowStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
        if (res.finished) {{
          statusEl.className = "refresh-status warn";
          statusEl.textContent = `Lähtö L${{raceNum}} on jo ajettu.`;
        }} else if (res.ok) {{
          statusEl.className = "refresh-status ok";
          statusEl.textContent = `Lähtö L${{raceNum}} päivitetty klo ${{nowStr}} (Live)`;
        }} else if (res.usedCache) {{
          statusEl.className = "refresh-status warn";
          statusEl.textContent = `L${{raceNum}} live-haku epäonnistui (${{res.errReason || "Yhteysvirhe"}}) – käytetään toto_odds.json-välimuistia (${{res.cacheTime || nowStr}})`;
        }} else {{
          statusEl.className = "refresh-status err";
          statusEl.textContent = `Päivitysvirhe (${{res.errReason || "Yhteysvirhe"}}) lähdössä L${{raceNum}}`;
        }}
      }}
    }}

    async function refreshLiveOdds() {{
      const btn = document.getElementById("refresh-odds-btn");
      const statusEl = document.getElementById("refresh-status");
      if (btn) btn.disabled = true;
      if (statusEl) {{
        statusEl.className = "refresh-status";
        statusEl.textContent = "Haetaan tuoreet kertoimet GitHubista...";
      }}

      try {{
        Object.keys(totoPoolCache).forEach(k => delete totoPoolCache[k]);
        cachedOddsJsonPromise = null;
        await ensureOpeningOddsLoaded();

        // 1. Ensisijainen lähde: suora CORS-vapaa toto_odds.json GitHubin raw-osoitteesta
        const ghSnap = await loadCachedOddsJson(true);
        const racesMeta = RAVI_CONFIG.races_meta || {{}};
        const allRaceNums = Object.keys(racesMeta).map(n => parseInt(n, 10)).sort((a, b) => a - b);

        if (isSnapshotFresh(ghSnap)) {{
          let updatedCount = 0;
          let openAfter = 0;
          for (const rn of allRaceNums) {{
            if (applySnapshotRace(rn, ghSnap, "github")) {{
              updatedCount += 1;
            }}
            if (!isRaceFinished(rn)) openAfter += 1;
          }}
          if (updatedCount > 0) {{
            updateUpsetCounter();
            updateVGameSystem();
            updateLiveTrackerUI();
            applySavedRaceVisibility();
            if (statusEl) {{
              const ageMin = Math.max(0, Math.round(getSnapshotAgeMs(ghSnap) / 60000));
              const hhmm = ghSnap.updated_at ? String(ghSnap.updated_at).slice(11, 16) : "";
              statusEl.className = openAfter === 0 ? "refresh-status warn" : "refresh-status ok";
              statusEl.textContent = openAfter === 0
                ? `Kaikki päivän lähdöt on jo ajettu (GitHub Live ${{hhmm}}).`
                : `Kertoimet päivitetty GitHubista (${{hhmm || "juuri nyt"}}, ${{ageMin}} min sitten)`;
            }}
            return;
          }}
        }}

        // 2. Varareitti vain jos toto_odds.json > 10 min vanha tai puuttuu: jonotettu CORS-proxy 1 kutsu kerrallaan
        if (statusEl) {{
          statusEl.className = "refresh-status";
          statusEl.textContent = "GitHub-data yli 10 min vanhaa – haetaan varareitin kautta jonossa...";
        }}

        const statusSync = await syncCardRaceStatuses();
        const openRaces = [];
        for (const rn of allRaceNums) {{
          if (isRaceFinished(rn)) {{
            markRaceFinished(rn);
          }} else {{
            openRaces.push(rn);
          }}
        }}

        if (openRaces.length === 0) {{
          if (statusEl) {{
            statusEl.className = "refresh-status warn";
            statusEl.textContent = "Kaikki päivän lähdöt on jo ajettu.";
          }}
          return;
        }}

        await ensurePoolIdsDiscovered();
        openRaces.sort((a, b) => {{
          const ma = (racesMeta[String(a)]?.start_ms) || 0;
          const mb = (racesMeta[String(b)]?.start_ms) || 0;
          return (ma - mb) || (a - b);
        }});

        const nextRace = openRaces[0];
        const remainingRaces = openRaces.slice(1);
        const nowTime = () => new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});

        // PRIORITEETTI 1: seuraava lähtö heti
        let nextRes = {{ ok: false, finished: false, errReason: "" }};
        try {{
          nextRes = await fetchAndRenderRace(nextRace, true);
        }} catch (err) {{
          const rsn = summarizeFetchError(err);
          const tStr = nowTime();
          setRaceUpdatedTimestamp(nextRace, "error", `Päivitysvirhe (${{rsn}}) (${{tStr}})`, "", err?.details || String(err));
          nextRes = {{ ok: false, finished: false, errReason: rsn }};
        }}

        if (nextRes.ok && statusEl && remainingRaces.length > 0) {{
          statusEl.className = "refresh-status ok";
          statusEl.textContent = `Seuraava lähtö (L${{nextRace}}) päivitetty klo ${{nowTime()}} – haetaan loput jonossa (0/${{remainingRaces.length}})...`;
        }}

        // PRIORITEETTI 2: loput lähdöt tiukasti jonossa (1 kutsu kerrallaan) ilman rinnakkaistulvaa
        const bgResults = [];
        for (let i = 0; i < remainingRaces.length; i++) {{
          const rn = remainingRaces[i];
          const settledOne = await Promise.allSettled([fetchAndRenderRace(rn, false)]);
          const s = settledOne[0];
          const resObj = s.status === "fulfilled"
            ? (s.value || {{ ok: false, errReason: "Yhteysvirhe" }})
            : {{ ok: false, errReason: summarizeFetchError(s.reason) }};
          bgResults.push({{ rn, res: resObj }});
          if (statusEl && (nextRes.ok || resObj.ok)) {{
            statusEl.textContent = `Päivitetään avoimia lähtöjä jonossa (${{i + 1}}/${{remainingRaces.length}})...`;
          }}
        }}

        // Epäonnistuneille lähdöille paikallinen/vanhempi toto_odds.json-välimuisti
        const failedEntries = [];
        if (!nextRes.ok) failedEntries.push({{ rn: nextRace, res: nextRes }});
        for (const item of bgResults) {{
          if (!item.res.ok) failedEntries.push(item);
        }}

        let cacheTime = "";
        let cacheUsedCount = 0;
        if (failedEntries.length > 0 && ghSnap) {{
          cacheTime = ghSnap.updated_at || "";
          for (const entry of failedEntries) {{
            try {{
              if (applyCachedRaceFallback(entry.rn, ghSnap, entry.res.errReason || statusSync.errReason || "")) {{
                cacheUsedCount += 1;
              }}
            }} catch (_) {{}}
          }}
          if (cacheUsedCount > 0) {{
            updateUpsetCounter();
            updateVGameSystem();
          }}
        }}

        const liveSuccessCount = (nextRes.ok && !nextRes.finished ? 1 : 0) + bgResults.filter(x => x.res.ok && !x.res.finished).length;
        const firstErrReason = failedEntries.find(x => x.res.errReason)?.res.errReason || statusSync.errReason || "Yhteysvirhe";

        if (statusEl) {{
          if (liveSuccessCount > 0 && failedEntries.length === 0) {{
            statusEl.className = "refresh-status ok";
            statusEl.textContent = `Tulevat lähdöt päivitetty klo ${{nowTime()}} (seuraava: L${{nextRace}}, Proxy Live)`;
          }} else if (liveSuccessCount > 0 && cacheUsedCount > 0) {{
            statusEl.className = "refresh-status warn";
            statusEl.textContent = `${{liveSuccessCount}} lähtöä Live, ${{cacheUsedCount}} välimuistista (${{firstErrReason}}) klo ${{nowTime()}}`;
          }} else if (liveSuccessCount > 0) {{
            statusEl.className = "refresh-status warn";
            statusEl.textContent = `${{liveSuccessCount}} lähtöä päivitetty Live, osassa virhe (${{firstErrReason}}) klo ${{nowTime()}}`;
          }} else if (cacheUsedCount > 0) {{
            statusEl.className = "refresh-status warn";
            statusEl.textContent = `Proxy estyi (${{firstErrReason}}) – käytetään välimuistia (${{cacheTime || nowTime()}})`;
          }} else {{
            statusEl.className = "refresh-status err";
            statusEl.textContent = `Päivitysvirhe (${{firstErrReason}}): rajapinta ei vastaa. Kokeile hetken kuluttua.`;
          }}
        }}
      }} finally {{
        if (btn) btn.disabled = false;
      }}
    }}

    const RAVI_BROADCAST_STORAGE_KEY = "ravi_broadcast_comments_v1";
    let broadcastSyncDebounceTimer = null;

    function loadBroadcastCommentsMap() {{
      try {{
        const raw = localStorage.getItem(RAVI_BROADCAST_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : {{}};
        return (parsed && typeof parsed === "object") ? parsed : {{}};
      }} catch (_) {{
        return {{}};
      }}
    }}

    function saveBroadcastCommentsMap(mapObj) {{
      try {{
        localStorage.setItem(RAVI_BROADCAST_STORAGE_KEY, JSON.stringify(mapObj));
      }} catch (_) {{}}
    }}

    function applyBroadcastUiState(raceNum, runnerNum, scoreVal, noteText = "") {{
      const cardEl = document.querySelector(`.horse-card[data-race="${{raceNum}}"][data-runner="${{runnerNum}}"]`);
      if (!cardEl) return;
      cardEl.dataset.broadcastScore = String(scoreVal);
      const bar = cardEl.querySelector(".broadcast-bar");
      if (bar) {{
        bar.querySelectorAll(".bcast-btn").forEach(btn => {{
          const s = parseInt(btn.dataset.bcastScore || "0", 10);
          btn.classList.toggle("is-active", s === scoreVal);
        }});
      }}
      const stEl = document.getElementById(`bcast-status-r${{raceNum}}-h${{runnerNum}}`);
      if (stEl) {{
        const tMult = parseFloat(cardEl.dataset.trainerMult || "1.18") || 1.18;
        if (noteText) stEl.textContent = noteText;
        else if (scoreVal === 2) stEl.textContent = `Kerroin ${{(tMult).toFixed(2)}}x käytössä`;
        else if (scoreVal === 1) stEl.textContent = "Positiivinen lähetysbonus käytössä";
        else if (scoreVal === -1) stEl.textContent = "Varovainen miinus käytössä";
        else stEl.textContent = "";
      }}
    }}

    function recalculateRaceAfterBroadcast(raceNum) {{
      const rkey = String(raceNum);
      rescaleRaceForecasts(rkey, globalRunnerData);
      document.querySelectorAll(`.horse-card[data-race="${{rkey}}"][data-runner]`).forEach(cardEl => {{
        const pn = cardEl.dataset.runner;
        const upd = globalRunnerData[`${{rkey}}-${{pn}}`];
        if (upd) {{
          applyRunnerUpdate(cardEl, upd.pct, upd.label, upd.odds, upd.openingOdds, upd.scratched);
        }} else {{
          const isScr = cardEl.classList.contains("scratched");
          const poolLbl = cardEl.dataset.totoPool || "Voittaja";
          const mktPct = poolLbl !== "Voittaja"
            ? parseFloat(cardEl.dataset.vPct || cardEl.dataset.marketPct || "0")
            : parseFloat(cardEl.dataset.marketPct || "0");
          const winOdds = parseFloat(cardEl.dataset.winOdds || "0") || null;
          const openOdds = parseFloat(cardEl.dataset.openingOdds || "0") || null;
          applyRunnerUpdate(cardEl, Number.isNaN(mktPct) ? null : mktPct, poolLbl, winOdds, openOdds, isScr);
        }}
      }});
      const kakMap = (globalKaksariByRace[rkey] && Object.keys(globalKaksariByRace[rkey]).length)
        ? globalKaksariByRace[rkey]
        : ((RAVI_CONFIG.initial_kaksari_odds || {{}})[rkey] || {{}});
      updateRaceKaksari(rkey, kakMap);
      updateUpsetCounter();
      updateVGameSystem();
    }}

    async function syncBroadcastCommentsToGitHub(retryOnConflict = true) {{
      const token = getGithubToken();
      if (!token) return false;
      const repo = RAVI_CONFIG.github_repo || "jmyllyka/ravi";
      const branch = RAVI_CONFIG.github_branch || "main";
      const filePath = RAVI_CONFIG.trainer_stats_path || "trainer_stats.json";
      const apiUrl = `https://api.github.com/repos/${{repo}}/contents/${{filePath}}`;

      try {{
        let existingDoc = {{ version: 1, updated_at: "", trainers: {{}}, broadcast_interviews: [] }};
        let fileSha = null;
        const getResp = await fetch(`${{apiUrl}}?ref=${{encodeURIComponent(branch)}}&t=${{Date.now()}}`, {{
          cache: "no-store",
          headers: {{
            "Accept": "application/vnd.github+json",
            "Authorization": `Bearer ${{token}}`
          }}
        }});
        if (getResp.ok) {{
          const metaJson = await getResp.json();
          fileSha = metaJson.sha || null;
          if (metaJson.content) {{
            try {{
              const parsed = JSON.parse(decodeUtf8Base64(metaJson.content));
              if (parsed && typeof parsed === "object") existingDoc = parsed;
            }} catch (_) {{}}
          }}
        }} else if (getResp.status !== 404) {{
          throw new Error(`HTTP ${{getResp.status}}`);
        }}

        const dateStr = String(RAVI_CONFIG.date_str || "");
        const bMap = loadBroadcastCommentsMap();
        const prevList = Array.isArray(existingDoc.broadcast_interviews) ? existingDoc.broadcast_interviews : [];
        const kept = prevList.filter(it => it && String(it.date || "") !== dateStr);
        const todaysList = Object.values(bMap)
          .filter(it => it && it.date === dateStr && Number(it.score || 0) !== 0)
          .map(it => ({{
            key: it.key,
            date: it.date,
            track: it.track,
            race_number: it.race_number,
            race_id: it.race_id || null,
            program_number: it.program_number,
            horse: it.horse,
            trainer: it.trainer,
            score: it.score,
            mult: it.mult,
            evaluated: false,
            saved_at: it.saved_at || new Date().toISOString()
          }}));
        existingDoc.broadcast_interviews = [...kept, ...todaysList];
        existingDoc.updated_at = new Date().toISOString();

        const putBody = {{
          message: `Tallenna lähetyskommentit (${{dateStr}} ${{RAVI_CONFIG.track_name}})`,
          content: encodeUtf8Base64(JSON.stringify(existingDoc, null, 2) + "\\n"),
          branch
        }};
        if (fileSha) putBody.sha = fileSha;
        const putResp = await fetch(apiUrl, {{
          method: "PUT",
          headers: {{
            "Accept": "application/vnd.github+json",
            "Authorization": `Bearer ${{token}}`,
            "Content-Type": "application/json"
          }},
          body: JSON.stringify(putBody)
        }});
        if (putResp.status === 409 && retryOnConflict) {{
          return await syncBroadcastCommentsToGitHub(false);
        }}
        if (!putResp.ok) throw new Error(`HTTP ${{putResp.status}}`);
        for (const it of todaysList) {{
          const stEl = document.getElementById(`bcast-status-r${{it.race_number}}-h${{it.program_number}}`);
          if (stEl) stEl.textContent = "Tallennettu trainer_stats.json ✓";
        }}
        return true;
      }} catch (err) {{
        console.warn("trainer_stats.json synkronointi epäonnistui:", err);
        return false;
      }}
    }}

    function scheduleBroadcastGitHubSync() {{
      if (broadcastSyncDebounceTimer) clearTimeout(broadcastSyncDebounceTimer);
      if (!getGithubToken()) return;
      broadcastSyncDebounceTimer = setTimeout(() => {{
        syncBroadcastCommentsToGitHub();
      }}, 1500);
    }}

    function onBroadcastCommentSelect(btnEl, scoreVal) {{
      const cardEl = btnEl.closest(".horse-card");
      if (!cardEl) return;
      const raceNum = parseInt(cardEl.dataset.race || "0", 10);
      const runnerNum = parseInt(cardEl.dataset.runner || "0", 10);
      if (raceNum <= 0 || runnerNum <= 0) return;

      const dateStr = String(RAVI_CONFIG.date_str || "");
      const trackName = String(RAVI_CONFIG.track_name || "");
      const bKey = `${{dateStr}}_${{trackName}}_L${{raceNum}}_#${{runnerNum}}`;
      const nameEl = cardEl.querySelector(".col-name");
      const trainer = cardEl.dataset.trainer || "";
      const tMult = parseFloat(cardEl.dataset.trainerMult || "1.18") || 1.18;
      const raceId = ((RAVI_CONFIG.races_meta || {{}})[String(raceNum)] || {{}}).race_id || null;

      const bMap = loadBroadcastCommentsMap();
      if (scoreVal === 0) {{
        delete bMap[bKey];
      }} else {{
        bMap[bKey] = {{
          key: bKey,
          date: dateStr,
          track: trackName,
          race_number: raceNum,
          race_id: raceId,
          program_number: runnerNum,
          horse: nameEl ? nameEl.textContent.trim() : `#${{runnerNum}}`,
          trainer,
          score: scoreVal,
          mult: tMult,
          saved_at: new Date().toISOString()
        }};
      }}
      saveBroadcastCommentsMap(bMap);
      applyBroadcastUiState(raceNum, runnerNum, scoreVal);
      recalculateRaceAfterBroadcast(raceNum);
      scheduleBroadcastGitHubSync();
    }}

    async function loadRemoteTrainerStatsOnStart() {{
      const urls = [
        RAVI_CONFIG.trainer_stats_raw_url ? `${{RAVI_CONFIG.trainer_stats_raw_url}}?t=${{Date.now()}}` : "",
        `./trainer_stats.json?t=${{Date.now()}}`
      ].filter(Boolean);
      for (const u of urls) {{
        try {{
          const resp = await fetch(u, {{ cache: "no-store" }});
          if (!resp.ok) continue;
          const doc = await resp.json();
          const trainersObj = doc && doc.trainers;
          if (trainersObj && typeof trainersObj === "object") {{
            const byLower = {{}};
            for (const [tk, tv] of Object.entries(trainersObj)) {{
              byLower[String(tk).trim().toLowerCase()] = tv;
            }}
            document.querySelectorAll(".horse-card[data-trainer]").forEach(cardEl => {{
              const info = byLower[String(cardEl.dataset.trainer || "").trim().toLowerCase()];
              if (info && info.broadcast_multiplier) {{
                const m = Number(info.broadcast_multiplier);
                const cat = String(info.category || "Neutraali");
                cardEl.dataset.trainerMult = m.toFixed(2);
                cardEl.dataset.trainerCat = cat;
                const bar = cardEl.querySelector(".broadcast-bar");
                if (bar) bar.dataset.trainerMult = m.toFixed(2);
                const metaEl = document.getElementById(`bcast-meta-r${{cardEl.dataset.race}}-h${{cardEl.dataset.runner}}`);
                if (metaEl) metaEl.textContent = `Valm. ${{cardEl.dataset.trainer}} · ${{cat}} ${{m.toFixed(2)}}x`;
              }}
            }});
          }}
          const dateStr = String(RAVI_CONFIG.date_str || "");
          const trackName = String(RAVI_CONFIG.track_name || "");
          const interviews = Array.isArray(doc?.broadcast_interviews) ? doc.broadcast_interviews : [];
          const bMap = loadBroadcastCommentsMap();
          let changed = false;
          for (const it of interviews) {{
            if (!it || it.date !== dateStr || !it.key) continue;
            if (!bMap[it.key] && Number(it.score || 0) !== 0) {{
              bMap[it.key] = it;
              changed = true;
            }}
          }}
          if (changed) saveBroadcastCommentsMap(bMap);
          break;
        }} catch (_) {{}}
      }}
      // Palauta tallennetut lähetyskommentit localStorage-muistista ja laske lähdöt heti uudelleen
      const dateStr = String(RAVI_CONFIG.date_str || "");
      const trackName = String(RAVI_CONFIG.track_name || "");
      const prefix = `${{dateStr}}_${{trackName}}_`;
      const savedMap = loadBroadcastCommentsMap();
      const dirtyRaces = new Set();
      for (const entry of Object.values(savedMap)) {{
        if (!entry || (!String(entry.key || "").startsWith(prefix) && entry.date !== dateStr)) continue;
        const rn = parseInt(entry.race_number || "0", 10);
        const pn = parseInt(entry.program_number || "0", 10);
        const sc = parseInt(entry.score || "0", 10);
        if (rn > 0 && pn > 0 && sc !== 0) {{
          applyBroadcastUiState(rn, pn, sc);
          dirtyRaces.add(rn);
        }}
      }}
      dirtyRaces.forEach(rn => recalculateRaceAfterBroadcast(rn));
    }}

    document.addEventListener("DOMContentLoaded", () => {{
      updateGithubTokenButtonUI();
      applySavedRaceVisibility();
      loadRemoteTrainerStatsOnStart();
      loadRemoteSelectedBetsOnStart().finally(() => {{
        syncBetCheckboxesFromStorage();
        updateLiveTrackerUI();
      }});
      refreshLiveOdds().finally(() => {{
        refreshSettledOutcomesForTracker().finally(() => {{
          applySavedRaceVisibility();
        }});
      }});
    }});
  </script>
</body>
</html>
"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    return out

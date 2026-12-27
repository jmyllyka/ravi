"""Kevyen, mobiiliystävällisen HTML/CSS/JS-raviraportin generointi reaaliaikaisella Toto-peliprosenttien ja kerroinlaskujen seurannalla."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List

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
    if h.is_odds_dropping:
        badges.append('<span class="badge-drop">KERROIN LASKUSSA</span>')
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
    drop_box = (
        f'<div class="drop-callout"><strong>KERROIN LASKUSSA:</strong> Voittajakerroin pudonnut {open_str} → {odds_str} (-{h.odds_drop_pct:.1f} %).</div>'
        if h.is_odds_dropping and h.odds_drop_pct is not None
        else '<div class="drop-callout" hidden></div>'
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
            f'<div class="comment-rel">Ei tuoretta tallikommenttia tälle lähdölle · Valmentaja {_esc(h.trainer_name or h.driver_name)}: {_esc(rel_txt)}</div>'
            f'</div>'
        )

    return f"""
      {upset_box}
      {drop_box}
      {comment_box}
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
    - Mahdolliset YLLÄTTÄJÄ-, KERROIN LASKUSSA- ja POISSA-korostusmerkit
    """
    row_id = f"r{h.race_number}-h{h.program_number}"
    signals_joined = ", ".join(h.positive_signals)
    open_attr = f"{h.opening_win_odds:.2f}" if h.opening_win_odds else ""
    mkt_pct_val = h.toto_pool_pct if (h.toto_pool_pct is not None and h.toto_pool_pct > 0) else (
        h.betting_share_pct if h.betting_share_pct > 0 else (100.0 / h.win_odds if h.win_odds and h.win_odds > 0 else 50.0)
    )
    base_attrs = (
        f'data-race="{h.race_number}" '
        f'data-runner="{h.program_number}" '
        f'data-forecast="{h.forecast_pct:.1f}" '
        f'data-market-pct="{mkt_pct_val:.1f}" '
        f'data-gallop-rate="{h.gallop_rate:.3f}" '
        f'data-novice-edge="{"1" if h.has_novice_segment_edge else "0"}" '
        f'data-raw-score="{h.raw_score:.4f}" '
        f'data-post="{h.post_position}" '
        f'data-handicap="{h.handicap_m}" '
        f'data-start-method="{_esc(start_method)}" '
        f'data-signals-count="{len(h.positive_signals)}" '
        f'data-signals="{_esc(signals_joined)}" '
        f'data-reliable-plus2="{"1" if (h.comment_score == 2 and h.trainer_is_reliable) else "0"}" '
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
    if h.is_odds_dropping:
        card_classes.append("is-dropping")
    share_text = _format_share_text(h)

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
      <div id="panel-{row_id}" class="accordion-panel" hidden>
        {_render_factor_rows(h)}
      </div>
    </div>
    """


def _render_kaksari_box(ra: RaceAnalysis) -> str:
    """Muodosta lähdön Kaksari-ylikertoimet-laatikko (enintään 5 parasta paria)."""
    picks = ra.kaksari_value_picks
    if picks:
        items_html = "\n".join(
            f'<li class="kaksari-item">'
            f'<strong>Pari {p.runner1}–{p.runner2}</strong> | '
            f'Kerroin: <strong>{p.market_odds:.2f}</strong> '
            f'(Raja: {p.odds_limit:.2f}, Tod.näk: {p.prob_pct:.1f} %, '
            f'<span class="kaksari-edge">Etu: +{p.edge_pct:.0f} %</span>)'
            f' <span class="kaksari-names">({ _esc(p.name1) } – { _esc(p.name2) })</span>'
            f'</li>'
            for p in picks
        )
        body = f'<ul class="kaksari-list">{items_html}</ul>'
    else:
        body = '<p class="kaksari-empty">Ei selviä Kaksari-ylikertoimia tällä hetkellä</p>'

    if ra.is_novice_race:
        box_cls = "kaksari-box novice-bomb"
        title_html = '💣 Yllätys-Kaksari (pieni panos, iso kerroin) <span class="kaksari-names">(Alipelattu &lt; 12 %, ravivarma, Tod.näk ≥ 2.0 %, EV ≥ 1.60, max 2)</span>'
        empty_msg = "Ei selviä Yllätys-Kaksari-hakuja tällä hetkellä"
    else:
        box_cls = "kaksari-box"
        title_html = 'Kaksari-ylikertoimet <span class="kaksari-names">(Ankkuri ≥ 25 %, Tod.näk ≥ 10 %, EV ≥ 1.10, max 2)</span>'
        empty_msg = "Ei selviä Kaksari-ylikertoimia tällä hetkellä"

    if not picks:
        body = f'<p class="kaksari-empty">{empty_msg}</p>'

    warn_banner = (
        f'<div class="novice-warning">⚠ {_esc(ra.uncertainty_warning)} (painotettu ohjastajaa, laukattomuutta ja tallikommentteja)</div>'
        if ra.is_novice_race and ra.uncertainty_warning
        else ""
    )
    return f"""
      <div class="{box_cls}" id="kaksari-panel-{ra.race.race_number}">
        <div class="kaksari-title">{title_html}</div>
        {warn_banner}
        <div class="kaksari-content">{body}</div>
      </div>
    """


FINISHED_RACE_STATUSES = {"OFFICIAL", "FINISHED", "CLOSED", "RESULTS", "CANCELLED"}


def _render_race_section(ra: RaceAnalysis) -> str:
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
    start_ms_attr = str(race.start_timestamp_ms) if race.start_timestamp_ms else ""
    ordered_runners = sorted(ra.analyses, key=lambda x: x.program_number)
    rows_html = "\n".join(_render_horse_row(h, race.start_method) for h in ordered_runners)
    kaksari_html = _render_kaksari_box(ra)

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
          <span>{race.distance_m} m</span>
          <span>{method_fi}</span>
          {refresh_btn}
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
        races_meta[rkey] = {
            "race_number": r.race_number,
            "race_id": r.race_id,
            "win_pool_id": r.win_pool_id,
            "kaksari_pool_id": r.kaksari_pool_id,
            "toto_pool_id": r.toto_pool_id,
            "toto_pool_name": r.toto_pool_name,
            "status": r.race_status,
            "start_ms": r.start_timestamp_ms,
            "is_novice": ra.is_novice_race,
        }
        if r.toto_pool_id and r.toto_pool_name:
            pid = str(r.toto_pool_id)
            if pid not in toto_pools:
                toto_pools[pid] = {
                    "pool_id": r.toto_pool_id,
                    "pool_name": r.toto_pool_name,
                    "races": [],
                }
            toto_pools[pid]["races"].append(r.race_number)

    return {
        "card_id": report.race_card.card_id,
        "date_str": report.race_card.date_str,
        "track_name": report.race_card.track_name,
        "race_ids": race_ids,
        "races_meta": races_meta,
        "toto_pools": list(toto_pools.values()),
        "win_pools": win_pools,
        "kaksari_pools": kaksari_pools,
        "auto_post_weights": {str(k): v for k, v in track_profile.auto_post_weights.items()},
        "volt_post_weights": {str(k): v for k, v in track_profile.volt_post_weights.items()},
        "upset_min_forecast": 15.0,
        "upset_max_betting": 6.0,
        "upset_min_signals": 2,
        "odds_drop_threshold_pct": 25.0,
        "kaksari_anchor_min_pct": 25.0,
        "kaksari_min_prob_pct": 10.0,
        "kaksari_max_odds_limit": 10.0,
        "kaksari_min_ev": 1.10,
        "kaksari_max_picks": 2,
        "kaksari_bomb_min_prob_pct": 2.0,
        "kaksari_bomb_max_odds_limit": 200.0,
        "kaksari_bomb_min_ev": 1.60,
        "kaksari_bomb_max_picks": 2,
        "kaksari_bomb_max_bet_pct": 12.0,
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
    races_html = "\n".join(_render_race_section(ra) for ra in report.race_analyses)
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
      transition: background 0.15s ease;
    }}
    .refresh-btn:hover {{ background: #0f766e; }}
    .refresh-btn:disabled {{ opacity: 0.65; cursor: wait; }}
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
      align-items: center;
      gap: 0.6rem;
      font-size: 0.82rem;
      color: var(--muted);
      font-weight: 500;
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
      padding: 0.16rem 0.48rem;
      font-size: 0.9rem;
      font-weight: 700;
      cursor: pointer;
      line-height: 1.1;
      transition: background 0.12s ease, transform 0.2s ease;
    }}
    .race-refresh-btn:hover {{ background: var(--accent-soft); }}
    .race-refresh-btn:disabled {{ opacity: 0.5; cursor: wait; }}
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
    .badge-drop {{
      display: inline-block;
      background: #2563eb;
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

    @media (max-width: 780px) {{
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
        <span id="refresh-status" class="refresh-status">Haetaan tuoreita peliprosentteja ja kertoimia...</span>
      </div>
      <nav class="nav-strip" aria-label="Lähdöt">
        {race_nav}
        <span id="upset-summary-pill" class="upset-summary-pill">Yllättäjiä: {upset_count}</span>
      </nav>
    </div>
  </header>

  <main>
    {races_html}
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

    async function fetchJsonWithCorsFallback(targetUrl) {{
      const sep = targetUrl.includes("?") ? "&" : "?";
      const freshUrl = `${{targetUrl}}${{sep}}_=${{Date.now()}}`;
      const candidates = [
        freshUrl,
        "https://corsproxy.io/?" + encodeURIComponent(freshUrl),
        "https://api.allorigins.win/raw?url=" + encodeURIComponent(freshUrl)
      ];
      for (const url of candidates) {{
        try {{
          const resp = await fetch(url, {{ cache: "no-store" }});
          if (!resp.ok) continue;
          return await resp.json();
        }} catch (_) {{}}
      }}
      throw new Error("Rajapintahaku epäonnistui: " + targetUrl);
    }}

    function applyRunnerUpdate(cardEl, marketPct, poolLabel, winOdds, openingOdds, isScratched) {{
      if (isScratched) {{
        cardEl.classList.add("scratched");
        cardEl.classList.remove("is-upset", "is-dropping");
        cardEl.dataset.forecast = "0.0";
        const pctEl = cardEl.querySelector(".col-pct");
        const badgeEl = cardEl.querySelector(".col-badge");
        const upsetEl = cardEl.querySelector(".upset-callout");
        const dropEl = cardEl.querySelector(".drop-callout");
        if (pctEl) pctEl.textContent = "Ennuste: 0.0 % | POISSA";
        if (badgeEl) badgeEl.innerHTML = '<span class="badge-scratched">POISSA</span>';
        if (upsetEl) upsetEl.hidden = true;
        if (dropEl) dropEl.hidden = true;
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
      let isDropping = false;
      if (effOpening && winOdds && winOdds > 0) {{
        dropPct = (effOpening - winOdds) / effOpening * 100.0;
        isDropping = dropPct > (RAVI_CONFIG.odds_drop_threshold_pct || 25.0);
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

      const dropCallout = cardEl.querySelector(".drop-callout");
      if (isDropping && dropPct !== null) {{
        cardEl.classList.add("is-dropping");
        badgeParts.push('<span class="badge-drop">KERROIN LASKUSSA</span>');
        if (dropCallout) {{
          dropCallout.hidden = false;
          dropCallout.innerHTML = `<strong>KERROIN LASKUSSA:</strong> Voittajakerroin pudonnut ${{Number(effOpening).toFixed(2)}} → ${{oddsTxt}} (-${{dropPct.toFixed(1)}} %).`;
        }}
      }} else {{
        cardEl.classList.remove("is-dropping");
        if (dropCallout) dropCallout.hidden = true;
      }}

      const badgeEl = cardEl.querySelector(".col-badge");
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
      const exps = activeScores.map(s => Math.exp((s - maxS) / 0.98));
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
      const emptyMsg = isNoviceBomb
        ? "Ei selviä Yllätys-Kaksari-hakuja tällä hetkellä"
        : "Ei selviä Kaksari-ylikertoimia tällä hetkellä";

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

      const anchorMin = RAVI_CONFIG.kaksari_anchor_min_pct ?? 25.0;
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

      const itemsHtml = top.map(p => (
        `<li class="kaksari-item">` +
        `<strong>Pari ${{p.r1}}–${{p.r2}}</strong> | ` +
        `Kerroin: <strong>${{p.marketOdds.toFixed(2)}}</strong> ` +
        `(Raja: ${{p.oddsLimit.toFixed(2)}}, Tod.näk: ${{p.probPct.toFixed(1)}} %, ` +
        `<span class="kaksari-edge">Etu: +${{Math.round(p.edgePct)}} %</span>) ` +
        `<span class="kaksari-names">(${{escHtml(p.n1)}} – ${{escHtml(p.n2)}})</span>` +
        `</li>`
      )).join("");
      contentEl.innerHTML = `<ul class="kaksari-list">${{itemsHtml}}</ul>`;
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
              }}
            }}
          }}
        }}
      }} catch (_) {{}}
    }}

    function updateUpsetCounter() {{
      let upsetCount = 0;
      document.querySelectorAll(".horse-card.is-upset:not(.scratched)").forEach(() => {{
        upsetCount += 1;
      }});
      const pill = document.getElementById("upset-summary-pill");
      if (pill) pill.textContent = `Yllättäjiä: ${{upsetCount}}`;
    }}

    async function fetchAndRenderRace(raceNum, forceFreshToto = false) {{
      const rkey = String(raceNum);
      const meta = (RAVI_CONFIG.races_meta || {{}})[rkey] || {{}};
      const tasks = [];
      let anyLiveOk = false;

      // 1. Monilähtöpeli (Toto4/5/65/75/76) – käytetään muistivälimuistia saman poolin muille lähdöille
      if (meta.toto_pool_id) {{
        tasks.push((async () => {{
          let data = (!forceFreshToto && totoPoolCache[meta.toto_pool_id]) || null;
          if (!data) {{
            const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.toto_pool_id}}/odds`;
            data = await fetchJsonWithCorsFallback(apiUrl);
            totoPoolCache[meta.toto_pool_id] = data;
          }}
          for (const item of data.odds || []) {{
            if (String(item.raceNumber) !== rkey) continue;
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
        }})().catch(() => {{}}));
      }}

      // 2. Voittaja-pelin (WIN/VOI) tuoreet kertoimet
      if (meta.win_pool_id) {{
        tasks.push((async () => {{
          const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.win_pool_id}}/odds`;
          const data = await fetchJsonWithCorsFallback(apiUrl);
          for (const item of data.odds || []) {{
            const key = `${{rkey}}-${{item.runnerNumber}}`;
            const rawOdd = item.probableOdds ?? item.probable ?? item.odds;
            const odds = rawOdd && Number(rawOdd) > 0
              ? (Number(rawOdd) >= 100 ? Number(rawOdd) / 100.0 : Number(rawOdd))
              : null;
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
        }})().catch(() => {{}}));
      }}

      // 3. Kaksari-pelin (KAK / QUINELLA) tarkat yhdistelmäkertoimet
      if (meta.kaksari_pool_id) {{
        tasks.push((async () => {{
          const apiUrl = `https://www.veikkaus.fi/api/toto-info/v1/pool/${{meta.kaksari_pool_id}}/odds`;
          const data = await fetchJsonWithCorsFallback(apiUrl);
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
          anyLiveOk = true;
        }})().catch(() => {{}}));
      }}

      await Promise.all(tasks);

      // Päivitetään heti kyseisen lähdön DOM (poisjäännit, kertoimet, Harville Kaksari)
      const hasRaceData = Object.keys(globalRunnerData).some(k => k.startsWith(`${{rkey}}-`));
      if (hasRaceData) {{
        rescaleRaceForecasts(rkey, globalRunnerData);
        document.querySelectorAll(`.horse-card[data-race="${{rkey}}"][data-runner]`).forEach(cardEl => {{
          const upd = globalRunnerData[`${{rkey}}-${{cardEl.dataset.runner}}`];
          if (upd) {{
            applyRunnerUpdate(cardEl, upd.pct, upd.label, upd.odds, upd.openingOdds, upd.scratched);
          }}
        }});
        updateRaceKaksari(rkey, globalKaksariByRace[rkey] || {{}});
        updateUpsetCounter();
      }}
      return anyLiveOk;
    }}

    async function refreshSingleRace(raceNum, btnEl) {{
      const statusEl = document.getElementById("refresh-status");
      if (btnEl) btnEl.disabled = true;
      await ensureOpeningOddsLoaded();
      await ensurePoolIdsDiscovered();
      const ok = await fetchAndRenderRace(raceNum, true);
      if (btnEl) btnEl.disabled = false;
      if (statusEl) {{
        const nowStr = new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});
        if (ok) {{
          statusEl.className = "refresh-status ok";
          statusEl.textContent = `Lähtö L${{raceNum}} päivitetty klo ${{nowStr}} (Veikkaus Live)`;
        }} else {{
          statusEl.className = "refresh-status err";
          statusEl.textContent = `Virhe lähdön L${{raceNum}} päivityksessä – tarkista yhteys.`;
        }}
      }}
    }}

    async function refreshLiveOdds() {{
      const btn = document.getElementById("refresh-odds-btn");
      const statusEl = document.getElementById("refresh-status");
      if (btn) btn.disabled = true;
      if (statusEl) {{
        statusEl.className = "refresh-status";
        statusEl.textContent = "Tarkistetaan lähtöjen tila ja seuraava lähtö...";
      }}

      Object.keys(totoPoolCache).forEach(k => delete totoPoolCache[k]);
      await ensureOpeningOddsLoaded();

      // 0. Haetaan lähtöjen tuoreet tilat (OPEN / OFFICIAL / FINISHED / CLOSED) ja päivittynyt startTime
      const racesMeta = RAVI_CONFIG.races_meta || {{}};
      if (RAVI_CONFIG.card_id) {{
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
        }} catch (_) {{}}
      }}

      const allRaceNums = Object.keys(racesMeta).map(n => parseInt(n, 10)).sort((a, b) => a - b);
      const openRaces = [];
      for (const rn of allRaceNums) {{
        if (isRaceFinished(rn)) {{
          markRaceFinished(rn); // Ei API-kutsuja ajetuille lähdöille!
        }} else {{
          openRaces.push(rn);
        }}
      }}

      if (openRaces.length === 0) {{
        if (statusEl) {{
          statusEl.className = "refresh-status warn";
          statusEl.textContent = "Kaikki päivän lähdöt on jo ajettu.";
        }}
        if (btn) btn.disabled = false;
        return;
      }}

      await ensurePoolIdsDiscovered();

      // Järjestetään avoimet lähdöt lähtöajan mukaan: ensimmäinen on seuraavaksi starttaava lähtö
      openRaces.sort((a, b) => {{
        const ma = (racesMeta[String(a)]?.start_ms) || 0;
        const mb = (racesMeta[String(b)]?.start_ms) || 0;
        return (ma - mb) || (a - b);
      }});

      const nextRace = openRaces[0];
      const remainingRaces = openRaces.slice(1);

      // PRIORITEETTI 1: Haetaan VAIN seuraavaksi starttaava lähtö heti
      const nextOk = await fetchAndRenderRace(nextRace, true);
      const nowTime = () => new Date().toLocaleTimeString("fi-FI", {{ hour: "2-digit", minute: "2-digit" }});

      if (nextOk && statusEl) {{
        statusEl.className = "refresh-status ok";
        statusEl.textContent = remainingRaces.length > 0
          ? `Seuraava lähtö (L${{nextRace}}) päivitetty klo ${{nowTime()}} – ladataan loput lähdöt taustalla...`
          : `Seuraava lähtö (L${{nextRace}}) päivitetty klo ${{nowTime()}} (Veikkaus Live)`;
      }}

      // PRIORITEETTI 2: Loput tulevat lähdöt taustalla porrastetusti (2 lähtöä kerrallaan)
      let bgOk = false;
      for (let i = 0; i < remainingRaces.length; i += 2) {{
        await new Promise(resolve => setTimeout(resolve, 40));
        const batch = remainingRaces.slice(i, i + 2);
        const results = await Promise.all(batch.map(rn => fetchAndRenderRace(rn, false)));
        if (results.some(Boolean)) bgOk = true;
      }}

      // Jos suora live-haku epäonnistui, haetaan avoimille lähdöille paikallinen toto_odds.json varalta
      let cacheTime = "";
      if (!nextOk && !bgOk) {{
        try {{
          const resp = await fetch("./toto_odds.json?t=" + Date.now(), {{ cache: "no-store" }});
          if (resp.ok) {{
            const cached = await resp.json();
            cacheTime = cached.updated_at || "";
            for (const rn of openRaces) {{
              const rkey = String(rn);
              const rObj = (cached.races || {{}})[rkey];
              if (!rObj) continue;
              if (rObj.kaksari_odds) globalKaksariByRace[rkey] = rObj.kaksari_odds;
              for (const [runnerNum, runner] of Object.entries(rObj.runners || {{}})) {{
                const key = `${{rkey}}-${{runnerNum}}`;
                const hasToto = runner.toto_pool_name && runner.toto_pool_pct !== null && runner.toto_pool_pct !== undefined;
                const winOdds = runner.win_odds || null;
                const impliedPct = winOdds && winOdds > 0 ? (100.0 / Number(winOdds)) : Number(runner.betting_share_pct || 0);
                globalRunnerData[key] = {{
                  pct: hasToto ? Number(runner.toto_pool_pct) : impliedPct,
                  label: hasToto ? runner.toto_pool_name : "Voittaja",
                  odds: winOdds,
                  openingOdds: runner.opening_win_odds || null,
                  scratched: Boolean(runner.scratched)
                }};
              }}
              rescaleRaceForecasts(rkey, globalRunnerData);
              document.querySelectorAll(`.horse-card[data-race="${{rkey}}"][data-runner]`).forEach(cardEl => {{
                const upd = globalRunnerData[`${{rkey}}-${{cardEl.dataset.runner}}`];
                if (upd) applyRunnerUpdate(cardEl, upd.pct, upd.label, upd.odds, upd.openingOdds, upd.scratched);
              }});
              updateRaceKaksari(rkey, globalKaksariByRace[rkey] || {{}});
            }}
            updateUpsetCounter();
          }}
        }} catch (_) {{}}
      }}

      if (statusEl) {{
        if (nextOk || bgOk) {{
          statusEl.className = "refresh-status ok";
          statusEl.textContent = `Kaikki tulevat lähdöt päivitetty klo ${{nowTime()}} (seuraava: L${{nextRace}}, Veikkaus Live)`;
        }} else if (cacheTime) {{
          statusEl.className = "refresh-status warn";
          statusEl.textContent = `Veikkauksen rajapinta ei vastannut – käytetään välimuistia (${{cacheTime}})`;
        }} else {{
          statusEl.className = "refresh-status err";
          statusEl.textContent = "Virhe: Veikkauksen rajapinta ei vastaa juuri nyt. Kokeile hetken kuluttua uudelleen.";
        }}
      }}

      if (btn) btn.disabled = false;
    }}

    document.addEventListener("DOMContentLoaded", () => {{
      refreshLiveOdds();
    }});
  </script>
</body>
</html>
"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    return out

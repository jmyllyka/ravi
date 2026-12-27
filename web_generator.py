"""Kevyen, mobiiliystävällisen HTML/CSS/JS-raviraportin generointi."""

from __future__ import annotations

import html
from pathlib import Path
from typing import List

from models import DailyReport, HorseAnalysis, RaceAnalysis

TRACK_COND_BADGES = {
    "hyvä": ("Hyvä / nopea rata", "cond-good"),
    "kostea": ("Kostea rata", "cond-damp"),
    "raskas": ("Raskas / kurainen rata", "cond-heavy"),
    "talvirata": ("Talvirata / polanne", "cond-winter"),
}


def _esc(val: object) -> str:
    return html.escape(str(val), quote=True)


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

    odds_str = f"{h.win_odds:.1f}" if h.win_odds else "–"
    market_edge = h.forecast_pct - h.betting_share_pct
    upset_box = (
        f'<div class="upset-callout"><strong>YLLÄTTÄJÄ:</strong> {_esc(h.upset_reason)}</div>'
        if h.is_upset
        else ""
    )

    return f"""
      {upset_box}
      <div class="meta-strip">
        <span>Lähtörata: <strong>{h.post_position}</strong> ({h.distance_m} m{f', +{h.handicap_m}m' if h.handicap_m else ''})</span>
        <span>Pelijakauma: <strong>{h.betting_share_pct:.1f} %</strong> (kerroin {odds_str})</span>
        <span>Arvoero: <strong>{market_edge:+.1f} %-yks.</strong></span>
      </div>
      <div class="factor-grid">
        {''.join(items)}
      </div>
    """


def _render_horse_row(h: HorseAnalysis) -> str:
    """
    Muodosta yksittäinen hevosrivi.

    Oletusnäkymässä näytetään VAIN:
    - Lähtönumero
    - Hevosen nimi
    - Ohjastaja
    - Ennuste-%
    - Mahdollinen selkeä YLLÄTTÄJÄ-korostusmerkki
    """
    row_id = f"r{h.race_number}-h{h.program_number}"
    if h.scratched:
        return f"""
        <div class="horse-card scratched">
          <div class="horse-row" aria-disabled="true">
            <span class="col-num">{h.program_number}</span>
            <span class="col-name">{_esc(h.horse_name)}</span>
            <span class="col-driver">{_esc(h.driver_name)}</span>
            <span class="col-badge"><span class="badge-scratched">POISSA</span></span>
            <span class="col-pct">–</span>
          </div>
        </div>
        """

    upset_badge = '<span class="badge-upset">YLLÄTTÄJÄ</span>' if h.is_upset else ""
    upset_cls = " is-upset" if h.is_upset else ""

    return f"""
    <div class="horse-card{upset_cls}">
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
        <span class="col-badge">{upset_badge}</span>
        <span class="col-pct">{h.forecast_pct:.1f} %</span>
      </button>
      <div id="panel-{row_id}" class="accordion-panel" hidden>
        {_render_factor_rows(h)}
      </div>
    </div>
    """


def _render_race_section(ra: RaceAnalysis) -> str:
    race = ra.race
    method_fi = "Autolähtö" if race.start_method == "auto" else "Volttilähtö"
    ordered_runners = sorted(ra.analyses, key=lambda x: x.program_number)
    rows_html = "\n".join(_render_horse_row(h) for h in ordered_runners)

    return f"""
    <section class="race-section" id="race-{race.race_number}">
      <header class="race-header">
        <div>
          <span class="race-tag">Lähtö {race.race_number}</span>
          <h2>{_esc(race.name)}</h2>
        </div>
        <div class="race-meta">
          <span>klo {_esc(race.start_time)}</span>
          <span>{race.distance_m} m</span>
          <span>{method_fi}</span>
        </div>
      </header>
      <div class="list-header" aria-hidden="true">
        <span class="col-num">#</span>
        <span class="col-name">Hevonen</span>
        <span class="col-driver">Ohjastaja</span>
        <span class="col-badge"></span>
        <span class="col-pct">Ennuste</span>
      </div>
      <div class="horse-list">
        {rows_html}
      </div>
    </section>
    """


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
      --upset-text: #c2410c;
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
      padding: 1rem 1.25rem 1.15rem;
      position: sticky;
      top: 0;
      z-index: 20;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.18);
    }}
    .top-inner {{
      max-width: 920px;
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
      margin-top: 0.65rem;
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

    .nav-strip {{
      margin-top: 0.75rem;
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
      max-width: 920px;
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
    .race-header h2 {{
      margin: 0.1rem 0 0;
      font-size: 1.02rem;
    }}
    .race-meta {{
      display: flex;
      gap: 0.6rem;
      font-size: 0.82rem;
      color: var(--muted);
      font-weight: 500;
    }}
    .list-header {{
      display: grid;
      grid-template-columns: 2.2rem 1.4fr 1.1fr auto 4.6rem;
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
    .horse-card.is-upset {{
      background: var(--upset-bg);
      border-left: 4px solid var(--upset-border);
    }}
    .horse-card.scratched {{
      opacity: 0.5;
      background: #f3f4f6;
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
      grid-template-columns: 2.2rem 1.4fr 1.1fr auto 4.6rem;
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
    .col-badge {{ text-align: right; }}
    .col-pct {{
      text-align: right;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      color: var(--accent);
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
      margin-bottom: 0.7rem;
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

    @media (max-width: 600px) {{
      .list-header {{ display: none; }}
      .horse-row {{
        grid-template-columns: 1.8rem 1fr auto 4.1rem;
        grid-template-areas:
          "num name badge pct"
          "num driver badge pct";
        row-gap: 0.1rem;
        padding: 0.65rem 0.75rem;
      }}
      .col-num {{ grid-area: num; }}
      .col-name {{ grid-area: name; font-size: 0.96rem; }}
      .col-driver {{ grid-area: driver; font-size: 0.82rem; color: var(--muted); }}
      .col-badge {{ grid-area: badge; }}
      .col-pct {{ grid-area: pct; font-size: 0.96rem; }}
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
      <nav class="nav-strip" aria-label="Lähdöt">
        {race_nav}
        <span class="upset-summary-pill">Yllättäjiä: {upset_count}</span>
      </nav>
    </div>
  </header>

  <main>
    {races_html}
  </main>

  <script>
    function toggleAccordion(btn) {{
      const expanded = btn.getAttribute("aria-expanded") === "true";
      const panelId = btn.getAttribute("aria-controls");
      const panel = document.getElementById(panelId);
      if (!panel) return;
      btn.setAttribute("aria-expanded", String(!expanded));
      panel.hidden = expanded;
    }}
  </script>
</body>
</html>
"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    return out

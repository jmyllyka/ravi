"""Gmail-ilmoitusten lähetys smtplib-kirjastolla ympäristömuuttujista luettavilla tunnuksilla."""

from __future__ import annotations

import html
import os
import smtplib
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

from models import DailyReport


DEFAULT_REPORT_URL = "https://jmyllyka.github.io/ravi/"


@dataclass
class EmailSummaryResult:
    """Sähköpostin muodostuksen ja lähetyksen tulos."""

    sent: bool
    subject: str
    recipient: str
    text_body: str
    html_body: str
    message: str


def build_email_bodies(report: DailyReport, report_url: Optional[str] = None) -> tuple[str, str, str]:
    """Muodosta sähköpostin otsikko, tekstiversio ja HTML-versio."""
    card = report.race_card
    w = card.weather
    link = (report_url or os.getenv("REPORT_URL") or DEFAULT_REPORT_URL).strip()

    subject = f"Raviavustaja: {card.track_name} ({card.date_str}) – {len(report.upsets)} yllättäjää"

    lines = [
        f"RAVIAVUSTAJA – {card.track_name.upper()} ({card.date_str})",
        f"Sää ja rata: {w.summary}",
        "",
        "PÄIVÄN PARHAAT TILASTOPOIKKEAMAT:",
    ]
    if report.statistical_highlights:
        lines.extend(f"• {hl}" for hl in report.statistical_highlights)
    else:
        lines.append("• Ei merkittäviä tilastopoikkeamia.")

    lines.append("")
    lines.append("TUNNISTETUT YLLÄTTÄJÄT:")
    if report.upsets:
        for u in report.upsets:
            u_pct = u.toto_pool_pct if u.toto_pool_pct is not None else u.betting_share_pct
            u_lbl = f"{u.toto_pool_name} " if u.toto_pool_name else ""
            comment_line = (
                f"\n  Tallikommentti ({u.comment_score:+d}, {u.trainer_reliability_text}): {u.comment_summary}"
                if u.comment_summary
                else ""
            )
            lines.append(
                f"• L{u.race_number} #{u.program_number} {u.horse_name} ({u.driver_name}) — "
                f"Ennuste {u.forecast_pct:.1f} % vs. {u_lbl}pelattu {u_pct:.1f} %\n"
                f"  Perustelu: {u.upset_reason}{comment_line}"
            )
    else:
        lines.append("• Ei kriteerit täyttäviä yllättäjiä tälle päivälle.")

    v_sys = report.v_game_system
    v_html_block = ""
    if v_sys and (v_sys.best_banker or v_sys.best_idea or v_sys.legs):
        lines.append("")
        lines.append(f"V-PELIN NOSTOT ({v_sys.pool_name} · runko {v_sys.total_rows} riviä):")
        v_items_html = []
        if v_sys.best_banker:
            bh = v_sys.best_banker
            bv = bh.toto_pool_pct if bh.toto_pool_pct is not None else bh.betting_share_pct
            lines.append(
                f"• 🔒 Paras varma: L{bh.race_number} #{bh.program_number} {bh.horse_name} "
                f"(Ennuste {bh.forecast_pct:.1f} % vs. pelattu {bv:.1f} %)"
            )
            v_items_html.append(
                f"<li><strong>🔒 Paras varma: L{bh.race_number} #{bh.program_number} {html.escape(bh.horse_name)}</strong> "
                f"(Ennuste {bh.forecast_pct:.1f} % vs. pelattu {bv:.1f} %)</li>"
            )
        if v_sys.best_idea:
            ih = v_sys.best_idea
            iv = ih.toto_pool_pct if ih.toto_pool_pct is not None else ih.betting_share_pct
            lines.append(
                f"• 💎 Paras ideamerkki: L{ih.race_number} #{ih.program_number} {ih.horse_name} "
                f"(Ennuste {ih.forecast_pct:.1f} % vs. pelattu {iv:.1f} %)"
            )
            v_items_html.append(
                f"<li><strong>💎 Paras ideamerkki: L{ih.race_number} #{ih.program_number} {html.escape(ih.horse_name)}</strong> "
                f"(Ennuste {ih.forecast_pct:.1f} % vs. pelattu {iv:.1f} %)</li>"
            )
        if v_sys.top_overbet:
            oh = v_sys.top_overbet
            ov = oh.toto_pool_pct if oh.toto_pool_pct is not None else oh.betting_share_pct
            lines.append(
                f"• ⚠️ Varo ylipelattua: L{oh.race_number} #{oh.program_number} {oh.horse_name} "
                f"(Pelattu {ov:.1f} % vs. ennuste {oh.forecast_pct:.1f} %)"
            )
            v_items_html.append(
                f"<li><strong>⚠️ Ylipelattu suosikki: L{oh.race_number} #{oh.program_number} {html.escape(oh.horse_name)}</strong> "
                f"(Pelattu {ov:.1f} % vs. ennuste {oh.forecast_pct:.1f} %)</li>"
            )
        if v_items_html:
            v_html_block = (
                f'<h3 style="color:#0369a1;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">'
                f'V-pelin nostot ({html.escape(v_sys.pool_name)} · runko {v_sys.total_rows} riviä)</h3>'
                f'<ul>{"".join(v_items_html)}</ul>'
            )
    comment_highlights = [
        h
        for ra in report.race_analyses
        for h in ra.analyses
        if not h.scratched and h.comment_summary and (h.comment_score or 0) >= 1
    ]
    if comment_highlights:
        lines.append("")
        lines.append("TALLIKOMMENTTIEN NOSTOT:")
        for ch in comment_highlights[:5]:
            lines.append(
                f"• L{ch.race_number} #{ch.program_number} {ch.horse_name} (valm. {ch.trainer_name}, "
                f"arvio {ch.comment_score:+d}, {ch.trainer_reliability_text}): {ch.comment_summary}"
            )

    lines.extend(["", f"Katso interaktiivinen raportti: {link}"])
    text_body = "\n".join(lines)

    highlights_html = "".join(
        f"<li>{html.escape(hl)}</li>" for hl in (report.statistical_highlights or ["Ei merkittäviä tilastopoikkeamia."])
    )
    if report.upsets:
        upsets_html = "".join(
            f"""
            <li style="margin-bottom:10px;">
              <strong>L{u.race_number} #{u.program_number} {html.escape(u.horse_name)}</strong>
              ({html.escape(u.driver_name)}) —
              <span style="color:#0f766e;font-weight:700;">Ennuste {u.forecast_pct:.1f} %</span>
              vs. {html.escape(u.toto_pool_name + ' ' if u.toto_pool_name else '')}pelattu {(u.toto_pool_pct if u.toto_pool_pct is not None else u.betting_share_pct):.1f} %<br/>
              <span style="color:#4b5563;font-size:13px;">{html.escape(u.upset_reason)}</span>
              {f'<br/><span style="color:#0f766e;font-size:12px;">Tallikommentti ({u.comment_score:+d}, {html.escape(u.trainer_reliability_text)}): {html.escape(u.comment_summary)}</span>' if u.comment_summary else ''}
            </li>
            """
            for u in report.upsets
        )
    else:
        upsets_html = "<li>Ei kriteerit täyttäviä yllättäjiä tälle päivälle.</li>"

    comments_html_items = "".join(
        f"<li><strong>L{ch.race_number} #{ch.program_number} {html.escape(ch.horse_name)}</strong> "
        f"(valm. {html.escape(ch.trainer_name)}, arvio {ch.comment_score:+d}, {html.escape(ch.trainer_reliability_text)}): "
        f"{html.escape(ch.comment_summary)}</li>"
        for ch in comment_highlights[:5]
    )
    comments_section_html = (
        f'<h3 style="color:#0f766e;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">Tallikommenttien nostot</h3><ul>{comments_html_items}</ul>'
        if comments_html_items
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html lang="fi">
<body style="font-family:Segoe UI,Arial,sans-serif;color:#111827;line-height:1.5;max-width:640px;margin:0 auto;">
  <h2 style="margin-bottom:4px;color:#0f172a;">Raviavustaja – {html.escape(card.track_name)} ({html.escape(card.date_str)})</h2>
  <p style="margin-top:0;color:#475569;font-size:14px;">{html.escape(w.summary)}</p>

  <h3 style="color:#0f766e;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">Päivän parhaat tilastopoikkeamat</h3>
  <ul>{highlights_html}</ul>

  <h3 style="color:#c2410c;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">Tunnistetut yllättäjät</h3>
  <ul>{upsets_html}</ul>

  {v_html_block}

  {comments_section_html}

  <p style="margin-top:20px;">
    <a href="{html.escape(link, quote=True)}"
       style="display:inline-block;background:#0f766e;color:#ffffff;text-decoration:none;padding:10px 16px;border-radius:8px;font-weight:600;">
      Avaa päivän interaktiivinen nettisivu
    </a>
  </p>
  <p style="font-size:12px;color:#6b7280;">Suora osoite: {html.escape(link)}</p>
</body>
</html>"""

    return subject, text_body, html_body


def send_summary_email(
    report: DailyReport,
    report_url: Optional[str] = None,
    dry_run: bool = False,
) -> EmailSummaryResult:
    """
    Lähetä tiivistelmä Gmailiin smtplib-kirjastolla.

    Lukee ympäristömuuttujat:
    - GMAIL_SENDER: lähettäjän Gmail-osoite
    - GMAIL_APP_PASSWORD: 16-merkkinen Google App Password
    - GMAIL_RECIPIENT: vastaanottajan sähköposti (oletuksena sama kuin GMAIL_SENDER)
    - REPORT_URL: suora URL päivän raporttiin (valinnainen)
    """
    sender = os.getenv("GMAIL_SENDER", "").strip()
    app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.getenv("GMAIL_RECIPIENT", "").strip() or sender

    subject, text_body, html_body = build_email_bodies(report, report_url=report_url)

    if dry_run:
        return EmailSummaryResult(
            sent=False,
            subject=subject,
            recipient=recipient or "(dry-run)",
            text_body=text_body,
            html_body=html_body,
            message="Dry-run: sähköpostia ei lähetetty.",
        )

    if not sender or not app_password:
        raise ValueError(
            "Gmail-tunnukset puuttuvat. Aseta ympäristömuuttujat GMAIL_SENDER ja GMAIL_APP_PASSWORD "
            "(katso ohjeet README.md-tiedostosta)."
        )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, app_password)
        smtp.sendmail(sender, [recipient], msg.as_string())

    return EmailSummaryResult(
        sent=True,
        subject=subject,
        recipient=recipient,
        text_body=text_body,
        html_body=html_body,
        message=f"Sähköposti lähetetty osoitteeseen {recipient}.",
    )

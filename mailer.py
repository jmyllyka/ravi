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
            lines.append(
                f"• L{u.race_number} #{u.program_number} {u.horse_name} ({u.driver_name}) — "
                f"Ennuste {u.forecast_pct:.1f} % vs. {u_lbl}pelattu {u_pct:.1f} %\n"
                f"  Perustelu: {u.upset_reason}"
            )
    else:
        lines.append("• Ei kriteerit täyttäviä yllättäjiä tälle päivälle.")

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
            </li>
            """
            for u in report.upsets
        )
    else:
        upsets_html = "<li>Ei kriteerit täyttäviä yllättäjiä tälle päivälle.</li>"

    html_body = f"""<!DOCTYPE html>
<html lang="fi">
<body style="font-family:Segoe UI,Arial,sans-serif;color:#111827;line-height:1.5;max-width:640px;margin:0 auto;">
  <h2 style="margin-bottom:4px;color:#0f172a;">Raviavustaja – {html.escape(card.track_name)} ({html.escape(card.date_str)})</h2>
  <p style="margin-top:0;color:#475569;font-size:14px;">{html.escape(w.summary)}</p>

  <h3 style="color:#0f766e;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">Päivän parhaat tilastopoikkeamat</h3>
  <ul>{highlights_html}</ul>

  <h3 style="color:#c2410c;border-bottom:1px solid #e5e7eb;padding-bottom:4px;">Tunnistetut yllättäjät</h3>
  <ul>{upsets_html}</ul>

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

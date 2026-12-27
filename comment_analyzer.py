"""Valmentaja- ja ohjastajakommenttien haku sekä analyysi Google Gemini API:lla."""

from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover
    requests = None

from models import RaceCard

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"

PUBLIC_TROTTING_FEEDS: tuple[str, ...] = (
    "https://www.mtvuutiset.fi/api/feed/rss/urheilu_ravit",
    "https://www.teivo.fi/feed",
    "https://www.oulunravit.fi/feed",
    "https://www.jokimaanravit.fi/feed",
    "https://www.mikkelinravirata.fi/feed",
    "https://www.turunhippos.fi/feed",
)

SCORE_LABELS: Dict[int, str] = {
    -2: "Vaikeuksia / keskenkuntoinen (-2)",
    -1: "Varovainen (-1)",
    0: "Neutraali (0)",
    1: "Hyvä viimeistely / toiveikas (+1)",
    2: "Huippukunto / haetaan voittoa (+2)",
}


@dataclass
class CommentAnalysis:
    """Hevoskohtainen analysoitu talli-/ohjastajakommentti."""

    race_number: int
    program_number: int
    horse_name: str
    trainer_name: str
    raw_comment: str
    summary: str
    score: int  # -2 .. +2
    source: str = "heuristic"  # "gemini", "heuristic", "demo"


def _strip_html(raw_text: str) -> str:
    """Poista HTML-tagit ja pura HTML-entiteetit siistiksi tekstiksi."""
    no_tags = re.sub(r"<[^>]+>", " ", raw_text or "")
    unescaped = html.unescape(no_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def _fetch_feed_articles(timeout_sec: float = 6.0) -> List[Dict[str, str]]:
    """Hae tuoreimmat suomenkieliset ravitiedotteet ja ennakot julkisista RSS-syötteistä."""
    articles: List[Dict[str, str]] = []
    headers = {"User-Agent": "Raviavustaja/1.0 (+https://jmyllyka.github.io/ravi/)"}

    for url in PUBLIC_TROTTING_FEEDS:
        try:
            if requests is not None:
                resp = requests.get(url, headers=headers, timeout=timeout_sec)
                if resp.status_code != 200:
                    continue
                raw_xml = resp.text
            else:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    raw_xml = resp.read().decode("utf-8", errors="ignore")

            # Korvataan yleisimmät HTML-entiteetit ennen XML-jäsennystä
            cleaned_xml = (
                raw_xml.replace("&nbsp;", " ")
                .replace("&ndash;", "–")
                .replace("&mdash;", "—")
                .replace("&rsquo;", "'")
            )
            try:
                root = ET.fromstring(cleaned_xml)
                for item in root.findall(".//item")[:8]:
                    title = _strip_html(item.findtext("title") or "")
                    desc = _strip_html(item.findtext("description") or "")
                    content_el = item.find("{http://purl.org/rss/1.0/modules/content/}encoded")
                    body = _strip_html(content_el.text if content_el is not None and content_el.text else desc)
                    articles.append({"title": title, "text": f"{title}. {body}"[:4000], "url": url})
            except ET.ParseError:
                # Kevyt regex-varajäsennys jos syötteessä on epästandardia XML:ää
                for m in re.finditer(r"<item>(.*?)</item>", cleaned_xml, flags=re.S):
                    block = m.group(1)
                    t_m = re.search(r"<title>(.*?)</title>", block, flags=re.S)
                    d_m = re.search(r"<description>(.*?)</description>", block, flags=re.S)
                    title = _strip_html(t_m.group(1) if t_m else "")
                    desc = _strip_html(d_m.group(1) if d_m else "")
                    articles.append({"title": title, "text": f"{title}. {desc}"[:4000], "url": url})
        except Exception as exc:
            logger.debug("Syötteen %s haku ohitettiin: %s", url, exc)
    return articles


def _extract_horse_snippets_from_articles(
    race_card: RaceCard,
    articles: List[Dict[str, str]],
) -> Dict[tuple[int, int], str]:
    """Poimi uutisista ja ennakoista hevoskohtaiset lauseet nimen perusteella."""
    found: Dict[tuple[int, int], str] = {}
    if not articles:
        return found

    for race in race_card.races:
        for horse in race.runners:
            if horse.scratched:
                continue
            # Poistetaan mahdollinen maatunnus esim. "(SE)"
            base_name = re.sub(r"\s*\([A-Z]{2,3}\)\s*$", "", horse.name).strip()
            if len(base_name) < 4:
                continue
            pattern = re.compile(re.escape(base_name), re.IGNORECASE)
            snippets: List[str] = []
            for art in articles:
                txt = art.get("text", "")
                if pattern.search(txt):
                    # Poimi ympäröivät virkkeet hevosen maininnan ympäriltä
                    sentences = re.split(r"(?<=[.!?])\s+", txt)
                    for idx, sent in enumerate(sentences):
                        if pattern.search(sent):
                            window = " ".join(sentences[max(0, idx - 1) : min(len(sentences), idx + 2)])
                            snippets.append(window)
                            break
            if snippets:
                found[(race.race_number, horse.program_number)] = " ".join(snippets)[:600]
    return found


def _heuristic_comment_analysis(
    race_number: int,
    program_number: int,
    horse_name: str,
    trainer_name: str,
    raw_comment: str,
) -> CommentAnalysis:
    """Varalla toimiva suomenkielinen avainsana-analyysi, jos GEMINI_API_KEY ei ole käytössä."""
    low = raw_comment.lower()
    score = 0

    strong_pos = ("huippukunto", "haetaan voittoa", "erittäin vahva", "tähtää voittoon", "parhaassa kunnossa", "luottavainen")
    mild_pos = ("hyvä viimeistely", "toiveikas", "nousukunto", "pirteä", "hyvältä tuntuu", "taistelee", "pärjää")
    mild_neg = ("varovainen", "rahoille", "haetaan ehjää", "tasainen", "katsellaan", "nätillä ajolla")
    strong_neg = ("vaikeuksia", "keskenkuntoinen", "tauon jäljiltä kesken", "ongelmia", "ei parhaimmillaan", "laukkariski")

    if any(w in low for w in strong_pos):
        score = 2
    elif any(w in low for w in strong_neg):
        score = -2
    elif any(w in low for w in mild_pos):
        score = 1
    elif any(w in low for w in mild_neg):
        score = -1

    # Tiivistetään ensimmäiseen selkeään virkkeeseen
    first_sentence = re.split(r"(?<=[.!?])\s+", raw_comment.strip())[0]
    summary = first_sentence[:220] if first_sentence else raw_comment[:220]
    return CommentAnalysis(
        race_number=race_number,
        program_number=program_number,
        horse_name=horse_name,
        trainer_name=trainer_name,
        raw_comment=raw_comment,
        summary=summary,
        score=score,
        source="heuristic",
    )


def _call_gemini_batch(
    items: List[Dict[str, Any]],
    api_key: str,
    timeout_sec: float = 20.0,
) -> List[Dict[str, Any]]:
    """Kutsu Google Gemini API:a (gemini-2.5-flash) rakenteisella JSON-tulosteella."""
    prompt = (
        "Olet suomalaisen raviurheilun asiantuntija. Analysoi alla olevat hevoskohtaiset tallikommentit ja ennakot.\n"
        "Palauta JSON-taulukko, jossa jokaiselle syötteen hevoselle on objekti kentillä:\n"
        '- "race_number": kokonaisluku\n'
        '- "program_number": kokonaisluku\n'
        '- "summary": tiivistetty kommentti täsmälleen yhtenä selkeänä suomenkielisenä lauseena\n'
        '- "score": kokonaisluku asteikolla:\n'
        "    -2 = vaikeuksia / keskenkuntoinen\n"
        "    -1 = varovainen / rahasija tavoitteena\n"
        "     0 = neutraali\n"
        "     1 = hyvä viimeistely / toiveikas\n"
        "     2 = huippukunto / haetaan voittoa\n\n"
        f"Syötedata:\n{json.dumps(items, ensure_ascii=False)}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "race_number": {"type": "INTEGER"},
                        "program_number": {"type": "INTEGER"},
                        "summary": {"type": "STRING"},
                        "score": {"type": "INTEGER"},
                    },
                    "required": ["race_number", "program_number", "summary", "score"],
                },
            },
        },
    }

    url = f"{GEMINI_ENDPOINT}?key={api_key}"
    if requests is not None:
        resp = requests.post(url, json=body, timeout=timeout_sec)
        resp.raise_for_status()
        payload = resp.json()
    else:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

    candidates = payload.get("candidates") or []
    if not candidates:
        return []
    text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "[]")
    parsed = json.loads(text)
    return parsed if isinstance(parsed, list) else []


def analyze_card_comments(
    race_card: RaceCard,
    fetch_feeds: bool = True,
    extra_comments: Optional[Dict[tuple[int, int], str]] = None,
) -> Dict[tuple[int, int], CommentAnalysis]:
    """
    Hae tallikommentit ja ennakot hevosille ja analysoi ne Gemini API:lla (tai varamallilla).

    Palauttaa hakemiston {(race_number, program_number): CommentAnalysis}.
    """
    raw_by_runner: Dict[tuple[int, int], str] = {}

    # 1. Lähtölistalla mukana olevat kommentit (esim. Veikkaus/Heppa/demo/JSON)
    for race in race_card.races:
        for horse in race.runners:
            if not horse.scratched and getattr(horse, "raw_comment", ""):
                raw_by_runner[(race.race_number, horse.program_number)] = horse.raw_comment

    # 2. Julkiset suomalaiset ravi-RSS-syötteet ja ennakot
    if fetch_feeds:
        articles = _fetch_feed_articles()
        extracted = _extract_horse_snippets_from_articles(race_card, articles)
        for k, snippet in extracted.items():
            raw_by_runner.setdefault(k, snippet)

    # 3. Mahdolliset manuaaliset / testikommentit
    if extra_comments:
        raw_by_runner.update(extra_comments)

    if not raw_by_runner:
        return {}

    runner_lookup: Dict[tuple[int, int], tuple[str, str]] = {}
    for race in race_card.races:
        for horse in race.runners:
            trainer = horse.trainer or horse.driver.name
            runner_lookup[(race.race_number, horse.program_number)] = (horse.name, trainer)

    results: Dict[tuple[int, int], CommentAnalysis] = {}
    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if api_key:
        batch_items = [
            {
                "race_number": rn,
                "program_number": pn,
                "horse_name": runner_lookup[(rn, pn)][0],
                "trainer_name": runner_lookup[(rn, pn)][1],
                "comment": txt,
            }
            for (rn, pn), txt in raw_by_runner.items()
            if (rn, pn) in runner_lookup
        ]
        # Ajetaan enintään 30 hevosta kerrallaan Geminiin
        for i in range(0, len(batch_items), 30):
            chunk = batch_items[i : i + 30]
            try:
                gemini_rows = _call_gemini_batch(chunk, api_key)
                for row in gemini_rows:
                    key = (int(row["race_number"]), int(row["program_number"]))
                    if key not in runner_lookup:
                        continue
                    h_name, t_name = runner_lookup[key]
                    clamped_score = max(-2, min(2, int(row["score"])))
                    results[key] = CommentAnalysis(
                        race_number=key[0],
                        program_number=key[1],
                        horse_name=h_name,
                        trainer_name=t_name,
                        raw_comment=raw_by_runner.get(key, ""),
                        summary=str(row["summary"]).strip(),
                        score=clamped_score,
                        source="gemini",
                    )
            except Exception as exc:
                logger.warning("Gemini-kommenttianalyysi epäonnistui (%s), käytetään varamallia.", exc)

    # Täydennetään mahdolliset puuttuvat rivit heuristisella analyysillä
    for key, txt in raw_by_runner.items():
        if key not in results and key in runner_lookup:
            h_name, t_name = runner_lookup[key]
            results[key] = _heuristic_comment_analysis(key[0], key[1], h_name, t_name, txt)

    return results

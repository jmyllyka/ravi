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

from data_fetcher import fetch_veikkaus_tips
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
    """Hevoskohtainen analysoitu talli-/ohjastajakommentti tai vihje."""

    race_number: int
    program_number: int
    horse_name: str
    trainer_name: str
    raw_comment: str
    summary: str
    score: int  # -2 .. +2
    source: str = "heuristic"  # "gemini", "heuristic", "demo"
    running_signal: str = ""  # "positive", "negative" tai ""
    running_impact: Optional[float] = None  # +0.12..+0.18 tai -0.18..-0.12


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


POSITIVE_RUNNING_PHRASES: tuple[str, ...] = (
    "jäi pussiin",
    "jämähti pussiin",
    "pussiin",
    "pussissa",
    "jämähti",
    "vaille vapaata kiritilaa",
    "voimia jäljellä",
    "voimia jäi",
    "voimia talteen",
    "tilaa liian myöhään",
    "terävä lopetus",
    "terävästi",
    "loppumetrit terävästi",
    "treenitietojen mukaan parantaa",
    "treenitietojen mukaan parannusta",
    "epäonninen juoksu",
    "epäonnisesti",
)

NEGATIVE_RUNNING_PHRASES: tuple[str, ...] = (
    "taipui keulasta",
    "väsyi pahoin",
    "ei vakuuttanut",
    "väsyi lopussa",
    "ei riittänyt",
)

NEGATION_WORDS: tuple[str, ...] = (
    "ei",
    "eikä",
    "ilman",
    "enää",
    "tuskin",
)

NEGATIVE_LEADING_CONTEXT_FOR_KEULA: tuple[str, ...] = (
    "taipui",
    "väsyi",
    "hyytyi",
    "luovutti",
    "antautui",
)

# Varaukset, epävarmuustekijät ja negatiiviset havainnot, jotka estävät +1/+2-arvosanan antamisen
CAVEAT_UNCERTAINTY_PHRASES: tuple[str, ...] = (
    "nahkea",
    "nahkeahko",
    "arvoitus",
    "pieni arvoitus",
    "kysymysmerkki",
    "kysymyksiä",
    "haastava",
    "haastavaa",
    "haastavalta",
    "haastava paikka",
    "paikka on hieman haastava",
    "paikka on haastava",
    "haastavalta paikalta",
    "hieman haastava",
    "hankala",
    "hankalaa",
    "ikävä",
    "laukkaillut",
    "laukkailee",
    "saattaa laukata",
    "mikäli",
    "tarvitsee startin",
    "kaipaa startin",
    "startti alle",
    "startti alla",
    "sija olisi hyvä",
    "rahoille",
    "katsotaan",
    "katsellaan",
    "voisi riittää, mutta",
    "parhaimmillaan voisi riittää",
    "riittää, mutta",
    "epävarma",
    "varovainen",
    "ehjää juoksua",
    "haetaan ehjää",
    "vain tasainen",
    "tasapaksu",
    "pikkusaumat",
    "vaisu",
    "tuskin",
    "ei ole odotuksia",
    "ei pysynyt",
    "jäähdyttelee",
    "nätillä ajolla",
    "normaalia heikommat",
    "vaikeuksia",
    "keskenkuntoinen",
    "tauon jäljiltä kesken",
    "ongelmia",
    "ei parhaimmillaan",
    "laukkariski",
)

# Piilevät pussiin jäämiset, joissa "mutta" esittelee positiivisen estesignaalin eikä suoritustasovarauksen
_BOXED_IN_AFTER_MUTTA: tuple[str, ...] = (
    "jämähti",
    "jäi pussiin",
    "pussiin",
    "pussissa",
    "voimia jäljellä",
    "voimia jäi",
    "voimia talteen",
    "vaille vapaata kiritilaa",
    "tilaa liian myöhään",
    "epäonninen",
    "epäonnisesti",
)


def _has_non_negated_phrase(
    text_low: str,
    phrase: str,
    negation_window_words: int = 5,
    blocked_prev_words: tuple[str, ...] = (),
) -> bool:
    """
    Tarkista esiintyykö `phrase` tekstissä ilman kieltosanaa ("ei", "eikä", "ilman",
    "ei ollut" tms.) enintään `negation_window_words` sanaa aiemmin samassa lauseessa.
    """
    if not phrase or phrase not in text_low:
        return False

    start = 0
    while True:
        idx = text_low.find(phrase, start)
        if idx == -1:
            return False

        # Rajataan tarkastelu edelliseen lausemerkkiin asti
        prefix = text_low[:idx]
        clause_break = max(prefix.rfind("."), prefix.rfind("!"), prefix.rfind("?"), prefix.rfind(";"))
        clause_prefix = prefix[clause_break + 1 :] if clause_break != -1 else prefix
        prev_words = re.findall(r"[a-zåäö0-9]+", clause_prefix)
        recent_words = prev_words[-negation_window_words:]

        # Tarkista kieltoilmaukset (yksittäiset sanat tai "ei ollut" / "eikä ollut" + 1..5 sanaa)
        is_negated = any(nw in recent_words for nw in NEGATION_WORDS)
        if not is_negated and len(prev_words) > negation_window_words:
            # Kattaa myös muodon "eikä voitto ollut tuon jälkeen missään vaiheessa uhattuna"
            extended = prev_words[-(negation_window_words + 2) :]
            if any(w in {"eikä", "ei"} for w in extended) and "ollut" in extended:
                is_negated = True
        if not is_negated and blocked_prev_words:
            if any(bw in prev_words[-3:] for bw in blocked_prev_words):
                is_negated = True

        if not is_negated:
            return True
        start = idx + len(phrase)


def _has_caveat_or_uncertainty(text: str) -> bool:
    """Tarkista sisältääkö kommentti varauksia, epävarmuutta tai negatiivisia havaintoja."""
    low = (text or "").lower()
    if not low:
        return False
    if any(_has_non_negated_phrase(low, phrase) for phrase in CAVEAT_UNCERTAINTY_PHRASES):
        return True
    if any(_has_non_negated_phrase(low, phrase) for phrase in NEGATIVE_RUNNING_PHRASES):
        return True
    # "mutta"-varaus estää +1/+2-arvion, paitsi kun se koskee pussiin jäämistä ("mutta jämähti pussiin")
    for m in re.finditer(r"\bmutta\b", low):
        tail = low[m.end() :]
        end_candidates = [pos for sep in (".", "!", "?", ";", "|") if (pos := tail.find(sep)) != -1]
        clause_after = tail[: min(end_candidates)] if end_candidates else tail
        if not any(bp in clause_after for bp in _BOXED_IN_AFTER_MUTTA):
            return True
    return False


def detect_running_comment_signal(text: str) -> tuple[str, Optional[float]]:
    """
    Tunnista juoksunkulkuun ja piilevään vireeseen viittaavat vihjefraasit.

    Palauttaa (running_signal, running_impact), jossa vaikutus on:
    - positiivinen: +0.12 .. +0.18
    - negatiivinen: -0.18 .. -0.12
    """
    low = (text or "").lower()
    if not low:
        return "", None

    pos_hits = sum(1 for phrase in POSITIVE_RUNNING_PHRASES if phrase in low)
    neg_hits = sum(1 for phrase in NEGATIVE_RUNNING_PHRASES if _has_non_negated_phrase(low, phrase))

    if pos_hits > neg_hits and pos_hits > 0:
        impact = round(min(0.18, 0.14 + 0.03 * (pos_hits - 1)), 2)
        return "positive", impact
    if neg_hits > pos_hits and neg_hits > 0:
        impact = round(max(-0.18, -0.14 - 0.03 * (neg_hits - 1)), 2)
        return "negative", impact
    return "", None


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

    strong_pos = (
        "huippukunto",
        "huippukunnossa",
        "tosi kova luotto",
        "kova luotto",
        "voittaa normaalijuoksulla",
        "parantaa paljon",
        "haetaan voittoa",
        "erittäin vahva",
        "tähtää voittoon",
        "parhaassa kunnossa",
        "luottavainen",
        "ylivoimainen",
        "helppo voitto",
        "keulavoitto",
        "hyvässä iskussa",
        "onnistunee vaivatta",
        "ei kierrettävissä",
        "todella vakuuttava",
        "erittäin vakuuttava",
        "vakuuttava johtavan rinnalta",
        "vakuuttava",
        "vakuuttavasti",
        "lujaa loppuun",
    )
    mild_pos = (
        "hyvä viimeistely",
        "toiveikas",
        "nousukunto",
        "nousukunnossa",
        "pirteä",
        "hyvältä tuntuu",
        "taistelee",
        "pärjää",
        "matsissa",
        "voittomatsissa",
        "kärkimatsissa",
        "normaalia paremmat",
        "pitämään kärkipaikan",
        "keulapaikalle",
        "keulapaikan",
        "johtopaikan",
        "johtopaikalle",
        "puolustaminen onnistunee",
        "vaivatta",
        "hikinen iltapuhde",
        "hyvä kakkonen",
        "mukavasti kakkoseksi",
        "vahva kakkonen",
        "kiriin",
        "omaan kiriinsä",
        "täräytti",
        "helposti",
        "ei ollut uhattuna",
        "missään vaiheessa uhattuna",
        "terävästi",
        "loppumetrit terävästi",
        "jäi pussiin",
        "jämähti pussiin",
        "pussiin",
        "kiristi",
        "vahva lopetus",
        "parantaa",
        "parannusta on luvassa",
        "vahvasti peleissä mukana",
        "kunnossa",
    )
    # Huom. "uhattuna" ja pelkkä yleissana "tasainen" jätetty pois väärien hälytysten välttämiseksi
    mild_neg = (
        "varovainen",
        "rahoille",
        "haetaan ehjää",
        "ehjää juoksua",
        "vain tasainen",
        "tasapaksu",
        "katsellaan",
        "katsotaan",
        "nätillä ajolla",
        "normaalia heikommat",
        "nahkea",
        "nahkeahko",
        "arvoitus",
        "haastava",
        "haastavaa",
        "haastavalta",
        "hankala",
        "hankalaa",
        "ikävä",
        "laukkaillut",
        "tarvitsee startin",
        "kaipaa startin",
        "startti alla",
        "sija olisi hyvä",
        "epävarma",
        "kysymysmerkki",
        "vaisu",
        "tuskin",
        "ei ole odotuksia",
        "ei pysynyt",
    )
    strong_neg = (
        "vaikeuksia",
        "keskenkuntoinen",
        "tauon jäljiltä kesken",
        "ongelmia",
        "ei parhaimmillaan",
        "laukkariski",
    )

    has_flame = "🔥" in raw_comment
    starts_with_flame = raw_comment.lstrip().startswith("🔥")
    _idiom_neg_pos = {"ei ollut uhattuna", "missään vaiheessa uhattuna", "ei kierrettävissä"}
    strong_pos_hits = sum(
        1 for w in strong_pos if (w in low if w in _idiom_neg_pos else _has_non_negated_phrase(low, w))
    )
    # Poistetaan jo POSITIVE_RUNNING_PHRASES-listassa käsitellyt osumat, ettei esim. "parantaa" tuplalasketa
    low_no_running = low
    for rp in POSITIVE_RUNNING_PHRASES:
        low_no_running = low_no_running.replace(rp, " ")
    non_running_mild = tuple(w for w in mild_pos if w not in POSITIVE_RUNNING_PHRASES)
    mild_pos_hits = sum(
        1
        for w in non_running_mild
        if (w in low_no_running if w in _idiom_neg_pos else _has_non_negated_phrase(low_no_running, w))
    )
    if _has_non_negated_phrase(low, "keulasta", blocked_prev_words=NEGATIVE_LEADING_CONTEXT_FOR_KEULA):
        mild_pos_hits += 1
    if has_flame:
        mild_pos_hits += 1
        if starts_with_flame:
            mild_pos_hits += 1

    strong_neg_hits = sum(1 for w in strong_neg if _has_non_negated_phrase(low, w))
    mild_neg_hits = sum(1 for w in mild_neg if _has_non_negated_phrase(low, w))

    running_signal, running_impact = detect_running_comment_signal(raw_comment)
    non_running_pos_hits = 2 * strong_pos_hits + mild_pos_hits

    pos_points = non_running_pos_hits + (1 if running_signal == "positive" else 0)
    neg_points = 2 * strong_neg_hits + mild_neg_hits + (1 if running_signal == "negative" else 0)
    net = pos_points - neg_points

    if net >= 2 and (strong_pos_hits > 0 or (non_running_pos_hits >= 3 and neg_points == 0)):
        score = 2
    elif net > 0:
        score = 1
    elif net <= -2 and (strong_neg_hits > 0 or (neg_points >= 3 and pos_points == 0)):
        score = -2
    elif net < 0:
        score = -1

    # Tiukka varaus-/epävarmuussuoja: jos tekstissä on varauksia tai epävarmuutta,
    # arvosana saa olla korkeintaan 0 tai -1 — paitsi jos vihjetekstin pääosa alkaa 🔥-liekillä
    # ilman omaa varausta ja varaus ("mutta") tulee vasta erillisestä [Tallikommentti]-osasta.
    tip_only = raw_comment.split("[Tallikommentti]", 1)[0]
    if _has_caveat_or_uncertainty(raw_comment) and score >= 0:
        if starts_with_flame and strong_pos_hits > 0 and not _has_caveat_or_uncertainty(tip_only) and strong_neg_hits == 0:
            score = 1
        else:
            score = -1 if neg_points > pos_points else 0

    # Poimitaan tiivistelmään mieluiten se virke, jossa juoksunkulku-/vihjesignaali mainitaan.
    # Vältetään pilkkomista suomen kielen järjestyslukujen ("3.", "22.11.") kohdalta.
    sentences = [s.strip() for s in re.split(r"(?<!\d)(?<=[.!?])\s+", raw_comment.strip()) if s.strip()]
    best_idx = 0
    target_phrases = POSITIVE_RUNNING_PHRASES + NEGATIVE_RUNNING_PHRASES
    for idx, sent in enumerate(sentences):
        s_low = sent.lower()
        if any(p in s_low for p in target_phrases):
            best_idx = idx
            break

    if sentences:
        picked = [sentences[best_idx]]
        if len(picked[0]) < 85 and best_idx + 1 < len(sentences):
            picked.append(sentences[best_idx + 1])
        summary = " ".join(picked)[:200]
    else:
        summary = raw_comment.strip()[:200]
    return CommentAnalysis(
        race_number=race_number,
        program_number=program_number,
        horse_name=horse_name,
        trainer_name=trainer_name,
        raw_comment=raw_comment,
        summary=summary,
        score=score,
        source="heuristic",
        running_signal=running_signal,
        running_impact=running_impact,
    )


def _call_gemini_batch(
    items: List[Dict[str, Any]],
    api_key: str,
    timeout_sec: float = 20.0,
) -> List[Dict[str, Any]]:
    """Kutsu Google Gemini API:a (gemini-2.5-flash) rakenteisella JSON-tulosteella."""
    prompt = (
        "Olet suomalaisen raviurheilun asiantuntija. Analysoi alla olevat hevoskohtaiset tallikommentit, "
        "Toto-vihjetekstit (🔥-liekki merkitsee vihjaajan pääideaa) ja edellisten juoksujen juoksuselostukset.\n"
        "Tunnista erityisesti piilevät juoksunkulkusignaalit sekä vahvat keula-/kirisignaalit:\n"
        '- POSITIIVISET (nostavat arviota vain jos ei varauksia): "🔥" (vihjeen alussa), "todella vakuuttava", "erittäin vakuuttava", '
        '"vakuuttava johtavan rinnalta", "matsissa", "voittomatsissa", "kärkimatsissa", "jäi pussiin", "voimia jäljellä", '
        '"tilaa liian myöhään", "terävä lopetus", "treenitietojen mukaan parantaa", "epäonninen juoksu", "keulapaikalle", "johtopaikan", '
        '"onnistunee vaivatta", "vakuuttavasti", "lujaa loppuun", "ei kierrettävissä", "hyvä kakkonen". '
        '(Huom: sana "saattaa" neutraalissa juoksuarviossa kuten "saattaa saada jo kunnioitusta" ei nollaa vahvaa "todella vakuuttava" -arviota.)\n'
        '- NEGATIIVISET / VARAUKSET (rajoittavat tai laskevat arviota): "taipui keulasta", "väsyi pahoin", "ei vakuuttanut", '
        '"nahkea", "arvoitus", "haastava paikka", "tarvitsee startin", "sija olisi hyvä", "katsotaan", '
        '"parhaimmillaan voisi riittää, mutta...".\n\n'
        "TIUKAT PISTEYTYSSÄÄNNÖT (NOUDATA EHDOTTOMASTI):\n"
        '1. +2 (Huippukunto / haetaan voittoa): Anna +2 VAIN silloin, kun kommentti on yksiselitteisen luottavainen ja täysin ilman varauksia '
        '(esim. "huippukunnossa", "tosi kova luotto", "voittaa normaalijuoksulla", "parantaa paljon").\n'
        '2. Varaukset ja epävarmuus: Jos kommentissa on vähänkään varauksia, epävarmuutta tai negatiivisia havaintoja '
        '(esim. "nahkea", "arvoitus", "haastava paikka", "tarvitsee startin", "sija olisi hyvä", "katsotaan", '
        '"parhaimmillaan voisi riittää, mutta..."), arvosana saa olla KORKEINTAAN 0 tai -1 — EI KOSKAAN +1 tai +2.\n'
        "3. Erota valmentajan kommentti ja toimittajan/vihjaajan arvio: jos valmentaja ei ole luvannut huippukuntoa ja "
        "vihjaaja/toimittaja mainitsee epävarmuuden tai haastavan lähtöpaikan/vireen, pisteytä varovaisesti (0 tai -1).\n\n"
        "Palauta JSON-taulukko, jossa jokaiselle syötteen hevoselle on objekti kentillä:\n"
        '- "race_number": kokonaisluku\n'
        '- "program_number": kokonaisluku\n'
        '- "summary": tiivistetty kommentti yhtenä ytimekkäänä suomenkielisenä lauseena (mainitse rata/juoksunkulku jos annettu, esim. "Jäi pussiin Bodenissa, parantaa")\n'
        '- "score": kokonaisluku asteikolla:\n'
        "    -2 = vaikeuksia / keskenkuntoinen / taipui selvästi\n"
        "    -1 = varovainen / rahasija tavoitteena / heikko tai nahkea viime juoksu / epävarma tai haastava paikka\n"
        "     0 = neutraali tai kaksijakoinen / varauksia sisältävä arvio\n"
        "     1 = hyvä viimeistely / toiveikas / piilevä vahva juoksu (ilman varauksia)\n"
        "     2 = yksiselitteinen huippukunto / kova luotto / haetaan voittoa (täysin ilman varauksia)\n"
        '- "running_signal": "positive", "negative" tai "none" riippuen siitä, löytyykö tekstistä piilevä juoksunkulkusignaali\n\n'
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
                        "running_signal": {"type": "STRING"},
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

    # 2. Veikkauksen Toto-vihjeet sekä julkiset suomalaiset ravi-RSS-syötteet
    if fetch_feeds:
        if getattr(race_card, "source", "veikkaus") != "demo":
            veikkaus_tips = fetch_veikkaus_tips(
                date_str=race_card.date_str,
                card_id=getattr(race_card, "card_id", None),
                track_name=race_card.track_name,
            )
            for k, tip_txt in veikkaus_tips.items():
                if k in raw_by_runner:
                    if tip_txt not in raw_by_runner[k]:
                        raw_by_runner[k] = f"{raw_by_runner[k]} | {tip_txt}".strip()
                else:
                    raw_by_runner[k] = tip_txt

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
                    raw_txt = raw_by_runner.get(key, "")
                    summary_txt = str(row["summary"]).strip()
                    clamped_score = max(-2, min(2, int(row["score"])))
                    tip_only = raw_txt.split("[Tallikommentti]", 1)[0]
                    if clamped_score > 0 and (_has_caveat_or_uncertainty(raw_txt) or _has_caveat_or_uncertainty(summary_txt)):
                        if raw_txt.lstrip().startswith("🔥") and not _has_caveat_or_uncertainty(tip_only):
                            clamped_score = 1
                        else:
                            clamped_score = 0
                    run_sig, run_imp = detect_running_comment_signal(f"{raw_txt} {summary_txt}")
                    gem_sig = str(row.get("running_signal") or "").strip().lower()
                    if not run_sig and gem_sig in {"positive", "negative"}:
                        run_sig = gem_sig
                        run_imp = 0.15 if gem_sig == "positive" else -0.15
                    results[key] = CommentAnalysis(
                        race_number=key[0],
                        program_number=key[1],
                        horse_name=h_name,
                        trainer_name=t_name,
                        raw_comment=raw_txt,
                        summary=summary_txt,
                        score=clamped_score,
                        source="gemini",
                        running_signal=run_sig,
                        running_impact=run_imp,
                    )
            except Exception as exc:
                logger.warning("Gemini-kommenttianalyysi epäonnistui (%s), käytetään varamallia.", exc)

    # Täydennetään mahdolliset puuttuvat rivit heuristisella analyysillä
    for key, txt in raw_by_runner.items():
        if key not in results and key in runner_lookup:
            h_name, t_name = runner_lookup[key]
            results[key] = _heuristic_comment_analysis(key[0], key[1], h_name, t_name, txt)

    return results


def get_trainer_broadcast_profile(
    trainer_name: str,
    trainer_stats_path: Optional[Any] = None,
    trainer_records: Optional[List[Dict[str, Any]]] = None,
) -> tuple[float, str]:
    """Hae valmentajan lähetyskommenttikerroin ja kategoria trainer_stats.jsonista tai historiasta."""
    from pathlib import Path
    from trainer_tracker import compute_broadcast_multiplier, compute_trainer_reliability, load_trainer_stats

    t_clean = (trainer_name or "").strip()
    if not t_clean:
        return 1.18, "Neutraali"

    if trainer_stats_path is not None:
        stats_data = load_trainer_stats(Path(trainer_stats_path))
        trainers_map = stats_data.get("trainers") or {}
        if isinstance(trainers_map, dict):
            entry = trainers_map.get(t_clean)
            if entry is None:
                low = t_clean.lower()
                for k, v in trainers_map.items():
                    if str(k).strip().lower() == low:
                        entry = v
                        break
            if isinstance(entry, dict) and entry.get("broadcast_multiplier"):
                return float(entry["broadcast_multiplier"]), str(entry.get("category") or "Neutraali")

    if trainer_records is not None:
        rel = compute_trainer_reliability(trainer_records, t_clean)
        return compute_broadcast_multiplier(rel)

    return 1.18, "Neutraali"

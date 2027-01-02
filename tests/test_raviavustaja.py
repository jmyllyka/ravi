"""Yksikkötestit Suomen raviavustaja-järjestelmän moduuleille (toimii sekä unittestillä että pytestillä)."""

from __future__ import annotations

import os
import smtplib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auto_calibrate import enrich_history_outcomes_from_hippos, run_monthly_calibration  # noqa: E402
from analyzer import (  # noqa: E402
    NOVICE_BOMB_TITLE,
    NOVICE_WARNING_TEXT,
    analyze_race,
    analyze_race_card,
    classify_race_segment,
    compute_kaksari_value_picks,
    get_kaksari_recommendation_tier,
    is_official_kaksari_tier,
)
from backtest import (  # noqa: E402
    BacktestRaceRecord,
    RaceOutcome,
    _strip_future_starts,
    evaluate_backtest,
    reconstruct_and_analyze_chronologically,
)
from comment_analyzer import (  # noqa: E402
    CommentAnalysis,
    _call_gemini_batch,
    _heuristic_comment_analysis,
    analyze_card_comments,
    detect_running_comment_signal,
)
from trainer_tracker import (  # noqa: E402
    compute_trainer_reliability,
    record_card_comments,
    update_historical_outcomes,
)
from tracks import is_major_track  # noqa: E402
from data_fetcher import (  # noqa: E402
    VeikkausTotoClient,
    _is_runner_scratched,
    _parse_driver_stats_text,
    build_demo_race_card,
    parse_veikkaus_tips_payload,
    estimate_track_condition,
)
from mailer import send_summary_email  # noqa: E402
from main import (  # noqa: E402
    _apply_opening_odds,
    _save_race_archive,
    _select_active_race_card,
    _update_predictions_history,
    compute_live_tracking_stats,
)
from models import DriverStats, HorseAnalysis, HorseEntry, PastStart, Race, RaceAnalysis, RaceCard, WeatherInfo  # noqa: E402
from upset_detector import build_daily_report, build_v_game_system, classify_v_game_runners, detect_upsets  # noqa: E402
from web_generator import generate_web_report  # noqa: E402


class TestRaviavustaja(unittest.TestCase):
    def test_track_condition_estimation(self) -> None:
        self.assertEqual(estimate_track_condition(-5.0, -3.0, 0.5, 0.0), "talvirata")
        self.assertEqual(estimate_track_condition(6.0, 5.5, 12.0, 1.0), "raskas")
        self.assertEqual(estimate_track_condition(8.0, 7.0, 3.2, 0.5), "kostea")
        self.assertEqual(estimate_track_condition(18.0, 16.5, 0.2, 0.0), "hyvä")

    def test_forecast_probabilities_sum_to_100(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        analyses = analyze_race_card(card)
        self.assertEqual(len(analyses), len(card.races))
        for ra in analyses:
            active_sum = sum(h.forecast_pct for h in ra.analyses if not h.scratched)
            self.assertLess(abs(active_sum - 100.0), 0.2)

    def test_winter_shoe_rule_vs_summer_shoe_removal(self) -> None:
        winter_weather = WeatherInfo(
            "Vermo", 60.2, 24.8, -3.0, 0.5, -2.5, -3.0, 0.0, 3.0, "Pouta", "talvirata", "Talvi"
        )
        summer_weather = WeatherInfo(
            "Vermo", 60.2, 24.8, 18.0, 0.2, 16.0, 18.0, 0.0, 2.5, "Pouta", "hyvä", "Kesä"
        )

        horse = HorseEntry(
            program_number=1,
            name="Kenkätesti",
            age=5,
            home_track="Vermo",
            driver=DriverStats("Kuski", 500, 75, 180, 100, 20, 45),
            post_position=2,
            distance_m=2120,
            current_shoeing="//",
            prev_shoeing="CC",
            betting_share_pct=5.0,
            past_starts=[
                PastStart("2026-06-01", "Vermo", 2120, "auto", 3, 1, False, False, 73.5, "hyvä", "//"),
                PastStart("2026-05-15", "Vermo", 2120, "auto", 4, 4, False, False, 74.6, "hyvä", "CC"),
            ],
        )
        race = Race(1, "Testi", "18:00", 2120, "auto", 3000, "Vermo", [horse])

        winter_res = analyze_race(race, RaceCard("2026-12-27", "Vermo", "H", winter_weather, [race])).analyses[0]
        summer_res = analyze_race(race, RaceCard("2026-07-15", "Vermo", "H", summer_weather, [race])).analyses[0]

        self.assertIn("Talvikenkäpakko", winter_res.factors["shoeing"].summary)
        self.assertGreater(summer_res.factors["shoeing"].score, winter_res.factors["shoeing"].score)
        self.assertIn("kengät pois", summer_res.positive_signals)

    def test_layoff_needs_run_vs_fresh_returner(self) -> None:
        weather = WeatherInfo("Teivo", 61.5, 23.6, 14.0, 0.0, 14.0, 14.0, 0.0, 2.0, "Selkeää", "hyvä", "Hyvä")

        fresh_horse = HorseEntry(
            program_number=1,
            name="Tauko-Tähti",
            age=6,
            home_track="Teivo",
            driver=DriverStats("Kuski A", 400, 60, 150, 80, 15, 35),
            post_position=1,
            betting_share_pct=5.0,
            past_starts=[
                PastStart("2026-05-01", "Teivo", 2100, "auto", 2, 1, False, False, 74.0, "hyvä", "CC"),
                PastStart("2026-03-01", "Teivo", 2100, "auto", 3, 2, False, False, 74.3, "hyvä", "CC"),
                PastStart("2026-01-10", "Teivo", 2100, "auto", 4, 1, False, False, 74.5, "hyvä", "CC"),
            ],
        )
        rusty_horse = HorseEntry(
            program_number=2,
            name="Ruoste-Risto",
            age=6,
            home_track="Vermo",
            driver=DriverStats("Kuski B", 400, 40, 110, 40, 4, 10),
            post_position=7,
            betting_share_pct=25.0,
            past_starts=[
                PastStart("2026-05-01", "Vermo", 2100, "auto", 5, 2, False, False, 74.1, "hyvä", "CC"),
                PastStart("2026-04-15", "Vermo", 2100, "auto", 6, 9, False, False, 75.8, "hyvä", "CC"),
                PastStart("2026-02-10", "Vermo", 2100, "auto", 4, 2, False, False, 74.3, "hyvä", "CC"),
                PastStart("2026-01-25", "Vermo", 2100, "auto", 3, 8, False, False, 75.7, "hyvä", "CC"),
                PastStart("2025-11-20", "Vermo", 2100, "auto", 2, 3, False, False, 74.6, "hyvä", "CC"),
            ],
        )
        race = Race(1, "Taukolähtö", "18:00", 2100, "auto", 3000, "Teivo", [fresh_horse, rusty_horse])
        ra = analyze_race(race, RaceCard("2026-07-01", "Teivo", "T", weather, [race]))

        self.assertGreater(ra.analyses[0].factors["layoff"].score, 0.1)
        self.assertLess(ra.analyses[1].factors["layoff"].score, -0.1)
        self.assertIn("startin alle", ra.analyses[1].factors["layoff"].summary)

    def test_upset_detector_flags_underbet_horse_with_signals(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        analyses = analyze_race_card(card)
        upsets = detect_upsets(analyses, min_forecast_pct=15.0, max_betting_pct=6.0)
        self.assertGreaterEqual(len(upsets), 1)
        for u in upsets:
            self.assertTrue(u.is_upset)
            self.assertGreater(u.forecast_pct, 15.0)
            self.assertLess(u.betting_share_pct, 6.0)
            self.assertGreaterEqual(len(u.positive_signals), 2)
            self.assertIn("Positiiviset signaalit", u.upset_reason)

    def test_web_generator_outputs_clean_accordion_html(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        for h in card.races[0].runners:
            h.toto_pool_name = "Toto65"
            h.toto_pool_pct = h.betting_share_pct
        analyses = analyze_race_card(card)
        report = build_daily_report(card, analyses)
        report.race_analyses[0].analyses[0].opening_win_odds = 12.0
        report.race_analyses[0].analyses[0].win_odds = 8.5
        report.race_analyses[0].analyses[0].odds_drop_pct = 29.2
        report.race_analyses[0].analyses[0].is_odds_dropping = True
        # Lähtö 1 on ajettu (OFFICIAL), Lähtö 2 on avoin (OPEN)
        report.race_analyses[0].race.race_status = "OFFICIAL"
        report.race_analyses[1].race.race_status = "OPEN"
        # Lähtö 2 ei kuulu monilähtöpeliin -> näytetään kerroin ja 100/kerroin (impl. 25.0 %)
        report.race_analyses[1].analyses[0].win_odds = 4.0
        with tempfile.TemporaryDirectory() as tmp_dir:
            out = generate_web_report(report, Path(tmp_dir) / "index.html")
            content = out.read_text(encoding="utf-8")
            self.assertIn("Raviavustaja – Vermo", content)
            self.assertIn("YLLÄTTÄJÄ", content)
            self.assertNotIn("KERROIN LASKUSSA", content)
            self.assertNotIn("badge-drop", content)
            self.assertIn("avaus 12.00", content)
            self.assertIn("Kerroin: 8.50", content)
            self.assertIn("Kerroin: 4.00 (impl. 25.0 %)", content)
            self.assertIn("Ajettu", content)
            self.assertIn("race-finished", content)
            self.assertIn("refreshSingleRace(2, this)", content)
            self.assertNotIn("refreshSingleRace(1, this)", content)
            self.assertIn("isRaceFinished", content)
            self.assertIn("fetchAndRenderRace", content)
            self.assertIn("updateRaceStartTimeDisplay", content)
            self.assertIn("race-start-time", content)
            # Varmistetaan ettei lähtöä koskaan ohiteta pelkän kellonajan perusteella
            self.assertNotIn("startMs + 5 * 60 * 1000", content)
            self.assertIn("Tallikommentti &amp; Kuntoarvio", content)
            self.assertIn("toggleAccordion", content)
            self.assertIn("Taukoanalyysi", content)
            self.assertIn("Kengitys &amp; varusteet", content)
            self.assertIn("Päivitä kertoimet ja peliprosentit", content)
            self.assertIn("refreshLiveOdds", content)
            self.assertIn("(Toto65)", content)
            self.assertIn("toto_odds.json", content)
            self.assertIn("opening_odds.json", content)
            self.assertIn("rescaleRaceForecasts", content)
            self.assertIn("line-through", content)
            self.assertIn("Kaksari-ylikertoimet", content)
            self.assertIn("kaksari_anchor_min_pct", content)
            self.assertIn("Ei selviä Kaksari-ylikertoimia tällä hetkellä", content)
            self.assertIn("updateRaceKaksari", content)

    def test_harville_kaksari_calculation_and_filtering(self) -> None:
        # #1 (40 %) ja #2 (35 %) ovat ankkureita (>= 25 %), #3 (14 %) ja #5 (11 %) haastajia (< 25 %)
        horses = [
            HorseAnalysis(1, 1, "Suosikki", "Kuski A", 1, 2100, 0, 40.0, 2.5, 1.0, 40.0, scratched=False),
            HorseAnalysis(1, 2, "Haastaja", "Kuski B", 2, 2100, 0, 35.0, 3.0, 0.8, 35.0, scratched=False),
            HorseAnalysis(1, 3, "Kolmas", "Kuski C", 3, 2100, 0, 14.0, 7.0, 0.2, 14.0, scratched=False),
            HorseAnalysis(1, 5, "Viides", "Kuski E", 5, 2100, 0, 11.0, 9.0, 0.1, 11.0, scratched=False),
            HorseAnalysis(1, 4, "Poisjäänyt", "Kuski D", 4, 2100, 0, 0.0, None, -99.0, 0.0, scratched=True),
        ]
        # Harville P(1, 2) = 0.40 * (0.35 / 0.60) + 0.35 * (0.40 / 0.65) = 0.44872 -> Raja ~ 2.23
        market = {"1-2": 3.20, "1-3": 8.00, "2-3": 6.50, "3-5": 80.0, "1-4": 50.0}
        picks = compute_kaksari_value_picks(
            horses, market_odds_map=market, min_prob_pct=4.0, max_odds_limit=25.0, min_ev=1.10, max_picks=5
        )

        self.assertTrue(any(p.runner1 == 1 and p.runner2 == 2 for p in picks))
        self.assertFalse(any(p.runner2 == 4 for p in picks))
        # Pari 3-5 hylätään vaikka EV olisi suuri, koska kumpikaan ei ole >= 25 % ankkuri
        self.assertFalse(any(p.runner1 == 3 and p.runner2 == 5 for p in picks))
        p12 = next(p for p in picks if p.runner1 == 1 and p.runner2 == 2)
        self.assertAlmostEqual(p12.prob_pct, 44.9, places=1)
        self.assertAlmostEqual(p12.odds_limit, 2.23, places=2)
        self.assertGreaterEqual(p12.expected_value or 0.0, 1.40)

        # Vaihtoehto D oletussuodatus: Ankkuri >= 29 %, P >= 10 %, EV >= 1.10, max 2 paria
        strict_picks = compute_kaksari_value_picks(horses, market_odds_map={"1-2": 2.60, "1-3": 8.00, "2-3": 10.00, "3-5": 80.0})
        self.assertLessEqual(len(strict_picks), 2)
        self.assertTrue(all((p.expected_value or 0.0) >= 1.10 and p.prob_pct >= 10.0 for p in strict_picks))
        self.assertFalse(any(p.runner1 == 3 and p.runner2 == 5 for p in strict_picks))

        # 27 % ei enää riitä ankkuriksi uudella 29 % rajalla
        mid_horses = [
            HorseAnalysis(1, 1, "Melkein", "Kuski A", 1, 2100, 0, 27.0, 3.5, 0.5, 27.0, scratched=False),
            HorseAnalysis(1, 2, "Kakkosheppa", "Kuski B", 2, 2100, 0, 26.0, 3.8, 0.4, 26.0, scratched=False),
            HorseAnalysis(1, 3, "Kolmas", "Kuski C", 3, 2100, 0, 24.0, 4.1, 0.3, 24.0, scratched=False),
            HorseAnalysis(1, 4, "Neljas", "Kuski D", 4, 2100, 0, 23.0, 4.3, 0.2, 23.0, scratched=False),
        ]
        self.assertEqual(compute_kaksari_value_picks(mid_horses, market_odds_map={"1-2": 10.0}), [])

    def test_kaksari_odds_parsing_ignores_zero_amount_and_converts_hundredths(self) -> None:
        client = VeikkausTotoClient()
        mock_payload = {
            "odds": [
                {"runnerNumber1": 2, "runnerNumber2": 7, "probable": 1840, "amount": 1200},
                {"runnerNumber1": 1, "runnerNumber2": 3, "probable": 500, "amount": 0},
                {"runnerNumber1": 4, "runnerNumber2": 5, "probable": 0, "amount": 500},
                {"runnerNumber1": 1, "runnerNumber2": 6, "probable": 845, "amount": 29600, "scratched": True},
            ]
        }
        with patch.object(client, "_get_json", return_value=mock_payload):
            res = client._fetch_kaksari_odds(123456)
        self.assertEqual(res, {"2-7": 18.4})

    def test_backtest_evaluation_and_leakage_prevention(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        race = card.races[0]
        # Lisätään keinotekoinen tulevaisuuden startti, joka täytyy siivota ennen analyysiä
        race.runners[0].past_starts.insert(
            0, PastStart("2026-07-15", "Vermo", 2120, "auto", 1, 1, False, False, 71.0, "hyvä", "CC")
        )
        _strip_future_starts(race, "2026-07-15")
        self.assertTrue(all(ps.date < "2026-07-15" for ps in race.runners[0].past_starts))

        ra = analyze_race(race, card)
        h1, h2 = ra.analyses[0], ra.analyses[1]
        r1, r2 = sorted((h1.program_number, h2.program_number))
        picks = compute_kaksari_value_picks(
            ra.analyses, {f"{r1}-{r2}": 15.0}, min_prob_pct=4.0, max_odds_limit=25.0, min_ev=1.10, anchor_min_pct=0.0
        )
        rec = BacktestRaceRecord(
            date_str="2026-07-15",
            track_name="Vermo",
            race=race,
            analyses=ra.analyses,
            outcome=RaceOutcome(race.race_number, 1, (r1, r2), {r1, r2}, 15.0),
            kaksari_picks=picks,
        )
        summary = evaluate_backtest([rec])
        self.assertEqual(summary["total_races"], 1)
        self.assertGreaterEqual(summary["total_bets"], 1)
        self.assertGreater(summary["return_pct"], 0.0)

    def test_comment_analyzer_gemini_mock_and_trainer_reliability_weighting(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)

        # Mockataan Gemini REST API -vastaus
        mock_gemini_resp = [{"race_number": 1, "program_number": 2, "summary": "Hevonen on elämänsä kunnossa ja hakee voittoa.", "score": 2}]
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), patch(
            "comment_analyzer._call_gemini_batch", return_value=mock_gemini_resp
        ):
            cmap = analyze_card_comments(card, fetch_feeds=False)
        self.assertIn((1, 2), cmap)
        self.assertEqual(cmap[(1, 2)].score, 2)
        self.assertEqual(cmap[(1, 2)].source, "gemini")

        # Rakennetaan valmentajalle Markku Nieminen korkea luotettavuushistoria (4/4 Top-3, 3/4 Top-2)
        good_history = [
            {"date": "2026-07-01", "track": "Vermo", "race_number": 1, "race_id": 101, "program_number": 1, "trainer": "Markku Nieminen", "score": 2, "evaluated": True, "placement": 1, "top2_hit": True, "top3_hit": True},
            {"date": "2026-07-05", "track": "Vermo", "race_number": 2, "race_id": 102, "program_number": 2, "trainer": "Markku Nieminen", "score": 2, "evaluated": True, "placement": 2, "top2_hit": True, "top3_hit": True},
            {"date": "2026-07-08", "track": "Teivo", "race_number": 3, "race_id": 103, "program_number": 3, "trainer": "Markku Nieminen", "score": 1, "evaluated": True, "placement": 1, "top2_hit": True, "top3_hit": True},
            {"date": "2026-07-10", "track": "Vermo", "race_number": 4, "race_id": 104, "program_number": 4, "trainer": "Markku Nieminen", "score": 2, "evaluated": True, "placement": 3, "top2_hit": False, "top3_hit": True},
        ]
        # Ja heikosti osuvalle valmentajalle huono historia (0/4 Top-3)
        bad_history = [
            {"date": f"2026-07-0{i}", "track": "Vermo", "race_number": i, "race_id": 200 + i, "program_number": 1, "trainer": "Katteeton Lupailija", "score": 2, "evaluated": True, "placement": 8, "top2_hit": False, "top3_hit": False}
            for i in range(1, 5)
        ]

        rel_good = compute_trainer_reliability(good_history, "Markku Nieminen")
        rel_bad = compute_trainer_reliability(bad_history, "Katteeton Lupailija")
        self.assertTrue(rel_good.is_reliable)
        self.assertFalse(rel_bad.is_reliable)
        self.assertGreater(rel_good.reliability_multiplier, rel_bad.reliability_multiplier)

        ra_good = analyze_race(card.races[0], card, comment_map=cmap, trainer_records=good_history)
        h2 = next(h for h in ra_good.analyses if h.program_number == 2)
        self.assertIn("luotettavan valmentajan +2 kuntoarvio", h2.positive_signals)
        self.assertTrue(h2.trainer_is_reliable)
        self.assertIn("comment", h2.factors)

        # Testataan aiempien arvioiden tulospäivitys (update_historical_outcomes)
        pending = []
        record_card_comments(pending, card, cmap)
        self.assertEqual(len(pending), 2)
        pending[0]["race_id"] = 999
        mock_client = MagicMock()
        mock_client._get_json.return_value = {
            "raceStatus": "OFFICIAL",
            "results": [{"position": 1, "startNumber": pending[0]["program_number"]}],
        }
        updated = update_historical_outcomes(pending, "2026-07-15", client=mock_client)
        self.assertEqual(updated, 1)
        self.assertTrue(pending[0]["evaluated"])
        self.assertTrue(pending[0]["top2_hit"])

    def test_major_track_filtering(self) -> None:
        for name in ("Vermo", "Teivo", "Turku", "Jyväskylä", "Tornio", "Ylivieska"):
            self.assertTrue(is_major_track(name))
        self.assertFalse(is_major_track("Kajaani", has_t_pools=False))
        self.assertTrue(is_major_track("Kajaani", has_t_pools=True))
        for small in ("Riihimäki", "Loviisa", "Vieremä", "Kokemäki", "Härmä", "Kauhava", "Kausala", "Suonenjoki"):
            self.assertFalse(is_major_track(small))

    def test_scratch_detection_renormalization_and_inner_lane_shift(self) -> None:
        self.assertTrue(_is_runner_scratched({"scratched": True}))
        self.assertTrue(_is_runner_scratched({"nonRunner": True}))
        self.assertTrue(_is_runner_scratched({"status": "SCRATCHED"}))
        self.assertFalse(_is_runner_scratched({"scratched": False, "status": "OPEN"}))

        card_base = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        ra_base = analyze_race(card_base.races[0], card_base)
        base_post6 = next(h for h in ra_base.analyses if h.program_number == 6)

        # Jää pois sisäradan hevonen #1 ja #2 -> hevonen #6 (rata 6) siirtyy lähemmäs sisärataa (efektiivinen rata 4)
        card_scr = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        card_scr.races[0].runners[0].scratched = True
        card_scr.races[0].runners[1].scratched = True
        ra_scr = analyze_race(card_scr.races[0], card_scr)

        h1 = next(h for h in ra_scr.analyses if h.program_number == 1)
        h6 = next(h for h in ra_scr.analyses if h.program_number == 6)
        self.assertTrue(h1.scratched)
        self.assertEqual(h1.forecast_pct, 0.0)
        self.assertGreater(h6.factors["post_position"].score, base_post6.factors["post_position"].score)
        self.assertIn("efektiivinen rata 4", h6.factors["post_position"].summary)

        active_sum = sum(h.forecast_pct for h in ra_scr.analyses if not h.scratched)
        self.assertLess(abs(active_sum - 100.0), 0.2)

    def test_opening_odds_drop_detection(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        # Asetetaan avauskerroin 12.0 ensimmäisellä ajolla
        card.races[0].runners[0].win_odds = 12.0
        report1 = build_daily_report(card, analyze_race_card(card))
        with tempfile.TemporaryDirectory() as tmp_dir:
            opening_file = Path(tmp_dir) / "opening_odds.json"
            _apply_opening_odds(report1, opening_file)
            self.assertFalse(report1.race_analyses[0].analyses[0].is_odds_dropping)

            # Toisella ajolla samana päivänä avauskerroin ja -29.2 % erotus tallentuvat neutraalina infona ilman KERROIN LASKUSSA -liputusta
            card.races[0].runners[0].win_odds = 8.5
            report2 = build_daily_report(card, analyze_race_card(card))
            _apply_opening_odds(report2, opening_file)
            h0 = report2.race_analyses[0].analyses[0]
            self.assertEqual(h0.opening_win_odds, 12.0)
            self.assertFalse(h0.is_odds_dropping)
            self.assertGreater(h0.odds_drop_pct or 0.0, 25.0)
            from upset_detector import extract_statistical_highlights

            hl = extract_statistical_highlights(report2.race_analyses, report2.upsets)
            self.assertFalse(any("KERROIN LASKUSSA" in item for item in hl))

    def test_mailer_sends_with_mocked_smtp(self) -> None:
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        report = build_daily_report(card, analyze_race_card(card))

        mock_smtp = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_smtp
        mock_ctx.__exit__.return_value = False

        env_patch = {
            "GMAIL_SENDER": "test@gmail.com",
            "GMAIL_APP_PASSWORD": "abcdabcdabcdabcd",
            "GMAIL_RECIPIENT": "dest@gmail.com",
        }
        with patch.dict(os.environ, env_patch, clear=False), patch.object(
            smtplib, "SMTP_SSL", MagicMock(return_value=mock_ctx)
        ):
            res = send_summary_email(report)
            self.assertTrue(res.sent)
            self.assertEqual(res.recipient, "dest@gmail.com")
            mock_smtp.login.assert_called_once_with("test@gmail.com", "abcdabcdabcdabcd")
            mock_smtp.sendmail.assert_called_once()
            self.assertIn("https://jmyllyka.github.io/ravi/", res.text_body)
            self.assertIn('href="https://jmyllyka.github.io/ravi/"', res.html_body)


    def test_veikkaus_driver_stats_and_past_starts_parsing(self) -> None:
        ds = _parse_driver_stats_text("Ville Pohjola", "9196 975-930-976 3208817 €")
        self.assertEqual(ds.overall_starts, 9196)
        self.assertEqual(ds.overall_wins, 975)
        self.assertEqual(ds.overall_places, 975 + 930 + 976)

        client = VeikkausTotoClient()
        starts = client._parse_past_starts(
            [
                {
                    "shortMeetDate": "05.06.26",
                    "trackName": "Ku",
                    "distance": 2100,
                    "kmTime": "22,5",
                    "result": "10",
                    "frontShoes": "HAS_SHOES",
                    "rearShoes": "NO_SHOES",
                    "specialCart": "NO",
                },
                {
                    "shortMeetDate": "13.11.26",
                    "trackName": "O",
                    "distance": 2120,
                    "kmTime": "-",
                    "result": "hpl",
                    "frontShoes": "HAS_SHOES",
                    "rearShoes": "HAS_SHOES",
                    "specialCart": "YES",
                },
            ]
        )
        # Uusin ensin
        self.assertEqual(starts[0].date, "2026-11-13")
        self.assertTrue(starts[0].is_dq)
        self.assertTrue(starts[0].is_gallop)
        self.assertIn("jenkkikärryt", starts[0].equipment)
        self.assertEqual(starts[1].date, "2026-06-05")
        self.assertEqual(starts[1].placement, 10)
        self.assertEqual(starts[1].shoeing, "C/")

    def test_chronological_history_reconstruction_and_predictions_ledger(self) -> None:
        w = WeatherInfo("Vermo", 60.2, 24.8, 12.0, 0.0, 12.0, 12.0, 0.0, 2.0, "Pouta", "hyvä", "Hyvä")
        h_jan = HorseEntry(
            program_number=1,
            name="Rekonstruktio-Ruusu",
            age=6,
            home_track="Vermo",
            driver=DriverStats("Kuski A", 400, 60, 150, 80, 15, 35),
            post_position=2,
            current_shoeing="CC",
            prev_shoeing="CC",
            current_equipment=[],
            prev_equipment=[],
            betting_share_pct=15.0,
            win_odds=5.5,
            past_starts=[],
        )
        r_jan = Race(1, "Talvilähtö", "18:00", 2100, "auto", 3000, "Vermo", [h_jan], race_id=101, race_status="OFFICIAL")
        o_jan = RaceOutcome(1, 101, (1, 2), {1, 2}, 8.5, {1, 2}, {1: 1})
        c_jan = RaceCard("2026-01-10", "Vermo", "H", w, [r_jan], card_id=10)

        h_feb = HorseEntry(
            program_number=4,
            name="Rekonstruktio-Ruusu",
            age=6,
            home_track="Vermo",
            driver=DriverStats("Kuski A", 400, 60, 150, 80, 15, 35),
            post_position=4,
            current_shoeing="C/",
            prev_shoeing="C/",
            current_equipment=["jenkkikärryt"],
            prev_equipment=[],
            betting_share_pct=12.0,
            win_odds=6.8,
            past_starts=[],
        )
        r_feb = Race(2, "Helmikuu", "18:30", 2100, "auto", 3000, "Vermo", [h_feb], race_id=202, race_status="OFFICIAL")
        o_feb = RaceOutcome(2, 202, (2, 4), {2, 4}, 12.0, {2, 4}, {4: 2})
        c_feb = RaceCard("2026-02-05", "Teivo", "T", w, [r_feb], card_id=20)

        recs = reconstruct_and_analyze_chronologically([(c_feb, [r_feb], [o_feb]), (c_jan, [r_jan], [o_jan])])
        feb_rec = next(r for r in recs if r.date_str == "2026-02-05")
        jan_rec = next(r for r in recs if r.date_str == "2026-01-10")

        self.assertEqual(len(jan_rec.race.runners[0].past_starts), 0)
        self.assertEqual(len(feb_rec.race.runners[0].past_starts), 1)
        self.assertEqual(feb_rec.race.runners[0].past_starts[0].date, "2026-01-10")
        self.assertEqual(feb_rec.race.runners[0].past_starts[0].placement, 1)
        self.assertEqual(feb_rec.race.runners[0].prev_shoeing, "CC")

        # Ennustehistorian lukitus ja päivitys
        card = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        card.card_id = 777
        card.races[0].race_status = "OPEN"
        report1 = build_daily_report(card, analyze_race_card(card))
        orig_pct = report1.race_analyses[0].analyses[0].forecast_pct

        with tempfile.TemporaryDirectory() as tmp_dir:
            hist_file = Path(tmp_dir) / "predictions_history.json"
            _update_predictions_history(report1, hist_file, client=None, settle_past=False)
            card.races[0].race_status = "OFFICIAL"
            report2 = build_daily_report(card, analyze_race_card(card))
            report2.race_analyses[0].analyses[0].forecast_pct = 99.9
            res = _update_predictions_history(report2, hist_file, client=None, settle_past=False)
            saved_r1 = res["cards"][0]["races"][0]
            self.assertTrue(saved_r1["prediction_locked"])
            self.assertEqual(saved_r1["runners"][0]["forecast_pct"], orig_pct)
            self.assertIn("factor_scores", saved_r1["runners"][0])

    def test_auto_calibrate_respects_10pct_safety_bounds(self) -> None:
        import json

        races = []
        for idx in range(25):
            races.append(
                {
                    "race_number": idx + 1,
                    "kaksari_picks": [{"pair": "1-2", "prob_pct": 12.0, "odds_limit": 8.0, "market_odds": 10.0, "ev": 1.25}],
                    "runners": [
                        {
                            "program_number": 1,
                            "scratched": False,
                            "factor_scores": {"form": 0.9, "layoff": 0.0, "shoeing": 0.2, "home_driver": -0.4, "post_position": 0.3, "weather_season": 0.0},
                        },
                        {
                            "program_number": 2,
                            "scratched": False,
                            "factor_scores": {"form": 0.7, "layoff": 0.0, "shoeing": 0.1, "home_driver": -0.3, "post_position": 0.2, "weather_season": 0.0},
                        },
                        {
                            "program_number": 3,
                            "scratched": False,
                            "factor_scores": {"form": -0.5, "layoff": 0.1, "shoeing": -0.1, "home_driver": 0.8, "post_position": -0.3, "weather_season": 0.0},
                        },
                    ],
                    "outcome": {"top2_pair": [1, 2], "placements": {"1": 1, "2": 2}, "kaksari_payout": 5.0},
                }
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            hist_path = Path(tmp_dir) / "predictions_history.json"
            weights_path = Path(tmp_dir) / "model_weights.json"
            hist_path.write_text(json.dumps({"cards": [{"date_str": "2026-12-27", "races": races}]}), encoding="utf-8")

            res = run_monthly_calibration(history_path=hist_path, weights_path=weights_path, min_races=20, monthly_once=True)
            self.assertTrue(res.updated)
            self.assertGreater(res.kaksari_roi_pct, 0.0)
            for k, new_w in res.new_weights.items():
                old_w = res.old_weights[k]
                self.assertGreaterEqual(new_w, old_w * 0.90 - 1e-6)
                self.assertLessEqual(new_w, old_w * 1.10 + 1e-6)

            # Saman kuukauden toinen kutsu ei tee muutosta (monthly_once=True)
            res2 = run_monthly_calibration(history_path=hist_path, weights_path=weights_path, min_races=20, monthly_once=True)
            self.assertFalse(res2.updated)

    def test_breed_and_novice_segment_weights_and_warning(self) -> None:
        self.assertEqual(classify_race_segment("Lämminveriset ryhmäajo 2140 m enintään 1500 e."), ("warmblood", "novice"))
        self.assertEqual(classify_race_segment("Kylmäveriset tasoitusajo 2100 m p. 45 000e"), ("coldblood", "experienced"))

        w = WeatherInfo("Vermo", 60.2, 24.8, 12.0, 0.0, 12.0, 12.0, 0.0, 2.0, "Pouta", "hyvä", "Hyvä")
        h1 = HorseEntry(
            program_number=1,
            name="Aloittelija-Alfa",
            age=4,
            home_track="Vermo",
            driver=DriverStats("Teemu Okkolin", 1000, 110, 350, 100, 15, 35),
            trainer="Matti Meikäläinen",
            post_position=2,
            betting_share_pct=5.0,
            win_odds=15.0,
            past_starts=[
                PastStart("2026-12-10", "Vermo", 2100, "auto", 2, 2, False, False, 89.0, "hyvä", "CC"),
            ],
        )
        h2 = HorseEntry(
            program_number=2,
            name="Aloittelija-Beeta",
            age=4,
            home_track="Teivo",
            driver=DriverStats("Kuski B", 500, 50, 150, 40, 4, 12),
            trainer="Teppo Testaaja",
            post_position=4,
            betting_share_pct=8.0,
            win_odds=11.0,
            past_starts=[
                PastStart("2026-12-12", "Teivo", 2100, "auto", 4, 4, False, False, 90.0, "hyvä", "CC"),
            ],
        )
        # Molemmat aloittelijoita alle 25 %? Pakotetaan vielä 3. suosikki niin h1+h2 molemmat alle 25 %, tai testataan Yllätys-Kaksari
        h3 = HorseEntry(
            program_number=3,
            name="Suosikki-Gamma",
            age=5,
            home_track="Vermo",
            driver=DriverStats("Huippukuski C", 1200, 260, 600, 300, 80, 170),
            trainer="Huippukuski C",
            post_position=1,
            betting_share_pct=55.0,
            win_odds=1.7,
            past_starts=[
                PastStart("2026-12-15", "Vermo", 2100, "auto", 1, 1, False, False, 85.0, "hyvä", "CC"),
                PastStart("2026-12-01", "Vermo", 2100, "auto", 3, 1, False, False, 85.5, "hyvä", "CC"),
            ],
        )
        race = Race(
            1,
            "Kylmäveriset ryhmäajo 2140 m enintään 2000 e.",
            "18:00",
            2140,
            "auto",
            1000,
            "Vermo",
            [h1, h2, h3],
            kaksari_odds={"1-2": 65.0},
        )
        cmap = {(1, 1): CommentAnalysis(1, 1, "Aloittelija-Alfa", "Matti Meikäläinen", "Hyvä treeni", "Hyvä viimeistely", 2, "test")}
        card = RaceCard("2026-12-27", "Vermo", "H", w, [race])
        ra = analyze_race(race, card, comment_map=cmap)
        self.assertTrue(ra.is_novice_race)
        self.assertEqual(ra.uncertainty_warning, NOVICE_WARNING_TEXT)
        self.assertEqual(ra.segment_breed, "Suomenhevoset")
        self.assertEqual(ra.segment_tier, "Aloittelijat")
        h1_res = next(a for a in ra.analyses if a.program_number == 1)
        self.assertIn("SH-aloittelijaspesialisti", h1_res.positive_signals)
        self.assertIn("puhdas ravaaja", h1_res.positive_signals)
        self.assertIn("Kotialueen etu", h1_res.factors["home_driver"].summary)
        # Varmistetaan Tuomas Pakkasen +0.06 kotialue-etu (Kuopio vs Oulu)
        tp = HorseEntry(1, "Pakkanen-Testi", 4, "Kuopio", DriverStats("Tuomas Pakkanen", 500, 50, 150, 0, 0, 0), trainer="Muu", post_position=1, betting_share_pct=8.0, win_odds=10.0)
        tp_race = Race(1, "Kylmäveriset ryhmäajo 2100 m enintään 2000 e.", "18:00", 2100, "auto", 1000, "Kuopio", [tp])
        ra_tp_home = analyze_race(tp_race, RaceCard("2026-12-27", "Kuopio", "KU", w, [tp_race]))
        tp_race_away = Race(1, "Kylmäveriset ryhmäajo 2100 m enintään 2000 e.", "18:00", 2100, "auto", 1000, "Oulu", [tp])
        ra_tp_away = analyze_race(tp_race_away, RaceCard("2026-12-27", "Oulu", "O", w, [tp_race_away]))
        self.assertAlmostEqual(
            ra_tp_home.analyses[0].factors["home_driver"].score - ra_tp_away.analyses[0].factors["home_driver"].score,
            0.06,
            places=3,
        )
        # Yllätys-Kaksari poimii alipelatun parin 1-2 ilman >=25 % ankkurivaatimusta
        self.assertTrue(any(p.runner1 == 1 and p.runner2 == 2 for p in ra.kaksari_value_picks))

        with tempfile.TemporaryDirectory() as tmp_dir:
            out = generate_web_report(build_daily_report(card, [ra]), Path(tmp_dir) / "index.html")
            html = out.read_text(encoding="utf-8")
            self.assertIn(NOVICE_WARNING_TEXT, html)
            self.assertIn(NOVICE_BOMB_TITLE, html)
            self.assertIn("kaksari_bomb_min_ev", html)
            self.assertIn("badge-novice-warn", html)

    def test_v_game_system_builder_and_live_tracker_stats(self) -> None:
        import json

        w = WeatherInfo("Vermo", 60.2, 24.8, 12.0, 0.0, 12.0, 12.0, 0.0, 2.0, "Pouta", "hyvä", "Hyvä")
        # Luodaan 4-kohteinen Toto4-runko: K1 selvä varma, K2 ylipelattu suosikki + ideamerkki
        r1 = Race(1, "Lämminveriset ryhmäajo", "18:00", 2100, "auto", 3000, "Vermo", [], toto_pool_name="Toto4", toto_pool_id=501)
        a1 = [
            HorseAnalysis(1, 1, "Varma-Veikko", "Kuski A", 1, 2100, 0, 38.0, 2.3, 1.2, 42.0, toto_pool_name="Toto4", toto_pool_pct=38.0),
            HorseAnalysis(1, 2, "Haastaja", "Kuski B", 2, 2100, 0, 22.0, 4.5, 0.5, 22.0, toto_pool_name="Toto4", toto_pool_pct=22.0),
            HorseAnalysis(1, 3, "Kolmas", "Kuski C", 3, 2100, 0, 40.0, 3.0, 0.3, 36.0, toto_pool_name="Toto4", toto_pool_pct=40.0),
        ]
        r2 = Race(2, "Lämminveriset voltti", "18:25", 2100, "volt", 3000, "Vermo", [], toto_pool_name="Toto4", toto_pool_id=501)
        a2 = [
            HorseAnalysis(2, 1, "Kupla-Kuningas", "Kuski D", 1, 2100, 0, 48.0, 1.9, 0.4, 24.0, toto_pool_name="Toto4", toto_pool_pct=48.0),
            HorseAnalysis(2, 2, "Idea-Ilona", "Kuski E", 2, 2100, 0, 10.0, 9.5, 0.7, 25.0, toto_pool_name="Toto4", toto_pool_pct=10.0),
            HorseAnalysis(2, 3, "Tasainen", "Kuski F", 3, 2100, 0, 20.0, 5.0, 0.6, 26.0, toto_pool_name="Toto4", toto_pool_pct=20.0),
            HorseAnalysis(2, 4, "Neljäs", "Kuski G", 4, 2100, 0, 22.0, 4.5, 0.5, 25.0, toto_pool_name="Toto4", toto_pool_pct=22.0),
        ]
        card = RaceCard("2026-12-27", "Vermo", "H", w, [r1, r2])
        ra_list = [RaceAnalysis(r1, a1), RaceAnalysis(r2, a2)]

        v_sys = build_v_game_system(ra_list)
        self.assertIsNotNone(v_sys)
        assert v_sys is not None
        self.assertEqual(v_sys.pool_name, "Toto4")
        self.assertTrue(a1[0].is_v_banker)
        self.assertTrue(a2[0].is_v_overbet)
        self.assertTrue(a2[1].is_v_idea)
        self.assertEqual(v_sys.best_banker.program_number, 1)
        self.assertEqual(v_sys.best_idea.program_number, 2)
        self.assertTrue(v_sys.legs[0].is_banker_leg)
        self.assertGreaterEqual(len(v_sys.legs[1].selections), 2)
        self.assertEqual(v_sys.total_rows, len(v_sys.legs[0].selections) * len(v_sys.legs[1].selections))

        report = build_daily_report(card, ra_list)
        self.assertIsNotNone(report.v_game_system)
        mail_res = send_summary_email(report, dry_run=True)
        self.assertIn("V-PELIN NOSTOT (Toto4", mail_res.text_body)
        self.assertIn("Paras varma: L1 #1 Varma-Veikko", mail_res.text_body)
        self.assertIn("Paras ideamerkki: L2 #2 Idea-Ilona", mail_res.text_body)

        with tempfile.TemporaryDirectory() as tmp_dir:
            hist_path = Path(tmp_dir) / "predictions_history.json"
            hist_payload = {
                "updated_at": "2026-12-27 18:45:00",
                "cards": [
                    {
                        "date_str": "2026-12-27",
                        "track_name": "Vermo",
                        "races": [
                            {
                                "race_number": 1,
                                "is_novice": False,
                                "kaksari_tier_key": "strong",
                                "kaksari_picks": [{"pair": "1-2"}],
                                "v_bankers": [1],
                                "v_ideas": [],
                                "outcome": {"winner": 1, "top2_pair": [1, 2], "placements": {"1": 1, "2": 2}, "kaksari_payout": 4.2},
                            },
                            {
                                "race_number": 2,
                                "is_novice": True,
                                "kaksari_picks": [{"pair": "2-3"}],
                                "v_bankers": [],
                                "v_ideas": [{"program_number": 2, "v_pct": 10.0, "forecast_pct": 25.0}],
                                "outcome": {"winner": 2, "top2_pair": [2, 3], "placements": {"2": 1, "3": 2}, "kaksari_payout": 45.0},
                            },
                        ],
                    }
                ],
            }
            hist_path.write_text(json.dumps(hist_payload), encoding="utf-8")
            lt = compute_live_tracking_stats(hist_path)
            self.assertEqual(lt["kaksari"]["wins"], 1)
            self.assertAlmostEqual(lt["kaksari"]["roi_pct"], 320.0, places=1)
            self.assertEqual(lt["strong_kaksari"]["wins"], 1)
            self.assertAlmostEqual(lt["strong_kaksari"]["roi_pct"], 320.0, places=1)
            self.assertEqual(lt["surprise_kaksari"]["wins"], 1)
            self.assertEqual(lt["v_game"]["banker_win_pct"], 100.0)
            self.assertEqual(lt["v_game"]["idea_win_pct"], 100.0)
            self.assertIn("2026-12-27_Vermo_L1", lt["settled_outcomes"])

            # Testataan suositustasojen luokittelu ja valintaruudut
            self.assertEqual(get_kaksari_recommendation_tier("coldblood", "experienced"), ("⭐ Vahva pelikohde", "strong"))
            self.assertEqual(get_kaksari_recommendation_tier("coldblood", "novice"), ("💣 Yllätys-Kaksari (pieni panos)", "bomb"))
            self.assertEqual(get_kaksari_recommendation_tier("warmblood", "mid"), ("⚖️ Harkiten / Neutraali", "neutral"))
            self.assertEqual(get_kaksari_recommendation_tier("warmblood", "novice"), ("⚠️ Ohita Kaksari (käytä V-pelissä)", "skip"))
            self.assertEqual(get_kaksari_recommendation_tier("coldblood", "mid"), ("⚠️ Ohita Kaksari (käytä V-pelissä)", "skip"))

            report.live_tracking = lt
            from models import KaksariPairAnalysis
            ra_list[0].kaksari_tier_label = "⭐ Vahva pelikohde"
            ra_list[0].kaksari_tier_key = "strong"
            ra_list[0].kaksari_value_picks = [
                KaksariPairAnalysis(1, 2, "Varma-Veikko", "Haastaja", 18.0, 5.55, 7.20, 1.30, 30.0)
            ]
            html_out = generate_web_report(report, Path(tmp_dir) / "index.html")
            html_txt = html_out.read_text(encoding="utf-8")
            self.assertIn("Ehdotettu V-pelirunko (Toto4)", html_txt)
            self.assertIn("updateVGameSystem", html_txt)
            self.assertIn("Live-seuranta", html_txt)
            self.assertIn("OMAT PELATUT KAKSARIT (Rastitetut)", html_txt)
            self.assertIn("KAIKKI SUOSITUKSET (Järjestelmä)", html_txt)
            self.assertIn("⭐ Vahva pelikohde", html_txt)
            self.assertIn("2026-12-27_Vermo_L1_1-2", html_txt)
            self.assertIn("Panos €:", html_txt)
            self.assertIn('data-default-stake="10"', html_txt)
            self.assertIn("defaultStakeForTier", html_txt)
            self.assertIn("Nettotulos:", html_txt)
            self.assertIn("onBetCheckboxToggle", html_txt)
            self.assertIn("Vie valinnat (JSON)", html_txt)
            self.assertIn("+320.0 %", html_txt)

    def test_t75_winning_class_tip_and_vip_email_subject(self) -> None:
        from models import KaksariPairAnalysis

        w = WeatherInfo("Vermo", 60.2, 24.8, 12.0, 0.0, 12.0, 12.0, 0.0, 2.0, "Pouta", "hyvä", "Hyvä")
        # 1) Suosikkipainotteinen Toto75 (vähintään 2 varmaa >= 35 %) -> 2,5x VAIN 7 OIKEIN
        fav_races = []
        fav_analyses = []
        for idx in range(1, 8):
            r = Race(idx, "Lämminveriset Avoin", "15:00", 2100, "auto", 5000, "Vermo", [], toto_pool_name="Toto75", toto_pool_id=751)
            if idx <= 2:
                ha = [
                    HorseAnalysis(idx, 1, f"Varma {idx}", "Kuski A", 1, 2100, 0, 36.0, 2.4, 1.2, 44.0, toto_pool_name="Toto75", toto_pool_pct=36.0),
                    HorseAnalysis(idx, 2, f"Haastaja {idx}", "Kuski B", 2, 2100, 0, 24.0, 4.0, 0.5, 28.0, toto_pool_name="Toto75", toto_pool_pct=24.0),
                    HorseAnalysis(idx, 3, f"Ulkopuolinen {idx}", "Kuski C", 3, 2100, 0, 40.0, 3.0, 0.3, 28.0, toto_pool_name="Toto75", toto_pool_pct=40.0),
                ]
            else:
                ha = [
                    HorseAnalysis(idx, 1, f"Tasainen A {idx}", "Kuski D", 1, 2100, 0, 25.0, 4.0, 0.5, 26.0, toto_pool_name="Toto75", toto_pool_pct=25.0),
                    HorseAnalysis(idx, 2, f"Tasainen B {idx}", "Kuski E", 2, 2100, 0, 25.0, 4.0, 0.5, 25.0, toto_pool_name="Toto75", toto_pool_pct=25.0),
                    HorseAnalysis(idx, 3, f"Tasainen C {idx}", "Kuski F", 3, 2100, 0, 50.0, 2.5, 0.4, 49.0, toto_pool_name="Toto75", toto_pool_pct=50.0),
                ]
            ra = RaceAnalysis(r, ha, kaksari_tier_label="⭐ Vahva pelikohde", kaksari_tier_key="strong")
            if idx == 1:
                ra.kaksari_value_picks = [KaksariPairAnalysis(1, 2, "Varma 1", "Haastaja 1", 25.0, 4.0, 5.2, 1.30, 30.0)]
            fav_races.append(r)
            fav_analyses.append(ra)

        rep_fav = build_daily_report(RaceCard("2026-12-27", "Vermo", "H", w, fav_races), fav_analyses)
        assert rep_fav.v_game_system is not None
        self.assertTrue(rep_fav.v_game_system.t75_only7_mode)
        self.assertIn("VAIN 7 OIKEIN (2,5x voitto)", rep_fav.v_game_system.t75_tip)

        mail_vip = send_summary_email(rep_fav, dry_run=True)
        self.assertTrue(mail_vip.subject.startswith("🔥 HUIPPUKOHTEET (Vermo 2026-12-27): 1 vahvaa pelikohdetta + V-peli-ideat"))
        self.assertLess(mail_vip.text_body.index("HUIPPUKOHTEET & V-PELIN KÄRKI"), mail_vip.text_body.index("Sää ja rata:"))
        self.assertIn("VAIN 7 OIKEIN (2,5x voitto)", mail_vip.text_body)

        with tempfile.TemporaryDirectory() as tmp_dir:
            html_t75 = generate_web_report(rep_fav, Path(tmp_dir) / "t75.html").read_text(encoding="utf-8")
            self.assertIn("VAIN 7 OIKEIN (2,5x voitto)", html_t75)

        # 2) Hajotuskierros (ei varmoja, tasainen T75, ei VIP-kohteita) -> KAIKKI VOITTOLUOKAT & neutraali otsikko
        hard_races = []
        hard_analyses = []
        for idx in range(1, 8):
            r = Race(idx, "Lämminveriset ryhmäajo 2100 m enintään 10 000 e.", "15:00", 2100, "auto", 3000, "Teivo", [], toto_pool_name="Toto75", toto_pool_id=752)
            ha = [
                HorseAnalysis(idx, i, f"Tasainen {i}", "Kuski", i, 2100, 0, 20.0, 5.0, 0.3, 20.0, toto_pool_name="Toto75", toto_pool_pct=20.0)
                for i in range(1, 6)
            ]
            hard_races.append(r)
            hard_analyses.append(RaceAnalysis(r, ha, kaksari_tier_label="⚖️ Harkiten / Neutraali", kaksari_tier_key="neutral"))

        rep_hard = build_daily_report(RaceCard("2026-12-27", "Teivo", "T", w, hard_races), hard_analyses)
        assert rep_hard.v_game_system is not None
        self.assertFalse(rep_hard.v_game_system.t75_only7_mode)
        self.assertIn("KAIKKI VOITTOLUOKAT (7, 6 ja 5 oikein)", rep_hard.v_game_system.t75_tip)
        mail_neutral = send_summary_email(rep_hard, dry_run=True)
        self.assertEqual(mail_neutral.subject, "Raviraportti (Teivo 2026-12-27): Ei huippukohteita tänään")

    def test_v_pillar_banker_row_cap_and_next_day_rollover(self) -> None:
        w = WeatherInfo("Oulu", 65.0, 25.4, 2.0, 1.0, 2.0, 2.0, 0.0, 3.0, "Pouta", "kostea", "Kostea")
        # Luodaan 7-kohteinen Toto75 ilman >=35 % supervarmaa, mutta yhdessä kohteessa 28 % Tukipilari (pelattu 16 %)
        races = []
        analyses = []
        for idx in range(1, 8):
            r = Race(idx, "Lämminveriset", "15:00", 2100, "auto", 3000, "Oulu", [], toto_pool_name="Toto75", toto_pool_id=755)
            if idx == 3:
                ha = [
                    HorseAnalysis(idx, 1, "Pilaritähti", "Kuski A", 1, 2100, 0, 16.0, 5.5, 0.8, 28.0, toto_pool_name="Toto75", toto_pool_pct=16.0),
                    HorseAnalysis(idx, 2, "Kakkoshevonen", "Kuski B", 2, 2100, 0, 24.0, 4.0, 0.4, 20.0, toto_pool_name="Toto75", toto_pool_pct=24.0),
                    HorseAnalysis(idx, 3, "Kolmas", "Kuski C", 3, 2100, 0, 20.0, 5.0, 0.2, 18.0, toto_pool_name="Toto75", toto_pool_pct=20.0),
                    HorseAnalysis(idx, 4, "Neljäs", "Kuski D", 4, 2100, 0, 20.0, 5.0, 0.1, 17.0, toto_pool_name="Toto75", toto_pool_pct=20.0),
                    HorseAnalysis(idx, 5, "Viides", "Kuski E", 5, 2100, 0, 20.0, 5.0, 0.1, 17.0, toto_pool_name="Toto75", toto_pool_pct=20.0),
                ]
            else:
                ha = [
                    HorseAnalysis(idx, i, f"Hev {idx}-{i}", "Kuski", i, 2100, 0, 16.6, 6.0, 0.3, 20.0 if i <= 4 else 10.0, toto_pool_name="Toto75", toto_pool_pct=16.6)
                    for i in range(1, 7)
                ]
            races.append(r)
            analyses.append(RaceAnalysis(r, ha))

        v_sys = build_v_game_system(analyses, max_total_rows=160)
        assert v_sys is not None
        self.assertLessEqual(v_sys.total_rows, 160)
        self.assertIsNotNone(v_sys.best_banker)
        assert v_sys.best_banker is not None
        self.assertEqual(v_sys.best_banker.horse_name, "Pilaritähti")
        pillar_leg = next(leg for leg in v_sys.legs if leg.race_number == 3)
        self.assertTrue(pillar_leg.is_banker_leg)
        self.assertLessEqual(len(pillar_leg.selections), 2)
        self.assertTrue(any("🔑" in lbl for lbl in pillar_leg.runner_labels))

        # Testataan automaattinen siirtymä huomisen korttiin, kun tämän päivän kaikki lähdöt ovat päättyneet
        from datetime import date, timedelta
        today_str = date.today().isoformat()
        tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
        today_finished_card = RaceCard(
            today_str, "Oulu", "O", w,
            [Race(1, "Lähtö 1", "18:00", 2100, "auto", 2000, "Oulu", [], race_status="OFFICIAL")],
        )
        tomorrow_open_card = RaceCard(
            tomorrow_str, "Vermo", "H", w,
            [Race(1, "Lähtö 1", "18:00", 2100, "auto", 2000, "Vermo", [], race_status="OPEN")],
        )
        mock_client = MagicMock()
        mock_client.fetch_race_card.side_effect = [today_finished_card, tomorrow_open_card]
        chosen_card, chosen_date = _select_active_race_card(mock_client, target_date=None, track_name=None)
        self.assertEqual(chosen_date, tomorrow_str)
        self.assertIsNotNone(chosen_card)
        assert chosen_card is not None
        self.assertEqual(chosen_card.track_name, "Vermo")

    def test_veikkaus_tips_and_running_commentary_signals(self) -> None:
        # 1. Veikkauksen textTip / stableComment HTML-jäsennys
        payload = [
            {
                "cardId": 443844031,
                "type": "textTip",
                "title": "Äimäraution kaudelle sinetti",
                "races": [
                    {
                        "number": 5,
                        "textTip": (
                            '<p><b>🔥 7 JEWEL MAKER (16 %):&nbsp;</b>juoksi Bodenissa 2.sisällä, '
                            'mutta jäi pussiin ja voimia jäljellä maaliin. Treenitietojen mukaan parantaa selvästi.</p>'
                            '<p><b>3 TAIPUJA (20 %)</b>: taipui keulasta täysin ja väsyi pahoin loppusuoralla.</p>'
                            '<p><b>4 TURHAKE (5 %): -</b></p>'
                        ),
                    }
                ],
            },
            {
                "cardId": 999999,
                "type": "textTip",
                "title": "Muu rata",
                "races": [{"number": 5, "textTip": "<p><b>7 MUU HEVONEN:</b> ei kuulu tänne.</p>"}],
            },
        ]
        parsed = parse_veikkaus_tips_payload(payload, card_id=443844031, track_name="Oulu")
        self.assertIn((5, 7), parsed)
        self.assertIn("jäi pussiin", parsed[(5, 7)].lower())
        self.assertIn((5, 3), parsed)
        self.assertIn("taipui keulasta", parsed[(5, 3)].lower())
        self.assertNotIn((5, 4), parsed)

        # 2. Juoksunkulkusignaalien tunnistus ja pisteytys (+0.12..+0.18 ja -0.18..-0.12)
        sig_pos, imp_pos = detect_running_comment_signal("Jäi pussiin Bodenissa, treenitietojen mukaan parantaa.")
        self.assertEqual(sig_pos, "positive")
        assert imp_pos is not None
        self.assertGreaterEqual(imp_pos, 0.12)
        self.assertLessEqual(imp_pos, 0.18)

        sig_neg, imp_neg = detect_running_comment_signal("Taipui keulasta ja ei vakuuttanut.")
        self.assertEqual(sig_neg, "negative")
        assert imp_neg is not None
        self.assertLessEqual(imp_neg, -0.12)
        self.assertGreaterEqual(imp_neg, -0.18)

        w = WeatherInfo("Oulu", 65.0, 25.4, -2.0, 0.0, -2.0, -2.0, 0.0, 2.0, "Pouta", "talvirata", "Talvirata")
        h_pos = HorseEntry(7, "Jewel Maker", 5, "Oulu", DriverStats("Kuski A", 200, 30, 70, 50, 8, 20), trainer="Valmentaja A", post_position=7, betting_share_pct=15.0, win_odds=6.0, raw_comment=parsed[(5, 7)])
        h_neg = HorseEntry(3, "Taipuja", 5, "Oulu", DriverStats("Kuski B", 200, 30, 70, 50, 8, 20), trainer="Valmentaja B", post_position=3, betting_share_pct=20.0, win_odds=4.5, raw_comment=parsed[(5, 3)])
        card = RaceCard(
            "2026-12-27",
            "Oulu",
            "O",
            w,
            [Race(5, "Lämminveriset ryhmäajo 2100 m p. 15 000e", "18:00", 2100, "auto", 3000, "Oulu", [h_pos, h_neg])],
            source="veikkaus",
            card_id=443844031,
        )

        # Ilman GEMINI_API_KEYtä heuristinen malli poimii juoksunkulkusignaalit
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            c_map = analyze_card_comments(card, fetch_feeds=False)
        self.assertIn((5, 7), c_map)
        self.assertEqual(c_map[(5, 7)].running_signal, "positive")
        self.assertIn((5, 3), c_map)
        self.assertEqual(c_map[(5, 3)].running_signal, "negative")

        analyses = analyze_race_card(card, comment_map=c_map, trainer_records=[])
        ha_pos = next(h for h in analyses[0].analyses if h.program_number == 7)
        ha_neg = next(h for h in analyses[0].analyses if h.program_number == 3)
        self.assertIn("comment", ha_pos.factors)
        self.assertGreaterEqual(ha_pos.factors["comment"].score, 0.12)
        self.assertLessEqual(ha_pos.factors["comment"].score, 0.18)
        self.assertIn("piilevä juoksunkulkusignaali", ha_pos.positive_signals)
        self.assertIn("comment", ha_neg.factors)
        self.assertLessEqual(ha_neg.factors["comment"].score, -0.12)
        self.assertGreaterEqual(ha_neg.factors["comment"].score, -0.18)

        # 3. Gemini-prompti sisältää juoksunkulkusignaalit
        mock_gemini_resp = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '[{"race_number": 5, "program_number": 7, '
                                    '"summary": "Jäi pussiin Bodenissa, parantaa.", '
                                    '"score": 1, "running_signal": "positive"}]'
                                )
                            }
                        ]
                    }
                }
            ]
        }
        with patch("comment_analyzer.requests", None), patch("comment_analyzer.urllib.request.urlopen") as mock_open:
            mock_open.return_value.__enter__.return_value.read.return_value = __import__("json").dumps(mock_gemini_resp).encode("utf-8")
            rows = _call_gemini_batch([{"race_number": 5, "program_number": 7, "comment": "jäi pussiin"}], "fake-key")
            req_obj = mock_open.call_args[0][0]
            sent_payload = __import__("json").loads(req_obj.data.decode("utf-8"))
            sent_prompt = sent_payload["contents"][0]["parts"][0]["text"]
            self.assertIn("jäi pussiin", sent_prompt)
            self.assertIn("taipui keulasta", sent_prompt)
            self.assertEqual(rows[0]["running_signal"], "positive")

        # 4. Nettisivulla näkyy hevoskortissa "💬 Vihje/Juoksu: ..."
        rep = build_daily_report(card, analyses)
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_out = generate_web_report(rep, Path(tmp_dir) / "tips.html").read_text(encoding="utf-8")
            self.assertIn("💬 Vihje/Juoksu:", html_out)
            self.assertIn("jäi pussiin", html_out.lower())

    def test_per_race_error_isolation_allsettled_and_timestamps(self) -> None:
        card = build_demo_race_card(target_date="2026-12-28", track_name="Vermo")
        analyses = analyze_race_card(card)
        rep = build_daily_report(card, analyses)
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_out = generate_web_report(rep, Path(tmp_dir) / "resilient.html").read_text(encoding="utf-8")
            self.assertIn("Promise.allSettled", html_out)
            self.assertIn("setRaceUpdatedTimestamp", html_out)
            self.assertIn("paceExternalFetch", html_out)
            self.assertIn("summarizeFetchError", html_out)
            self.assertIn("syncCardRaceStatuses", html_out)
            self.assertIn("applyCachedRaceFallback", html_out)
            self.assertIn("api.allorigins.win/raw", html_out)
            self.assertIn("api.allorigins.win/get", html_out)
            self.assertIn("HTTP 403 / CORS", html_out)
            self.assertIn("HTTP 429 (ruuhka)", html_out)
            self.assertIn("Kertoimet päivitetty", html_out)

    def test_race_hide_toggle_buttons_and_localstorage(self) -> None:
        card = build_demo_race_card(target_date="2026-12-29", track_name="Kuopio", use_live_weather=False)
        card.races[0].race_status = "OFFICIAL"
        analyses = analyze_race_card(card)
        rep = build_daily_report(card, analyses)
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_out = generate_web_report(rep, Path(tmp_dir) / "hide_races.html").read_text(encoding="utf-8")
            self.assertIn('id="toggle-finished-btn"', html_out)
            self.assertIn("Piilota ajetut lähdöt", html_out)
            self.assertIn("Näytä kaikki lähdöt", html_out)
            self.assertIn("toggleAllFinishedRaces()", html_out)
            self.assertIn("toggleRaceCollapsed(", html_out)
            self.assertIn("applySavedRaceVisibility", html_out)
            self.assertIn("ravi_hidden_races_", html_out)
            self.assertIn("max-width: 960px", html_out)
            self.assertIn("flex-wrap: wrap", html_out)
            for ra in analyses:
                self.assertIn(f'id="race-toggle-{ra.race.race_number}"', html_out)
            for ra in analyses:
                self.assertIn(f'id="race-ts-{ra.race.race_number}"', html_out)
                self.assertIn(f'id="kaksari-ts-{ra.race.race_number}"', html_out)

    def test_comment_negation_and_positive_trotting_phrases(self) -> None:
        ex1 = _heuristic_comment_analysis(
            6,
            4,
            "Hotline Luca",
            "Seppo Suuronen",
            "pystyi viimeksi pitämään sisäradalta kärkipaikan, eikä voitto ollut tuon jälkeen missään vaiheessa uhattuna.",
        )
        self.assertIn(ex1.score, (1, 2))

        ex2 = _heuristic_comment_analysis(
            5,
            7,
            "Jewel Maker",
            "Valmentaja",
            "juoksi Bodenissa 2.sisällä, mutta jämähti väsyvän keulahevosen taakse pussiin... suoritti loppumetrit terävästi. Treenitietojen mukaan parannusta on edelleen luvassa.",
        )
        self.assertIn(ex2.score, (1, 2))
        self.assertEqual(ex2.running_signal, "positive")

        # Kieltosanat ("ei", "ilman", "eikä", "ei ollut") estävät negatiivisen pisteytyksen
        negated = _heuristic_comment_analysis(
            1,
            2,
            "Ravaaja",
            "Valmentaja",
            "Juoksi ilman ongelmia ja ilman vaikeuksia, eikä ollut missään vaiheessa varovainen.",
        )
        self.assertGreaterEqual(negated.score, 0)

        # Aito negatiivinen toimii yhä ("taipui keulasta" ei anna keulasta-plussaa)
        genuine_neg = _heuristic_comment_analysis(
            2,
            3,
            "Taipuja",
            "Valmentaja",
            "Taipui keulasta ja väsyi pahoin lopussa.",
        )
        self.assertLessEqual(genuine_neg.score, -1)
        self.assertEqual(genuine_neg.running_signal, "negative")

        # "tasainen" yksinään ei aiheuta väärää -1-hälytystä
        neutral = _heuristic_comment_analysis(3, 1, "Tasuri", "Valmentaja", "Tasainen suorittaja näistä asemista.")
        self.assertGreaterEqual(neutral.score, 0)

        # Kaksijakoinen / varauksia sisältävä kommentti ei saa koskaan +1 tai +2
        hedged = _heuristic_comment_analysis(
            4,
            5,
            "Epävarma Suosikki",
            "Valmentaja",
            "Oli viimeksi nahkea, vaikka paikka oli hyvä. Pieni arvoitus ja paikka on hieman haastava, vaikka parantaa saattaa.",
        )
        self.assertLessEqual(hedged.score, 0)

        for caveat_txt in (
            "Tarvitsee startin alle, sija olisi hyvä tästä.",
            "Katsotaan mitä tekee, parhaimmillaan voisi riittää, mutta paikka on haastava.",
            "Sai viimeksi vetää keulassa maltilla ja oli hyvä, mutta vastus on hyvää tasoa.",
            "Lähtöpaikka on haastava vaikka kunto on kohdallaan.",
            "Ei pysynyt välistartissa mukana ja oli vaisu. Tuskin parantaa tarpeeksi.",
            "Tuli viimeksi asiallisesti loppua. On voitokas ja voi parantaa startti alla.",
        ):
            res_c = _heuristic_comment_analysis(4, 6, "Varovainen", "Valmentaja", caveat_txt)
            self.assertLessEqual(res_c.score, 0, f"Varauksellinen kommentti sai positiivisen pisteen: {caveat_txt}")

        # Yksiselitteinen huippukunto ilman varauksia saa +2
        confident = _heuristic_comment_analysis(
            5,
            1,
            "Tähti",
            "Valmentaja",
            "Hevonen on huippukunnossa ja voittaa normaalijuoksulla.",
        )
        self.assertEqual(confident.score, 2)

        # Veikkauksen 🔥-vihje ja "todella vakuuttava" + "matsissa" eivät saa nollaantua "saattaa"-sanasta
        flame_tip = _heuristic_comment_analysis(
            8,
            6,
            "Comistus",
            "Saku Mikkola",
            "🔥 oli viimeksi todella vakuuttava johtavan rinnalta. Nyt saattaa saada jo kunnioitusta ja on joka tapauksessa ravilla matsissa.",
        )
        self.assertIn(flame_tip.score, (1, 2))
        self.assertGreaterEqual(flame_tip.score, 1)

        # Myös yhdistetty 🔥-vihje + [Tallikommentti] pysyy positiivisena (+1), kun itse 🔥-vihjeessä ei ole varausta
        flame_with_trainer = _heuristic_comment_analysis(
            8,
            6,
            "Comistus",
            "Saku Mikkola",
            "🔥 oli viimeksi todella vakuuttava johtavan rinnalta. Nyt saattaa saada jo kunnioitusta ja on joka tapauksessa ravilla matsissa. [Tallikommentti] Valmentaja ”Comistus ei ole nopeimpia avaamaan, mutta kehittynyt.”",
        )
        self.assertEqual(flame_with_trainer.score, 1)

        for phrase_sample in (
            "🔥 Esitys oli erittäin vakuuttava ja on voittomatsissa.",
            "🔥 Hevonen on varmasti kärkimatsissa tällä kertaa.",
        ):
            res_p = _heuristic_comment_analysis(8, 7, "Vihjehevonen", "Valmentaja", phrase_sample)
            self.assertGreaterEqual(res_p.score, 1)

        # Gemini-promptti ja post-prosessointi estävät +2-yliarvioinnin varauksellisessa kommentissa
        card_gem = build_demo_race_card(target_date="2026-07-15", track_name="Vermo", use_live_weather=False)
        card_gem.races[0].runners[0].raw_comment = (
            "Oli viimeksi nahkea. Hevonen on pieni arvoitus ja paikka on hieman haastava."
        )
        captured_prompts = []

        def _fake_urlopen(req, timeout=20.0):
            req_body = __import__("json").loads(req.data.decode("utf-8"))
            captured_prompts.append(req_body["contents"][0]["parts"][0]["text"])
            fake_rows = [
                {
                    "race_number": 1,
                    "program_number": card_gem.races[0].runners[0].program_number,
                    "summary": "Oli viimeksi nahkea, paikka haastava.",
                    "score": 2,
                }
            ]
            m_resp = MagicMock()
            m_resp.__enter__.return_value = m_resp
            m_resp.__exit__.return_value = False
            m_resp.read.return_value = __import__("json").dumps(
                {"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(fake_rows)}]}}]}
            ).encode("utf-8")
            return m_resp

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), patch(
            "comment_analyzer.requests", None
        ), patch("comment_analyzer.urllib.request.urlopen", side_effect=_fake_urlopen):
            gem_map = analyze_card_comments(card_gem, fetch_feeds=False)
        self.assertTrue(captured_prompts)
        self.assertIn("TIUKAT PISTEYTYSSÄÄNNÖT", captured_prompts[0])
        self.assertIn("EI KOSKAAN +1 tai +2", captured_prompts[0])
        self.assertIn("Erota valmentajan kommentti ja toimittajan/vihjaajan arvio", captured_prompts[0])
        pno0 = card_gem.races[0].runners[0].program_number
        self.assertLessEqual(gem_map[(1, pno0)].score, 0)

    def test_recent_winner_gallop_relief_archive_and_hippos_calibration(self) -> None:
        w = WeatherInfo("Kuopio", 62.9, 27.7, 0.0, 1.0, 0.0, 0.0, 0.0, 3.0, "Pouta", "hyvä", "Hyvä")
        # Molemmilla 2/5 laukkaa, täsmälleen samat muut statsit — A:lla viimeisin startti voitto (1), B:llä 5. sija
        starts_win = [
            PastStart("2026-12-20", "Kuopio", 2100, "auto", 2, 1, False, False, 75.0, "hyvä", "CC"),
            PastStart("2026-12-10", "Kuopio", 2100, "auto", 3, None, True, True, None, "hyvä", "CC"),
            PastStart("2026-12-01", "Kuopio", 2100, "auto", 4, None, True, True, None, "hyvä", "CC"),
            PastStart("2026-11-20", "Kuopio", 2100, "auto", 1, 3, False, False, 75.5, "hyvä", "CC"),
            PastStart("2026-11-10", "Kuopio", 2100, "auto", 5, 4, False, False, 76.0, "hyvä", "CC"),
        ]
        starts_nowin = [
            PastStart("2026-12-20", "Kuopio", 2100, "auto", 2, 5, False, False, 75.0, "hyvä", "CC"),
            PastStart("2026-12-10", "Kuopio", 2100, "auto", 3, None, True, True, None, "hyvä", "CC"),
            PastStart("2026-12-01", "Kuopio", 2100, "auto", 4, None, True, True, None, "hyvä", "CC"),
            PastStart("2026-11-20", "Kuopio", 2100, "auto", 1, 3, False, False, 75.5, "hyvä", "CC"),
            PastStart("2026-11-10", "Kuopio", 2100, "auto", 5, 4, False, False, 76.0, "hyvä", "CC"),
        ]
        drv = DriverStats("Kuski", 200, 30, 70, 50, 8, 20)
        h_a = HorseEntry(1, "Tuore Voittaja", 5, "Kuopio", drv, "Valm", 1, past_starts=starts_win, raw_comment="Voitti viimeksi keulasta.", current_shoeing="CC")
        h_b = HorseEntry(2, "Epävarma Ei-Voittaja", 5, "Kuopio", drv, "Valm", 2, past_starts=starts_nowin, current_shoeing="CC")
        # Kolmas vertailuhevonen, jonka ainoa ero h_a:han verrattuna on sijajärjestys (h_a=1-x-x-3-4 vs h_c=5-x-x-3-4 mutta sama avg_place jos ei olisi voittoraja)
        race = Race(6, "Lämminveriset ryhmäajo 2100 m enintään 15 000 e.", "18:00", 2100, "auto", 2000, "Kuopio", [h_a, h_b], race_id=991, kaksari_odds={"1-2": 8.5}, toto_pool_name="Toto5")
        card = RaceCard("2026-12-29", "Kuopio", "Ku", w, [race], card_id=881)

        ra = analyze_race(race, card, factor_weights={k: 1.0 for k in ("form", "layoff", "shoeing", "home_driver", "post_position", "weather_season")})
        ha_a = next(h for h in ra.analyses if h.program_number == 1)
        ha_b = next(h for h in ra.analyses if h.program_number == 2)
        self.assertIn("tuore voitto keventää laukkarangaistusta -0.20", ha_a.factors["form"].summary)
        self.assertNotIn("-0.20", ha_b.factors["form"].summary)
        self.assertGreater(ha_a.forecast_pct, ha_b.forecast_pct)

        # Arkisto ei ylikirjoita aiempia rikkaita tietoja tyhjällä datalla myöhemmin
        rep = build_daily_report(card, [ra])
        with tempfile.TemporaryDirectory() as tmp_dir:
            arch_dir = Path(tmp_dir) / "race_archive"
            arch_file = _save_race_archive(card, rep, arch_dir, client=None)
            arch_json = __import__("json").loads(arch_file.read_text(encoding="utf-8"))
            self.assertEqual(len(arch_json["races"][0]["runners"][0]["past_starts"]), 5)
            self.assertEqual(arch_json["races"][0]["kaksari_odds"], {"1-2": 8.5})

            # Myöhempi ajo tyhjällä API-datalla säilyttää aiemmat prevStarts, vihjeet ja kertoimet
            empty_race = Race(6, race.name, "18:00", 2100, "auto", 2000, "Kuopio", [
                HorseEntry(1, "Tuore Voittaja", 5, "Kuopio", drv, "Valm", 1, past_starts=[], raw_comment="", current_shoeing=""),
                HorseEntry(2, "Epävarma Ei-Voittaja", 5, "Kuopio", drv, "Valm", 2, past_starts=[], current_shoeing=""),
            ], race_id=991, kaksari_odds={})
            empty_card = RaceCard("2026-12-29", "Kuopio", "Ku", w, [empty_race], card_id=881)
            _save_race_archive(empty_card, rep, arch_dir, client=None)
            arch_after = __import__("json").loads(arch_file.read_text(encoding="utf-8"))
            self.assertEqual(len(arch_after["races"][0]["runners"][0]["past_starts"]), 5)
            self.assertIn("Voitti viimeksi", arch_after["races"][0]["runners"][0]["raw_comment"])
            self.assertEqual(arch_after["races"][0]["kaksari_odds"], {"1-2": 8.5})

            # HTML:ssä on aamupäivän tyhjille Kaksari-kertoimille "Odottaa kertoimia" -tila
            html_out = generate_web_report(rep, Path(tmp_dir) / "morning.html").read_text(encoding="utf-8")
            self.assertIn("Odottaa kertoimia", html_out)
            self.assertIn("Odottaa Kaksari-kertoimia", html_out)

            # Hippos-tulosrikastus täydentää ratkaisemattoman lähdön auto_calibrate:ssa
            hist_path = Path(tmp_dir) / "predictions_history.json"
            hist_path.write_text(__import__("json").dumps({
                "cards": [{
                    "date_str": "2026-12-28",
                    "track_name": "Metsämäki",
                    "races": [{"race_number": 1, "race_id": 12345, "kaksari_pool_id": 555, "outcome": None}],
                }]
            }), encoding="utf-8")
            mock_client = MagicMock()
            mock_client._get_json.return_value = {"results": [{"probable": 1420}]}
            with patch("auto_calibrate.resolve_hippos_track_code", return_value="TK"), patch(
                "auto_calibrate.fetch_hippos_race_results",
                return_value=[
                    {"program_number": 4, "placement": 1, "is_gallop": False, "disqualified_code": "", "absent": False},
                    {"program_number": 2, "placement": 2, "is_gallop": True, "disqualified_code": "", "absent": False},
                    {"program_number": 7, "placement": None, "is_gallop": True, "disqualified_code": "hpl", "absent": False},
                ],
            ):
                upd_cnt = enrich_history_outcomes_from_hippos(hist_path, client=mock_client)
            self.assertEqual(upd_cnt, 1)
            enriched = __import__("json").loads(hist_path.read_text(encoding="utf-8"))
            out = enriched["cards"][0]["races"][0]["outcome"]
            self.assertTrue(out["hippos_enriched"])
            self.assertEqual(out["top2_pair"], [2, 4])
            self.assertEqual(out["kaksari_payout"], 14.2)
            self.assertTrue(out["gallops"]["7"])

    def test_audit_improvements_smoothing_vgame_hupipeli_and_flame_tips(self) -> None:
        # 1. Viralliset pelikohteet vs. Hupipelit (ei tilastoissa)
        self.assertTrue(is_official_kaksari_tier("strong"))
        self.assertTrue(is_official_kaksari_tier("neutral"))
        self.assertFalse(is_official_kaksari_tier("bomb"))
        self.assertFalse(is_official_kaksari_tier("skip"))

        # 2. Volttilähdön tiukempi V-varma (>= 40 % ja gallop_rate == 0) ja V-Idea (>= 15 %)
        r_volt = Race(1, "Tasoitusajo", "18:00", 2100, "volt", 3000, "Vermo", [], toto_pool_name="Toto5")
        ha_volt = [
            HorseAnalysis(1, 1, "Melkein Varma", "Kuski A", 1, 2100, 0, 35.0, 2.5, 1.0, 38.0, toto_pool_name="Toto5", toto_pool_pct=35.0, gallop_rate=0.0),
            HorseAnalysis(1, 2, "Laukka Varma", "Kuski B", 2, 2100, 0, 38.0, 2.3, 1.1, 42.0, toto_pool_name="Toto5", toto_pool_pct=38.0, gallop_rate=0.20),
            HorseAnalysis(1, 3, "Vähän Alle", "Kuski C", 3, 2100, 0, 8.0, 12.0, 0.2, 14.5, toto_pool_name="Toto5", toto_pool_pct=8.0),
            HorseAnalysis(1, 4, "Ideakärki", "Kuski D", 4, 2100, 0, 8.0, 11.0, 0.3, 15.5, toto_pool_name="Toto5", toto_pool_pct=8.0),
        ]
        classify_v_game_runners([RaceAnalysis(r_volt, ha_volt)])
        self.assertFalse(ha_volt[0].is_v_banker)  # volt < 40 %
        self.assertFalse(ha_volt[1].is_v_banker)  # volt gallop_rate > 0
        self.assertFalse(ha_volt[2].is_v_idea)    # 14.5 % < 15 %
        self.assertTrue(ha_volt[3].is_v_idea)     # 15.5 % >= 15 %

        # 3. Bayesilainen tasoitus n/3 raskaalla kelillä (n=1 vs n=3)
        w_heavy = WeatherInfo("Vermo", 60.2, 24.8, 7.0, 12.0, 6.0, 7.0, 3.0, 3.0, "Vesisade", "raskas", "Raskas")
        drv = DriverStats("Kuski", 200, 30, 70, 0, 0, 0)
        h_n1 = HorseEntry(1, "Keli-1", 5, "Vermo", drv, post_position=1, past_starts=[
            PastStart("2026-10-01", "Vermo", 2100, "auto", 1, 1, False, False, 75.0, "raskas", "CC"),
        ])
        h_n3 = HorseEntry(2, "Keli-3", 5, "Vermo", drv, post_position=2, past_starts=[
            PastStart("2026-10-01", "Vermo", 2100, "auto", 1, 1, False, False, 75.0, "raskas", "CC"),
            PastStart("2026-09-20", "Vermo", 2100, "auto", 2, 2, False, False, 75.1, "raskas", "CC"),
            PastStart("2026-09-10", "Vermo", 2100, "auto", 3, 1, False, False, 75.2, "kostea", "CC"),
        ])
        ra_h = analyze_race(Race(2, "Lämminveriset ryhmäajo 2100 m p. 30 000e", "18:00", 2100, "auto", 3000, "Vermo", [h_n1, h_n3]), RaceCard("2026-10-15", "Vermo", "H", w_heavy, []))
        s_n1 = next(h for h in ra_h.analyses if h.program_number == 1).factors["weather_season"].score
        s_n3 = next(h for h in ra_h.analyses if h.program_number == 2).factors["weather_season"].score
        self.assertGreater(s_n3, s_n1)

        # 4. Tekstianalyysi: Veikkauksen liekki (🔥) ja keula-/kiri-ilmaisut
        tips_payload = [{
            "cardId": 123,
            "type": "textTip",
            "title": "Kuopio",
            "races": [{"number": 4, "textTip": "<p>🔥 <b>7 KEULATÄHTI (40 %):</b> etenee keulapaikalle, ei kierrettävissä ja voittaa vakuuttavasti.</p>"}],
        }]
        parsed = parse_veikkaus_tips_payload(tips_payload, card_id=123, track_name="Kuopio")
        self.assertTrue(parsed[(4, 7)].startswith("🔥 "))
        ca = _heuristic_comment_analysis(4, 7, "Keulatähti", "Valm", parsed[(4, 7)])
        self.assertEqual(ca.score, 2)

        ca_hik = _heuristic_comment_analysis(4, 8, "Virehevonen", "Valm", "Vastustajille tiedossa hikinen iltapuhde kun tämä täräytti kiriin ja tuli lujaa loppuun.")
        self.assertGreaterEqual(ca_hik.score, 1)

        # 5. HTML:ssä hupipelikategorialla ei ole checked-attribuuttia, virallisilla on checked
        rep = build_daily_report(
            RaceCard("2026-12-29", "Kuopio", "Ku", w_heavy, [r_volt]),
            [RaceAnalysis(
                r_volt,
                ha_volt,
                kaksari_value_picks=[__import__("models").KaksariPairAnalysis(1, 2, "A", "B", 12.0, 8.33, 12.0, 1.44, 44.0)],
                kaksari_tier_label="⚠️ Ohita Kaksari (käytä V-pelissä)",
                kaksari_tier_key="skip",
            )],
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_fun = generate_web_report(rep, Path(tmp_dir) / "fun.html").read_text(encoding="utf-8")
            self.assertIn("🎲 Hupipeli / Kokeilukohde (ei tilastoissa)", html_fun)
            self.assertIn('data-official="0"', html_fun)
            self.assertIn("Ankkuri ≥ 29 % / SH ≥ 35 %", html_fun)
            self.assertNotIn('data-official="0" data-default-stake="2" checked', html_fun)

    def test_sh_experienced_35pct_anchor_and_lv_29pct_anchor(self) -> None:
        from analyzer import get_kaksari_anchor_min_pct

        self.assertEqual(get_kaksari_anchor_min_pct("coldblood", "experienced"), 35.0)
        self.assertEqual(get_kaksari_anchor_min_pct("warmblood", "experienced"), 29.0)
        self.assertEqual(get_kaksari_anchor_min_pct("warmblood", "mid"), 29.0)

        w_ok = WeatherInfo("Kuopio", 62.8, 27.6, 1.0, 2.0, 0.0, 3.0, 2.0, 2.0, "Pilvistä", "hyvä", "Hyvä")
        drv_good = DriverStats("Kova Kuski", 200, 40, 90, 0, 0, 0)
        drv_ok = DriverStats("Ok Kuski", 200, 20, 60, 0, 0, 0)

        # Rakennetaan SH Kokeneet ja LV Kokeneet -lähdöt, joissa suosikin ennuste on ~32 % (ei riitä SH:lle, riittää LV:lle)
        sh_horses = [
            HorseEntry(1, "SH-Ankkuri32", 6, "Kuopio", drv_good, post_position=1, past_starts=[
                PastStart("2026-12-15", "Kuopio", 2100, "auto", 1, 1, False, False, 83.0, "hyvä", "CC"),
                PastStart("2026-12-01", "Kuopio", 2100, "auto", 2, 2, False, False, 83.5, "hyvä", "CC"),
            ]),
            HorseEntry(2, "SH-Haastaja", 6, "Vermo", drv_ok, post_position=2, past_starts=[
                PastStart("2026-12-15", "Kuopio", 2100, "auto", 2, 3, False, False, 83.8, "hyvä", "CC"),
            ]),
            HorseEntry(3, "SH-Kolmas", 6, "Vermo", drv_ok, post_position=3, past_starts=[
                PastStart("2026-12-15", "Kuopio", 2100, "auto", 3, 4, False, False, 84.2, "hyvä", "CC"),
            ]),
            HorseEntry(4, "SH-Neljas", 6, "Vermo", drv_ok, post_position=4, past_starts=[
                PastStart("2026-12-15", "Kuopio", 2100, "auto", 4, 5, False, False, 84.5, "hyvä", "CC"),
            ]),
        ]
        # Käytetään analyze_race:n sijaan myös suoraa luotua Kaksari-kutsutarkistusta
        sh_race = Race(7, "Suomenhevoset avoin 2100 m p. 30 000e", "19:30", 2100, "auto", 3000, "Kuopio", sh_horses, kaksari_odds={"1-2": 9.5})
        lv_race = Race(8, "Lämminveriset ryhmäajo 2100 m enint. 50 000e", "19:50", 2100, "auto", 3000, "Kuopio", sh_horses, kaksari_odds={"1-2": 9.5})
        card = RaceCard("2026-12-29", "Kuopio", "Ku", w_ok, [sh_race, lv_race])

        # Testataan suoraan analyze_race:n sisäistä ankkurirajaa kun prosentit asetetaan välille 31–34 % vs. >= 35 %
        sh_ha = [
            HorseAnalysis(7, 1, "SH-A", "K", 1, 2100, 0, 32.0, 3.0, 0.7, 32.0),
            HorseAnalysis(7, 2, "SH-B", "K", 2, 2100, 0, 24.0, 4.0, 0.4, 24.0),
            HorseAnalysis(7, 3, "SH-C", "K", 3, 2100, 0, 22.0, 4.5, 0.3, 22.0),
            HorseAnalysis(7, 4, "SH-D", "K", 4, 2100, 0, 22.0, 4.5, 0.3, 22.0),
        ]
        self.assertEqual(
            compute_kaksari_value_picks(sh_ha, {"1-2": 8.0}, anchor_min_pct=get_kaksari_anchor_min_pct("coldblood", "experienced")),
            [],
        )
        sh_ha_36 = [
            HorseAnalysis(7, 1, "SH-A", "K", 1, 2100, 0, 36.0, 2.8, 0.9, 36.0),
            HorseAnalysis(7, 2, "SH-B", "K", 2, 2100, 0, 22.0, 4.5, 0.4, 22.0),
            HorseAnalysis(7, 3, "SH-C", "K", 3, 2100, 0, 21.0, 4.7, 0.3, 21.0),
            HorseAnalysis(7, 4, "SH-D", "K", 4, 2100, 0, 21.0, 4.7, 0.3, 21.0),
        ]
        picks_sh_36 = compute_kaksari_value_picks(
            sh_ha_36, {"1-2": 8.0}, anchor_min_pct=get_kaksari_anchor_min_pct("coldblood", "experienced")
        )
        self.assertEqual(len(picks_sh_36), 1)
        picks_lv_32 = compute_kaksari_value_picks(
            sh_ha, {"1-2": 8.0}, anchor_min_pct=get_kaksari_anchor_min_pct("warmblood", "experienced")
        )
        self.assertEqual(len(picks_lv_32), 1)

        rep = build_daily_report(
            card,
            [
                RaceAnalysis(sh_race, sh_ha_36, kaksari_value_picks=picks_sh_36, segment_breed="Suomenhevoset", segment_tier="Kokeneet / Avoin", kaksari_tier_label="⭐ Vahva pelikohde", kaksari_tier_key="strong"),
                RaceAnalysis(lv_race, sh_ha, kaksari_value_picks=picks_lv_32, segment_breed="Lämminveriset", segment_tier="Kokeneet / Avoin", kaksari_tier_label="⭐ Vahva pelikohde", kaksari_tier_key="strong"),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_out = generate_web_report(rep, Path(tmp_dir) / "sh_lv.html").read_text(encoding="utf-8")
            self.assertIn('"anchor_min_pct": 35.0', html_out)
            self.assertIn('"anchor_min_pct": 29.0', html_out)
            self.assertIn("SH ≥ 35 % / LV ≥ 29 %", html_out)

    def test_github_odds_workflow_empty_checkboxes_and_selected_bets_tracking(self) -> None:
        import json
        from main import (
            _update_predictions_history,
            settle_selected_bets_outcomes,
        )
        from models import KaksariPairAnalysis
        from update_live_odds import update_live_odds_snapshot

        root = Path(__file__).resolve().parent.parent
        wf_path = root / ".github" / "workflows" / "update_odds.yml"
        self.assertTrue(wf_path.is_file())
        wf_txt = wf_path.read_text(encoding="utf-8")
        self.assertIn("*/5", wf_txt)
        self.assertIn("update_live_odds.py", wf_txt)
        self.assertIn("toto_odds.json", wf_txt)

        # 1. Oletuksena tyhjät Pelattu-ruudut + GitHub raw toto_odds.json + GitHub-avain UI
        card = build_demo_race_card(target_date="2026-12-29", track_name="Kuopio", use_live_weather=False)
        card.races[0].kaksari_odds = {"1-2": 8.0}
        ra0 = RaceAnalysis(
            card.races[0],
            [
                HorseAnalysis(1, 1, "Varma", "Kuski A", 1, 2100, 0, 36.0, 2.5, 1.0, 40.0),
                HorseAnalysis(1, 2, "Haastaja", "Kuski B", 2, 2100, 0, 20.0, 5.0, 0.5, 22.0),
            ],
            kaksari_value_picks=[KaksariPairAnalysis(1, 2, "Varma", "Haastaja", 16.0, 6.25, 8.0, 1.28, 28.0)],
            kaksari_tier_label="⭐ Vahva pelikohde",
            kaksari_tier_key="strong",
        )
        rep = build_daily_report(card, [ra0])
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            html_txt = generate_web_report(rep, tmp / "index.html").read_text(encoding="utf-8")
            self.assertIn('data-default-stake="10" onchange="onBetCheckboxToggle(this)"', html_txt)
            self.assertNotIn('data-default-stake="10" checked', html_txt)
            self.assertIn("https://raw.githubusercontent.com/jmyllyka/ravi/main/toto_odds.json", html_txt)
            self.assertIn("isSnapshotFresh", html_txt)
            self.assertIn("runWithProxyLock", html_txt)
            self.assertIn("Math.min(6000", html_txt)
            self.assertIn("⚙️ GitHub-avain", html_txt)
            self.assertIn("ravi_github_token", html_txt)
            self.assertIn("selected_bets.json", html_txt)
            self.assertIn("Tallennettu GitHubiin ✓", html_txt)
            self.assertIn("}, 1500)", html_txt)

            # 2. update_live_odds_snapshot kirjoittaa toto_odds.jsonin oikeassa muodossa
            from data_fetcher import VeikkausTotoClient

            mock_api = MagicMock(spec=VeikkausTotoClient)
            mock_api.fetch_cards_for_date.return_value = [{"cardId": 443846285, "trackName": "Kuopio", "country": "FI"}]
            mock_api._fetch_card_pools.return_value = (
                {1: {"pool_id": 901, "pool_name": "Toto5", "percentages": {1: 42.0}, "scratched_runners": set()}},
                {1: 801},
                {1: 701},
            )
            mock_api._fetch_win_distribution.return_value = ({1: 40.0}, {1: 2.3}, 801, set())
            mock_api._fetch_kaksari_odds.return_value = {"1-2": 7.5}

            def _get_json_side(path: str):
                if path == "/card/443846285/races":
                    return {"collection": [{"number": 1, "raceId": 1001, "raceStatus": "OPEN", "startTime": 1798560420000}]}
                if path == "/race/1001/runners":
                    return {"collection": [{"startNumber": 1, "scratched": False}, {"startNumber": 2, "scratched": False}]}
                return {}

            mock_api._get_json.side_effect = _get_json_side
            odds_out = tmp / "toto_odds.json"
            snap = update_live_odds_snapshot(odds_out, target_date="2026-12-29", client=mock_api)
            assert snap is not None
            self.assertIn("updated_epoch_ms", snap)
            self.assertEqual(snap["races"]["1"]["kaksari_odds"]["1-2"], 7.5)
            self.assertEqual(snap["races"]["1"]["runners"]["1"]["toto_pool_pct"], 42.0)

            # 3. Tulosten tarkistus & tilastoseuranta vain selected_bets.jsonissa oleville kohteille
            sel_path = tmp / "selected_bets.json"
            sel_path.write_text(
                json.dumps(
                    {
                        "2026-12-29": {
                            "track_name": "Kuopio",
                            "card_id": 443846285,
                            "bets": [
                                {
                                    "key": "2026-12-29_Kuopio_L1_1-2",
                                    "race_number": 1,
                                    "pair": "1-2",
                                    "odds": 7.5,
                                    "stake": 10.0,
                                    "tier": "strong",
                                    "official": True,
                                }
                            ],
                        }
                    }
                ),
                encoding="utf-8",
            )
            hist_path = tmp / "predictions_history.json"
            hist_path.write_text(
                json.dumps(
                    {
                        "cards": [
                            {
                                "date_str": "2026-12-29",
                                "track_name": "Kuopio",
                                "races": [
                                    {
                                        "race_number": 1,
                                        "race_id": 1001,
                                        "kaksari_pool_id": 701,
                                        "is_novice": False,
                                        "kaksari_tier_key": "strong",
                                        "kaksari_picks": [{"pair": "1-2"}],
                                        "outcome": None,
                                    },
                                    {
                                        "race_number": 2,
                                        "race_id": 1002,
                                        "kaksari_pool_id": 702,
                                        "is_novice": False,
                                        "kaksari_tier_key": "strong",
                                        "kaksari_picks": [{"pair": "3-4"}],
                                        "outcome": None,
                                    },
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            mock_hippos = MagicMock()
            mock_hippos._get_json.return_value = {"results": [{"probable": 750}]}
            with patch("auto_calibrate.resolve_hippos_track_code", return_value="KU"), patch(
                "auto_calibrate.fetch_hippos_race_results",
                return_value=[
                    {"program_number": 1, "placement": 1, "is_gallop": False, "disqualified_code": "", "absent": False},
                    {"program_number": 2, "placement": 2, "is_gallop": False, "disqualified_code": "", "absent": False},
                ],
            ):
                cnt = enrich_history_outcomes_from_hippos(hist_path, client=mock_hippos, selected_bets_path=sel_path)
            # Vain L1 oli selected_bets.jsonissa -> vain L1 sai tuloksen, L2 jäi None
            self.assertEqual(cnt, 1)
            hist_loaded = json.loads(hist_path.read_text(encoding="utf-8"))
            self.assertIsNotNone(hist_loaded["cards"][0]["races"][0]["outcome"])
            self.assertIsNone(hist_loaded["cards"][0]["races"][1]["outcome"])

            settled_cnt = settle_selected_bets_outcomes(sel_path, history_path=hist_path, client=mock_hippos)
            self.assertEqual(settled_cnt, 1)
            sel_after = json.loads(sel_path.read_text(encoding="utf-8"))
            self.assertTrue(sel_after["2026-12-29"]["bets"][0]["outcome"]["won"])
            self.assertAlmostEqual(sel_after["2026-12-29"]["bets"][0]["outcome"]["net_eur"], 65.0, places=1)

            lt_sel = compute_live_tracking_stats(hist_path, selected_bets_path=sel_path)
            self.assertTrue(lt_sel["selected_bets_only"])
            self.assertEqual(lt_sel["all_kaksari"]["bets"], 1)
            self.assertEqual(lt_sel["all_kaksari"]["wins"], 1)
            self.assertAlmostEqual(lt_sel["all_kaksari"]["roi_pct"], 650.0, places=1)

    def test_t75_t65_jackpot_detection_and_winning_class_recommendation(self) -> None:
        from data_fetcher import VeikkausTotoClient

        # 1. Jackpotin tunnistus Veikkauksen kentistä (senttimääräiset arvot euroiksi)
        self.assertAlmostEqual(VeikkausTotoClient._extract_jackpot_eur({"jackpot": 5517253}), 55172.53, places=2)
        self.assertAlmostEqual(VeikkausTotoClient._extract_jackpot_eur({"bonusAmount": 2000000}), 20000.0, places=2)
        self.assertAlmostEqual(VeikkausTotoClient._extract_jackpot_eur({"extraAmount": 500000}), 5000.0, places=2)
        self.assertEqual(VeikkausTotoClient._extract_jackpot_eur({"netPool": 100000}), 0.0)

        w = WeatherInfo("Seinäjoki", 62.7, 22.8, -1.0, 0.0, -1.0, -1.0, 0.0, 2.0, "Pouta", "talvirata", "Talvirata")

        # 2. Toto75 Jackpot + normaali / suosikkikierros -> Vain 7 oikein (2,5x)
        races_jp = []
        analyses_jp = []
        for idx in range(1, 8):
            r = Race(
                idx,
                "Lämminveriset ryhmäajo",
                "15:00",
                2100,
                "auto",
                5000,
                "Seinäjoki",
                [],
                toto_pool_name="Toto75",
                toto_pool_id=755,
                toto_jackpot_eur=55172.53,
                has_jackpot=True,
            )
            ha = [
                HorseAnalysis(idx, 1, f"Kärki {idx}", "Kuski A", 1, 2100, 0, 28.0, 3.2, 0.8, 30.0, toto_pool_name="Toto75", toto_pool_pct=28.0),
                HorseAnalysis(idx, 2, f"Haastaja {idx}", "Kuski B", 2, 2100, 0, 22.0, 4.5, 0.5, 24.0, toto_pool_name="Toto75", toto_pool_pct=22.0),
                HorseAnalysis(idx, 3, f"Ulkopuolinen {idx}", "Kuski C", 3, 2100, 0, 50.0, 2.5, 0.4, 46.0, toto_pool_name="Toto75", toto_pool_pct=50.0),
            ]
            races_jp.append(r)
            analyses_jp.append(RaceAnalysis(r, ha))

        v_jp_norm = build_v_game_system(analyses_jp)
        assert v_jp_norm is not None
        self.assertTrue(v_jp_norm.has_jackpot)
        self.assertAlmostEqual(v_jp_norm.jackpot_eur, 55172.53, places=2)
        self.assertTrue(v_jp_norm.t75_only7_mode)
        self.assertIn("Vain 7 oikein (2,5x)", v_jp_norm.t75_tip)
        self.assertIn("Jackpot maksetaan kokonaisuudessaan ylimpään voittoluokkaan – 2,5x-kerroin maksimoi jackpot-osuuden", v_jp_norm.t75_tip)

        # 3. Toto65 Jackpot + normaali kierros -> Vain ylin voittoluokka (2,5x)
        races_65 = []
        analyses_65 = []
        for idx in range(1, 7):
            r65 = Race(
                idx,
                "Lämminveriset",
                "19:00",
                2100,
                "auto",
                4000,
                "Vermo",
                [],
                toto_pool_name="Toto65",
                toto_pool_id=655,
                toto_jackpot_eur=30000.0,
                has_jackpot=True,
            )
            ha65 = [
                HorseAnalysis(idx, 1, f"T65 A {idx}", "Kuski", 1, 2100, 0, 32.0, 3.0, 0.7, 32.0, toto_pool_name="Toto65", toto_pool_pct=32.0),
                HorseAnalysis(idx, 2, f"T65 B {idx}", "Kuski", 2, 2100, 0, 25.0, 4.0, 0.5, 25.0, toto_pool_name="Toto65", toto_pool_pct=25.0),
            ]
            races_65.append(r65)
            analyses_65.append(RaceAnalysis(r65, ha65))
        v_65 = build_v_game_system(analyses_65)
        assert v_65 is not None
        self.assertTrue(v_65.has_jackpot)
        self.assertTrue(v_65.t75_only7_mode)
        self.assertIn("2,5x", v_65.t75_tip)
        self.assertIn("Jackpot maksetaan kokonaisuudessaan ylimpään voittoluokkaan", v_65.t75_tip)

        # 4. Poikkeuksellisen vaikea T75-yllätyskierros (0 varmaa + useita < 15 % suosikkeja) -> Kaikki voittoluokat (7-6-5)
        races_hard = []
        analyses_hard = []
        for idx in range(1, 8):
            rh = Race(
                idx,
                "Tasainen ryhmä",
                "15:00",
                2100,
                "auto",
                5000,
                "Seinäjoki",
                [],
                toto_pool_name="Toto75",
                toto_pool_id=756,
                toto_jackpot_eur=50000.0,
                has_jackpot=True,
            )
            hah = [
                HorseAnalysis(idx, pno, f"Yllättäjä {idx}-{pno}", "Kuski", pno, 2100, 0, 12.5, 8.0, 0.2, 12.5, toto_pool_name="Toto75", toto_pool_pct=12.5)
                for pno in range(1, 9)
            ]
            races_hard.append(rh)
            analyses_hard.append(RaceAnalysis(rh, hah))
        v_jp_hard = build_v_game_system(analyses_hard)
        assert v_jp_hard is not None
        self.assertTrue(v_jp_hard.has_jackpot)
        self.assertFalse(v_jp_hard.t75_only7_mode)
        self.assertIn("KAIKKI VOITTOLUOKAT (7-6-5)", v_jp_hard.t75_tip)

        # 5. HTML-sivu näyttää jackpot-parametrit RAVI_CONFIGissa ja päivittää JS:ssä
        rep = build_daily_report(RaceCard("2027-01-02", "Seinäjoki", "Sj", w, races_jp), analyses_jp)
        with tempfile.TemporaryDirectory() as tmp_dir:
            html_jp = generate_web_report(rep, Path(tmp_dir) / "jp.html").read_text(encoding="utf-8")
            self.assertIn('"has_jackpot": true', html_jp)
            self.assertIn("55172.53", html_jp)
            self.assertIn("JACKPOT", html_jp)
            self.assertIn("Jackpot maksetaan kokonaisuudessaan ylimpään voittoluokkaan", html_jp)

    def test_single_race_refresh_bypasses_toto_odds_cache_while_global_uses_it(self) -> None:
        from web_generator import generate_web_report

        w = WeatherInfo("Seinäjoki", 62.7, 22.8, -1.0, 0.0, -1.0, -1.0, 0.0, 2.0, "Pouta", "talvirata", "Talvirata")
        r = Race(1, "Lämminveriset ryhmäajo", "15:00", 2100, "auto", 5000, "Seinäjoki", [])
        ha = [HorseAnalysis(1, 1, "Testihevonen", "Kuski A", 1, 2100, 0, 35.0, 2.8, 0.9, 30.0)]
        rep = build_daily_report(RaceCard("2027-01-02", "Seinäjoki", "Sj", w, [r]), [RaceAnalysis(r, ha)])
        with tempfile.TemporaryDirectory() as tmp_dir:
            html = generate_web_report(rep, Path(tmp_dir) / "split.html").read_text(encoding="utf-8")
            single_block = html.split("async function refreshSingleRace(")[1].split("async function refreshLiveOdds(")[0]
            global_block = html.split("async function refreshLiveOdds(")[1].split("</script>")[0]

            # Yläpalkin yleispäivitys käyttää ensisijaisesti toto_odds.json-välimuistia
            self.assertIn("isSnapshotFresh(", global_block)
            self.assertLess(global_block.find("loadCachedOddsJson(true)"), global_block.find("fetchAndRenderRace"))

            # Yksittäislähdön päivitys ohittaa toto_odds.json-tarkistuksen ja kutsuu suoraan live-hakua
            self.assertNotIn("isSnapshotFresh(", single_block)
            self.assertIn("fetchAndRenderRace(raceNum, true)", single_block)
            self.assertLess(single_block.find("fetchAndRenderRace(raceNum, true)"), single_block.find("loadCachedOddsJson(true)"))

    def test_weekend_10am_schedule_and_v_pool_snapshot_sync(self) -> None:
        from update_live_odds import update_live_odds_snapshot
        from web_generator import generate_web_report

        wf_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "update_odds.yml"
        wf_text = wf_path.read_text(encoding="utf-8")
        self.assertIn('cron: "*/10 7-10 * * 0,6"', wf_text)
        self.assertIn('cron: "*/5 10-16 * * 0,6"', wf_text)
        self.assertIn('"$HM" -ge 955', wf_text)

        class _FakeVPoolClient:
            def fetch_cards_for_date(self, date_str: str):
                return [{"cardId": 999, "country": "FI", "raceType": "TROTTING", "trackName": "Seinäjoki"}]

            def _get_json(self, path: str):
                if path == "/card/999/races":
                    return {"collection": [{"raceId": 4001, "number": 4, "raceStatus": "OPEN", "startTime": 1798892400000}]}
                if path == "/race/4001/runners":
                    return {"collection": [{"startNumber": 1, "winOdds": 250}, {"startNumber": 2, "winOdds": 800}]}
                return {}

            def _fetch_card_pools(self, card_id):
                return (
                    {
                        4: {
                            "pool_id": 755,
                            "pool_name": "Toto75",
                            "jackpot_eur": 55172.53,
                            "has_jackpot": True,
                            "percentages": {1: 42.35, 2: 8.15},
                            "scratched_runners": set(),
                        }
                    },
                    {4: 1004},
                    {4: 2004},
                )

            def _fetch_win_distribution(self, race_id, known_win_pool_id=None):
                return ({1: 35.0, 2: 12.0}, {1: 2.5, 2: 8.0}, 1004, set())

            def _fetch_kaksari_odds(self, kak_pool_id):
                return {"1-2": 9.4}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_json = Path(tmp_dir) / "toto_odds.json"
            open_json = Path(tmp_dir) / "opening_odds.json"
            payload = update_live_odds_snapshot(
                out_json,
                opening_path=open_json,
                target_date="2027-01-02",
                client=_FakeVPoolClient(),
            )
            assert payload is not None
            self.assertEqual(payload["races"]["4"]["runners"]["1"]["v_pct"], 42.35)
            self.assertEqual(payload["races"]["4"]["runners"]["1"]["toto_pool_pct"], 42.35)
            self.assertTrue(payload["v_pools"])
            self.assertEqual(payload["v_pools"][0]["pool_name"], "Toto75")

            w = WeatherInfo("Seinäjoki", 62.7, 22.8, -1.0, 0.0, -1.0, -1.0, 0.0, 2.0, "Pouta", "talvirata", "Talvirata")
            r = Race(4, "Toto75-1", "15:00", 2100, "auto", 5000, "Seinäjoki", [], toto_pool_name="Toto75", toto_pool_id=755)
            ha = [HorseAnalysis(4, 1, "Suosikki", "Kuski A", 1, 2100, 0, 30.0, 2.5, 0.8, 38.0, toto_pool_name="Toto75", toto_pool_pct=30.0)]
            rep = build_daily_report(RaceCard("2027-01-02", "Seinäjoki", "Sj", w, [r]), [RaceAnalysis(r, ha)])
            html = generate_web_report(rep, Path(tmp_dir) / "v_sync.html").read_text(encoding="utf-8")
            self.assertIn("syncSnapshotVPools(cached);", html)
            self.assertIn("runner.v_pct !== null && runner.v_pct !== undefined", html)
            self.assertIn("updateVGameSystem();", html)

    def test_toto75_budget_expansion_15_to_20_eur_with_value_challengers(self) -> None:
        from web_generator import generate_web_report

        w = WeatherInfo("Seinäjoki", 62.7, 22.8, -1.0, 0.0, -1.0, -1.0, 0.0, 2.0, "Pouta", "talvirata", "Talvirata")
        races = []
        analyses = []
        for idx in range(1, 8):
            sm = "auto" if idx == 1 else "volt"
            r = Race(idx, "Lämminveriset", "15:00", 2100, sm, 5000, "Seinäjoki", [], toto_pool_name="Toto75", toto_pool_id=755)
            if idx == 1:
                # 1 huippuvarma (44 % vs 42 %), ei pidä laajentaa jos muut riittävät
                ha = [
                    HorseAnalysis(idx, 1, "Varma Tähti", "Kuski A", 1, 2100, 0, 42.0, 2.1, 1.0, 44.0, toto_pool_name="Toto75", toto_pool_pct=42.0),
                    HorseAnalysis(idx, 2, "Pieni Haastaja", "Kuski B", 2, 2100, 0, 6.0, 12.0, 0.2, 10.0, toto_pool_name="Toto75", toto_pool_pct=6.0),
                    HorseAnalysis(idx, 3, "Statisti", "Kuski C", 3, 2100, 0, 52.0, 3.0, 0.1, 46.0, toto_pool_name="Toto75", toto_pool_pct=52.0),
                ]
            else:
                # Voltti: #1 (39 %) & #2 (39 %) eivät ole >=40 % varmoja, summa 78 % >= 78 % -> perusrunko 64 riviä (3,20 €),
                # ja #3 (11 % vs 4 %) + #4 (10 % vs 3 %) lisätään arvo-haastajina kunnes 300–400 riviä (15–20 €);
                # AlleRajan (#5, 5 % vs 1 %) alle 9 % ei kelpaa lisäykseen.
                ha = [
                    HorseAnalysis(idx, 1, f"Suosikki {idx}", "Kuski A", 1, 2100, 0, 41.0, 2.2, 0.8, 39.0, toto_pool_name="Toto75", toto_pool_pct=41.0),
                    HorseAnalysis(idx, 2, f"Toinen {idx}", "Kuski B", 2, 2100, 0, 40.0, 2.5, 0.6, 39.0, toto_pool_name="Toto75", toto_pool_pct=40.0),
                    HorseAnalysis(idx, 3, f"ArvoHaastajaA {idx}", "Kuski C", 3, 2100, 0, 4.0, 15.0, 0.5, 11.0, toto_pool_name="Toto75", toto_pool_pct=4.0),
                    HorseAnalysis(idx, 4, f"ArvoHaastajaB {idx}", "Kuski D", 4, 2100, 0, 3.0, 20.0, 0.4, 10.0, toto_pool_name="Toto75", toto_pool_pct=3.0),
                    HorseAnalysis(idx, 5, f"AlleRajan {idx}", "Kuski F", 5, 2100, 0, 1.0, 30.0, 0.1, 5.0, toto_pool_name="Toto75", toto_pool_pct=1.0),
                ]
            races.append(r)
            analyses.append(RaceAnalysis(r, ha))

        v_sys = build_v_game_system(analyses)
        assert v_sys is not None
        self.assertEqual(v_sys.pool_name, "Toto75")
        self.assertEqual(v_sys.row_price, 0.05)
        self.assertGreaterEqual(v_sys.total_rows, 300)
        self.assertLessEqual(v_sys.total_rows, 400)
        self.assertGreaterEqual(v_sys.total_cost_eur, 15.0)
        self.assertLessEqual(v_sys.total_cost_eur, 20.0)
        # Varmakohde säilyy varmana eikä alle 9 % hevosia tai ylipelattuja lisätä
        self.assertEqual(v_sys.legs[0].selections, [1])
        all_labels = " ".join(lbl for leg in v_sys.legs for lbl in leg.runner_labels)
        self.assertIn("+Haastaja (arvo)", all_labels)
        self.assertFalse(any("AlleRajan" in lbl for leg in v_sys.legs for lbl in leg.runner_labels))

        # Myös web-raportin staattinen ja JS-puoli sisältävät 15–20 € budjettilogiikan
        rep = build_daily_report(RaceCard("2027-01-02", "Seinäjoki", "Sj", w, races), analyses)
        with tempfile.TemporaryDirectory() as tmp_dir:
            html = generate_web_report(rep, Path(tmp_dir) / "t75_budget.html").read_text(encoding="utf-8")
            self.assertIn("+Haastaja (arvo)", html)
            self.assertIn("targetMinRows = isT75Pool ? 300 : 0", html)
            self.assertIn("maxTotalRows = isT75Pool ? 400", html)

    def test_broadcast_interview_selector_and_trainer_stats_feedback(self) -> None:
        from comment_analyzer import get_trainer_broadcast_profile
        from trainer_tracker import (
            build_trainer_stats_payload,
            compute_broadcast_multiplier,
            load_trainer_stats,
            save_trainer_stats,
            sync_broadcast_interviews_into_history,
        )
        from web_generator import generate_web_report

        records = [
            # Luotettava valmentaja (3/4 Top-3 -> 1.25x)
            {"date": "2026-12-01", "track": "Vermo", "race_number": 1, "race_id": 11, "program_number": 1, "trainer": "Kokenut Luotettava", "score": 2, "evaluated": True, "placement": 1, "top2_hit": True, "top3_hit": True},
            {"date": "2026-12-05", "track": "Vermo", "race_number": 2, "race_id": 12, "program_number": 2, "trainer": "Kokenut Luotettava", "score": 2, "evaluated": True, "placement": 2, "top2_hit": True, "top3_hit": True},
            {"date": "2026-12-09", "track": "Teivo", "race_number": 3, "race_id": 13, "program_number": 3, "trainer": "Kokenut Luotettava", "score": 1, "evaluated": True, "placement": 3, "top2_hit": False, "top3_hit": True},
        ] + [
            # Yltiöoptimistinen valmentaja (0/4 Top-3 -> 1.10x)
            {"date": f"2026-12-0{i}", "track": "Oulu", "race_number": i, "race_id": 20 + i, "program_number": 1, "trainer": "Yltiö Kehuja", "score": 2, "evaluated": True, "placement": 8, "top2_hit": False, "top3_hit": False}
            for i in range(1, 5)
        ]

        rel_luot = compute_trainer_reliability(records, "Kokenut Luotettava")
        rel_neut = compute_trainer_reliability(records, "Tuntematon Neutraali")
        rel_over = compute_trainer_reliability(records, "Yltiö Kehuja")
        self.assertEqual(compute_broadcast_multiplier(rel_luot), (1.25, "Luotettava"))
        self.assertEqual(compute_broadcast_multiplier(rel_neut), (1.18, "Neutraali"))
        self.assertEqual(compute_broadcast_multiplier(rel_over), (1.10, "Yltiöoptimistinen"))

        # Palautekytkentä: lähetyksessä annettu +2 arvio arvioidaan ja siirtyy valmentajan historiaan
        stats_in = {
            "version": 1,
            "trainers": {},
            "broadcast_interviews": [
                {
                    "key": "2027-01-02_Seinäjoki_L5_#7",
                    "date": "2027-01-02",
                    "track": "Seinäjoki",
                    "race_number": 5,
                    "race_id": 905,
                    "program_number": 7,
                    "horse": "Lähetyshit",
                    "trainer": "Kokenut Luotettava",
                    "score": 2,
                    "evaluated": False,
                }
            ],
        }
        mock_api = MagicMock()
        mock_api._get_json.return_value = {"raceStatus": "OFFICIAL", "results": [{"position": 2, "startNumber": 7}]}
        synced = sync_broadcast_interviews_into_history(records, stats_in, "2027-01-02", client=mock_api)
        self.assertGreaterEqual(synced, 1)
        self.assertTrue(stats_in["broadcast_interviews"][0]["evaluated"])
        self.assertTrue(stats_in["broadcast_interviews"][0]["top2_hit"])
        payload = build_trainer_stats_payload(records, existing_stats=stats_in, updated_at="2027-01-02 16:00:00")
        self.assertEqual(payload["trainers"]["Kokenut Luotettava"]["broadcast_positive_calls"], 1)
        self.assertEqual(payload["trainers"]["Kokenut Luotettava"]["broadcast_top3_hits"], 1)
        self.assertEqual(payload["trainers"]["Kokenut Luotettava"]["broadcast_multiplier"], 1.25)

        with tempfile.TemporaryDirectory() as tmp_dir:
            ts_path = Path(tmp_dir) / "trainer_stats.json"
            save_trainer_stats(ts_path, payload)
            loaded = load_trainer_stats(ts_path)
            self.assertEqual(loaded["trainers"]["Yltiö Kehuja"]["broadcast_multiplier"], 1.1)
            self.assertEqual(get_trainer_broadcast_profile("Kokenut Luotettava", trainer_stats_path=ts_path), (1.25, "Luotettava"))

            # HTML + JS-tarkistus
            w = WeatherInfo("Seinäjoki", 62.7, 22.8, 0.0, 0.0, 0.0, 0.0, 0.0, 2.0, "Pouta", "kostea", "Kostea")
            d1 = DriverStats("Kokenut Luotettava", 100, 20, 40, 20, 5, 10)
            h1 = HorseEntry(1, "Lähetyshit", 5, "Seinäjoki", d1, "Kokenut Luotettava", 1, betting_share_pct=20.0, win_odds=4.5)
            h2 = HorseEntry(2, "Kaveri", 5, "Seinäjoki", DriverStats("Yltiö Kehuja", 100, 10, 20, 10, 1, 2), "Yltiö Kehuja", 2, betting_share_pct=30.0, win_odds=3.2)
            race = Race(5, "Lämminveriset ryhmäajo", "15:25", 2100, "auto", 4000, "Seinäjoki", [h1, h2], kaksari_odds={"1-2": 9.5}, toto_pool_name="Toto75")
            card = RaceCard("2027-01-02", "Seinäjoki", "Sj", w, [race])
            ra = analyze_race(race, card, trainer_records=records)
            ha1 = next(a for a in ra.analyses if a.program_number == 1)
            ha2 = next(a for a in ra.analyses if a.program_number == 2)
            self.assertEqual(ha1.trainer_broadcast_multiplier, 1.25)
            self.assertEqual(ha2.trainer_broadcast_multiplier, 1.10)

            rep = build_daily_report(card, [ra])
            html = generate_web_report(rep, Path(tmp_dir) / "bcast.html").read_text(encoding="utf-8")
            self.assertIn("🎙️ <strong>Lähetyskommentti:</strong>", html)
            self.assertIn("0 Ei merkintää", html)
            self.assertIn("+1 Positiivinen", html)
            self.assertIn("+2 Valmentaja kehui", html)
            self.assertIn("-1 Varovainen", html)
            self.assertIn('data-trainer-mult="1.25"', html)
            self.assertIn('data-trainer-mult="1.10"', html)
            self.assertIn("ravi_broadcast_comments_v1", html)
            self.assertIn("trainer_stats.json", html)
            self.assertIn("recalculateRaceAfterBroadcast(", html)
            self.assertIn("weight *= tMult", html)


if __name__ == "__main__":
    unittest.main()

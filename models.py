"""Tietomallit Suomen raviavustaja-järjestelmälle."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PastStart:
    """Yksittäinen hevosen aiempi kilpailustartti."""

    date: str  # YYYY-MM-DD
    track: str
    distance_m: int
    start_method: str  # "auto" tai "volt"
    post_position: int
    placement: Optional[int]  # 1, 2, 3... tai None jos hylätty/keskeyttänyt
    is_gallop: bool = False
    is_dq: bool = False
    km_time_sec: Optional[float] = None  # esim. 14.2 sekuntia yli 1:00 -> 74.2 s/km
    track_condition: str = "hyvä"  # "hyvä", "kostea", "raskas", "talvirata"
    shoeing: str = "CC"  # "CC" (kaikki kengät), "C/" (etukengät), "/C" (takakengät), "//" (ilman kenkiä)
    equipment: List[str] = field(default_factory=list)
    field_size: int = 12


@dataclass
class DriverStats:
    """Ohjastajan yleiset ja ratakohtaiset tilastot."""

    name: str
    overall_starts: int = 0
    overall_wins: int = 0
    overall_places: int = 0  # sijat 1-3
    track_starts: int = 0
    track_wins: int = 0
    track_places: int = 0

    @property
    def overall_win_pct(self) -> float:
        return (self.overall_wins / self.overall_starts * 100.0) if self.overall_starts > 0 else 0.0

    @property
    def overall_place_pct(self) -> float:
        return (self.overall_places / self.overall_starts * 100.0) if self.overall_starts > 0 else 0.0

    @property
    def track_win_pct(self) -> float:
        return (self.track_wins / self.track_starts * 100.0) if self.track_starts > 0 else 0.0

    @property
    def track_place_pct(self) -> float:
        return (self.track_places / self.track_starts * 100.0) if self.track_starts > 0 else 0.0


@dataclass
class HorseEntry:
    """Lähtölistalla mukana oleva hevonen."""

    program_number: int
    name: str
    age: int
    home_track: str
    driver: DriverStats
    trainer: str = ""
    post_position: int = 1
    distance_m: int = 2100
    handicap_m: int = 0  # 0, 20, 40, 60...
    current_shoeing: str = "CC"
    prev_shoeing: str = "CC"
    current_equipment: List[str] = field(default_factory=list)
    prev_equipment: List[str] = field(default_factory=list)
    betting_share_pct: float = 0.0  # Kannatus-% pelijakaumasta (Voittaja tai Toto-peli)
    win_odds: Optional[float] = None
    toto_pool_name: Optional[str] = None  # esim. "Toto4", "Toto5", "Toto65", "Toto75", "Toto76"
    toto_pool_pct: Optional[float] = None  # Toto-pelin peliprosentti
    past_starts: List[PastStart] = field(default_factory=list)
    scratched: bool = False  # Poissa
    raw_comment: str = ""


@dataclass
class KaksariPairAnalysis:
    """Kaksari-yhdistelmän (i, j) todennäköisyys, kerroinraja ja odotusarvo."""

    runner1: int
    runner2: int
    name1: str
    name2: str
    prob_pct: float  # Harvillen todennäköisyys P(i, j) prosentteina
    odds_limit: float  # 1 / P(i, j)
    market_odds: Optional[float] = None
    expected_value: Optional[float] = None  # market_odds / odds_limit
    edge_pct: Optional[float] = None  # (EV - 1) * 100


@dataclass
class Race:
    """Yksittäinen ravilähtö."""

    race_number: int
    name: str
    start_time: str  # HH:MM
    distance_m: int
    start_method: str  # "auto" tai "volt"
    prize_eur: int = 2000
    track_name: str = ""
    runners: List[HorseEntry] = field(default_factory=list)
    race_id: Optional[int] = None
    win_pool_id: Optional[int] = None
    kaksari_pool_id: Optional[int] = None
    kaksari_odds: Dict[str, float] = field(default_factory=dict)  # "r1-r2" -> kerroin
    toto_pool_name: Optional[str] = None
    toto_pool_id: Optional[int] = None
    toto_jackpot_eur: float = 0.0
    has_jackpot: bool = False
    race_status: str = "OPEN"  # OPEN, CLOSED, OFFICIAL, FINISHED, CANCELLED
    start_timestamp_ms: Optional[int] = None


@dataclass
class WeatherInfo:
    """Raviradan säätiedot ja arvioitu radan kunto."""

    track_name: str
    latitude: float
    longitude: float
    temp_c: float
    precipitation_24h_mm: float
    temp_24h_avg_c: float
    forecast_temp_c: float
    forecast_precip_mm: float
    wind_ms: float
    condition_label: str  # esim. "Pouta", "Vesisade", "Lumisade"
    track_condition: str  # "hyvä", "kostea", "raskas", "talvirata"
    summary: str


@dataclass
class RaceCard:
    """Päivän ravitapahtuma yhdellä raviradalla."""

    date_str: str  # YYYY-MM-DD
    track_name: str
    track_code: str
    weather: WeatherInfo
    races: List[Race] = field(default_factory=list)
    source: str = "veikkaus"
    card_id: Optional[int] = None


@dataclass
class FactorDetail:
    """Yksittäisen analyysimuuttujan pisteytys ja selite."""

    key: str
    title: str
    score: float  # normalisoimaton vaikutus (-1.0 .. +1.0 tai vastaava)
    summary: str


@dataclass
class HorseAnalysis:
    """Hevosen analyysitulokset yhdessä lähdössä."""

    race_number: int
    program_number: int
    horse_name: str
    driver_name: str
    post_position: int
    distance_m: int
    handicap_m: int
    betting_share_pct: float
    win_odds: Optional[float]
    raw_score: float
    forecast_pct: float
    scratched: bool = False
    toto_pool_name: Optional[str] = None
    toto_pool_pct: Optional[float] = None
    opening_win_odds: Optional[float] = None
    odds_drop_pct: Optional[float] = None
    is_odds_dropping: bool = False
    trainer_name: str = ""
    comment_summary: str = ""
    comment_score: Optional[int] = None
    trainer_reliability_text: str = ""
    trainer_is_reliable: bool = False
    trainer_broadcast_multiplier: float = 1.18
    trainer_category: str = "Neutraali"
    factors: Dict[str, FactorDetail] = field(default_factory=dict)
    positive_signals: List[str] = field(default_factory=list)
    is_upset: bool = False
    upset_reason: str = ""
    gallop_rate: float = 0.0
    has_novice_segment_edge: bool = False
    is_v_banker: bool = False
    is_v_overbet: bool = False
    is_v_idea: bool = False
    v_tag_label: str = ""


@dataclass
class VGameLeg:
    """Yhden V-pelikohteen (Toto4/5/65/75/76) järjestelmämerkinnät."""

    leg_number: int
    race_number: int
    pool_name: str
    selections: List[int] = field(default_factory=list)
    banker_nums: List[int] = field(default_factory=list)
    idea_nums: List[int] = field(default_factory=list)
    overbet_nums: List[int] = field(default_factory=list)
    added_value_nums: List[int] = field(default_factory=list)
    is_banker_leg: bool = False
    runner_labels: List[str] = field(default_factory=list)


@dataclass
class VGameSystem:
    """Päivän pää-V-peliin ehdotettu systeemirunko sekä parhaat varmat ja ideamerkit."""

    pool_name: str
    legs: List[VGameLeg] = field(default_factory=list)
    total_rows: int = 0
    row_price: float = 0.05
    total_cost_eur: float = 0.0
    best_banker: Optional[HorseAnalysis] = None
    best_idea: Optional[HorseAnalysis] = None
    top_overbet: Optional[HorseAnalysis] = None
    t75_only7_mode: Optional[bool] = None
    t75_tip: str = ""
    has_jackpot: bool = False
    jackpot_eur: float = 0.0


@dataclass
class RaceAnalysis:
    """Lähdön analysoitu kokonaisuus."""

    race: Race
    analyses: List[HorseAnalysis] = field(default_factory=list)
    kaksari_value_picks: List[KaksariPairAnalysis] = field(default_factory=list)
    segment_breed: str = ""
    segment_tier: str = ""
    is_novice_race: bool = False
    uncertainty_warning: str = ""
    kaksari_tier_label: str = ""
    kaksari_tier_key: str = ""


@dataclass
class DailyReport:
    """Koko ravipäivän analyysiraportti."""

    race_card: RaceCard
    race_analyses: List[RaceAnalysis] = field(default_factory=list)
    upsets: List[HorseAnalysis] = field(default_factory=list)
    statistical_highlights: List[str] = field(default_factory=list)
    v_game_system: Optional[VGameSystem] = None
    live_tracking: Dict[str, Any] = field(default_factory=dict)

from __future__ import annotations

from dataclasses import dataclass
import os

import psycopg
from dotenv import load_dotenv
load_dotenv()
def get_db_connection():
    return psycopg.connect(os.environ["DATABASE_URL"])
def test_db_connection() -> bool:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1
@dataclass
class MarketQuote:

    fixture_id: int
    market: str
    selection: str
    odd: float
SUPPORTED_MARKETS = {
    "Match Winner": ["Home", "Draw", "Away"],
    "Double Chance": ["1X", "12", "X2"],
    "Both Teams Score": ["Yes", "No"],
    "Goals Over/Under": [
        "Over 1.5",
        "Under 1.5",
        "Over 2.5",
        "Under 2.5",
        "Over 3.5",
        "Under 3.5",
    ],
}

def implied_probability(odd: float) -> float:
    if odd <= 1:
        return 0.0
    return 1 / odd
def edge(model_probability: float, odd: float) -> float:
    return model_probability - implied_probability(odd)
def is_value_bet(model_probability: float, odd: float, min_edge: float = 0.05) -> bool:
    return edge(model_probability, odd) >= min_edge

def expected_value(model_probability: float, odd: float) -> float:
    return (model_probability * odd) - 1
@dataclass
class MarketOpportunity:
    fixture_id: int
    market: str
    selection: str
    odd: float
    model_probability: float
    implied_probability: float
    edge: float
    expected_value: float
def build_opportunity(
    fixture_id: int,
    market: str,
    selection: str,
    odd: float,
    model_probability: float,
) -> MarketOpportunity:
    return MarketOpportunity(
        fixture_id=fixture_id,
        market=market,
        selection=selection,
        odd=odd,
        model_probability=model_probability,
        implied_probability=implied_probability(odd),
        edge=edge(model_probability, odd),
        expected_value=expected_value(model_probability, odd),
    )

def get_market_quotes(fixture_id: int) -> list[MarketQuote]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (bookmaker_id, bet_name, value_name)
                fixture_id, bet_name, value_name, odd
                FROM odds
                WHERE fixture_id = %s
                ORDER BY bookmaker_id, bet_name, value_name, collected_at DESC
                """,
                (fixture_id,),
            )
            return [
                MarketQuote(
                    fixture_id=row[0],
                    market=row[1],
                    selection=row[2],
                    odd=float(row[3]),
                )
                for row in cur.fetchall()
            ]

def get_supported_market_quotes(fixture_id: int) -> list[MarketQuote]:
    quotes = get_market_quotes(fixture_id)

    return [
        quote
        for quote in quotes
        if quote.market in SUPPORTED_MARKETS
        and quote.selection in SUPPORTED_MARKETS[quote.market]
    ] 

def get_best_quotes(fixture_id: int) -> list[MarketQuote]:
    quotes = remove_outlier_quotes(
    get_supported_market_quotes(fixture_id)
)
    best: dict[tuple[str, str], MarketQuote] = {}

    for quote in quotes:
        key = (quote.market, quote.selection)

        if key not in best or quote.odd > best[key].odd:
            best[key] = quote

    return list(best.values())     

def get_fixture_context(fixture_id: int):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT fixture_id, kickoff_utc, home_team_id, away_team_id
                FROM fixtures
                WHERE fixture_id = %s
                """,
                (fixture_id,),
            )
            return cur.fetchone()

def get_team_history(team_id: int, before_kickoff, limit: int = 20):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    home_team_id,
                    away_team_id,
                    home_goals,
                    away_goals
                FROM fixtures
                WHERE kickoff_utc < %s
                  AND home_goals IS NOT NULL
                  AND away_goals IS NOT NULL
                  AND (home_team_id = %s OR away_team_id = %s)
                ORDER BY kickoff_utc DESC
                LIMIT %s
                """,
                (before_kickoff, team_id, team_id, limit),
            )
            return cur.fetchall()  

def summarize_team_history(team_id: int, matches):
    played = len(matches)

    if played == 0:
        return None

    goals_for = 0
    goals_against = 0
    over_15 = 0
    over_25 = 0
    over_35 = 0
    btts = 0
    wins = 0
    draws = 0
    losses = 0

    for home_team_id, away_team_id, home_goals, away_goals in matches:
        is_home = home_team_id == team_id

        gf = home_goals if is_home else away_goals
        ga = away_goals if is_home else home_goals

        goals_for += gf
        goals_against += ga

        total_goals = home_goals + away_goals

        if total_goals > 1.5:
            over_15 += 1
        if total_goals > 2.5:
            over_25 += 1
        if total_goals > 3.5:
            over_35 += 1
        if home_goals > 0 and away_goals > 0:
            btts += 1

        if gf > ga:
            wins += 1
        elif gf == ga:
            draws += 1
        else:
            losses += 1

    return {
        "played": played,
        "goals_for_avg": goals_for / played,
        "goals_against_avg": goals_against / played,
        "over_15_rate": over_15 / played,
        "over_25_rate": over_25 / played,
        "over_35_rate": over_35 / played,
        "btts_rate": btts / played,
        "win_rate": wins / played,
        "draw_rate": draws / played,
        "loss_rate": losses / played,
    } 

def estimate_goal_probabilities(home_stats, away_stats):
    return {
        "Over 1.5": (
            home_stats["over_15_rate"] + away_stats["over_15_rate"]
        ) / 2,
        "Under 1.5": 1 - (
            home_stats["over_15_rate"] + away_stats["over_15_rate"]
        ) / 2,
        "Over 2.5": (
            home_stats["over_25_rate"] + away_stats["over_25_rate"]
        ) / 2,
        "Under 2.5": 1 - (
            home_stats["over_25_rate"] + away_stats["over_25_rate"]
        ) / 2,
        "Over 3.5": (
            home_stats["over_35_rate"] + away_stats["over_35_rate"]
        ) / 2,
        "Under 3.5": 1 - (
            home_stats["over_35_rate"] + away_stats["over_35_rate"]
        ) / 2,
        "Yes": (
            home_stats["btts_rate"] + away_stats["btts_rate"]
        ) / 2,
        "No": 1 - (
            home_stats["btts_rate"] + away_stats["btts_rate"]
        ) / 2,
    } 

def get_goal_opportunities(fixture_id: int) -> list[MarketOpportunity]:
    fixture = get_fixture_context(fixture_id)
    kickoff = fixture[1]
    home_team_id = fixture[2]
    away_team_id = fixture[3]

    home_stats = summarize_team_history(
        home_team_id,
        get_team_history(home_team_id, kickoff, 20),
    )
    away_stats = summarize_team_history(
        away_team_id,
        get_team_history(away_team_id, kickoff, 20),
    )

    if home_stats is None or away_stats is None:
        return []
    if home_stats["played"] < 5 or away_stats["played"] < 5:
        return []
    probabilities = estimate_smoothed_goal_probabilities(home_stats, away_stats)
    quotes = get_best_quotes(fixture_id)

    opportunities = []

    for quote in quotes:
        if quote.selection not in probabilities:
            continue

        opportunities.append(
            build_opportunity(
                fixture_id=fixture_id,
                market=quote.market,
                selection=quote.selection,
                odd=quote.odd,
                model_probability=probabilities[quote.selection],
            )
        )

    return opportunities

def get_value_goal_opportunities(
    fixture_id: int,
    min_edge: float = 0.05,
) -> list[MarketOpportunity]:
    opportunities = get_goal_opportunities(fixture_id)

    value_bets = [
        opportunity
        for opportunity in opportunities
        if opportunity.edge >= min_edge
        and opportunity.expected_value > 0
    ]

    return sorted(
        value_bets,
        key=lambda opportunity: opportunity.expected_value,
        reverse=True,
    )

def smooth_probability(rate: float, played: int, prior: float = 0.50, strength: int = 6) -> float:
    observed = rate * played
    return (observed + prior * strength) / (played + strength) 

def estimate_smoothed_goal_probabilities(home_stats, away_stats):
    def combined(rate_name: str) -> float:
        home_probability = smooth_probability(
            home_stats[rate_name],
            home_stats["played"],
        )
        away_probability = smooth_probability(
            away_stats[rate_name],
            away_stats["played"],
        )
        return (home_probability + away_probability) / 2

    over_15 = combined("over_15_rate")
    over_25 = combined("over_25_rate")
    over_35 = combined("over_35_rate")
    btts = combined("btts_rate")

    return {
        "Over 1.5": over_15,
        "Under 1.5": 1 - over_15,
        "Over 2.5": over_25,
        "Under 2.5": 1 - over_25,
        "Over 3.5": over_35,
        "Under 3.5": 1 - over_35,
        "Yes": btts,
        "No": 1 - btts,
    }   

def estimate_match_winner_probabilities(home_stats, away_stats):
    home_win = (
        smooth_probability(
            home_stats["win_rate"],
            home_stats["played"],
        )
        +
        smooth_probability(
            away_stats["loss_rate"],
            away_stats["played"],
        )
    ) / 2

    draw = (
        smooth_probability(
            home_stats["draw_rate"],
            home_stats["played"],
        )
        +
        smooth_probability(
            away_stats["draw_rate"],
            away_stats["played"],
        )
    ) / 2

    away_win = (
        smooth_probability(
            home_stats["loss_rate"],
            home_stats["played"],
        )
        +
        smooth_probability(
            away_stats["win_rate"],
            away_stats["played"],
        )
    ) / 2

    total = home_win + draw + away_win

    return {
        "Home": home_win / total,
        "Draw": draw / total,
        "Away": away_win / total,
    } 

def get_match_winner_opportunities(fixture_id: int) -> list[MarketOpportunity]:
    fixture = get_fixture_context(fixture_id)
    kickoff = fixture[1]
    home_team_id = fixture[2]
    away_team_id = fixture[3]

    home_stats = summarize_team_history(
        home_team_id,
        get_team_history(home_team_id, kickoff, 20),
    )
    away_stats = summarize_team_history(
        away_team_id,
        get_team_history(away_team_id, kickoff, 20),
    )

    if home_stats is None or away_stats is None:
        return []
    if home_stats["played"] < 10 or away_stats["played"] < 10:
        return []
    probabilities = estimate_match_winner_probabilities(
        home_stats,
        away_stats,
    )

    quotes = get_best_quotes(fixture_id)
    opportunities = []

    for quote in quotes:
        if quote.market != "Match Winner":
            continue

        if quote.selection not in probabilities:
            continue

        opportunities.append(
            build_opportunity(
                fixture_id=fixture_id,
                market=quote.market,
                selection=quote.selection,
                odd=quote.odd,
                model_probability=probabilities[quote.selection],
            )
        )

    return opportunities

def remove_outlier_quotes(quotes: list[MarketQuote]) -> list[MarketQuote]:
    grouped: dict[tuple[str, str], list[MarketQuote]] = {}

    for quote in quotes:
        key = (quote.market, quote.selection)
        grouped.setdefault(key, []).append(quote)

    filtered = []

    for group in grouped.values():
        odds = sorted(q.odd for q in group)

        if len(odds) < 3:
            filtered.extend(group)
            continue

        median = odds[len(odds) // 2]
        max_allowed = median * 1.15

        filtered.extend(
            quote
            for quote in group
            if quote.odd <= max_allowed
        )

    return filtered

def get_all_value_opportunities(
    fixture_id: int,
    min_edge: float = 0.05,
) -> list[MarketOpportunity]:
    opportunities = []

    opportunities.extend(
        get_goal_opportunities(fixture_id)
    )

    opportunities.extend(
        get_match_winner_opportunities(fixture_id)
    )

    value_bets = [
        opportunity
        for opportunity in opportunities
        if opportunity.edge >= min_edge
        and opportunity.expected_value > 0
    ]

    return sorted(
        value_bets,
        key=lambda opportunity: opportunity.expected_value,
        reverse=True,
    )

def print_value_opportunities(fixture_id: int) -> None:
    opportunities = get_all_value_opportunities(fixture_id)

    for opportunity in opportunities:
        print(
            f"{opportunity.market} | "
            f"{opportunity.selection} | "
            f"quota {opportunity.odd:.2f} | "
            f"prob. modello {opportunity.model_probability:.1%} | "
            f"edge {opportunity.edge:.1%} | "
            f"EV {opportunity.expected_value:.1%}"
        )
def get_upcoming_fixture_ids(hours: int = 48) -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT fixture_id
                FROM fixtures
                WHERE kickoff_utc >= NOW()
                  AND kickoff_utc < NOW() + (%s * INTERVAL '1 hour')
                  AND status_short = 'NS'
                ORDER BY kickoff_utc
                """,
                (hours,),
            )
            return [row[0] for row in cur.fetchall()] 

def scan_upcoming_opportunities(hours: int = 48) -> None:
    fixture_ids = get_upcoming_fixture_ids(hours)

    for fixture_id in fixture_ids:
        fixture = get_fixture_context(fixture_id)
        home_name = get_team_name(fixture[2])
        away_name = get_team_name(fixture[3])

        print(f"\n{home_name} - {away_name}")
        print_value_opportunities(fixture_id)

def get_team_name(team_id: int) -> str:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name FROM teams WHERE team_id = %s",
                (team_id,),
            )
            row = cur.fetchone()
            return row[0] if row else str(team_id)                   
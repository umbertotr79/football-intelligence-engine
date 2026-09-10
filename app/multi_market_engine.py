from __future__ import annotations

import argparse
import math
import time
from datetime import date

from app.api_client import ApiFootballClient
from app.config import TIMEZONE

FINAL = {"FT", "AET", "PEN"}
EUROPEAN_CUPS = {2, 3, 848}
RANGES = [(0, 1), (0, 2), (1, 2), (1, 3), (1, 4), (2, 3), (2, 4), (2, 5), (3, 5)]
EXCLUDED = ("friendly", "women", "u19", "u20", "u21", "youth")

EUROPE_TOP2 = {
    "England": ("Premier League", "Championship"),
    "Italy": ("Serie A", "Serie B"),
    "Spain": ("La Liga", "Segunda División"),
    "Germany": ("Bundesliga", "2. Bundesliga"),
    "France": ("Ligue 1", "Ligue 2"),
    "Netherlands": ("Eredivisie", "Eerste Divisie"),
    "Portugal": ("Primeira Liga", "Segunda Liga"),
    "Belgium": ("Jupiler Pro League", "Challenger Pro League"),
    "Scotland": ("Premiership", "Championship"),
    "Turkey": ("Süper Lig", "1. Lig"),
    "Austria": ("Bundesliga", "2. Liga"),
    "Switzerland": ("Super League", "Challenge League"),
    "Denmark": ("Superliga", "1. Division"),
    "Norway": ("Eliteserien", "1. Division"),
    "Sweden": ("Allsvenskan", "Superettan"),
    "Greece": ("Super League 1", "Super League 2"),
}
SOUTH_AMERICA_TOP = {
    "Argentina": ("Liga Profesional Argentina",), "Brazil": ("Serie A",),
    "Chile": ("Primera División",), "Colombia": ("Primera A",),
    "Ecuador": ("Liga Pro",), "Paraguay": ("Division Profesional",),
    "Peru": ("Primera División",), "Uruguay": ("Primera División",),
    "Bolivia": ("Primera División",), "Venezuela": ("Primera División",),
}


def poisson(k: int, lam: float) -> float:
    return math.exp(-lam) * lam**k / math.factorial(k)


def weighted_average(values: list[float], decay: float = 0.94) -> float | None:
    if not values:
        return None
    weights = [decay**i for i in range(len(values))]
    return sum(v * w for v, w in zip(values, weights)) / sum(weights)


def official_finished(item: dict) -> bool:
    if item["fixture"]["status"]["short"] not in FINAL:
        return False
    name = item["league"]["name"].lower()
    return not any(word in name for word in EXCLUDED)


def allowed_fixture(item: dict, competition: str) -> bool:
    league = item.get("league") or {}
    league_id, name, country = league.get("id"), league.get("name", ""), league.get("country", "")
    if competition == "champions":
        return league_id == 2
    if league_id in EUROPEAN_CUPS:
        return True
    allowed = EUROPE_TOP2.get(country) or SOUTH_AMERICA_TOP.get(country)
    return bool(allowed and name in allowed)


def team_sample(items: list[dict], team_id: int, venue: str) -> dict | None:
    overall_for, overall_against = [], []
    venue_for, venue_against = [], []
    items = sorted(items, key=lambda x: x["fixture"]["timestamp"], reverse=True)
    for game in items:
        if not official_finished(game):
            continue
        is_home = game["teams"]["home"]["id"] == team_id
        gf = game["goals"]["home"] if is_home else game["goals"]["away"]
        ga = game["goals"]["away"] if is_home else game["goals"]["home"]
        if gf is None or ga is None:
            continue
        overall_for.append(float(gf)); overall_against.append(float(ga))
        if (venue == "home" and is_home) or (venue == "away" and not is_home):
            venue_for.append(float(gf)); venue_against.append(float(ga))
    if len(overall_for) < 8:
        return None
    of, oa = weighted_average(overall_for[:30]), weighted_average(overall_against[:30])
    vf, va = weighted_average(venue_for[:15]), weighted_average(venue_against[:15])
    # Venue data is useful but noisy; shrink it toward the overall sample.
    venue_weight = min(len(venue_for), 10) / 20
    return {
        "attack": (1 - venue_weight) * of + venue_weight * (vf if vf is not None else of),
        "defence": (1 - venue_weight) * oa + venue_weight * (va if va is not None else oa),
        "matches": len(overall_for), "venue_matches": len(venue_for),
    }


def lambdas(home: dict, away: dict) -> tuple[float, float]:
    # Bayesian shrinkage prevents a few extreme scores from dominating.
    prior_home, prior_away, strength = 1.45, 1.15, 6
    h_raw = (home["attack"] + away["defence"]) / 2
    a_raw = (away["attack"] + home["defence"]) / 2
    h_n = min(home["matches"], away["matches"])
    lh = (h_raw * h_n + prior_home * strength) / (h_n + strength)
    la = (a_raw * h_n + prior_away * strength) / (h_n + strength)
    return max(.20, min(3.50, lh)), max(.15, min(3.20, la))


def score_matrix(lh: float, la: float, max_goals: int = 8) -> list[list[float]]:
    matrix = [[poisson(h, lh) * poisson(a, la) for a in range(max_goals + 1)]
              for h in range(max_goals + 1)]
    # Dixon-Coles correction for the low-score dependency.
    rho = -0.08
    matrix[0][0] *= 1 - lh * la * rho
    matrix[0][1] *= 1 + lh * rho
    matrix[1][0] *= 1 + la * rho
    matrix[1][1] *= 1 - rho
    mass = sum(map(sum, matrix))
    return [[p / mass for p in row] for row in matrix]


def range_probability(matrix, hr, ar) -> float:
    return sum(matrix[h][a] for h in range(hr[0], hr[1] + 1)
               for a in range(ar[0], ar[1] + 1))


def get(client, endpoint: str, params: dict) -> dict:
    result = client.get(endpoint, params)
    time.sleep(.45)
    return result


def analyse(date_iso: str, min_probability: float, top: int, competition: str) -> None:
    client = ApiFootballClient()
    payload = get(client, "fixtures", {"date": date_iso, "timezone": TIMEZONE})
    fixtures = [f for f in (payload.get("response") or [])
                if f["fixture"]["status"]["short"] == "NS" and allowed_fixture(f, competition)]
    if not fixtures:
        print(f"Nessuna partita ammessa trovata per {date_iso}.")
        return
    print(f"MULTIGOL CASA + OSPITE | {date_iso} | {len(fixtures)} partite")
    print("Una proposta per partita; quota minima = EV teorico +7%\n")
    ranked = []
    for fixture in fixtures:
        home, away = fixture["teams"]["home"], fixture["teams"]["away"]
        h_games = get(client, "fixtures", {"team": home["id"], "last": 40}).get("response") or []
        a_games = get(client, "fixtures", {"team": away["id"], "last": 40}).get("response") or []
        hs, aws = team_sample(h_games, home["id"], "home"), team_sample(a_games, away["id"], "away")
        if not hs or not aws:
            continue
        lh, la = lambdas(hs, aws)
        matrix = score_matrix(lh, la)
        candidates = []
        for hr in RANGES:
            for ar in RANGES:
                p = range_probability(matrix, hr, ar)
                if min_probability <= p <= .84:
                    width = (hr[1] - hr[0]) + (ar[1] - ar[0])
                    # Prefer about 70% probability; use narrower bands to break ties.
                    score = -abs(p - .70) - .006 * width
                    candidates.append((score, p, hr, ar))
        if candidates:
            _, p, hr, ar = max(candidates)
            confidence = min(hs["matches"], aws["matches"])
            ranked.append((p, confidence, home["name"], away["name"], hr, ar,
                           lh, la, fixture["league"]["name"]))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    for p, confidence, home, away, hr, ar, lh, la, league in ranked[:top]:
        print(f"{home} - {away} [{league}]")
        print(f"  CASA {hr[0]}-{hr[1]} + OSPITE {ar[0]}-{ar[1]}")
        print(f"  Probabilita' {p*100:.1f}% | equa {1/p:.2f} | quota minima {1.07/p:.2f}")
        print(f"  Gol attesi {lh:.2f}-{la:.2f} | storico minimo {confidence} gare\n")
    if not ranked:
        print("NESSUNA GIOCATA: nessuna combinazione supera i filtri.")
    print("ATTENZIONE: senza la quota Multigol reale il programma stima probabilita', non value.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Motore esclusivo Multigol casa + ospite")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--min-prob", type=float, default=.62)
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--competition", choices=("all", "champions"), default="all")
    args = parser.parse_args()
    analyse(args.date, args.min_prob, args.top, args.competition)

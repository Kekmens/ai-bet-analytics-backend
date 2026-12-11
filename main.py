
import os
import math
import json
import random
import asyncio
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# =========================================================
# GULF BAHIS 11.0
# ADVANCED FOOTBALL PREDICTION ENGINE
# =========================================================

VERSION = "11.0.0"
SIMULATIONS = 100000
MAX_RECENT_MATCHES = 10
MAX_GOALS = 10

# Dixon-Coles düşük skor düzeltmesi.
# Bu katsayı başlangıç parametresidir; henüz veriden öğrenilmiş değildir.
DIXON_COLES_RHO = -0.06

# Ev sahibi avantajı
HOME_ADVANTAGE = 1.06

# Son maçların ağırlık azalması
RECENCY_DECAY = 0.88

# Sezon verisinin modele katkısı
SEASON_WEIGHT = 0.65
RECENT_WEIGHT = 0.35

# API ve önbellek
API_KEY = os.getenv("API_NINJAS_KEY")
BASE_URL = "https://api.api-ninjas.com/v1"
HTTP_TIMEOUT = 30
STANDINGS_CACHE_SECONDS = 900

DB_PATH = os.getenv(
    "GULF_DB_PATH",
    "/var/data/gulf_bahis.db"
    if os.path.isdir("/var/data")
    else "gulf_bahis.db"
)

db_folder = os.path.dirname(DB_PATH)
if db_folder:
    os.makedirs(db_folder, exist_ok=True)

app = FastAPI(
    title="GULF BAHIS",
    version=VERSION,
    description="Advanced football prediction and performance engine"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

LEAGUES = {
    "superlig": "Türkiye Süper Lig",
    "epl": "İngiltere Premier Lig",
    "laliga": "İspanya La Liga",
    "bundesliga": "Almanya Bundesliga",
    "seriea": "İtalya Serie A",
    "ligue1": "Fransa Ligue 1",
}

standings_cache = {}


# =========================================================
# DATABASE
# =========================================================

def db_connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with db_connect() as db:
        db.execute("PRAGMA journal_mode=WAL")

        db.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                fixture_id TEXT PRIMARY KEY,
                match_name TEXT NOT NULL,
                league TEXT,
                prediction_date TEXT,
                predicted_score TEXT,
                home_expected REAL,
                away_expected REAL,
                markets TEXT NOT NULL,
                actual_home INTEGER,
                actual_away INTEGER,
                evaluated INTEGER DEFAULT 0,
                evaluated_date TEXT
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_predictions_evaluated
            ON predictions(evaluated)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_predictions_league
            ON predictions(league)
        """)

        db.commit()


init_db()


def save_prediction(
    fixture_id,
    match_name,
    league,
    result,
    home_expected,
    away_expected
):
    with db_connect() as db:
        db.execute("""
            INSERT INTO predictions (
                fixture_id,
                match_name,
                league,
                prediction_date,
                predicted_score,
                home_expected,
                away_expected,
                markets,
                evaluated
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)

            ON CONFLICT(fixture_id) DO UPDATE SET
                match_name=excluded.match_name,
                league=excluded.league,
                prediction_date=excluded.prediction_date,
                predicted_score=excluded.predicted_score,
                home_expected=excluded.home_expected,
                away_expected=excluded.away_expected,
                markets=excluded.markets

            WHERE predictions.evaluated=0
        """, (
            str(fixture_id),
            match_name,
            league,
            datetime.now(timezone.utc).isoformat(),
            result["predicted_score"],
            home_expected,
            away_expected,
            json.dumps(result["markets"])
        ))
        db.commit()


# =========================================================
# API CLIENT
# =========================================================

async def ninjas_get(endpoint, params=None):
    if not API_KEY:
        raise HTTPException(
            status_code=500,
            detail="API_NINJAS_KEY tanımlı değil."
        )

    try:
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT
        ) as client:
            response = await client.get(
                f"{BASE_URL}/{endpoint}",
                headers={"X-Api-Key": API_KEY},
                params=params or {}
            )

        if response.status_code != 200:
            raise HTTPException(
                status_code=response.status_code,
                detail=(
                    "API Ninjas hatası: "
                    + response.text[:250]
                )
            )

        data = response.json()

        if not isinstance(data, list):
            raise HTTPException(
                status_code=502,
                detail="Beklenmeyen API yanıtı."
            )

        return data

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="API zaman aşımı."
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API bağlantı hatası."
        )


async def get_standings(league):
    now = datetime.now(timezone.utc)

    cached = standings_cache.get(league)

    if cached:
        cached_time, cached_data = cached

        if (now - cached_time).total_seconds() < STANDINGS_CACHE_SECONDS:
            return cached_data

    data = await ninjas_get(
        "soccerstandings",
        {"league": league}
    )

    standings_cache[league] = (now, data)

    return data


# =========================================================
# MATCH NORMALIZATION
# =========================================================

def normalize_match(match):
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}
    status = match.get("status", "scheduled")

    return {
        "fixture": {
            "id": match.get("game_id"),
            "date": match.get("start_time") or match.get("date"),
            "status": {
                "short": {
                    "scheduled": "NS",
                    "in_progress": "LIVE",
                    "final": "FT",
                    "postponed": "PST",
                    "canceled": "CANC"
                }.get(status, status),
                "long": status
            }
        },
        "league": {
            "id": match.get("league"),
            "name": LEAGUES.get(
                match.get("league"),
                match.get("league", "")
            )
        },
        "teams": {
            "home": {
                "id": home.get("team_id"),
                "name": home.get("name")
            },
            "away": {
                "id": away.get("team_id"),
                "name": away.get("name")
            }
        },
        "goals": {
            "home": match.get("home_score"),
            "away": match.get("away_score")
        }
    }


# =========================================================
# BASIC ROUTES
# =========================================================

@app.get("/")
async def home():
    return {
        "app": "GULF BAHIS",
        "version": VERSION,
        "status": "active",
        "simulation": SIMULATIONS,
        "simulation_method": "Dixon-Coles Monte Carlo",
        "model": "League Strength + Opponent Adjusted Form",
        "performance_tracking": True
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "api_ninjas_configured": bool(API_KEY),
        "database": "connected",
        "version": VERSION
    }


@app.get("/model-info")
async def model_info():
    return {
        "version": VERSION,
        "simulations": SIMULATIONS,
        "features": [
            "League baseline",
            "Season attack strength",
            "Season defense strength",
            "Opponent adjusted recent form",
            "Home and away splits",
            "Weighted recent matches",
            "Dixon-Coles low score correction",
            "Monte Carlo simulation",
            "Brier score evaluation",
            "Log loss evaluation",
            "League performance tracking"
        ],
        "not_available_from_current_provider": [
            "Match xG",
            "Shot statistics",
            "Confirmed injuries",
            "Live player ratings"
        ]
    }


@app.get("/leagues")
async def get_leagues():
    return {
        "response": [
            {"id": key, "name": value}
            for key, value in LEAGUES.items()
        ]
    }


# =========================================================
# FIXTURES
# =========================================================

@app.get("/fixtures/{match_date}")
async def get_fixtures(
    match_date: str,
    league: str = Query(default="superlig")
):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig."
        )

    try:
        datetime.strptime(match_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Tarih YYYY-MM-DD olmalı."
        )

    data = await ninjas_get(
        "soccermatches",
        {
            "league": league,
            "date": match_date
        }
    )

    return {
        "response": [normalize_match(x) for x in data],
        "results": len(data)
    }


@app.get("/fixture/{fixture_id}")
async def get_fixture(fixture_id: str):
    data = await ninjas_get(
        "soccermatches",
        {"game_id": fixture_id}
    )

    if not data:
        raise HTTPException(
            status_code=404,
            detail="Maç bulunamadı."
        )

    return {
        "response": [normalize_match(data[0])]
    }


@app.get("/team/{team_id}/matches")
async def team_matches(team_id: str):
    data = await ninjas_get(
        "soccermatches",
        {"team": team_id}
    )

    return {
        "response": [normalize_match(x) for x in data]
    }


@app.get("/standings/{league}")
async def standings(league: str):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig."
        )

    data = await get_standings(league)

    return {"response": data}


@app.get("/clubs/{league}")
async def clubs(league: str):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig."
        )

    data = await ninjas_get(
        "soccerclubs",
        {"league": league}
    )

    return {"response": data}


# =========================================================
# GENERAL STATISTICS
# =========================================================

def weighted_average(values):
    if not values:
        return 0.0

    weights = [
        RECENCY_DECAY ** index
        for index in range(len(values))
    ]

    return sum(
        value * weight
        for value, weight in zip(values, weights)
    ) / sum(weights)


def calculate_form_points(scored, conceded):
    points = []

    for gf, ga in zip(scored, conceded):
        if gf > ga:
            points.append(3)
        elif gf == ga:
            points.append(1)
        else:
            points.append(0)

    return weighted_average(points) if points else 1.0


def valid_completed_matches(matches, league=None):
    completed = []

    for match in matches:
        if match.get("status") != "final":
            continue

        if league and match.get("league") != league:
            continue

        try:
            hs = int(match["home_score"])
            aws = int(match["away_score"])
        except (ValueError, TypeError, KeyError):
            continue

        if hs < 0 or aws < 0:
            continue

        completed.append(match)

    completed.sort(
        key=lambda x: str(
            x.get("start_time") or x.get("date") or ""
        ),
        reverse=True
    )

    return completed


# =========================================================
# LEAGUE STRENGTH
# =========================================================

def build_league_profile(standings_data):
    valid_rows = []

    for row in standings_data:
        team = row.get("team") or {}

        try:
            played = int(row.get("games_played", 0))
            goals_for = float(row.get("goals_for", 0))
            goals_against = float(row.get("goals_against", 0))
        except (ValueError, TypeError):
            continue

        if played <= 0 or not team.get("team_id"):
            continue

        valid_rows.append({
            "team_id": str(team["team_id"]),
            "name": team.get("name", ""),
            "played": played,
            "goals_for": goals_for,
            "goals_against": goals_against,
            "points": float(row.get("points", 0) or 0),
            "rank": row.get("league_rank")
        })

    if len(valid_rows) < 4:
        return None

    total_played = sum(x["played"] for x in valid_rows)
    total_goals = sum(x["goals_for"] for x in valid_rows)

    if total_played <= 0:
        return None

    # Her takımın maç başına gol ortalaması.
    # Ev/deplasman ayrımı puan tablosundan çıkarılamadığı için
    # ev sahibi avantajı ayrıca uygulanır.
    league_team_goal_rate = total_goals / total_played

    if league_team_goal_rate <= 0:
        return None

    teams = {}

    for row in valid_rows:
        attack_raw = (
            row["goals_for"] / row["played"]
        ) / league_team_goal_rate

        defense_raw = (
            row["goals_against"] / row["played"]
        ) / league_team_goal_rate

        # Küçük örneklemlerde takım gücünü lig ortalamasına yaklaştır.
        n = row["played"]
        prior = 8.0

        attack = (
            attack_raw * n + prior
        ) / (n + prior)

        defense = (
            defense_raw * n + prior
        ) / (n + prior)

        teams[row["team_id"]] = {
            "name": row["name"],
            "played": n,
            "attack": max(0.55, min(attack, 1.65)),
            "defense": max(0.55, min(defense, 1.65)),
            "points": row["points"],
            "rank": row["rank"]
        }

    return {
        "team_goal_rate": league_team_goal_rate,
        "teams": teams,
        "team_count": len(teams)
    }


# =========================================================
# OPPONENT ADJUSTED FORM
# =========================================================

def get_recent_team_stats(
    matches,
    team_id,
    league,
    league_profile
):
    completed = valid_completed_matches(
        matches,
        league=league
    )

    all_scored = []
    all_conceded = []

    home_scored = []
    home_conceded = []

    away_scored = []
    away_conceded = []

    adjusted_scored = []
    adjusted_conceded = []

    for match in completed:
        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        home_id = str(home.get("team_id", ""))
        away_id = str(away.get("team_id", ""))

        try:
            hs = int(match["home_score"])
            aws = int(match["away_score"])
        except (ValueError, TypeError, KeyError):
            continue

        is_home = home_id == str(team_id)
        is_away = away_id == str(team_id)

        if not is_home and not is_away:
            continue

        if is_home:
            scored, conceded = hs, aws
            opponent_id = away_id
            home_scored.append(scored)
            home_conceded.append(conceded)
        else:
            scored, conceded = aws, hs
            opponent_id = home_id
            away_scored.append(scored)
            away_conceded.append(conceded)

        opponent = (
            league_profile["teams"].get(opponent_id)
            if league_profile else None
        )

        opponent_attack = (
            opponent["attack"] if opponent else 1.0
        )

        opponent_defense = (
            opponent["defense"] if opponent else 1.0
        )

        # Rakip savunması güçlü ise atılan gol daha değerli.
        adjusted_for = scored / max(0.60, opponent_defense)

        # Güçlü hücuma karşı yenilen gol daha az olumsuz sayılır.
        adjusted_against = conceded / max(0.60, opponent_attack)

        all_scored.append(scored)
        all_conceded.append(conceded)

        adjusted_scored.append(adjusted_for)
        adjusted_conceded.append(adjusted_against)

    all_scored = all_scored[:MAX_RECENT_MATCHES]
    all_conceded = all_conceded[:MAX_RECENT_MATCHES]

    adjusted_scored = adjusted_scored[:MAX_RECENT_MATCHES]
    adjusted_conceded = adjusted_conceded[:MAX_RECENT_MATCHES]

    home_scored = home_scored[:MAX_RECENT_MATCHES]
    home_conceded = home_conceded[:MAX_RECENT_MATCHES]

    away_scored = away_scored[:MAX_RECENT_MATCHES]
    away_conceded = away_conceded[:MAX_RECENT_MATCHES]

    if len(all_scored) < 3:
        raise HTTPException(
            status_code=422,
            detail=(
                "Tahmin için yeterli tamamlanmış "
                "aynı lig maçı verisi yok."
            )
        )

    return {
        "all_scored": all_scored,
        "all_conceded": all_conceded,
        "adjusted_scored": adjusted_scored,
        "adjusted_conceded": adjusted_conceded,

        "home_scored": home_scored,
        "home_conceded": home_conceded,

        "away_scored": away_scored,
        "away_conceded": away_conceded,

        "games": len(all_scored),
        "home_games": len(home_scored),
        "away_games": len(away_scored),

        "form_points": calculate_form_points(
            all_scored,
            all_conceded
        )
    }


# =========================================================
# TEAM MODEL
# =========================================================

def shrink_rate(values, prior, prior_weight=5):
    if not values:
        return prior

    observed = weighted_average(values)
    count = len(values)

    return (
        observed * count + prior * prior_weight
    ) / (count + prior_weight)


def get_team_season_strength(
    team_id,
    league_profile
):
    if not league_profile:
        return {
            "attack": 1.0,
            "defense": 1.0,
            "played": 0
        }

    return league_profile["teams"].get(
        str(team_id),
        {
            "attack": 1.0,
            "defense": 1.0,
            "played": 0
        }
    )


def calculate_expected_goals(
    home_id,
    away_id,
    home_stats,
    away_stats,
    league_profile
):
    if league_profile:
        base = league_profile["team_goal_rate"]
        data_quality = "league_and_recent"
    else:
        # Puan tablosu yoksa iki takımın geçmişinden temkinli
        # bir başlangıç ortalaması oluştur.
        home_rate = weighted_average(home_stats["all_scored"])
        away_rate = weighted_average(away_stats["all_scored"])

        base = (home_rate + away_rate) / 2
        base = max(0.65, min(base, 2.20))
        data_quality = "recent_matches_fallback"

    home_season = get_team_season_strength(
        home_id,
        league_profile
    )

    away_season = get_team_season_strength(
        away_id,
        league_profile
    )

    home_recent_attack = (
        shrink_rate(
            home_stats["adjusted_scored"],
            base
        ) / base
    )

    home_recent_defense = (
        shrink_rate(
            home_stats["adjusted_conceded"],
            base
        ) / base
    )

    away_recent_attack = (
        shrink_rate(
            away_stats["adjusted_scored"],
            base
        ) / base
    )

    away_recent_defense = (
        shrink_rate(
            away_stats["adjusted_conceded"],
            base
        ) / base
    )

    # Sezon gücü ve son form birleştirilir.
    home_attack = (
        SEASON_WEIGHT * home_season["attack"]
        + RECENT_WEIGHT * home_recent_attack
    )

    home_defense = (
        SEASON_WEIGHT * home_season["defense"]
        + RECENT_WEIGHT * home_recent_defense
    )

    away_attack = (
        SEASON_WEIGHT * away_season["attack"]
        + RECENT_WEIGHT * away_recent_attack
    )

    away_defense = (
        SEASON_WEIGHT * away_season["defense"]
        + RECENT_WEIGHT * away_recent_defense
    )

    # İç saha ve deplasman performansı.
    if len(home_stats["home_scored"]) >= 3:
        home_venue_attack = (
            weighted_average(home_stats["home_scored"]) / base
        )
        home_attack = (
            0.75 * home_attack
            + 0.25 * home_venue_attack
        )

    if len(home_stats["home_conceded"]) >= 3:
        home_venue_defense = (
            weighted_average(home_stats["home_conceded"]) / base
        )
        home_defense = (
            0.75 * home_defense
            + 0.25 * home_venue_defense
        )

    if len(away_stats["away_scored"]) >= 3:
        away_venue_attack = (
            weighted_average(away_stats["away_scored"]) / base
        )
        away_attack = (
            0.75 * away_attack
            + 0.25 * away_venue_attack
        )

    if len(away_stats["away_conceded"]) >= 3:
        away_venue_defense = (
            weighted_average(away_stats["away_conceded"]) / base
        )
        away_defense = (
            0.75 * away_defense
            + 0.25 * away_venue_defense
        )

    # Uç değerleri sınırla.
    home_attack = max(0.55, min(home_attack, 1.70))
    home_defense = max(0.55, min(home_defense, 1.70))
    away_attack = max(0.55, min(away_attack, 1.70))
    away_defense = max(0.55, min(away_defense, 1.70))

    home_expected = (
        base
        * home_attack
        * away_defense
        * HOME_ADVANTAGE
    )

    away_expected = (
        base
        * away_attack
        * home_defense
        / HOME_ADVANTAGE
    )

    # Form farkı yalnızca küçük bir düzeltme uygular.
    form_difference = (
        home_stats["form_points"]
        - away_stats["form_points"]
    )

    form_adjustment = max(
        -0.07,
        min(form_difference * 0.015, 0.07)
    )

    home_expected *= 1 + form_adjustment
    away_expected *= 1 - form_adjustment

    home_expected = max(0.15, min(home_expected, 4.20))
    away_expected = max(0.10, min(away_expected, 3.80))

    strengths = {
        "home_attack_strength": round(home_attack, 3),
        "home_defense_strength": round(home_defense, 3),
        "away_attack_strength": round(away_attack, 3),
        "away_defense_strength": round(away_defense, 3),
        "league_team_goal_rate": round(base, 3),
        "data_quality": data_quality
    }

    return home_expected, away_expected, strengths


# =========================================================
# POISSON DISTRIBUTION
# =========================================================

def poisson_distribution(expected, max_goals=MAX_GOALS):
    expected = max(0.01, expected)

    probabilities = []

    for goals in range(max_goals + 1):
        probability = (
            math.exp(-expected)
            * expected ** goals
            / math.factorial(goals)
        )
        probabilities.append(probability)

    total = sum(probabilities)

    return [
        probability / total
        for probability in probabilities
    ]


# =========================================================
# DIXON COLES
# =========================================================

def dixon_coles_tau(home_goals, away_goals, lam, mu):
    rho = DIXON_COLES_RHO

    if home_goals == 0 and away_goals == 0:
        return max(0.01, 1 - lam * mu * rho)

    if home_goals == 0 and away_goals == 1:
        return max(0.01, 1 + lam * rho)

    if home_goals == 1 and away_goals == 0:
        return max(0.01, 1 + mu * rho)

    if home_goals == 1 and away_goals == 1:
        return max(0.01, 1 - rho)

    return 1.0


def joint_score_distribution(home_expected, away_expected):
    home_p = poisson_distribution(home_expected)
    away_p = poisson_distribution(away_expected)

    outcomes = []
    weights = []

    for h, hp in enumerate(home_p):
        for a, ap in enumerate(away_p):
            probability = hp * ap

            probability *= dixon_coles_tau(
                h,
                a,
                home_expected,
                away_expected
            )

            outcomes.append((h, a))
            weights.append(probability)

    total = sum(weights)

    weights = [
        weight / total
        for weight in weights
    ]

    return outcomes, weights


# =========================================================
# MONTE CARLO ENGINE
# =========================================================

def simulate_match(home_expected, away_expected):
    outcomes, weights = joint_score_distribution(
        home_expected,
        away_expected
    )

    sampled = random.choices(
        outcomes,
        weights=weights,
        k=SIMULATIONS
    )

    scores = Counter()

    home_wins = 0
    draws = 0
    away_wins = 0

    over_15 = 0
    over_25 = 0
    over_35 = 0
    over_45 = 0

    btts_yes = 0

    for h, a in sampled:
        scores[(h, a)] += 1
        total = h + a

        if h > a:
            home_wins += 1
        elif h == a:
            draws += 1
        else:
            away_wins += 1

        if total >= 2:
            over_15 += 1
        if total >= 3:
            over_25 += 1
        if total >= 4:
            over_35 += 1
        if total >= 5:
            over_45 += 1

        if h > 0 and a > 0:
            btts_yes += 1

    # İlk yarı gol modeli
    first_home_expected = max(
        0.05,
        home_expected * 0.44
    )

    first_away_expected = max(
        0.05,
        away_expected * 0.44
    )

    first_home_p = poisson_distribution(
        first_home_expected
    )

    first_away_p = poisson_distribution(
        first_away_expected
    )

    first_outcomes = []
    first_weights = []

    for h, hp in enumerate(first_home_p):
        for a, ap in enumerate(first_away_p):
            first_outcomes.append((h, a))
            first_weights.append(hp * ap)

    first_sampled = random.choices(
        first_outcomes,
        weights=first_weights,
        k=SIMULATIONS
    )

    first_over_05 = 0
    first_over_15 = 0
    first_home_wins = 0
    first_draws = 0
    first_away_wins = 0

    for h, a in first_sampled:
        total = h + a

        if total >= 1:
            first_over_05 += 1

        if total >= 2:
            first_over_15 += 1

        if h > a:
            first_home_wins += 1
        elif h == a:
            first_draws += 1
        else:
            first_away_wins += 1

    def pct(value):
        return round(
            value / SIMULATIONS * 100,
            2
        )

    top_scores = []

    for (hs, aws), count in scores.most_common(5):
        top_scores.append({
            "score": f"{hs} - {aws}",
            "count": count,
            "percentage": pct(count)
        })

    markets = {
        "home_win": pct(home_wins),
        "draw": pct(draws),
        "away_win": pct(away_wins),

        "over_1_5": pct(over_15),
        "under_1_5": pct(SIMULATIONS - over_15),

        "over_2_5": pct(over_25),
        "under_2_5": pct(SIMULATIONS - over_25),

        "over_3_5": pct(over_35),
        "under_3_5": pct(SIMULATIONS - over_35),

        "over_4_5": pct(over_45),
        "under_4_5": pct(SIMULATIONS - over_45),

        "btts_yes": pct(btts_yes),
        "btts_no": pct(SIMULATIONS - btts_yes),

        "first_half_over_0_5": pct(first_over_05),
        "first_half_under_0_5": pct(
            SIMULATIONS - first_over_05
        ),

        "first_half_over_1_5": pct(first_over_15),
        "first_half_under_1_5": pct(
            SIMULATIONS - first_over_15
        ),

        "first_half_home_win": pct(first_home_wins),
        "first_half_draw": pct(first_draws),
        "first_half_away_win": pct(first_away_wins)
    }

    return {
        "markets": markets,
        "predicted_score": top_scores[0]["score"],
        "simulations": SIMULATIONS,
        "simulation_method": "Dixon-Coles Monte Carlo",
        "top_scores": top_scores
    }


# =========================================================
# PREDICTION ENDPOINT
# =========================================================

@app.get("/prediction/{fixture_id}")
async def match_prediction(fixture_id: str):
    fixture_data = await ninjas_get(
        "soccermatches",
        {"game_id": fixture_id}
    )

    if not fixture_data:
        raise HTTPException(
            status_code=404,
            detail="Maç bulunamadı."
        )

    match = fixture_data[0]

    home = match.get("home_team") or {}
    away = match.get("away_team") or {}

    home_id = home.get("team_id")
    away_id = away.get("team_id")

    home_name = home.get("name") or "Ev sahibi"
    away_name = away.get("name") or "Deplasman"

    league = match.get("league")

    if not home_id or not away_id:
        raise HTTPException(
            status_code=422,
            detail="Takım bilgileri eksik."
        )

    if match.get("status") != "scheduled":
        raise HTTPException(
            status_code=400,
            detail="Yalnızca başlamamış maçlara tahmin üretilebilir."
        )

    if league not in LEAGUES:
        raise HTTPException(
            status_code=422,
            detail="Bu maç desteklenen liglerden birinde değil."
        )

    # Takım maçları ve lig tablosu paralel alınır.
    home_data, away_data, standings_data = await asyncio.gather(
        ninjas_get(
            "soccermatches",
            {
                "team": home_id,
                "status": "final"
            }
        ),
        ninjas_get(
            "soccermatches",
            {
                "team": away_id,
                "status": "final"
            }
        ),
        get_standings(league),
        return_exceptions=True
    )

    if isinstance(home_data, Exception):
        raise HTTPException(
            status_code=502,
            detail="Ev sahibi maç verisi alınamadı."
        )

    if isinstance(away_data, Exception):
        raise HTTPException(
            status_code=502,
            detail="Deplasman maç verisi alınamadı."
        )

    if isinstance(standings_data, Exception):
        standings_data = []

    league_profile = build_league_profile(
        standings_data
    )

    home_stats = get_recent_team_stats(
        home_data,
        home_id,
        league,
        league_profile
    )

    away_stats = get_recent_team_stats(
        away_data,
        away_id,
        league,
        league_profile
    )

    (
        home_expected,
        away_expected,
        strengths
    ) = calculate_expected_goals(
        home_id,
        away_id,
        home_stats,
        away_stats,
        league_profile
    )

    result = simulate_match(
        home_expected,
        away_expected
    )

    match_name = f"{home_name} - {away_name}"

    save_prediction(
        fixture_id=fixture_id,
        match_name=match_name,
        league=league,
        result=result,
        home_expected=home_expected,
        away_expected=away_expected
    )

    return {
        "match": match_name,
        "markets": result["markets"],
        "predicted_score": result["predicted_score"],
        "simulations": result["simulations"],
        "simulation_method": result["simulation_method"],
        "top_scores": result["top_scores"],

        "model": {
            "version": VERSION,

            "home_expected_goals": round(
                home_expected, 2
            ),
            "away_expected_goals": round(
                away_expected, 2
            ),

            "home_matches_used": home_stats["games"],
            "away_matches_used": away_stats["games"],

            "home_venue_matches": home_stats["home_games"],
            "away_venue_matches": away_stats["away_games"],

            "home_form_points": round(
                home_stats["form_points"], 2
            ),
            "away_form_points": round(
                away_stats["form_points"], 2
            ),

            "league": league,
            "league_team_count": (
                league_profile["team_count"]
                if league_profile else 0
            ),

            "strengths": strengths,

            "dixon_coles_rho": DIXON_COLES_RHO,
            "data_quality": strengths["data_quality"]
        }
    }


# =========================================================
# PERFORMANCE CALCULATION
# =========================================================

def safe_probability(value):
    return max(
        0.0001,
        min(float(value) / 100, 0.9999)
    )


def evaluate_prediction(row, actual_home, actual_away):
    markets = json.loads(row["markets"])

    actual_result = (
        "home_win" if actual_home > actual_away
        else "away_win" if actual_home < actual_away
        else "draw"
    )

    predicted_result = max(
        ["home_win", "draw", "away_win"],
        key=lambda key: markets.get(key, 0)
    )

    actual_over_25 = actual_home + actual_away >= 3
    actual_btts = actual_home > 0 and actual_away > 0

    one_hot = {
        "home_win": int(actual_result == "home_win"),
        "draw": int(actual_result == "draw"),
        "away_win": int(actual_result == "away_win")
    }

    brier_1x2 = sum(
        (
            safe_probability(markets.get(key, 0)) - one_hot[key]
        ) ** 2
        for key in one_hot
    )

    probabilities = [
        safe_probability(markets.get("home_win", 0)),
        safe_probability(markets.get("draw", 0)),
        safe_probability(markets.get("away_win", 0))
    ]

    log_loss = -math.log(
        probabilities[
            ["home_win", "draw", "away_win"].index(actual_result)
        ]
    )

    over_probability = safe_probability(
        markets.get("over_2_5", 0)
    )

    btts_probability = safe_probability(
        markets.get("btts_yes", 0)
    )

    def binary_brier(probability, outcome):
        return (probability - int(outcome)) ** 2

    return {
        "actual_result": actual_result,
        "predicted_result": predicted_result,
        "result_correct": predicted_result == actual_result,

        "actual_score": f"{actual_home} - {actual_away}",
        "score_correct": (
            row["predicted_score"]
            == f"{actual_home} - {actual_away}"
        ),

        "over_2_5_correct": (
            markets.get("over_2_5", 0) >= 50
        ) == actual_over_25,

        "btts_correct": (
            markets.get("btts_yes", 0) >= 50
        ) == actual_btts,

        "brier_1x2": brier_1x2,
        "log_loss_1x2": log_loss,

        "brier_over_2_5": binary_brier(
            over_probability,
            actual_over_25
        ),

        "brier_btts": binary_brier(
            btts_probability,
            actual_btts
        )
    }


# =========================================================
# CALIBRATION REPORT
# =========================================================

def calibration_bins(rows, market_key, actual_function):
    bins = []

    for lower in range(0, 100, 10):
        upper = lower + 10

        selected = []

        for row in rows:
            markets = json.loads(row["markets"])
            probability = float(
                markets.get(market_key, 0)
            )

            if lower <= probability < upper:
                selected.append((
                    probability,
                    actual_function(row)
                ))

        if not selected:
            continue

        average_prediction = sum(
            x[0] for x in selected
        ) / len(selected)

        actual_rate = sum(
            x[1] for x in selected
        ) / len(selected) * 100

        bins.append({
            "range": f"{lower}-{upper}",
            "count": len(selected),
            "average_prediction": round(
                average_prediction, 2
            ),
            "actual_frequency": round(
                actual_rate, 2
            )
        })

    return bins


# =========================================================
# PERFORMANCE REFRESH
# =========================================================

@app.post("/performance/refresh")
async def refresh_performance():
    with db_connect() as db:
        rows = db.execute("""
            SELECT fixture_id
            FROM predictions
            WHERE evaluated=0
            ORDER BY prediction_date ASC
            LIMIT 50
        """).fetchall()

    updated = 0
    checked = 0
    errors = []

    for row in rows:
        fixture_id = row["fixture_id"]
        checked += 1

        try:
            data = await ninjas_get(
                "soccermatches",
                {"game_id": fixture_id}
            )

            if not data:
                continue

            match = data[0]

            if match.get("status") != "final":
                continue

            try:
                actual_home = int(match["home_score"])
                actual_away = int(match["away_score"])
            except (ValueError, TypeError, KeyError):
                continue

            with db_connect() as db:
                db.execute("""
                    UPDATE predictions
                    SET actual_home=?,
                        actual_away=?,
                        evaluated=1,
                        evaluated_date=?
                    WHERE fixture_id=?
                      AND evaluated=0
                """, (
                    actual_home,
                    actual_away,
                    datetime.now(timezone.utc).isoformat(),
                    fixture_id
                ))
                db.commit()

            updated += 1

        except HTTPException as error:
            errors.append({
                "fixture_id": fixture_id,
                "error": error.detail
            })

        except Exception as error:
            errors.append({
                "fixture_id": fixture_id,
                "error": str(error)[:150]
            })

    return {
        "checked": checked,
        "newly_evaluated": updated,
        "message": "Tamamlanan maçlar kontrol edildi.",
        "errors": errors[:5]
    }


# =========================================================
# PERFORMANCE REPORT
# =========================================================

@app.get("/performance")
async def performance_report():
    with db_connect() as db:
        total = db.execute("""
            SELECT COUNT(*) AS count
            FROM predictions
        """).fetchone()["count"]

        rows = db.execute("""
            SELECT *
            FROM predictions
            WHERE evaluated=1
            ORDER BY evaluated_date DESC
        """).fetchall()

    evaluated = len(rows)

    if evaluated == 0:
        return {
            "version": VERSION,
            "total_predictions": total,
            "evaluated_matches": 0,
            "pending_matches": total,
            "message": "Henüz değerlendirilmiş maç yok."
        }

    result_correct = 0
    score_correct = 0
    over_correct = 0
    btts_correct = 0

    brier_1x2_total = 0
    brier_over_total = 0
    brier_btts_total = 0
    log_loss_total = 0

    history = []

    for row in rows:
        evaluation = evaluate_prediction(
            row,
            row["actual_home"],
            row["actual_away"]
        )

        result_correct += int(evaluation["result_correct"])
        score_correct += int(evaluation["score_correct"])
        over_correct += int(evaluation["over_2_5_correct"])
        btts_correct += int(evaluation["btts_correct"])

        brier_1x2_total += evaluation["brier_1x2"]
        brier_over_total += evaluation["brier_over_2_5"]
        brier_btts_total += evaluation["brier_btts"]
        log_loss_total += evaluation["log_loss_1x2"]

        history.append({
            "fixture_id": row["fixture_id"],
            "match": row["match_name"],
            "league": row["league"],
            "predicted_score": row["predicted_score"],
            "actual_score": evaluation["actual_score"],
            "predicted_result": evaluation["predicted_result"],
            "actual_result": evaluation["actual_result"],
            "result_correct": evaluation["result_correct"],
            "score_correct": evaluation["score_correct"]
        })

    def accuracy(value):
        return round(value / evaluated * 100, 2)

    return {
        "version": VERSION,
        "total_predictions": total,
        "evaluated_matches": evaluated,
        "pending_matches": total - evaluated,

        "accuracy": {
            "match_result": accuracy(result_correct),
            "exact_score": accuracy(score_correct),
            "over_2_5": accuracy(over_correct),
            "btts": accuracy(btts_correct)
        },

        "brier_score": {
            "match_result_1x2": round(
                brier_1x2_total / evaluated, 4
            ),
            "over_2_5": round(
                brier_over_total / evaluated, 4
            ),
            "btts": round(
                brier_btts_total / evaluated, 4
            )
        },

        "log_loss": {
            "match_result_1x2": round(
                log_loss_total / evaluated, 4
            )
        },

        "calibration": {
            "over_2_5": calibration_bins(
                rows,
                "over_2_5",
                lambda r: int(
                    int(r["actual_home"]) + int(r["actual_away"]) >= 3
                )
            ),
            "btts_yes": calibration_bins(
                rows,
                "btts_yes",
                lambda r: int(
                    int(r["actual_home"]) > 0
                    and int(r["actual_away"]) > 0
                )
            )
        },

        "history": history[:50]
    }


# =========================================================
# LEAGUE PERFORMANCE
# =========================================================

@app.get("/performance/by-league")
async def performance_by_league():
    with db_connect() as db:
        rows = db.execute("""
            SELECT *
            FROM predictions
            WHERE evaluated=1
        """).fetchall()

    grouped = defaultdict(list)

    for row in rows:
        grouped[row["league"] or "unknown"].append(row)

    result = []

    for league, league_rows in grouped.items():
        total = len(league_rows)
        correct = 0
        exact = 0
        brier_total = 0
        log_loss_total = 0

        for row in league_rows:
            evaluation = evaluate_prediction(
                row,
                row["actual_home"],
                row["actual_away"]
            )

            correct += int(evaluation["result_correct"])
            exact += int(evaluation["score_correct"])
            brier_total += evaluation["brier_1x2"]
            log_loss_total += evaluation["log_loss_1x2"]

        result.append({
            "league": league,
            "league_name": LEAGUES.get(league, league),
            "evaluated_matches": total,
            "result_accuracy": round(
                correct / total * 100, 2
            ),
            "exact_score_accuracy": round(
                exact / total * 100, 2
            ),
            "brier_score": round(
                brier_total / total, 4
            ),
            "log_loss": round(
                log_loss_total / total, 4
            )
        })

    result.sort(
        key=lambda x: x["evaluated_matches"],
        reverse=True
    )

    return {
        "version": VERSION,
        "leagues": result
    }


# =========================================================
# PERFORMANCE HISTORY
# =========================================================

@app.get("/performance/history")
async def performance_history():
    with db_connect() as db:
        rows = db.execute("""
            SELECT *
            FROM predictions
            ORDER BY prediction_date DESC
            LIMIT 100
        """).fetchall()

    history = []

    for row in rows:
        history.append({
            "fixture_id": row["fixture_id"],
            "match": row["match_name"],
            "league": row["league"],
            "prediction_date": row["prediction_date"],
            "predicted_score": row["predicted_score"],
            "actual_score": (
                f'{row["actual_home"]} - {row["actual_away"]}'
                if row["evaluated"]
                else None
            ),
            "evaluated": bool(row["evaluated"])
        })

    return {
        "count": len(history),
        "history": history
    }


# =========================================================
# LIVE AND OPTIONAL ENDPOINTS
# =========================================================

@app.get("/live")
async def live_matches():
    return {
        "response": [],
        "message": "Canlı skor bu sürümde kapalı."
    }


@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: str):
    return {"response": []}


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: str):
    return {"response": []}


import os
import math
import json
import random
import asyncio
import sqlite3
from pathlib import Path
from collections import Counter, defaultdict
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# =========================================================
# GULF BAHIS 11.1
# ADVANCED FOOTBALL PREDICTION ENGINE
# =========================================================

VERSION = "11.1.0"
SIMULATIONS = 100000
MAX_RECENT_MATCHES = 10
MAX_GOALS = 10

DIXON_COLES_RHO = -0.06
HOME_ADVANTAGE = 1.06
RECENCY_DECAY = 0.88
SEASON_WEIGHT = 0.65
RECENT_WEIGHT = 0.35

STANDINGS_CACHE_SECONDS = 900
HTTP_TIMEOUT = 30
MAX_PARALLEL_SIMULATIONS = 2

API_KEY = os.getenv("API_NINJAS_KEY")
BASE_URL = "https://api.api-ninjas.com/v1"

DB_PATH = os.getenv(
    "GULF_DB_PATH",
    "/var/data/gulf_bahis.db"
    if os.path.isdir("/var/data")
    else "gulf_bahis.db"
)

Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

simulation_semaphore = asyncio.Semaphore(
    MAX_PARALLEL_SIMULATIONS
)

app = FastAPI(
    title="GULF BAHIS",
    version=VERSION,
    description="Advanced football prediction engine"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

LEAGUES = {
    "superlig": "Türkiye Süper Lig",
    "epl": "İngiltere Premier Lig",
    "laliga": "İspanya La Liga",
    "bundesliga": "Almanya Bundesliga",
    "seriea": "İtalya Serie A",
    "ligue1": "Fransa Ligue 1"
}

standings_cache = {}


# =========================================================
# DATABASE
# =========================================================

def db_connect():
    db = sqlite3.connect(
        DB_PATH,
        timeout=30
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    return db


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
            detail="API_NINJAS_KEY Render ortam değişkeninde tanımlı değil."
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
                status_code=502,
                detail=(
                    f"API Ninjas HTTP {response.status_code}: "
                    + response.text[:180]
                )
            )

        data = response.json()

        if not isinstance(data, list):
            raise HTTPException(
                status_code=502,
                detail="API Ninjas beklenmeyen veri biçimi döndürdü."
            )

        return data

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="API Ninjas zaman aşımına uğradı."
        )

    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas bağlantısı kurulamadı."
        )


async def get_standings(league):

    now = datetime.now(timezone.utc)
    cached = standings_cache.get(league)

    if cached:
        cached_time, cached_data = cached

        if (
            now - cached_time
        ).total_seconds() < STANDINGS_CACHE_SECONDS:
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
            "date": (
                match.get("start_time")
                or match.get("date")
            ),
            "status": {
                "short": {
                    "scheduled": "NS",
                    "in_progress": "LIVE",
                    "final": "FT",
                    "postponed": "PST",
                    "canceled": "CANC",
                    "suspended": "SUSP"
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


def parse_bool(value):

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value.strip().lower() in (
            "true", "1", "yes", "evet"
        )

    return bool(value)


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
        "performance_tracking": True
    }


@app.get("/health")
async def health():

    try:
        with db_connect() as db:
            db.execute("SELECT 1").fetchone()

        db_status = "connected"

    except Exception:
        db_status = "error"

    return {
        "status": (
            "ok" if db_status == "connected"
            else "degraded"
        ),
        "api_ninjas_configured": bool(API_KEY),
        "database": db_status,
        "version": VERSION
    }


@app.get("/model-info")
async def model_info():

    return {
        "version": VERSION,
        "simulations": SIMULATIONS,

        "features": [
            "League goal baseline",
            "Season attack strength",
            "Season defense strength",
            "Opponent adjusted recent form",
            "Last 10 completed matches",
            "Independent home and away splits",
            "Recency weighting",
            "Neutral venue handling",
            "Dixon-Coles low score correction",
            "Monte Carlo simulation",
            "Brier score evaluation",
            "Log loss evaluation",
            "League performance tracking"
        ],

        "limitations": [
            "Data availability depends on API Ninjas subscription",
            "No confirmed injuries or suspensions",
            "No match xG or shot statistics",
            "First half probabilities are model estimates",
            "Performance tracking does not automatically train model parameters"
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
        datetime.strptime(
            match_date,
            "%Y-%m-%d"
        )

    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Tarih YYYY-MM-DD biçiminde olmalı."
        )

    data = await ninjas_get(
        "soccermatches",
        {
            "league": league,
            "date": match_date
        }
    )

    return {
        "response": [
            normalize_match(x)
            for x in data
        ],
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
        "response": [
            normalize_match(data[0])
        ]
    }


@app.get("/team/{team_id}/matches")
async def team_matches(team_id: str):

    data = await ninjas_get(
        "soccermatches",
        {"team": team_id}
    )

    return {
        "response": [
            normalize_match(x)
            for x in data
        ]
    }


@app.get("/standings/{league}")
async def standings(league: str):

    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig."
        )

    return {
        "response": await get_standings(league)
    }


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

    return (
        weighted_average(points)
        if points else 1.0
    )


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
            x.get("start_time")
            or x.get("date")
            or ""
        ),
        reverse=True
    )

    return completed


# =========================================================
# LEAGUE STRENGTH
# =========================================================

def build_league_profile(standings_data):

    rows = []

    for row in standings_data:

        team = row.get("team") or {}

        try:
            played = int(
                row.get("games_played", 0)
            )

            gf = float(
                row.get("goals_for", 0)
            )

            ga = float(
                row.get("goals_against", 0)
            )

        except (ValueError, TypeError):
            continue

        if played <= 0 or team.get("team_id") is None:
            continue

        rows.append({
            "team_id": str(team["team_id"]),
            "name": team.get("name", ""),
            "played": played,
            "gf": gf,
            "ga": ga,
            "points": float(row.get("points", 0) or 0),
            "rank": row.get("league_rank")
        })

    if len(rows) < 4:
        return None

    total_played = sum(
        x["played"] for x in rows
    )

    total_goals = sum(
        x["gf"] for x in rows
    )

    if total_played <= 0:
        return None

    goal_rate = total_goals / total_played

    if goal_rate <= 0:
        return None

    teams = {}

    for row in rows:

        n = row["played"]

        attack_raw = (
            row["gf"] / n
        ) / goal_rate

        defense_raw = (
            row["ga"] / n
        ) / goal_rate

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
            "attack": max(
                0.55,
                min(attack, 1.65)
            ),
            "defense": max(
                0.55,
                min(defense, 1.65)
            ),
            "points": row["points"],
            "rank": row["rank"]
        }

    return {
        "team_goal_rate": goal_rate,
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
        league
    )

    all_scored = []
    all_conceded = []

    adjusted_scored = []
    adjusted_conceded = []

    home_scored = []
    home_conceded = []

    away_scored = []
    away_conceded = []

    for match in completed:

        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        home_id = str(
            home.get("team_id", "")
        )

        away_id = str(
            away.get("team_id", "")
        )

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
            opponent["attack"]
            if opponent else 1.0
        )

        opponent_defense = (
            opponent["defense"]
            if opponent else 1.0
        )

        # Rakip savunmasının gücüne göre gol düzeltmesi.
        adjusted_for = (
            scored / max(0.60, opponent_defense)
        )

        # Rakibin hücum gücüne göre yenilen gol düzeltmesi.
        adjusted_against = (
            conceded / max(0.60, opponent_attack)
        )

        all_scored.append(scored)
        all_conceded.append(conceded)

        adjusted_scored.append(adjusted_for)
        adjusted_conceded.append(adjusted_against)

    # Genel son 10 maç.
    all_scored = all_scored[:MAX_RECENT_MATCHES]
    all_conceded = all_conceded[:MAX_RECENT_MATCHES]

    adjusted_scored = adjusted_scored[:MAX_RECENT_MATCHES]
    adjusted_conceded = adjusted_conceded[:MAX_RECENT_MATCHES]

    # İç saha ve deplasman son 10 maçları birbirinden bağımsızdır.
    home_scored = home_scored[:MAX_RECENT_MATCHES]
    home_conceded = home_conceded[:MAX_RECENT_MATCHES]

    away_scored = away_scored[:MAX_RECENT_MATCHES]
    away_conceded = away_conceded[:MAX_RECENT_MATCHES]

    if len(all_scored) < 3:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{team_id} takımı için aynı ligde "
                "en az 3 tamamlanmış maç verisi bulunamadı."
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

def shrink_rate(
    values,
    prior,
    prior_weight=5
):

    if not values:
        return prior

    observed = weighted_average(values)
    count = len(values)

    return (
        observed * count
        + prior * prior_weight
    ) / (count + prior_weight)


def get_team_strength(team_id, profile):

    if not profile:
        return {
            "attack": 1.0,
            "defense": 1.0,
            "played": 0
        }

    return profile["teams"].get(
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
    profile,
    neutral_site=False
):

    if profile:

        base = profile["team_goal_rate"]
        quality = "league_and_recent"

    else:

        home_rate = weighted_average(
            home_stats["all_scored"]
        )

        away_rate = weighted_average(
            away_stats["all_scored"]
        )

        base = max(
            0.65,
            min((home_rate + away_rate) / 2, 2.20)
        )

        quality = "recent_matches_fallback"

    home_season = get_team_strength(
        home_id,
        profile
    )

    away_season = get_team_strength(
        away_id,
        profile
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

    # Ev sahibinin son 10 iç saha maçı.
    if home_stats["home_games"] >= 3:

        venue_attack = (
            shrink_rate(
                home_stats["home_scored"],
                base
            ) / base
        )

        venue_defense = (
            shrink_rate(
                home_stats["home_conceded"],
                base
            ) / base
        )

        home_attack = (
            0.80 * home_attack
            + 0.20 * venue_attack
        )

        home_defense = (
            0.80 * home_defense
            + 0.20 * venue_defense
        )

    # Deplasman takımının son 10 deplasman maçı.
    if away_stats["away_games"] >= 3:

        venue_attack = (
            shrink_rate(
                away_stats["away_scored"],
                base
            ) / base
        )

        venue_defense = (
            shrink_rate(
                away_stats["away_conceded"],
                base
            ) / base
        )

        away_attack = (
            0.80 * away_attack
            + 0.20 * venue_attack
        )

        away_defense = (
            0.80 * away_defense
            + 0.20 * venue_defense
        )

    home_attack = max(
        0.55, min(home_attack, 1.70)
    )

    home_defense = max(
        0.55, min(home_defense, 1.70)
    )

    away_attack = max(
        0.55, min(away_attack, 1.70)
    )

    away_defense = max(
        0.55, min(away_defense, 1.70)
    )

    # Tarafsız sahada ev sahibi avantajı kaldırılır.
    home_factor = (
        1.0 if neutral_site
        else HOME_ADVANTAGE
    )

    home_expected = (
        base
        * home_attack
        * away_defense
        * home_factor
    )

    away_expected = (
        base
        * away_attack
        * home_defense
        / home_factor
    )

    # Form farkı sınırlı bir etki yapar.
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

    home_expected = max(
        0.15,
        min(home_expected, 4.20)
    )

    away_expected = max(
        0.10,
        min(away_expected, 3.80)
    )

    strengths = {
        "home_attack_strength": round(home_attack, 3),
        "home_defense_strength": round(home_defense, 3),
        "away_attack_strength": round(away_attack, 3),
        "away_defense_strength": round(away_defense, 3),
        "league_team_goal_rate": round(base, 3),
        "data_quality": quality,
        "neutral_site": bool(neutral_site)
    }

    return (
        home_expected,
        away_expected,
        strengths
    )


# =========================================================
# POISSON DISTRIBUTION
# =========================================================

def poisson_distribution(
    expected,
    max_goals=MAX_GOALS
):

    expected = max(0.01, float(expected))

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
        p / total
        for p in probabilities
    ]


# =========================================================
# DIXON COLES
# =========================================================

def dixon_coles_tau(
    home_goals,
    away_goals,
    lam,
    mu
):

    rho = DIXON_COLES_RHO

    if home_goals == 0 and away_goals == 0:
        value = 1 - lam * mu * rho

    elif home_goals == 0 and away_goals == 1:
        value = 1 + lam * rho

    elif home_goals == 1 and away_goals == 0:
        value = 1 + mu * rho

    elif home_goals == 1 and away_goals == 1:
        value = 1 - rho

    else:
        value = 1.0

    return max(0.01, value)


def joint_score_distribution(
    home_expected,
    away_expected
):

    home_p = poisson_distribution(
        home_expected
    )

    away_p = poisson_distribution(
        away_expected
    )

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

    return (
        outcomes,
        [w / total for w in weights]
    )


# =========================================================
# MONTE CARLO ENGINE
# =========================================================

def simulate_match(
    home_expected,
    away_expected
):

    outcomes, weights = joint_score_distribution(
        home_expected,
        away_expected
    )

    sampled = random.choices(
        outcomes,
        weights=weights,
        k=SIMULATIONS
    )

    scores = Counter(sampled)

    home_wins = 0
    draws = 0
    away_wins = 0

    over_15 = 0
    over_25 = 0
    over_35 = 0
    over_45 = 0

    btts_yes = 0

    for h, a in sampled:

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

    # İlk yarı gol tahmini.
    # %44 oranı model varsayımıdır.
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
            detail="Desteklenmeyen lig."
        )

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
            detail="Ev sahibi takımın geçmiş maçları alınamadı."
        )

    if isinstance(away_data, Exception):
        raise HTTPException(
            status_code=502,
            detail="Deplasman takımının geçmiş maçları alınamadı."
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

    neutral_site = parse_bool(
        match.get("neutral_site", False)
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
        league_profile,
        neutral_site
    )

    # Aynı anda çalışan ağır simülasyonları sınırlandır.
    async with simulation_semaphore:

        result = await asyncio.to_thread(
            simulate_match,
            home_expected,
            away_expected
        )

    match_name = (
        f"{home_name} - {away_name}"
    )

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
                home_expected,
                2
            ),

            "away_expected_goals": round(
                away_expected,
                2
            ),

            "home_matches_used": home_stats["games"],
            "away_matches_used": away_stats["games"],

            "home_venue_matches": home_stats["home_games"],
            "away_venue_matches": away_stats["away_games"],

            "home_form_points": round(
                home_stats["form_points"],
                2
            ),

            "away_form_points": round(
                away_stats["form_points"],
                2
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
        min(float(value or 0) / 100, 0.9999)
    )


def evaluate_prediction(
    row,
    actual_home,
    actual_away
):

    markets = json.loads(row["markets"])

    actual_result = (
        "home_win"
        if actual_home > actual_away
        else "away_win"
        if actual_home < actual_away
        else "draw"
    )

    result_keys = (
        "home_win",
        "draw",
        "away_win"
    )

    predicted_result = max(
        result_keys,
        key=lambda key: markets.get(key, 0)
    )

    one_hot = {
        key: int(actual_result == key)
        for key in result_keys
    }

    probabilities = [
        safe_probability(markets.get(key, 0))
        for key in result_keys
    ]

    # 1X2 olasılıklarını normalize et.
    total = sum(probabilities)

    probabilities = [
        p / total
        for p in probabilities
    ]

    brier_1x2 = sum(
        (
            probabilities[index]
            - one_hot[key]
        ) ** 2

        for index, key in enumerate(result_keys)
    )

    log_loss = -math.log(
        probabilities[
            result_keys.index(actual_result)
        ]
    )

    actual_over_25 = (
        actual_home + actual_away >= 3
    )

    actual_btts = (
        actual_home > 0
        and actual_away > 0
    )

    over_probability = safe_probability(
        markets.get("over_2_5", 0)
    )

    btts_probability = safe_probability(
        markets.get("btts_yes", 0)
    )

    return {
        "actual_result": actual_result,

        "predicted_result": predicted_result,

        "result_correct": (
            predicted_result == actual_result
        ),

        "actual_score": (
            f"{actual_home} - {actual_away}"
        ),

        "score_correct": (
            row["predicted_score"]
            == f"{actual_home} - {actual_away}"
        ),

        "over_2_5_correct": (
            (markets.get("over_2_5", 0) >= 50)
            == actual_over_25
        ),

        "btts_correct": (
            (markets.get("btts_yes", 0) >= 50)
            == actual_btts
        ),

        "brier_1x2": brier_1x2,

        "log_loss_1x2": log_loss,

        "brier_over_2_5": (
            over_probability - int(actual_over_25)
        ) ** 2,

        "brier_btts": (
            btts_probability - int(actual_btts)
        ) ** 2
    }


# =========================================================
# CALIBRATION REPORT
# =========================================================

def calibration_bins(
    rows,
    market_key,
    actual_function
):

    bins = []

    for lower in range(0, 100, 10):

        upper = lower + 10
        selected = []

        for row in rows:

            markets = json.loads(
                row["markets"]
            )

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
                average_prediction,
                2
            ),

            "actual_frequency": round(
                actual_rate,
                2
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
                actual_home = int(
                    match["home_score"]
                )

                actual_away = int(
                    match["away_score"]
                )

            except (ValueError, TypeError, KeyError):
                continue

            with db_connect() as db:

                cursor = db.execute("""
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

                updated += cursor.rowcount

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

        result_correct += int(
            evaluation["result_correct"]
        )

        score_correct += int(
            evaluation["score_correct"]
        )

        over_correct += int(
            evaluation["over_2_5_correct"]
        )

        btts_correct += int(
            evaluation["btts_correct"]
        )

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

        return round(
            value / evaluated * 100,
            2
        )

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
                brier_1x2_total / evaluated,
                4
            ),

            "over_2_5": round(
                brier_over_total / evaluated,
                4
            ),

            "btts": round(
                brier_btts_total / evaluated,
                4
            )
        },

        "log_loss": {
            "match_result_1x2": round(
                log_loss_total / evaluated,
                4
            )
        },

        "calibration": {
            "over_2_5": calibration_bins(
                rows,
                "over_2_5",
                lambda r: int(
                    int(r["actual_home"])
                    + int(r["actual_away"]) >= 3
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

        grouped[
            row["league"] or "unknown"
        ].append(row)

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

            correct += int(
                evaluation["result_correct"]
            )

            exact += int(
                evaluation["score_correct"]
            )

            brier_total += evaluation["brier_1x2"]
            log_loss_total += evaluation["log_loss_1x2"]

        result.append({
            "league": league,

            "league_name": LEAGUES.get(
                league,
                league
            ),

            "evaluated_matches": total,

            "result_accuracy": round(
                correct / total * 100,
                2
            ),

            "exact_score_accuracy": round(
                exact / total * 100,
                2
            ),

            "brier_score": round(
                brier_total / total,
                4
            ),

            "log_loss": round(
                log_loss_total / total,
                4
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
# LIVE AND LEGACY ENDPOINTS
# =========================================================

@app.get("/live")
async def live_matches():

    return {
        "response": [],
        "message": "Canlı skor bu sürümde kapalı."
    }


@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: str):

    return {
        "response": []
    }


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: str):

    return {
        "response": []
    }

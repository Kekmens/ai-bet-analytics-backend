
import os
import math
import json
import random
import sqlite3
import asyncio
from pathlib import Path
from collections import Counter
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# ==========================================
# GULF BAHIS 9.0
# GELISMIS MONTE CARLO + PERFORMANS TAKIBI
# ==========================================

VERSION = "9.0.0"
SIMULATIONS = 100000
MAX_RECENT_MATCHES = 10

API_KEY = os.getenv("API_NINJAS_KEY")
BASE_URL = "https://api.api-ninjas.com/v1"

# Render'da kalici disk /var/data adresine baglanirsa
# GULF_DB_PATH=/var/data/gulf_bahis.db olarak ayarlanabilir.
DB_PATH = os.getenv(
    "GULF_DB_PATH",
    "/var/data/gulf_bahis.db"
    if os.path.isdir("/var/data")
    else "gulf_bahis.db"
)

app = FastAPI(title="GULF BAHIS", version=VERSION)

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


# ==========================================
# DATABASE
# ==========================================

def db_connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with db_connect() as db:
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


# ==========================================
# API NINJAS
# ==========================================

async def ninjas_get(endpoint, params=None):
    if not API_KEY:
        raise HTTPException(
            status_code=500,
            detail="API_NINJAS_KEY tanımlı değil."
        )

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{BASE_URL}/{endpoint}",
                headers={"X-Api-Key": API_KEY},
                params=params or {}
            )

        if response.status_code != 200:
            raise HTTPException(
                status_code=response.status_code,
                detail="API Ninjas hatası: " + response.text[:250]
            )

        data = response.json()

        if not isinstance(data, list):
            raise HTTPException(
                status_code=502,
                detail="Beklenmeyen API yanıtı."
            )

        return data

    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="API zaman aşımı.")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="API bağlantı hatası.")


# ==========================================
# MATCH FORMAT
# ==========================================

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
                    "final": "FT"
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


# ==========================================
# BASIC ROUTES
# ==========================================

@app.get("/")
async def home():
    return {
        "app": "GULF BAHIS",
        "version": VERSION,
        "status": "active",
        "simulation": SIMULATIONS,
        "simulation_method": "Monte Carlo",
        "model": "Weighted Venue-Aware Poisson",
        "performance_tracking": True
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "api_ninjas_configured": bool(API_KEY),
        "database": "connected"
    }


@app.get("/leagues")
async def get_leagues():
    return {
        "response": [
            {"id": key, "name": value}
            for key, value in LEAGUES.items()
        ]
    }


# ==========================================
# FIXTURES
# ==========================================

@app.get("/fixtures/{match_date}")
async def get_fixtures(
    match_date: str,
    league: str = Query(default="superlig")
):
    if league not in LEAGUES:
        raise HTTPException(status_code=400, detail="Geçersiz lig.")

    try:
        datetime.strptime(match_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Tarih YYYY-MM-DD olmalı."
        )

    data = await ninjas_get(
        "soccermatches",
        {"league": league, "date": match_date}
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
        raise HTTPException(status_code=404, detail="Maç bulunamadı.")

    return {"response": [normalize_match(data[0])]}


@app.get("/team/{team_id}/matches")
async def team_matches(team_id: str):
    data = await ninjas_get(
        "soccermatches",
        {"team": team_id}
    )

    return {"response": [normalize_match(x) for x in data]}


@app.get("/standings/{league}")
async def standings(league: str):
    if league not in LEAGUES:
        raise HTTPException(status_code=400, detail="Geçersiz lig.")

    data = await ninjas_get(
        "soccerstandings",
        {"league": league}
    )

    return {"response": data}


@app.get("/clubs/{league}")
async def clubs(league: str):
    if league not in LEAGUES:
        raise HTTPException(status_code=400, detail="Geçersiz lig.")

    data = await ninjas_get(
        "soccerclubs",
        {"league": league}
    )

    return {"response": data}


# ==========================================
# MATCH DATA HELPERS
# ==========================================

def valid_completed_matches(matches):
    completed = []

    for match in matches:
        if match.get("status") != "final":
            continue

        try:
            home_score = int(match["home_score"])
            away_score = int(match["away_score"])
        except (ValueError, TypeError, KeyError):
            continue

        if home_score < 0 or away_score < 0:
            continue

        completed.append(match)

    completed.sort(
        key=lambda x: str(
            x.get("start_time") or x.get("date") or ""
        ),
        reverse=True
    )

    return completed


def weighted_average(values):
    if not values:
        return 0.0

    weights = [
        0.88 ** index
        for index in range(len(values))
    ]

    total_weight = sum(weights)

    return sum(
        value * weight
        for value, weight in zip(values, weights)
    ) / total_weight


def calculate_form_points(scored, conceded):
    points = []

    for goals_for, goals_against in zip(scored, conceded):
        if goals_for > goals_against:
            points.append(3)
        elif goals_for == goals_against:
            points.append(1)
        else:
            points.append(0)

    return weighted_average(points) if points else 1.0


def get_team_stats(matches, team_id, venue=None):
    completed = valid_completed_matches(matches)

    all_scored = []
    all_conceded = []
    venue_scored = []
    venue_conceded = []

    for match in completed:
        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        try:
            hs = int(match["home_score"])
            aws = int(match["away_score"])
        except (ValueError, TypeError, KeyError):
            continue

        is_home = str(home.get("team_id")) == str(team_id)
        is_away = str(away.get("team_id")) == str(team_id)

        if not is_home and not is_away:
            continue

        if is_home:
            scored, conceded = hs, aws
            actual_venue = "home"
        else:
            scored, conceded = aws, hs
            actual_venue = "away"

        all_scored.append(scored)
        all_conceded.append(conceded)

        if venue is None or actual_venue == venue:
            venue_scored.append(scored)
            venue_conceded.append(conceded)

        if len(all_scored) >= MAX_RECENT_MATCHES:
            break

    if len(all_scored) < 3:
        raise HTTPException(
            status_code=422,
            detail="Tahmin için yeterli tamamlanmış maç verisi yok."
        )

    overall_attack = weighted_average(all_scored)
    overall_defense = weighted_average(all_conceded)

    # İç saha veya deplasman verisi azsa genel performansla harmanla.
    if len(venue_scored) >= 3:
        venue_attack = weighted_average(venue_scored)
        venue_defense = weighted_average(venue_conceded)

        attack = (
            venue_attack * 0.65
            + overall_attack * 0.35
        )
        defense = (
            venue_defense * 0.65
            + overall_defense * 0.35
        )
    else:
        attack = overall_attack
        defense = overall_defense

    return {
        "scored": attack,
        "conceded": defense,
        "games": len(all_scored),
        "venue_games": len(venue_scored),
        "form_points": calculate_form_points(
            all_scored,
            all_conceded
        )
    }


# ==========================================
# POISSON DISTRIBUTION
# ==========================================

def poisson_distribution(expected):
    expected = max(0.01, expected)

    probabilities = []

    for goals in range(13):
        probability = (
            math.exp(-expected)
            * expected ** goals
            / math.factorial(goals)
        )
        probabilities.append(probability)

    total = sum(probabilities)

    return [p / total for p in probabilities]


# ==========================================
# MONTE CARLO SIMULATION
# ==========================================

def simulate_match(home_expected, away_expected):
    home_distribution = poisson_distribution(home_expected)
    away_distribution = poisson_distribution(away_expected)

    first_home_distribution = poisson_distribution(
        max(0.05, home_expected * 0.45)
    )
    first_away_distribution = poisson_distribution(
        max(0.05, away_expected * 0.45)
    )

    home_goals = random.choices(
        range(13),
        weights=home_distribution,
        k=SIMULATIONS
    )

    away_goals = random.choices(
        range(13),
        weights=away_distribution,
        k=SIMULATIONS
    )

    first_home_goals = random.choices(
        range(13),
        weights=first_home_distribution,
        k=SIMULATIONS
    )

    first_away_goals = random.choices(
        range(13),
        weights=first_away_distribution,
        k=SIMULATIONS
    )

    home_wins = draws = away_wins = 0
    over_15 = over_25 = over_35 = over_45 = 0
    btts_yes = 0

    first_over_05 = first_over_15 = 0
    first_home_wins = first_draws = first_away_wins = 0

    scores = Counter()

    for i in range(SIMULATIONS):
        h = home_goals[i]
        a = away_goals[i]
        total = h + a

        scores[(h, a)] += 1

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

        fh = first_home_goals[i]
        fa = first_away_goals[i]

        if fh + fa >= 1:
            first_over_05 += 1
        if fh + fa >= 2:
            first_over_15 += 1

        if fh > fa:
            first_home_wins += 1
        elif fh == fa:
            first_draws += 1
        else:
            first_away_wins += 1

    def pct(value):
        return round(value / SIMULATIONS * 100, 2)

    top_scores = []

    for (hs, aws), count in scores.most_common(5):
        top_scores.append({
            "score": f"{hs} - {aws}",
            "count": count,
            "percentage": round(
                count / SIMULATIONS * 100,
                2
            )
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
        "first_half_under_0_5": pct(SIMULATIONS - first_over_05),

        "first_half_over_1_5": pct(first_over_15),
        "first_half_under_1_5": pct(SIMULATIONS - first_over_15),

        "first_half_home_win": pct(first_home_wins),
        "first_half_draw": pct(first_draws),
        "first_half_away_win": pct(first_away_wins)
    }

    return {
        "markets": markets,
        "predicted_score": top_scores[0]["score"],
        "simulations": SIMULATIONS,
        "simulation_method": "Monte Carlo",
        "top_scores": top_scores
    }


# ==========================================
# PREDICTION ENDPOINT
# ==========================================

@app.get("/prediction/{fixture_id}")
async def match_prediction(fixture_id: str):
    fixture_data = await ninjas_get(
        "soccermatches",
        {"game_id": fixture_id}
    )

    if not fixture_data:
        raise HTTPException(status_code=404, detail="Maç bulunamadı.")

    match = fixture_data[0]

    home = match.get("home_team") or {}
    away = match.get("away_team") or {}

    home_id = home.get("team_id")
    away_id = away.get("team_id")

    home_name = home.get("name") or "Ev sahibi"
    away_name = away.get("name") or "Deplasman"

    if not home_id or not away_id:
        raise HTTPException(
            status_code=422,
            detail="Takım bilgileri eksik."
        )

    if match.get("status") == "final":
        raise HTTPException(
            status_code=400,
            detail="Bu maç zaten tamamlanmış."
        )

    home_data, away_data = await asyncio.gather(
        ninjas_get(
            "soccermatches",
            {"team": home_id, "status": "final"}
        ),
        ninjas_get(
            "soccermatches",
            {"team": away_id, "status": "final"}
        )
    )

    home_stats = get_team_stats(
        home_data,
        home_id,
        venue="home"
    )

    away_stats = get_team_stats(
        away_data,
        away_id,
        venue="away"
    )

    # Hücum ve savunma performanslarının harmanlanması
    home_expected = (
        home_stats["scored"] + away_stats["conceded"]
    ) / 2

    away_expected = (
        away_stats["scored"] + home_stats["conceded"]
    ) / 2

    # Ev sahibi avantajı
    home_expected *= 1.06

    # Form puanı farkı küçük bir düzeltme uygular.
    form_difference = (
        home_stats["form_points"]
        - away_stats["form_points"]
    )

    form_adjustment = max(
        -0.15,
        min(form_difference * 0.025, 0.15)
    )

    home_expected *= (1 + form_adjustment)
    away_expected *= (1 - form_adjustment)

    home_expected = max(0.10, min(home_expected, 5))
    away_expected = max(0.10, min(away_expected, 5))

    result = simulate_match(
        home_expected,
        away_expected
    )

    match_name = f"{home_name} - {away_name}"

    save_prediction(
        fixture_id=fixture_id,
        match_name=match_name,
        league=match.get("league"),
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
            "home_expected_goals": round(home_expected, 2),
            "away_expected_goals": round(away_expected, 2),
            "home_matches_used": home_stats["games"],
            "away_matches_used": away_stats["games"],
            "home_venue_matches": home_stats["venue_games"],
            "away_venue_matches": away_stats["venue_games"],
            "home_form_points": round(
                home_stats["form_points"], 2
            ),
            "away_form_points": round(
                away_stats["form_points"], 2
            )
        }
    }


# ==========================================
# PERFORMANCE EVALUATION
# ==========================================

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

    def brier(probability, outcome):
        return (
            probability / 100 - int(outcome)
        ) ** 2

    one_hot = {
        "home_win": int(actual_result == "home_win"),
        "draw": int(actual_result == "draw"),
        "away_win": int(actual_result == "away_win")
    }

    brier_1x2 = sum(
        (
            markets.get(key, 0) / 100 - one_hot[key]
        ) ** 2
        for key in one_hot
    )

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

        "brier_1x2": round(brier_1x2, 4),

        "brier_over_2_5": round(
            brier(
                markets.get("over_2_5", 0),
                actual_over_25
            ),
            4
        ),

        "brier_btts": round(
            brier(
                markets.get("btts_yes", 0),
                actual_btts
            ),
            4
        )
    }


# ==========================================
# REFRESH FINISHED MATCHES
# ==========================================

@app.post("/performance/refresh")
async def refresh_performance():
    with db_connect() as db:
        rows = db.execute("""
            SELECT fixture_id
            FROM predictions
            WHERE evaluated=0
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

    return {
        "checked": checked,
        "newly_evaluated": updated,
        "message": "Tamamlanan maçlar kontrol edildi.",
        "errors": errors[:5]
    }


# ==========================================
# PERFORMANCE REPORT
# ==========================================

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
            "message": "Henüz değerlendirilmiş maç yok. Maçlar tamamlandıkça performans verisi oluşacak."
        }

    result_correct = 0
    score_correct = 0
    over_correct = 0
    btts_correct = 0

    brier_1x2_total = 0
    brier_over_total = 0
    brier_btts_total = 0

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

        history.append({
            "fixture_id": row["fixture_id"],
            "match": row["match_name"],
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

        "history": history[:50]
    }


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


# ==========================================
# LIVE
# ==========================================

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

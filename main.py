
import os
import math
import asyncio
from datetime import datetime
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# --------------------------------------------------
# GULF BAHIS - API NINJAS
# --------------------------------------------------

app = FastAPI(
    title="GULF BAHIS API",
    version="6.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

API_KEY = os.getenv("API_NINJAS_KEY")
BASE_URL = "https://api.api-ninjas.com/v1"

LEAGUES = {
    "superlig": "Türkiye Süper Lig",
    "epl": "İngiltere Premier Lig",
    "laliga": "İspanya La Liga",
    "bundesliga": "Almanya Bundesliga",
    "seriea": "İtalya Serie A",
    "ligue1": "Fransa Ligue 1",
}

# --------------------------------------------------
# API NINJAS REQUEST
# --------------------------------------------------

async def ninjas_get(endpoint: str, params: dict = None):
    if not API_KEY:
        raise HTTPException(
            status_code=500,
            detail="API_NINJAS_KEY Render ortamında tanımlı değil."
        )

    headers = {"X-Api-Key": API_KEY}

    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(
                f"{BASE_URL}/{endpoint}",
                headers=headers,
                params=params or {}
            )

        if response.status_code != 200:
            raise HTTPException(
                status_code=response.status_code,
                detail=f"API Ninjas hatası: {response.text[:300]}"
            )

        return response.json()

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="API bağlantısı zaman aşımına uğradı."
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas bağlantısı kurulamadı."
        )


# --------------------------------------------------
# MATCH FORMAT
# --------------------------------------------------

def normalize_match(match: dict):
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}

    status = match.get("status", "scheduled")

    if status == "final":
        short_status = "FT"
    elif status == "in_progress":
        short_status = "LIVE"
    else:
        short_status = "NS"

    return {
        "fixture": {
            "id": match.get("game_id"),
            "date": match.get("start_time") or match.get("date"),
            "status": {
                "short": short_status,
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
                "name": home.get("name") or home.get("abbreviation")
            },
            "away": {
                "id": away.get("team_id"),
                "name": away.get("name") or away.get("abbreviation")
            }
        },
        "goals": {
            "home": match.get("home_score"),
            "away": match.get("away_score")
        }
    }


# --------------------------------------------------
# HEALTH
# --------------------------------------------------

@app.get("/")
async def home():
    return {
        "app": "GULF BAHIS",
        "version": "6.0.0",
        "provider": "API Ninjas",
        "status": "active"
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "api_ninjas_configured": bool(API_KEY)
    }


# --------------------------------------------------
# LEAGUES
# --------------------------------------------------

@app.get("/leagues")
async def get_leagues():
    return {
        "response": [
            {
                "id": code,
                "name": name
            }
            for code, name in LEAGUES.items()
        ]
    }


# --------------------------------------------------
# FIXTURES
# --------------------------------------------------

@app.get("/fixtures/{match_date}")
async def get_fixtures(
    match_date: str,
    league: str = Query(default="superlig")
):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    try:
        datetime.strptime(match_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Tarih YYYY-MM-DD formatında olmalı."
        )

    data = await ninjas_get(
        "soccermatches",
        {
            "league": league,
            "date": match_date
        }
    )

    matches = [
        normalize_match(item)
        for item in data
    ]

    return {
        "response": matches,
        "results": len(matches)
    }


# --------------------------------------------------
# SINGLE MATCH
# --------------------------------------------------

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


# --------------------------------------------------
# TEAM MATCH HISTORY
# --------------------------------------------------

@app.get("/team/{team_id}/matches")
async def team_matches(team_id: str):
    data = await ninjas_get(
        "soccermatches",
        {"team": team_id}
    )

    return {
        "response": [
            normalize_match(item)
            for item in data
        ]
    }


# --------------------------------------------------
# LEAGUE STANDINGS
# --------------------------------------------------

@app.get("/standings/{league}")
async def standings(league: str):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    data = await ninjas_get(
        "soccerstandings",
        {"league": league}
    )

    return {
        "response": data
    }


# --------------------------------------------------
# CLUBS
# --------------------------------------------------

@app.get("/clubs/{league}")
async def clubs(league: str):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    data = await ninjas_get(
        "soccerclubs",
        {"league": league}
    )

    return {
        "response": data
    }


# --------------------------------------------------
# PREDICTION ENGINE
# --------------------------------------------------

def team_statistics(matches: list, team_id: str):
    scored = []
    conceded = []

    for match in matches:
        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        home_id = str(home.get("team_id", ""))
        away_id = str(away.get("team_id", ""))

        home_score = match.get("home_score")
        away_score = match.get("away_score")

        if home_score is None or away_score is None:
            continue

        try:
            home_score = int(home_score)
            away_score = int(away_score)
        except (ValueError, TypeError):
            continue

        if home_id == str(team_id):
            scored.append(home_score)
            conceded.append(away_score)

        elif away_id == str(team_id):
            scored.append(away_score)
            conceded.append(home_score)

    # Son 10 tamamlanmış maç
    scored = scored[-10:]
    conceded = conceded[-10:]

    if not scored:
        return {
            "scored": 1.2,
            "conceded": 1.2,
            "games": 0
        }

    return {
        "scored": sum(scored) / len(scored),
        "conceded": sum(conceded) / len(conceded),
        "games": len(scored)
    }


def poisson_probability(goals: int, expected: float):
    return (
        math.exp(-expected)
        * (expected ** goals)
        / math.factorial(goals)
    )


def calculate_prediction(home_stats, away_stats):
    home_expected = (
        home_stats["scored"] + away_stats["conceded"]
    ) / 2

    away_expected = (
        away_stats["scored"] + home_stats["conceded"]
    ) / 2

    # Ev sahibi avantajı
    home_expected *= 1.08

    home_expected = max(0.15, min(home_expected, 4.0))
    away_expected = max(0.15, min(away_expected, 4.0))

    outcomes = {
        "home": 0,
        "draw": 0,
        "away": 0
    }

    best_score = (0, 0)
    best_probability = -1

    for home_goals in range(7):
        for away_goals in range(7):
            probability = (
                poisson_probability(home_goals, home_expected)
                * poisson_probability(away_goals, away_expected)
            )

            if home_goals > away_goals:
                outcomes["home"] += probability
            elif home_goals == away_goals:
                outcomes["draw"] += probability
            else:
                outcomes["away"] += probability

            if probability > best_probability:
                best_probability = probability
                best_score = (home_goals, away_goals)

    winner = max(outcomes, key=outcomes.get)

    return {
        "winner": winner,
        "score": f"{best_score[0]} - {best_score[1]}"
    }


# --------------------------------------------------
# SIMPLE MATCH PREDICTION
# --------------------------------------------------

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

    if not home_id or not away_id:
        raise HTTPException(
            status_code=422,
            detail="Takım bilgileri eksik."
        )

    home_data, away_data = await asyncio.gather(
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
        )
    )

    home_stats = team_statistics(
        home_data,
        home_id
    )

    away_stats = team_statistics(
        away_data,
        away_id
    )

    result = calculate_prediction(
        home_stats,
        away_stats
    )

    outcomes = {
        "home": f"{home_name} kazanır",
        "draw": "Beraberlik",
        "away": f"{away_name} kazanır"
    }

    return {
        "match": f"{home_name} - {away_name}",
        "prediction": outcomes[result["winner"]],
        "predicted_score": result["score"]
    }


# --------------------------------------------------
# LIVE MATCHES
# Free plan için canlı skor kapalı
# --------------------------------------------------

@app.get("/live")
async def live_matches():
    return {
        "response": [],
        "message": "Canlı skor özelliği bu sürümde kapalı."
    }


# --------------------------------------------------
# UNAVAILABLE DATA
# --------------------------------------------------

@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: str):
    return {
        "response": [],
        "message": "Maç istatistikleri mevcut değil."
    }


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: str):
    return {
        "response": [],
        "message": "Kadro bilgileri mevcut değil."
    }

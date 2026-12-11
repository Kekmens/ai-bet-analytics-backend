
import os
import math
import random
from collections import Counter
from datetime import datetime
import asyncio

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# ==========================================
# GULF BAHIS 8.1
# GERCEK 100.000 MONTE CARLO SIMULASYONU
# ==========================================

VERSION = "8.1.0"
SIMULATIONS = 100000

app = FastAPI(title="GULF BAHIS", version=VERSION)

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
        "simulation_method": "Monte Carlo"
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "api_ninjas_configured": bool(API_KEY)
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
# TEAM FORM
# ==========================================

def get_team_stats(matches, team_id):
    completed = [
        m for m in matches
        if m.get("status") == "final"
        and m.get("home_score") is not None
        and m.get("away_score") is not None
    ]

    completed.sort(
        key=lambda x: str(
            x.get("start_time") or x.get("date") or ""
        ),
        reverse=True
    )

    completed = completed[:10]

    scored = []
    conceded = []

    for match in completed:
        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        try:
            hs = int(match["home_score"])
            aws = int(match["away_score"])
        except (ValueError, TypeError, KeyError):
            continue

        if str(home.get("team_id")) == str(team_id):
            scored.append(hs)
            conceded.append(aws)

        elif str(away.get("team_id")) == str(team_id):
            scored.append(aws)
            conceded.append(hs)

    if len(scored) < 3:
        raise HTTPException(
            status_code=422,
            detail="Tahmin için yeterli tamamlanmış maç verisi yok."
        )

    return {
        "scored": sum(scored) / len(scored),
        "conceded": sum(conceded) / len(conceded),
        "games": len(scored)
    }


# ==========================================
# POISSON DISTRIBUTION
# ==========================================

def poisson_distribution(expected):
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
    # Her takım için gol olasılık dağılımı
    home_distribution = poisson_distribution(home_expected)
    away_distribution = poisson_distribution(away_expected)

    # İlk yarı gol beklentisi yaklaşık olarak hesaplanır.
    first_home_distribution = poisson_distribution(
        max(0.05, home_expected * 0.45)
    )

    first_away_distribution = poisson_distribution(
        max(0.05, away_expected * 0.45)
    )

    # GERÇEK RASTGELE 100.000 SKOR ÜRETİMİ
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

    # Simülasyon sonuçlarının sayılması
    home_wins = 0
    draws = 0
    away_wins = 0
    over_25 = 0
    under_25 = 0
    btts_yes = 0
    first_over = 0

    scores = Counter()

    for i in range(SIMULATIONS):
        h = home_goals[i]
        a = away_goals[i]

        scores[(h, a)] += 1

        if h > a:
            home_wins += 1
        elif h == a:
            draws += 1
        else:
            away_wins += 1

        if h + a >= 3:
            over_25 += 1
        else:
            under_25 += 1

        if h > 0 and a > 0:
            btts_yes += 1

        if first_home_goals[i] + first_away_goals[i] >= 1:
            first_over += 1

    # En çok gerçekleşen skorlar
    top_scores = []

    for (home_score, away_score), count in scores.most_common(5):
        top_scores.append({
            "score": f"{home_score} - {away_score}",
            "count": count,
            "percentage": round(count / SIMULATIONS * 100, 2)
        })

    def percentage(value):
        return round(value / SIMULATIONS * 100, 1)

    return {
        "markets": {
            "home_win": percentage(home_wins),
            "draw": percentage(draws),
            "away_win": percentage(away_wins),
            "over_2_5": percentage(over_25),
            "under_2_5": percentage(under_25),
            "btts_yes": percentage(btts_yes),
            "btts_no": percentage(SIMULATIONS - btts_yes),
            "first_half_over_0_5": percentage(first_over)
        },

        "predicted_score": (
            f"{top_scores[0]['score']}"
        ),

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

    home_stats = get_team_stats(home_data, home_id)
    away_stats = get_team_stats(away_data, away_id)

    # Gol beklentileri
    home_expected = (
        home_stats["scored"] + away_stats["conceded"]
    ) / 2

    away_expected = (
        away_stats["scored"] + home_stats["conceded"]
    ) / 2

    # Ev sahibi avantajı
    home_expected *= 1.08

    home_expected = max(0.10, min(home_expected, 5))
    away_expected = max(0.10, min(away_expected, 5))

    # 100.000 gerçek rastgele deneme
    result = simulate_match(
        home_expected,
        away_expected
    )

    return {
        "match": f"{home_name} - {away_name}",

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
            "away_matches_used": away_stats["games"]
        }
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

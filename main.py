
import os
import math
import asyncio
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# ==========================================
# GULF BAHIS 7.0
# API NINJAS - FOOTBALL PREDICTION
# ==========================================

app = FastAPI(
    title="GULF BAHIS",
    version="7.0.0"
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


# ==========================================
# API CONNECTION
# ==========================================

async def ninjas_get(endpoint, params=None):
    if not API_KEY:
        raise HTTPException(
            status_code=500,
            detail="API Ninjas anahtarı tanımlı değil."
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
                detail="API Ninjas veri hatası: " +
                response.text[:250]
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
            detail="API zaman aşımına uğradı."
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API bağlantı hatası."
        )


# ==========================================
# MATCH FORMAT
# ==========================================

def normalize_match(match):
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}

    status = match.get("status", "scheduled")

    status_short = {
        "scheduled": "NS",
        "in_progress": "LIVE",
        "final": "FT",
        "postponed": "PST",
        "canceled": "CANC",
        "suspended": "SUSP",
        "delayed": "DEL"
    }.get(status, status)

    return {
        "fixture": {
            "id": match.get("game_id"),
            "date": match.get("start_time") or match.get("date"),
            "status": {
                "short": status_short,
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
                "name": home.get("name"),
                "logo": None
            },
            "away": {
                "id": away.get("team_id"),
                "name": away.get("name"),
                "logo": None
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
        "version": "7.0.0",
        "status": "active",
        "provider": "API Ninjas"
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
        "response": [
            normalize_match(item)
            for item in data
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
        "response": [normalize_match(data[0])]
    }


# ==========================================
# TEAM MATCHES
# ==========================================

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


# ==========================================
# STANDINGS
# ==========================================

@app.get("/standings/{league}")
async def standings(league: str):
    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig."
        )

    data = await ninjas_get(
        "soccerstandings",
        {"league": league}
    )

    return {"response": data}


# ==========================================
# CLUBS
# ==========================================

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


# ==========================================
# POISSON CALCULATION
# ==========================================

def poisson(goals, expected):
    return (
        math.exp(-expected)
        * expected ** goals
        / math.factorial(goals)
    )


def probability_table(home_expected, away_expected):
    table = {}

    for h in range(10):
        for a in range(10):
            table[(h, a)] = (
                poisson(h, home_expected)
                * poisson(a, away_expected)
            )

    total = sum(table.values())

    if total > 0:
        table = {
            score: value / total
            for score, value in table.items()
        }

    return table


# ==========================================
# TEAM STATISTICS
# ==========================================

def get_team_stats(matches, team_id):
    completed = [
        match for match in matches
        if match.get("status") == "final"
        and match.get("home_score") is not None
        and match.get("away_score") is not None
    ]

    completed.sort(
        key=lambda x: x.get("date") or "",
        reverse=True
    )

    completed = completed[:10]

    scored = []
    conceded = []
    first_half_scored = []
    first_half_conceded = []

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

        period_scores = match.get("period_scores") or {}
        home_periods = period_scores.get("home") or []
        away_periods = period_scores.get("away") or []

        if home_id == str(team_id):
            scored.append(hs)
            conceded.append(aws)

            if len(home_periods) >= 1 and len(away_periods) >= 1:
                first_half_scored.append(home_periods[0])
                first_half_conceded.append(away_periods[0])

        elif away_id == str(team_id):
            scored.append(aws)
            conceded.append(hs)

            if len(home_periods) >= 1 and len(away_periods) >= 1:
                first_half_scored.append(away_periods[0])
                first_half_conceded.append(home_periods[0])

    if len(scored) < 3:
        raise HTTPException(
            status_code=422,
            detail="Tahmin için yeterli tamamlanmış maç verisi yok."
        )

    games = len(scored)

    return {
        "scored": sum(scored) / games,
        "conceded": sum(conceded) / games,
        "first_scored": (
            sum(first_half_scored) / len(first_half_scored)
            if first_half_scored else None
        ),
        "first_conceded": (
            sum(first_half_conceded) / len(first_half_conceded)
            if first_half_conceded else None
        ),
        "games": games
    }


# ==========================================
# MARKET PROBABILITIES
# ==========================================

def calculate_markets(home_stats, away_stats):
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

    table = probability_table(
        home_expected,
        away_expected
    )

    home_win = sum(
        p for (h, a), p in table.items() if h > a
    )

    draw = sum(
        p for (h, a), p in table.items() if h == a
    )

    away_win = sum(
        p for (h, a), p in table.items() if h < a
    )

    over_25 = sum(
        p for (h, a), p in table.items() if h + a >= 3
    )

    under_25 = sum(
        p for (h, a), p in table.items() if h + a <= 2
    )

    btts_yes = sum(
        p for (h, a), p in table.items() if h >= 1 and a >= 1
    )

    btts_no = 1 - btts_yes

    # İlk yarı gol beklentisi:
    # Gerçek ilk yarı verileri varsa kullanılır.
    # Yoksa toplam gol beklentisinin %45'i kullanılır.
    if (
        home_stats["first_scored"] is not None
        and away_stats["first_conceded"] is not None
    ):
        first_home = (
            home_stats["first_scored"]
            + away_stats["first_conceded"]
        ) / 2
    else:
        first_home = home_expected * 0.45

    if (
        away_stats["first_scored"] is not None
        and home_stats["first_conceded"] is not None
    ):
        first_away = (
            away_stats["first_scored"]
            + home_stats["first_conceded"]
        ) / 2
    else:
        first_away = away_expected * 0.45

    first_total = max(
        0.05,
        min(first_home + first_away, 5)
    )

    first_half_over = 1 - math.exp(-first_total)

    best_score = max(
        table,
        key=table.get
    )

    return {
        "markets": {
            "home_win": round(home_win * 100, 1),
            "draw": round(draw * 100, 1),
            "away_win": round(away_win * 100, 1),
            "over_2_5": round(over_25 * 100, 1),
            "under_2_5": round(under_25 * 100, 1),
            "btts_yes": round(btts_yes * 100, 1),
            "btts_no": round(btts_no * 100, 1),
            "first_half_over_0_5": round(
                first_half_over * 100, 1
            )
        },
        "predicted_score": (
            f"{best_score[0]} - {best_score[1]}"
        )
    }


# ==========================================
# MATCH PREDICTION
# ==========================================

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

    if match.get("status") == "final":
        raise HTTPException(
            status_code=400,
            detail="Bu maç zaten tamamlanmış."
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

    home_stats = get_team_stats(
        home_data,
        home_id
    )

    away_stats = get_team_stats(
        away_data,
        away_id
    )

    result = calculate_markets(
        home_stats,
        away_stats
    )

    return {
        "match": f"{home_name} - {away_name}",
        "markets": result["markets"],
        "predicted_score": result["predicted_score"]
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


# ==========================================
# NOT AVAILABLE
# ==========================================

@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: str):
    return {
        "response": [],
        "message": "İstatistik verisi mevcut değil."
    }


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: str):
    return {
        "response": [],
        "message": "Kadro verisi mevcut değil."
    }

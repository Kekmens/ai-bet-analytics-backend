
import os
import math
import asyncio
import time
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

# API CONFIGURATION
API_FOOTBALL_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY")

NINJAS_BASE = "https://api.api-ninjas.com/v1"
NINJAS_API_KEY = os.getenv("API_NINJAS_KEY")

app = FastAPI(title="GULF BAHİS API", version="4.0.0")

origins = [
    x.strip()
    for x in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if x.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if origins == ["*"] else origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# CACHE
_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_LOCK = asyncio.Lock()
_PROVIDER_LOCK = asyncio.Lock()
CACHE_SECONDS = 90


# API FOOTBALL REQUEST
async def football_get(
    endpoint: str,
    params: dict[str, Any] | None = None
):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_FOOTBALL_KEY is not configured."
        )

    params = params or {}

    cache_key = (
        "football",
        endpoint,
        tuple(sorted((str(k), str(v)) for k, v in params.items()))
    )

    async with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]

    headers = {"x-apisports-key": API_KEY}

    async with _PROVIDER_LOCK:
        async with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
                return cached[1]

        try:
            async with httpx.AsyncClient(timeout=25) as client:
                response = await client.get(
                    f"{API_FOOTBALL_BASE}/{endpoint}",
                    headers=headers,
                    params=params
                )
        except httpx.RequestError:
            raise HTTPException(
                status_code=502,
                detail="API-Football bağlantısı kurulamadı."
            )

        if response.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="API-Football istek sınırına ulaşıldı."
            )

        if response.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"API-Football HTTP {response.status_code}"
            )

        try:
            data = response.json()
        except ValueError:
            raise HTTPException(
                status_code=502,
                detail="API-Football geçersiz yanıt döndürdü."
            )

        if data.get("errors"):
            raise HTTPException(
                status_code=502,
                detail={
                    "message": "API-Football request error",
                    "errors": data["errors"]
                }
            )

        async with _CACHE_LOCK:
            _CACHE[cache_key] = (time.monotonic(), data)

        return data


# API NINJAS REQUEST
async def ninjas_get(
    endpoint: str,
    params: dict[str, Any] | None = None
):
    if not NINJAS_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_NINJAS_KEY is not configured."
        )

    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(
                f"{NINJAS_BASE}/{endpoint}",
                headers={"X-Api-Key": NINJAS_API_KEY},
                params=params or {}
            )

    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas bağlantısı kurulamadı."
        )

    if response.status_code == 401:
        raise HTTPException(
            status_code=401,
            detail="API Ninjas anahtarı geçersiz."
        )

    if response.status_code == 429:
        raise HTTPException(
            status_code=429,
            detail="API Ninjas istek sınırına ulaşıldı."
        )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"API Ninjas HTTP {response.status_code}"
        )

    try:
        return response.json()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas geçersiz yanıt döndürdü."
        )


# PREDICTION ENGINE
def poisson_probability(lam: float, goals: int) -> float:
    return math.exp(-lam) * (lam ** goals) / math.factorial(goals)


def summarize_form(fixtures: list[dict], team_id: int) -> dict:
    played = []

    for item in fixtures:
        fixture = item.get("fixture", {})
        status = fixture.get("status", {}).get("short")
        goals = item.get("goals") or {}
        teams = item.get("teams") or {}

        home_id = (teams.get("home") or {}).get("id")
        away_id = (teams.get("away") or {}).get("id")

        hg, ag = goals.get("home"), goals.get("away")

        if status not in {"FT", "AET", "PEN"} or hg is None or ag is None:
            continue

        if home_id == team_id:
            scored, conceded = int(hg), int(ag)
        elif away_id == team_id:
            scored, conceded = int(ag), int(hg)
        else:
            continue

        result = (
            "W" if scored > conceded
            else "D" if scored == conceded
            else "L"
        )

        played.append({
            "date": fixture.get("date"),
            "opponent": (
                (teams.get("away") or {}).get("name")
                if home_id == team_id
                else (teams.get("home") or {}).get("name")
            ),
            "scored": scored,
            "conceded": conceded,
            "result": result
        })

    played.sort(
        key=lambda x: x.get("date") or "",
        reverse=True
    )

    played = played[:5]

    if not played:
        raise HTTPException(
            status_code=422,
            detail="Son 5 tamamlanmış maç için veri bulunamadı."
        )

    n = len(played)
    scored = sum(x["scored"] for x in played)
    conceded = sum(x["conceded"] for x in played)

    return {
        "matches_used": n,
        "form": "".join(x["result"] for x in played),
        "wins": sum(x["result"] == "W" for x in played),
        "draws": sum(x["result"] == "D" for x in played),
        "losses": sum(x["result"] == "L" for x in played),
        "goals_scored": scored,
        "goals_conceded": conceded,
        "goals_scored_avg": round(scored / n, 2),
        "goals_conceded_avg": round(conceded / n, 2),
        "recent_matches": played
    }


def calculate_prediction(home: dict, away: dict) -> dict:
    home_xg = max(
        0.15,
        (home["goals_scored_avg"] + away["goals_conceded_avg"]) / 2 * 1.08
    )

    away_xg = max(
        0.15,
        (away["goals_scored_avg"] + home["goals_conceded_avg"]) / 2
    )

    hp = [poisson_probability(home_xg, i) for i in range(11)]
    ap = [poisson_probability(away_xg, i) for i in range(11)]

    ph = pd = pa = pb = po = 0.0
    scores = []

    for h in range(11):
        for a in range(11):
            p = hp[h] * ap[a]
            scores.append((p, h, a))

            if h > a:
                ph += p
            elif h == a:
                pd += p
            else:
                pa += p

            if h > 0 and a > 0:
                pb += p

            if h + a >= 3:
                po += p

    total = ph + pd + pa

    if total:
        ph, pd, pa = ph / total, pd / total, pa / total

    best = max(scores, key=lambda x: x[0])

    outcome = max(
        [("home", ph), ("draw", pd), ("away", pa)],
        key=lambda x: x[1]
    )[0]

    return {
        "expected_goals": {
            "home": round(home_xg, 2),
            "away": round(away_xg, 2)
        },
        "probabilities_percent": {
            "home_win": round(ph * 100, 1),
            "draw": round(pd * 100, 1),
            "away_win": round(pa * 100, 1),
            "both_teams_to_score": round(pb * 100, 1),
            "over_2_5_goals": round(po * 100, 1)
        },
        "most_likely_score": f"{best[1]}-{best[2]}",
        "most_likely_outcome": outcome,
        "method": "Son 5 tamamlanmış maçın gol ortalamaları + Poisson olasılık modeli"
    }


# GENERAL ENDPOINTS
@app.get("/")
def root():
    return {
        "name": "GULF BAHİS API",
        "status": "online",
        "version": "4.0.0",
        "docs": "/docs"
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "api_football_configured": bool(API_KEY),
        "api_ninjas_configured": bool(NINJAS_API_KEY)
    }


# API FOOTBALL MATCHES
@app.get("/fixtures/{match_date}")
async def fixtures(match_date: date):
    return await football_get(
        "fixtures",
        {
            "date": match_date.isoformat(),
            "timezone": "Europe/Istanbul"
        }
    )


@app.get("/live")
async def live_fixtures():
    return await football_get(
        "fixtures",
        {"live": "all"}
    )


@app.get("/fixture/{fixture_id}")
async def fixture_details(fixture_id: int):
    return await football_get(
        "fixtures",
        {"id": fixture_id}
    )


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: int):
    return await football_get(
        "fixtures/lineups",
        {"fixture": fixture_id}
    )


@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: int):
    return await football_get(
        "fixtures/statistics",
        {"fixture": fixture_id}
    )


@app.get("/teams/statistics")
async def team_statistics(
    league: int,
    season: int,
    team: int
):
    return await football_get(
        "teams/statistics",
        {
            "league": league,
            "season": season,
            "team": team
        }
    )


# API NINJAS MATCHES
@app.get("/ninjas/fixtures/{match_date}")
async def ninjas_fixtures(match_date: date):
    return await ninjas_get(
        "soccermatches",
        {
            "league": "superlig",
            "date": match_date.isoformat()
        }
    )


# API NINJAS CURRENT SEASON
@app.get("/ninjas/season")
async def ninjas_season():
    return await ninjas_get(
        "soccermatches",
        {
            "league": "superlig"
        }
    )


# API NINJAS LEAGUE TABLE
@app.get("/ninjas/standings")
async def ninjas_standings():
    return await ninjas_get(
        "soccerstandings",
        {
            "league": "superlig"
        }
    )


# API NINJAS TEAM MATCHES
@app.get("/ninjas/team/{team_name}")
async def ninjas_team_matches(team_name: str):
    return await ninjas_get(
        "soccermatches",
        {
            "team": team_name
        }
    )


# PREDICTION
@app.get("/prediction/{fixture_id}")
async def match_prediction(fixture_id: int):
    fixture_data = await football_get(
        "fixtures",
        {"id": fixture_id}
    )

    rows = fixture_data.get("response") or []

    if not rows:
        raise HTTPException(
            status_code=404,
            detail="Maç bulunamadı."
        )

    fixture = rows[0]
    league = fixture.get("league") or {}
    teams = fixture.get("teams") or {}

    home = teams.get("home") or {}
    away = teams.get("away") or {}

    home_id = home.get("id")
    away_id = away.get("id")
    league_id = league.get("id")
    season = league.get("season")

    if not all([home_id, away_id, league_id, season]):
        raise HTTPException(
            status_code=422,
            detail="Maçın takım/lig/sezon bilgisi eksik."
        )

    home_data = await football_get(
        "fixtures",
        {
            "team": home_id,
            "last": 5,
            "league": league_id,
            "season": season,
            "timezone": "Europe/Istanbul"
        }
    )

    away_data = await football_get(
        "fixtures",
        {
            "team": away_id,
            "last": 5,
            "league": league_id,
            "season": season,
            "timezone": "Europe/Istanbul"
        }
    )

    home_form = summarize_form(
        home_data.get("response") or [],
        home_id
    )

    away_form = summarize_form(
        away_data.get("response") or [],
        away_id
    )

    return {
        "fixture_id": fixture_id,
        "match": {
            "home": home.get("name"),
            "away": away.get("name"),
            "league": league.get("name"),
            "season": season,
            "date": (fixture.get("fixture") or {}).get("date")
        },
        "team_form": {
            "home": home_form,
            "away": away_form
        },
        "prediction": calculate_prediction(
            home_form,
            away_form
        ),
        "disclaimer": "İstatistiksel tahmindir; kesin sonuç veya bahis tavsiyesi değildir."
    }

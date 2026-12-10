
import os
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

API_FOOTBALL_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY")

app = FastAPI(title="GULF BAHİS API", version="2.0.0")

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


async def football_get(
    endpoint: str,
    params: dict[str, Any] | None = None
):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_FOOTBALL_KEY is not configured."
        )

    headers = {"x-apisports-key": API_KEY}

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{API_FOOTBALL_BASE}/{endpoint}",
            headers=headers,
            params=params or {}
        )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"API-Football returned HTTP {response.status_code}."
        )

    data = response.json()

    if data.get("errors"):
        raise HTTPException(
            status_code=502,
            detail={
                "message": "API-Football request error",
                "errors": data["errors"]
            }
        )

    return data


@app.get("/")
def root():
    return {
        "name": "GULF BAHİS API",
        "status": "online",
        "docs": "/docs"
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "api_football_configured": bool(API_KEY)
    }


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

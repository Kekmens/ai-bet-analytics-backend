import os
import math
import asyncio
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

API_FOOTBALL_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY")

app = FastAPI(title="GULF BAHİS API", version="3.0.0")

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


async def football_get(endpoint: str, params: dict[str, Any] | None = None):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_FOOTBALL_KEY is not configured."
        )

    headers = {"x-apisports-key": API_KEY}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{API_FOOTBALL_BASE}/{endpoint}",
                headers=headers,
                params=params or {}
            )
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Could not reach API-Football.")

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
        home_goals, away_goals = goals.get("home"), goals.get("away")

        # Ignore fixtures without a final score.
        if status not in {"FT", "AET", "PEN"}:
            continue
        if home_goals is None or away_goals is None:
            continue

        if home_id == team_id:
            scored, conceded = int(home_goals), int(away_goals)
        elif away_id == team_id:
            scored, conceded = int(away_goals), int(home_goals)
        else:
            continue

        result = "W" if scored > conceded else "D" if scored == conceded else "L"
        played.append({
            "date": fixture.get("date"),
            "opponent": (
                (teams.get("away") or {}).get("name")
                if home_id == team_id
                else (teams.get("home") or {}).get("name")
            ),
            "scored": scored,
            "conceded": conceded,
            "result": result,
        })

    # API-Football returns recent fixtures; sort newest first defensively.
    played.sort(key=lambda x: x.get("date") or "", reverse=True)
    played = played[:5]

    if not played:
        raise HTTPException(
            status_code=422,
            detail="Son maç verisi bulunamadı. Bu lig/sezon ücretsiz API planında erişilebilir olmayabilir."
        )

    scored_total = sum(x["scored"] for x in played)
    conceded_total = sum(x["conceded"] for x in played)
    wins = sum(x["result"] == "W" for x in played)
    draws = sum(x["result"] == "D" for x in played)
    losses = sum(x["result"] == "L" for x in played)

    return {
        "matches_used": len(played),
        "form": "".join(x["result"] for x in played),
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "goals_scored": scored_total,
        "goals_conceded": conceded_total,
        "goals_scored_avg": round(scored_total / len(played), 2),
        "goals_conceded_avg": round(conceded_total / len(played), 2),
        "recent_matches": played,
    }


def calculate_prediction(home: dict, away: dict) -> dict:
    # Transparent baseline: recent attacking average vs opponent's recent
    # defensive average. Small home-advantage adjustment is applied.
    home_xg = max(
        0.15,
        (home["goals_scored_avg"] + away["goals_conceded_avg"]) / 2 * 1.08
    )
    away_xg = max(
        0.15,
        (away["goals_scored_avg"] + home["goals_conceded_avg"]) / 2
    )

    home_probs = [poisson_probability(home_xg, i) for i in range(11)]
    away_probs = [poisson_probability(away_xg, i) for i in range(11)]

    p_home = p_draw = p_away = p_btts = p_over25 = 0.0
    score_probs = []
    for h in range(11):
        for a in range(11):
            p = home_probs[h] * away_probs[a]
            score_probs.append((p, h, a))
            if h > a:
                p_home += p
            elif h == a:
                p_draw += p
            else:
                p_away += p
            if h > 0 and a > 0:
                p_btts += p
            if h + a >= 3:
                p_over25 += p

    total = p_home + p_draw + p_away
    if total:
        p_home, p_draw, p_away = p_home / total, p_draw / total, p_away / total

    best_score = max(score_probs, key=lambda x: x[0])
    outcome = max(
        [("home", p_home), ("draw", p_draw), ("away", p_away)],
        key=lambda x: x[1]
    )[0]

    return {
        "expected_goals": {
            "home": round(home_xg, 2),
            "away": round(away_xg, 2)
        },
        "probabilities_percent": {
            "home_win": round(p_home * 100, 1),
            "draw": round(p_draw * 100, 1),
            "away_win": round(p_away * 100, 1),
            "both_teams_to_score": round(p_btts * 100, 1),
            "over_2_5_goals": round(p_over25 * 100, 1)
        },
        "most_likely_score": f"{best_score[1]}-{best_score[2]}",
        "most_likely_outcome": outcome,
        "method": "Son 5 tamamlanmış maçın gol ortalamaları + Poisson olasılık modeli",
    }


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
        {"date": match_date.isoformat(), "timezone": "Europe/Istanbul"}
    )


@app.get("/live")
async def live_fixtures():
    return await football_get("fixtures", {"live": "all"})


@app.get("/fixture/{fixture_id}")
async def fixture_details(fixture_id: int):
    return await football_get("fixtures", {"id": fixture_id})


@app.get("/fixture/{fixture_id}/lineups")
async def fixture_lineups(fixture_id: int):
    return await football_get("fixtures/lineups", {"fixture": fixture_id})


@app.get("/fixture/{fixture_id}/statistics")
async def fixture_statistics(fixture_id: int):
    return await football_get("fixtures/statistics", {"fixture": fixture_id})


@app.get("/teams/statistics")
async def team_statistics(
    league: int,
    season: int,
    team: int
):
    return await football_get(
        "teams/statistics",
        {"league": league, "season": season, "team": team}
    )


@app.get("/prediction/{fixture_id}")
async def match_prediction(fixture_id: int):
    """Statistical estimate from each team's five most recent completed matches."""
    fixture_data = await football_get("fixtures", {"id": fixture_id})
    fixture_rows = fixture_data.get("response") or []
    if not fixture_rows:
        raise HTTPException(status_code=404, detail="Fixture not found.")

    fixture = fixture_rows[0]
    league = fixture.get("league") or {}
    teams = fixture.get("teams") or {}
    home_team = teams.get("home") or {}
    away_team = teams.get("away") or {}

    home_id = home_team.get("id")
    away_id = away_team.get("id")
    league_id = league.get("id")
    season = league.get("season")

    if not all([home_id, away_id, league_id, season]):
        raise HTTPException(
            status_code=422,
            detail="Fixture is missing team, league or season identifiers."
        )

    home_data, away_data = await asyncio.gather(
        football_get(
            "fixtures",
            {
                "team": home_id,
                "last": 5,
                "league": league_id,
                "season": season,
                "timezone": "Europe/Istanbul"
            }
        ),
        football_get(
            "fixtures",
            {
                "team": away_id,
                "last": 5,
                "league": league_id,
                "season": season,
                "timezone": "Europe/Istanbul"
            }
        )
    )

    home_form = summarize_form(home_data.get("response") or [], home_id)
    away_form = summarize_form(away_data.get("response") or [], away_id)

    return {
        "fixture_id": fixture_id,
        "match": {
            "home": home_team.get("name"),
            "away": away_team.get("name"),
            "league": league.get("name"),
            "season": season,
            "date": (fixture.get("fixture") or {}).get("date")
        },
        "team_form": {
            "home": home_form,
            "away": away_form
        },
        "prediction": calculate_prediction(home_form, away_form),
        "disclaimer": (
            "İstatistiksel tahmindir; kesin sonuç veya bahis tavsiyesi değildir. "
            "Eksik veri ve ücretsiz API planı sonuçları etkileyebilir."
        )
    }

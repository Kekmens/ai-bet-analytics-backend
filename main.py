
import os
import math
import time
import asyncio
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

# API NINJAS
NINJAS_KEY = os.getenv("API_NINJAS_KEY")
NINJAS_BASE = "https://api.api-ninjas.com/v1"

app = FastAPI(title="GULF BAHİS API", version="5.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# CACHE
CACHE = {}
CACHE_LOCK = asyncio.Lock()
CACHE_SECONDS = 90

# SUPPORTED LEAGUES
LEAGUES = {
    "superlig": "Türkiye Süper Lig",
    "epl": "İngiltere Premier Lig",
    "championship": "İngiltere Championship",
    "leagueone": "İngiltere League One",
    "leaguetwo": "İngiltere League Two",
    "laliga": "İspanya La Liga",
    "laliga2": "İspanya La Liga 2",
    "bundesliga": "Almanya Bundesliga",
    "bundesliga2": "Almanya Bundesliga 2",
    "seriea": "İtalya Serie A",
    "serieb": "İtalya Serie B",
    "ligue1": "Fransa Ligue 1",
    "ligue2": "Fransa Ligue 2",
    "ucl": "UEFA Şampiyonlar Ligi",
    "uel": "UEFA Avrupa Ligi",
    "uecl": "UEFA Konferans Ligi",
    "eredivisie": "Hollanda Eredivisie",
    "primeiraliga": "Portekiz Primeira Liga",
    "scottishpremiership": "İskoçya Premiership",
    "belgianproleague": "Belçika Pro League",
    "greeksuperleague": "Yunanistan Süper Lig",
    "austrianbundesliga": "Avusturya Bundesliga",
    "danishsuperliga": "Danimarka Süper Lig",
    "allsvenskan": "İsveç Allsvenskan",
    "eliteserien": "Norveç Eliteserien",
    "rpl": "Rusya Premier Lig",
    "brasileirao": "Brezilya Serie A",
    "libertadores": "Copa Libertadores",
    "sudamericana": "Copa Sudamericana",
    "mls": "Amerika MLS",
    "uslc": "USL Championship",
    "saudiproleague": "Suudi Arabistan Pro Lig",
    "ligamx": "Meksika Liga MX",
    "ligaprofesional": "Arjantin Liga Profesional",
    "j1league": "Japonya J1 League",
    "csl": "Çin Süper Lig",
    "isl": "Hindistan Süper Lig",
    "aleague": "Avustralya A-League",
    "acl": "Asya Şampiyonlar Ligi",
    "cafcl": "Afrika Şampiyonlar Ligi",
    "facup": "İngiltere FA Cup",
    "eflcup": "İngiltere EFL Cup",
    "copadelrey": "İspanya Kral Kupası",
    "dfbpokal": "Almanya DFB Pokal",
    "coppaitalia": "İtalya Kupası",
    "coupedefrance": "Fransa Kupası",
    "usopencup": "ABD Open Cup",
    "leaguescup": "Leagues Cup",
    "concacafcc": "CONCACAF Champions Cup",
    "clubworldcup": "FIFA Kulüpler Dünya Kupası",
    "wsl": "İngiltere Kadınlar Ligi",
    "ligaf": "İspanya Kadınlar Ligi",
    "aleaguewomen": "Avustralya Kadınlar Ligi",
    "nsl": "Kadınlar Ulusal Ligi",
    "uslsuperleague": "USL Super League",
    "uwcl": "Kadınlar Şampiyonlar Ligi",
    "worldcup": "Dünya Kupası",
    "wcqeurope": "Dünya Kupası Avrupa Elemeleri",
    "wcqsouthamerica": "Dünya Kupası Güney Amerika Elemeleri",
    "wcqnorthamerica": "Dünya Kupası Kuzey Amerika Elemeleri",
    "wcqasia": "Dünya Kupası Asya Elemeleri",
    "wcqafrica": "Dünya Kupası Afrika Elemeleri",
    "nationsleague": "UEFA Uluslar Ligi",
    "euro": "Avrupa Şampiyonası",
    "euroqualifying": "Avrupa Şampiyonası Elemeleri",
    "copaamerica": "Copa America",
    "afcon": "Afrika Uluslar Kupası",
    "asiancup": "Asya Kupası",
    "goldcup": "CONCACAF Gold Cup",
    "concacafnationsleague": "CONCACAF Uluslar Ligi",
    "friendlies": "Uluslararası Hazırlık Maçları",
    "womensworldcup": "Kadınlar Dünya Kupası",
    "womenseuro": "Kadınlar Avrupa Şampiyonası",
}


# API NINJAS REQUEST
async def ninjas_get(endpoint: str, params: dict | None = None):

    if not NINJAS_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_NINJAS_KEY Render ortamında bulunamadı."
        )

    params = params or {}
    cache_key = (
        endpoint,
        tuple(sorted((str(k), str(v)) for k, v in params.items()))
    )

    async with CACHE_LOCK:
        cached = CACHE.get(cache_key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{NINJAS_BASE}/{endpoint}",
                headers={"X-Api-Key": NINJAS_KEY},
                params=params
            )
    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas bağlantı hatası."
        )

    if response.status_code == 401:
        raise HTTPException(
            status_code=401,
            detail="API Ninjas anahtarı geçersiz."
        )

    if response.status_code == 403:
        raise HTTPException(
            status_code=403,
            detail="API Ninjas erişim izni vermedi. Planınızı kontrol edin."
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
        data = response.json()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="API Ninjas geçersiz yanıt döndürdü."
        )

    async with CACHE_LOCK:
        CACHE[cache_key] = (time.monotonic(), data)

    return data


# MATCH STATUS CONVERSION
def convert_status(status):
    mapping = {
        "final": "FT",
        "scheduled": "NS",
        "in_progress": "LIVE",
        "postponed": "PST",
        "canceled": "CANC",
        "suspended": "SUSP",
        "delayed": "DELAYED",
    }
    return mapping.get(str(status).lower(), str(status).upper())


# CONVERT NINJAS MATCH TO OUR APP FORMAT
def normalize_match(match):

    home = match.get("home_team") or {}
    away = match.get("away_team") or {}
    venue = match.get("venue") or {}

    league_code = match.get("league")

    return {
        "fixture": {
            "id": match.get("game_id"),
            "date": match.get("start_time"),
            "status": {
                "short": convert_status(match.get("status")),
                "long": match.get("status")
            },
            "venue": {
                "name": venue.get("name"),
                "city": venue.get("city")
            }
        },
        "league": {
            "id": league_code,
            "name": LEAGUES.get(league_code, league_code),
            "season": match.get("season"),
            "round": match.get("round")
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
        },
        "game_id": match.get("game_id"),
        "provider": "API Ninjas"
    }


# POISSON MODEL
def poisson_probability(lam: float, goals: int) -> float:
    return math.exp(-lam) * (lam ** goals) / math.factorial(goals)


def summarize_form(matches: list, team_id: str):

    played = []

    for match in matches:

        if match.get("status") != "final":
            continue

        home = match.get("home_team") or {}
        away = match.get("away_team") or {}

        hg = match.get("home_score")
        ag = match.get("away_score")

        if hg is None or ag is None:
            continue

        if home.get("team_id") == team_id:
            scored, conceded = int(hg), int(ag)
            opponent = away.get("name")

        elif away.get("team_id") == team_id:
            scored, conceded = int(ag), int(hg)
            opponent = home.get("name")

        else:
            continue

        result = (
            "W" if scored > conceded
            else "D" if scored == conceded
            else "L"
        )

        played.append({
            "date": match.get("start_time"),
            "opponent": opponent,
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
            detail="Takımın son tamamlanmış maçları bulunamadı."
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


def calculate_prediction(home: dict, away: dict):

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
        "method": "API Ninjas son 5 tamamlanmış maç + Poisson modeli"
    }


# HOME
@app.get("/")
def root():
    return {
        "name": "GULF BAHİS",
        "status": "online",
        "provider": "API Ninjas",
        "version": "5.0.0",
        "docs": "/docs"
    }


# HEALTH
@app.get("/health")
def health():
    return {
        "status": "ok",
        "api_ninjas_configured": bool(NINJAS_KEY),
        "api_football": "disabled"
    }


# LEAGUES
@app.get("/leagues")
def leagues():
    return {
        "count": len(LEAGUES),
        "leagues": [
            {"id": key, "name": value}
            for key, value in LEAGUES.items()
        ]
    }


# FIXTURES BY DATE
@app.get("/fixtures/{match_date}")
async def fixtures(
    match_date: date,
    league: str = Query(default="superlig")
):

    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Desteklenmeyen lig kodu. /leagues adresine bakın."
        )

    data = await ninjas_get(
        "soccermatches",
        {
            "league": league,
            "date": match_date.isoformat()
        }
    )

    return {
        "response": [normalize_match(x) for x in data],
        "provider": "API Ninjas",
        "league": league,
        "count": len(data)
    }


# MATCH DETAILS
@app.get("/fixture/{fixture_id}")
async def fixture_details(fixture_id: str):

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
        "response": [normalize_match(x) for x in data],
        "provider": "API Ninjas"
    }


# SEASON MATCHES
@app.get("/ninjas/season/{league}")
async def season_matches(league: str, offset: int = 0):

    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    data = await ninjas_get(
        "soccermatches",
        {
            "league": league,
            "season": date.today().year,
            "offset": offset
        }
    )

    return {
        "response": [normalize_match(x) for x in data],
        "league": league,
        "offset": offset,
        "count": len(data)
    }


# LEAGUE STANDINGS
@app.get("/standings/{league}")
async def standings(league: str):

    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    return await ninjas_get(
        "soccerstandings",
        {"league": league}
    )


# CLUBS
@app.get("/clubs/{league}")
async def clubs(league: str):

    if league not in LEAGUES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz lig kodu."
        )

    return await ninjas_get(
        "soccerclubs",
        {"league": league}
    )


# TEAM MATCH HISTORY
@app.get("/team/{team_id}/matches")
async def team_matches(team_id: str):

    data = await ninjas_get(
        "soccermatches",
        {
            "team": team_id,
            "status": "final"
        }
    )

    return {
        "response": [normalize_match(x) for x in data],
        "count": len(data)
    }


# LIVE MATCHES NOT USED ON FREE PLAN
@app.get("/live")
def live_fixtures():
    return {
        "response": [],
        "message": "Canlı skor özelliği bu sürümde kapalıdır."
    }


# LINEUPS NOT PROVIDED BY THIS IMPLEMENTATION
@app.get("/fixture/{fixture_id}/lineups")
def fixture_lineups(fixture_id: str):
    return {
        "available": False,
        "message": "API Ninjas bu uygulamada kadro verisi sağlamıyor."
    }


# MATCH STATISTICS NOT PROVIDED BY THIS IMPLEMENTATION
@app.get("/fixture/{fixture_id}/statistics")
def fixture_statistics(fixture_id: str):
    return {
        "available": False,
        "message": "API Ninjas bu uygulamada maç içi istatistik verisi sağlamıyor."
    }


# MATCH PREDICTION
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

    if not home_id or not away_id:
        raise HTTPException(
            status_code=422,
            detail="Takım bilgileri eksik."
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

    home_form = summarize_form(home_data, home_id)
    away_form = summarize_form(away_data, away_id)

    return {
        "fixture_id": fixture_id,
        "match": {
            "home": home.get("name"),
            "away": away.get("name"),
            "league": LEAGUES.get(
                match.get("league"),
                match.get("league")
            ),
            "season": match.get("season"),
            "date": match.get("start_time")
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

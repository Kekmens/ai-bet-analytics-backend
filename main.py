import os
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

SPORTMONKS_BASE = "https://api.sportmonks.com/v3/football"
API_TOKEN = os.getenv("SPORTMONKS_API_TOKEN")

app = FastAPI(title="GULF BAHİS API", version="1.0.0")

# Add your published Netlify URL to ALLOWED_ORIGINS in Render.
origins = [x.strip() for x in os.getenv("ALLOWED_ORIGINS", "*").split(",") if x.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if origins == ["*"] else origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

async def sportmonks_get(path: str, params: dict[str, Any] | None = None):
    if not API_TOKEN:
        raise HTTPException(status_code=503, detail="SPORTMONKS_API_TOKEN is not configured.")
    query = dict(params or {})
    query["api_token"] = API_TOKEN
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(f"{SPORTMONKS_BASE}{path}", params=query)
    if response.status_code >= 400:
        # Do not expose the secret token in error messages.
        raise HTTPException(status_code=502, detail=f"Sportmonks returned HTTP {response.status_code}. Check API access and plan.")
    return response.json()

@app.get("/")
def root():
    return {"name": "GULF BAHİS API", "status": "online", "docs": "/docs"}

@app.get("/health")
def health():
    return {"status": "ok", "sportmonks_configured": bool(API_TOKEN)}

@app.get("/fixtures/{match_date}")
async def fixtures(match_date: date, include: str = Query("participants;league")):
    """Return fixtures for a date (YYYY-MM-DD)."""
    return await sportmonks_get(f"/fixtures/date/{match_date.isoformat()}", {"include": include})

@app.get("/live")
async def live_fixtures(include: str = Query("participants;league")):
    """Return currently live fixtures, subject to Sportmonks plan access."""
    return await sportmonks_get("/livescores", {"include": include})

@app.get("/fixture/{fixture_id}")
async def fixture_details(fixture_id: int, include: str = Query("participants;league;scores;statistics")):
    return await sportmonks_get(f"/fixtures/{fixture_id}", {"include": include})

# GULF BAHİS — Backend

FastAPI backend for the GULF BAHİS web interface.

## Deploy on Render (phone-friendly)

1. Upload the contents of this folder to the GitHub repository `ai-bet-analytics-backend`.
2. In Render, choose **New + → Web Service** and connect this GitHub repository.
3. Render should detect `render.yaml`. If asked:
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
4. In Render → Environment, add `SPORTMONKS_API_TOKEN` with your NEW Sportmonks key.
5. Deploy. Test `/health` and `/docs` on the Render URL.

## API endpoints

- `GET /health`
- `GET /fixtures/YYYY-MM-DD`
- `GET /live`
- `GET /fixture/{fixture_id}`

## Security

Never commit an API token or put it in frontend JavaScript. Set it only as a secret environment variable in Render. If a token was previously pasted into chat or committed to a repository, revoke it and create a new one.

## Important

Sportmonks endpoint availability, included fields, live scores, and league coverage depend on the subscription and permissions on your Sportmonks account. This starter backend fetches provider data; it does not yet calculate or validate AI betting predictions.

# Zomato Restaurant Recommender

See `docs/` for the problem statement, architecture, and implementation plan.

The recommendation API is FastAPI. The page is a server-rendered template with vanilla JavaScript.

## Setup

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
python -m app.catalog.ingest
pytest
```

## Run

```bash
uvicorn app.main:app --reload
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000).

## Deploy

The page and the FastAPI app both live on Render. Step-by-step instructions are in [deployment.md](./deployment.md).

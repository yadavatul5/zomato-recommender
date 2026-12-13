# Deployment

This guide deploys Aurelia for free on **Render**:

- **Render Static Site** serves the page in `frontend/`.
- **Render Web Service** runs the FastAPI app.
- **Groq** answers the recommendation requests.

The browser loads the page from the static site. The page then calls the FastAPI service. Local development still uses one process: Uvicorn serves both the page and the API.

Railway remains configured in `railway.toml` if you later want the API there. This walkthrough uses Render for both pieces because the page can no longer go on Vercel.

## What gets deployed

| Piece | Host | Role |
| --- | --- | --- |
| `frontend/` | Render Static Site | HTML, CSS, and JavaScript |
| FastAPI app | Render Web Service | `/health`, `/api/meta`, `/api/recommendations` |
| `data/catalog.parquet` | Render Web Service | Restaurant catalog loaded at startup |
| Groq API | Groq | Ranks the shortlist and writes explanations |

The serving catalog is already built. Render does not download the Hugging Face dataset on each boot.

## Prerequisites

1. A GitHub account. The project has no commits yet, so create the first commit and push it before Render can deploy from Git.
2. A [Render](https://render.com/) account on the Hobby plan.
3. A Groq API key from [https://console.groq.com/keys](https://console.groq.com/keys).
4. These files present in the repository:
   - `data/catalog.parquet`
   - `data/catalog.meta.json`

`.gitignore` keeps `.env` out of Git and allows those two catalog files. Do not commit the Groq key.

If the catalog files are missing locally, build them first:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env
python -m app.catalog.ingest
```

## 1. Put the project on GitHub

From the project root:

```bash
git add .
git status
git commit -m "Add Aurelia app and Render deploy config"
gh repo create zomato-recommender --source=. --private --push
```

Use a public repository if you prefer. Confirm that `git ls-files data` lists `data/catalog.parquet` and `data/catalog.meta.json`.

Render deploys from this repository. Later commits to the default branch redeploy automatically once each service is connected.

## 2. Deploy the API on Render

1. Open [https://dashboard.render.com/select-repo?type=web](https://dashboard.render.com/select-repo?type=web).
2. Connect GitHub if Render asks, then select this repository.
3. Create a **Web Service** with:
   - name: `aurelia-api`
   - language: **Python 3**
   - branch: the default branch
   - instance type: **Free**
   - build command: `pip install -r requirements.txt`
   - start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - health check path: `/health`
4. Add the values below. Copy them from `.env.example`. Paste the real Groq key into `LLM_API_KEY`.

   | Variable | Value |
   | --- | --- |
   | `PYTHON_VERSION` | `3.12.8` |
   | `LLM_BASE_URL` | `https://api.groq.com/openai/v1` |
   | `LLM_API_KEY` | your Groq key |
   | `LLM_MODEL` | `openai/gpt-oss-120b` |
   | `LLM_TIMEOUT_SECONDS` | `20` |
   | `LLM_OVERALL_DEADLINE_SECONDS` | `45` |
   | `LLM_RESPONSE_FORMAT` | `json_schema` |
   | `LLM_REASONING_EFFORT` | `low` |
   | `LLM_MAX_TOKENS` | `1536` |
   | `LLM_RPM_LIMIT` | `30` |
   | `LLM_RPD_LIMIT` | `1000` |
   | `LLM_TPM_LIMIT` | `8000` |
   | `LLM_TPD_LIMIT` | `200000` |
   | `LLM_RATE_LIMIT_MAX_WAIT_SECONDS` | `15` |
   | `LLM_MAX_PROMPT_TOKENS` | `3500` |
   | `RECOMMENDATION_CACHE_TTL_SECONDS` | `600` |
   | `RECOMMENDATION_CACHE_MAX_ENTRIES` | `256` |
   | `CORS_ORIGINS` | `*` |
   | `CATALOG_PATH` | `data/catalog.parquet` |

   Render sets `PORT`. Leave it unset in the variable list.

5. Deploy. Render gives a URL such as `https://aurelia-api.onrender.com`.
6. Wait until the deploy is live. The health check is `GET /health`.

Check the API:

```bash
curl https://aurelia-api.onrender.com/health
curl https://aurelia-api.onrender.com/api/meta
```

`/health` should return `"status": "ok"` and `"catalog_loaded": true`. `/api/meta` should return Bengaluru localities and cuisines.

The first request after the free service sleeps can take about a minute.

If startup fails, open the Render logs. The usual cause is a missing catalog file or a budget-threshold mismatch with `data/catalog.meta.json`.

## 3. Deploy the frontend on Render

Deploy the API first so you have the service URL.

1. Open [https://dashboard.render.com/select-repo?type=static](https://dashboard.render.com/select-repo?type=static).
2. Select the same GitHub repository.
3. Render can also read `render.yaml`. Whether you use the Blueprint or the Static Site form, set:
   - name: `aurelia`
   - branch: the default branch
   - build command: `node scripts/write-frontend-config.mjs`
   - publish directory: `frontend`
4. Add these environment variables. They are available at build time:

   | Variable | Value |
   | --- | --- |
   | `SKIP_INSTALL_DEPS` | `true` |
   | `API_BASE_URL` | `https://aurelia-api.onrender.com` |

   `SKIP_INSTALL_DEPS` stops Render from installing the Python packages in `requirements.txt`. The page has no npm dependencies. Use the API HTTPS URL with no trailing slash. The build writes that URL into `frontend/static/config.js`. The page then calls `/api/meta` and `/api/recommendations` on the API service.

5. Deploy. Render gives a URL such as `https://aurelia.onrender.com`.

Open that URL. The header should show the Bengaluru catalog count, and the locality list should fill in. Choose a locality and press **Recommend**.

If you change `API_BASE_URL`, redeploy the static site. The value is written at build time.

A Blueprint created from `render.yaml` wires `API_BASE_URL` to the API service automatically.

## 4. Check the live site

1. Open the static site URL.
2. Confirm the locality dropdown is populated.
3. Submit a request, for example locality `Indiranagar`, budget up to ₹2,000, minimum rating `4.0`.
4. Confirm five cards appear, each with a catalog name, rating, cost, and explanation.

Also confirm the API accepts the static site origin:

```bash
curl -i -H "Origin: https://aurelia.onrender.com" \
  https://aurelia-api.onrender.com/api/meta
```

The response should include `access-control-allow-origin: *`.

## Free-plan limits

These hosts are free for a demo. They are not always-on production hosting.

- Render Free web services sleep after 15 minutes with no traffic and take about a minute to wake. A recommendation call can then wait up to about 45 seconds for Groq. A workspace has 750 free instance hours per month, enough for one always-awake free service.
- Render Hobby serves the static page from a CDN. Static sites stay available without a sleeping web process.
- Groq’s free tier has request and token limits. The API already queues and caches within those limits. When the quota is exhausted, the page shows a busy message.

Keep one free web service. A second always-awake free service can use up the monthly hours.

## Local run

The split deploy does not change local development.

```bash
source .venv/bin/activate
uvicorn app.main:app --reload
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Locally, `frontend/static/config.js` leaves the API base empty, so the page calls the same origin.

To preview the static-site build output locally:

```bash
API_BASE_URL=http://127.0.0.1:8000 node scripts/write-frontend-config.mjs
```

Restore the empty local value afterward if you want the FastAPI page to keep using same-origin requests:

```bash
printf '// Empty on the local FastAPI server, where the page and API share an origin.\n// Render overwrites this file at build time from API_BASE_URL.\nwindow.AURELIA_API_BASE = "";\n' > frontend/static/config.js
```

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| API deploy fails at startup | `data/catalog.parquet` is in the Git commit. Logs mention the catalog path. |
| `/health` is down | Render logs. The process must listen on `$PORT`. The first request after sleep can take about a minute. |
| Static page loads, localities do not | `API_BASE_URL` matches the API URL, then redeploy the static site. The API may still be waking up. |
| Browser console shows a CORS error | API `CORS_ORIGINS` is `*`, or it lists the exact static site origin. |
| Recommend returns 502 | `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` are set on the API service. |
| Recommend returns 503 | Groq quota is busy, or the API is still waking up. Retry after the `Retry-After` delay. |
| Page still calls the static site origin | The static build did not receive `API_BASE_URL`. Set it and redeploy. |
| Static build installs Python packages | `SKIP_INSTALL_DEPS` is `true`. |

## Files used by the hosts

| File | Used by |
| --- | --- |
| `render.yaml` | Render Blueprint for the API and static site |
| `requirements.txt` | Render Python install |
| `.python-version` | Python 3.12 |
| `scripts/write-frontend-config.mjs` | Writes the API URL into the frontend |
| `frontend/` | Files the static site publishes |
| `railway.toml` | Optional Railway start command if the API is hosted there later |

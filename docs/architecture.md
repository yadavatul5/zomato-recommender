# Architecture

AI restaurant recommendation service. Structured filters narrow the Zomato catalog, then a large language model ranks a short candidate list and writes a grounded explanation for each pick.

This document is the build contract for the system described in [problemStatement.md](./problemStatement.md).

## 1. Goals and constraints

The application must:

- Accept location, budget, cuisine, minimum rating, and free-text preferences.
- Recommend from the Hugging Face dataset [ManikaSaini/zomato-restaurant-recommendation](https://huggingface.co/datasets/ManikaSaini/zomato-restaurant-recommendation).
- Use an LLM to rank options and explain why each one fits.
- Show restaurant name, cuisine, rating, estimated cost, and the AI explanation.

Constraints that shape the design:

| Fact | Implication |
| --- | --- |
| About 51,700 rows, one `train` split, file size about 574 MB | Download once, preprocess offline, serve from a local cache. Do not hit Hugging Face on each request. |
| Geography is Bengaluru | `location` and `listed_in(city)` are localities (Banashankari, Indiranagar, and so on), not Indian cities. The location control lists those localities. A city such as Delhi is out of catalog. |
| `rate` is a string such as `4.1/5`, `NEW`, or `-` | Parse to a float at ingest. Unrated rows fail a minimum-rating filter. |
| `approx_cost(for two people)` is a string, often with commas | Parse to an integer rupee amount, then map to `low`, `medium`, or `high`. |
| `cuisines` is a comma-separated string | Split, trim, and match case-insensitively. |
| The same restaurant appears on multiple listing types | Deduplicate on name + address before search. |
| `reviews_list` can be enormous (up to about 1.3 MB per row) | Never send raw reviews to the model. Drop the column from the serving catalog. |
| The model can invent restaurants | The LLM may only choose ids from the candidate set. The server drops any other id. |

## 2. Design principle

Retrieval is deterministic. Generation is explanatory.

```text
preferences  →  hard filters  →  ranked shortlist (≤ 20)  →  LLM  →  validated top 5
```

The model does not search the catalog. It receives a compact JSON shortlist and returns a ranking plus explanations. Numeric fields shown in the UI (rating, cost, cuisine, name) come from the catalog, not from model text.

## 3. System context

```mermaid
flowchart LR
    User[User] --> Web[Web UI]
    Web --> API[Recommendation API]
    API --> Catalog[In-memory catalog]
    API --> LLM[LLM provider]
    Ingest[Ingestion job] --> Cache[(Parquet cache)]
    Cache --> Catalog
    HF[Hugging Face dataset] --> Ingest
```

Runtime pieces:

- **Web UI** collects preferences and renders recommendation cards.
- **Recommendation API** validates input, filters the catalog, calls the model, and returns a stable response.
- **Catalog** is the preprocessed restaurant table held in process memory.
- **LLM provider** is Groq, called through its OpenAI-compatible chat API (`https://api.groq.com/openai/v1`). The model is `openai/gpt-oss-120b`. The base URL and model name come from environment variables, so any OpenAI-compatible provider still works.
- **Ingestion job** runs when the cache is missing or stale. It is not on the request path.

## 4. Runtime stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.12 | Dataset tooling and the API live in one process. |
| API | FastAPI | Typed request and response models, one service for UI and JSON. |
| Tabular cache | Parquet via Polars | Fast load of the cleaned table. The raw 574 MB dump is not what the server reads. |
| HTTP server | Uvicorn | Local development and a single-process deploy. |
| UI | Server-rendered pages plus a small amount of client script | One deployable app. The form posts to the API and renders cards. No separate frontend build is required for the first version. |
| LLM | Groq (`openai/gpt-oss-120b`) via OpenAI-compatible Chat Completions, JSON schema or JSON object response | Swap providers without changing retrieval. Structured output keeps ranking parseable. The response format is configurable because not every Groq model supports strict JSON schema. |
| Config | Environment variables, `.env` locally | Dataset id, cache path, budget thresholds, model name, and API key stay out of code. |

No database. The catalog is static for a given dataset revision, and there is no user account or saved history in this version.

## 5. Logical components

```text
app/
  main.py                 # app startup: load catalog, mount routes
  config.py               # settings
  api/
    recommendations.py    # POST /api/recommendations
    meta.py               # GET /api/meta
  catalog/
    ingest.py             # Hugging Face → canonical rows → Parquet
    store.py              # load Parquet, expose filter + lookup
    schema.py             # canonical restaurant model
  recommend/
    filters.py            # hard filters and relaxation
    shortlist.py          # score and cap candidates
    prompt.py             # system + user prompt
    llm.py                # provider client, timeout, retries
    guard.py              # check numbers in model text against the catalog
    service.py            # orchestrate filter → prompt → guard → validate
  web/
    templates/            # form and results
    static/
```

### 5.1 Ingestion

`catalog/ingest.py` runs as `python -m app.catalog.ingest`.

1. Load `ManikaSaini/zomato-restaurant-recommendation`, split `train`, with an optional pinned `revision`.
2. Keep only the columns the product uses. Discard `url`, `phone`, `reviews_list`, `menu_item`, and `dish_liked` from the serving file. `dish_liked` is short enough to keep as optional flavor text (truncate to 120 characters) because it helps explanations. Reviews and menus do not.
3. Normalize each row into the canonical record in section 6.
4. Drop rows with no name.
5. Deduplicate on lowercase `name` + `address`, keeping the row with the highest `votes`.
6. Write `data/catalog.parquet` and `data/catalog.meta.json` (row count, source revision, build time, distinct locations and cuisines).

The API refuses to start if the Parquet file is missing, and prints the ingest command.

### 5.2 Catalog store

On startup, load the Parquet file into a Polars DataFrame and build:

- A string id (`r` + zero-padded row index) stored on each row.
- Sorted unique localities for the location dropdown.
- Sorted unique cuisine tokens for suggestions.
- An in-memory map from id to row for the response assembler.

Filtering stays in Polars. At this size a full scan is well under an interactive budget. An inverted index is unnecessary.

### 5.3 Filter and shortlist

Hard filters, all optional except that at least one of location or cuisine must be set so a query cannot ask the model to rank the whole city:

| Preference | Rule |
| --- | --- |
| Location | Case-insensitive equality on `location`, with a fallback to `listed_in_city` when `location` is empty. |
| Cuisine | A restaurant matches if any cuisine token equals the requested cuisine, or contains it as a whole token. `Chinese` matches `North Indian, Chinese`. It does not match a token merely because of a shared substring such as `and`. |
| Minimum rating | `rating >= minimum`. Rows with a null rating are excluded. |
| Budget | `budget_band` equals the requested band. See thresholds below. |
| Additional text | Not a hard filter. Passed to the model as a soft preference. |

Budget bands use `cost_for_two` in INR. Thresholds live in config so they can change without a code edit:

| Band | Default range |
| --- | --- |
| `low` | under 500 |
| `medium` | 500–1,499 |
| `high` | 1,500 and above |

Rows with a null cost are excluded when the user sets a budget. They remain eligible when budget is omitted.

If the hard filter returns fewer than 5 rows, relax in this order and record each step in the response:

1. Allow the adjacent budget band (`low` also accepts `medium`, `high` also accepts `medium`, `medium` accepts both).
2. Treat cuisine as a substring match on the joined cuisine string.
3. Stop. Do not drop location or minimum rating. If the set is still empty, return an empty result with a reason. Do not call the model.

Shortlist scoring, applied after filters:

```text
score = rating * log(1 + votes)
```

Sort descending and keep at most 20. Ties break on `votes`, then name. This favors places that are both highly rated and widely reviewed, and it keeps the prompt small.

### 5.4 Prompt and model

One chat call per request. Temperature 0.2. A timeout of 20 seconds. One retry on HTTP 429 or 5xx.

System instructions:

- Recommend only from the supplied restaurants.
- Return JSON matching the schema below.
- Rank for the user's soft preferences, using only fields present in the candidate objects.
- Each explanation is two or three sentences and must cite concrete fields (cuisine, cost, rating, locality, rest type, online order, table booking, liked dishes).
- Do not invent awards, opening hours, or dishes that are not in the payload.
- Quote numbers (rating, votes, cost for two) exactly as they appear in the payload. Do not round, convert, or estimate them. The service rejects any explanation that contains a number it cannot find in that restaurant's own data (see 5.6).
- Include a short summary of the set.

Candidate payload per restaurant (only these keys):

```json
{
  "id": "r00042",
  "name": "Jalsa",
  "location": "Banashankari",
  "cuisines": ["North Indian", "Mughlai", "Chinese"],
  "rating": 4.1,
  "votes": 775,
  "cost_for_two": 800,
  "budget_band": "medium",
  "rest_type": "Casual Dining",
  "online_order": true,
  "book_table": true,
  "listed_in_type": "Buffet",
  "dishes_liked": "Pasta, Lunch Buffet, Dum Biryani"
}
```

Required model JSON:

```json
{
  "summary": "string",
  "rankings": [
    {
      "id": "r00042",
      "explanation": "string"
    }
  ]
}
```

The service asks for the top 5 ids, best first. `recommend/llm.py` parses the JSON. If parsing fails, it retries once with a repair prompt that includes the validation error. A second failure returns HTTP 502 with a message that recommendations are temporarily unavailable. The UI does not show an unfiltered dump in that case, because the product promise is an explained ranking.

### 5.5 Response assembly

`recommend/service.py`:

1. Intersect returned ids with the shortlist. Unknown ids are discarded.
2. Run the number guard (section 5.6) on each remaining explanation and on the summary. An explanation that fails keeps its rank but its text is replaced by the template, marked `explanation_source: "fallback"`.
3. Preserve the model's order. If fewer than 5 valid ids come back, append the next shortlist rows that were not chosen, marked `explanation_source: "fallback"`, with a template explanation built from rating, cuisine, cost, and location. The card still shows an explanation, and the client can tell it was not model-written.
4. Hydrate display fields from the catalog row so the model cannot overwrite name, rating, or cost.
5. Attach `filters_applied`, `relaxations`, and `explanations_replaced` (how many explanations the guard replaced) for the UI.

### 5.6 Number guard

The card fields always come from the catalog, but the explanation is free text. Without a check, a card could show `4.1` next to an explanation saying "rated 4.9". `recommend/guard.py` closes that gap. Facts shown to the user come from the catalog, including the facts inside the prose.

**Rule:** every number in an explanation must appear in that restaurant's own data. If any number does not, the explanation is rejected.

How numbers are found:

- Match digit sequences with optional commas and a decimal part (`800`, `1,200`, `4.1`). A leading `₹` or `Rs.` is ignored. Compare numerically, so `4.10` equals `4.1` and `4` equals `4.0`.
- Words are not checked ("four stars"). This is a known limit. The system prompt asks the model to use digits.

Numbers an explanation may contain:

| Allowed number | Source |
| --- | --- |
| Rating | That restaurant's `rating` |
| Votes | That restaurant's `votes` |
| Cost for two | That restaurant's `cost_for_two` |
| Digits inside that restaurant's text fields | `name`, `location`, `rest_type`, `listed_in_type`, `dishes_liked` (so "Koramangala 5th Block" does not trigger a false rejection) |
| Number of cuisines | `len(cuisines)` |
| The rating scale | `5` (as in "4.1/5") |
| Budget band edges | `BUDGET_LOW_MAX`, `BUDGET_MEDIUM_MAX`, and their `+1` forms, so "under ₹500" passes |

A number that belongs to a *different* restaurant in the shortlist is rejected. That is the common failure when a model mixes up two candidates.

The guard is strict on purpose. "About 4" for a 4.1 rating is rejected, and so is a rounded cost. A false rejection costs only a plainer sentence. A missed mismatch costs a wrong fact on screen, so the guard errs toward rejecting.

The summary is checked with a wider set: the count of returned places, `candidate_count`, the requested `min_rating`, the requested `limit`, the budget band edges, `5`, and any number allowed for a returned restaurant. A summary that fails is replaced by a template summary built from the applied filters.

The template explanation is built only from catalog values, so it always passes the guard. Replacement never loops and never makes a second model call. Each replacement is logged with the request id, the restaurant id, and the offending number. The text of the rejected explanation is not logged.

## 6. Canonical restaurant

| Field | Type | Source | Notes |
| --- | --- | --- | --- |
| `id` | string | assigned at ingest | Stable for a cache build. |
| `name` | string | `name` | Trimmed. |
| `address` | string | `address` | Dedup key. Shown only if the UI expands a card. |
| `location` | string | `location` | Primary locality. |
| `listed_in_city` | string | `listed_in(city)` | Fallback locality. |
| `cuisines` | string[] | `cuisines` | Split on commas. Empty array if missing. |
| `rating` | float or null | `rate` | Strip `/5`. `NEW`, `-`, and blank become null. |
| `votes` | int | `votes` | Default 0. |
| `cost_for_two` | int or null | `approx_cost(for two people)` | Remove commas. Unparseable becomes null. |
| `budget_band` | `low` \| `medium` \| `high` \| null | derived | Null when cost is null. |
| `rest_type` | string or null | `rest_type` | Example: Casual Dining, Quick Bites. |
| `online_order` | bool | `online_order` | `Yes` → true. |
| `book_table` | bool | `book_table` | `Yes` → true. |
| `listed_in_type` | string | `listed_in(type)` | Buffet, Cafes, Delivery, Desserts, Dine-out, Drinks & nightlife, Pubs and bars. |
| `dishes_liked` | string or null | `dish_liked` | Truncated. Omitted from the prompt when null. |

## 7. API

Base path `/api`. JSON in and out. No auth in this version. The app is a single-user local tool.

### `GET /api/meta`

Drives the form so users pick values that exist.

```json
{
  "city": "Bengaluru",
  "locations": ["Banashankari", "Indiranagar"],
  "cuisines": ["Chinese", "Italian", "North Indian"],
  "budget_bands": [
    { "id": "low", "label": "Under ₹500 for two" },
    { "id": "medium", "label": "₹500–₹1,499 for two" },
    { "id": "high", "label": "₹1,500 and above for two" }
  ],
  "rating_min": 0,
  "rating_max": 5,
  "catalog_rows": 12000
}
```

`catalog_rows` is the deduplicated count.

### `POST /api/recommendations`

Request:

```json
{
  "location": "Banashankari",
  "budget": "medium",
  "cuisine": "Chinese",
  "min_rating": 4.0,
  "additional_preferences": "family-friendly, not too loud",
  "limit": 5
}
```

Validation:

- `location`, `budget`, `cuisine`, and `additional_preferences` may be omitted or empty.
- At least one of `location` or `cuisine` is required.
- `budget` is `low`, `medium`, or `high`.
- `min_rating` is a number from 0 to 5. Default 0, which still excludes null ratings only when the client sends a value above 0. Default 0 includes unrated rows.
- `additional_preferences` is at most 500 characters.
- `limit` is 1–5. Default 5.

Response `200`:

```json
{
  "summary": "A few casual dining spots in Banashankari with Chinese on the menu and a cost for two in the medium band.",
  "recommendations": [
    {
      "id": "r00042",
      "name": "Jalsa",
      "location": "Banashankari",
      "cuisines": ["North Indian", "Mughlai", "Chinese"],
      "rating": 4.1,
      "votes": 775,
      "cost_for_two": 800,
      "budget_band": "medium",
      "explanation": "Jalsa matches Chinese alongside North Indian, sits in the medium band at about ₹800 for two, and is rated 4.1 from 775 votes. Table booking is available if you want a planned family meal.",
      "explanation_source": "model"
    }
  ],
  "meta": {
    "candidate_count": 18,
    "filters_applied": {
      "location": "Banashankari",
      "budget": "medium",
      "cuisine": "Chinese",
      "min_rating": 4.0
    },
    "relaxations": [],
    "explanations_replaced": 0
  }
}
```

Empty catalog match is `200` with `recommendations: []`, `summary` explaining the empty set, and `meta.reason` set to `no_matches`. That is not an error.

Errors:

| Status | When |
| --- | --- |
| 422 | Body fails validation. |
| 503 | Catalog failed to load. |
| 502 | Model call failed after retry, or the response was not valid JSON twice. |

### `GET /health`

Returns `{ "status": "ok", "catalog_loaded": true }`.

## 8. Request sequence

```mermaid
sequenceDiagram
    participant UI
    participant API
    participant Catalog
    participant LLM

    UI->>API: POST /api/recommendations
    API->>API: Validate preferences
    API->>Catalog: Hard filter
    alt Fewer than 5 rows
        API->>Catalog: Relax budget, then cuisine
    end
    alt Still empty
        API-->>UI: 200, empty recommendations
    else Candidates exist
        API->>API: Score and cap at 20
        API->>LLM: System prompt + candidates + preferences
        LLM-->>API: JSON rankings
        API->>API: Drop unknown ids, run number guard, hydrate from catalog
        API-->>UI: 200, top recommendations
    end
```

## 9. User interface

One page.

**Form**

- Location: select populated from `/api/meta`, plus an empty "Any locality" option.
- Budget: three choices, plus "Any".
- Cuisine: text input with a datalist of known cuisines.
- Minimum rating: slider or select from 0 to 5 in 0.5 steps. Default 4.0, which matches how people usually ask for a recommendation. The API default stays 0 so programmatic callers must opt in.
- Additional preferences: optional textarea. Placeholder examples: "family-friendly", "quick service", "quiet dinner".
- Submit: "Recommend". Disable the button and show a progress state while the request runs.

**Results**

- Summary paragraph at the top.
- A note when relaxations ran ("Showing nearby budgets because the exact band had few matches").
- Cards, in rank order, each with name, locality, cuisine list, rating (or "No rating"), cost for two, budget band, and the explanation.
- Empty state that names which filters removed every row and suggests clearing budget or cuisine.

The page is usable on a narrow viewport: the form stacks vertically, and cards are full width.

## 10. Configuration

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATASET_ID` | no | Default `ManikaSaini/zomato-restaurant-recommendation`. |
| `DATASET_REVISION` | no | Pin a Hugging Face revision for a repeatable cache. |
| `CATALOG_PATH` | no | Default `data/catalog.parquet`. |
| `BUDGET_LOW_MAX` | no | Default `499`. |
| `BUDGET_MEDIUM_MAX` | no | Default `1499`. |
| `LLM_BASE_URL` | yes, for recommend | OpenAI-compatible base URL. For Groq: `https://api.groq.com/openai/v1`. |
| `LLM_API_KEY` | yes, for recommend | Sent as a bearer token. Never logged. |
| `LLM_MODEL` | yes, for recommend | Model name. For Groq: `openai/gpt-oss-120b`. |
| `LLM_TIMEOUT_SECONDS` | no | Default `20`. |
| `LLM_OVERALL_DEADLINE_SECONDS` | no | Default `45`. Cap for the whole LLM stage, including retry and repair. |
| `LLM_RESPONSE_FORMAT` | no | `json_schema` (default), `json_object`, or `none`. Use `json_object` for models without strict JSON-schema support. |
| `LLM_REASONING_EFFORT` | no | Passed through as `reasoning_effort` when set (for example `low`). |
| `LLM_MAX_TOKENS` | no | Default `1536`. Reasoning models spend tokens before the JSON; the provider charges `prompt + max_tokens` against the per-minute budget up front. |
| `LLM_RPM_LIMIT` / `LLM_RPD_LIMIT` / `LLM_TPM_LIMIT` / `LLM_TPD_LIMIT` | no | Client-side quota guard; defaults `30` / `1000` / `8000` / `200000` (Groq `openai/gpt-oss-120b`). `0` disables. |
| `LLM_RATE_LIMIT_MAX_WAIT_SECONDS` | no | Default `15`. Longest a call queues for quota before failing with HTTP `503` + `Retry-After`. |
| `LLM_MAX_PROMPT_TOKENS` | no | Default `3500`. Lowest-scored candidates are dropped until the prompt fits. |
| `RECOMMENDATION_CACHE_TTL_SECONDS` / `RECOMMENDATION_CACHE_MAX_ENTRIES` | no | Defaults `600` / `256`. Identical requests skip the LLM. `0` TTL disables. |
| `SHORTLIST_SIZE` | no | Default `20`. |
| `RESULT_LIMIT` | no | Default `5`. |

`/api/meta` and the form work without LLM settings. `POST /api/recommendations` returns 502 if those settings are missing.

## 11. Failure and abuse limits

- Candidate JSON is the only restaurant knowledge in the prompt. The system prompt forbids outside knowledge for facts.
- Log request ids, filter counts, latency, and model errors. Do not log the API key or the full prompt if it echoes user text in production logs. A truncated preference string is enough.
- Cap `additional_preferences` at 500 characters so the field cannot be used to stuff the prompt.
- One in-flight recommendation per browser tab is a UI concern. The server does not queue. A slow model is cut off at the timeout.
- Catalog load is read-only after startup. Re-running ingest requires a process restart, which avoids serving a half-written Parquet file.

## 12. Testing

| Test | What it locks |
| --- | --- |
| Ingest fixtures | Rating parser (`4.1/5`, `NEW`, `-`), cost parser (`1,200`), cuisine split, dedup keeps the higher-vote row, reviews column absent from Parquet. |
| Filters | Locality, cuisine token match, rating nulls, budget edges at 499, 500, 1499, and 1500. |
| Relaxation | Adjacent budget only, then cuisine substring. Location is never removed. |
| Number guard | Accepts the restaurant's own rating, votes, cost, and digits in its name or locality. Rejects a wrong number, a rounded number, and a number from another candidate. Template text always passes. |
| Service with a fake LLM | Unknown ids dropped. A rejected explanation is replaced and keeps its rank. Fallback cards fill to the limit. Empty filter skips the client. |
| API | 422 on an empty location and cuisine. 200 empty body when nothing matches. |

The fake LLM is an in-memory function. Tests do not call Hugging Face or a paid model.

## 13. Build order

1. Canonical schema, ingest, and Parquet cache.
2. Catalog load plus `/api/meta`.
3. Filters, shortlist, and unit tests.
4. LLM client, prompt, and service validation.
5. `POST /api/recommendations`.
6. The single web page wired to both endpoints.
7. Run ingest against the real dataset and manually check one locality and cuisine pair in the browser.

## 14. Out of scope

- Accounts, saved lists, and booking or ordering.
- Live Zomato data, photos, or maps.
- Multi-city search. This dataset does not contain it.
- Vector search or embeddings. The catalog is structured and the filters are exact.
- Sending reviews or full menus to the model.

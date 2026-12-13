# Implementation Plan

Phase-wise build plan for the AI-powered restaurant recommendation service defined in [problemStatement.md](./problemStatement.md) and specified in [architecture.md](./architecture.md).

Each phase leaves the repository in a runnable, tested state before the next phase begins.

## Phase Overview

| Phase | Focus | Primary Outputs | Depends On |
| --- | --- | --- | --- |
| 0 | Project setup & configuration | `pyproject.toml`, `.env.example`, `app/config.py` | — |
| 1 | Canonical schema & offline ingestion | `app/catalog/schema.py`, `app/catalog/ingest.py`, Parquet cache | Phase 0 |
| 2 | Catalog store, app bootstrap, & metadata API | `app/catalog/store.py`, `app/main.py`, `GET /api/meta`, `GET /health` | Phase 1 |
| 3 | Filtering, relaxation, & shortlist scoring | `app/recommend/filters.py`, `app/recommend/shortlist.py` | Phase 2 |
| 4 | Prompting, LLM client, number guard, & recommendation service | `app/recommend/prompt.py`, `app/recommend/llm.py`, `app/recommend/guard.py`, `app/recommend/service.py` | Phase 3 |
| 5 | Recommendation API endpoint | `app/api/recommendations.py`, error & logging wiring | Phase 4 |
| 6 | Server-rendered web UI | `app/web/templates/`, `app/web/static/`, `GET /` | Phase 2, Phase 5 |
| 7 | Real-dataset ingestion & end-to-end verification | Populated `data/catalog.parquet`, live browser & API checks | Phase 1–6 |

---

## Phase 0 — Project Setup & Configuration

**Goal:** Create the Python 3.12 project skeleton, dependency manifest, and typed environment configuration so every later module shares one settings contract.

### Deliverables

- `pyproject.toml`
  - Target Python `>=3.12`.
  - Runtime dependencies: `fastapi`, `uvicorn[standard]`, `polars`, `datasets`, `pydantic`, `pydantic-settings`, `httpx`, `jinja2`.
  - Dev dependencies: `pytest`, `pytest-asyncio`, `ruff`.
- `.env.example` documenting all variables from Section 10 of `architecture.md`:
  - `DATASET_ID` (default `ManikaSaini/zomato-restaurant-recommendation`)
  - `DATASET_REVISION` (optional)
  - `CATALOG_PATH` (default `data/catalog.parquet`)
  - `BUDGET_LOW_MAX` (default `499`)
  - `BUDGET_MEDIUM_MAX` (default `1499`)
  - `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (optional at boot; required at recommendation time). The LLM provider is **Groq** (OpenAI-compatible endpoint `https://api.groq.com/openai/v1`) with model `openai/gpt-oss-120b`.
  - `LLM_TIMEOUT_SECONDS` (default `20`)
  - `LLM_OVERALL_DEADLINE_SECONDS` (default `45`; cap for the whole LLM stage including retry and repair)
  - `LLM_RESPONSE_FORMAT` (`json_schema` default, `json_object`, or `none`; use `json_object` for models without strict JSON-schema support)
  - `LLM_REASONING_EFFORT` (optional; passed through as `reasoning_effort`, e.g. `low` for `openai/gpt-oss-120b`)
  - `LLM_MAX_TOKENS` (default `1536`; reasoning models spend tokens on thinking before the JSON, but Groq charges `prompt + max_tokens` against the 8K TPM budget up front, so keep it modest)
  - Quota guard for Groq `openai/gpt-oss-120b` (`0` disables a limit): `LLM_RPM_LIMIT=30`, `LLM_RPD_LIMIT=1000`, `LLM_TPM_LIMIT=8000`, `LLM_TPD_LIMIT=200000`, `LLM_RATE_LIMIT_MAX_WAIT_SECONDS=15`, `LLM_MAX_PROMPT_TOKENS=3500`, `RECOMMENDATION_CACHE_TTL_SECONDS=600`, `RECOMMENDATION_CACHE_MAX_ENTRIES=256`. Settings validation requires `LLM_MAX_PROMPT_TOKENS + LLM_MAX_TOKENS <= LLM_TPM_LIMIT`.
  - `SHORTLIST_SIZE` (default `20`)
  - `RESULT_LIMIT` (default `5`)
- `.gitignore` excluding `.env`, `data/`, `.venv/`, `__pycache__/`, and `.pytest_cache/`.
- `app/config.py`
  - `Settings(BaseSettings)` loading from environment and `.env`.
  - `LLM_API_KEY` stored as `SecretStr | None` so accidental `repr()` or logging never prints the token.
  - Helper property `llm_configured -> bool` checking that `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL` are non-empty.
  - Validation ensuring `0 < BUDGET_LOW_MAX < BUDGET_MEDIUM_MAX`.
- Directory layout matching Section 5 of `architecture.md`:
  - `app/api/`, `app/catalog/`, `app/recommend/`, `app/web/templates/`, `app/web/static/`, `tests/`.

### Verification

- `pytest` runs cleanly with a config unit test (`tests/test_config.py`) verifying defaults, `.env` override, threshold validation, and secret redaction.

---

## Phase 1 — Canonical Schema & Offline Data Ingestion

**Goal:** Convert the raw Hugging Face Zomato dataset (~51,700 rows, ~574 MB) into a compact, deduplicated, canonical Parquet catalog and metadata summary.

### Deliverables

- `app/catalog/schema.py`
  - `BudgetBand` literal/enum (`"low" | "medium" | "high"`).
  - `Restaurant` Pydantic model matching Section 6 of `architecture.md`:
    - `id: str`
    - `name: str`
    - `address: str`
    - `location: str`
    - `listed_in_city: str`
    - `cuisines: list[str]`
    - `rating: float | None`
    - `votes: int`
    - `cost_for_two: int | None`
    - `budget_band: BudgetBand | None`
    - `rest_type: str | None`
    - `online_order: bool`
    - `book_table: bool`
    - `listed_in_type: str`
    - `dishes_liked: str | None`
  - `CatalogMeta` model (`row_count`, `source_dataset`, `source_revision`, `built_at`, `locations`, `cuisines`).
- `app/catalog/ingest.py` (runnable via `python -m app.catalog.ingest`)
  - Pure transformation functions separated from Hugging Face I/O so unit tests run offline on fixture rows:
    - `parse_rating(raw) -> float | None`: strip whitespace and `/5`; map `NEW`, `-`, empty, and out-of-range values to `None`.
    - `parse_cost(raw) -> int | None`: strip commas/whitespace; unparseable or non-positive values become `None`.
    - `derive_budget_band(cost, low_max, medium_max) -> BudgetBand | None`: `None` when cost is `None`; `low` for `<= low_max`, `medium` for `low_max + 1 .. medium_max`, `high` for `> medium_max`.
    - `parse_cuisines(raw) -> list[str]`: split on commas, trim, drop empties, preserve order while removing duplicates case-insensitively.
    - `parse_bool(raw) -> bool`: case-insensitive `"yes"` -> `True`, else `False`.
    - `truncate_dishes(raw, max_len=120) -> str | None`: normalize whitespace, truncate to 120 chars, `None` if empty.
  - Pipeline steps:
    1. Load `DATASET_ID` split `train` via `datasets.load_dataset` with optional `revision`.
    2. Select only needed columns; drop `url`, `phone`, `reviews_list`, and `menu_item`. Keep `dish_liked` truncated to 120 chars as `dishes_liked`.
    3. Normalize all rows and drop rows with blank `name`.
    4. Deduplicate on `(name.lower().strip(), address.lower().strip())`, keeping the row with the highest `votes` (deterministic tie-break on `rating` desc, then original order).
    5. Assign stable zero-padded ids (`r00001`, `r00002`, ...) after deterministic sorting.
    6. Write atomically (temp file + rename) to `CATALOG_PATH` (`data/catalog.parquet`) and sibling `data/catalog.meta.json`.

### Verification

- `tests/test_ingest.py` using synthetic raw Zomato rows:
  - Rating parsing (`"4.1/5"`, `"4.1 /5"`, `"NEW"`, `"-"`, `None`, `""`).
  - Cost parsing (`"800"`, `"1,200"`, `None`, `"N/A"`) and budget band boundaries (`499`, `500`, `1499`, `1500`).
  - Cuisine splitting and trimming.
  - Deduplication retains the higher-`votes` row for duplicate `(name, address)`.
  - Output Parquet contains all canonical columns and does **not** contain `reviews_list`, `menu_item`, `url`, or `phone`.
  - `dishes_liked` is truncated to `<= 120` characters.

---

## Phase 2 — In-Memory Catalog Store, App Bootstrap, & Metadata API

**Goal:** Load the Parquet cache at FastAPI startup and serve `/health` and `/api/meta` without requiring LLM credentials.

### Deliverables

- `app/catalog/store.py`
  - `CatalogStore.from_parquet(path: Path) -> CatalogStore`
  - Holds:
    - `df: pl.DataFrame` for fast Polars filtering.
    - `by_id: dict[str, Restaurant]` for O(1) response hydration.
    - `locations: list[str]` — sorted unique non-empty localities (using `location`, falling back to `listed_in_city` when `location` is empty).
    - `cuisines: list[str]` — sorted unique cuisine tokens across the catalog.
    - `row_count: int`.
  - Raises a clear `CatalogMissingError` with the exact `python -m app.catalog.ingest` instruction if the Parquet file does not exist.
- `app/main.py`
  - FastAPI application with `lifespan` context manager that loads `CatalogStore` into `app.state.catalog` and `Settings` into `app.state.settings`.
  - Refuses to start with a clear error message if `CATALOG_PATH` is missing.
  - Registers `GET /health` -> `{"status": "ok", "catalog_loaded": true}`.
  - Mounts API routers under `/api` and static files under `/static`.
- `app/api/meta.py`
  - `GET /api/meta` returning:
    - `city`: `"Bengaluru"`
    - `locations`: `store.locations`
    - `cuisines`: `store.cuisines`
    - `budget_bands`: dynamic labels built from `BUDGET_LOW_MAX` and `BUDGET_MEDIUM_MAX` (`Under ₹500 for two`, `₹500–₹1,499 for two`, `₹1,500 and above for two`)
    - `rating_min`: `0`
    - `rating_max`: `5`
    - `catalog_rows`: `store.row_count`

### Verification

- `tests/test_store.py`: loading a test Parquet file builds `by_id`, sorted `locations`, and sorted `cuisines`; missing Parquet raises `CatalogMissingError`.
- `tests/test_meta_api.py`: `GET /health` returns 200; `GET /api/meta` works with no LLM env vars set and matches the JSON contract in Section 7 of `architecture.md`.

---

## Phase 3 — Deterministic Filtering, Relaxation, & Shortlist Scoring

**Goal:** Implement the exact retrieval, progressive relaxation, and candidate ranking rules before introducing the LLM.

### Deliverables

- `app/recommend/filters.py`
  - `FilterPreferences` dataclass/model (`location`, `budget`, `cuisine`, `min_rating`).
  - `FilterResult` (`candidates: pl.DataFrame`, `relaxations: list[str]`).
  - Hard-filter rules (in Polars):
    - **Location:** case-insensitive exact match on `location`; if `location` is empty/null on a row, compare against `listed_in_city`.
    - **Cuisine (strict):** case-insensitive whole-token match — a restaurant matches if any element in `cuisines` equals the requested cuisine, or contains the requested cuisine as a whole word/token (so `"Chinese"` matches `"North Indian, Chinese"`, while `"and"` does not match `"Andhra"`).
    - **Minimum rating:** when `min_rating > 0`, require `rating >= min_rating` (excluding null ratings). When `min_rating == 0`, include null ratings.
    - **Budget:** when set, require `budget_band == budget` (excluding null costs). When omitted, null costs remain eligible.
  - Relaxation logic when strict filter returns `< 5` rows (applied in order, stopping as soon as `>= 5` rows are found, recording each step that widened the candidate set):
    1. **Adjacent budget** (only if `budget` was specified):
       - `low` -> `{"low", "medium"}`
       - `high` -> `{"high", "medium"}`
       - `medium` -> `{"low", "medium", "high"}`
       - Record relaxation code, e.g. `"budget_adjacent"`.
    2. **Cuisine substring** (only if `cuisine` was specified):
       - Case-insensitive substring match against the joined cuisine string.
       - Record relaxation code, e.g. `"cuisine_substring"`.
    3. **Stop:** never relax `location` or `min_rating`.
- `app/recommend/shortlist.py`
  - `build_shortlist(df: pl.DataFrame, store: CatalogStore, size: int) -> list[Restaurant]`
  - Compute `score = (rating if rating is not None else 0.0) * log(1 + votes)` (using natural log `ln(1 + votes)`).
  - Sort by `score` descending, tie-break by `votes` descending, then `name` ascending.
  - Cap at `size` (`SHORTLIST_SIZE`, default `20`) and return hydrated `Restaurant` records.

### Verification

- `tests/test_filters.py`:
  - Locality match + fallback to `listed_in_city`.
  - Whole-token cuisine match vs non-matching partial word (`"and"` must not match `"Andhra"`).
  - Rating filter excludes nulls when `min_rating > 0` and includes nulls when `min_rating == 0`.
  - Budget band boundary checks at `499`, `500`, `1499`, `1500`, and null cost behavior.
  - Relaxation sequence: triggers adjacent budget first, then cuisine substring only if still `< 5`, and never drops location or minimum rating.
- `tests/test_shortlist.py`:
  - Scoring formula ordering, tie-breaking on `votes` then `name`, and capping at 20.

---

## Phase 4 — Prompting, LLM Client, & Recommendation Service

**Goal:** Connect the shortlisted candidates to **Groq** (OpenAI-compatible Chat Completions; `openai/gpt-oss-120b`) with strict grounding, structured JSON parsing, retry/repair logic, a number guard that rejects explanations quoting facts not in the catalog, and deterministic fallback hydration.

### Deliverables

- `app/recommend/models.py`
  - `RecommendationRequest`, `RecommendationItem`, `RecommendationMeta`, and `RecommendationResponse` Pydantic models (specified in Phase 5). They live here so the service does not import from the API layer; `app/api/recommendations.py` imports and re-exports them.
- `app/recommend/prompt.py`
  - `serialize_candidate(r: Restaurant) -> dict`: emits only the 13 allowed keys from Section 5.4 of `architecture.md`, omitting `dishes_liked` when `None`.
  - `build_messages(preferences, candidates, limit) -> list[dict]`:
    - System prompt enforcing: choose only from supplied `id`s, rank for user preferences (including `additional_preferences`), return JSON matching schema, write 2–3 grounded sentences citing concrete payload fields, never invent awards/hours/dishes, quote rating/votes/cost exactly as given (no rounding or estimating), include a concise `summary`.
    - User prompt containing structured user preferences and the compact JSON shortlist.
  - `LLMRecommendationOutput` Pydantic model (`summary: str`, `rankings: list[LLMRankingItem]`) and corresponding JSON Schema for `response_format`.
- `app/recommend/llm.py`
  - `LLMClient` protocol with `async def rank(self, messages, response_schema) -> LLMRecommendationOutput` so tests can inject an in-memory fake.
  - `OpenAICompatibleLLMClient` using `httpx.AsyncClient` (accepts an injected client for tests), targeting Groq (`LLM_BASE_URL=https://api.groq.com/openai/v1`, model `openai/gpt-oss-120b`):
    - Normalizes the base URL so the request goes to exactly one `.../chat/completions` path.
    - Sends bearer token from `LLM_API_KEY`, `model=LLM_MODEL`, `temperature=0.2`, `max_tokens=LLM_MAX_TOKENS`, `timeout=LLM_TIMEOUT_SECONDS`, optional `reasoning_effort=LLM_REASONING_EFFORT`, and `response_format` chosen by `LLM_RESPONSE_FORMAT`: strict `json_schema` (gpt-oss), `{"type": "json_object"}`, or none (prompt-only JSON).
    - Retries once (shared by the initial call and the repair call) on HTTP `429` (honouring `Retry-After` up to 3 seconds), `5xx`, or transient network/timeout errors. Other `4xx` responses (`400`, `401`, `403`, `404`) fail immediately without retry; a `400` naming `response_format` yields a hint to set `LLM_RESPONSE_FORMAT=json_object`.
    - Wraps the whole LLM stage in `LLM_OVERALL_DEADLINE_SECONDS`; exceeding it raises `LLMUpstreamError`.
    - Tolerant parsing: strips `<think>...</think>` blocks (reasoning output), markdown fences, and surrounding prose, then validates into `LLMRecommendationOutput`. `finish_reason="length"`, empty `choices`, or `null` content count as invalid output. On invalid JSON or schema validation error, sends one repair follow-up message containing the validation error; on a second failure, raises `LLMUpstreamError`. A content-filter/refusal finish raises `LLMUpstreamError` directly.
    - Raises `LLMConfigError` (no network call) if required LLM env vars are unset or the base URL is not a valid `http(s)` URL.
    - Never puts the API key or response bodies in exception messages or logs.
- `app/recommend/guard.py` (implements Section 5.6 of `architecture.md`)
  - `extract_numbers(text: str) -> list[float]`: match digit sequences with optional commas and decimals; ignore a leading `₹` or `Rs.`; return numeric values so `4.10 == 4.1` and `1,200 == 1200`.
  - `allowed_numbers(r: Restaurant, settings: Settings) -> set[float]`: that restaurant's `rating`, `votes`, `cost_for_two`, `len(cuisines)`, the scale `5`, the budget band edges (`BUDGET_LOW_MAX`, `BUDGET_MEDIUM_MAX` and their `+1` forms), and every number found in its `name`, `location`, `rest_type`, `listed_in_type`, and `dishes_liked`. Numbers belonging to any other restaurant are not included.
  - `explanation_is_grounded(text: str, r: Restaurant, settings: Settings) -> tuple[bool, float | None]`: `True` when every extracted number is allowed; otherwise `False` plus the first offending number (for logging).
  - `summary_is_grounded(text, returned: list[Restaurant], candidate_count, req, settings) -> bool`: allowed set is the count of returned places, `candidate_count`, requested `min_rating` and `limit`, the band edges, `5`, and the union of numbers allowed for the returned restaurants.
  - `template_explanation(r: Restaurant) -> str` and `template_summary(req, relaxations, count) -> str`: built only from catalog values; omit missing facts (never print `None`, `nan`, or `₹None`) and pass the guard by construction.
  - Words such as "four stars" are not checked (documented limit).
- `app/recommend/service.py`
  - `RecommendationService(store: CatalogStore, llm: LLMClient | None, settings: Settings)`
  - `async def recommend(self, req: RecommendationRequest) -> RecommendationResponse`:
    1. Run `filter_restaurants` with relaxation.
    2. If `candidates` is empty: skip LLM call completely; return `recommendations=[]`, helpful `summary`, and `meta.reason="no_matches"`.
    3. Build shortlist (`<= SHORTLIST_SIZE`).
    4. Compute effective limit `target = min(req.limit, len(shortlist))`.
    5. Call `llm.rank(...)` (raises `LLMConfigError` / `LLMUpstreamError` -> HTTP 502 at API layer).
    6. Intersect returned ids with the shortlist (dropping unknown/hallucinated ids and deduplicating repeated ids while preserving model order).
    7. Run the number guard on each remaining explanation. If `explanation_is_grounded` is `False`, replace the text with `template_explanation`, set `explanation_source="fallback"`, keep the item at its model-assigned rank, increment `explanations_replaced`, and log the request id, restaurant id, and offending number (never the rejected text). Replace an empty or whitespace explanation the same way. Check the model `summary` with `summary_is_grounded`; if it is empty or fails, use `template_summary`.
    8. If fewer than `target` valid ids remain, append the highest-ranked unused shortlist restaurants with `explanation_source="fallback"` and a deterministic template explanation citing rating, cuisines, cost for two, and location.
    9. Hydrate every recommendation's display fields (`name`, `location`, `cuisines`, `rating`, `votes`, `cost_for_two`, `budget_band`, `address`) from `CatalogStore` so the model can never alter facts.
    10. Attach `meta` (`candidate_count`, `filters_applied`, `relaxations`, `explanations_replaced`, optional `reason`).

### Verification

- `tests/test_service.py` (with an in-memory `FakeLLMClient`):
  - Hallucinated and duplicate ids returned by the model are dropped.
  - Catalog rating/cost/name always win over conflicting extra fields in model output.
  - An explanation quoting a wrong rating, vote count, or cost is replaced by the template, keeps its rank, is marked `fallback`, and is counted in `meta.explanations_replaced`.
  - An empty explanation or summary is replaced by its template.
  - Short model response backfills to `limit` with `explanation_source="fallback"`.
  - Empty filter result returns `recommendations=[]` and `meta.reason="no_matches"` with zero calls to the LLM client.
  - Candidate payload contains only the 13 specified keys and omits `dishes_liked` when null.
- `tests/test_guard.py`:
  - Accepts the restaurant's own rating (`4.1`, `4.10`), votes, and cost in every format (`800`, `₹800`, `1,200`, `1200`).
  - Accepts digits that come from the restaurant's own text (`Koramangala 5th Block`), the scale `5`, `len(cuisines)`, and budget band edges.
  - Rejects a wrong rating, a rounded rating (`about 4` for `4.1`), a rounded cost, and a number that belongs to a different shortlist restaurant.
  - Summary check allows the returned count and filter values, and rejects an unrelated number.
  - Templates pass the guard for every fixture restaurant, including ones with null rating, null cost, and empty cuisines, and never contain `None`, `nan`, or `₹None`.
- `tests/test_llm.py` (using `httpx.MockTransport`):
  - Retries once on 429/500 and succeeds on the second attempt.
  - Invalid JSON triggers one repair prompt; valid repaired JSON succeeds; second invalid response raises `LLMUpstreamError`.
  - Missing LLM config raises `LLMConfigError`.
  - `400`/`401`/`404` fail without retry; the `400` response-format hint appears; the key never appears in errors.
  - Request body carries the Groq model, `max_tokens`, `reasoning_effort`, and the configured `response_format` (`json_schema`, `json_object`, none); URL normalization (trailing slash, already ending in `/chat/completions`).
  - Fenced JSON, prose-wrapped JSON, and `<think>` blocks parse; empty `choices`/`null` content/`finish_reason="length"` trigger repair; the overall deadline raises `LLMUpstreamError`.

---

## Phase 5 — Recommendation API Endpoint & Observability

**Goal:** Expose `POST /api/recommendations` with strict input validation, exact status codes, and safe structured logging.

### Deliverables

- `app/api/recommendations.py`
  - `RecommendationRequest` Pydantic model:
    - `location: str | None = None`
    - `budget: BudgetBand | None = None`
    - `cuisine: str | None = None`
    - `min_rating: float = Field(default=0.0, ge=0.0, le=5.0)`
    - `additional_preferences: str | None = Field(default=None, max_length=500)`
    - `limit: int = Field(default=5, ge=1, le=5)`
    - Model validator stripping whitespace, converting blank strings to `None`, and enforcing that at least one of `location` or `cuisine` is provided (otherwise HTTP `422`).
  - `RecommendationItem`, `RecommendationMeta` (including `explanations_replaced: int`), `RecommendationResponse` matching Section 7 of `architecture.md`.
  - Route handler `POST /api/recommendations`:
    - `503` if catalog is unavailable.
    - `502` on `LLMConfigError` or `LLMUpstreamError` with user-friendly message (`"Recommendations are temporarily unavailable."`).
    - `200` on normal matches and empty matches (`meta.reason = "no_matches"`).
- LLM quota protection (Groq `openai/gpt-oss-120b`: 30 req/min, 1K req/day, 8K tokens/min, 200K tokens/day):
  - `app/recommend/ratelimit.py` — `LLMRateLimiter` keeps rolling 60 s and 24 h windows of requests and tokens. Every HTTP attempt (initial, retry, repair) reserves `estimated prompt tokens + max_tokens` first, then the reservation is replaced by the provider's `usage.total_tokens`. A call that would breach a limit waits up to `LLM_RATE_LIMIT_MAX_WAIT_SECONDS`, otherwise fails fast with `LLMRateLimitError(retry_after)` without touching the network.
  - A provider `429` with `Retry-After <= 3s` is retried once; a longer `Retry-After` fails fast (no wasted request) and blocks the limiter for that period.
  - `RecommendationService` trims the lowest-scored candidates until the prompt fits `LLM_MAX_PROMPT_TOKENS`, shrinking below the requested count when needed and stopping at one candidate, and caches identical requests for `RECOMMENDATION_CACHE_TTL_SECONDS`.
  - API maps `LLMRateLimitError` to `503` with a `Retry-After` header (other LLM failures stay `502`).
- Logging (in `app/main.py` / `app/api/recommendations.py`):
  - Generate per-request `request_id`.
  - Log `request_id`, filter counts, relaxations, shortlist size, latency ms, and error class.
  - Truncate `additional_preferences` (e.g. first 80 chars) in logs; never log `LLM_API_KEY` or full prompts.

### Verification

- `tests/test_recommendations_api.py` via FastAPI `TestClient` with fixture catalog and `FakeLLMClient`:
  - `422` when both `location` and `cuisine` are omitted or blank.
  - `422` when `additional_preferences` exceeds 500 chars, `min_rating` is out of `[0, 5]`, `budget` is invalid, or `limit` is outside `1..5`.
  - `200` with full grounded payload on happy path.
  - `200` with `recommendations: []` and `meta.reason == "no_matches"` when filters match nothing.
  - `502` when LLM settings are missing or fake LLM raises `LLMUpstreamError`.
  - `503` when catalog state is unloaded.

---

## Phase 6 — Server-Rendered Web UI

**Goal:** Build the single-page web interface wired to `/api/meta` and `/api/recommendations`, responsive on both desktop and mobile viewports.

### Deliverables

- `app/web/routes.py`
  - `GET /` rendering `app/web/templates/index.html` via Jinja2.
- `app/web/templates/index.html`
  - Clean header noting Bengaluru Zomato catalog scope.
  - Preference form:
    - **Location:** `<select>` populated from `GET /api/meta`, with an `"Any locality"` blank option.
    - **Budget:** radio pills or `<select>` for `Any`, `Low`, `Medium`, `High` using labels from `/api/meta`.
    - **Cuisine:** text `<input>` backed by a `<datalist>` of cuisines from `/api/meta`.
    - **Minimum rating:** slider or `<select>` from `0.0` to `5.0` in `0.5` steps, defaulting to `4.0` in the UI (while API default stays `0`).
    - **Additional preferences:** `<textarea maxlength="500">` with placeholder examples (`"family-friendly, quick service, quiet dinner"`).
    - **Submit button:** `"Recommend"`, disabled with loading indicator while an in-flight request runs (enforcing one active request per tab).
    - Client-side guard prompting the user to choose at least a locality or cuisine before submitting.
  - Results region:
    - Top summary paragraph.
    - Relaxation banner whenever `meta.relaxations` is non-empty (human-readable note such as *"Showing nearby budget bands because the exact band had fewer than 5 matches"*).
    - Ranked recommendation cards displaying:
      - Rank badge & restaurant name
      - Locality & cuisines
      - Rating (`4.1 / 5 (775 votes)` or `"No rating"`)
      - Estimated cost for two (`₹800 for two`) + budget band pill
      - AI-generated explanation (and a subtle indicator if `explanation_source === "fallback"`)
      - Optional expandable address detail
    - Empty state naming the active filters and suggesting clearing budget or cuisine.
    - Error banner for `502`/`503`/network failures (never dumping unranked raw rows).
- `app/web/static/styles.css` & `app/web/static/app.js`
  - Minimal vanilla JS + CSS, no frontend build step required.
  - Responsive layout: form stacks vertically and cards span full width on narrow viewports.
  - Safe DOM rendering (`textContent`, never `innerHTML` with untrusted strings) to avoid XSS.

### Verification

- `tests/test_web.py`: `GET /` returns `200` HTML containing the form controls and static asset links; `/static/app.js` and `/static/styles.css` return `200`.
- Manual browser check (or Playwright/headless check) verifying form population from `/api/meta`, disabled button state during submission, mobile viewport stacking, and rendering of summary, cards, relaxation banner, empty state, and error banner.

---

## Phase 7 — Real-Dataset Ingestion & End-to-End Verification

**Goal:** Run the full pipeline against the real Hugging Face dataset and a live LLM endpoint, confirming data quality, latency, and grounding.

### Steps

1. **Ingest real catalog:**
   ```bash
   python -m app.catalog.ingest
   ```
   Verify `data/catalog.parquet` and `data/catalog.meta.json` are created, deduplicated row count is reasonable, Parquet size is a small fraction of the 574 MB raw dump, and `reviews_list` is absent.
2. **Start server:**
   ```bash
   uvicorn app.main:app --reload
   ```
   Verify startup fails cleanly if `data/catalog.parquet` is moved aside, and starts quickly when present.
3. **API & browser checks:**
   - `GET /health` -> `{"status": "ok", "catalog_loaded": true}`.
   - `GET /api/meta` -> returns real Bengaluru localities and cuisines.
   - Happy path in browser: e.g. `location="Banashankari"`, `cuisine="Chinese"`, `budget="medium"`, `min_rating=4.0`, `additional_preferences="family-friendly"` -> verify top 5 cards have grounded explanations and exact catalog numbers.
   - Relaxation path: choose a rare locality + budget + cuisine combo with `< 5` strict matches -> verify relaxation note renders.
   - Empty path: choose an impossible combo (e.g. `min_rating=5.0`) -> verify `200` empty state with clear filter guidance and no LLM call.
   - Error path: unset `LLM_API_KEY`, call `POST /api/recommendations` -> verify `502` and clean UI error banner, while `/api/meta` still works.
4. **Full automated suite:**
   ```bash
   pytest
   ruff check app tests
   ```

---

## Definition of Done

The project is complete when all of the following hold:

- Every requirement in [problemStatement.md](./problemStatement.md) is met end-to-end (dataset ingestion, user preference inputs, filtered LLM ranking, and user-friendly display of name, cuisine, rating, cost, and AI explanation).
- Every architectural invariant in [architecture.md](./architecture.md) holds:
  - Offline Parquet cache; no per-request Hugging Face calls.
  - `reviews_list` excluded from serving catalog and prompts.
  - Hallucinated ids are dropped; catalog fields are authoritative, including numbers quoted inside explanations (number guard).
  - Location and minimum rating are never relaxed away.
  - API keys are never logged.
- All unit and API tests pass offline without network access to Hugging Face or a live LLM.
- Live ingestion and manual browser verification succeed on the real Zomato dataset.

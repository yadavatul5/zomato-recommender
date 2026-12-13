"""FastAPI application: loads the catalog at startup and mounts routes."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import meta, recommendations
from app.catalog.store import INGEST_COMMAND, CatalogError, CatalogStore, read_meta
from app.config import Settings
from app.recommend.llm import LLMClient, OpenAICompatibleLLMClient
from app.recommend.service import RecommendationService
from app.web import routes as web_routes

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parents[1] / "frontend" / "static"


def check_budget_thresholds(settings: Settings) -> None:
    """Refuse to serve budget bands that were derived with different thresholds (D-01)."""
    catalog_meta = read_meta(settings.catalog_path)
    if catalog_meta is None or catalog_meta.budget_low_max is None:
        return
    built = (catalog_meta.budget_low_max, catalog_meta.budget_medium_max)
    configured = (settings.budget_low_max, settings.budget_medium_max)
    if built != configured:
        raise CatalogError(
            f"Catalog was built with budget thresholds {built} but BUDGET_LOW_MAX/"
            f"BUDGET_MEDIUM_MAX are {configured}. Re-run: {INGEST_COMMAND}"
        )


def configure_logging() -> None:
    """Make ``app.*`` INFO logs visible under uvicorn (which leaves the root logger bare)."""
    app_logger = logging.getLogger("app")
    if logging.getLogger().handlers or app_logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False


def create_app(settings: Settings | None = None, llm_client: LLMClient | None = None) -> FastAPI:
    """Build the app. ``llm_client`` lets tests inject a fake; otherwise Groq is used when
    LLM_* settings are present (the app still boots without them)."""
    configure_logging()
    resolved = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = resolved
        try:
            check_budget_thresholds(resolved)
            app.state.catalog = CatalogStore.from_parquet(resolved.catalog_path)
        except CatalogError as exc:
            logger.error("Cannot start: %s", exc)
            raise
        logger.info("Catalog loaded: %d restaurants", app.state.catalog.row_count)

        owned_client: OpenAICompatibleLLMClient | None = None
        llm = llm_client
        if llm is None and resolved.llm_configured:
            # A single client (and therefore a single quota limiter) serves all requests.
            owned_client = OpenAICompatibleLLMClient(resolved)
            llm = owned_client
        app.state.recommender = RecommendationService(app.state.catalog, llm, resolved)
        try:
            yield
        finally:
            if owned_client is not None:
                await owned_client.aclose()

    app = FastAPI(title="Aurelia", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origin_list,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "catalog_loaded": getattr(app.state, "catalog", None) is not None,
        }

    app.include_router(meta.router, prefix="/api")
    app.include_router(recommendations.router, prefix="/api")
    app.include_router(web_routes.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()

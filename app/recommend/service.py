"""Orchestrates filter -> shortlist -> LLM -> guard -> hydrated response."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict

from app.catalog.schema import Restaurant
from app.catalog.store import CatalogStore
from app.config import Settings
from app.recommend.filters import FilterPreferences, filter_restaurants
from app.recommend.guard import (
    explanation_is_grounded,
    summary_is_grounded,
    template_explanation,
    template_summary,
)
from app.recommend.llm import LLMClient, LLMConfigError
from app.recommend.models import (
    ExplanationSource,
    RecommendationItem,
    RecommendationMeta,
    RecommendationRequest,
    RecommendationResponse,
)
from app.recommend.prompt import RESPONSE_SCHEMA, build_messages
from app.recommend.ratelimit import estimate_tokens
from app.recommend.shortlist import build_shortlist

logger = logging.getLogger(__name__)

NO_MATCHES_REASON = "no_matches"


class RecommendationService:
    def __init__(self, store: CatalogStore, llm: LLMClient | None, settings: Settings) -> None:
        self.store = store
        self.llm = llm
        self.settings = settings
        self._cache: OrderedDict[str, tuple[float, RecommendationResponse]] = OrderedDict()

    async def recommend(
        self, req: RecommendationRequest, request_id: str = "-"
    ) -> RecommendationResponse:
        filters_applied = {
            "location": req.location,
            "budget": req.budget,
            "max_cost": req.max_cost,
            "cuisine": req.cuisine,
            "min_rating": req.min_rating,
        }

        # 1. Hard filters with relaxation.
        filtered = filter_restaurants(
            self.store.df,
            FilterPreferences(
                location=req.location,
                budget=req.budget,
                max_cost=req.max_cost,
                cuisine=req.cuisine,
                min_rating=req.min_rating,
            ),
        )
        candidate_count = filtered.candidates.height
        relaxations = list(filtered.relaxations)

        # 2. Nothing matched: never call the model.
        if candidate_count == 0:
            return RecommendationResponse(
                summary=template_summary(req, relaxations, 0),
                recommendations=[],
                meta=RecommendationMeta(
                    candidate_count=0,
                    filters_applied=filters_applied,
                    relaxations=relaxations,
                    reason=NO_MATCHES_REASON,
                ),
            )

        # 3-4. Shortlist and effective target.
        shortlist = build_shortlist(filtered.candidates, self.store, self.settings.shortlist_size)
        target = min(req.limit, len(shortlist))

        # 5. Ask the model (LLMConfigError / LLMUpstreamError propagate to the API layer).
        if self.llm is None:
            raise LLMConfigError("No LLM client is configured.")

        # Identical recent requests reuse the earlier answer instead of spending quota.
        cache_key = req.model_dump_json()
        cached = self._cache_get(cache_key)
        if cached is not None:
            logger.info("request_id=%s served from recommendation cache", request_id)
            return cached

        # Keep the prompt inside the per-minute token budget by dropping the lowest-scored
        # candidates (the shortlist is already best-first) until it fits. Keep shrinking
        # below the requested count when that is the only way to stay inside the budget,
        # and stop at one candidate so a ranking call still has someone to return.
        messages = build_messages(req, shortlist, target, relaxations)
        min_keep = 1
        while (
            estimate_tokens(messages) > self.settings.llm_max_prompt_tokens
            and len(shortlist) > min_keep
        ):
            shortlist = shortlist[: max(min_keep, len(shortlist) - 2)]
            target = min(req.limit, len(shortlist))
            messages = build_messages(req, shortlist, target, relaxations)
        if estimate_tokens(messages) > self.settings.llm_max_prompt_tokens:
            logger.warning(
                "request_id=%s prompt_tokens_est=%d still exceeds llm_max_prompt_tokens=%d "
                "with shortlist=%d",
                request_id,
                estimate_tokens(messages),
                self.settings.llm_max_prompt_tokens,
                len(shortlist),
            )
        by_id = {r.id: r for r in shortlist}
        logger.info(
            "request_id=%s candidates=%d shortlist=%d prompt_tokens_est=%d",
            request_id,
            candidate_count,
            len(shortlist),
            estimate_tokens(messages),
        )
        output = await self.llm.rank(messages, RESPONSE_SCHEMA)

        # 6. Keep only shortlisted ids, first occurrence, model order, at most `target`.
        chosen: list[tuple[Restaurant, str]] = []
        seen: set[str] = set()
        for item in output.rankings:
            restaurant = by_id.get(item.id)
            if restaurant is None or item.id in seen:
                continue
            seen.add(item.id)
            chosen.append((restaurant, item.explanation))
            if len(chosen) == target:
                break

        # 7. Number guard on each explanation; replacements keep their rank.
        items: list[tuple[Restaurant, str, ExplanationSource]] = []
        replaced = 0
        for restaurant, text in chosen:
            explanation = text.strip()
            source: ExplanationSource = "model"
            if not explanation:
                replaced += 1
                logger.warning(
                    "request_id=%s restaurant_id=%s explanation empty; using template",
                    request_id,
                    restaurant.id,
                )
                explanation, source = template_explanation(restaurant), "fallback"
            else:
                grounded, offending = explanation_is_grounded(
                    explanation, restaurant, self.settings
                )
                if not grounded:
                    replaced += 1
                    logger.warning(
                        "request_id=%s restaurant_id=%s explanation rejected by number guard "
                        "offending_number=%s",
                        request_id,
                        restaurant.id,
                        offending,
                    )
                    explanation, source = template_explanation(restaurant), "fallback"
            items.append((restaurant, explanation, source))

        # 8. Backfill from unused shortlist rows, in shortlist order.
        for restaurant in shortlist:
            if len(items) >= target:
                break
            if restaurant.id not in seen:
                seen.add(restaurant.id)
                items.append((restaurant, template_explanation(restaurant), "fallback"))

        returned = [restaurant for restaurant, _, _ in items]

        # Summary: model text if present and grounded, else the template.
        summary = output.summary.strip()
        if not summary or not summary_is_grounded(
            summary, returned, candidate_count, req, self.settings
        ):
            summary = template_summary(req, relaxations, len(returned))

        # 9. Hydrate display fields from the catalog; the model never supplies facts.
        recommendations = [
            RecommendationItem(
                id=restaurant.id,
                name=restaurant.name,
                location=restaurant.display_location,
                address=restaurant.address,
                cuisines=restaurant.cuisines,
                rating=restaurant.rating,
                votes=restaurant.votes,
                cost_for_two=restaurant.cost_for_two,
                budget_band=restaurant.budget_band,
                explanation=explanation,
                explanation_source=source,
            )
            for restaurant, explanation, source in items
        ]

        # 10. Meta.
        response = RecommendationResponse(
            summary=summary,
            recommendations=recommendations,
            meta=RecommendationMeta(
                candidate_count=candidate_count,
                filters_applied=filters_applied,
                relaxations=relaxations,
                explanations_replaced=replaced,
            ),
        )
        self._cache_put(cache_key, response)
        return response

    # ------------------------------------------------------------------ #
    # Small in-memory TTL cache: every avoided LLM call saves requests and tokens.

    def _cache_get(self, key: str) -> RecommendationResponse | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        expires_at, response = entry
        if expires_at <= time.monotonic():
            del self._cache[key]
            return None
        self._cache.move_to_end(key)
        return response.model_copy(deep=True)

    def _cache_put(self, key: str, response: RecommendationResponse) -> None:
        ttl = self.settings.recommendation_cache_ttl_seconds
        if ttl <= 0:
            return
        self._cache[key] = (time.monotonic() + ttl, response.model_copy(deep=True))
        self._cache.move_to_end(key)
        while len(self._cache) > self.settings.recommendation_cache_max_entries:
            self._cache.popitem(last=False)

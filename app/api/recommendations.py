"""POST /api/recommendations: validated input, exact status codes, safe logging."""

from __future__ import annotations

import logging
import math
import time
import uuid

from fastapi import APIRouter, HTTPException, Request, Response

from app.recommend.llm import LLMConfigError, LLMRateLimitError, LLMUpstreamError
from app.recommend.models import (
    RecommendationItem,
    RecommendationMeta,
    RecommendationRequest,
    RecommendationResponse,
)

__all__ = [
    "RecommendationItem",
    "RecommendationMeta",
    "RecommendationRequest",
    "RecommendationResponse",
    "router",
]

logger = logging.getLogger(__name__)

router = APIRouter()

UNAVAILABLE_MESSAGE = "Recommendations are temporarily unavailable."
CATALOG_UNAVAILABLE_MESSAGE = "The restaurant catalog is not available."
BUSY_MESSAGE = "Recommendations are busy right now. Please try again in {seconds} seconds."
BUSY_FALLBACK_MESSAGE = "Recommendations are busy right now. Please try again later."
LOG_PREFERENCES_CHARS = 80
REQUEST_ID_HEADER = "X-Request-ID"


def _log_preferences(text: str | None) -> str | None:
    """Truncated and escaped (repr) so user text cannot forge log lines."""
    if text is None:
        return None
    return repr(text[:LOG_PREFERENCES_CHARS])


@router.post("/recommendations", response_model=RecommendationResponse)
async def create_recommendations(
    req: RecommendationRequest, request: Request, response: Response
) -> RecommendationResponse:
    request_id = uuid.uuid4().hex[:12]
    response.headers[REQUEST_ID_HEADER] = request_id
    started = time.perf_counter()

    def elapsed_ms() -> int:
        return int((time.perf_counter() - started) * 1000)

    def fail(
        status: int, message: str, error: BaseException | None, **headers: str
    ) -> HTTPException:
        logger.warning(
            "request_id=%s status=%d latency_ms=%d error=%s",
            request_id,
            status,
            elapsed_ms(),
            type(error).__name__ if error else "-",
        )
        return HTTPException(
            status_code=status,
            detail=message,
            headers={REQUEST_ID_HEADER: request_id, **headers},
        )

    service = getattr(request.app.state, "recommender", None)
    if getattr(request.app.state, "catalog", None) is None or service is None:
        raise fail(503, CATALOG_UNAVAILABLE_MESSAGE, None)

    logger.info(
        "request_id=%s recommend location=%r budget=%s max_cost=%s cuisine=%r min_rating=%s "
        "limit=%d additional_preferences=%s",
        request_id,
        req.location,
        req.budget,
        req.max_cost,
        req.cuisine,
        req.min_rating,
        req.limit,
        _log_preferences(req.additional_preferences),
    )

    try:
        result = await service.recommend(req, request_id=request_id)
    except LLMRateLimitError as exc:
        # Quota is used up (ours or the provider's): tell the client when to come back.
        retry_after = exc.retry_after
        if retry_after is None or not math.isfinite(retry_after):
            raise fail(503, BUSY_FALLBACK_MESSAGE, exc) from None
        seconds = max(1, math.ceil(retry_after))
        raise fail(
            503, BUSY_MESSAGE.format(seconds=seconds), exc, **{"Retry-After": str(seconds)}
        ) from None
    except (LLMConfigError, LLMUpstreamError) as exc:
        raise fail(502, UNAVAILABLE_MESSAGE, exc) from None

    logger.info(
        "request_id=%s status=200 latency_ms=%d candidates=%d returned=%d relaxations=%s "
        "explanations_replaced=%d reason=%s",
        request_id,
        elapsed_ms(),
        result.meta.candidate_count,
        len(result.recommendations),
        result.meta.relaxations,
        result.meta.explanations_replaced,
        result.meta.reason,
    )
    return result

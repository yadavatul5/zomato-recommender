"""Request and response models for the recommendation flow."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.catalog.schema import BudgetBand

ExplanationSource = Literal["model", "fallback"]


class RecommendationRequest(BaseModel):
    location: str | None = Field(default=None, max_length=200)
    budget: BudgetBand | None = None
    max_cost: int | None = Field(default=None, ge=1, le=100_000)
    cuisine: str | None = Field(default=None, max_length=200)
    min_rating: float = Field(default=0.0, ge=0.0, le=5.0, allow_inf_nan=False)
    additional_preferences: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=5, ge=1, le=5)

    @model_validator(mode="before")
    @classmethod
    def _strip_blanks(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        cleaned = dict(data)
        for key in ("location", "cuisine", "additional_preferences"):
            value = cleaned.get(key)
            if isinstance(value, str):
                value = value.strip()
                cleaned[key] = value or None
        if isinstance(cleaned.get("budget"), str) and not cleaned["budget"].strip():
            cleaned["budget"] = None
        return cleaned

    @model_validator(mode="after")
    def _require_location_or_cuisine(self) -> RecommendationRequest:
        if not self.location and not self.cuisine:
            raise ValueError("Provide at least a location or a cuisine.")
        return self


class RecommendationItem(BaseModel):
    id: str
    name: str
    location: str
    address: str
    cuisines: list[str]
    rating: float | None
    votes: int
    cost_for_two: int | None
    budget_band: BudgetBand | None
    explanation: str
    explanation_source: ExplanationSource


class RecommendationMeta(BaseModel):
    candidate_count: int
    filters_applied: dict[str, Any]
    relaxations: list[str] = Field(default_factory=list)
    explanations_replaced: int = 0
    reason: str | None = None


class RecommendationResponse(BaseModel):
    summary: str
    recommendations: list[RecommendationItem]
    meta: RecommendationMeta

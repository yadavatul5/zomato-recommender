"""GET /api/meta: values that drive the preference form."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.catalog.schema import BudgetBand
from app.config import Settings

router = APIRouter()

CITY = "Bengaluru"


class BudgetBandInfo(BaseModel):
    id: BudgetBand
    label: str


class MetaResponse(BaseModel):
    city: str
    locations: list[str]
    cuisines: list[str]
    budget_bands: list[BudgetBandInfo]
    rating_min: int
    rating_max: int
    catalog_rows: int


def budget_band_infos(settings: Settings) -> list[BudgetBandInfo]:
    low = settings.budget_low_max
    medium = settings.budget_medium_max
    return [
        BudgetBandInfo(id="low", label=f"Under ₹{low + 1:,} for two"),
        BudgetBandInfo(id="medium", label=f"₹{low + 1:,}–₹{medium:,} for two"),
        BudgetBandInfo(id="high", label=f"₹{medium + 1:,} and above for two"),
    ]


@router.get("/meta", response_model=MetaResponse)
async def get_meta(request: Request) -> MetaResponse:
    store = request.app.state.catalog
    settings = request.app.state.settings
    return MetaResponse(
        city=CITY,
        locations=store.locations,
        cuisines=store.cuisines,
        budget_bands=budget_band_infos(settings),
        rating_min=0,
        rating_max=5,
        catalog_rows=store.row_count,
    )

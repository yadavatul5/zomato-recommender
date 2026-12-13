"""Canonical restaurant schema shared by ingestion, the store, and the API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import polars as pl
from pydantic import BaseModel, Field

BudgetBand = Literal["low", "medium", "high"]

BUDGET_BANDS: tuple[BudgetBand, ...] = ("low", "medium", "high")


class Restaurant(BaseModel):
    id: str
    name: str
    address: str
    location: str
    listed_in_city: str
    cuisines: list[str]
    rating: float | None
    votes: int
    cost_for_two: int | None
    budget_band: BudgetBand | None
    rest_type: str | None
    online_order: bool
    book_table: bool
    listed_in_type: str
    dishes_liked: str | None

    @property
    def display_location(self) -> str:
        """Locality shown to users: `location`, falling back to `listed_in_city`."""
        return self.location or self.listed_in_city


class CatalogMeta(BaseModel):
    row_count: int
    source_dataset: str
    source_revision: str | None
    built_at: datetime
    locations: list[str]
    cuisines: list[str]
    # Thresholds the stored `budget_band` values were derived with. The app can
    # compare them with its settings at startup and refuse to serve stale bands.
    budget_low_max: int | None = Field(default=None)
    budget_medium_max: int | None = Field(default=None)


# Column order and dtypes of the serving Parquet file.
CATALOG_SCHEMA: dict[str, pl.DataType] = {
    "id": pl.String,
    "name": pl.String,
    "address": pl.String,
    "location": pl.String,
    "listed_in_city": pl.String,
    "cuisines": pl.List(pl.String),
    "rating": pl.Float64,
    "votes": pl.Int64,
    "cost_for_two": pl.Int64,
    "budget_band": pl.String,
    "rest_type": pl.String,
    "online_order": pl.Boolean,
    "book_table": pl.Boolean,
    "listed_in_type": pl.String,
    "dishes_liked": pl.String,
}

CATALOG_COLUMNS: list[str] = list(CATALOG_SCHEMA)

"""Score and cap filtered candidates before they reach the model."""

from __future__ import annotations

import polars as pl

from app.catalog.schema import Restaurant
from app.catalog.store import CatalogStore


def build_shortlist(df: pl.DataFrame, store: CatalogStore, size: int) -> list[Restaurant]:
    """Rank by ``rating * ln(1 + votes)`` and return up to ``size`` hydrated records.

    Missing ratings score 0. Ties break on votes (desc), then name (case-insensitive,
    asc), then id (asc) so the output is identical on every run.
    """
    if df.height == 0 or size <= 0:
        return []
    ranked = (
        df.with_columns(
            (pl.col("rating").fill_null(0.0) * (1 + pl.col("votes")).log()).alias("_score"),
            pl.col("name").str.to_lowercase().alias("_name_key"),
        )
        .sort(
            ["_score", "votes", "_name_key", "id"],
            descending=[True, True, False, False],
        )
        .head(size)
    )
    return [store.by_id[rid] for rid in ranked.get_column("id").to_list()]

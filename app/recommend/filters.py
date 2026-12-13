"""Hard filters and progressive relaxation, implemented in Polars.

Rules (see architecture.md section 5.3):

* Location and minimum rating are never relaxed.
* If the strict result has fewer than ``MIN_RESULTS`` rows, relax in order:
  1. adjacent budget band (only when a budget was given),
  2. cuisine as a substring (only when a cuisine was given).
* User text is never compiled as a regex inside Polars; cuisine matching is decided
  on the (small) set of distinct cuisine tokens in Python, then applied by membership.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import polars as pl

from app.catalog.schema import BudgetBand

MIN_RESULTS = 5
MAX_CUISINE_TERMS = 3
MIN_SUBSTRING_LEN = 3

RELAX_BUDGET_ADJACENT = "budget_adjacent"
RELAX_CUISINE_SUBSTRING = "cuisine_substring"

ADJACENT_BANDS: dict[BudgetBand, set[BudgetBand]] = {
    "low": {"low", "medium"},
    "medium": {"low", "medium", "high"},
    "high": {"high", "medium"},
}

_WS = re.compile(r"\s+")
_RATING_EPSILON = 1e-9


@dataclass
class FilterPreferences:
    location: str | None = None
    budget: BudgetBand | None = None
    max_cost: int | None = None
    cuisine: str | None = None
    min_rating: float = 0.0


@dataclass
class FilterResult:
    candidates: pl.DataFrame
    relaxations: list[str] = field(default_factory=list)


def normalize_text(value: str) -> str:
    """NFC, collapse whitespace, trim, lowercase."""
    return _WS.sub(" ", unicodedata.normalize("NFC", value)).strip().casefold()


def _normalized_col(name: str) -> pl.Expr:
    return (
        pl.col(name)
        .str.strip_chars()
        .str.replace_all(r"\s+", " ")
        .str.to_lowercase()
    )


def cuisine_terms(cuisine: str | None) -> list[str]:
    """Split a (possibly comma separated) cuisine input into at most three OR terms."""
    if not cuisine:
        return []
    terms: list[str] = []
    for part in cuisine.split(","):
        term = normalize_text(part)
        if term and term not in terms:
            terms.append(term)
    return terms[:MAX_CUISINE_TERMS]


def _location_expr(location: str) -> pl.Expr:
    locality = (
        pl.when(pl.col("location").str.strip_chars() != "")
        .then(_normalized_col("location"))
        .otherwise(_normalized_col("listed_in_city"))
    )
    return locality == normalize_text(location)


def _matching_tokens(df: pl.DataFrame, matches) -> list[str]:
    tokens = df.get_column("cuisines").explode().drop_nulls().unique().to_list()
    return [t for t in tokens if matches(normalize_text(t))]


def _cuisine_expr(df: pl.DataFrame, terms: list[str], *, substring: bool) -> pl.Expr:
    if substring:
        usable = [t for t in terms if len(t) >= MIN_SUBSTRING_LEN]

        def matches(token: str) -> bool:
            return any(t in token for t in usable)
    else:
        patterns = [re.compile(rf"(?<!\w){re.escape(t)}(?!\w)") for t in terms]

        def matches(token: str) -> bool:
            return any(t == token or p.search(token) for t, p in zip(terms, patterns, strict=True))

    allowed = _matching_tokens(df, matches)
    # Empty cuisine lists give an empty `eval` result; `any()` of nothing is False.
    return pl.col("cuisines").list.eval(pl.element().is_in(allowed)).list.any()


BUDGET_RELAX_STEP = 1000
BUDGET_SLIDER_MAX = 5000


def _apply(
    df: pl.DataFrame,
    prefs: FilterPreferences,
    *,
    bands: set[BudgetBand] | None,
    cuisine_substring: bool,
    max_cost: int | None = None,
) -> pl.DataFrame:
    exprs: list[pl.Expr] = []
    if prefs.location:
        exprs.append(_location_expr(prefs.location))
    terms = cuisine_terms(prefs.cuisine)
    if terms:
        exprs.append(_cuisine_expr(df, terms, substring=cuisine_substring))
    if prefs.min_rating > 0:
        # Null ratings evaluate to null and are dropped by filter().
        exprs.append(pl.col("rating") >= prefs.min_rating - _RATING_EPSILON)
    if bands is not None:
        exprs.append(pl.col("budget_band").is_in(sorted(bands)))
    if max_cost is not None:
        # Null costs evaluate to null and are dropped by filter().
        exprs.append(pl.col("cost_for_two") <= max_cost)
    if not exprs:
        return df
    return df.filter(pl.all_horizontal(exprs).fill_null(False))


def filter_restaurants(
    df: pl.DataFrame, prefs: FilterPreferences, min_results: int = MIN_RESULTS
) -> FilterResult:
    """Apply hard filters, then relax budget and cuisine (never location or rating)."""
    budget_bands: set[BudgetBand] | None = {prefs.budget} if prefs.budget else None
    max_cost = prefs.max_cost
    result = _apply(df, prefs, bands=budget_bands, cuisine_substring=False, max_cost=max_cost)
    relaxations: list[str] = []

    if result.height >= min_results:
        return FilterResult(result, relaxations)

    if prefs.budget or prefs.max_cost is not None:
        widened_bands = ADJACENT_BANDS[prefs.budget] if prefs.budget else budget_bands
        widened_max = max_cost
        if prefs.max_cost is not None:
            widened_max = (
                None
                if prefs.max_cost >= BUDGET_SLIDER_MAX
                else prefs.max_cost + BUDGET_RELAX_STEP
            )
        widened = _apply(
            df,
            prefs,
            bands=widened_bands,
            cuisine_substring=False,
            max_cost=widened_max,
        )
        if widened.height > result.height:
            result = widened
            budget_bands = widened_bands
            max_cost = widened_max
            relaxations.append(RELAX_BUDGET_ADJACENT)
        if result.height >= min_results:
            return FilterResult(result, relaxations)

    terms = cuisine_terms(prefs.cuisine)
    if any(len(t) >= MIN_SUBSTRING_LEN for t in terms):
        widened = _apply(
            df, prefs, bands=budget_bands, cuisine_substring=True, max_cost=max_cost
        )
        if widened.height > result.height:
            result = widened
            relaxations.append(RELAX_CUISINE_SUBSTRING)

    return FilterResult(result, relaxations)

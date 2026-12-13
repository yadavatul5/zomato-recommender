"""Offline ingestion: Hugging Face Zomato dataset -> canonical Parquet catalog.

Run with ``python -m app.catalog.ingest``.

The transformation functions in this module are pure (no network or disk) so
they can be unit tested on synthetic rows. Only ``load_raw_rows`` and
``write_catalog`` touch Hugging Face and the filesystem.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from app.catalog.schema import CATALOG_COLUMNS, CATALOG_SCHEMA, BudgetBand, CatalogMeta
from app.config import Settings

logger = logging.getLogger(__name__)

DISHES_MAX_LEN = 120

# Raw dataset column -> canonical column. `url`, `phone`, `reviews_list`, and
# `menu_item` are deliberately absent: they are never read into Python rows.
RAW_COLUMNS: dict[str, str] = {
    "name": "name",
    "address": "address",
    "location": "location",
    "listed_in(city)": "listed_in_city",
    "cuisines": "cuisines",
    "rate": "rating",
    "votes": "votes",
    "approx_cost(for two people)": "cost_for_two",
    "rest_type": "rest_type",
    "online_order": "online_order",
    "book_table": "book_table",
    "listed_in(type)": "listed_in_type",
    "dish_liked": "dishes_liked",
}


class IngestError(RuntimeError):
    """Raised for any condition that must abort the build without writing output."""


# --------------------------------------------------------------------------- #
# Field parsers
# --------------------------------------------------------------------------- #

_WS = re.compile(r"\s+")
_RATING_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:/5(?:\.0+)?)?$")
_COST_RE = re.compile(r"^\d+(?:\.\d+)?$")
_CURRENCY_RE = re.compile(r"₹|rs\.?", re.IGNORECASE)


def _is_missing(raw: Any) -> bool:
    if raw is None:
        return True
    return isinstance(raw, float) and math.isnan(raw)


def clean_text(raw: Any) -> str:
    """Trim a text field; missing values become an empty string (never ``"None"``)."""
    if _is_missing(raw):
        return ""
    return str(raw).strip()


def optional_text(raw: Any) -> str | None:
    text = clean_text(raw)
    return text or None


def parse_rating(raw: Any) -> float | None:
    """``"4.1/5"`` -> 4.1. ``NEW``, ``-``, blanks, malformed, and out-of-range -> None."""
    if _is_missing(raw) or isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        value = float(raw)
    else:
        text = "".join(str(raw).split())  # drops all whitespace: "4.1 / 5" -> "4.1/5"
        match = _RATING_RE.match(text)
        if not match:
            return None
        value = float(match.group(1))
    if not math.isfinite(value) or not 0.0 <= value <= 5.0:
        return None
    return value


def parse_cost(raw: Any) -> int | None:
    """``"1,200"`` -> 1200. Strips currency; decimals truncate; ranges and <= 0 -> None."""
    if _is_missing(raw) or isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        if isinstance(raw, float) and not math.isfinite(raw):
            return None
        value = int(raw)
        return value if value > 0 else None
    text = _CURRENCY_RE.sub("", str(raw))
    text = "".join(text.replace(",", "").split())
    if not _COST_RE.match(text):
        return None
    value = int(text.split(".", 1)[0])
    return value if value > 0 else None


def derive_budget_band(cost: int | None, low_max: int, medium_max: int) -> BudgetBand | None:
    if cost is None:
        return None
    if cost <= low_max:
        return "low"
    if cost <= medium_max:
        return "medium"
    return "high"


def parse_cuisines(raw: Any) -> list[str]:
    """Split on commas, trim, drop empties, de-duplicate case-insensitively in order."""
    if _is_missing(raw):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for token in str(raw).split(","):
        token = _WS.sub(" ", token).strip()
        key = token.casefold()
        if token and key not in seen:
            seen.add(key)
            result.append(token)
    return result


def parse_bool(raw: Any) -> bool:
    """Only a case-insensitive ``"yes"`` is True; unknown values are False."""
    if _is_missing(raw):
        return False
    return str(raw).strip().lower() == "yes"


def parse_votes(raw: Any) -> int:
    if _is_missing(raw) or isinstance(raw, bool):
        return 0
    try:
        value = float(str(raw).replace(",", "").strip()) if isinstance(raw, str) else float(raw)
    except ValueError:
        return 0
    if not math.isfinite(value):
        return 0
    return max(int(value), 0)


def truncate_dishes(raw: Any, max_len: int = DISHES_MAX_LEN) -> str | None:
    """Collapse whitespace and cut to ``max_len`` characters (not bytes)."""
    if _is_missing(raw):
        return None
    text = _WS.sub(" ", str(raw)).strip()
    if not text:
        return None
    return text[:max_len].rstrip() or None


# --------------------------------------------------------------------------- #
# Row normalization and catalog assembly
# --------------------------------------------------------------------------- #


def normalize_row(raw: Mapping[str, Any], low_max: int, medium_max: int) -> dict[str, Any] | None:
    """Convert one raw dataset row to a canonical record (without ``id``).

    Returns ``None`` when the row has no name and must be dropped.
    """
    name = clean_text(raw.get("name"))
    if not name:
        return None
    cost = parse_cost(raw.get("approx_cost(for two people)"))
    return {
        "name": name,
        "address": clean_text(raw.get("address")),
        "location": clean_text(raw.get("location")),
        "listed_in_city": clean_text(raw.get("listed_in(city)")),
        "cuisines": parse_cuisines(raw.get("cuisines")),
        "rating": parse_rating(raw.get("rate")),
        "votes": parse_votes(raw.get("votes")),
        "cost_for_two": cost,
        "budget_band": derive_budget_band(cost, low_max, medium_max),
        "rest_type": optional_text(raw.get("rest_type")),
        "online_order": parse_bool(raw.get("online_order")),
        "book_table": parse_bool(raw.get("book_table")),
        "listed_in_type": clean_text(raw.get("listed_in(type)")),
        "dishes_liked": truncate_dishes(raw.get("dish_liked")),
    }


def _norm_key_part(value: str) -> str:
    return _WS.sub(" ", value).strip().lower()


def dedup_key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    """Lowercased ``(name, address)``; rows without an address also key on location (D-02)."""
    name = _norm_key_part(record["name"])
    address = _norm_key_part(record["address"])
    location = "" if address else _norm_key_part(record["location"])
    return name, address, location


def _beats(candidate: Mapping[str, Any], incumbent: Mapping[str, Any]) -> bool:
    """True if ``candidate`` should replace ``incumbent`` (more votes, then higher rating)."""
    if candidate["votes"] != incumbent["votes"]:
        return candidate["votes"] > incumbent["votes"]
    cand_rating = candidate["rating"]
    inc_rating = incumbent["rating"]
    if cand_rating is None:
        return False
    if inc_rating is None:
        return True
    return cand_rating > inc_rating  # ties keep the first occurrence


def deduplicate(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    winners: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in records:
        key = dedup_key(record)
        incumbent = winners.get(key)
        if incumbent is None or _beats(record, incumbent):
            winners[key] = record
    return list(winners.values())


def _sort_key(record: Mapping[str, Any]) -> tuple[str, ...]:
    # Dedup keys are unique, so (name, address, location) fully determines order.
    return (
        record["name"].lower(),
        record["address"].lower(),
        record["location"].lower(),
        record["name"],
        record["address"],
        record["location"],
    )


def build_catalog_frame(
    rows: Iterable[Mapping[str, Any]], low_max: int, medium_max: int
) -> pl.DataFrame:
    """Normalize, drop nameless rows, deduplicate, sort, and assign stable ids."""
    records = (normalize_row(raw, low_max, medium_max) for raw in rows)
    unique = deduplicate(r for r in records if r is not None)
    if not unique:
        raise IngestError(
            "No usable rows remain after cleaning; refusing to write an empty catalog."
        )
    unique.sort(key=_sort_key)
    width = max(5, len(str(len(unique))))
    for index, record in enumerate(unique, start=1):
        record["id"] = f"r{index:0{width}d}"
    return pl.DataFrame(unique, schema=CATALOG_SCHEMA).select(CATALOG_COLUMNS)


def build_meta(
    df: pl.DataFrame,
    *,
    source_dataset: str,
    source_revision: str | None,
    low_max: int,
    medium_max: int,
    built_at: datetime | None = None,
) -> CatalogMeta:
    # Locality falls back to listed_in_city when location is empty, as in the store.
    locality = (
        df.select(
            pl.when(pl.col("location") != "")
            .then(pl.col("location"))
            .otherwise(pl.col("listed_in_city"))
            .alias("locality")
        )
        .get_column("locality")
        .to_list()
    )
    locations = sorted({v for v in locality if v}, key=lambda v: (v.casefold(), v))

    first_spelling: dict[str, str] = {}
    for cuisines in df.get_column("cuisines").to_list():
        for token in cuisines:
            first_spelling.setdefault(token.casefold(), token)
    cuisines_sorted = [first_spelling[k] for k in sorted(first_spelling)]

    return CatalogMeta(
        row_count=df.height,
        source_dataset=source_dataset,
        source_revision=source_revision,
        built_at=built_at or datetime.now(UTC),
        locations=locations,
        cuisines=cuisines_sorted,
        budget_low_max=low_max,
        budget_medium_max=medium_max,
    )


# --------------------------------------------------------------------------- #
# I/O
# --------------------------------------------------------------------------- #


def meta_path_for(catalog_path: Path) -> Path:
    return catalog_path.with_name("catalog.meta.json")


def load_raw_rows(
    dataset_id: str, revision: str | None
) -> tuple[Iterator[dict[str, Any]], str | None]:
    """Stream raw rows from Hugging Face, selecting only the needed columns first.

    ``reviews_list`` and ``menu_item`` are dropped at the Arrow level, so they never
    become Python objects. Returns the row iterator and the resolved revision.
    """
    from datasets import load_dataset

    try:
        dataset = load_dataset(dataset_id, split="train", revision=revision)
    except Exception as exc:  # network, gated, renamed dataset, unknown revision...
        detail = f" (revision {revision!r})" if revision else ""
        raise IngestError(f"Could not load dataset {dataset_id!r}{detail}: {exc}") from exc

    missing = [c for c in RAW_COLUMNS if c not in dataset.column_names]
    if missing:
        raise IngestError(f"Dataset is missing required columns: {', '.join(missing)}")

    dataset = dataset.select_columns(list(RAW_COLUMNS))
    resolved = revision
    try:  # best effort: record the exact commit that was ingested
        from huggingface_hub import HfApi

        resolved = HfApi().dataset_info(dataset_id, revision=revision).sha or revision
    except Exception:  # offline with a warm cache, etc.
        logger.warning("Could not resolve dataset commit sha; recording the requested revision.")
    return iter(dataset), resolved


def write_catalog(df: pl.DataFrame, meta: CatalogMeta, catalog_path: Path) -> None:
    """Write the Parquet file and meta JSON, each via temp file + rename.

    Both temp files are fully written before either is renamed into place, so a
    failure while writing leaves the previous catalog untouched.
    """
    catalog_path = Path(catalog_path)
    meta_path = meta_path_for(catalog_path)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_parquet = catalog_path.with_name(catalog_path.name + ".tmp")
    tmp_meta = meta_path.with_name(meta_path.name + ".tmp")
    try:
        df.write_parquet(tmp_parquet, compression="zstd")
        tmp_meta.write_text(meta.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp_parquet, catalog_path)
        os.replace(tmp_meta, meta_path)
    finally:
        tmp_parquet.unlink(missing_ok=True)
        tmp_meta.unlink(missing_ok=True)


def run(settings: Settings | None = None) -> CatalogMeta:
    settings = settings or Settings()
    logger.info("Loading dataset %s (revision=%s)", settings.dataset_id, settings.dataset_revision)
    rows, resolved_revision = load_raw_rows(settings.dataset_id, settings.dataset_revision)
    df = build_catalog_frame(rows, settings.budget_low_max, settings.budget_medium_max)
    meta = build_meta(
        df,
        source_dataset=settings.dataset_id,
        source_revision=resolved_revision,
        low_max=settings.budget_low_max,
        medium_max=settings.budget_medium_max,
    )
    write_catalog(df, meta, settings.catalog_path)
    return meta


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        meta = run()
    except (IngestError, OSError) as exc:
        logger.error("Ingest failed: %s", exc)
        return 1
    logger.info(
        "Wrote %d restaurants (%d localities, %d cuisines)",
        meta.row_count,
        len(meta.locations),
        len(meta.cuisines),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read-only in-memory catalog loaded once from the Parquet cache."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from app.catalog.ingest import meta_path_for
from app.catalog.schema import CATALOG_SCHEMA, CatalogMeta, Restaurant

logger = logging.getLogger(__name__)

INGEST_COMMAND = "python -m app.catalog.ingest"

_WS = re.compile(r"\s+")


class CatalogError(RuntimeError):
    """The catalog cannot be served."""


class CatalogMissingError(CatalogError):
    def __init__(self, path: Path):
        self.path = Path(path)
        super().__init__(
            f"Catalog file not found at '{self.path}'. "
            f"Build it first by running: {INGEST_COMMAND}"
        )


class CatalogInvalidError(CatalogError):
    """The Parquet file is corrupt, empty, or does not match the canonical schema."""


def _canonical(value: str) -> str:
    return _WS.sub(" ", unicodedata.normalize("NFC", value)).strip()


def _unique_sorted(values: list[str]) -> list[str]:
    """Case/whitespace-insensitive unique values, sorted, keeping one canonical spelling."""
    canonical: dict[str, str] = {}
    for value in sorted(values):  # sorted => deterministic spelling choice
        text = _canonical(value)
        if text:
            canonical.setdefault(text.casefold(), text)
    return [canonical[key] for key in sorted(canonical)]


@dataclass
class CatalogStore:
    df: pl.DataFrame
    by_id: dict[str, Restaurant]
    locations: list[str]
    cuisines: list[str]
    row_count: int

    @classmethod
    def from_parquet(cls, path: Path) -> CatalogStore:
        path = Path(path)
        if not path.exists():
            raise CatalogMissingError(path)
        try:
            df = pl.read_parquet(path)
        except Exception as exc:
            raise CatalogInvalidError(
                f"Catalog file '{path}' could not be read ({exc}). "
                f"Rebuild it by running: {INGEST_COMMAND}"
            ) from exc

        cls._validate(df, path)
        records = df.to_dicts()
        by_id = {row["id"]: Restaurant(**row) for row in records}

        locality = [
            row["location"] if row["location"] else row["listed_in_city"] for row in records
        ]
        locations = _unique_sorted([v for v in locality if v])
        cuisines = _unique_sorted([c for row in records for c in row["cuisines"]])

        store = cls(
            df=df,
            by_id=by_id,
            locations=locations,
            cuisines=cuisines,
            row_count=df.height,
        )
        store._warn_if_meta_disagrees(path)
        return store

    @staticmethod
    def _validate(df: pl.DataFrame, path: Path) -> None:
        missing = [c for c in CATALOG_SCHEMA if c not in df.columns]
        if missing:
            raise CatalogInvalidError(
                f"Catalog '{path}' is missing required columns: {', '.join(missing)}. "
                f"Rebuild it by running: {INGEST_COMMAND}"
            )
        for column, expected in CATALOG_SCHEMA.items():
            actual = df.schema[column]
            if actual != expected:
                raise CatalogInvalidError(
                    f"Catalog column '{column}' has type {actual}, expected {expected}. "
                    f"Rebuild it by running: {INGEST_COMMAND}"
                )
        if df.height == 0:
            raise CatalogInvalidError(
                f"Catalog '{path}' has no rows. Rebuild it by running: {INGEST_COMMAND}"
            )

    def _warn_if_meta_disagrees(self, path: Path) -> None:
        meta = read_meta(path)
        if meta is not None and meta.row_count != self.row_count:
            logger.warning(
                "catalog.meta.json says %d rows but the Parquet has %d; using the Parquet.",
                meta.row_count,
                self.row_count,
            )


def read_meta(catalog_path: Path) -> CatalogMeta | None:
    """Load the sibling ``catalog.meta.json`` if present and valid, else ``None``."""
    meta_file = meta_path_for(Path(catalog_path))
    if not meta_file.exists():
        return None
    try:
        return CatalogMeta.model_validate(json.loads(meta_file.read_text(encoding="utf-8")))
    except Exception as exc:
        logger.warning("Could not read %s: %s", meta_file, exc)
        return None

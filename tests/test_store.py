import polars as pl
import pytest

from app.catalog.store import (
    CatalogInvalidError,
    CatalogMissingError,
    CatalogStore,
)
from tests.conftest import write_fixture_catalog


def test_loads_store(catalog_path):
    store = CatalogStore.from_parquet(catalog_path)
    assert store.row_count == 5
    assert store.df.height == 5
    assert len(store.by_id) == 5
    for rid, restaurant in store.by_id.items():
        assert restaurant.id == rid
    jalsa = next(r for r in store.by_id.values() if r.name == "Jalsa")
    assert jalsa.cuisines == ["North Indian", "Chinese"]
    assert jalsa.rating == pytest.approx(4.1)
    assert jalsa.budget_band == "medium"


def test_locations_sorted_unique_with_fallback(catalog_path):
    store = CatalogStore.from_parquet(catalog_path)
    # Whitefield comes from listed_in_city fallback; the two Koramangala spellings collapse.
    assert store.locations == [
        "Banashankari",
        "Indiranagar",
        "Koramangala 5th Block",
        "Whitefield",
    ]


def test_cuisines_sorted_unique_case_insensitive(catalog_path):
    store = CatalogStore.from_parquet(catalog_path)
    assert store.cuisines == ["cafe", "Chinese", "Italian", "North Indian", "Thai"]


def test_missing_parquet_raises(tmp_path):
    with pytest.raises(CatalogMissingError) as exc:
        CatalogStore.from_parquet(tmp_path / "nope.parquet")
    assert "python -m app.catalog.ingest" in str(exc.value)


def test_corrupt_parquet_raises(tmp_path):
    bad = tmp_path / "bad.parquet"
    bad.write_text("not parquet")
    with pytest.raises(CatalogInvalidError):
        CatalogStore.from_parquet(bad)


def test_missing_column_names_the_column(tmp_path, catalog_path):
    pl.read_parquet(catalog_path).drop("rating").write_parquet(tmp_path / "x.parquet")
    with pytest.raises(CatalogInvalidError, match="rating"):
        CatalogStore.from_parquet(tmp_path / "x.parquet")


def test_wrong_dtype_names_the_column(tmp_path, catalog_path):
    df = pl.read_parquet(catalog_path).with_columns(pl.col("rating").cast(pl.String))
    df.write_parquet(tmp_path / "x.parquet")
    with pytest.raises(CatalogInvalidError, match="rating"):
        CatalogStore.from_parquet(tmp_path / "x.parquet")


def test_zero_rows_rejected(tmp_path, catalog_path):
    pl.read_parquet(catalog_path).clear().write_parquet(tmp_path / "x.parquet")
    with pytest.raises(CatalogInvalidError, match="no rows"):
        CatalogStore.from_parquet(tmp_path / "x.parquet")


def test_roundtrip_helper_is_deterministic(tmp_path):
    a = write_fixture_catalog(tmp_path / "a" / "c.parquet")
    b = write_fixture_catalog(tmp_path / "b" / "c.parquet")
    assert a.equals(b)

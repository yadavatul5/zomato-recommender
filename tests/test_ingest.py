import json
import math

import polars as pl
import pytest

from app.catalog import ingest
from app.catalog.ingest import (
    IngestError,
    build_catalog_frame,
    build_meta,
    derive_budget_band,
    parse_bool,
    parse_cost,
    parse_cuisines,
    parse_rating,
    parse_votes,
    truncate_dishes,
    write_catalog,
)
from app.catalog.schema import CATALOG_COLUMNS, Restaurant


def raw_row(**overrides):
    row = {
        "name": "Jalsa",
        "address": "942, 21st Main Road, Banashankari, Bangalore",
        "location": "Banashankari",
        "listed_in(city)": "Banashankari",
        "cuisines": "North Indian, Chinese",
        "rate": "4.1/5",
        "votes": 775,
        "approx_cost(for two people)": "800",
        "rest_type": "Casual Dining",
        "online_order": "Yes",
        "book_table": "No",
        "listed_in(type)": "Buffet",
        "dish_liked": "Pasta, Lunch Buffet",
    }
    row.update(overrides)
    return row


# --- parsers -------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4.1/5", 4.1),
        ("4.1 /5", 4.1),
        (" 4.1/5 ", 4.1),
        ("4.1 / 5", 4.1),
        ("4.1", 4.1),
        ("5/5", 5.0),
        ("0/5", 0.0),
        ("0", 0.0),
        ("3.45/5", 3.45),
        ("NEW", None),
        ("new", None),
        ("-", None),
        ("", None),
        (None, None),
        (float("nan"), None),
        (float("inf"), None),
        ("6/5", None),
        ("-1/5", None),
        ("abc/5", None),
        ("4.1/10", None),
        ("4,1/5", None),
    ],
)
def test_parse_rating(raw, expected):
    result = parse_rating(raw)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


def test_zero_rating_is_not_none():
    assert parse_rating("0/5") == 0.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("800", 800),
        ("1,200", 1200),
        ("1,200 ", 1200),
        ("10,00,000", 1000000),
        ("₹800", 800),
        ("Rs. 800", 800),
        ("800.0", 800),
        ("800.50", 800),
        (None, None),
        ("", None),
        ("N/A", None),
        ("-", None),
        ("0", None),
        ("-500", None),
        ("800-1000", None),
        (float("nan"), None),
    ],
)
def test_parse_cost(raw, expected):
    assert parse_cost(raw) == expected


@pytest.mark.parametrize(
    ("cost", "expected"),
    [(499, "low"), (500, "medium"), (1499, "medium"), (1500, "high"), (1, "low"), (None, None)],
)
def test_budget_band_boundaries(cost, expected):
    assert derive_budget_band(cost, 499, 1499) == expected


def test_budget_band_custom_thresholds():
    bands = [derive_budget_band(c, 300, 900) for c in (300, 301, 900, 901)]
    assert bands == ["low", "medium", "medium", "high"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("North Indian, Chinese", ["North Indian", "Chinese"]),
        ("North Indian,Chinese", ["North Indian", "Chinese"]),
        (",North Indian,, Chinese,", ["North Indian", "Chinese"]),
        ("Chinese, chinese, CHINESE", ["Chinese"]),
        (None, []),
        ("", []),
        (" , ", []),
        ("Rolls; Wraps", ["Rolls; Wraps"]),
    ],
)
def test_parse_cuisines(raw, expected):
    assert parse_cuisines(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Yes", True), ("yes", True), (" YES ", True), ("No", False), (None, False),
     ("", False), ("maybe", False)],
)
def test_parse_bool(raw, expected):
    assert parse_bool(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 0), (-5, 0), (12.7, 12), ("1,234", 1234), (float("nan"), 0), ("abc", 0), (775, 775)],
)
def test_parse_votes(raw, expected):
    assert parse_votes(raw) == expected


def test_truncate_dishes():
    assert truncate_dishes(None) is None
    assert truncate_dishes("  \n\t ") is None
    assert truncate_dishes("Pasta,\n\tLunch   Buffet") == "Pasta, Lunch Buffet"
    long = "x" * 300
    assert len(truncate_dishes(long)) == 120
    accented = "é" * 200
    assert truncate_dishes(accented) == "é" * 120


# --- pipeline ------------------------------------------------------------- #


def build(rows):
    return build_catalog_frame(rows, 499, 1499)


def test_nameless_rows_dropped():
    df = build([raw_row(name=None), raw_row(name="   "), raw_row(name="Keeper")])
    assert df["name"].to_list() == ["Keeper"]


def test_dedup_keeps_higher_votes():
    df = build([raw_row(votes=10, rate="3.0/5"), raw_row(votes=900, rate="4.5/5")])
    assert df.height == 1
    assert df["votes"][0] == 900
    assert df["rating"][0] == pytest.approx(4.5)


def test_dedup_key_ignores_case_and_whitespace():
    df = build([raw_row(name="Jalsa"), raw_row(name=" jalsa ", votes=1)])
    assert df.height == 1


def test_dedup_tie_breaks_on_rating_then_first_occurrence():
    df = build([raw_row(votes=5, rate="3.0/5"), raw_row(votes=5, rate="4.0/5")])
    assert df["rating"][0] == pytest.approx(4.0)

    df = build([
        raw_row(votes=5, rate="4.0/5", rest_type="First"),
        raw_row(votes=5, rate="4.0/5", rest_type="Second"),
    ])
    assert df["rest_type"][0] == "First"

    df = build([raw_row(votes=5, rate="NEW"), raw_row(votes=5, rate="1.0/5")])
    assert df["rating"][0] == pytest.approx(1.0)


def test_same_name_different_address_kept():
    df = build([raw_row(address="A"), raw_row(address="B")])
    assert df.height == 2


def test_empty_address_rows_separated_by_location():
    df = build([
        raw_row(address="", location="Indiranagar"),
        raw_row(address="", location="Koramangala"),
        raw_row(address=None, location="Indiranagar", votes=1),
    ])
    assert df.height == 2


def test_ids_are_stable_and_sorted():
    rows = [raw_row(name="Zed", address="z"), raw_row(name="alpha", address="a"),
            raw_row(name="Beta", address="b")]
    df = build(rows)
    assert df["id"].to_list() == ["r00001", "r00002", "r00003"]
    assert df["name"].to_list() == ["alpha", "Beta", "Zed"]
    assert build(list(reversed(rows))).equals(df)


def test_empty_result_raises():
    with pytest.raises(IngestError):
        build([raw_row(name=None)])


def test_missing_values_normalized():
    df = build([raw_row(
        rate="NEW", cuisines=None, dish_liked=None, rest_type="",
        **{"approx_cost(for two people)": None, "listed_in(type)": None, "listed_in(city)": None},
    )])
    row = df.row(0, named=True)
    assert row["rating"] is None
    assert row["cuisines"] == []
    assert row["dishes_liked"] is None
    assert row["rest_type"] is None
    assert row["cost_for_two"] is None
    assert row["budget_band"] is None
    assert row["listed_in_type"] == ""
    assert row["listed_in_city"] == ""
    Restaurant(**row)  # matches the canonical model


def test_nan_rating_never_reaches_parquet():
    df = build([raw_row(rate=float("nan"))])
    assert df["rating"].null_count() == 1
    assert not any(math.isnan(v) for v in df["rating"].drop_nulls().to_list())


def test_dishes_truncated_in_pipeline():
    df = build([raw_row(dish_liked="d" * 500)])
    assert len(df["dishes_liked"][0]) <= 120


def test_meta_locations_cuisines_and_thresholds():
    df = build([
        raw_row(name="A", location="Indiranagar", cuisines="Chinese, Cafe"),
        raw_row(name="B", location="", **{"listed_in(city)": "Whitefield"}, cuisines="chinese"),
    ])
    meta = build_meta(df, source_dataset="ds", source_revision="rev", low_max=499, medium_max=1499)
    assert meta.row_count == 2
    assert meta.locations == ["Indiranagar", "Whitefield"]
    assert meta.cuisines == ["Cafe", "Chinese"]
    assert (meta.budget_low_max, meta.budget_medium_max) == (499, 1499)


# --- output files --------------------------------------------------------- #

FORBIDDEN = {"reviews_list", "menu_item", "url", "phone"}


def test_write_catalog_outputs(tmp_path):
    rows = [raw_row(url="http://x", phone="123", reviews_list="[...]", menu_item="[]")]
    df = build(rows)
    meta = build_meta(df, source_dataset="ds", source_revision=None, low_max=499, medium_max=1499)
    path = tmp_path / "nested" / "catalog.parquet"
    write_catalog(df, meta, path)

    stored = pl.read_parquet(path)
    assert stored.columns == CATALOG_COLUMNS
    assert FORBIDDEN.isdisjoint(stored.columns)
    assert stored.schema["cuisines"] == pl.List(pl.String)

    meta_json = json.loads((tmp_path / "nested" / "catalog.meta.json").read_text())
    assert meta_json["row_count"] == 1
    assert meta_json["source_dataset"] == "ds"
    assert sorted(p.name for p in path.parent.iterdir()) == ["catalog.meta.json", "catalog.parquet"]


def test_failed_write_keeps_previous_catalog(tmp_path, monkeypatch):
    df = build([raw_row()])
    meta = build_meta(df, source_dataset="ds", source_revision=None, low_max=499, medium_max=1499)
    path = tmp_path / "catalog.parquet"
    write_catalog(df, meta, path)
    before = path.read_bytes()

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pl.DataFrame, "write_parquet", boom)
    with pytest.raises(OSError):
        write_catalog(build([raw_row(name="Other")]), meta, path)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_run_with_fake_loader(tmp_path, monkeypatch):
    from app.config import Settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        ingest, "load_raw_rows", lambda dataset_id, revision: (iter([raw_row()]), "abc")
    )
    settings = Settings(catalog_path=tmp_path / "data" / "catalog.parquet")
    meta = ingest.run(settings)
    assert meta.row_count == 1
    assert meta.source_revision == "abc"
    assert (tmp_path / "data" / "catalog.parquet").exists()

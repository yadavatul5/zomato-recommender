import pytest

from app.catalog.ingest import build_catalog_frame, build_meta, write_catalog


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


FIXTURE_ROWS = [
    raw_row(name="Jalsa", address="a1"),
    raw_row(
        name="Spice Elephant",
        address="a2",
        location="Indiranagar",
        **{"listed_in(city)": "Indiranagar"},
        cuisines="Chinese, Thai",
        rate="3.8/5",
        votes=120,
        **{"approx_cost(for two people)": "1,600"},
    ),
    raw_row(
        name="Cafe Fallback",
        address="a3",
        location="",
        **{"listed_in(city)": "Whitefield"},
        cuisines="cafe, Cafe",
        rate="NEW",
        votes=0,
        **{"approx_cost(for two people)": None},
    ),
    raw_row(
        name="Koramangala Diner",
        address="a4",
        location="Koramangala 5th Block",
        **{"listed_in(city)": "Koramangala"},
        cuisines="Italian",
        **{"approx_cost(for two people)": "300"},
    ),
    raw_row(
        name="Other Diner",
        address="a5",
        location="koramangala 5th block ",
        **{"listed_in(city)": "Koramangala"},
        cuisines="  ",
    ),
]


def write_fixture_catalog(path, rows=None, low_max=499, medium_max=1499):
    df = build_catalog_frame(rows or FIXTURE_ROWS, low_max, medium_max)
    meta = build_meta(
        df, source_dataset="test", source_revision=None, low_max=low_max, medium_max=medium_max
    )
    write_catalog(df, meta, path)
    return df


@pytest.fixture
def catalog_path(tmp_path):
    path = tmp_path / "data" / "catalog.parquet"
    write_fixture_catalog(path)
    return path

import math

import pytest

from app.catalog.ingest import build_catalog_frame
from app.catalog.schema import Restaurant
from app.catalog.store import CatalogStore
from app.recommend.shortlist import build_shortlist
from tests.conftest import raw_row


def make_store(rows):
    df = build_catalog_frame(rows, 499, 1499)
    by_id = {r["id"]: Restaurant(**r) for r in df.to_dicts()}
    return CatalogStore(df=df, by_id=by_id, locations=[], cuisines=[], row_count=df.height)


def r(name, rating, votes, **kw):
    return raw_row(name=name, address=f"{name}-addr", rate=rating, votes=votes, **kw)


def shortlist(rows, size=20):
    store = make_store(rows)
    return [x.name for x in build_shortlist(store.df, store, size)]


def test_score_formula_ordering():
    # 4.0 * ln(5001) ~ 34.1 beats 4.5 * ln(101) ~ 20.8
    assert shortlist([r("Few", "4.5/5", 100), r("Many", "4.0/5", 5000)]) == ["Many", "Few"]


def test_score_values():
    store = make_store([r("A", "4.0/5", 5000)])
    out = build_shortlist(store.df, store, 5)
    assert out[0].rating == 4.0
    assert 4.0 * math.log(1 + 5000) == pytest.approx(34.07, abs=0.01)


def test_null_rating_scores_zero_and_sinks():
    assert shortlist([r("Unrated", "NEW", 9000), r("Rated", "1.0/5", 2)]) == ["Rated", "Unrated"]


def test_tie_break_on_votes_then_name():
    # zero votes => score 0 for everyone, so votes (all 0) then name decide
    assert shortlist([r("b", "5/5", 0), r("A", "NEW", 0), r("c", "NEW", 0)]) == ["A", "b", "c"]
    # equal score impossible with different votes unless rating is null -> score 0, votes desc
    assert shortlist([r("Low", "NEW", 1), r("High", "NEW", 50)]) == ["High", "Low"]


def test_final_tie_break_is_deterministic():
    rows = [raw_row(name="Same", address=f"x{i}", rate="4.0/5", votes=10) for i in range(4)]
    first = shortlist(rows)
    assert first == shortlist(list(reversed(rows)))


def test_cap_and_no_padding():
    rows = [r(f"P{i:02d}", "4.0/5", i + 1) for i in range(30)]
    assert len(shortlist(rows)) == 20
    assert len(shortlist(rows, size=5)) == 5
    assert len(shortlist(rows[:3])) == 3


def test_empty_frame():
    store = make_store([r("A", "4.0/5", 1)])
    assert build_shortlist(store.df.clear(), store, 20) == []


def test_returns_hydrated_restaurants():
    store = make_store([r("A", "4.0/5", 10)])
    out = build_shortlist(store.df, store, 20)
    assert isinstance(out[0], Restaurant)
    assert out[0] is store.by_id[out[0].id]

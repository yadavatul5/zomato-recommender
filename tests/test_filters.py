import pytest

from app.catalog.ingest import build_catalog_frame
from app.recommend.filters import (
    RELAX_BUDGET_ADJACENT,
    RELAX_CUISINE_SUBSTRING,
    FilterPreferences,
    filter_restaurants,
)
from tests.conftest import raw_row

_counter = 0


def row(name=None, **overrides):
    """Synthetic raw row with a unique name/address unless given."""
    global _counter
    _counter += 1
    base = {"name": name or f"Place {_counter}", "address": f"addr {_counter}"}
    base.update(overrides)
    return raw_row(**base)


def cost(value):
    return {"approx_cost(for two people)": value}


def make_df(rows):
    return build_catalog_frame(rows, 499, 1499)


def names(result):
    return sorted(result.candidates["name"].to_list())


def run(rows, **prefs):
    return filter_restaurants(make_df(rows), FilterPreferences(**prefs))


# --- location ------------------------------------------------------------- #


def test_location_case_insensitive_and_trimmed():
    rows = [row("A", location="Banashankari"), row("B", location="Indiranagar")]
    for query in ("banashankari", " Banashankari ", "BANASHANKARI"):
        assert names(run(rows, location=query)) == ["A"]


def test_location_whitespace_collapsed():
    rows = [row("A", location="Koramangala 5th Block")]
    assert names(run(rows, location="koramangala   5th\u00a0block")) == ["A"]


def test_location_falls_back_to_listed_in_city_per_row():
    rows = [
        row("Fallback", location="", **{"listed_in(city)": "Whitefield"}),
        row("Own", location="Indiranagar", **{"listed_in(city)": "Whitefield"}),
    ]
    assert names(run(rows, location="Whitefield")) == ["Fallback"]


def test_location_unknown_or_metacharacters_match_nothing():
    rows = [row("A", location="Banashankari")]
    for query in ("Delhi", ".*", "%", "'; DROP TABLE x"):
        assert run(rows, location=query).candidates.height == 0


# --- cuisine -------------------------------------------------------------- #


def test_cuisine_whole_token_and_case():
    rows = [row("A", cuisines="North Indian, Chinese"), row("B", cuisines="Italian")]
    for query in ("Chinese", "chinese", "CHINESE"):
        assert names(run(rows, cuisine=query)) == ["A"]


def test_cuisine_does_not_match_partial_word_in_strict_mode():
    df = make_df([row("A", cuisines="Andhra")])
    strict = filter_restaurants(df, FilterPreferences(cuisine="and"), min_results=0)
    assert strict.candidates.height == 0
    assert strict.relaxations == []


def test_cuisine_whole_word_inside_token():
    rows = [row("A", cuisines="North Indian"), row("B", cuisines="South Indian"),
            row("C", cuisines="Fast Food")]
    assert names(run(rows, cuisine="Indian")) == ["A", "B"]
    assert names(run(rows, cuisine="Fast Food")) == ["C"]
    assert names(run(rows, cuisine="Food")) == ["C"]


def test_cuisine_metacharacters_are_literal():
    rows = [row("A", cuisines="C++"), row("B", cuisines="Chinese")]
    assert names(run(rows, cuisine="C++")) == ["A"]
    assert run(rows, cuisine="(Thai").candidates.height == 0


def test_cuisine_empty_list_never_matches():
    rows = [row("A", cuisines="")]
    assert run(rows, cuisine="Chinese").candidates.height == 0
    assert run(rows, location="Banashankari", cuisine="Chinese").relaxations == []


def test_cuisine_comma_input_is_or():
    rows = [row("A", cuisines="Chinese"), row("B", cuisines="Italian"), row("C", cuisines="Thai")]
    assert names(run(rows, cuisine="Chinese, Italian")) == ["A", "B"]


# --- rating --------------------------------------------------------------- #


def test_rating_filter_null_handling():
    rows = [row("Rated", rate="4.0/5"), row("Unrated", rate="NEW"), row("Zero", rate="0/5")]
    assert names(run(rows, location="Banashankari", min_rating=0)) == ["Rated", "Unrated", "Zero"]
    assert names(run(rows, location="Banashankari", min_rating=0.1)) == ["Rated"]


@pytest.mark.parametrize(
    ("rate", "min_rating", "included"),
    [("4.0/5", 4.0, True), ("3.95/5", 4.0, False), ("4.1/5", 4.1, True), ("5/5", 5.0, True),
     ("4.9/5", 5.0, False)],
)
def test_rating_comparison(rate, min_rating, included):
    result = run([row("A", rate=rate)], location="Banashankari", min_rating=min_rating)
    assert (result.candidates.height == 1) is included


# --- budget --------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw_cost", "band"),
    [("499", "low"), ("500", "medium"), ("1499", "medium"), ("1500", "high")],
)
def test_budget_band_boundaries(raw_cost, band):
    rows = [row("A", **cost(raw_cost))]
    for candidate in ("low", "medium", "high"):
        result = run(rows, location="Banashankari", budget=candidate)
        strict_hit = candidate == band
        assert (result.candidates.height == 1 and not result.relaxations) is strict_hit


def test_null_cost_excluded_only_when_budget_set():
    rows = [row("NoCost", **cost(None)), row("Cheap", **cost("200"))]
    assert names(run(rows, location="Banashankari")) == ["Cheap", "NoCost"]
    result = run(rows, location="Banashankari", budget="low")
    assert names(result) == ["Cheap"]
    # null cost stays excluded even under relaxation
    assert "NoCost" not in names(result)


def test_max_cost_filters_cost_for_two():
    rows = [
        row("Cheap", **cost("800")),
        row("Mid", **cost("1800")),
        row("Dear", **cost("3200")),
        row("NoCost", **cost(None)),
    ]
    result = run(rows, location="Banashankari", max_cost=2000)
    assert names(result) == ["Cheap", "Mid"]
    assert "NoCost" not in names(result)


def test_max_cost_relaxation_raises_the_ceiling():
    rows = filler(2, **cost("1800")) + filler(3, **cost("2600")) + filler(2, **cost("4200"))
    result = run(rows, location="Banashankari", max_cost=2000)
    assert result.relaxations == [RELAX_BUDGET_ADJACENT]
    assert result.candidates.height == 5
    assert result.candidates["cost_for_two"].max() <= 3000


# --- relaxation ----------------------------------------------------------- #


def filler(count, **overrides):
    return [row(**overrides) for _ in range(count)]


def test_no_relaxation_when_strict_has_enough():
    rows = filler(5, **cost("800"))
    result = run(rows, location="Banashankari", budget="medium")
    assert result.candidates.height == 5
    assert result.relaxations == []


def test_budget_relaxation_first_and_stops():
    rows = filler(2, **cost("300")) + filler(3, **cost("800")) + filler(2, **cost("3000"))
    result = run(rows, location="Banashankari", budget="low")
    assert result.relaxations == [RELAX_BUDGET_ADJACENT]
    assert result.candidates.height == 5  # low + medium, never high


def test_adjacent_bands_per_budget():
    rows = (filler(1, **cost("300")) + filler(1, **cost("800")) + filler(1, **cost("3000")))
    high = run(rows, location="Banashankari", budget="high")
    assert set(high.candidates["budget_band"]) == {"high", "medium"}
    medium = run(rows, location="Banashankari", budget="medium")
    assert set(medium.candidates["budget_band"]) == {"low", "medium", "high"}


def test_cuisine_substring_not_applied_when_budget_relaxation_suffices():
    rows = (
        filler(3, cuisines="Chinese", **cost("300"))
        + filler(2, cuisines="Chinese", **cost("800"))
        + filler(2, cuisines="Chineseish", **cost("300"))
    )
    result = run(rows, location="Banashankari", budget="low", cuisine="Chinese")
    assert result.relaxations == [RELAX_BUDGET_ADJACENT]
    assert result.candidates.height == 5
    assert "Chineseish" not in {c for cs in result.candidates["cuisines"] for c in cs}


def test_both_relaxations_recorded_in_order():
    rows = (
        filler(1, cuisines="Chinese", **cost("300"))
        + filler(1, cuisines="Chinese", **cost("800"))
        + filler(1, cuisines="Chineseish", **cost("300"))
        + filler(1, cuisines="Chineseish", **cost("800"))
        + filler(5, cuisines="Chinese", **cost("3000"))
    )
    result = run(rows, location="Banashankari", budget="low", cuisine="Chinese")
    assert result.relaxations == [RELAX_BUDGET_ADJACENT, RELAX_CUISINE_SUBSTRING]
    assert result.candidates.height == 4
    assert "high" not in set(result.candidates["budget_band"])


def test_cuisine_substring_alone_when_budget_not_given():
    rows = filler(1, cuisines="Chinese") + filler(1, cuisines="Chineseish")
    result = run(rows, location="Banashankari", cuisine="Chinese")
    assert result.relaxations == [RELAX_CUISINE_SUBSTRING]
    assert result.candidates.height == 2


def test_relaxation_never_drops_location_or_rating():
    rows = (
        filler(2, location="Indiranagar", cuisines="Chinese", **cost("800"))
        + filler(3, location="Banashankari", rate="2.0/5", cuisines="Chinese", **cost("800"))
        + filler(1, location="Banashankari", rate="4.5/5", cuisines="Chinese", **cost("300"))
        + filler(2, location="Banashankari", rate="4.5/5", cuisines="Chinese Cafe", **cost("3000"))
    )
    result = run(rows, location="Banashankari", budget="low", cuisine="chi", min_rating=4.0)
    candidates = result.candidates
    assert candidates.height > 0
    assert set(candidates["location"]) == {"Banashankari"}
    assert candidates["rating"].min() >= 4.0


def test_relaxation_threshold_independent_of_limit_and_not_padded():
    rows = filler(3, **cost("300")) + filler(1, **cost("800"))
    result = run(rows, location="Banashankari", budget="low")
    assert result.relaxations == [RELAX_BUDGET_ADJACENT]
    assert result.candidates.height == 4  # returned as-is, no padding


def test_relaxation_that_adds_nothing_is_not_recorded():
    rows = filler(2, **cost("300"))
    result = run(rows, location="Banashankari", budget="low")
    assert result.relaxations == []
    assert result.candidates.height == 2


def test_steps_skipped_when_their_preference_is_absent():
    rows = filler(2, cuisines="Chinese")
    assert run(rows, location="Banashankari").relaxations == []
    assert run(rows, location="Banashankari", cuisine="Chinese").relaxations == []


def test_relaxed_substring_ignores_short_terms():
    rows = [row("A", cuisines="Andhra")]
    result = run(rows, cuisine="an")
    assert result.candidates.height == 0
    assert result.relaxations == []


def test_substring_relaxation_matches_partial_word():
    rows = [row("A", cuisines="Indian")]
    result = run(rows, cuisine="Ind")
    assert names(result) == ["A"]
    assert result.relaxations == [RELAX_CUISINE_SUBSTRING]

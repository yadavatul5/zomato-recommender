import pytest

from app.catalog.schema import Restaurant
from app.config import Settings
from app.recommend.guard import (
    allowed_numbers,
    explanation_is_grounded,
    extract_numbers,
    summary_is_grounded,
    template_explanation,
    template_summary,
)
from app.recommend.models import RecommendationRequest

SETTINGS = Settings(_env_file=None)


def make(**kw) -> Restaurant:
    base = {
        "id": "r00001",
        "name": "Jalsa",
        "address": "942, 21st Main Road",
        "location": "Koramangala 5th Block",
        "listed_in_city": "Koramangala",
        "cuisines": ["North Indian", "Mughlai", "Chinese"],
        "rating": 4.1,
        "votes": 775,
        "cost_for_two": 800,
        "budget_band": "medium",
        "rest_type": "Casual Dining",
        "online_order": True,
        "book_table": True,
        "listed_in_type": "Buffet",
        "dishes_liked": "Pasta, Lunch Buffet",
    }
    base.update(kw)
    return Restaurant(**base)


def ok(text, r=None):
    return explanation_is_grounded(text, r or make(), SETTINGS)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("rated 4.1", [4.1]),
        ("rated 4.10", [4.1]),
        ("₹1,200 and Rs. 800", [1200.0, 800.0]),
        ("775 votes", [775.0]),
        ("4.1/5", [4.1, 5.0]),
        ("1,00,000", [100000.0]),
        ("4,1", [41.0]),
        ("no numbers here", []),
        ("800, and more", [800.0]),
        ("ends with 4.1.", [4.1]),
    ],
)
def test_extract_numbers(text, expected):
    assert extract_numbers(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Rated 4.1 from 775 votes.",
        "Rated 4.10.",
        "Rated 4.1/5 and costs ₹800 for two.",
        "Costs Rs. 800 or 800.",
        "It has 3 cuisines.",
        "Located in Koramangala 5th Block.",
        "Under ₹500 for two, or between ₹500 and ₹1,499.",
        "Starts at ₹1,500.",
        "No numbers at all.",
    ],
)
def test_accepts_own_numbers(text):
    assert ok(text) == (True, None)


def test_accepts_formats_of_cost_and_votes():
    r = make(cost_for_two=1200, votes=1200)
    for text in ("₹1,200", "1200", "Rs. 1,200", "1,200 votes"):
        assert ok(text, r)[0]


def test_zero_point_rating_variants():
    r = make(rating=4.0)
    for text in ("4", "4.0", "4.00"):
        assert ok(text, r)[0]


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("Rated 4.9.", 4.9),
        ("About 4 stars.", 4.0),
        ("Around ₹1,000 for two.", 1000.0),
        ("Established since 2015.", 2015.0),
        ("Has 800 votes", None),  # 800 equals the cost, so allowed
        ("Has 2 cuisines.", 2.0),
    ],
)
def test_rejects_foreign_numbers(text, bad):
    grounded, offending = ok(text)
    if bad is None:
        assert grounded
    else:
        assert not grounded
        assert offending == bad


def test_rejects_number_from_other_restaurant():
    other = make(id="r00002", rating=3.7, votes=4321, cost_for_two=950)
    mine = make()
    assert ok("Rated 3.7", mine)[0] is False
    assert ok("Rated 3.7", other)[0] is True
    assert 4321 not in allowed_numbers(mine, SETTINGS)


def test_null_fields_and_custom_thresholds():
    r = make(rating=None, cost_for_two=None, cuisines=[])
    assert ok("Rated 4.1", r)[0] is False
    custom = Settings(_env_file=None, budget_low_max=299, budget_medium_max=999)
    assert explanation_is_grounded("under ₹300", make(), custom)[0]
    assert not explanation_is_grounded("under ₹500", make(), custom)[0]


def test_summary_grounding():
    r1, r2 = make(), make(id="r00002", rating=3.7, votes=10, cost_for_two=950, name="B")
    req = RecommendationRequest(location="Banashankari", min_rating=4.0, limit=5)
    check = lambda t: summary_is_grounded(t, [r1, r2], 12, req, SETTINGS)  # noqa: E731
    assert check("2 options in Banashankari")  # returned count
    assert check("12 options match")  # candidate_count
    assert check("Minimum rating 4.0, up to 5 results")
    budget_req = RecommendationRequest(location="Banashankari", max_cost=2000)
    assert summary_is_grounded("Up to ₹2,000 for two", [r1, r2], 12, budget_req, SETTINGS)
    assert check("Costs from ₹800 to ₹950")  # numbers of returned restaurants
    assert not check("7 options match")


def _fixtures():
    return [
        make(),
        make(rating=None, cost_for_two=None, budget_band=None, cuisines=[], votes=0,
             rest_type=None, dishes_liked=None, online_order=False, book_table=False),
        make(rating=0.0, votes=0, cuisines=["Cafe"], location="", listed_in_city="Whitefield"),
        make(name="7th Heaven 24x7", cuisines=["Cafe 24"], rating=3.45, votes=1234567,
             cost_for_two=1000000),
    ]


@pytest.mark.parametrize("r", _fixtures())
def test_template_explanation_passes_guard(r):
    text = template_explanation(r)
    assert text.strip()
    assert explanation_is_grounded(text, r, SETTINGS) == (True, None)
    for banned in ("None", "nan", "₹None", "null"):
        assert banned not in text


def test_template_explanation_content():
    text = template_explanation(make())
    assert "Jalsa serves North Indian, Mughlai, Chinese in Koramangala 5th Block." in text
    assert "rated 4.1/5 from 775 votes" in text
    assert "₹800 for two" in text
    sparse = template_explanation(_fixtures()[1])
    assert sparse.startswith("Jalsa") and "rated" not in sparse and "₹" not in sparse
    assert "with  " not in sparse and "serves" not in sparse


def test_template_summary_passes_guard():
    req = RecommendationRequest(
        location="Koramangala 5th Block", cuisine="Chinese", budget="medium", min_rating=4.0
    )
    returned = [make(), make(id="r2", name="B")]
    for relax in ([], ["budget_adjacent"]):
        text = template_summary(req, relax, 2)
        assert summary_is_grounded(text, returned, 2, req, SETTINGS)
        assert "None" not in text
    assert "widened" in template_summary(req, ["budget_adjacent"], 2)
    assert "Here is 1 place" in template_summary(req, [], 1)


def test_template_summary_no_matches():
    req = RecommendationRequest(location="X", min_rating=5.0, budget="low", cuisine="Thai")
    text = template_summary(req, [], 0)
    assert text.startswith("No restaurants matched")
    assert "minimum rating 5.0" in text and "lowering the minimum rating" in text

"""Number guard (architecture 5.6) and deterministic template text.

Every number in an explanation must appear in that restaurant's own data. Words such as
"four stars" are not checked (a documented limit; the prompt asks for digits).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.catalog.schema import Restaurant
from app.config import Settings
from app.recommend.models import RecommendationRequest

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_PRECISION = 6

RATING_SCALE = 5


def _norm(value: float) -> float:
    return round(float(value), _PRECISION)


def extract_numbers(text: str) -> list[float]:
    """Digit sequences with optional commas and decimals, as numeric values.

    ``4.10 == 4.1`` and ``1,200 == 1200``. A leading ``₹`` or ``Rs.`` is not part of the
    number. Words are ignored.
    """
    numbers: list[float] = []
    for match in _NUMBER_RE.finditer(text or ""):
        numbers.append(float(match.group(0).replace(",", "")))
    return numbers


def _band_edges(settings: Settings) -> set[float]:
    return {
        _norm(settings.budget_low_max),
        _norm(settings.budget_medium_max),
        _norm(settings.budget_low_max + 1),
        _norm(settings.budget_medium_max + 1),
    }


def _numbers_in(*texts: str | None) -> set[float]:
    found: set[float] = set()
    for text in texts:
        if text:
            found.update(_norm(n) for n in extract_numbers(text))
    return found


def allowed_numbers(r: Restaurant, settings: Settings) -> set[float]:
    """Numbers that may appear in an explanation of ``r`` (and nothing from other places)."""
    allowed: set[float] = {_norm(RATING_SCALE), _norm(r.votes)}
    if r.rating is not None:
        allowed.add(_norm(r.rating))
    if r.cost_for_two is not None:
        allowed.add(_norm(r.cost_for_two))
    if r.cuisines:
        allowed.add(_norm(len(r.cuisines)))
    allowed |= _band_edges(settings)
    allowed |= _numbers_in(
        r.name,
        r.location,
        r.display_location,
        r.rest_type,
        r.listed_in_type,
        r.dishes_liked,
        *r.cuisines,
    )
    return allowed


def explanation_is_grounded(
    text: str, r: Restaurant, settings: Settings
) -> tuple[bool, float | None]:
    """``(True, None)`` if every number is allowed, else ``(False, first_offending_number)``."""
    allowed = allowed_numbers(r, settings)
    for number in extract_numbers(text):
        if _norm(number) not in allowed:
            return False, number
    return True, None


def summary_is_grounded(
    text: str,
    returned: Sequence[Restaurant],
    candidate_count: int,
    req: RecommendationRequest,
    settings: Settings,
) -> bool:
    allowed: set[float] = {
        _norm(len(returned)),
        _norm(candidate_count),
        _norm(req.min_rating),
        _norm(req.limit),
        _norm(RATING_SCALE),
    }
    allowed |= _band_edges(settings)
    # The summary may echo the user's own filter text (e.g. "7th Block").
    allowed |= _numbers_in(req.location, req.cuisine)
    if req.max_cost is not None:
        allowed.add(_norm(req.max_cost))
    for r in returned:
        allowed |= allowed_numbers(r, settings)
    return all(_norm(n) in allowed for n in extract_numbers(text))


# --------------------------------------------------------------------------- #
# Templates (built only from catalog values, so they pass the guard by construction)
# --------------------------------------------------------------------------- #


def _format_rating(rating: float) -> str:
    return repr(round(rating, 2))


def template_explanation(r: Restaurant) -> str:
    where = r.display_location
    first = r.name
    if r.cuisines:
        first += f" serves {', '.join(r.cuisines)}"
    if where:
        first += f" in {where}"
    sentences = [first + "."]

    rating_part = cost_part = None
    if r.rating is not None:
        rating_part = f"rated {_format_rating(r.rating)}/5"
        if r.votes > 0:
            rating_part += f" from {r.votes:,} votes"
    if r.cost_for_two is not None:
        cost_part = f"costs ₹{r.cost_for_two:,} for two"
    if rating_part and cost_part:
        sentences.append(f"It is {rating_part} and {cost_part}.")
    elif rating_part:
        sentences.append(f"It is {rating_part}.")
    elif cost_part:
        sentences.append(f"It {cost_part}.")
    if r.rest_type:
        sentences.append(f"Type: {r.rest_type}.")
    options = []
    if r.book_table:
        options.append("table booking")
    if r.online_order:
        options.append("online ordering")
    if options:
        sentences.append(f"Available: {' and '.join(options)}.")
    return " ".join(sentences)


def template_summary(req: RecommendationRequest, relaxations: Sequence[str], count: int) -> str:
    if count <= 0:
        reasons = []
        if req.location:
            reasons.append(f"location {req.location}")
        if req.cuisine:
            reasons.append(f"cuisine {req.cuisine}")
        if req.budget:
            reasons.append(f"{req.budget} budget")
        if req.max_cost is not None:
            reasons.append(f"budget up to ₹{req.max_cost:,} for two")
        if req.min_rating > 0:
            reasons.append(f"minimum rating {_format_rating(req.min_rating)}")
        filters = ", ".join(reasons) or "your filters"
        tips = ["lowering the minimum rating", "clearing the budget", "trying a broader cuisine"]
        return f"No restaurants matched {filters}. Try {', '.join(tips[:-1])}, or {tips[-1]}."

    noun = "place" if count == 1 else "places"
    parts = [f"Here {'is' if count == 1 else 'are'} {count} {noun}"]
    if req.cuisine:
        parts.append(f"serving {req.cuisine}")
    if req.location:
        parts.append(f"in {req.location}")
    if req.budget:
        parts.append(f"in the {req.budget} budget band")
    if req.max_cost is not None:
        parts.append(f"up to ₹{req.max_cost:,} for two")
    if req.min_rating > 0:
        parts.append(f"rated {_format_rating(req.min_rating)} or higher")
    text = " ".join(parts) + "."
    if relaxations:
        text += " Some filters were widened to find enough matches."
    return text

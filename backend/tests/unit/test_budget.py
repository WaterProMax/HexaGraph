from __future__ import annotations

from app.discussion.models import default_budget_for


def test_default_budget_scales_with_condition_review_cost() -> None:
    three = default_budget_for(3)
    assert three.max_rounds == 3
    assert three.max_tokens == 294_000
    assert three.max_wallclock_seconds == 780
    assert three.score_gap_threshold == 2.0

    four = default_budget_for(4)
    assert four.max_tokens == 486_000
    assert four.max_wallclock_seconds == 1125

    six = default_budget_for(6)
    assert six.max_tokens == 1_050_000
    assert six.max_wallclock_seconds == 2175


def test_default_budget_never_below_two_participants() -> None:
    one = default_budget_for(1)
    two = default_budget_for(2)
    assert one.max_tokens == two.max_tokens == 294_000
    assert one.max_wallclock_seconds == two.max_wallclock_seconds == 780


def test_default_budget_respects_max_rounds() -> None:
    budget = default_budget_for(4, max_rounds=2)
    assert budget.max_rounds == 2
    assert budget.max_tokens == (24_000 * 3 + 10_000 * 3 * 2) * 2 + 90_000

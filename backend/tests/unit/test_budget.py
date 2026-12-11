from __future__ import annotations

from app.discussion.models import default_budget_for


def test_default_budget_scales_with_proposers() -> None:
    three = default_budget_for(3)
    assert three.max_rounds == 3
    assert three.max_tokens == 129_000
    assert three.max_wallclock_seconds == 540
    assert three.score_gap_threshold == 2.0

    four = default_budget_for(4)
    assert four.max_tokens == 195_000
    assert four.max_wallclock_seconds == 795

    six = default_budget_for(6)
    assert six.max_tokens == 390_000
    assert six.max_wallclock_seconds == 1575


def test_default_budget_never_below_two_participants() -> None:
    one = default_budget_for(1)
    two = default_budget_for(2)
    assert one.max_tokens == two.max_tokens == 129_000
    assert one.max_wallclock_seconds == two.max_wallclock_seconds == 540


def test_default_budget_respects_max_rounds() -> None:
    budget = default_budget_for(4, max_rounds=2)
    assert budget.max_rounds == 2
    assert budget.max_tokens == (8_000 * 3 + 3_500 * 3 * 2) * 2 + 60_000
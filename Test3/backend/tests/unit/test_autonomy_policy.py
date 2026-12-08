from __future__ import annotations

import pytest

from app.policy.autonomy import decide, normalize_mode


@pytest.mark.parametrize(
    ("tier", "mode", "expected"),
    [
        ("A", "confirm", "allow"),
        ("A", "full", "allow"),
        ("B", "confirm", "ask"),
        ("B", "full", "allow"),
        ("C", "confirm", "deny"),
        ("C", "full", "deny"),
    ],
)
def test_decide_table(tier: str, mode: str, expected: str) -> None:
    assert decide(tier, mode) == expected


@pytest.mark.parametrize("value", [None, "", "FULL", "x", "confirm", True])
def test_normalize_mode_defaults_to_confirm(value: object) -> None:
    assert normalize_mode(value) == "confirm"


def test_normalize_mode_accepts_only_full() -> None:
    assert normalize_mode("full") == "full"

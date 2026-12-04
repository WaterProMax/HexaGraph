from __future__ import annotations

from typing import Literal

from app.tools.command_policy import Tier

Mode = Literal["confirm", "full"]
Decision = Literal["allow", "ask", "deny"]
DEFAULT_MODE: Mode = "confirm"


def normalize_mode(value: object) -> Mode:
    return "full" if value == "full" else "confirm"


def decide(tier: Tier, mode: Mode) -> Decision:
    if tier == "C":
        return "deny"
    if tier == "A":
        return "allow"
    return "allow" if mode == "full" else "ask"

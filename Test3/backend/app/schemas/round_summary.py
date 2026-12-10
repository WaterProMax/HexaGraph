from __future__ import annotations

from pydantic import BaseModel, Field


class ProposalSummary(BaseModel):
    """One bot's compressed proposal inside a round summary."""

    author: str = Field(max_length=40)
    total: float = 0
    scores: dict[str, float] = Field(default_factory=dict)
    strengths: list[str] = Field(default_factory=list, max_length=6)
    gaps: list[str] = Field(default_factory=list, max_length=6)
    key_points: list[str] = Field(default_factory=list, max_length=8)


class RoundSummary(BaseModel):
    """The only input a bot receives about the previous round in json_only mode."""

    round: int = 0
    consensus: list[str] = Field(default_factory=list, max_length=10)
    proposals: list[ProposalSummary] = Field(default_factory=list, max_length=8)
    unresolved: list[str] = Field(default_factory=list, max_length=12)
    next_focus: list[str] = Field(default_factory=list, max_length=6)
    directive: str = Field(default="", max_length=400)

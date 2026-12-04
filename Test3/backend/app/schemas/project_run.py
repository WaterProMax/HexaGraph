from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.workspace.local_run import RunConfig


class EnvironmentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    languages: list[str] = Field(max_length=12)
    summary: str = Field(max_length=1200)
    blockers: list[str] = Field(default_factory=list, max_length=20)
    config: RunConfig | None = None

    @model_validator(mode="after")
    def require_outcome(self):
        if self.config is None and not self.blockers:
            raise ValueError("a non-runnable project needs explicit blockers")
        if any(len(value) > 400 for value in [*self.languages, *self.blockers]):
            raise ValueError("analysis entries are too long")
        return self

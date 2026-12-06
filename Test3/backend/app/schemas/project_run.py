from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.workspace.local_run import RunConfig


class EnvironmentTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: Literal["python", "node", "go", "rust", "dotnet", "maven", "php", "static"]
    cwd: str = Field(default=".", min_length=1, max_length=256)
    purpose: Literal["application", "verification"] = "application"


class DevelopmentEnvironmentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    languages: list[str] = Field(max_length=12)
    summary: str = Field(min_length=1, max_length=1200)
    targets: list[EnvironmentTarget] = Field(max_length=40)
    blockers: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def bounded_entries(self):
        if any(len(value) > 400 for value in [*self.languages, *self.blockers]):
            raise ValueError("analysis entries are too long")
        if len({(target.runtime, target.cwd) for target in self.targets}) != len(self.targets):
            raise ValueError("environment targets must be unique")
        return self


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

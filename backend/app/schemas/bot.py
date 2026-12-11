from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, SecretStr

BotStatus = Literal["active", "archived"]
PrimaryDimension = Literal["value", "feasibility", "testability", "clarity"]


class BotSkillBinding(BaseModel):
    skill_id: str
    pinned_version: str


class BotInstance(BaseModel):
    bot_id: str
    display_name: str
    role_template: str
    provider_ref: str
    model: str
    slot: str
    secret_ref: str
    tool_policy: list[str]
    skill_bindings: list[BotSkillBinding]
    token_budget: int | None = Field(default=40_000)
    status: BotStatus = "active"
    # ``None`` follows the role template default; an explicit value pins the
    # bot's main review dimension.
    primary_dimension: PrimaryDimension | None = None


class BotCreate(BaseModel):
    display_name: str
    role_template: str
    provider_ref: str
    model: str
    slot: str
    secret_ref: str
    tool_policy: list[str] = Field(default_factory=list)
    skill_bindings: list[BotSkillBinding] = Field(default_factory=list)
    token_budget: int | None = 40_000
    primary_dimension: PrimaryDimension | None = None
    # Write-only: stored in the encrypted BotSecretStore, never in the DB payload.
    api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)


class BotPatch(BaseModel):
    display_name: str | None = None
    # Role is editable; changing it does not append a pin revision because the
    # pin only freezes model / provider / skill bindings.
    role_template: str | None = None
    provider_ref: str | None = None
    model: str | None = None
    slot: str | None = None
    secret_ref: str | None = None
    tool_policy: list[str] | None = None
    skill_bindings: list[BotSkillBinding] | None = None
    token_budget: int | None = None
    primary_dimension: PrimaryDimension | None = None
    # Write-only; empty string removes the stored key.
    api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    # status / bot_id are intentionally absent; archiving has its own endpoint
    # and the server owns the bot id.


__all__ = [
    "BotCreate",
    "BotInstance",
    "BotPatch",
    "BotSkillBinding",
    "BotStatus",
    "PrimaryDimension",
]
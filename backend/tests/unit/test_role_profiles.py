from __future__ import annotations

from app.discussion.role_profiles import (
    DIMENSIONS,
    check_dimension_coverage,
    resolve_primary_dimension,
    role_responsibility,
)
from app.schemas.bot import BotInstance


def _bot(
    name: str,
    role: str,
    dimension: str | None = None,
) -> BotInstance:
    return BotInstance(
        bot_id=f"{name}-id",
        display_name=name,
        role_template=role,
        provider_ref="dashscope",
        model="qwen-plus",
        slot="coder",
        secret_ref="DASHSCOPE_API_KEY",
        tool_policy=[],
        skill_bindings=[],
        primary_dimension=dimension,
    )


def test_role_defaults_and_explicit_override() -> None:
    assert resolve_primary_dimension(_bot("PM", "pm")) == "value"
    assert resolve_primary_dimension(_bot("Dev", "backend")) == "feasibility"
    assert resolve_primary_dimension(_bot("Coder", "coder")) == "feasibility"
    assert resolve_primary_dimension(_bot("QA", "qa")) == "testability"
    assert resolve_primary_dimension(_bot("Lead", "leader")) == "clarity"
    # Explicit configuration wins over the role default.
    assert resolve_primary_dimension(_bot("QA", "qa", "feasibility")) == "feasibility"
    # Unknown roles still receive a defined dimension.
    assert resolve_primary_dimension(_bot("Other", "developer")) == "clarity"


def test_coverage_reports_missing_and_duplicates() -> None:
    report = check_dimension_coverage(
        [_bot("PM", "pm"), _bot("PM2", "pm"), _bot("QA", "qa")]
    )
    assert report.covered == ["value", "testability"]
    assert report.missing == ["feasibility", "clarity"]
    assert report.duplicates == ["value"]
    assert report.duplicated["value"] == ["PM", "PM2"]


def test_full_coverage() -> None:
    report = check_dimension_coverage(
        [
            _bot("PM", "pm"),
            _bot("Dev", "backend"),
            _bot("QA", "qa"),
            _bot("Lead", "leader"),
        ]
    )
    assert report.covered == list(DIMENSIONS)
    assert report.missing == []
    assert report.duplicated == {}


def test_role_responsibility_is_conditional_on_dimension() -> None:
    assert "并发" in role_responsibility(_bot("Dev", "backend"))
    assert "验收标准" in role_responsibility(_bot("QA", "qa"))
    assert "核心痛点" in role_responsibility(_bot("PM", "pm"))
    assert "术语" in role_responsibility(_bot("Lead", "leader"))
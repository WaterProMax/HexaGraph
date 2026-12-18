from __future__ import annotations

import json

import pytest

from app.discussion.converge import should_converge
from app.discussion.driver import (
    _ballot_from,
    _parse_leader_output,
    _requirement_trace_issues,
)
from app.discussion.models import (
    BoundaryChallenge,
    CompletionCondition,
    ConditionEvidence,
    ConditionResult,
    DiscussionBudget,
    DiscussionRoundState,
    DiscussionSession,
    RequirementScopeItem,
    ReviewBallot,
    ScopeSource,
    default_budget_for,
)
from app.discussion.requirement_scope import (
    adopted_scope,
    assert_final_requirement_gate,
    assert_scope_adopted,
    build_requirement_report,
    initial_scope,
    new_supplement,
    normalize_scope,
    repair_review_ballot,
    report_with_limit,
    scope_safety_issues,
    validate_condition_results,
)

ORIGINAL = "做一个作业规划应用，必须支持离线查看，首版不做社交。"


def payload(*, include_condition: bool = True, blocking: bool = True):
    items = [
        {
            "item_id": "R-001",
            "kind": "R",
            "text": "支持离线查看作业",
            "source": {
                "source_type": "user_original",
                "source_id": "original",
                "excerpt": "必须支持离线查看",
            },
            "blocking": blocking,
        },
        {
            "item_id": "X-001",
            "kind": "X",
            "text": "首版不包含社交",
            "source": {
                "source_type": "user_original",
                "source_id": "original",
                "excerpt": "首版不做社交",
            },
        },
        {
            "item_id": "A-001",
            "kind": "A",
            "text": "假设主要用户在手机端使用",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": False,
        },
    ]
    conditions = []
    if include_condition:
        conditions.append(
            {
                "condition_id": "C-R-001",
                "item_id": "R-001",
                "question": "离线查看是否有功能与验收证据？",
                "evidence_types": ["proposal_section"],
                "minimum_required": True,
                "blocking": blocking,
                "stage": "round",
            }
        )
    return {"items": items, "conditions": conditions}


def record() -> DiscussionSession:
    base = DiscussionSession(
        session_id="s1",
        project_id="p1",
        leader_bot_id="leader",
        participant_bot_ids=["alice", "bob"],
        requirement_text=ORIGINAL,
        requirement_snapshot_hash="hash",
        status="draft",
        current_round=0,
        budget=DiscussionBudget(),
        protocol_version=2,
    )
    scope = normalize_scope(
        payload(), previous=initial_scope(base), supplements=[], actor="leader"
    )
    scope = scope.model_copy(update={"status": "ready"})
    base.requirement_scope = scope
    base.scope_versions = [scope]
    return base


def adopted_record() -> DiscussionSession:
    value = record()
    scope = value.requirement_scope.model_copy(update={"status": "adopted"})
    value.requirement_scope = scope
    value.scope_versions = [scope]
    value.adopted_scope_version = scope.version
    value.current_round = 1
    value.status = "cross_review"
    return value


def ballot(record: DiscussionSession, *, verdict: str = "pass", evidence: bool = True) -> ReviewBallot:
    scope = adopted_scope(record)
    assert scope is not None
    return ReviewBallot(
        reviewer_bot_id="bob",
        proposal_id="p-a",
        scores={"features": 5, "acceptance": 5, "risks": 5, "dependencies": 5},
        score_justification={key: "高分不能替代条件证据" for key in ["features", "acceptance", "risks", "dependencies"]},
        hard_gate_results={
            "coverage": True,
            "conflicts_closed_or_recorded": True,
            "evidence_complete": True,
        },
        dissent_items=[],
        boundary_version=scope.version,
        condition_results=[
            ConditionResult(
                condition_id=condition.condition_id,
                verdict=verdict,
                evidence=[
                    ConditionEvidence(
                        artifact_id="p-a",
                        section="功能清单",
                        excerpt="R-001 离线查看",
                    )
                ]
                if evidence
                else [],
                rationale="有具体证据" if verdict == "pass" else "仍有具体缺项",
            )
            for condition in scope.conditions
        ],
    )


def test_scope_requires_real_user_source_and_nonempty_requirement() -> None:
    base = record()
    bad = payload()
    bad["items"][0]["source"]["excerpt"] = "必须支持在线社交"
    with pytest.raises(ValueError, match="source"):
        normalize_scope(bad, previous=base.requirement_scope, supplements=[], actor="leader")
    with pytest.raises(ValueError, match="no requirement items"):
        normalize_scope({"items": []}, previous=base.requirement_scope, supplements=[], actor="leader")


def test_revision_preserves_ids_records_diff_and_restores_minimum_conditions() -> None:
    base = record()
    supplement = new_supplement("补充：离线数据至少保存七天", "leader")
    revised_payload = payload(include_condition=False, blocking=False)
    revised_payload["items"][0]["text"] = "支持离线查看并保存七天"
    revised_payload["items"][0]["source"] = {
        "source_type": "user_supplement",
        "source_id": supplement.supplement_id,
        "excerpt": "至少保存七天",
    }
    revised = normalize_scope(
        revised_payload,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    assert revised.version == base.requirement_scope.version + 1
    assert revised.items[0].item_id == "R-001"
    assert revised.items[0].history[-1].change == "modified"
    assert revised.change_summary.changed == ["R-001"]
    assert {condition.condition_id for condition in revised.conditions} >= {
        "C-R-001",
        "C-X-001",
        "C-A-001",
    }
    offline = next(condition for condition in revised.conditions if condition.condition_id == "C-R-001")
    assert offline.minimum_required is True
    assert offline.blocking is True  # model cannot downgrade R to unblock completion


def test_new_session_cannot_start_without_adopting_latest_scope() -> None:
    value = record()
    with pytest.raises(ValueError, match="not_adopted"):
        assert_scope_adopted(value)
    adopted = adopted_record()
    assert_scope_adopted(adopted)
    adopted.requirement_scope = adopted.requirement_scope.model_copy(
        update={"version": 2, "status": "ready"}
    )
    with pytest.raises(ValueError, match="revision_not_adopted"):
        assert_scope_adopted(adopted)


def test_review_rejects_missing_conditions_fake_excerpt_and_old_boundary() -> None:
    value = adopted_record()
    body = "功能清单\nR-001 离线查看"
    valid = ballot(value)
    validate_condition_results(valid, value, proposal_body=body)
    with pytest.raises(ValueError, match="incomplete"):
        validate_condition_results(
            valid.model_copy(update={"condition_results": []}), value, proposal_body=body
        )
    empty_excerpt = valid.model_copy(
        update={
            "condition_results": [
                result.model_copy(
                    update={
                        "evidence": [
                            ConditionEvidence(
                                artifact_id="p-a", section="功能清单", excerpt=""
                            )
                        ]
                    }
                )
                for result in valid.condition_results
            ]
        }
    )
    with pytest.raises(ValueError, match="nonempty_proposal_excerpt"):
        validate_condition_results(empty_excerpt, value, proposal_body=body)
    with pytest.raises(ValueError, match="not_in_proposal"):
        validate_condition_results(valid, value, proposal_body="不相关正文")
    with pytest.raises(ValueError, match="mismatch"):
        validate_condition_results(
            valid.model_copy(update={"boundary_version": 999}), value, proposal_body=body
        )


def test_review_repair_keeps_the_vote_and_demotes_missing_or_fake_evidence() -> None:
    value = adopted_record()
    body = "功能清单\nR-001 离线查看"
    missing = ballot(value).model_copy(update={"condition_results": []})
    repaired = repair_review_ballot(missing, value, proposal_body=body)
    assert len(repaired.condition_results) == len(value.requirement_scope.conditions)
    assert all(item.verdict == "insufficient" for item in repaired.condition_results)
    validate_condition_results(repaired, value, proposal_body=body)

    fake = ballot(value)
    fake = fake.model_copy(
        update={
            "condition_results": [
                result.model_copy(
                    update={
                        "evidence": [
                            ConditionEvidence(
                                artifact_id="p-a", section="功能清单", excerpt="不存在"
                            )
                        ]
                    }
                )
                for result in fake.condition_results
            ]
        }
    )
    repaired_fake = repair_review_ballot(fake, value, proposal_body=body)
    assert all(item.verdict == "insufficient" for item in repaired_fake.condition_results)
    validate_condition_results(repaired_fake, value, proposal_body=body)


def test_high_scores_never_replace_requirement_evidence() -> None:
    value = adopted_record()
    missing = ballot(value, evidence=False)
    with pytest.raises(ValueError, match="requires_proposal_evidence"):
        validate_condition_results(missing, value, proposal_body="R-001 离线查看")
    report = build_requirement_report(value, [], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}])
    state = DiscussionRoundState(
        current_round=1,
        tokens_used=0,
        elapsed_seconds=0,
        dissent_items=[],
        expected_reviews=2,
        received_reviews=2,
        review_quorum_met=True,
        all_required_hard_gates_pass=True,
        hard_gate_pass_counts=[4],
        dimension_scores={"features": 5.0},
        dimension_spreads={},
        score_spread=0.0,
        budget=value.budget,
        requirement_report=report,
    )
    assert should_converge(state)[0] == "revise"
    passed = ballot(value)
    report = build_requirement_report(
        value, [passed], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    )
    state.requirement_report = report
    assert report["ready"] is True
    assert should_converge(state)[0] == "submit_human"


def test_bot_can_challenge_a_boundary_omission_and_force_user_decision() -> None:
    """A reviewer is not limited to ticking the clarifier's list."""
    value = adopted_record()
    proposals = [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    challenged = ballot(value).model_copy(
        update={
            "boundary_challenges": [
                BoundaryChallenge(
                    item_id="R-001",
                    challenge="原始需求还要求未成年人须监护人授权，边界清单遗漏了该要求",
                    severity="blocking",
                    requires_user=True,
                )
            ]
        }
    )
    report = build_requirement_report(value, [challenged], proposals)
    assert report["ready"] is False
    assert report["user_decisions"]
    state = DiscussionRoundState(
        current_round=1,
        tokens_used=0,
        elapsed_seconds=0,
        dissent_items=[],
        expected_reviews=2,
        received_reviews=2,
        review_quorum_met=True,
        all_required_hard_gates_pass=True,
        hard_gate_pass_counts=[3],
        budget=value.budget,
        requirement_report=report,
    )
    assert should_converge(state)[0] == "ask_user"


def test_requires_user_challenge_overrides_a_passed_blocking_q_item() -> None:
    value = adopted_record()
    scope = value.requirement_scope
    assert scope is not None
    item = RequirementScopeItem(
        item_id="Q-001",
        kind="Q",
        text="是否允许跨校交易尚未确定",
        source=ScopeSource(
            source_type="model_inferred", source_id="clarifier", excerpt=""
        ),
        blocking=True,
    )
    condition = CompletionCondition(
        condition_id="C-Q-001",
        item_id="Q-001",
        question="用户是否已明确跨校范围？",
        blocking=True,
        stage="round",
    )
    scope = scope.model_copy(
        update={
            "items": [*scope.items, item],
            "conditions": [*scope.conditions, condition],
        }
    )
    value.requirement_scope = scope
    value.scope_versions = [scope]
    challenged = ballot(value).model_copy(
        update={
            "boundary_challenges": [
                BoundaryChallenge(
                    item_id="Q-001",
                    challenge="跨校范围是模型默认口径，需要用户确认。",
                    severity="medium",
                    requires_user=True,
                )
            ]
        }
    )
    report = build_requirement_report(
        value, [challenged], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    )
    assert report["ready"] is False
    assert report["user_decisions"]
    row = next(item for item in report["items"] if item["condition_id"] == "C-Q-001")
    assert row["status"] == "user_decision"


def test_answered_question_cannot_be_reopened_as_a_user_decision() -> None:
    from app.discussion.models import ScopeResolution

    value = adopted_record()
    scope = value.requirement_scope
    assert scope is not None
    supplement = new_supplement("仅限本校的交易。", "leader").model_copy(
        update={"used_in_version": scope.version}
    )
    resolution = ScopeResolution(
        question_item_id="Q-001",
        source=ScopeSource(
            source_type="user_supplement",
            source_id=supplement.supplement_id,
            excerpt="仅限本校",
        ),
        resolved_content="仅限本校交易",
        answer_status="complete",
        resolved_in_version=scope.version,
    )
    item = RequirementScopeItem(
        item_id="Q-001",
        kind="Q",
        text="是否仅限本校交易？",
        source=ScopeSource(
            source_type="model_inferred", source_id="clarifier", excerpt=""
        ),
        blocking=False,
        disposition="answered",
        resolution=resolution,
    )
    condition = CompletionCondition(
        condition_id="C-Q-001",
        item_id="Q-001",
        question="已答问题是否还有新的用户裁决？",
        blocking=False,
        stage="round",
    )
    scope = scope.model_copy(
        update={
            "items": [*scope.items, item],
            "conditions": [*scope.conditions, condition],
            "supplements": [*scope.supplements, supplement],
        }
    )
    value.requirement_scope = scope
    value.scope_versions = [scope]
    challenged = ballot(value).model_copy(
        update={
            "boundary_challenges": [
                BoundaryChallenge(
                    item_id="Q-001",
                    challenge="学号核验方式仍需用户确认。",
                    severity="blocking",
                    requires_user=True,
                )
            ]
        }
    )
    report = build_requirement_report(
        value, [challenged], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    )
    assert report["ready"] is True
    assert report["user_decisions"] == []

    with_evidence = ballot(value).model_copy(
        update={
            "boundary_challenges": [
                BoundaryChallenge(
                    item_id="Q-001",
                    challenge="新补充允许跨校，与仅限本校冲突。",
                    severity="blocking",
                    requires_user=True,
                    evidence="新补充：现允许跨校交易。",
                )
            ]
        }
    )
    reopened = build_requirement_report(
        value, [with_evidence], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    )
    assert reopened["ready"] is False
    assert reopened["user_decisions"]


def test_user_decision_and_round_limit_have_deterministic_actions() -> None:
    value = adopted_record()
    proposals = [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    undecided = ballot(value, verdict="user_decision", evidence=False)
    report = build_requirement_report(value, [undecided], proposals)
    state = DiscussionRoundState(
        current_round=1,
        tokens_used=0,
        elapsed_seconds=0,
        dissent_items=[],
        expected_reviews=2,
        received_reviews=2,
        review_quorum_met=True,
        all_required_hard_gates_pass=True,
        hard_gate_pass_counts=[4],
        dimension_scores={},
        dimension_spreads={},
        score_spread=0.0,
        budget=value.budget,
        requirement_report=report,
    )
    assert should_converge(state)[0] == "ask_user"
    value.current_round = value.budget.max_rounds
    report = build_requirement_report(value, [], proposals)
    state.current_round = value.current_round
    state.requirement_report = report
    assert should_converge(state)[0] == "submit_human"
    assert "未完成" in should_converge(state)[1]
    assert report_with_limit(value, report)["recommended_action"] == "submit_unfinished"


def test_requirement_completion_still_needs_the_existing_score_gate() -> None:
    value = adopted_record()
    value.budget = DiscussionBudget(score_gap_threshold=2)
    proposals = [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    report = build_requirement_report(value, [ballot(value)], proposals)
    state = DiscussionRoundState(
        current_round=1,
        tokens_used=0,
        elapsed_seconds=0,
        dissent_items=[],
        expected_reviews=2,
        received_reviews=2,
        review_quorum_met=True,
        all_required_hard_gates_pass=True,
        hard_gate_pass_counts=[3],
        dimension_scores={},
        dimension_spreads={},
        score_spread=9.0,
        budget=value.budget,
        requirement_report=report,
    )
    assert report["ready"] is True
    assert should_converge(state)[0] == "revise"
    state.current_round = value.budget.max_rounds
    assert should_converge(state)[0] == "submit_human"
    assert "评分门槛" in should_converge(state)[1]


def test_two_bot_advisory_reports_unfinished_without_auto_extra_rounds() -> None:
    value = adopted_record()
    report = build_requirement_report(value, [], [])
    state = DiscussionRoundState(
        current_round=1,
        tokens_used=0,
        elapsed_seconds=0,
        dissent_items=[],
        expected_reviews=1,
        received_reviews=1,
        review_quorum_met=True,
        all_required_hard_gates_pass=True,
        hard_gate_pass_counts=[3],
        budget=value.budget,
        discussion_mode="two_bot_advisory",
        requirement_report=report,
    )
    assert report["ready"] is False
    action, reason = should_converge(state)
    assert action == "submit_human"
    assert "未完成" in reason


def test_leader_trace_accepts_sections_array_and_single_section() -> None:
    value = adopted_record()
    spec = "## 功能列表\nR-001 离线查看\n## 本版不做\nX-001 不包含社交"
    valid = {
        "requirement_trace": [
            {"item_id": "R-001", "sections": ["功能列表"], "covered": True},
            {"item_id": "X-001", "section": "本版不做", "covered": True},
        ]
    }
    assert _requirement_trace_issues(value, spec, valid) == []
    missing = {
        "requirement_trace": [
            {"item_id": "R-001", "covered": True},
            {"item_id": "X-001", "sections": ["本版不做"], "covered": True},
        ]
    }
    assert any("缺少覆盖状态或章节" in issue for issue in _requirement_trace_issues(value, spec, missing))


def test_final_review_is_bound_to_exact_body_and_scope() -> None:
    value = adopted_record()
    body = "功能清单\nR-001 离线查看\nX-001 不包含社交"
    verdict = ballot(value)
    summary = [
        {
            "reviewer_bot_id": "carol",
            "boundary_version": value.adopted_scope_version,
            "condition_results": [
                result.model_copy(
                    update={
                        "evidence": [
                            ConditionEvidence(
                                artifact_kind="final_spec",
                                artifact_id="final_spec",
                                section="功能清单",
                                excerpt="R-001 离线查看",
                            )
                        ]
                    }
                ).model_dump()
                for result in verdict.condition_results
            ],
            "boundary_challenges": [],
        }
    ]
    report = build_requirement_report(
        value, [], [], post_review_summary=summary, final_body=body
    )
    assert report["ready"] is True
    value.final_requirement_report = report
    assert_final_requirement_gate(value, body)
    with pytest.raises(ValueError, match="stale"):
        assert_final_requirement_gate(value, body + "\n新增未复验内容")
    with pytest.raises(ValueError, match="post_review_blocked"):
        assert_final_requirement_gate(
            value.model_copy(
                update={"checkpoint": {"synthesis_stage": "post_review_blocked"}}
            ),
            body,
        )

    wrong_kind_summary = [{
        **summary[0],
        "condition_results": [
            {
                **result,
                "evidence": [{**result["evidence"][0], "artifact_kind": "proposal"}],
            }
            for result in summary[0]["condition_results"]
        ],
    }]
    wrong_kind = build_requirement_report(
        value, [], [], post_review_summary=wrong_kind_summary, final_body=body
    )
    assert wrong_kind["ready"] is False


def test_default_budget_covers_protocol_two_clarification_and_condition_reviews() -> None:
    budget = default_budget_for(3)
    assert budget.max_tokens == 294_000
    assert budget.max_wallclock_seconds is not None
    assert budget.max_wallclock_seconds >= 600


def test_ballot_normalization_accepts_real_model_condition_variants() -> None:
    value = adopted_record()
    scope = adopted_scope(value)
    assert scope is not None
    ballot_value = _ballot_from(
        {
            "scores": {
                "value": 4,
                "feasibility": 4,
                "testability": 4,
                "clarity": 4,
            },
            "score_justification": {
                "value": "直接覆盖 R-001 的离线场景。",
                "feasibility": "只依赖本地缓存。",
                "testability": "可在断网时验证。",
                "clarity": "功能编号清晰。",
            },
            "hard_gate_results": {
                "coverage": True,
                "conflicts_closed_or_recorded": True,
                "evidence_complete": True,
            },
            "condition_results": [
                {
                    "item_id": "R-001",
                    "verdict": "passed",
                    "evidence": [
                        {"section": "功能清单", "excerpt": "断网时仍可查看"}
                    ],
                    "rationale": "方案给出了离线查看。",
                }
            ],
        },
        "bob",
        "p-a",
        conditions=scope.conditions,
        boundary_version=scope.version,
    )
    assert ballot_value is not None
    result = ballot_value.condition_results[0]
    assert result.condition_id == "C-R-001"
    assert result.verdict == "pass"
    assert result.evidence[0].artifact_id == "p-a"
    assert ballot_value.boundary_version == scope.version


def test_round_pass_is_not_zeroed_by_another_reviewers_insufficient_repair() -> None:
    value = adopted_record()
    passing = ballot(value)
    insufficient = passing.model_copy(
        update={
            "reviewer_bot_id": "carol",
            "condition_results": [
                result.model_copy(
                    update={
                        "verdict": "insufficient",
                        "evidence": [],
                        "rationale": "评审未返回该完成条件的结论，按证据不足处理。",
                    }
                )
                for result in passing.condition_results
            ],
        }
    )
    report = build_requirement_report(
        value,
        [passing, insufficient],
        [{"proposal_id": "p-a", "body_md": "功能清单\nR-001 离线查看\nX-001 不包含社交"}],
    )
    assert report["ready"] is True
    assert all(
        item["status"] == "pass" for item in report["items"] if item["blocking"]
    )
    assert not any(
        "评审未返回" in reason
        for item in report["items"]
        for reason in item["reasons"]
    )


_SPEC = (
    "## 功能列表\n- F-01 R-001 离线查看。\n"
    "## 本版不做\nX-001 不包含社交。\n"
    "需求覆盖追踪：R-001、X-001。\n"
)


def test_trace_tolerates_whitespace_in_keys_ids_and_sections() -> None:
    value = adopted_record()
    verdict = {
        "requirement_trace": [
            {
                " item_id ": " R-001 ",
                "sections": " 功能列表 ",
                "coverage": "covered",
            },
            {
                "itemId": "X-001",
                "section": ["本版不做"],
                "covered": "true",
            },
        ]
    }
    assert _requirement_trace_issues(value, _SPEC, verdict) == []


def test_trace_normalization_does_not_turn_unknown_or_false_into_pass() -> None:
    value = adopted_record()
    duplicate = {
        "requirement_trace": [
            {"item_id": "R-001", "sections": ["功能列表"], "covered": True},
            {"item_id": "R-001", "sections": ["功能列表"], "covered": True},
            {"item_id": "X-999", "sections": ["本版不做"], "covered": True},
        ]
    }
    issues = _requirement_trace_issues(value, _SPEC, duplicate)
    assert any("重复" in issue for issue in issues)
    assert any("未知" in issue for issue in issues)
    assert any("X-001" in issue for issue in issues)

    false_coverage = {
        "requirement_trace": [
            {"item_id": "R-001", "sections": ["功能列表"], "covered": False},
            {"item_id": "X-001", "sections": ["本版不做"], "covered": "covered"},
        ]
    }
    issues = _requirement_trace_issues(value, _SPEC, false_coverage)
    assert "R-001 未被 Leader 标记为覆盖" in issues

    assert _requirement_trace_issues(value, _SPEC, {}) == ["缺少 requirement_trace"]


def test_leader_output_parser_persists_the_normalized_trace() -> None:
    verdict = {
        "ok": True,
        "reason": "覆盖完成",
        "dissent_items": [],
        "requirement_trace": [
            {" item_id": " R-001 ", " sections": ["功能列表"], "covered": True},
            {"item_id": "X-001", "sections": ["本版不做"], "covered": "covered"},
        ],
    }
    text = _SPEC + "\n```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```"
    spec, parsed = _parse_leader_output(text)
    assert spec == _SPEC.strip()
    assert parsed is not None
    trace = parsed["requirement_trace"]
    assert trace[0]["item_id"] == "R-001"
    assert trace[0]["covered"] is True
    assert trace[1]["sections"] == ["本版不做"]
    assert parsed["trace_diagnostics"] == []
    assert _requirement_trace_issues(adopted_record(), spec, parsed) == []


def test_trace_whitespace_entry_with_real_scope_id_is_valid() -> None:
    value = adopted_record()
    scope = value.requirement_scope
    assert scope is not None
    r10 = next(item for item in scope.items if item.item_id == "R-001").model_copy(
        update={"item_id": "R-010"}
    )
    scope = scope.model_copy(update={"items": [*scope.items, r10]})
    value.requirement_scope = scope
    value.scope_versions = [scope]
    spec = (
        "## 功能列表\n- F-01 R-001 离线查看。\n- F-02 R-010 多端查看。\n"
        "## 本版不做\nX-001 不包含社交。\n"
    )
    verdict = {
        "requirement_trace": [
            {" item_id": " R-010 ", "sections": ["功能列表"], "covered": True},
            {"item_id": "R-001", "sections": ["功能列表"], "covered": True},
            {"itemId": "X-001", "sections": "本版不做", "covered": "true"},
        ]
    }
    assert _requirement_trace_issues(value, spec, verdict) == []


@pytest.mark.parametrize(
    "entries",
    [
        [
            {"item_id": "R-001", "covered": True, "sections": ["功能列表"]},
            {
                "item_id": "R-001",
                "itemId": "X-001",
                "covered": True,
                "sections": ["功能列表"],
            },
        ],
        [
            {"item_id": "R-001", "covered": True, "sections": ["功能列表"]},
            {
                "item_id": "R-001",
                "covered": True,
                "coverage": False,
                "sections": ["功能列表"],
            },
        ],
        [
            {"item_id": "R-001", "covered": True, "sections": ["功能列表"]},
            {
                "item_id": "R-001",
                "covered": True,
                "section": "功能列表",
                "sections": ["本版不做"],
            },
        ],
    ],
)
def test_trace_rejects_conflicting_aliases_and_duplicate_keys(entries) -> None:
    value = adopted_record()
    verdict = {"requirement_trace": entries}
    issues = _requirement_trace_issues(value, _SPEC, verdict)
    assert any("冲突" in issue for issue in issues), issues


def test_trace_conflict_diagnostics_are_order_independent_and_persist() -> None:
    value = adopted_record()

    def verdict(order: list[str]) -> dict:
        entry = {
            "item_id": "R-001",
            "itemId": "X-001",
            "covered": True,
            "coverage": False,
            "section": "功能列表",
            "sections": ["本版不做"],
        }
        return {
            "requirement_trace": [
                {key: entry[key] for key in order},
                {"item_id": "X-001", "sections": ["本版不做"], "covered": True},
            ]
        }

    keys = [
        "item_id",
        "itemId",
        "covered",
        "coverage",
        "section",
        "sections",
    ]
    first = _requirement_trace_issues(value, _SPEC, verdict(keys))
    second = _requirement_trace_issues(value, _SPEC, verdict(list(reversed(keys))))
    assert first == second
    assert any("item_id 字段冲突" in issue for issue in first)
    assert any("覆盖状态字段冲突" in issue for issue in first)
    assert any("章节字段冲突" in issue for issue in first)

    raw_text = (
        '{"ok": true, "reason": "自查", "dissent_items": [], '
        '"requirement_trace": ['
        '{"item_id": "R-001", "covered": true, "sections": ["功能列表"]},'
        '{"item_id": "X-001", "covered": true, "sections": ["本版不做"], "item_id": "R-001"}'
        "]}"
    )
    text = _SPEC + "\n```json\n" + raw_text + "\n```"
    spec, parsed = _parse_leader_output(text)
    assert parsed is not None
    assert parsed["trace_diagnostics"]
    repeated = _requirement_trace_issues(value, spec, parsed)
    assert repeated == _requirement_trace_issues(value, spec, parsed)
    assert any("冲突" in issue for issue in repeated)


def test_trace_checks_real_section_membership_and_id_boundaries() -> None:
    value = adopted_record()
    scope = value.requirement_scope
    assert scope is not None
    r10 = next(item for item in scope.items if item.item_id == "R-001").model_copy(
        update={"item_id": "R-010"}
    )
    scope = scope.model_copy(update={"items": [*scope.items, r10]})
    value.requirement_scope = scope
    value.scope_versions = [scope]
    spec = (
        "## 功能列表\n- F-01 R-010 多端查看。\n"
        "## 本版不做\nX-001 不包含社交。\n"
    )
    verdict = {
        "requirement_trace": [
            {"item_id": "R-001", "sections": ["功能列表"], "covered": True},
            {"item_id": "R-010", "sections": ["伪造章节"], "covered": True},
            {"item_id": "X-001", "sections": ["功能列表"], "covered": True},
        ]
    }
    issues = _requirement_trace_issues(value, spec, verdict)
    assert any("R-001 未在终稿正文出现" in issue for issue in issues)
    assert any("R-010 引用不存在或伪造的章节" in issue for issue in issues)
    assert any("X-001 引用的章节正文与追踪项不匹配" in issue for issue in issues)


def test_trace_rejects_unknown_fields_and_invalid_types() -> None:
    value = adopted_record()
    verdict = {
        "requirement_trace": [
            {
                "item_id": "R-001",
                "covered": True,
                "sections": ["功能列表"],
                "extra": "ignored?",
            },
            {"item_id": "X-001", "covered": "maybe", "sections": [123]},
        ]
    }
    issues = _requirement_trace_issues(value, _SPEC, verdict)
    assert any("未知字段" in issue for issue in issues)
    assert any("覆盖状态类型非法" in issue for issue in issues)
    assert any("章节数组包含非字符串" in issue for issue in issues)


def test_unverified_answered_question_stays_open_even_with_supplement() -> None:
    base = record()
    value = payload()
    value["items"].append(
        {
            "item_id": "Q-002",
            "kind": "Q",
            "text": "已确认：仅限本校。仍然缺少：学校名称是自由填写还是预设列表？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": True,
            "disposition": "open",
        }
    )
    supplement = new_supplement("退款可在预约开始前申请。", "leader")
    normalized = normalize_scope(
        value,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    question = next(item for item in normalized.items if item.item_id == "Q-002")
    assert question.blocking is True
    assert question.disposition == "open"
    condition = next(
        item for item in normalized.conditions if item.condition_id == "C-Q-002"
    )
    assert condition.blocking is True
    assert "Q-002" in normalized.change_summary.unresolved


def test_nonblocking_question_is_not_upgraded_and_model_claim_needs_evidence() -> None:
    base = record()
    value = payload()
    value["items"].append(
        {
            "item_id": "Q-003",
            "kind": "Q",
            "text": "已确认：仅限本校。",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": False,
            "disposition": "answered",
        }
    )
    supplement = new_supplement("退款规则待定。", "leader")
    normalized = normalize_scope(
        value,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    question = next(item for item in normalized.items if item.item_id == "Q-003")
    assert question.blocking is False
    assert question.disposition == "open"
    assert question.resolution is None


def test_answered_question_with_verified_source_is_archived_and_linked() -> None:
    base = record()
    value = payload()
    supplement = new_supplement(
        "仅限本校，允许校友使用，不强制学校邮箱。", "leader"
    )
    value["items"].append(
        {
            "item_id": "R-002",
            "kind": "R",
            "text": "仅限本校并允许校友使用，不强制学校邮箱",
            "source": {
                "source_type": "user_supplement",
                "source_id": supplement.supplement_id,
                "excerpt": "仅限本校，允许校友使用，不强制学校邮箱。",
            },
            "blocking": True,
        }
    )
    value["items"].append(
        {
            "item_id": "Q-001",
            "kind": "Q",
            "text": "是否仅限本校，是否允许校友使用，是否强制学校邮箱？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": True,
            "disposition": "answered",
            "resolution": {
                "question_item_id": "Q-001",
                "source": {
                    "source_type": "user_supplement",
                    "source_id": supplement.supplement_id,
                    "excerpt": "仅限本校，允许校友使用，不强制学校邮箱。",
                },
                "resolved_content": "仅限本校，允许校友使用，不强制学校邮箱",
                "answer_status": "complete",
            },
        }
    )
    normalized = normalize_scope(
        value,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    question = next(item for item in normalized.items if item.item_id == "Q-001")
    assert question.disposition == "answered"
    assert question.blocking is False
    assert question.resolution is not None
    assert question.resolution.answer_status == "complete"
    assert question.resolution.resolved_in_version == normalized.version
    condition = next(
        item for item in normalized.conditions if item.condition_id == "C-Q-001"
    )
    assert condition.blocking is False
    assert "Q-001" not in normalized.change_summary.unresolved
    rule = next(item for item in normalized.items if item.item_id == "R-002")
    assert "Q-001" in rule.resolves_question_ids
    assert scope_safety_issues(normalized) == []


def test_partial_question_answer_only_closes_answered_part() -> None:
    base = record()
    value = payload()
    supplement = new_supplement(
        "一次预约只能填写一个监护人手机号，提交后不能修改。", "leader"
    )
    value["items"].append(
        {
            "item_id": "Q-001",
            "kind": "Q",
            "text": "一次预约能填写几个监护人手机号？取消后授权是否失效？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": True,
            "disposition": "answered",
            "resolution": {
                "question_item_id": "Q-001",
                "source": {
                    "source_type": "user_supplement",
                    "source_id": supplement.supplement_id,
                    "excerpt": "一次预约只能填写一个监护人手机号，提交后不能修改。",
                },
                "resolved_content": "一次只能填一个监护人手机号且提交后不可修改",
                "answer_status": "complete",
            },
        }
    )
    normalized = normalize_scope(
        value,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    question = next(item for item in normalized.items if item.item_id == "Q-001")
    assert question.blocking is True
    assert question.disposition == "open"
    assert question.resolution is not None
    assert question.resolution.answer_status == "partial"
    assert "取消" in question.resolution.remaining_question
    assert "Q-001" in normalized.change_summary.unresolved


def test_unrelated_quote_cannot_resolve_a_question() -> None:
    base = record()
    value = payload()
    supplement = new_supplement("预约开始前取消可退款。", "leader")
    value["items"].append(
        {
            "item_id": "Q-001",
            "kind": "Q",
            "text": "未成年人预约需要怎样的监护人授权？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": True,
            "disposition": "answered",
            "resolution": {
                "question_item_id": "Q-001",
                "source": {
                    "source_type": "user_supplement",
                    "source_id": supplement.supplement_id,
                    "excerpt": "预约开始前取消可退款。",
                },
                "resolved_content": "已确认监护人授权",
                "answer_status": "complete",
            },
        }
    )
    normalized = normalize_scope(
        value,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    question = next(item for item in normalized.items if item.item_id == "Q-001")
    assert question.blocking is True
    assert question.disposition == "open"
    assert question.resolution is None
    assert scope_safety_issues(normalized) == []


def test_replacement_opinion_records_history_and_new_question() -> None:
    from app.discussion.models import ScopeResolution

    base = record()
    first = payload()
    supplement = new_supplement("仅限本校。", "leader").model_copy(update={"used_in_version": 1})
    resolution = ScopeResolution(
        question_item_id="Q-001",
        source=ScopeSource(
            source_type="user_supplement",
            source_id=supplement.supplement_id,
            excerpt="仅限本校",
        ),
        resolved_content="仅限本校",
        answer_status="complete",
        resolved_in_version=1,
    )
    first["items"].append(
        {
            "item_id": "Q-001",
            "kind": "Q",
            "text": "是否仅限本校？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": False,
            "disposition": "answered",
            "resolution": resolution.model_dump(),
        }
    )
    v1 = normalize_scope(
        first,
        previous=base.requirement_scope,
        supplements=[supplement],
        actor="leader",
    )
    second_supp = new_supplement("后续更正：允许跨校交易。", "leader")
    second = payload()
    second["items"][0]["text"] = "允许跨校交易"
    second["items"][0]["source"] = {
        "source_type": "user_supplement",
        "source_id": second_supp.supplement_id,
        "excerpt": "允许跨校交易",
    }
    second["items"].append(
        {
            "item_id": "Q-001",
            "kind": "Q",
            "text": "是否仅限本校？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": False,
            "disposition": "answered",
            "resolution": resolution.model_dump(),
        }
    )
    second["items"].append(
        {
            "item_id": "Q-002",
            "kind": "Q",
            "text": "是否允许跨校交易？",
            "source": {"source_type": "model_inferred", "source_id": "clarifier"},
            "blocking": True,
            "disposition": "open",
            "replaces_item_id": "Q-001",
        }
    )
    v2 = normalize_scope(
        second,
        previous=v1,
        supplements=[*v1.supplements, second_supp],
        actor="leader",
    )
    updated_rule = next(item for item in v2.items if item.item_id == "R-001")
    assert updated_rule.text == "允许跨校交易"
    assert updated_rule.history[-1].change == "modified"
    new_question = next(item for item in v2.items if item.item_id == "Q-002")
    assert new_question.replaces_item_id == "Q-001"
    archived = next(item for item in v1.items if item.item_id == "Q-001")
    assert archived.text == "是否仅限本校？"
    assert archived.resolution is not None


def test_rx_dispositions_and_extra_conditions_cannot_downgrade() -> None:
    base = record()
    for disposition in ("accepted", "answered", "resolved"):
        value = payload(blocking=False)
        value["items"][0]["disposition"] = disposition
        value["items"][1]["disposition"] = disposition
        value["conditions"] = [
            {
                "condition_id": "C-R-001",
                "item_id": "R-001",
                "question": "降级条件",
                "blocking": False,
                "minimum_required": False,
                "stage": "round",
            },
            {
                "condition_id": "EXTRA-R-001",
                "item_id": "R-001",
                "question": "额外条件",
                "blocking": False,
                "minimum_required": False,
                "stage": "round",
            },
        ]
        normalized = normalize_scope(
            value,
            previous=base.requirement_scope,
            supplements=[],
            actor="leader",
        )
        r = next(item for item in normalized.items if item.item_id == "R-001")
        x = next(item for item in normalized.items if item.item_id == "X-001")
        assert r.blocking is True and x.blocking is True
        for item_id in ("R-001", "X-001"):
            condition = next(
                c for c in normalized.conditions if c.condition_id == f"C-{item_id}"
            )
            assert condition.blocking is True
            assert condition.minimum_required is True
        assert scope_safety_issues(normalized) == []


def test_non_mandatory_email_is_not_rewritten_as_a_prohibition() -> None:
    base = record()
    supplement = new_supplement("不强制学校邮箱。", "leader")
    value = payload()
    value["items"].append(
        {
            "item_id": "X-002",
            "kind": "X",
            "text": "禁止使用学校邮箱",
            "source": {
                "source_type": "user_supplement",
                "source_id": supplement.supplement_id,
                "excerpt": "不强制学校邮箱",
            },
        }
    )
    with pytest.raises(ValueError, match="non-mandatory"):
        normalize_scope(
            value,
            previous=base.requirement_scope,
            supplements=[supplement],
            actor="leader",
        )
    value["items"][-1]["kind"] = "R"
    value["items"][-1]["text"] = "必须使用学校邮箱"
    with pytest.raises(ValueError, match="non-mandatory"):
        normalize_scope(
            value,
            previous=base.requirement_scope,
            supplements=[supplement],
            actor="leader",
        )


def test_old_unsafe_adopted_scope_requires_revalidation_before_approval() -> None:
    from app.workflow.admission import WorkflowRejected, assert_phase_admission

    value = adopted_record()
    scope = value.requirement_scope
    assert scope is not None
    unsafe_items = [
        item.model_copy(update={"blocking": False, "disposition": "answered"})
        if item.item_id == "R-001"
        else item
        for item in scope.items
    ]
    unsafe_conditions = [
        condition.model_copy(update={"blocking": False})
        if condition.condition_id == "C-R-001"
        else condition
        for condition in scope.conditions
    ]
    unsafe_scope = scope.model_copy(
        update={"items": unsafe_items, "conditions": unsafe_conditions}
    )
    value.requirement_scope = unsafe_scope
    value.scope_versions = [unsafe_scope]
    report = build_requirement_report(
        value, [ballot(value)], [{"proposal_id": "p-a", "body_md": "R-001 离线查看"}]
    )
    assert report["ready"] is False
    assert report["scope_revalidation_required"] is True
    assert report["scope_safety_issues"]
    assert any(row["blocking"] for row in report["items"] if row["item_id"] == "R-001")
    value.final_requirement_report = {
        "decision_body_sha256": __import__("hashlib").sha256(b"body").hexdigest(),
        "boundary_version": value.adopted_scope_version,
        "ready": True,
        "post_review_blocked": False,
    }
    with pytest.raises(ValueError, match="scope_revalidation_required"):
        assert_final_requirement_gate(value, "body")
    value.status = "approved"
    decision = value.decision_package
    assert decision is None
    # Admission also fails closed even if a final report claims ready.
    value.decision_package = __import__(
        "app.discussion.models", fromlist=["DecisionPackage"]
    ).DecisionPackage(
        decision_id="d",
        session_id=value.session_id,
        requirement_snapshot_hash="h",
        proposal_ids=[],
        dissent_items=[],
        hard_gate_summary={},
        body_md="body",
        sha256="0" * 64,
    )
    with pytest.raises(WorkflowRejected):
        assert_phase_admission("design", discussion=value)

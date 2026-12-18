from __future__ import annotations

import copy

from app.docs.checks import check_design, design_diagnostics
from app.schemas.docs import (
    DesignDoc,
    Interface,
    Issue,
    Module,
    SpecDoc,
    SpecItem,
)


def _spec(**overrides) -> SpecDoc:
    features = overrides.pop(
        "features",
        [
            SpecItem(
                code="F-01",
                kind="功能",
                title="座位查询",
                scenario="S1",
                priority="P0",
                impact="核心",
                acceptance=["显示座位"],
                sources=["初步做法"],
            ),
            SpecItem(
                code="F-02",
                kind="功能",
                title="预约",
                scenario="S1",
                priority="P1",
                impact="核心",
                acceptance=["生成预约"],
                sources=["初步做法"],
            ),
        ],
    )
    return SpecDoc(
        chapters=["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
        users=[{"id": "U-01", "profile": "学生"}],
        scenarios=[{"code": "S1", "title": "查询座位"}],
        features=features,
        nonfunc=[
            SpecItem(
                code="N-01",
                kind="非功能",
                title="时延",
                scenario="S1",
                priority="P1",
                impact="体验",
                acceptance=["2 秒内"],
                sources=["初步做法"],
            )
        ],
        out_of_scope=overrides.pop(
            "out_of_scope", [{"code": "X-001", "text": "在线支付"}]
        ),
        open_questions=overrides.pop("open_questions", []),
        review_followup=[],
        **overrides,
    )


def _module(code="M1", *, sources=None, depends=None, responsibility="返回座位", name="查询", provides=None, data=None):
    return Module(
        code=code,
        name=name,
        responsibility=responsibility,
        sources=["F-01"] if sources is None else sources,
        provides=list(provides or []),
        depends_on=list(depends or []),
        data=list(data or []),
    )


def _design(modules=None, interfaces=None, **overrides) -> DesignDoc:
    return DesignDoc(
        chapters=overrides.pop(
            "chapters", ["概述", "模块", "接口", "数据", "决策", "预案", "附录"]
        ),
        modules=modules
        if modules is not None
        else [
            _module("M1", provides=["C1"]),
            _module("M2", sources=["F-01", "F-02"], depends=["M1"]),
        ],
        interfaces=interfaces
        if interfaces is not None
        else [
            Interface(code="C1", provider="M1", consumers=["M2"])
        ],
        **overrides,
    )


def test_valid_design_with_non_feature_sources_and_no_cycle_passes() -> None:
    spec = _spec(
        out_of_scope=[{"code": "X-001", "text": "学号核验"}],
        open_questions=[{"code": "Q-01", "text": "待定"}],
    )
    design = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02", "N-01", "S1", "U-01", "X-001", "Q-01"],
                provides=["C1"],
            ),
            _module("M2", sources=["F-01"], depends=["M1"]),
        ]
    )
    issues = [Issue(code="I-01", status="采纳", text="已定", proposers=["开发"])]
    assert check_design(design, spec, issues) == []
    assert design_diagnostics(design, spec, issues) == []


def test_duplicate_and_empty_module_and_interface_ids_fail_before_dict_merge() -> None:
    spec = _spec()
    design = _design(
        modules=[
            _module("M1", provides=["C1"]),
            _module("M1", sources=["F-01", "F-02"]),
            _module("", sources=["F-01", "F-02"], depends=["M9"]),
        ],
        interfaces=[
            Interface(code="C1", provider="M1", consumers=["M2"]),
            Interface(code="C1", provider="M1", consumers=["M2"]),
            Interface(code="", provider="M1", consumers=[]),
        ],
    )
    diagnostics = design_diagnostics(design, spec, [])
    codes = {item["code"] for item in diagnostics}
    assert "duplicate_module_id" in codes
    assert "empty_module_id" in codes
    assert "duplicate_interface_id" in codes
    assert "empty_interface_id" in codes


def test_self_dependency_and_multiple_cycles_return_real_stable_paths() -> None:
    spec = _spec()
    design = _design(
        modules=[
            _module("M1", sources=["F-01", "F-02"], depends=["M2", "M3", "M1"], provides=["C1", "C2"]),
            _module("M2", depends=["M1"]),
            _module("M3", depends=["M1"]),
            _module("M4", provides=["C3"]),
        ],
        interfaces=[
            Interface(code="C1", provider="M1", consumers=["M2"]),
            Interface(code="C2", provider="M1", consumers=["M3"]),
            Interface(code="C3", provider="M4", consumers=["M4"]),
        ],
    )
    diagnostics = design_diagnostics(design, spec, [])
    cycles = [item for item in diagnostics if item["code"] == "module_cycle"]
    messages = [item["message"] for item in cycles]
    assert messages == [
        "模块依赖成环: M1 -> M2 -> M1",
        "模块依赖成环: M1 -> M3 -> M1",
    ]
    assert any(item["code"] == "self_dependency" for item in diagnostics)
    for item in cycles:
        assert item["related_modules"] == ["M1", item["related_modules"][1]]
        assert item["field_path"] == "modules[].depends_on"
        assert item["suggested_scope"] == item["related_modules"]
        assert any("相关边" in evidence for evidence in item["evidence"])
    # Swapping module order does not change the cycle conclusions.
    reordered = copy.deepcopy(design)
    reordered.modules = list(reversed(reordered.modules))
    reordered_diags = design_diagnostics(reordered, spec, [])
    assert [
        item["message"]
        for item in reordered_diags
        if item["code"] == "module_cycle"
    ] == messages


def test_unknown_sources_missing_coverage_and_interface_endpoints_fail() -> None:
    spec = _spec()
    design = _design(
        modules=[
            _module("M1", sources=["F-01", "F-999"], provides=[]),
        ],
        interfaces=[
            Interface(code="C1", provider="M9", consumers=[]),
            Interface(code="C2", provider="M1", consumers=["M8"]),
        ],
    )
    diagnostics = design_diagnostics(design, spec, [])
    codes = [item["code"] for item in diagnostics]
    assert "unknown_source" in codes
    assert "missing_feature_coverage" in codes
    assert "interface_not_declared" in codes
    assert "unknown_interface_provider" in codes
    assert "interface_no_consumers" in codes
    assert "unknown_interface_consumer" in codes
    assert any(item["code"] == "missing_feature_coverage" and item["object"] == "F-02" for item in diagnostics)
    missing_source = next(item for item in diagnostics if item["code"] == "unknown_source")
    assert missing_source["object"] == "M1"
    assert missing_source["field_path"] == "modules[0].sources[1]"
    assert "F-999" in " ".join(missing_source["evidence"])


def test_out_of_scope_negation_mixed_sentences_and_interface_contradiction() -> None:
    spec = _spec(out_of_scope=[{"code": "X-003", "text": "学号核验"}])
    negated = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="处理本校学生/校友自我声明校验（无学号核验）",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert not any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(negated, spec, [])
    )

    explicit_negative = _design(
        modules=[
            _module("M1", sources=["F-01", "F-02"], responsibility="本期不做学号核验", provides=["C1"]),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert not any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(explicit_negative, spec, [])
    )

    positive = _design(
        modules=[
            _module("M1", sources=["F-01", "F-02"], responsibility="实现学号核验并返回结果", provides=["C1"]),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    diags = design_diagnostics(positive, spec, [])
    violation = next(item for item in diags if item["code"] == "out_of_scope_implementation")
    assert violation["object"] == "M1"
    assert violation["field_path"] == "modules[0].responsibility"
    assert "X-003" in violation["message"]
    assert violation["related_modules"] == ["M1"]
    assert any("学号核验" in evidence for evidence in violation["evidence"])

    mixed = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="不做学号核验，但新增学号核验接口",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(mixed, spec, [])
    )

    contradiction = _design(
        modules=[
            _module("M1", sources=["F-01", "F-02"], responsibility="不做学号核验", provides=["C1"]),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[
            Interface(
                code="C1",
                provider="M1",
                consumers=["M2"],
                outputs=[
                    {
                        "name": "student_verify",
                        "type": "string",
                        "required": True,
                        "description": "返回学号核验结果",
                    }
                ],
            )
        ],
    )
    diags = design_diagnostics(contradiction, spec, [])
    iface_violation = next(
        item for item in diags if item["code"] == "out_of_scope_implementation"
    )
    assert iface_violation["object"] == "C1"
    assert "interfaces[0].outputs[0].description" == iface_violation["field_path"]
    assert iface_violation["related_interfaces"] == ["C1"]
    assert set(iface_violation["related_modules"]) == {"M1", "M2"}


def test_approved_scope_ids_are_valid_sources_only_when_supplied() -> None:
    spec = _spec()
    design = _design(
        modules=[
            _module("M1", sources=["F-01", "F-02", "N-01", "R-001", "A-002"], provides=["C1"]),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert any(
        item["code"] == "unknown_source"
        for item in design_diagnostics(design, spec, [])
    )
    assert design_diagnostics(
        design, spec, [], extra_sources={"R-001", "A-002"}
    ) == []


def test_explanatory_out_of_scope_sentence_does_not_flag_core_words() -> None:
    spec = _spec(
        out_of_scope=[
            {
                "code": "X-002",
                "text": "不做跨校市场与多校租户：不做跨校商品可见、搜索与交易，本版以单校实例承载，不预留多校数据模型。",
            },
            {
                "code": "X-003",
                "text": "不做学号核验与学校邮箱强制核验，学校邮箱仅作可选联系方式。",
            },
        ]
    )
    design = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="本校列表与关键词搜索；学校邮箱为可选联系方式，不做学号核验",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert not any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(design, spec, [])
    )
    cross_school = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="实现跨校市场与多校租户",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(cross_school, spec, [])
    )


def test_payment_vs_refund_state_boundary_samples() -> None:
    spec = _spec(
        out_of_scope=[
            {
                "code": "X-005",
                "text": "真实支付通道对接与自动打款，仅记录退款状态",
            },
            {"code": "X-001", "text": "在线支付"},
        ]
    )
    refund_only = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="取消后生成待退款记录，仅记录退款状态，不接入真实支付通道",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert not any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(refund_only, spec, [])
    )

    real_payment = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="接入真实支付通道并自动打款",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    assert any(
        item["code"] == "out_of_scope_implementation"
        for item in design_diagnostics(real_payment, spec, [])
    )

    synonym = _design(
        modules=[
            _module(
                "M1",
                sources=["F-01", "F-02"],
                responsibility="接入微信支付与支付宝完成下单",
                provides=["C1"],
            ),
            _module("M2", depends=["M1"]),
        ],
        interfaces=[Interface(code="C1", provider="M1", consumers=["M2"])],
    )
    messages = [item["message"] for item in design_diagnostics(synonym, spec, [])]
    assert any("在线支付" in message for message in messages)

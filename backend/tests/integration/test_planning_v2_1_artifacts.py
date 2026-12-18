"""04A ownership and 04B artifact registry."""

from __future__ import annotations

from app.discussion.planning_v2_1 import build_registry, derive_artifacts
from app.schemas.docs import DesignDoc, WorkPackage
from app.schemas.planning_v2 import PackageAssignment, PackagesOutput, StrategyOutput


def _assignment(code: str, paths: list[str], *, deps: list[str] | None = None, indexes: list[str] | None = None) -> dict:
    return PackageAssignment(
        package_code=code,
        scope=f"{code} 负责一块可检查结果",
        exclusions=[],
        acceptance_indexes=indexes or [],
        collaborators=[],
        deliverables=["给下游一个可检查结果"],
        dependencies=deps or [],
        write_ownership=paths,
        completion_criteria=["结果可被下游使用"],
        complexity="低",
        complexity_reason="单一职责",
        implementation_owner=code,
        verification_owner=code,
        integration_owner=code,
    ).model_dump()


def _packages() -> PackagesOutput:
    return PackagesOutput.model_validate(
        {
            "status": "ready",
            "work_packages": [
                WorkPackage(code="W1", title="实现保存", module="M1", sources=["F1"]).model_dump(),
                WorkPackage(code="W2", title="验证保存", module="M1", sources=["F1"]).model_dump(),
                WorkPackage(code="W3", title="接通页面", module="M2", sources=["F1"]).model_dump(),
            ],
            "assignments": [
                _assignment("W1", ["src/record.py"], indexes=["AC-001", "AC-002"]),
                _assignment("W2", ["tests/test_record.py"], deps=["W1"]),
                _assignment("W3", ["src/app.py"], deps=["W1"]),
            ],
        }
    )


def _design() -> DesignDoc:
    return DesignDoc.model_validate(
        {
            "modules": [
                {"code": "M1", "name": "存储", "responsibility": "保存记录", "sources": ["F1"]},
                {"code": "M2", "name": "页面", "responsibility": "展示记录", "sources": ["F1"], "depends_on": ["M1"]},
            ],
            "interfaces": [
                {"code": "C1", "provider": "M1", "consumers": ["M2"], "errors": ["保存失败"]}
            ],
        }
    )


def _strategy() -> StrategyOutput:
    return StrategyOutput.model_validate(
        {
            "status": "ready",
            "contracts": [
                {
                    "interface_code": "C1",
                    "provider_module": "M1",
                    "consumer_modules": ["M2"],
                    "inputs": ["内容"],
                    "outputs": ["记录"],
                    "error_semantics": "保存失败即返回错误",
                    "state_changes": "写入一条记录",
                    "compatibility": "",
                    "integration_evidence": "页面调用 C1 后能重新读到内容",
                    "start_condition": "约定已确定即可开工",
                }
            ],
        }
    )


def _proposal() -> list[dict]:
    return [
        {
            "kind": "interface",
            "ref": "C1",
            "provider_package": "W1",
            "consumer_packages": ["W3", "W2"],
            "purpose": "页面和测试都通过同一记录接口读取保存结果",
            "acceptance_indexes": ["AC-001"],
            "evidence": "C1",
        }
    ]


def _build(proposals: list[dict], *, previous: dict | None = None, packages: PackagesOutput | None = None, strategy: StrategyOutput | None = None):
    return build_registry(packages or _packages(), strategy or _strategy(), proposals, previous, _design())


def test_single_provider_two_consumers() -> None:
    registry, errors = _build(_proposal())
    assert errors == []
    assert registry is not None
    assert len(registry["artifacts"]) == 1
    artifact = registry["artifacts"][0]
    assert artifact["provider_package"] == "W1"
    assert artifact["provider_package"] != "W2"
    assert set(artifact["consumer_packages"]) == {"W2", "W3"}
    assert registry["by_id"][artifact["artifact_id"]]["ref"] == "C1"


def test_registry_identity_survives_reorder_and_retirement() -> None:
    first, errors = _build(_proposal())
    assert errors == [] and first is not None
    second, errors = _build(list(reversed(_proposal())), previous=first)
    assert errors == [] and second is not None
    assert second["by_key"]["interface\nC1"] == first["by_key"]["interface\nC1"]
    retired, errors = _build(
        [
            {
                "kind": "file",
                "ref": "src/record.py",
                "provider_package": "W1",
                "consumer_packages": ["W2"],
                "purpose": "测试读取实现包写出的记录文件",
                "acceptance_indexes": [],
                "evidence": "src/record.py",
            }
        ],
        previous=first,
        strategy=StrategyOutput.model_validate({"status": "ready"}),
    )
    assert errors == [] and retired is not None
    old_id = first["by_key"]["interface\nC1"]
    assert old_id in retired["retired_ids"]
    assert retired["by_key"]["file\nsrc/record.py"] != old_id
    assert int(retired["high_water"]) == int(first["high_water"]) + 1


def test_invalid_registry_and_empty_registry() -> None:
    packages = _packages()
    strategy = _strategy()
    duplicate, errors = _build(_proposal() + _proposal())
    assert duplicate is None
    assert any("重复主责" in item for item in errors)
    _orphan, errors = _build([{**_proposal()[0], "consumer_packages": ["W9"]}])
    assert any("孤立消费" in item or "越权消费者" in item for item in errors)
    _illegal, errors = _build(
        [
            {
                "kind": "file",
                "ref": "W1.outputs",
                "provider_package": "W1",
                "consumer_packages": ["W2"],
                "purpose": "占位",
                "acceptance_indexes": [],
                "evidence": "W1.outputs",
            }
        ]
    )
    assert any("非法路径" in item for item in errors)
    _unapproved, errors = _build([{**_proposal()[0], "ref": "C9"}])
    assert any("未批准接口" in item for item in errors)
    _missing, errors = _build([])
    assert any("缺失必要交接" in item for item in errors)
    no_contract = StrategyOutput.model_validate({"status": "ready"})
    alone = PackagesOutput.model_validate(
        {
            "status": "ready",
            "work_packages": [WorkPackage(code="W1", title="独立完成", module="M1", sources=["F1"]).model_dump()],
            "assignments": [_assignment("W1", ["src/record.py"], indexes=["AC-001"])],
        }
    )
    empty, errors = build_registry(alone, no_contract, [], None, _design())
    assert errors == []
    assert empty is not None and empty["artifacts"] == []
    assert derive_artifacts(packages, strategy) is None

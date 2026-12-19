import pytest

from app.discussion import planning_v2_1 as planner
from tests.integration import test_planning_v2_1_protocol as protocol


def test_binding_context_is_directional():
    artifact = dict(artifact_id="ART-001", provider_package="W1", consumer_packages=["W2"])
    for package, provide, consume in (("W1", ["ART-001"], []), ("W2", [], ["ART-001"]), ("W3", [], [])):
        assert planner.binding_context(package, [artifact, artifact], {"../private", "/x", "a//b", "ok.py"}) == {
            "may_provide": provide, "may_consume": consume, "baseline_files": ["ok.py"],
        }


@pytest.mark.asyncio
async def test_material_respects_authorization(tmp_path, monkeypatch):
    snapshot = planner.v2._build_planning_manifest_snapshot
    invoke = planner._invoke_substage
    captured = []

    async def with_files(*args, **kwargs):
        result = await snapshot(*args, **kwargs)
        result["repository_evidence"] = dict(result["repository_evidence"], authorized=authorized, files=[path])
        return result

    async def observe(**kwargs):
        result = await invoke(**kwargs)
        if kwargs["substage"] == "05B" and kwargs["package"] == "W1":
            captured.append((kwargs["material"], result["input_digest"]))
        return result

    monkeypatch.setattr(planner.v2, "_build_planning_manifest_snapshot", with_files)
    monkeypatch.setattr(planner, "_invoke_substage", observe)
    for authorized, path in [(False, "private.py"), (True, "tests/test_records.py"), (True, "tests/test_other.py")]:
        folder = tmp_path / str(len(captured))
        folder.mkdir()
        await protocol.test_explicit_v21_reaches_pending_plan_without_tasks(folder)
        material, _ = captured[-1]
        assert material["baseline_files"] == ([path] if authorized else [])
        assert "authorized_artifact_ids" not in material
    assert captured[1][1] != captured[2][1]

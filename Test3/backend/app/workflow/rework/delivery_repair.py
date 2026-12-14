"""Turn missing deliverables into scoped, reviewable additions to the PLAN."""
from app.schemas.docs import TaskCard, TaskGraph
from app.tools.sandbox import command_allowed
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.schemas.docs import DesignDoc


def propose_delivery(bench, run, report):
    # Never displace a human gate, alter existing cards or authorize new files.
    if any(g["status"] == "pending" for g in run.gates) or not report["paths"]:
        return None
    graph = TaskGraph.model_validate(run.artifacts["plan"])
    if not graph.tasks or not run.artifacts.get("design") or any(t["state"] != "done" for t in run.tasks.values()):
        return None
    history = run.artifacts.get("workflow_candidates", {}).values()
    prior = [c for c in history if c.get("source_kind") == "delivery"]
    if len(prior) >= 3 or any(c.get("status") == "pending" for c in history):
        return None
    # Prefer an existing verification package. These are terminal consumers,
    # never providers of new business prerequisites for completed tasks.
    anchor = next((t for t in reversed(graph.tasks) if t.kind == "integration"), graph.tasks[-1])
    before = {t.code: t.model_dump() for t in graph.tasks}
    files = report["paths"]
    if len(files) > 35:
        return None
    reason = "；".join(report["issues"])[:1800]
    new = []
    for offset in range(0, len(files), 7):
        code = f"DLV-{len(prior)+1}-{offset//7+1}"
        test = f"tests/{code.lower()}.test.js"
        if code in before or any(test in c.write_set for c in graph.tasks) or (bench.run_directory(run)/"repo"/test).exists():
            return None
        scope = files[offset:offset+7]
        cmd = ["node", "--test", test]
        if not command_allowed(cmd, bench._whitelist(), bench._forbidden()):
            return None
        deps = {c.code for c in graph.tasks if set(c.write_set) & set(scope)}
        deps.add(new[-1].code if new else anchor.code)
        card = TaskCard(
            code=code, title="补齐交付入口并验证页面行为", parent=anchor.parent, module=anchor.module,
            kind="integration", role="coder", sources=anchor.sources, priority="P0", points=2,
            description=f"交付检查失败：{reason}。只修复本卡范围，保留已有业务逻辑及页面路由，接通真实模块与交互。"
                        "补充入口和行为回归测试，不得删除功能或以空页面通过；小程序不可依赖 Node 内置模块。",
            write_set=[*scope, test], outputs=[*scope, test], depends_on=sorted(deps),
            acceptance=[dict(cmd=cmd, pass_criteria="入口可加载且交互回归通过", from_criterion="交付入口完整性")],
        )
        graph.tasks.append(card)
        new.append(card)
    normalized, changes = repair_plan_dependencies(graph, DesignDoc.model_validate(run.artifacts["design"]))
    if any(change["task_code"] in before for change in changes):
        return None
    graph.tasks = [c for c in graph.tasks if c.code in before] + [c for c in normalized.tasks if c.code not in before]
    errors = bench._check_plan_doc(run, graph)
    if errors:
        report["issues"].extend(errors[:3])
        return None
    candidate = bench._create_candidate(run, {"plan": graph.model_dump()}, ["PLAN"],
                                        source_kind="delivery", mode="task_revision", affected={c.code for c in new})
    gate = next(g for g in reversed(run.gates) if g["payload"].get("candidate_id") == candidate["candidate_id"])
    gate["payload"]["delivery_repair"] = {"reason": reason, "codes": candidate["affected"]}
    bench.emit(run, "delivery.repair_proposed", candidate["candidate_id"], gate["payload"]["delivery_repair"], "system")
    bench._persist_snapshot(run)
    return {"status": "delivery_repair", "gate": gate, "stage": run.engine.current}

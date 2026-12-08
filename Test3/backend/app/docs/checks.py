"""Deterministic document checks. Design.md 6–8, 13–14."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Iterable

from app.schemas.common import FIBONACCI
from app.schemas.docs import (
    DesignDoc,
    Issue,
    ProposalDoc,
    ReviewOpinion,
    ReviewSheet,
    SpecDoc,
    TaskCard,
    TaskGraph,
)

PROPOSAL_CHAPTERS = (
    "电梯演讲",
    "NABCD",
    "做什么",
    "不做什么",
    "大致怎么实现",
    "功能清单",
    "风险与待定",
    "估算",
)
SPEC_CHAPTERS = ("用户与场景", "功能", "非功能需求", "还没定的问题", "附录")
DESIGN_CHAPTERS = ("概述", "模块", "接口", "数据", "决策", "预案", "附录")


def review_pass(sheets: Iterable[ReviewSheet]) -> bool:
    scores = [sheet.score for sheet in sheets]
    if not scores:
        return False
    if sum(scores) / len(scores) < 3.5:
        return False
    if any(score < 3 for score in scores):
        return False
    if any(op.blocking for sheet in sheets for op in sheet.opinions):
        return False
    return True


def route_review(opinions: Iterable[ReviewOpinion], *, returns: int = 0, max_returns: int = 2) -> str:
    items = list(opinions)
    if returns >= max_returns:
        return "停止"
    if any(op.kind == "争议类" for op in items):
        return "步骤1"
    if any(op.kind == "方案类" for op in items):
        return "步骤2"
    if items and all(op.kind == "验证类" for op in items):
        return "我决定"
    return "步骤2"


def route_design_review(opinions: Iterable[ReviewOpinion], *, rewrites: int = 0, max_rewrites: int = 2) -> str:
    items = list(opinions)
    if any(op.kind == "需求类" for op in items):
        return "变更单"
    if any(op.kind == "设计类" for op in items):
        return "停止" if rewrites >= max_rewrites else "重写"
    if any(op.kind == "验证类" for op in items):
        return "探索任务"
    return "通过"


def estimate_rank(points: int) -> int:
    if points not in FIBONACCI:
        raise ValueError(f"points {points} not in Fibonacci subset")
    return FIBONACCI.index(points)


def reconcile_estimates(dev: int, test: int, *, reestimated: bool = False) -> tuple[int, bool, bool]:
    """Return (value, needs_reestimate, disagreed)."""
    gap = abs(estimate_rank(dev) - estimate_rank(test))
    if gap <= 2:
        return max(dev, test), False, False
    if not reestimated:
        return max(dev, test), True, False
    return max(dev, test), False, True


def check_proposal(doc: ProposalDoc, issues: list[Issue], *, capacity: int) -> list[str]:
    errors: list[str] = []
    chapters = doc.chapters or list(PROPOSAL_CHAPTERS)
    for name in PROPOSAL_CHAPTERS:
        if name not in chapters:
            errors.append(f"缺章节: {name}")
    if len(doc.features) > 12:
        errors.append("功能清单超过 12 项")
    known = {"初步做法"} | {issue.code for issue in issues}
    for feature in doc.features:
        if not feature.sources or any(src not in known and not src.startswith("初步") for src in feature.sources):
            errors.append(f"功能无有效来源: {feature.name}")
    pending = [issue for issue in issues if issue.status in {"待定", "未讨论"}]
    risk_codes = {risk.code for risk in doc.risks}
    for issue in pending:
        if issue.code not in risk_codes:
            errors.append(f"待定/未讨论未列入风险: {issue.code}")
        else:
            risk = next(r for r in doc.risks if r.code == issue.code)
            if not risk.verification or not risk.fallback:
                errors.append(f"{issue.code} 缺少验证办法或预案")
    total = doc.estimate_total or sum(f.points for f in doc.features)
    if total > capacity:
        errors.append(f"估算 {total} 超过容量 {capacity}")
    return errors


def check_spec(doc: SpecDoc, issues: list[Issue], sheets: list[ReviewSheet] | None = None) -> list[str]:
    errors: list[str] = []
    chapters = doc.chapters or list(SPEC_CHAPTERS)
    for name in SPEC_CHAPTERS:
        if name not in chapters:
            errors.append(f"缺章节: {name}")
    scenario_ids = {str(s.get("code") or s.get("id")) for s in doc.scenarios}
    if not any(item.priority == "P0" for item in doc.features):
        errors.append("至少要有一个 P0 功能")
    for item in doc.features:
        missing = [
            name
            for name, value in (
                ("priority", item.priority),
                ("impact", item.impact),
                ("scenario", item.scenario),
                ("acceptance", item.acceptance),
                ("sources", item.sources),
            )
            if not value
        ]
        if missing:
            errors.append(f"{item.code} 字段不齐全（缺: {'、'.join(missing)}）")
        if item.scenario and item.scenario not in scenario_ids:
            errors.append(f"{item.code} 对应场景不存在")
    adopted = [i for i in issues if i.status == "采纳"]
    pending = [i for i in issues if i.status in {"待定", "未讨论"}]
    withdrawn = [i for i in issues if i.status == "撤回"]
    text_blob = _spec_text(doc)
    open_codes = {str(q.get("code")) for q in doc.open_questions}
    for issue in pending:
        if issue.code not in open_codes:
            errors.append(f"{issue.code} 未出现在第 4 章")
    for issue in adopted:
        dest = issue.destination if isinstance(issue.destination, list) else [issue.destination]
        if not any(issue.code in text_blob for _ in dest):
            errors.append(f"采纳条目 {issue.code} 未在去向位置出现")
    for item in doc.features:
        if not item.sources:
            errors.append(f"{item.code} 无来源")
    if sheets:
        ops = [op for sheet in sheets for op in sheet.opinions if not op.blocking]
        follow = {str(row.get("code") or row.get("text")) for row in doc.review_followup}
        for op in ops:
            token = op.code or op.text
            if token not in follow and op.text not in follow:
                errors.append(f"评审意见未落实: {token}")
    out_text = " ".join(str(x) for x in doc.out_of_scope)
    for item in doc.features:
        if item.title and item.title in out_text:
            errors.append(f"本版不做内容出现在功能列表: {item.title}")
    for issue in withdrawn:
        if issue.text and issue.text in text_blob:
            errors.append(f"撤回条目内容出现在规格: {issue.code}")
    pending_codes = {i.code for i in pending}
    for item in doc.features:
        if item.priority == "P0" and any(src in pending_codes for src in item.sources):
            if item.code not in open_codes and not any(item.code in str(q) for q in doc.open_questions):
                errors.append(f"P0 {item.code} 建立在待定条目上但第 4 章未说明")
    return errors


def check_design(doc: DesignDoc, spec: SpecDoc, issues: list[Issue], *, max_modules: int = 10) -> list[str]:
    errors: list[str] = []
    chapters = doc.chapters or list(DESIGN_CHAPTERS)
    for name in DESIGN_CHAPTERS:
        if name not in chapters:
            errors.append(f"缺章节: {name}")
    modules = {m.code: m for m in doc.modules}
    if len(doc.modules) > max_modules:
        errors.append(f"模块数 {len(doc.modules)} 超过 {max_modules}")
    for module in doc.modules:
        if not module.sources:
            errors.append(f"模块无来源: {module.code}")
        for dep in module.depends_on:
            if dep not in modules:
                errors.append(f"{module.code} 依赖不存在: {dep}")
    for iface in doc.interfaces:
        if iface.provider not in modules:
            errors.append(f"接口提供方不存在: {iface.code}")
        if not iface.consumers:
            errors.append(f"接口缺少调用方: {iface.code}")
        for consumer in iface.consumers:
            if consumer not in modules:
                errors.append(f"接口调用方不存在: {iface.code}/{consumer}")
    cycle = _module_cycle(doc)
    if cycle:
        errors.append("模块依赖成环: " + " -> ".join(cycle))
    for item in spec.out_of_scope:
        title = str(item.get("title") or item.get("text") or "")
        if title and any(title in m.responsibility for m in doc.modules):
            errors.append(f"本版不做内容出现在模块职责: {title}")
    p_items = [f for f in spec.features if f.priority in {"P0", "P1"}]
    covered: set[str] = set()
    for module in doc.modules:
        covered.update(module.sources)
    for item in p_items:
        if item.code not in covered:
            errors.append(f"{item.code} 没有对应模块")
    pending = [i for i in issues if i.status in {"待定", "未讨论"}]
    contig = {str(c.get("code")) for c in doc.contingencies}
    for issue in pending:
        if issue.code not in contig:
            errors.append(f"{issue.code} 影响设计但第 6 章无预案")
    return errors


def check_work_packages(graph: TaskGraph, spec: SpecDoc, design: DesignDoc) -> list[str]:
    packages = graph.work_packages
    if not packages:
        return []
    errors: list[str] = []
    if not 1 <= len(packages) <= 10:
        errors.append(f"工作包数量 {len(packages)} 需在 1-10 之间")
    seen: set[str] = set()
    modules = {module.code for module in design.modules}
    known = {item.code for item in spec.features + spec.nonfunc} | modules | {
        item.code for item in design.interfaces
    } | {str(item.get("code")) for item in design.decisions if item.get("code")}
    for package in packages:
        if package.code in seen:
            errors.append(f"工作包编号重复: {package.code}")
        seen.add(package.code)
        if not package.title.strip():
            errors.append(f"{package.code} 缺少标题")
        if package.module not in modules:
            errors.append(f"{package.code} 的所属模块无效: {package.module}")
        if not package.sources:
            errors.append(f"{package.code} 缺少来源")
        for source in package.sources:
            if source not in known:
                errors.append(f"{package.code} 来源不存在: {source}")
    if graph.tasks:
        counts = {package.code: 0 for package in packages}
        for task in graph.tasks:
            if task.parent in counts:
                counts[task.parent] += 1
        for code, count in counts.items():
            if count < 1:
                errors.append(f"{code} 至少需要 1 个叶子任务，当前 {count} 个")
    return errors


def _acceptance_cmd_error(cmd: list[str]) -> str | None:
    """验收命令必须可被执行器直接运行：argv 数组、无 shell 元字符、白名单前缀。

    与执行期共用 profile 与 command_allowed，避免生成后才被白名单拒绝。
    """
    import tempfile
    from pathlib import Path

    from app.settings import load_profile
    from app.tools.command_policy import classify
    from app.tools.sandbox import command_allowed, split_simple_command

    if not cmd:
        return "命令为空"
    normalized = split_simple_command(cmd)
    if not normalized:
        return "命令为空"
    bin_name = Path(normalized[0]).name.lower()
    if bin_name.endswith(".exe"):
        bin_name = bin_name[:-4]
    if bin_name == "grep":
        return (
            "任务验收命令禁止使用 grep；请将检查逻辑写入测试文件并纳入写集和输出，"
            "改用 python -m pytest -q tests/test_xxx.py 或 node --test tests/xxx.test.js 执行"
        )
    profile = load_profile()
    if not command_allowed(normalized, profile["whitelist_prefixes"], profile.get("forbidden_prefixes")):
        detail = f"命令不在执行白名单或含 shell 元字符: {str(normalized[:2])[:120]}"
        return (
            detail + "；所有参数都禁止 ; & | ` $ < >。将复杂检查写入测试文件并纳入写集和输出，"
            "使用 node --test tests/xxx.test.js 或 python -m pytest 执行，不要内联代码或拼接 shell 命令"
        )
    # 计划阶段没有项目工作区，不查 package.json；只拒绝 C，并禁止验收里的 B 层命令。
    verdict = classify(
        normalized,
        workspace=Path(tempfile.gettempdir()) / "hexagraph-plan-cmd",
        check_scripts=False,
    )
    if verdict.tier == "C":
        return (
            f"{verdict.reason}（{str(normalized[:2])[:80]}）；"
            "请改用 python -m pytest -q tests/test_xxx.py、node --test tests/xxx.test.js 或 npm test，"
            "不要使用 grep、python -c、node -e 或 shell 拼接"
        )
    if verdict.tier == "B":
        return "验收命令不应包含安装或联网操作"
    return None


def check_task_acceptance(task: TaskCard) -> list[str]:
    """Share command validation between package retries and final graph checks."""
    errors: list[str] = []
    if not task.acceptance or any(not item.cmd for item in task.acceptance):
        errors.append(f"{task.code} 验收命令为空")
    for item in task.acceptance:
        if item.cmd:
            bad = _acceptance_cmd_error(item.cmd)
            if bad:
                errors.append(f"{task.code} 验收命令不可执行: {bad}")
    return errors


_INITIAL_WORKSPACE_FILES = frozenset({
    "README.md",
    ".gitignore",
    "src/__init__.py",
    "tests/__init__.py",
    "tests/test_smoke.py",
})
_FILE_EXTENSIONS = (
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".json", ".toml", ".txt", ".md", ".yaml", ".yml", ".sql",
)
_PYTEST_VALUE_FLAGS = {
    "-k", "-m", "-p", "-n", "-o", "-W", "--tb", "--maxfail",
    "--override-ini", "--deselect", "--cov", "--cov-report", "--durations",
    "-c", "--rootdir", "--basetemp", "--junitxml", "--log-file",
}
_RUFF_VALUE_FLAGS = {
    "--output-format", "--select", "--ignore", "--extend-select", "--extend-ignore",
    "--target-version", "--exclude", "--extend-exclude", "--line-length",
    "--per-file-ignores", "--config", "--cache-dir", "--stdin-filename",
}
_NODE_VALUE_FLAGS = {
    "--test-reporter", "--test-name-pattern", "--test-skip-pattern",
    "--test-coverage-include", "--test-coverage-exclude", "--test-timeout",
    "--test-reporter-destination", "--watch-path",
}


def _normalize_rel_path(raw: str) -> str:
    value = raw.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value.rstrip("/")


def _looks_like_file_path(arg: str) -> bool:
    if not arg or arg.startswith("-"):
        return False
    cleaned = _normalize_rel_path(arg.split("::", 1)[0])
    if not cleaned or cleaned in {".", ".."}:
        return False
    lower = cleaned.lower()
    return lower.endswith(_FILE_EXTENSIONS)


def _looks_like_test_file(rel: str) -> bool:
    lower = rel.lower()
    name = lower.rsplit("/", 1)[-1]
    return (
        lower.startswith("tests/")
        or lower.startswith("test/")
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


def _referenced_acceptance_files(cmd: list[str]) -> list[str]:
    """Extract concrete workspace file paths referenced by an acceptance argv."""
    from pathlib import Path
    from app.tools.sandbox import split_simple_command

    argv = split_simple_command(cmd)
    if not argv:
        return []
    bin_name = Path(argv[0]).name.lower()
    if bin_name.endswith(".exe"):
        bin_name = bin_name[:-4]

    rest: list[str] = []
    value_flags: set[str] = set()
    if bin_name in {"python", "python3"}:
        if len(argv) >= 3 and argv[1] == "-m" and argv[2] == "pytest":
            rest = argv[3:]
            value_flags = _PYTEST_VALUE_FLAGS
        elif len(argv) >= 4 and argv[1] == "-m" and argv[2] == "ruff" and argv[3] == "check":
            rest = argv[4:]
            value_flags = _RUFF_VALUE_FLAGS
        else:
            return []
    elif bin_name == "pytest":
        rest = argv[1:]
        value_flags = _PYTEST_VALUE_FLAGS
    elif bin_name == "ruff" and len(argv) >= 2 and argv[1] == "check":
        rest = argv[2:]
        value_flags = _RUFF_VALUE_FLAGS
    elif bin_name == "node":
        if "--check" in argv[1:]:
            idx = argv.index("--check")
            rest = [argv[idx + 1]] if idx + 1 < len(argv) else []
        elif "--test" in argv[1:]:
            rest = [arg for arg in argv[1:] if arg != "--test"]
            value_flags = _NODE_VALUE_FLAGS
        else:
            return []
    elif bin_name == "test":
        rest = argv[2:] if len(argv) == 3 else []
    elif bin_name == "grep":
        # Skip flags; if no -e flag was given, the first positional is the pattern.
        has_e = False
        positionals: list[str] = []
        idx = 1
        while idx < len(argv):
            arg = argv[idx]
            if arg == "--":
                positionals.extend(argv[idx + 1 :])
                break
            if arg.startswith("-"):
                if "e" in arg[1:]:
                    has_e = True
                    idx += 2
                    continue
                idx += 1
                continue
            positionals.append(arg)
            idx += 1
        rest = positionals if has_e else positionals[1:]
    else:
        return []

    files: list[str] = []
    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            for tail in rest[idx + 1 :]:
                if _looks_like_file_path(tail):
                    files.append(_normalize_rel_path(tail.split("::", 1)[0]))
            break
        if arg.startswith("-"):
            flag, sep, _val = arg.partition("=")
            if not sep and flag in value_flags:
                idx += 2
                continue
            idx += 1
            continue
        if _looks_like_file_path(arg):
            files.append(_normalize_rel_path(arg.split("::", 1)[0]))
        idx += 1
    return files


def _path_covered(target: str, available: set[str]) -> bool:
    if target in available:
        return True
    for item in available:
        norm = _normalize_rel_path(item)
        if not norm:
            continue
        if norm == "." or target == norm or target.startswith(norm + "/"):
            return True
    return False


def check_acceptance_file_reachability(
    tasks: list[TaskCard],
    *,
    intra_package: bool = False,
    prior_files: Iterable[str] = (),
) -> list[str]:
    """Ensure acceptance commands never reference files that don't exist yet.

    Prevents the circular-dependency deadlock where an implementation task's
    acceptance runs a test file created by a downstream task (or never created).
    """
    if not tasks:
        return []
    by_code = {task.code: task for task in tasks}
    produced_by: dict[str, list[str]] = defaultdict(list)
    own_files: dict[str, set[str]] = {}
    for task in tasks:
        files = {_normalize_rel_path(p) for p in [*task.write_set, *task.outputs] if p and p.strip()}
        own_files[task.code] = files
        for rel in files:
            produced_by[rel].append(task.code)

    ancestors_cache: dict[str, set[str]] = {}

    def ancestors(code: str) -> set[str]:
        if code in ancestors_cache:
            return ancestors_cache[code]
        seen: set[str] = set()
        stack = list(by_code[code].depends_on)
        while stack:
            dep = stack.pop()
            if dep in seen or dep not in by_code or dep == code:
                continue
            seen.add(dep)
            stack.extend(by_code[dep].depends_on)
        ancestors_cache[code] = seen
        return seen

    base_available = set(_INITIAL_WORKSPACE_FILES) | {
        _normalize_rel_path(p) for p in prior_files if p and p.strip()
    }
    errors: list[str] = []
    for task in tasks:
        available = set(base_available) | own_files[task.code]
        for anc in ancestors(task.code):
            available.update(own_files[anc])
        for item in task.acceptance:
            for ref in _referenced_acceptance_files(item.cmd):
                if _path_covered(ref, available):
                    continue
                creators = [c for c in produced_by.get(ref, []) if c != task.code]
                if creators:
                    errors.append(
                        f"{task.code} 验收命令引用了尚未执行的任务 {'/'.join(creators)} 才产出的文件 {ref}；"
                        f"请将 {ref} 纳入 {task.code} 的 write_set 与 outputs 同任务实现，或将该任务加入 depends_on"
                    )
                elif not intra_package or _looks_like_test_file(ref):
                    errors.append(
                        f"{task.code} 验收命令引用了未被本任务或前置任务产出的文件 {ref}；"
                        f"请将 {ref} 纳入 {task.code} 的 write_set 与 outputs，或在依赖的前置任务中创建"
                    )
    return errors


def _has_functional_test_acceptance(task: TaskCard) -> bool:
    """True when the task's acceptance actually runs tests, not lint or grep."""
    from pathlib import Path

    from app.tools.sandbox import split_simple_command

    for item in task.acceptance:
        argv = split_simple_command(item.cmd or [])
        if not argv:
            continue
        bin_name = Path(argv[0]).name.lower()
        if bin_name.endswith(".exe"):
            bin_name = bin_name[:-4]
        if bin_name == "pytest":
            return True
        if bin_name in {"python", "python3"} and len(argv) >= 3 and argv[1] == "-m" and argv[2] == "pytest":
            return True
        if bin_name == "node" and "--test" in argv[1:]:
            return True
        if bin_name == "npm" and len(argv) >= 2 and argv[1] in {"test", "run"}:
            return True
    return False


def _closed_loop_covers_test(task: TaskCard) -> bool:
    """An impl/integration task that writes tests and runs them also covers kind=test."""
    if task.kind not in {"impl", "integration"}:
        return False
    files = {_normalize_rel_path(path) for path in [*task.write_set, *task.outputs] if path and path.strip()}
    if not any(_looks_like_test_file(path) for path in files):
        return False
    return _has_functional_test_acceptance(task)


def check_task_graph(graph: TaskGraph, spec: SpecDoc, design: DesignDoc, capacity: int) -> list[str]:
    errors: list[str] = []
    if not graph.tasks:
        return ["任务图为空"]
    tasks: dict[str, TaskCard] = {}
    for task in graph.tasks:
        if task.code in tasks:
            errors.append(f"任务编号重复: {task.code}")
        else:
            tasks[task.code] = task
    for task in graph.tasks:
        errors.extend(check_task_acceptance(task))
        if task.code in task.depends_on:
            errors.append(f"{task.code} 存在自依赖")
        if task.points > 8:
            errors.append(f"{task.code} 点数超过 8")
        if len(task.write_set) > 8:
            errors.append(f"{task.code} 写集文件超过 8")
        for dep in task.depends_on:
            if dep not in tasks:
                errors.append(f"{task.code} 悬空依赖 {dep}")
        known = {i.code for i in spec.features + spec.nonfunc} | {m.code for m in design.modules} | {
            c.code for c in design.interfaces
        } | {str(d.get("code")) for d in design.decisions if d.get("code")}
        for src in task.sources:
            if src not in known:
                errors.append(f"{task.code} 来源不存在: {src}")
        for ref in task.inputs:
            if ref.startswith("C") and ref not in {c.code for c in design.interfaces}:
                errors.append(f"{task.code} 输入引用不存在: {ref}")
            elif "/" in ref or ref.endswith(".py"):
                produced = any(ref in other.outputs for other in graph.tasks if other.code in task.depends_on)
                if not produced and ref not in {c.code for c in design.interfaces}:
                    errors.append(f"{task.code} 输入引用不存在: {ref}")
    errors.extend(check_work_packages(graph, spec, design))
    if graph.work_packages:
        package_codes = {package.code for package in graph.work_packages}
        for task in graph.tasks:
            if not task.parent:
                errors.append(f"{task.code} 缺少所属工作包")
            elif task.parent not in package_codes:
                errors.append(f"{task.code} 的工作包不存在: {task.parent}")
    elif any(task.parent for task in graph.tasks):
        errors.append("任务引用了工作包，但计划未声明 work_packages")
    if _task_cycle(graph):
        errors.append("任务图有环: " + " -> ".join(_task_cycle(graph) or []))
    for item in spec.features:
        if item.priority not in {"P0", "P1"}:
            continue
        impl = [t for t in graph.tasks if item.code in t.sources and t.kind in {"impl", "integration"}]
        test = [
            t
            for t in graph.tasks
            if item.code in t.sources and (t.kind == "test" or _closed_loop_covers_test(t))
        ]
        if not impl:
            errors.append(f"{item.code} 缺少实现任务")
        if not test:
            errors.append(
                f"{item.code} 缺少测试任务（补 kind=test，或在 impl 的 write_set/outputs 写入测试文件并用 pytest / node --test 验收）"
            )
    total = sum(t.points for t in graph.tasks)
    if total > capacity:
        errors.append(f"总点数 {total} 超过容量 {capacity}")
    errors.extend(_write_set_overlap_errors(graph))
    errors.extend(check_acceptance_file_reachability(graph.tasks, intra_package=False))
    return errors


def critical_path(graph: TaskGraph) -> list[str]:
    tasks = {t.code: t for t in graph.tasks}
    remaining: dict[str, int] = {}

    def walk(code: str) -> int:
        if code in remaining:
            return remaining[code]
        task = tasks[code]
        downstream = [other.code for other in graph.tasks if code in other.depends_on]
        extra = max((walk(d) for d in downstream), default=0)
        remaining[code] = task.points + extra
        return remaining[code]

    for code in tasks:
        walk(code)
    if not remaining:
        return []
    start = max(remaining, key=lambda c: (remaining[c], -{"P0": 3, "P1": 2, "P2": 1}[tasks[c].priority], c))
    path = [start]
    current = start
    while True:
        downs = [o.code for o in graph.tasks if current in o.depends_on]
        if not downs:
            break
        current = max(downs, key=lambda c: remaining[c])
        path.append(current)
    return path


def plan_schedule(graph: TaskGraph) -> dict[str, object]:
    """Forward/backward CPM on the current plan, measured in task points.

    ``on_critical_path`` is membership in ``critical_path(graph)``, not a
    local ``slack == 0`` inference (equal-length branches can all have zero
    slack while only one path is returned).
    """

    empty: dict[str, object] = {"span": 0, "unit": "points", "critical_path": [], "tasks": []}
    if not graph.tasks:
        return empty

    tasks = {task.code: task for task in graph.tasks}
    es: dict[str, int] = {}
    ef: dict[str, int] = {}

    def earliest(code: str) -> tuple[int, int]:
        if code in es:
            return es[code], ef[code]
        start = 0
        for pred in tasks[code].depends_on:
            if pred not in tasks:
                continue
            start = max(start, earliest(pred)[1])
        es[code] = start
        ef[code] = start + tasks[code].points
        return es[code], ef[code]

    for code in tasks:
        earliest(code)
    span = max(ef.values(), default=0)

    successors: dict[str, list[str]] = defaultdict(list)
    for task in graph.tasks:
        for pred in task.depends_on:
            if pred in tasks:
                successors[pred].append(task.code)

    ls: dict[str, int] = {}
    lf: dict[str, int] = {}

    def latest(code: str) -> tuple[int, int]:
        if code in lf:
            return ls[code], lf[code]
        downs = [succ for succ in successors[code] if succ in tasks]
        finish = span if not downs else min(latest(succ)[0] for succ in downs)
        lf[code] = finish
        ls[code] = finish - tasks[code].points
        return ls[code], lf[code]

    for code in tasks:
        latest(code)

    path = critical_path(graph)
    on_path = set(path)
    rows: list[dict[str, object]] = []
    for task in graph.tasks:
        slack = ls[task.code] - es[task.code]
        rows.append(
            {
                "code": task.code,
                "title": task.title,
                "points": task.points,
                "depends_on": list(task.depends_on),
                "role": task.role,
                "es": es[task.code],
                "ef": ef[task.code],
                "ls": ls[task.code],
                "lf": lf[task.code],
                "slack": slack,
                "on_critical_path": task.code in on_path,
            }
        )
    return {"span": span, "unit": "points", "critical_path": path, "tasks": rows}


def _write_set_overlap_errors(graph: TaskGraph) -> list[str]:
    errors: list[str] = []
    reachable = _reachable(graph)
    for i, a in enumerate(graph.tasks):
        for b in graph.tasks[i + 1 :]:
            if _overlap(a.write_set, b.write_set):
                if b.code not in reachable[a.code] and a.code not in reachable[b.code]:
                    errors.append(f"写集重叠无依赖: {a.code} / {b.code}")
    return errors


def _overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def _reachable(graph: TaskGraph) -> dict[str, set[str]]:
    edges: dict[str, list[str]] = defaultdict(list)
    for task in graph.tasks:
        for dep in task.depends_on:
            edges[dep].append(task.code)
    result: dict[str, set[str]] = {}
    for task in graph.tasks:
        seen: set[str] = set()
        queue = deque(edges[task.code])
        while queue:
            node = queue.popleft()
            if node in seen:
                continue
            seen.add(node)
            queue.extend(edges[node])
        result[task.code] = seen
    return result


def _task_cycle(graph: TaskGraph) -> list[str] | None:
    return _cycle({t.code: t.depends_on for t in graph.tasks})


def _module_cycle(doc: DesignDoc) -> list[str] | None:
    return _cycle({m.code: m.depends_on for m in doc.modules})


def _cycle(graph: dict[str, list[str]]) -> list[str] | None:
    visiting: set[str] = set()
    seen: set[str] = set()
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in visiting:
                return stack[stack.index(nxt) :] + [nxt]
            if nxt not in seen:
                found = dfs(nxt)
                if found:
                    return found
        visiting.remove(node)
        stack.pop()
        seen.add(node)
        return None

    for node in graph:
        if node not in seen:
            found = dfs(node)
            if found:
                return found
    return None


def _spec_text(doc: SpecDoc) -> str:
    parts = [item.title for item in doc.features + doc.nonfunc]
    parts.extend(str(x) for x in doc.out_of_scope)
    parts.extend(str(x) for x in doc.open_questions)
    parts.extend(src for item in doc.features for src in item.sources)
    return " ".join(parts)

"""Deterministic quality gate for the Leader's synthesized specification.

The linter is a pure function over the generated Markdown plus the round's
proposal features.  It never calls a model: every rule is reproducible, so a
retry either fixes a concrete issue or the session is handed to a human with
the full report.

Seven rule families are implemented:

1. ``missing_section`` - the six required level-2 sections exist and are not empty.
2. ``non_consecutive_id`` - feature ids start at ``F-01`` and increase by one.
3. ``invalid_feature_source`` - every ``来源`` entry resolves to a real
   ``(proposal_id, F-xx)`` pair in this round.
4. ``feature_coverage`` - every proposal feature lands either in the final
   feature list, in 本版不做, or in 还没定的问题.
5. ``duplicate_feature`` - only action+object double hits or high title
   bigram similarity are duplicates (no generic buckets).
6. ``process_residue`` - revision chatter is banned from 概述 / 本版不做 /
   还没定的问题.
7. ``dissent_fidelity`` and ``vague_acceptance`` - open dissent is preserved,
   closed dissent is gone, and acceptance criteria stay observable.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["error", "warning"]

SECTIONS = (
    "概述",
    "功能列表",
    "本版不做",
    "验收标准",
    "非功能需求",
    "还没定的问题",
)

_FEATURE_CODE = re.compile(r"F-\d{2,}")
_NUMBERING = r"(?:[一二三四五六七八九十]+|\d+)[.、]?"
_SECTION_HEADING = re.compile(
    r"(?m)^[ \t]*##\s*(?:" + _NUMBERING + r"\s*)?"
    r"(" + "|".join(re.escape(section) for section in SECTIONS) + r")"
    r"\s*(?:[（(][^）)\n]*[）)])?\s*$"
)
_FEATURE_HEADING = re.compile(
    r"(?m)^[ \t]*#{2,4}\s*(?:" + _NUMBERING + r"\s*)?"
    r"功能(?:列表|清单)\s*(?:[（(][^）)\n]*[）)])?\s*$"
)
_NEXT_SECTION = re.compile(
    r"(?m)^[ \t]*#{2,4}\s*(?:" + _NUMBERING + r"\s*)?"
    r"(本版不做|验收标准|非功能需求|还没定的问题|风险与待定|概述|功能列表|功能清单)"
    r"\s*(?:[（(][^）)\n]*[）)])?\s*$"
)
# Tolerate the Markdown styles real models actually emit: bold/backtick-wrapped
# ids, numbered or headed feature lines, and a colon on the next line.
_FEATURE_LINE = re.compile(
    r"^\s*(?:(?:[-*+]|\d+[.、])\s*|#{2,6}\s*)?(F-\d{2,})\s*(.*)$"
)
_MARKDOWN_MARKERS = re.compile(r"\*\*|__|`")
_SOURCE_SEGMENT = re.compile(r"来源\s*[：:]\s*(.*)$")
_SOURCE_REF = re.compile(
    r"(?:方案\s*)?([^。；;\n,，、/]+?)\s*的\s*"
    r"((?:F-\d{2,})(?:\s*[/、,，]\s*F-\d{2,})*)"
)
_ANNOTATION = re.compile(r"[\s，。、；：:,.!?！？（）()《》【】\[\]\-—/]+")

# Only an action + a concrete object together are strong enough to group by
# signature.  The old ``action:general`` / ``other:object`` buckets caused
# false positives (e.g. every 上报 feature collapsed into one).
_FEATURE_ACTIONS = (
    ("review", ("审核", "核对", "批准", "驳回", "确认")),
    ("handle", ("处理", "识别", "记录", "拦截", "防止")),
    ("auth", ("登录", "认证", "权限", "身份")),
    ("limit", ("限制", "控制", "频率", "防刷", "限频")),
    ("view", ("查看", "查询", "浏览", "显示", "获取")),
    ("report", ("上报", "提交", "反馈", "录入")),
    ("sync", ("同步", "刷新", "更新", "实时")),
    ("manage", ("管理", "添加", "删除", "配置", "维护")),
    ("stats", ("统计", "报表", "分析", "趋势")),
    ("visual", ("可视化", "图表", "图形")),
)
_FEATURE_OBJECTS = (
    ("detail", ("详情", "具体", "单个")),
    ("seat", ("空位", "座位", "余位", "占座", "状态")),
    ("building", ("教学楼", "楼层", "教室", "楼宇")),
    ("report", ("上报", "报告", "反馈")),
    ("data", ("数据", "统计", "报表")),
)

_PROCESS_RESIDUE = {
    "本版不做": (
        re.compile(r"已改为本版要做"),
        re.compile(r"不再列为不做"),
        re.compile(r"按用户(?:补充)?意见已改"),
        re.compile(r"第\s*\d+\s*轮(?:已)?(?:修改|调整|移出)"),
    ),
    "还没定的问题": (
        re.compile(r"用户(?:补充)?意见已对原.*分歧"),
        re.compile(r"均已落实到对应"),
        re.compile(r"不再列为未解决分歧"),
        re.compile(r"第\s*\d+\s*轮(?:已)?(?:修改|调整|关闭)"),
    ),
    "概述": (
        re.compile(r"本版按用户补充意见统一口径"),
        re.compile(r"第\s*\d+\s*轮修改"),
        re.compile(r"(?:本轮|上一轮|第\s*\d+\s*轮)(?:已)?(?:修改|调整|补充)"),
        re.compile(r"按用户(?:补充)?意见(?:已|统一)"),
    ),
}

_VAGUE_ACCEPTANCE = re.compile(r"体验好|性能高|运行稳定|界面美观|易用|流畅|响应快|足够安全")
_OBSERVABLE = re.compile(
    r"给定|当.*则|返回|显示|记录|不超过|不少于|等于|小于|大于|拒绝|必须|禁止|可观察|条数|字段|状态"
)


class ProposalFeature(BaseModel):
    proposal_id: str
    short_id: str
    author_name: str
    code: str
    title: str
    desc: str


class LintIssue(BaseModel):
    code: str
    severity: Severity
    section: str
    message: str
    refs: list[str] = Field(default_factory=list)


class SpecLintResult(BaseModel):
    ok: bool
    issues: list[LintIssue] = Field(default_factory=list)
    feature_map: dict[str, list[str]] = Field(default_factory=dict)
    uncovered_features: list[str] = Field(default_factory=list)


def _normalize(text: object) -> str:
    return " ".join(str(text or "").split()).strip()


def _compact(text: object) -> str:
    return _ANNOTATION.sub("", str(text or ""))


def _bigrams(text: str) -> set[str]:
    compact = _compact(text)
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[index : index + 2] for index in range(len(compact) - 1)}


def _jaccard(left: str, right: str) -> float:
    left_grams, right_grams = _bigrams(left), _bigrams(right)
    if not left_grams or not right_grams:
        return 0.0
    return len(left_grams & right_grams) / len(left_grams | right_grams)


def _mentions(container: object, needle: object) -> bool:
    """Lenient phrase containment used for dissent fidelity.

    Exact strings are compared after whitespace normalisation; longer dissent
    items also match when at least 60% of their character bigrams appear in the
    target section, so punctuation edits cannot silently drop a dissent.
    """
    haystack = _normalize(container)
    target = _normalize(needle)
    if not target:
        return False
    if target in haystack:
        return True
    if len(_compact(target)) < 6:
        return False
    grams = _bigrams(target)
    return bool(grams) and len(grams & _bigrams(haystack)) / len(grams) >= 0.6


def _sections(spec_md: str) -> dict[str, str]:
    matches = list(_SECTION_HEADING.finditer(spec_md or ""))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(spec_md)
        name = match.group(1)
        sections.setdefault(name, (spec_md or "")[start:end].strip())
    return sections


def _split_feature_body(body: str) -> tuple[str, str]:
    match = re.match(r"^(.*?)[：:]\s*(.*)$", body.strip())
    if match is None:
        return body.strip(), ""
    return match.group(1).strip(), match.group(2).strip()


def feature_entries(text: str) -> list[dict[str, str]]:
    """Parse feature lines from the 功能列表 section (also accepts 功能清单)."""
    match = _FEATURE_HEADING.search(text or "")
    if match is None:
        return []
    rest = (text or "")[match.end() :]
    next_heading = _NEXT_SECTION.search(rest)
    section = rest[: next_heading.start()] if next_heading else rest
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    source_open = False
    for raw in section.splitlines():
        line = _MARKDOWN_MARKERS.sub("", raw).strip()
        if not line:
            source_open = False
            continue
        parsed = _FEATURE_LINE.match(line)
        if parsed is not None:
            title, desc = _split_feature_body(parsed.group(2))
            current = {
                "code": parsed.group(1),
                "title": title,
                "desc": desc,
                "line": line,
            }
            entries.append(current)
            source_open = _SOURCE_SEGMENT.search(line) is not None
            continue
        if current is None:
            continue
        if _SOURCE_SEGMENT.search(line):
            current["line"] = f"{current['line']} {line}"
            source_open = True
            continue
        # A wrapped source list may continue on the next line, e.g.
        # ``来源：方案 A 的 F-01`` followed by ``、方案 B 的 F-02``.
        if source_open and not re.match(r"^(?:[-*+]|\d+[.、]|#{2,6})\s*", line):
            current["line"] = f"{current['line']} {line}"
            continue
        source_open = False
    return entries


def extract_proposal_features(
    proposal_id: str,
    short_id: str,
    author_name: str,
    body_md: str,
) -> list[ProposalFeature]:
    return [
        ProposalFeature(
            proposal_id=proposal_id,
            short_id=short_id,
            author_name=author_name,
            code=entry["code"],
            title=entry["title"],
            desc=entry["desc"],
        )
        for entry in feature_entries(body_md)
    ]


def feature_signature(title: str) -> str:
    """Action/object signature; only emitted when *both* parts are concrete."""
    compact = re.sub(r"\s+", "", title or "")
    action = next(
        (
            name
            for name, words in _FEATURE_ACTIONS
            if any(word in compact for word in words)
        ),
        "",
    )
    obj = next(
        (
            name
            for name, words in _FEATURE_OBJECTS
            if any(word in compact for word in words)
        ),
        "",
    )
    if action and obj:
        return f"{action}:{obj}"
    return f"title:{compact[:24]}"


def duplicate_feature_groups(text: str) -> list[dict[str, object]]:
    """Group duplicate feature entries with no generic action/object buckets."""
    entries = feature_entries(text)
    if len(entries) < 2:
        return []

    parent = list(range(len(entries)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_signature: dict[str, int] = {}
    for index, entry in enumerate(entries):
        signature = feature_signature(entry["title"])
        if not signature.startswith("title:") and signature in by_signature:
            union(by_signature[signature], index)
        else:
            by_signature.setdefault(signature, index)

    for left in range(len(entries)):
        for right in range(left + 1, len(entries)):
            left_title = _compact(entries[left]["title"])
            right_title = _compact(entries[right]["title"])
            if len(left_title) < 4 or len(right_title) < 4:
                continue
            if left_title == right_title or _jaccard(left_title, right_title) >= 0.65:
                union(left, right)

    groups: dict[int, list[dict[str, str]]] = {}
    for index, entry in enumerate(entries):
        groups.setdefault(find(index), []).append(entry)
    result: list[dict[str, object]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        result.append(
            {
                "signature": feature_signature(members[0]["title"]),
                "entries": members,
            }
        )
    return result


def leader_dedup_hint(groups: list[dict[str, object]]) -> str:
    lines = []
    for group in groups:
        entries = group["entries"]
        assert isinstance(entries, list)
        codes = " / ".join(entry["code"] for entry in entries)
        titles = " / ".join(entry["title"] for entry in entries)
        lines.append(f"- {codes}：{titles}")
    return (
        "当前功能列表存在重复功能（同一功能被按来源重复编号）：\n"
        + "\n".join(lines)
        + "\n请按功能语义合并：每个功能只保留一条 F 编号，来源合并写多个方案；"
        "如果某组实际上不是同一功能，请保留并在名称或验收要点中写清区别；"
        "不要删除真实功能或新增功能；保持功能编号连续。"
        "重新输出完整需求规格 Markdown，并在最后附上 JSON 自查块。"
    )


def _source_refs(line: str) -> tuple[list[tuple[str, str, str]], bool]:
    """Return ``[(name, short_id, code)]`` plus whether 来源：争议 is present."""
    segment_match = _SOURCE_SEGMENT.search(line or "")
    if segment_match is None:
        return [], False
    segment = segment_match.group(1).strip()
    disputed = "争议" in segment
    refs: list[tuple[str, str, str]] = []
    for match in _SOURCE_REF.finditer(segment):
        authors = [
            part.strip()
            for part in re.split(r"[、,，/]", match.group(1))
            if part.strip()
        ]
        codes = [
            code.strip()
            for code in re.split(r"[/、,，]", match.group(2))
            if code.strip()
        ]
        for author in authors:
            short_id = ""
            name = author
            if "#" in author:
                name, short_id = author.rsplit("#", 1)
                name, short_id = name.strip(), short_id.strip()
            for code in codes:
                refs.append((name, short_id, code))
    return refs, disputed


def _feature_coverage_landing(
    section: str, feature: ProposalFeature
) -> bool:
    if not section:
        return False
    if feature.code in section and (
        feature.author_name in section or feature.title in section
    ):
        return True
    if feature.title and feature.title in section:
        return True
    # Match a section clause against the feature title so a paraphrased
    # exclusion ("本次不做跨设备合并") still counts.
    for clause in re.split(r"[\n；;。]", section):
        cleaned = clause.strip()
        if not cleaned:
            continue
        if _jaccard(feature.title, cleaned) >= 0.5:
            return True
        if len(_compact(feature.title)) >= 4 and _compact(feature.title) in _compact(cleaned):
            return True
    return False


def lint_synthesized_spec(
    spec_md: str,
    *,
    proposal_features: list[ProposalFeature] | None = None,
    unresolved_dissent: list[str] | None = None,
    resolved_dissent: list[str] | None = None,
    declared_dissent: list[str] | None = None,
) -> SpecLintResult:
    features = list(proposal_features or [])
    unresolved = [item for item in (unresolved_dissent or []) if _normalize(item)]
    resolved = [item for item in (resolved_dissent or []) if _normalize(item)]
    # ``None`` means the caller did not provide a self-check block; an explicit
    # empty list means the Leader declared that no dissent remains.
    declared: list[str] | None = (
        [item for item in declared_dissent if _normalize(item)]
        if declared_dissent is not None
        else None
    )
    issues: list[LintIssue] = []
    sections = _sections(spec_md or "")

    # 1. Required sections.
    for section in SECTIONS:
        content = sections.get(section)
        if content is None:
            issues.append(
                LintIssue(
                    code="missing_section",
                    severity="error",
                    section=section,
                    message=f"缺少二级标题「{section}」。",
                    refs=[section],
                )
            )
        elif not content.strip():
            issues.append(
                LintIssue(
                    code="missing_section",
                    severity="error",
                    section=section,
                    message=f"「{section}」内容为空。",
                    refs=[section],
                )
            )

    # 2. Consecutive feature ids.
    entries = feature_entries(spec_md or "")
    codes = [entry["code"] for entry in entries]
    if entries:
        expected = [f"F-{index:02d}" for index in range(1, len(codes) + 1)]
        if codes != expected:
            issues.append(
                LintIssue(
                    code="non_consecutive_id",
                    severity="error",
                    section="功能列表",
                    message="功能编号必须从 F-01 开始连续递增。",
                    refs=codes,
                )
            )

    # 3. Exact (proposal_id, F-xx) provenance.
    by_name: dict[str, list[ProposalFeature]] = {}
    by_short: dict[str, list[ProposalFeature]] = {}
    by_pair: dict[tuple[str, str], ProposalFeature] = {}
    for feature in features:
        by_name.setdefault(feature.author_name, []).append(feature)
        by_short.setdefault(feature.short_id, []).append(feature)
        by_pair[(feature.proposal_id, feature.code)] = feature

    cited: set[tuple[str, str]] = set()
    for entry in entries:
        refs, disputed = _source_refs(entry["line"])
        if not refs and not disputed:
            issues.append(
                LintIssue(
                    code="invalid_feature_source",
                    severity="error",
                    section="功能列表",
                    message=(
                        f"{entry['code']}「{entry['title']}」没有可解析的来源；"
                        "请写「来源：方案 <作者> 的 F-xx」或显式标注「来源：争议」。"
                    ),
                    refs=[entry["code"]],
                )
            )
            continue
        for name, short_id, code in refs:
            candidates = by_short.get(short_id, []) if short_id else by_name.get(name, [])
            matches = [
                feature
                for feature in candidates
                if feature.code == code
                and (not short_id or feature.short_id == short_id)
            ]
            if len(matches) > 1:
                # Duplicate display names: only accept when exactly one candidate
                # actually owns this functional id.
                matches = list(
                    {
                        feature.proposal_id: feature for feature in matches
                    }.values()
                )
            if not matches:
                issues.append(
                    LintIssue(
                        code="invalid_feature_source",
                        severity="error",
                        section="功能列表",
                        message=(
                            f"{entry['code']} 的来源「方案 {name}"
                            f"{f'#{short_id}' if short_id else ''} 的 {code}」"
                            "在本轮提案中不存在。"
                        ),
                        refs=[f"{name} 的 {code}", entry["code"]],
                    )
                )
                continue
            feature = matches[0]
            cited.add((feature.proposal_id, feature.code))

    # 4. Reverse merge fidelity: every proposal feature must land somewhere.
    feature_map: dict[str, list[str]] = {}
    uncovered_features: list[str] = []
    open_section = sections.get("还没定的问题", "")
    excluded_section = sections.get("本版不做", "")
    for key in cited:
        feature_map.setdefault(f"{key[0]}:{key[1]}", []).append("功能列表")
    for feature in features:
        key = (feature.proposal_id, feature.code)
        landings = feature_map.setdefault(f"{feature.proposal_id}:{feature.code}", [])
        if key in cited:
            continue
        if _feature_coverage_landing(excluded_section, feature):
            landings.append("本版不做")
            continue
        if _feature_coverage_landing(open_section, feature):
            landings.append("还没定的问题")
            continue
        uncovered_features.append(
            f"{feature.author_name}:{feature.code} {feature.title}"
        )
        issues.append(
            LintIssue(
                code="feature_coverage",
                severity="error",
                section="功能列表",
                message=(
                    f"提案功能 {feature.author_name} 的 {feature.code}"
                    f"「{feature.title}」在终稿中没有落点："
                    "既未被功能列表引用，也未列入本版不做或还没定的问题。"
                ),
                refs=[f"{feature.proposal_id}:{feature.code}"],
            )
        )

    # 5. Duplicate features.
    duplicates = duplicate_feature_groups(spec_md or "")
    for group in duplicates:
        group_entries = group["entries"]
        assert isinstance(group_entries, list)
        group_codes = [entry["code"] for entry in group_entries]
        issues.append(
            LintIssue(
                code="duplicate_feature",
                severity="error",
                section="功能列表",
                message=(
                    "疑似重复功能："
                    + " / ".join(
                        f"{entry['code']} {entry['title']}"
                        for entry in group_entries
                    )
                    + "。请按功能语义合并并保留多条来源。"
                ),
                refs=group_codes,
            )
        )

    # 6. Process residue in 概述 / 本版不做 / 还没定的问题.
    for section, patterns in _PROCESS_RESIDUE.items():
        content = sections.get(section, "")
        for pattern in patterns:
            for match in pattern.finditer(content):
                issues.append(
                    LintIssue(
                        code="process_residue",
                        severity="error",
                        section=section,
                        message=(
                            f"「{section}」出现过程性修改痕迹：「{match.group(0).strip()}」；"
                            "交付规格只写当前结论，不写修改流水账。"
                        ),
                        refs=[section],
                    )
                )

    # 7a. Dissent fidelity.
    for item in unresolved:
        if open_section and not _mentions(open_section, item):
            issues.append(
                LintIssue(
                    code="dissent_fidelity",
                    severity="error",
                    section="还没定的问题",
                    message=f"未解决分歧没有原样列入「还没定的问题」：{item}",
                    refs=[item],
                )
            )
        if declared is not None and not any(
            _mentions(candidate, item) for candidate in declared
        ):
            issues.append(
                LintIssue(
                    code="dissent_fidelity",
                    severity="error",
                    section="还没定的问题",
                    message=f"未解决分歧没有出现在 Leader 自查 dissent_items：{item}",
                    refs=[item],
                )
            )
    for item in resolved:
        if open_section and _mentions(open_section, item):
            issues.append(
                LintIssue(
                    code="dissent_fidelity",
                    severity="error",
                    section="还没定的问题",
                    message=f"用户已裁决的分歧仍出现在「还没定的问题」：{item}",
                    refs=[item],
                )
            )
        if declared is not None and any(
            _mentions(candidate, item) for candidate in declared
        ):
            issues.append(
                LintIssue(
                    code="dissent_fidelity",
                    severity="error",
                    section="还没定的问题",
                    message=f"用户已裁决的分歧仍出现在 Leader 自查 dissent_items：{item}",
                    refs=[item],
                )
            )

    # 7b. Vague acceptance criteria (warning only; an empty section is an error
    # already reported above).
    acceptance = sections.get("验收标准", "")
    for line in acceptance.splitlines():
        cleaned = line.strip()
        if not cleaned or _VAGUE_ACCEPTANCE.search(cleaned) is None:
            continue
        if _FEATURE_CODE.search(cleaned) or _OBSERVABLE.search(cleaned):
            continue
        issues.append(
            LintIssue(
                code="vague_acceptance",
                severity="warning",
                section="验收标准",
                message=(
                    f"验收条目「{cleaned[:80]}」只有主观描述；"
                    "请绑定 F-xx 或可观察的判定条件。"
                ),
                refs=["验收标准"],
            )
        )

    return SpecLintResult(
        ok=not any(issue.severity == "error" for issue in issues),
        issues=issues,
        feature_map=feature_map,
        uncovered_features=uncovered_features,
    )


def format_lint_feedback(result: SpecLintResult) -> str:
    """Prompt fragment asking the Leader to fix every concrete error."""
    lines: list[str] = []
    for issue in result.issues:
        if issue.severity != "error":
            continue
        lines.append(f"- [{issue.code} / {issue.section}] {issue.message}")
    if not lines:
        return ""
    return (
        "终稿没有通过确定性 Linter 校验，必须修复以下全部问题后重新输出完整规格：\n"
        + "\n".join(lines)
        + "\n要求：六个二级标题齐全；功能编号从 F-01 连续；每条功能写精确来源"
        "「来源：方案 <作者>[#<short_id>] 的 F-xx」；提案功能不得静默丢失；"
        "概述 / 本版不做 / 还没定的问题不得出现修改过程；未解决分歧逐条保留。"
        "重新输出完整需求规格 Markdown，并在最后附上 JSON 自查块。"
    )


def lint_report_payload(result: SpecLintResult) -> dict:
    """JSON-safe report persisted on system messages / decision revisions."""
    return {
        "ok": result.ok,
        "issues": [issue.model_dump() for issue in result.issues],
        "feature_map": result.feature_map,
        "uncovered_features": result.uncovered_features,
    }


__all__ = [
    "SECTIONS",
    "LintIssue",
    "ProposalFeature",
    "SpecLintResult",
    "duplicate_feature_groups",
    "extract_proposal_features",
    "feature_entries",
    "feature_signature",
    "format_lint_feedback",
    "leader_dedup_hint",
    "lint_report_payload",
    "lint_synthesized_spec",
]
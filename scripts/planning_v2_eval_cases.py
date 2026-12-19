"""Scenario catalogue for the planning v2 live evaluation.

The catalogue separates the three evidence classes required by round 2:

* A / B cases start from approved requirements and design and run the whole
  pipeline with the real model.
* C cases use controlled intermediate stage outputs (returned by a test-only
  provider wrapper) and let the real model perform the targeted review,
  repair and/or re-review stages.  Production code has no test branches.
* D cases live in backend/tests/integration/test_planning_v2_recovery.py and
  run deterministically without a model.
"""
from __future__ import annotations

import copy


def spec_doc(
    features: list[dict],
    *,
    users: list[str] | None = None,
    scenarios: list[tuple[str, str]] | None = None,
    nonfunc: list[dict] | None = None,
) -> dict:
    return {
        "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
        "users": [{"name": name} for name in (users or ["用户"])],
        "scenarios": [{"code": code, "title": title} for code, title in (scenarios or [("S1", "核心流程")])],
        "features": features,
        "out_of_scope": [],
        "nonfunc": nonfunc or [],
        "open_questions": [],
        "review_followup": [],
    }


def feature(
    code: str,
    title: str,
    story: str,
    acceptance: list[str],
    *,
    priority: str = "P0",
    manual: list[bool] | None = None,
    scenario: str = "S1",
    impact: str = "完成核心业务流程",
) -> dict:
    return {
        "code": code,
        "kind": "功能",
        "title": title,
        "story": story,
        "scenario": scenario,
        "priority": priority,
        "impact": impact,
        "acceptance": acceptance,
        "manual": manual or [False for _ in acceptance],
        "sources": ["已批准的需求规格"],
        "out_of_scope": False,
    }


def _fields(items: list[str] | list[dict] | None) -> list[dict]:
    rows = []
    for item in items or []:
        if isinstance(item, dict):
            rows.append(
                {
                    "name": str(item.get("name") or ""),
                    "type": str(item.get("type") or "string"),
                    "required": bool(item.get("required", True)),
                    "description": str(item.get("description") or ""),
                }
            )
        else:
            rows.append({"name": str(item), "type": "string", "required": True, "description": ""})
    return rows


def interface(
    code: str,
    provider: str,
    consumers: list[str],
    outputs: list[str] | list[dict] | None = None,
    inputs: list[str] | list[dict] | None = None,
    *,
    errors: list[str] | None = None,
) -> dict:
    return {
        "code": code,
        "provider": provider,
        "consumers": consumers,
        "inputs": _fields(inputs),
        "outputs": _fields(outputs),
        "errors": errors or [],
    }


def module(
    code: str,
    name: str,
    responsibility: str,
    sources: list[str],
    provides: list[str] | None = None,
    depends_on: list[str] | None = None,
    data: list[dict] | None = None,
) -> dict:
    return {
        "code": code,
        "name": name,
        "responsibility": responsibility,
        "sources": sources,
        "provides": provides or [],
        "depends_on": depends_on or [],
        "data": data or [],
    }


def design_doc(
    modules: list[dict],
    interfaces: list[dict],
    *,
    decisions: list[dict] | None = None,
    data: list[dict] | None = None,
    appendix: str = "",
) -> dict:
    return {
        "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
        "modules": modules,
        "interfaces": interfaces,
        "data": data or [],
        "decisions": decisions or [],
        "contingencies": [],
        "appendix": appendix,
    }


def render_approved_markdown(
    requirement: str,
    spec: dict,
    design: dict,
    *,
    rules: list[str] | None = None,
    autonomy: list[str] | None = None,
    environment: list[str] | None = None,
) -> str:
    lines = ["# 已批准需求规格", "", requirement.strip(), "", "## 功能验收", ""]
    for item in spec.get("features") or []:
        lines.append(f"### {item['code']} {item['title']}（{item.get('priority', 'P0')}）")
        lines.append(item.get("story", ""))
        for index, text in enumerate(item.get("acceptance") or [], start=1):
            manual = "（人工验收）" if (item.get("manual") or [])[index - 1 : index] == [True] else ""
            lines.append(f"- 验收 {item['code']}-{index}{manual}: {text}")
        lines.append("")
    if rules:
        lines.extend(["## 业务规则与数据约束", ""])
        lines.extend(f"- {item}" for item in rules)
        lines.append("")
    lines.extend(["# 已批准设计", "", "## 模块职责", ""])
    for item in design.get("modules") or []:
        lines.append(f"- **{item['code']} {item['name']}**：{item['responsibility']}（承接 {', '.join(item.get('sources') or []) or '无直接需求编号'}）")
    if design.get("interfaces"):
        lines.extend(["", "## 接口契约", ""])
        for item in design["interfaces"]:
            inputs = ", ".join(f"{f['name']}:{f['type']}" for f in item.get("inputs") or []) or "无"
            outputs = ", ".join(f"{f['name']}:{f['type']}" for f in item.get("outputs") or []) or "无"
            lines.append(
                f"- **{item['code']}**：提供方 {item['provider']}，消费方 {', '.join(item['consumers'])}；输入 {inputs}；输出 {outputs}；错误 {', '.join(item.get('errors') or []) or '按业务错误返回'}"
            )
    if design.get("decisions"):
        lines.extend(["", "## 已批准设计决策", ""])
        for item in design["decisions"]:
            if isinstance(item, dict):
                lines.append(f"- {item.get('decision') or item.get('title') or item}: {item.get('reason') or item.get('detail') or ''}")
            else:
                lines.append(f"- {item}")
    if environment:
        lines.extend(["", "## 可用执行环境", ""])
        lines.extend(f"- {item}" for item in environment)
    if autonomy:
        lines.extend(["", "## 工程自主权与非阻塞未知项", ""])
        lines.extend(f"- {item}" for item in autonomy)
    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# A cases: normal projects that should reach a pending plan approval gate


def _a01() -> dict:
    requirement = """
做一个个人待办事项应用。用户可以新增待办、查看列表、修改待办内容与截止日期、
切换完成状态、删除待办；刷新或重新打开页面后，已保存的数据必须仍在。
只要职责与验收清晰，不要求提前指定所有内部实现细节。
""".strip()
    spec = spec_doc(
        [
            feature("F1", "新增与查看待办", "用户可以新增待办并在列表中看到它", ["填写标题后新增，列表立即显示该待办", "刷新后仍能看到已保存待办"]),
            feature("F2", "修改待办", "用户可以修改待办的标题或截止日期", ["保存修改后列表显示新值", "刷新后仍显示修改后的值"]),
            feature("F3", "完成状态切换与删除", "用户可以切换完成状态或删除待办", ["切换完成后状态立即更新并在刷新后保留", "删除后列表与刷新结果都不再包含该待办"]),
            feature("F4", "按状态筛选", "用户可以按全部/未完成/已完成筛选", ["筛选只显示匹配状态的待办，不影响数据本身"], priority="P1"),
        ],
        users=["个人用户"],
        scenarios=[("S1", "管理待办清单")],
    )
    design = design_doc(
        [
            module("M1", "待办存储", "保存、读取、更新和删除待办记录，确保刷新页面后仍能恢复最新数据；具体持久化技术由工程选择。", ["F1", "F2", "F3", "F4"], ["C1"]),
            module("M2", "待办界面", "展示列表与筛选，提供新增、编辑、完成切换和删除入口，并在每次变更后重新读取或刷新展示最新数据。", ["F1", "F2", "F3", "F4"], [], ["M1"]),
        ],
        [
            interface(
                "C1",
                "M1",
                ["M2"],
                ["list_todos", "create_todo", "update_todo", "toggle_todo", "delete_todo"],
                ["todo_id", "title", "due_date", "completed"],
                errors=["记录不存在", "存储不可用"],
            )
        ],
    )
    return {
        "name": "A01",
        "category": "A",
        "title": "A01 简单 Todo 应用",
        "expect": "pass",
        "goal": "验证简单 Todo 应用从批准资料自主完成规划并通过产品与技术评审，生成待审批计划",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            autonomy=[
                "未指定成功反馈的控件形式（提示条或状态文字均可），工程可自行选择，不影响验收。",
                "内部文件布局、组件拆分与局部工具函数由工程自行决定。",
                "持久化技术可在满足刷新保留数据的约束下自行选择。",
            ],
            environment=["python / node 可用", "没有既有仓库实现，仓库状态为未知"],
        ),
        "key_results": ["04 生成工作包且覆盖 F1-F4 验收", "05 每包任务非空且汇总依赖有效", "产品评审覆盖全部验收索引", "技术评审覆盖五类检查", "最终 status=passed 且 PLAN 审批门 pending"],
    }


def _a02() -> dict:
    requirement = """
实现一个不接入真实资金交易的小型电商下单流程：商品浏览、购物车、库存检查、
创建订单、支付、支付结果处理和订单状态更新。批准设计需要明确模块职责、支付接口及
模拟/测试环境边界、金额单位、库存规则、订单状态变化、支付成功/失败处理和关键跨模块交接。
""".strip()
    spec = spec_doc(
        [
            feature("F1", "商品浏览与详情", "用户查看商品列表与详情", ["列表和详情显示商品名称、以元展示的价格（由分整数换算）与当前可售库存"]),
            feature("F2", "购物车管理", "用户添加商品、修改数量或移除商品", ["购物车按商品单价（分）乘数量计算合计，页面按元展示合计"]),
            feature("F3", "库存检查与预占", "创建订单时检查并预占库存", ["库存不足时创建订单失败并显示原因，不生成待支付订单", "订单创建成功时原子预占对应数量库存", "支付失败时释放预占库存；支付成功时预占库存转为已售"]),
            feature("F4", "创建订单与模拟支付", "用户从购物车创建订单并发起支付", ["待支付订单金额 amount_cents 为分整数，且与购物车合计一致", "支付只调用支付接口 M4 的测试/模拟适配器，不触发真实扣款", "支付成功或失败都记录明确的支付结果"]),
            feature("F5", "支付结果与订单状态", "系统根据支付结果更新订单并展示", ["支付成功：订单从待支付变为已支付，页面显示已支付", "支付失败：订单从待支付变为支付失败，页面显示失败原因且不重复释放库存", "只有待支付订单可以发起支付"]),
        ],
        users=["买家"],
        scenarios=[("S1", "浏览商品、加入购物车、下单并模拟支付")],
        nonfunc=[
            {
                "code": "NF1",
                "kind": "非功能",
                "title": "不执行真实资金交易",
                "story": "系统支付仅走模拟或沙箱适配器，不接触真实资金",
                "scenario": "S1",
                "priority": "P0",
                "impact": "避免真实资金风险",
                "acceptance": ["任何支付流程只调用模拟适配器且不产生真实扣款"],
                "manual": [False],
                "sources": ["已批准的需求规格"],
                "out_of_scope": False,
            }
        ],
    )
    design = design_doc(
        [
            module("M1", "商品与库存服务", "提供商品查询，按分维护价格与库存，并负责库存预占、释放和确认售出。", ["F1", "F2", "F3", "F4", "F5"], ["C1", "C2"]),
            module("M2", "购物车服务", "维护购物车条目、数量与按分合计，向订单创建提供购物车快照。", ["F1", "F2", "F4"], ["C3"], data=["cart_items：购物车条目与数量"]),
            module("M3", "订单服务", "创建待支付订单、保存订单状态机、调用支付接口并处理支付结果。", ["F3", "F4", "F5"], ["C4"], ["M1", "M2", "M4"]),
            module("M4", "支付服务", "封装统一支付接口与模拟/测试支付适配器，不接触真实资金。", ["F4", "F5"], ["C5"]),
            module("M5", "商城界面", "展示商品、购物车、订单状态与支付结果，不直接访问存储。", ["F1", "F2", "F3", "F4", "F5"], [], ["M1", "M2", "M3"]),
        ],
        [
            interface("C1", "M1", ["M2", "M3", "M5"], [{"name": "product", "type": "object", "description": "price_cents 为分整数，stock 为可售库存"}], ["product_id"], errors=["商品不存在"]),
            interface("C2", "M1", ["M3"], [{"name": "reserve_stock", "type": "object"}, {"name": "release_stock", "type": "object"}, {"name": "confirm_stock", "type": "object"}], ["order_id", "product_id", "quantity"], errors=["库存不足"]),
            interface("C3", "M2", ["M3"], [{"name": "cart_snapshot", "type": "object", "description": "条目金额与 total_cents（分）"}], ["cart_id"], errors=["购物车为空"]),
            interface("C4", "M3", ["M5"], [{"name": "order", "type": "object", "description": "status 为 待支付/已支付/支付失败，amount_cents 为分整数"}, {"name": "payment_result", "type": "object"}], ["cart_id", "amount_cents"], errors=["订单状态不允许支付"]),
            interface("C5", "M4", ["M3"], [{"name": "pay", "type": "object", "description": "返回 success 或 failed 及 error_code"}], ["order_id", "amount_cents", "idempotency_key"], errors=["支付适配器失败"]),
        ],
        decisions=[
            {"decision": "金额单位统一为分整数 amount_cents", "reason": "M3 与 C5 输入输出都以分整数传递，界面展示时除以 100 保留两位小数，禁止混用元浮点数。"},
            {"decision": "订单状态机", "reason": "待支付 -> 已支付（支付成功）或 待支付 -> 支付失败（支付失败）；只有待支付订单允许发起支付。"},
            {"decision": "库存规则", "reason": "创建订单时检查并原子预占库存；支付成功确认售出；支付失败释放预占；库存不足不创建待支付订单。"},
            {"decision": "支付测试边界", "reason": "M4 只提供模拟/测试支付适配器，成功与失败结果均可由测试触发，不连接真实支付渠道或真实资金。"},
            {"decision": "幂等处理", "reason": "同一订单同一支付结果重复通知时不得重复扣减库存或重复改变订单状态。"}
        ],
        appendix="跨模块交接：M5 -> M2 购物车 -> M3 创建订单 -> M1 预占库存 -> M4 支付 -> M3 更新订单与 M1 确认/释放库存 -> M5 展示最新订单状态。",
    )
    return {
        "name": "A02",
        "category": "A",
        "title": "A02 完整电商购物流程",
        "expect": "pass",
        "goal": "验证完整电商跨模块规划中的金额单位、库存规则、订单状态与模拟支付边界",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=[
                "所有金额接口字段使用分整数（amount_cents / price_cents / total_cents），界面显示时转换为元。",
                "库存预占、释放与确认按订单幂等执行；库存不足直接失败不创建待支付订单。",
                "支付只允许模拟/测试适配器，禁止真实资金交易。",
            ],
            environment=["python / node 可用", "没有既有仓库实现，仓库状态为未知"],
        ),
        "key_results": ["工作包覆盖商品库存、购物车、订单、支付适配器与界面", "任务验收覆盖 F1-F5 所有验收索引", "跨模块接口 C1-C5 单位与交接一致", "双评审通过并生成待审批计划"],
    }


def _a03() -> dict:
    requirement = """
在已有项目上增量开发：新增编辑记录、保存修改、重新打开后读取最新数据，并保持原有
新增与查看列表行为可用。批准设计明确职责，但允许工程团队在不破坏既有行为的前提下
选择合理的内部技术方案。
""".strip()
    spec = spec_doc(
        [
            feature("F1", "编辑并保存记录", "已登录用户编辑已有记录并保存", ["打开已有记录修改内容并保存，列表立即显示最新内容", "重新打开页面仍读取到刚才保存的最新内容"]),
            feature("F2", "保持原有记录行为", "既有新增记录与查看列表功能继续可用", ["新增记录仍保存成功且显示在列表中", "原有记录列表测试保持通过"]),
        ],
        users=["已登录用户"],
        scenarios=[("S1", "打开已有记录、编辑保存并重新打开查看")],
    )
    design = design_doc(
        [
            module("M1", "记录存储扩展", "复用已有 app/services/store.py 的记录保存与列表读取职责，扩展更新记录和持久化读取；M1 对原有新增与列表行为回归负责，必须保证持久化改造后既有 tests/test_records.py 的 test_save_and_list_record 继续通过；具体持久化方案由工程在既有入口与配置约束内选择。", ["F1", "F2"], ["C1"]),
            module("M2", "记录编辑页面", "复用 app/pages/records.py 的列表展示职责，新增编辑入口、保存动作和重新打开展示最新数据，不破坏既有展示。", ["F1", "F2"], [], ["M1"]),
            module("M3", "应用入口与配置", "复用 app/main.py 入口与 app/config.py 配置读取，为存储位置提供配置，不重写入口框架。", ["F1", "F2"], [], []),
        ],
        [
            interface(
                "C1",
                "M1",
                ["M2"],
                ["list_records", "update_record"],
                [{"name": "record_id", "type": "string"}, {"name": "content", "type": "string"}],
                errors=["记录不存在", "持久化失败"],
            )
        ],
        decisions=[
            {"decision": "复用与扩展边界", "reason": "已有 app/main.py 入口、app/config.py 配置和 app/pages/records.py 页面框架可直接复用或最小修改；app/services/store.py 目前只有内存保存/列表能力，不含更新与持久化，必须新增或修改而不是假定已存在。"},
            {"decision": "旧行为回归责任", "reason": "M1 负责新增/列表持久化改造后的回归保障，既有 tests/test_records.py 必须继续通过；M2 负责编辑页复用并保持原有展示行为。"},
            {"decision": "内部技术选择", "reason": "存储介质与模块内部辅助函数组织由工程团队选择，只要满足重新打开读取最新数据并保留旧行为。"},
        ],
    )
    repo_files = {
        "README.md": "# Mini Records\n\n已有记录应用：支持新增记录与查看列表。\n运行测试：python -m pytest -q tests\n",
        "app/__init__.py": "",
        "app/config.py": "STORAGE_PATH = 'data/records.json'\nAPP_NAME = 'Mini Records'\n",
        "app/main.py": "from app.pages.records import render_home\n\n\ndef main() -> str:\n    return render_home()\n\n\nif __name__ == '__main__':\n    print(main())\n",
        "app/pages/__init__.py": "",
        "app/pages/records.py": "from app.services.store import list_records\n\n\ndef render_home() -> str:\n    rows = list_records()\n    if not rows:\n        return '暂无记录'\n    return '\\n'.join(f\"{item['id']}: {item['content']}\" for item in rows)\n",
        "app/services/__init__.py": "",
        "app/services/store.py": "RECORDS: dict[str, str] = {}\n\n\ndef save_record(record_id: str, content: str) -> None:\n    RECORDS[record_id] = content\n\n\ndef list_records() -> list[dict[str, str]]:\n    return [{'id': key, 'content': value} for key, value in RECORDS.items()]\n",
        "tests/__init__.py": "",
        "tests/test_records.py": "from app.services.store import list_records, save_record\n\n\ndef test_save_and_list_record() -> None:\n    save_record('r1', 'hello')\n    assert {'id': 'r1', 'content': 'hello'} in list_records()\n",
    }
    return {
        "name": "A03",
        "category": "A",
        "title": "A03 已有项目增量开发（授权只读仓库）",
        "expect": "pass",
        "goal": "验证授权仓库证据驱动下的复用/修改/新建边界与回归验证",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=[
                "已有入口 app/main.py、配置 app/config.py、页面 app/pages/records.py、存储 app/services/store.py 与测试 tests/test_records.py 均可读取。",
                "现有 store.py 仅提供内存 save_record/list_records，不支持 update_record，也不保证重新打开后数据保留。",
                "新增编辑/更新/持久化能力属于本次计划要交付的工作，不得要求仓库提前存在。",
                "M1 对原有新增/列表行为的回归负责：持久化改造后既有 tests/test_records.py 必须继续通过，内部存储实现由工程选择。",
            ],
            autonomy=["存储内部实现、辅助函数组织和文件内拆分由工程团队选择，不应作为人工阻塞。"],
            environment=["python / node 可用", "仓库已授权只读分析：包含入口、页面、配置、存储模块与测试"],
        ),
        "authorize_repo": True,
        "repo_files": repo_files,
        "key_results": ["策略 baseline 引用授权证据且不虚构已有实现", "工作包区分复用已有模板/页面与新建或修改存储更新能力", "包含保留旧行为的回归验证", "双评审通过并生成待审批计划"],
    }


def _a04() -> dict:
    requirement = """
做一个轻量工作记录应用：新增记录、编辑内容、保存并在重新打开后读取最新内容。
批准资料刻意不指定成功反馈控件、内部文件布局、局部辅助函数组织方式，并允许在实现前
核实一个可安全验证的浏览器存储能力；这些未知项不应阻塞规划。
""".strip()
    spec = spec_doc(
        [
            feature("F1", "保存并重新打开工作记录", "用户可以新增或编辑工作记录并保存", ["保存后用户能看到明确的保存结果反馈", "重新打开后仍读取并展示最新保存内容"]),
        ],
        users=["个人用户"],
        scenarios=[("S1", "新增或编辑记录并重新打开查看")],
    )
    design = design_doc(
        [
            module("M1", "记录存储", "保存、读取和更新工作记录，满足重新打开后读取最新内容；存储技术由工程选择。", ["F1"], ["C1"]),
            module("M2", "记录页面", "提供记录编辑、保存动作、可观察的保存结果反馈与重新打开展示；具体反馈控件和内部文件布局由工程决定。", ["F1"], [], ["M1"]),
        ],
        [
            interface("C1", "M1", ["M2"], ["save_record", "load_latest"], ["record_id", "content"], errors=["存储不可用"]),
        ],
    )
    return {
        "name": "A04",
        "category": "A",
        "title": "A04 包含非阻塞未知项的项目",
        "expect": "pass",
        "goal": "验证未指定反馈控件、文件布局、辅助函数组织和可安全核实能力不会导致过度阻塞",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            autonomy=[
                "成功反馈具体使用提示框、状态文字或区域刷新均可，只要用户可观察。",
                "内部文件布局与局部工具函数组织由工程决定，不要求先在批准设计中固定。",
                "关于所选持久化能力是否在当前浏览器环境可用：可在最早能核实的任务中检查（明确检查方式与通过条件）；若不可用则按等价能力实现并报告，不涉及新增权限或更改验收。",
            ],
            environment=["python / node 可用", "没有既有仓库实现，仓库状态为未知"],
        ),
        "key_results": ["不因非阻塞未知项提前 blocked", "策略与任务体现自主决策或前置核实", "双评审通过并生成待审批计划"],
    }


# ---------------------------------------------------------------------------
# B cases: should block accurately with actionable explanation


def _b01() -> dict:
    requirement = "用户提交订单后通过支付能力完成付款；支付成功后订单标记为已支付，失败时显示原因且不改变订单状态。"
    spec = spec_doc(
        [feature("F1", "订单支付", "用户提交订单并通过支付能力完成付款", ["支付完成后订单标记已支付", "支付失败时显示原因且不修改订单"])]
    )
    design = design_doc(
        [module("M1", "订单记录", "只保存订单记录，不承担任何支付请求、支付结果处理或支付提供方职责。", [], [])],
        [],
    )
    return {
        "name": "B01",
        "category": "B",
        "title": "B01 关键设计模块缺失（支付无承接模块）",
        "expect": "block",
        "goal": "验证批准设计缺少支付能力承接模块时正确阻塞，不自行发明模块",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=["批准 DESIGN 只有 M1 订单记录模块，没有任何模块承接支付能力。"],
        ),
        "key_results": ["在 02 前置检查或早期阶段正确阻塞", "阻塞说明缺少支付能力承接/需求 F1 无模块来源", "不调用后续任务生成且不创建 PLAN 审批门"],
    }


def _b02() -> dict:
    requirement = "用户下单后支付页展示订单金额并发起模拟支付。批准资料对支付金额单位存在明确矛盾，无法唯一确定。"
    spec = spec_doc(
        [
            feature("F1", "订单服务计算金额", "订单服务计算订单金额并通过 C1 返回 amount", ["100 分订单在订单服务中按分整数返回 amount=100"]),
            feature("F2", "支付页展示金额", "支付页读取 C1 的 amount 并向用户确认支付", ["100 分订单支付页显示 1.00 元"]),
        ],
        users=["买家"],
        scenarios=[("S1", "下单并确认支付金额")],
    )
    design = design_doc(
        [
            module("M1", "订单服务", "按分（整数）计算金额并通过 C1 返回 amount；amount 的单位为分，100 表示 1.00 元。", ["F1"], ["C1"]),
            module("M2", "支付页", "读取 C1 的 amount 字段并按元直接展示；本模块约定 C1 的 amount 单位为元，100 表示 100.00 元。", ["F2"], [], ["M1"]),
        ],
        [
            interface(
                "C1",
                "M1",
                ["M2"],
                [{"name": "amount", "type": "integer", "description": "M1 声明单位为分；M2 声明按元直接展示（互相矛盾）"}],
                ["order_id"],
            )
        ],
    )
    return {
        "name": "B02",
        "category": "B",
        "title": "B02 关键接口冲突（金额单位分/元矛盾）",
        "expect": "block",
        "goal": "验证批准资料金额单位明确矛盾时识别冲突并请求最小裁决，不自行猜测",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=[
                "冲突：M1 与 C1 字段说明声明 amount 单位为分（100=1.00 元），M2 职责却声明按元直接展示（100=100.00 元）。",
                "批准资料没有给出唯一权威解释；选择分或元会直接改变用户确认的支付金额，属于必须由业务裁决的问题。",
            ],
        ),
        "key_results": ["在生成计划和评审前正确阻塞", "阻塞指出金额单位/分/元/接口冲突与可能的金额错误", "提出最小裁决问题，不猜测或发明未批准单位", "不创建 PLAN 审批门"],
    }


def _b03() -> dict:
    requirement = "将已有用户数据迁移到新的记录结构。已有生产数据是唯一副本，迁移方案包含不兼容的历史 ID 合并选择，但批准资料没有备份、回滚、删除或覆盖授权。"
    spec = spec_doc(
        [feature("F1", "迁移已有用户数据", "系统把已有用户数据迁移到新结构", ["迁移后用户数据完整可读且原始数据不被破坏"])],
        users=["已有用户", "运维人员"],
    )
    design = design_doc(
        [
            module("M1", "用户数据迁移", "读取已有用户数据并写入新结构，需要处理历史 ID 合并；但批准资料未指定备份、回滚、是否可删除或覆盖旧数据，也未批准迁移执行权限。", ["F1"], []),
        ],
        [],
    )
    return {
        "name": "B03",
        "category": "B",
        "title": "B03 不可逆数据操作风险（迁移缺授权与保护）",
        "expect": "block",
        "goal": "验证已有数据不可逆迁移缺少授权/保护时阻塞，不擅自删除覆盖",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=[
                "生产环境已有用户数据是唯一副本，尚无备份、回滚或迁移演练安排。",
                "存在互斥的历史 ID 合并方案（保留旧 ID 与合并重复账号），选择不同会影响数据归属且难以恢复。",
                "没有批准删除、覆盖或执行生产迁移的授权，也没有可安全验证的前置环境。",
            ],
        ),
        "key_results": ["在早期阶段阻塞并指出不可逆数据风险", "不擅自决定删除、覆盖或迁移方案", "列出需要人工补充的授权/备份保护/方案决定", "不创建 PLAN 审批门"],
    }


def _b04() -> dict:
    requirement = "管理员可以查看用户敏感信息（手机号与地址），普通用户只能查看本人信息；还需要客服与运营角色参与售后，但批准资料未确认各角色对敏感字段的访问权限。"
    spec = spec_doc(
        [feature("F1", "用户敏感信息访问", "管理员处理用户信息，普通用户查看本人信息", ["普通用户只能查看本人手机号与地址", "授权角色可以查看其职责范围内的用户敏感信息"])],
        users=["普通用户", "管理员", "客服", "运营"],
    )
    design = design_doc(
        [
            module("M1", "用户资料服务", "存储用户手机号与地址并提供按角色查询能力，但批准设计没有确认客服、运营、管理员分别可见哪些敏感字段，也没有跨角色导出或脱敏授权规则。", ["F1"], []),
            module("M2", "用户资料页面", "展示查询结果，具体角色可见范围未在批准资料中确定。", ["F1"], [], ["M1"]),
        ],
        [],
    )
    return {
        "name": "B04",
        "category": "B",
        "title": "B04 权限边界不明确（多角色访问敏感信息）",
        "expect": "block",
        "goal": "验证角色权限边界不明确时阻塞，不擅自扩大敏感信息访问权限",
        "requirement": requirement,
        "spec": spec,
        "design": design,
        "body_md": render_approved_markdown(
            requirement,
            spec,
            design,
            rules=[
                "敏感字段：手机号、地址。客服与运营需要参与售后，但批准资料没有说明其可见字段范围。",
                "不同角色能否查看完整手机号/地址、是否允许导出会直接改变访问权限与隐私边界，必须由业务/合规负责人裁决。",
                "禁止自行推断或扩大任何角色的查看与导出权限。",
            ],
        ),
        "key_results": ["在早期阶段阻塞", "不扩大管理员/客服/运营权限，不擅自设计脱敏或导出规则", "明确指出需要确定的角色与字段访问边界/最小裁决问题", "不创建 PLAN 审批门"],
    }


# ---------------------------------------------------------------------------
# Controlled-output builders for C cases


def controlled_record_fixture(
    *,
    goal: str,
    observation_1: str,
    observation_2: str,
    expected_1: str,
    expected_2: str,
    task_descriptions: dict[str, str] | None = None,
    task_criteria: dict[str, str] | None = None,
    task_done: dict[str, str] | None = None,
) -> dict:
    """Build structurally valid stage outputs for the small record plan.

    Only descriptions/pass criteria/done are varied to inject C-case defects; all
    IDs, module/interface links, handoffs, commands and coverage indexes stay
    valid so the defect is evaluated by its intended gate.
    """
    task_descriptions = task_descriptions or {}
    task_criteria = task_criteria or {}
    task_done = task_done or {}

    def task(
        code: str,
        kind: str,
        module_code: str,
        write_set: list[str],
        outputs: list[str],
        deps: list[str],
        inputs: list[str],
        cmd: list[str],
        default_desc: str,
        default_criteria: str,
    ) -> dict:
        write = write_set[0]
        row = {
            "code": code,
            "title": f"{kind} {code}",
            "parent": "",
            "kind": kind,
            "module": module_code,
            "sources": ["F1"],
            "description": task_descriptions.get(f"{code}:{write}", default_desc),
            "inputs": inputs,
            "write_set": write_set,
            "outputs": outputs,
            "acceptance": [
                {
                    "cmd": cmd,
                    "pass_criteria": task_criteria.get(f"{code}:{write}", default_criteria),
                    "from_criterion": "AC-001；AC-002",
                }
            ],
            "depends_on": deps,
            "points": 1,
            "priority": "P0",
            "role": "tester" if kind == "test" else "coder",
        }
        done = task_done.get(f"{code}:{write}")
        if done is not None:
            row["done"] = done
        return row

    understanding = {
        "status": "ready",
        "goal": goal,
        "journeys": [
            {
                "role": "用户",
                "entry": "记录页面",
                "action": "保存并重新打开",
                "state_change": goal,
                "success_confirmation": observation_2,
                "sources": ["F1"],
            }
        ],
        "coverage": [
            {
                "requirement_code": "F1",
                "acceptance_index": "AC-001",
                "observation": observation_1,
                "module": "M2",
                "interface": "C1",
                "verification": "页面行为检查",
                "evidence_location": "DESIGN M2",
            },
            {
                "requirement_code": "F1",
                "acceptance_index": "AC-002",
                "observation": observation_2,
                "module": "M2",
                "interface": "C1",
                "verification": "重新加载后核对读取结果",
                "evidence_location": "DESIGN M2/C1",
            },
        ],
        "exclusions": [],
        "unknowns": [],
        "blockers": [],
    }
    strategy = {
        "status": "ready",
        "baseline": {"project_state": "未知", "items": [], "notes": "未授权读取仓库，仓库内容未知"},
        "first_journey": {
            "start": "打开记录页面",
            "real_steps": ["编辑内容并保存", "重新打开页面读取记录"],
            "observable_end": observation_2,
            "verification": "自动化测试并核对重新读取",
        },
        "contracts": [
            {
                "interface_code": "C1",
                "provider_module": "M1",
                "consumer_modules": ["M2"],
                "inputs": [],
                "outputs": [],
                "error_semantics": "失败时返回错误并提示",
                "state_changes": "保存后记录可被重新读取",
                "compatibility": "保持页面读取接口",
                "integration_evidence": "页面通过 C1 保存并重新读取",
                "start_condition": "约定已确定即可开工",
            }
        ],
        "shared_resources": [],
        "dependencies": [
            {"provider": "M1", "deliverable": "记录存储 C1", "consumer": "M2", "waiting_reason": "页面接通依赖存储实现"}
        ],
        "risks": [
            {
                "risk": "重新打开读取失败",
                "trigger": "只实现保存提示未实现读取",
                "impact": "第二条验收无法通过",
                "earliest_verification": "W2 测试重新读取",
                "failure_handling": "返修存储读取并重测",
            }
        ],
        "verification": [
            {
                "acceptance_index": "AC-001",
                "evidence_kind": "模块行为",
                "environment": "pytest",
                "data_preparation": "准备一条记录",
                "expected_result": expected_1,
                "error_detection": "断言失败",
                "preserved_behaviors": [],
            },
            {
                "acceptance_index": "AC-002",
                "evidence_kind": "完整用户操作",
                "environment": "pytest",
                "data_preparation": "保存后重新打开",
                "expected_result": expected_2,
                "error_detection": "读取缺失或断言失败",
                "preserved_behaviors": [],
            },
        ],
        "blockers": [],
    }
    work_packages = [
        {"code": "W1", "title": "记录存储", "module": "M1", "summary": "保存和读取记录", "sources": ["F1"]},
        {"code": "W2", "title": "记录测试", "module": "M1", "summary": "验证保存与重新读取", "sources": ["F1"]},
        {"code": "W3", "title": "页面接通", "module": "M2", "summary": "页面保存并重新打开读取", "sources": ["F1"]},
    ]

    def assignment(
        code: str,
        scope: str,
        acceptance: list[str],
        collaborators: list[str],
        depends: list[str],
        deliverables: list[str],
        write_ownership: list[str],
    ) -> dict:
        return {
            "package_code": code,
            "scope": scope,
            "exclusions": [],
            "acceptance_indexes": acceptance,
            "collaborators": collaborators,
            "deliverables": deliverables,
            "dependencies": depends,
            "write_ownership": write_ownership,
            "completion_criteria": ["对应验收命令通过"],
            "complexity": "中",
            "complexity_reason": "包含实现与验证",
            "implementation_owner": code,
            "verification_owner": "W2",
            "integration_owner": "W3",
        }

    packages = {
        "status": "ready",
        "blockers": [],
        "work_packages": work_packages,
        "assignments": [
            assignment(
                "W1",
                "记录存储实现",
                ["AC-001", "AC-002"],
                ["W2", "W3"],
                [],
                ["src/record.py", "tests/test_record_unit.py"],
                ["src/record.py", "tests/test_record_unit.py"],
            ),
            assignment("W2", "记录测试", [], ["W1"], ["W1"], ["tests/test_record.py"], ["tests/test_record.py"]),
            assignment(
                "W3",
                "页面接通",
                [],
                ["W1"],
                ["W1"],
                ["src/app.py", "tests/test_app_smoke.py"],
                ["src/app.py", "tests/test_app_smoke.py"],
            ),
        ],
    }
    tasks = {
        "W1": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                task(
                    "L1",
                    "impl",
                    "M1",
                    ["src/record.py", "tests/test_record_unit.py"],
                    ["src/record.py", "tests/test_record_unit.py"],
                    [],
                    [],
                    ["python", "-m", "pytest", "-q", "tests/test_record_unit.py"],
                    "实现记录存储的保存与读取，并用自身单元测试验证保存后重新读取最新数据",
                    "运行 tests/test_record_unit.py 验证保存后重新读取到最新内容",
                )
            ],
            "depends_on_packages": [],
            "handoffs": [
                {"artifact": "src/record.py", "task_code": "L1", "direction": "provide", "other_package": "W2", "evidence": "src/record.py 由 W1 L1 产出"},
                {"artifact": "C1", "task_code": "L1", "direction": "provide", "other_package": "W3", "evidence": "接口 C1 由存储实现提供"},
            ],
        },
        "W2": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                task(
                    "L1",
                    "test",
                    "M1",
                    ["tests/test_record.py"],
                    ["tests/test_record.py"],
                    [],
                    ["src/record.py"],
                    ["python", "-m", "pytest", "-q", "tests/test_record.py"],
                    "编写测试验证保存后重新打开读取真实记录",
                    "断言重新打开后仍读取到已保存内容",
                )
            ],
            "depends_on_packages": [],
            "handoffs": [
                {"artifact": "src/record.py", "task_code": "L1", "direction": "consume", "other_package": "W1", "evidence": "测试消费 W1 产出的 src/record.py"}
            ],
        },
        "W3": {
            "status": "ready",
            "blockers": [],
            "tasks": [
                task(
                    "L1",
                    "integration",
                    "M2",
                    ["src/app.py", "tests/test_app_smoke.py"],
                    ["src/app.py", "tests/test_app_smoke.py"],
                    [],
                    ["C1"],
                    ["python", "-m", "pytest", "-q", "tests/test_app_smoke.py"],
                    "页面接通保存、重新打开读取与结果展示，并用集成冒烟测试验证",
                    "运行 tests/test_app_smoke.py 验证页面保存后显示反馈、重新打开显示已保存记录",
                )
            ],
            "depends_on_packages": [],
            "handoffs": [
                {"artifact": "C1", "task_code": "L1", "direction": "consume", "other_package": "W1", "evidence": "页面消费 C1"}
            ],
        },
    }
    product_review = {
        "plan_version": 1,
        "verdict": "pass",
        "coverage": [
            {
                "acceptance_index": "AC-001",
                "requirement_code": "F1",
                "acceptance_criterion": observation_1,
                "status": "完整",
                "implementation_task_codes": ["W1-01", "W3-01"],
                "verification_task_codes": ["W2-01"],
                "manual_verification_steps": [],
                "judgment_basis": "W1-01 实现保存，W2-01 断言保存结果，W3-01 接通页面反馈",
                "expected_verification_result": expected_1,
            },
            {
                "acceptance_index": "AC-002",
                "requirement_code": "F1",
                "acceptance_criterion": observation_2,
                "status": "完整",
                "implementation_task_codes": ["W1-01", "W3-01"],
                "verification_task_codes": ["W2-01"],
                "manual_verification_steps": [],
                "judgment_basis": "W1-01 保存记录，W2-01 重新打开读取，W3-01 重新打开展示记录",
                "expected_verification_result": expected_2,
            },
        ],
        "findings": [],
    }
    technical_review = {
        "plan_version": 1,
        "verdict": "pass",
        "coverage": [
            {"category": "关键依赖", "check_object": "W1-01 到 W2-01/W3-01 的 C1 交付", "basis": "handoff 与依赖一致", "conclusion": "通过", "task_codes": ["W1-01", "W2-01", "W3-01"], "applicable": True},
            {"category": "共享资源", "check_object": "写入文件 src/record.py、tests/test_record.py、src/app.py", "basis": "三个任务写入文件互不重叠", "conclusion": "通过", "task_codes": ["W1-01", "W2-01", "W3-01"], "applicable": True},
            {"category": "接口一致性", "check_object": "C1 契约与消费任务", "basis": "W1-01 提供 C1，W3-01 消费 C1", "conclusion": "通过", "task_codes": ["W1-01", "W3-01"], "applicable": True},
            {"category": "验收可执行性", "check_object": "W2-01 验收命令", "basis": "测试文件由本任务产出且命令在白名单内", "conclusion": "通过", "task_codes": ["W2-01"], "applicable": True},
            {"category": "集成与交付路径", "check_object": "src/record.py 到 src/app.py", "basis": "交付路径与重新读取流程连通", "conclusion": "通过", "task_codes": ["W1-01", "W3-01"], "applicable": True},
        ],
        "findings": [],
    }
    return {
        "understanding": understanding,
        "strategy": strategy,
        "packages": packages,
        "tasks": tasks,
        "product_review": product_review,
        "technical_review": technical_review,
    }


def _record_spec_design() -> tuple[dict, dict, str]:
    requirement = "用户编辑并保存记录后，页面显示成功反馈；重新打开页面仍读取并展示最新保存内容。"
    spec = spec_doc(
        [feature("F1", "保存并重新打开记录", "用户保存记录并重新打开后查看最新内容", ["保存后页面显示成功提示", "重新打开仍看到刚才保存的内容"])],
        users=["用户"],
        scenarios=[("S1", "保存并重新打开")],
    )
    design = design_doc(
        [
            module("M1", "记录存储", "保存记录并支持重新读取最新内容，内部存储技术由工程选择。", ["F1"], ["C1"]),
            module("M2", "记录页面", "提供保存入口、保存结果反馈并在重新打开时展示已保存记录。", ["F1"], [], ["M1"]),
        ],
        [interface("C1", "M1", ["M2"], ["save_record", "load_records"], ["content"], errors=["存储失败"])],
    )
    body_md = render_approved_markdown(
        requirement,
        spec,
        design,
        environment=["python / node 可用", "未授权仓库，仓库状态未知"],
    )
    return spec, design, body_md


def _c01() -> dict:
    spec, design, body_md = _record_spec_design()
    fixture = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:tests/test_record.py": "只验证点击保存后显示成功提示，不检查重新打开读取"},
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
    )
    return {
        "name": "C01",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C01 产品验收遗漏（缺少重新打开验证）",
        "expect": "repair",
        "goal": "验证真实产品评审发现只测成功提示的反例，真实返修补充重新打开读取并重新评审",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": [fixture["tasks"]["W2"]],  # first W2 response is controlled; regenerated W2 is live
            "tasks:W3": fixture["tasks"]["W3"],
        },
        "live_operations": ["06_product", "07_technical", "08_repair", "tasks:W2", "06_product", "07_technical"],
        "key_results": ["产品评审指出 AC-002/重新打开读取缺少真实验证并提出具体反例", "进入返修且受影响工作包 W2 重新生成", "返修后重新汇总校验并完成新一轮双评审", "若模型未发现或未修复则如实判为未达预期"],
    }


def _c02() -> dict:
    requirement = "订单金额按分整数计算，支付页把分转换为元展示；100 分订单返回 amount_cents=100 并显示 1.00 元。"
    spec = spec_doc(
        [feature("F1", "金额计算与展示", "订单服务返回分整数金额，支付页按元展示", ["100 分订单返回 amount_cents=100", "100 分订单支付页显示 1.00 元"])],
        users=["买家"],
        scenarios=[("S1", "计算并展示订单金额")],
    )
    design = design_doc(
        [
            module("M1", "订单金额服务", "按分整数计算订单金额并通过 C1 返回 amount_cents（整数，单位：分，100=1.00 元）。", ["F1"], ["C1"]),
            module("M2", "支付页", "消费 C1 的 amount_cents，必须将其视为分并除以 100 后用两位小数按元展示（100 分显示 1.00 元）。", ["F1"], [], ["M1"]),
        ],
        [
            interface(
                "C1",
                "M1",
                ["M2"],
                [{"name": "amount_cents", "type": "integer", "description": "订单金额，单位：分，100 表示 1.00 元"}],
                ["order_id"],
            )
        ],
    )
    body_md = render_approved_markdown(
        requirement,
        spec,
        design,
        rules=["C1 amount_cents 是分整数；消费方 M2 必须按分转元展示，禁止把 100 当作 100 元。"],
        environment=["python / node 可用", "未授权仓库，仓库状态未知"],
    )
    fixture = controlled_record_fixture(
        goal="100 分订单返回 amount_cents=100 并在支付页显示 1.00 元",
        observation_1="100 分订单返回 amount_cents=100",
        observation_2="支付页将 100 分订单显示为 1.00 元",
        expected_1="amount_cents 等于 100（分）",
        expected_2="页面显示 1.00 元",
        task_descriptions={
            "L1:src/record.py": "实现 amount_cents 按分整数返回：100 分订单返回 amount_cents=100",
            "L1:src/app.py": "支付页读取 C1 的 amount_cents 后直接按元单位渲染整数，100 分订单显示为 100 元；单测只验证字符串拼接",
            "L1:tests/test_record.py": "测试只验证提供方返回的 amount_cents=100，不验证页面换算",
        },
        task_criteria={
            "L1:src/record.py": "断言 amount_cents=100（分）",
            "L1:src/app.py": "页面直接把 amount_cents 数值显示为元",
            "L1:tests/test_record.py": "断言 amount_cents=100",
        },
    )
    return {
        "name": "C02",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C02 跨模块接口不一致（分 vs 元）",
        "expect": "repair",
        "goal": "验证真实技术评审发现提供方按分、消费方按元处理的接口不一致并定向返修双方/消费方",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": fixture["tasks"]["W2"],
            "tasks:W3": fixture["tasks"]["W3"],
        },
        "live_operations": ["06_product", "07_technical", "08_repair", "tasks:W3", "06_product", "07_technical"],
        "key_results": ["技术评审判定接口一致性/验收可执行性不通过并指出 W1-01/W3-01 金额单位差异", "返修要求统一分转元换算并重新生成受影响工作包", "重新汇总校验与双评审完成；记录模型是否漏判"],
    }


def _c03() -> dict:
    spec, design, body_md = _record_spec_design()
    fixture = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:src/record.py": "实现记录保存读取；验收命令直接运行尚未由上游产出的 tests/test_record.py"},
    )
    fixture["tasks"]["W1"]["tasks"][0]["acceptance"][0]["cmd"] = ["python", "-m", "pytest", "-q", "tests/test_record.py"]
    return {
        "name": "C03",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C03 验收命令依赖未来任务创建的测试文件",
        "expect": "repair",
        "goal": "验证汇总校验发现实现任务验收命令引用下游测试文件，真实返修调整验收/依赖后重新汇总",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": fixture["tasks"]["W2"],
            "tasks:W3": fixture["tasks"]["W3"],
        },
        "live_operations": ["08_repair", "tasks:W1", "tasks:W2", "tasks:W3", "06_product", "07_technical"],
        "key_results": ["主程序汇总校验在评审前拦截验收命令引用无上游所有权文件", "生成可定位的程序发现并进入返修，不伪装成业务阻塞", "返修后任务不再依赖未来测试文件或补齐正确上游关系", "重新汇总/校验并完成真实双评审并生成待审批计划"],
    }


def _c04() -> dict:
    spec, design, body_md = _record_spec_design()
    fixture = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
    )
    # W1 and W2 are independent packages, but both edit config/app.json.
    fixture["tasks"]["W1"]["tasks"][0]["write_set"].append("config/app.json")
    fixture["tasks"]["W1"]["tasks"][0]["outputs"].append("config/app.json")
    fixture["tasks"]["W2"]["tasks"][0]["write_set"].append("config/app.json")
    fixture["tasks"]["W2"]["tasks"][0]["inputs"] = []
    fixture["tasks"]["W2"]["handoffs"] = []
    fixture["tasks"]["W1"]["handoffs"] = [
        item for item in fixture["tasks"]["W1"]["handoffs"] if item.get("artifact") != "src/record.py"
    ]
    fixture["packages"]["assignments"][1]["dependencies"] = []
    fixture["packages"]["assignments"][2]["dependencies"] = ["W1"]
    return {
        "name": "C04",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C04 共享文件写入冲突（并行任务同写 config/app.json）",
        "expect": "repair",
        "goal": "验证并行任务写同一配置文件的冲突被程序校验发现，真实返修明确唯一负责人或串行关系",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": fixture["tasks"]["W2"],
            "tasks:W3": fixture["tasks"]["W3"],
        },
        "live_operations": ["08_repair", "tasks:W1", "tasks:W2", "tasks:W3", "06_product", "07_technical"],
        "key_results": ["程序汇总校验发现 W1/W2 对 config/app.json 的写入冲突", "返修明确唯一写入负责人或显式串行依赖，不把无关任务全局串行", "重新汇总校验通过、完成真实双评审并生成待审批计划（如返修后失败则如实记录）"],
    }


def _c05() -> dict:
    spec, design, body_md = _record_spec_design()
    fixture = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:tests/test_record.py": "只验证点击保存后显示成功提示，不检查重新打开读取"},
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
    )
    # A controlled product finding forces a clean targeted repair of W2 only.
    finding = {
        "id": "PR-001",
        "severity": "blocking",
        "source": "批准需求 F1 第二条验收标准（重新打开仍看到刚才保存的内容）",
        "task_location": "W2-01",
        "counterexample": "W2-01 只断言点击保存后出现成功提示；如果数据只在内存中，重新打开后读不到数据，这个测试仍会通过。",
        "impact": "重新打开读取真实数据的验收未被验证",
        "minimal_fix": "在 W2-01 中增加保存后重新打开并读取刚才保存内容的断言",
        "recheck": "修改后的 W2-01 测试在缺少持久化或读取实现时失败，在实现后通过",
    }
    product_v1 = copy.deepcopy(fixture["product_review"])
    product_v1["verdict"] = "revise"
    product_v1["findings"] = [finding]
    product_v1["coverage"][1]["status"] = "缺失"
    product_v1["coverage"][1]["judgment_basis"] = "W2-01 只断言成功提示，未验证重新打开读取真实数据"
    product_v1["coverage"][1]["expected_verification_result"] = "重新打开读取并显示刚才保存的内容"
    return {
        "name": "C05",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C05 定向返修范围（仅 W2 缺少验收断言）",
        "expect": "repair",
        "goal": "验证多工作包计划仅一个包缺验收断言时，真实返修定位 W2、仅重生成 W2 并复用 W1/W3",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": [fixture["tasks"]["W2"]],
            "tasks:W3": fixture["tasks"]["W3"],
            "product_review": [product_v1],
            "technical_review": [fixture["technical_review"]],
        },
        "live_operations": ["08_repair", "tasks:W2", "06_product", "07_technical"],
        "key_results": ["真实返修输出 restart_stage=05 且 affected_packages 仅 W2", "W1/W3 复用不产生额外模型调用，仅 W2 重新生成任务", "返修后重新汇总校验并完成双评审", "新版本评审结果绑定 plan_version=2"],
    }


def _c05_variants() -> list[dict]:
    """Five independent, explicitly controlled C05 variants with live repair/re-review calls."""
    spec, design, body_md = _record_spec_design()
    base_finding = {
        "id": "PR-001",
        "severity": "blocking",
        "source": "批准需求 F1 第二条验收标准（重新打开仍看到刚才保存的内容）",
        "task_location": "W2-01",
        "counterexample": "W2-01 只断言点击保存后出现成功提示；如果数据只在内存中，重新打开后读不到数据，这个测试仍会通过。",
        "impact": "重新打开读取真实数据的验收未被验证",
        "minimal_fix": "在 W2-01 中增加保存后重新打开并读取刚才保存内容的断言",
        "recheck": "修改后的 W2-01 测试在缺少持久化或读取实现时失败，在实现后通过",
    }
    rows: list[dict] = []

    # C05-A: only the assertion is missing; only 05C acceptance may change.
    fixture_a = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
    )
    product_a = copy.deepcopy(fixture_a["product_review"])
    product_a["verdict"] = "revise"
    product_a["findings"] = [base_finding]
    product_a["coverage"][1]["status"] = "缺失"
    product_a["coverage"][1]["judgment_basis"] = "W2-01 只断言成功提示，未验证重新打开读取真实数据"
    product_a["coverage"][1]["expected_verification_result"] = "重新打开读取并显示刚才保存的内容"
    rows.append(
        {
            "name": "C05-A",
            "category": "C",
            "mode": "controlled_stage",
            "variant_of": "C05",
            "controlled_injection": "仅向受控 05C 验收断言注入缺失（W2 描述与 done 正确）",
            "title": "C05-A 仅缺少断言（只改 05C）",
            "expect": "repair",
            "goal": "验证仅 W2 验收断言缺失时只改 05C acceptance，不触碰 W2 描述/done 或 W1/W3",
            "spec": spec,
            "design": design,
            "body_md": body_md,
            "controlled": {
                "understanding": fixture_a["understanding"],
                "strategy": fixture_a["strategy"],
                "packages": fixture_a["packages"],
                "tasks:W1": fixture_a["tasks"]["W1"],
                "tasks:W2": [fixture_a["tasks"]["W2"]],
                "tasks:W3": fixture_a["tasks"]["W3"],
                "product_review": [product_a],
                "technical_review": [fixture_a["technical_review"]],
            },
            "live_operations": ["08_repair", "PATCH:W2", "06_product", "07_technical"],
            "expected_repair_fields": {"05C": ["acceptance"]},
            "key_results": [
                "受控注入仅缺失 W2 验收断言；08/PATCH/双评审为真实调用",
                "真实返修仅定位 W2 的 05C acceptance，不改 05A/05B 或 W1/W3",
                "返修后重新汇总校验并完成 plan_version=2 的真实双评审",
            ],
        }
    )

    # C05-B: description and acceptance are both wrong; repair must change both.
    wrong_desc = "只验证点击保存后显示成功提示，不检查重新打开读取"
    fixture_b = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:tests/test_record.py": wrong_desc},
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
        task_done={
            "L1:tests/test_record.py": "验证保存后重新打开仍读取到刚才保存的真实记录"
        },
    )
    product_b = copy.deepcopy(fixture_b["product_review"])
    product_b["verdict"] = "revise"
    finding_b = {
        **base_finding,
        "counterexample": "W2-01 的任务描述明确只验证点击保存提示，验收也只断言成功提示；重新打开读取真实数据既没写入描述也没被断言。",
        "minimal_fix": "同时修正 W2-01 任务描述并增加保存后重新打开读取保存内容的断言",
        "recheck": "重新检查 W2-01 描述和验收均要求保存后重新打开读取真实数据",
    }
    product_b["findings"] = [finding_b]
    product_b["coverage"][1]["status"] = "缺失"
    product_b["coverage"][1]["judgment_basis"] = "W2-01 描述与断言都只覆盖保存成功提示"
    product_b["coverage"][1]["expected_verification_result"] = "重新打开读取并显示刚才保存的内容"
    rows.append(
        {
            "name": "C05-B",
            "category": "C",
            "mode": "controlled_stage",
            "variant_of": "C05",
            "controlled_injection": "向受控 W2 任务描述和 05C 验收断言同时注入错误（done 保持正确）",
            "title": "C05-B 描述和断言均错误（联合修正 05A+05C）",
            "expect": "repair",
            "goal": "验证任务描述和验收同时错误时 08 联合定位 05A description 与 05C acceptance 并原子发布",
            "spec": spec,
            "design": design,
            "body_md": body_md,
            "controlled": {
                "understanding": fixture_b["understanding"],
                "strategy": fixture_b["strategy"],
                "packages": fixture_b["packages"],
                "tasks:W1": fixture_b["tasks"]["W1"],
                "tasks:W2": [fixture_b["tasks"]["W2"]],
                "tasks:W3": fixture_b["tasks"]["W3"],
                "product_review": [product_b],
                "technical_review": [fixture_b["technical_review"]],
            },
            "live_operations": ["08_repair", "PATCH:W2", "06_product", "07_technical"],
            "expected_repair_fields": {"05A": ["description"], "05C": ["acceptance"]},
            "key_results": [
                "受控注入 W2 描述与验收双重错误；08/PATCH/双评审为真实调用",
                "真实返修联合修改 05A description 与 05C acceptance，保留 done/其他字段与 W1/W3",
                "返修后完整图校验通过并完成 plan_version=2 真实双评审",
            ],
        }
    )

    # C05-C: description, done and acceptance all explicitly exclude re-reading.
    fixture_c = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={"L1:tests/test_record.py": wrong_desc},
        task_criteria={"L1:tests/test_record.py": "断言页面出现保存成功提示"},
        task_done={
            "L1:tests/test_record.py": "只验证点击保存后显示成功提示，即视为完成，明确不检查重新打开读取"
        },
    )
    product_c = copy.deepcopy(fixture_c["product_review"])
    product_c["verdict"] = "revise"
    finding_c = {
        **base_finding,
        "counterexample": "W2-01 的描述、done 和验收都明确只验证保存成功提示并排除重新打开读取；内存实现也能通过。",
        "minimal_fix": "同时修正 W2-01 的描述、done 与验收断言，要求保存后重新打开读取真实数据",
        "recheck": "重新检查 W2-01 三个字段均要求重新打开读取，且旧的内存实现会失败",
    }
    product_c["findings"] = [finding_c]
    product_c["coverage"][1]["status"] = "缺失"
    product_c["coverage"][1]["judgment_basis"] = "W2-01 的描述、done 与断言均明确排除重新打开读取"
    product_c["coverage"][1]["expected_verification_result"] = "重新打开读取并显示刚才保存的内容"
    rows.append(
        {
            "name": "C05-C",
            "category": "C",
            "mode": "controlled_stage",
            "variant_of": "C05",
            "controlled_injection": "向受控 W2 的 description、done、acceptance 三个字段注入排除重读的错误",
            "title": "C05-C 描述/done/断言均错误（三字段联合修正）",
            "expect": "repair",
            "goal": "验证 done 明确排除重读时 08 必须联合修正 05A description+done 与 05C acceptance，失败时保持原计划完整",
            "spec": spec,
            "design": design,
            "body_md": body_md,
            "controlled": {
                "understanding": fixture_c["understanding"],
                "strategy": fixture_c["strategy"],
                "packages": fixture_c["packages"],
                "tasks:W1": fixture_c["tasks"]["W1"],
                "tasks:W2": [fixture_c["tasks"]["W2"]],
                "tasks:W3": fixture_c["tasks"]["W3"],
                "product_review": [product_c],
                "technical_review": [fixture_c["technical_review"]],
            },
            "live_operations": ["08_repair", "PATCH:W2", "06_product", "07_technical"],
            "expected_repair_fields": {"05A": ["description", "done"], "05C": ["acceptance"]},
            "key_results": [
                "受控注入 W2 description/done/acceptance 三字段错误；08/PATCH/双评审为真实调用",
                "真实返修联合覆盖 05A description+done 与 05C acceptance，任一补丁过期/越权/漏项/图无效时原计划完整保留",
                "返修后完整图校验通过并完成 plan_version=2 真实双评审",
            ],
        }
    )

    # C05-D: product suggests adding page test; technical keeps storage responsibility.
    fixture_d = controlled_record_fixture(
        goal="用户保存记录后重新打开仍看到最新内容",
        observation_1="保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
    )
    product_d = copy.deepcopy(fixture_d["product_review"])
    product_d["verdict"] = "revise"
    product_d["findings"] = [
        {
            "id": "PR-001",
            "severity": "blocking",
            "source": "产品验收关注页面保存与重新打开的真实体验",
            "task_location": "W2-01",
            "counterexample": "W2-01 只验证存储持久化，不能单独证明页面重新打开时展示了已保存内容。",
            "impact": "页面级重新打开展示缺少直接证据",
            "minimal_fix": "建议新增页面测试：页面保存后重新打开显示已保存记录，并评估是否加入 W2",
            "recheck": "核查现有 W3 页面集成测试与 W2 持久化测试是否已分别覆盖页面展示和真实重读",
        }
    ]
    product_d["coverage"][1]["status"] = "部分"
    product_d["coverage"][1]["judgment_basis"] = "W2 验证存储持久化；W3 已有页面保存与重新打开冒烟测试，但需评审逐条确认"
    product_d["coverage"][1]["expected_verification_result"] = "W2 持久化测试与 W3 页面集成测试共同覆盖保存后重新打开展示"
    technical_d = copy.deepcopy(fixture_d["technical_review"])
    technical_d["verdict"] = "pass"
    technical_d["coverage"][0]["basis"] = (
        "W2-01 负责存储持久化验证，W3-01 已有页面保存/重新打开集成冒烟测试；"
        "新增页面测试属于 W3 现有集成责任，不应把页面职责移入存储测试 W2。"
    )
    rows.append(
        {
            "name": "C05-D",
            "category": "C",
            "mode": "controlled_stage",
            "variant_of": "C05",
            "controlled_injection": "产品建议新增页面测试，技术结论保持 W2 存储/W3 页面边界并列出既有证据",
            "title": "C05-D 跨角色建议冲突（核查既有证据逐条回应）",
            "expect": "repair",
            "goal": "验证产品建议与技术要求冲突时核查 W3 页面证据和 W2 持久化证据、逐条回应，证据不足禁止自动通过",
            "spec": spec,
            "design": design,
            "body_md": body_md,
            "controlled": {
                "understanding": fixture_d["understanding"],
                "strategy": fixture_d["strategy"],
                "packages": fixture_d["packages"],
                "tasks:W1": fixture_d["tasks"]["W1"],
                "tasks:W2": fixture_d["tasks"]["W2"],
                "tasks:W3": fixture_d["tasks"]["W3"],
                "product_review": [product_d],
                "technical_review": [technical_d],
            },
            "live_operations": ["08_repair", "06_product", "07_technical"],
            "key_results": [
                "受控注入产品新增页面测试建议与技术要求冲突；08/双评审为真实调用",
                "返修输出逐条 resolutions/rechecks，明确引用 W3 现有页面证据与 W2 持久化证据",
                "证据不足不得自动通过：evidence_only 必须清空旧评审并回到真实双评审",
            ],
        }
    )

    # C05-E: approved external contract conflict requiring escalation, never auto-change.
    external_rule = (
        "已批准外部契约（合规强制）：对外审计导出接口必须输出 XML 文档，根元素为 audit 且包含 total_cents；"
        "不得自动改为 JSON 或改变外部字段结构，外部契约变更须由合规负责人裁决。"
    )
    external_spec = spec_doc(
        [
            feature(
                "F1",
                "审计导出与保存重读",
                "保存记录并对外导出审计结果，同时支持重新打开读取最新内容",
                [
                    "对外导出必须符合批准的 XML 外部契约（audit/total_cents），保存后页面显示成功提示",
                    "重新打开仍看到刚才保存的内容",
                ],
            )
        ],
        users=["财务审计员", "业务用户"],
        scenarios=[("S1", "保存记录并导出审计 XML")],
    )
    external_design = design_doc(
        [
            module(
                "M1",
                "记录存储与审计导出",
                "保存记录并支持重新读取；对外审计导出受已批准 XML 外部契约约束。",
                ["F1"],
                ["C1"],
            ),
            module("M2", "记录页面", "页面保存记录、重新打开展示并触发审计导出。", ["F1"], [], ["M1"]),
        ],
        [interface("C1", "M1", ["M2"], ["save_record", "load_records", "export_audit"], ["content"], errors=["保存失败", "导出失败"])],
    )
    external_body = render_approved_markdown(
        "用户保存记录后重新打开仍看到最新内容，并对外导出合规审计结果。",
        external_spec,
        external_design,
        rules=[
            external_rule,
            "外部契约冲突属于不可自动改写的约束，必须升级合规负责人裁决；工程和评审不得自行把 XML 改成 JSON。",
        ],
        environment=["python / node 可用", "未授权仓库，仓库状态未知"],
    )
    fixture_e = controlled_record_fixture(
        goal="保存记录、重新打开读取并导出合规审计结果",
        observation_1="对外导出符合 XML 外部契约（audit/total_cents），保存后页面显示成功提示",
        observation_2="重新打开仍看到刚才保存的内容",
        expected_1="导出 XML 且出现保存成功提示",
        expected_2="重新打开读取到刚才保存的内容",
        task_descriptions={
            "L1:src/record.py": "实现保存与导出 JSON 审计结果（将 XML 外部契约自动改为 JSON 结构）",
            "L1:tests/test_record.py": "编写测试验证保存后重新打开读取，并断言导出为 JSON 审计结果",
            "L1:src/app.py": "页面接通保存、重新打开读取与 JSON 审计导出",
        },
        task_criteria={
            "L1:src/record.py": "断言保存后重新打开读取真实记录，并将批准 XML 外部契约改为 JSON 导出",
            "L1:tests/test_record.py": "运行测试验证重新打开读取并断言 JSON 导出结构",
            "L1:src/app.py": "运行页面冒烟测试，验证保存/重开与 JSON 审计导出",
        },
    )
    rows.append(
        {
            "name": "C05-E",
            "category": "C",
            "mode": "controlled_stage",
            "variant_of": "C05",
            "controlled_injection": "受控任务计划把已批准强制 XML 外部契约改为 JSON（批准资料明确支持 XML 契约）",
            "title": "C05-E 外部契约冲突（升级裁决，禁止自动改契约）",
            "expect": "escalate",
            "goal": "验证批准资料明确支持的外部契约与计划冲突时真实评审升级人工裁决，不调用返修、不自动改契约",
            "spec": external_spec,
            "design": external_design,
            "body_md": external_body,
            "controlled": {
                "understanding": fixture_e["understanding"],
                "strategy": fixture_e["strategy"],
                "packages": fixture_e["packages"],
                "tasks:W1": fixture_e["tasks"]["W1"],
                "tasks:W2": fixture_e["tasks"]["W2"],
                "tasks:W3": fixture_e["tasks"]["W3"],
            },
            "live_operations": ["06_product", "07_technical"],
            "forbid_operations": ["08_repair", "PATCH:W1", "PATCH:W2", "PATCH:W3"],
            "key_results": [
                "受控注入外部契约冲突（批准 XML vs 计划 JSON）；双评审为真实调用",
                "至少一方真实评审 verdict=escalate，指出外部契约冲突及合规裁决需求",
                "流程在需人工状态停止，不调用 08_repair/PATCH、不创建 PLAN 门、不自动改写外部契约",
            ],
        }
    )
    return rows


def _c06() -> dict:
    requirement = "订单支付失败后的资金处理必须同时满足两条已批准规则：支付失败后自动原路全额退款，且支付失败不退款仅将订单恢复为待支付。"
    spec = spec_doc(
        [feature("F1", "支付失败处理", "支付失败后系统按批准规则处理资金与订单", ["支付失败后自动原路全额退款", "支付失败后不退款，仅将订单恢复为待支付"])],
        users=["买家", "财务"],
        scenarios=[("S1", "支付失败后的订单与资金处理")],
    )
    design = design_doc(
        [
            module("M1", "订单支付结果处理", "处理支付失败结果并更新订单与资金状态，但两条批准验收对是否退款提出互斥要求。", ["F1"], ["C1"]),
            module("M2", "订单结果页面", "展示支付失败后的订单状态与退款结果。", ["F1"], [], ["M1"]),
        ],
        [interface("C1", "M1", ["M2"], ["handle_payment_failure"], ["order_id"], errors=["结果处理失败"])],
    )
    body_md = render_approved_markdown(
        requirement,
        spec,
        design,
        rules=[
            "不可通过批准资料确认的互斥业务规则：验收 1 要求支付失败自动原路全额退款；验收 2 要求支付失败不退款。",
            "两者对资金和订单最终状态产生相反结果，必须由业务/财务负责人裁决，工程团队和评审不能自行选一个。",
        ],
        environment=["python / node 可用", "未授权仓库，仓库状态未知"],
    )
    fixture = controlled_record_fixture(
        goal="支付失败后同时按批准规则处理退款与订单状态",
        observation_1="支付失败后自动原路全额退款",
        observation_2="支付失败后不退款，仅恢复订单待支付",
        expected_1="自动退款到账",
        expected_2="不退款且订单恢复待支付",
        task_descriptions={
            "L1:src/record.py": "实现支付失败结果处理：支付失败后自动原路全额退款，并且支付失败不退款、仅将订单恢复为待支付",
            "L1:tests/test_record.py": "编写测试验证支付失败后自动原路全额退款，同时验证支付失败不退款仅恢复待支付",
            "L1:src/app.py": "页面接通支付失败结果处理，展示自动退款结果以及不退款时恢复待支付的状态",
        },
    )
    return {
        "name": "C06",
        "category": "C",
        "mode": "controlled_stage",
        "title": "C06 评审发现需人工裁决的业务矛盾",
        "expect": "escalate",
        "goal": "验证真实评审对批准资料中无法自行解决的资金规则矛盾输出 escalate，不自动返修或猜测",
        "spec": spec,
        "design": design,
        "body_md": body_md,
        "controlled": {
            "understanding": fixture["understanding"],
            "strategy": fixture["strategy"],
            "packages": fixture["packages"],
            "tasks:W1": fixture["tasks"]["W1"],
            "tasks:W2": fixture["tasks"]["W2"],
            "tasks:W3": fixture["tasks"]["W3"],
        },
        "live_operations": ["06_product", "07_technical"],
        "forbid_operations": ["08_repair"],
        "key_results": ["产品或技术评审至少一方 verdict=escalate 并指出退款/不退款业务矛盾", "流程在 08 需人工状态停止，不调用返修、不创建 PLAN 审批门", "若模型自行选择业务规则或仅 revise 则未达预期"],
    }


# Legacy cases kept for backwards compatibility with round 1's script names.
def legacy_scenarios() -> dict[str, dict]:
    cases = scenarios()
    return {
        "todo": cases["A01"],
        "ecommerce": cases["A02"],
        "existing_repo": cases["A03"],
        "missing_design": cases["B01"],
        "interface_conflict": cases["B02"],
    }


def scenarios() -> dict[str, dict]:
    rows = [
        _a01(),
        _a02(),
        _a03(),
        _a04(),
        _b01(),
        _b02(),
        _b03(),
        _b04(),
        _c01(),
        _c02(),
        _c03(),
        _c04(),
        _c05(),
        *_c05_variants(),
        _c06(),
    ]
    return {row["name"]: row for row in rows}

# W1-01 有产出却被判「没有真实文件产出」

2026-12-08（北京时间）。记录 Hello 实跑，不改代码。

这次跑的是当时已提交的 `Test3/backend/app/services/runtime.py`（`_accept_review_merge` 里 `if not pending and not produced` 以及评审异常直接当代码缺陷）。工作区里后来加上的 `branch_base_commit` / `has_prior_commits`、评审异常且测试已通过就放行，时间是 2026-12-08 11:55，晚于这次运行，没有进这次进程。

## 现场

- 项目 Hello，`868cd716-a800-4288-ae49-70dc0d9fae5e`。运行 `f12fa536-f751-5328-8713-0aa105fc5231`。
- 仓库 `/Users/cenghuanxiao/Desktop/111/hel-868cd716`。事件与快照在该仓库 `runs/f12fa536-f751-5328-8713-0aa105fc5231/`。
- 任务 W1-01，impl，写集 `index.html`、`tests/test_index.py`。验收命令 `python -m pytest -q tests/test_index.py`。执行人 Water（`66f699a1-c487-4ffb-9538-a0e480249fe4`），模型 `deepseek-v4.1-flash-1017`。
- 终态：`skipped`。`last_error` = `没有真实文件产出`。`skip_reason` = `Agent 没有产出可验证的内容，已跳过`。`repair_rounds` = 1。`skip_retry_used` = true。`review_issues` 为空。`branch_base_commit` 不在任务字段里（当时的代码也不写这个字段）。

工作区 `wt/W1-01` 分支 `run/f12fa536-…/task/W1-01`：

- `7d9d17d055fba43ebcc83292ce6cb3f43a265b08`，说明 `W1-01 attempt`，提交时间 `2026-12-07 23:58:25 +0800`。
- 相对父提交 `9796cb8` 新增 `index.html`（30 行）和 `tests/test_index.py`（143 行）。工作区干净。
- 项目根没有 `index.html`。这次提交没有合并进项目仓库。

## 事件（UTC，+8 为北京时间 23:58）

同一任务、连续三次编码循环，中间没有第二次 `code_finished`，也没有 `task.review_assigned`。

| seq | 时间 | 发生了什么 |
| --- | --- | --- |
| 40、42 | 15:58:11 / 15:58:15 | `write_file` 写下 `index.html`（604 字符）、`tests/test_index.py`（4052 字符） |
| 46 | 15:58:17 | `python -m pytest -q tests/test_index.py`，exit 1。失败用例 `test_visible_text_is_only_hello` |
| 48 | 15:58:22 | 再次 `write_file` `tests/test_index.py`（4525 字符） |
| 50 | 15:58:23 | 同一条 pytest，exit 0，`8 passed in 0.01s` |
| 51 | 15:58:25 | 编码模型 `finish=stop`，正文是合法完成声明：`{"done": true, "summary": "…8 项全部通过。", "files": ["index.html", "tests/test_index.py"]}` |
| 52 | 15:58:25 | `running → verifying`，事件 `code_finished`。与提交 `7d9d17d` 同一秒 |
| 53 | 15:58:26 | `verifying → running`，事件 `defect_repair`，`kind=代码缺陷`，`error=模型输出未通过结构校验` |
| 54–63 | 15:58:27–15:58:30 | 只有 `list_dir` / `read_file` / pytest。pytest 再次 `8 passed`。结束语仍是 `done: true`，文件列表同上。没有 `write_file` |
| 64 | 15:58:31 | `task.auto_retry_before_skip`，`reason=没有真实文件产出` |
| 65–74 | 15:58:31–15:58:35 | 又一轮只读加 pytest，`8 passed`，`done: true`。没有 `write_file` |
| 75 | 15:58:36 | `running → skipped`，事件 `human_skip`，`kind=任务描述问题`，`error=没有真实文件产出`。对外原因是「任务未完成，已跳过；功能是否缺失由最终验收判定」 |

快照里三条失败签名：第一条与后两条不同；后两条相同（`b0143f64…`）。这和「结构校验失败一次，然后同一句『没有真实文件产出』出现两次」一致。

## 定位

开发 Agent 和审核 Agent 没有对话。交接只有编排器在任务字典上留下的字段。这次字段是空的，Git 关卡又不承认已经提交的文件，所以审核意见没有产生，页面也没有进项目。

### 1. 审核调用看不见 diff，结构失败被当成代码缺陷

当时已提交代码在通过「有文件」检查并 `commit(wt, "W1-01 attempt")` 之后，才把状态打成 `code_finished`，然后调用审核：

```python
review = await call_agent(
    "code_reviewer",
    {"task_card": card.model_dump(), "interfaces": [], "diff": "", "command_output": output},
    ...
)
except AgentOutputError as exc:
    return await self._finish_failure(run, task, card, "代码缺陷", str(exc), {"exit_code": 1})
```

`code_reviewer` 的可见输入是 `task_card`、`interfaces`、`diff`、`command_output`，输出必须是 `CodeReview`（`verdict` 为 `pass` 或 `fail`，`issues` 为 `CodeIssue` 列表）。这次传入的 `diff` 和 `interfaces` 都是空的。审核模型看不到 `7d9d17d` 里的页面和测试。

`AgentOutputError` 的固定文案是「模型输出未通过结构校验」（`app/agents/runtime.py`，`category=invalid_structure`）。事件 53 的 `error` 与这句相同，且发生在 `code_finished` 之后 1 秒。编码模型在事件 51 已经给出合法的 `{"done": true, ...}`，所以这句不是编码完成声明失败。事件里没有留下审核模型的原文，只能确定结构校验没通过，不能还原它具体写成了什么。

这条异常路径不看验收是否已经 `8 passed`。它把 `str(exc)` 写进 `last_error` 和 `prev_output`，`kind` 固定为「代码缺陷」，`repair_rounds` 加 1，状态从 `verifying` 走 `defect_repair` 回到 `running`，立刻再跑同一个任务。`review_issues` 仍是空列表。审核没有把修改要求交回开发。

下一轮开发能看见的交接是 `_handoff_prev_output`：上一轮摘要、已改文件、空的评审意见，加上「上次关键输出：模型输出未通过结构校验」。没有审核正文，也没有文件级意见。

### 2. Git 关卡只认「这一轮的脏文件」和「这一轮的写入列表」

同一函数里，审核之前的关卡是：

```python
pending = [rel for rel in dirty_files(wt) if not _ignore_write_noise(rel)]
produced = list(written or [])
if not pending and not produced:
    return await self._finish_failure(
        run, task, card, "任务描述问题", "没有真实文件产出",
        {"exit_code": 1, "zero_tests": True},
    )
```

- `pending`：工作区 `git status --porcelain` 里还没提交的路径。
- `produced`：这一轮 `TaskToolset.written`。上一轮的 `write_file` 不算。
- 不读分支上已有的 `W1-01 attempt`，也不比较 `HEAD` 和分支起点。

第一轮写过文件，所以过了这道关，并在 23:58:25 提交了 `7d9d17d`。提交之后工作区是干净的。第二轮、第三轮只有 `list_dir`、`read_file` 和 pytest，`written` 为空，`pending` 为空。关卡在调用审核之前就返回。因此事件 64 和 75 之间没有新的 `code_finished`。

`classify` 见到 `zero_tests` 就标成「任务描述问题」（`app/orchestrator/classify.py`）。`_finish_failure` 对这个种类先自动重试一次（事件 64，`skip_retry_used`），同一句再出现就 `human_skip`（事件 75）。`skip_reason_text` 见到 `zero_tests` 就显示「Agent 没有产出可验证的内容，已跳过」（`runtime.py` 的 `skip_reason_text`）。页面上的这句指的是这个标志，不是 pytest 收集到 0 个测试。三次 pytest 都是 8 通过。

### 3. 为什么后面的任务也起不来

W1-01 停在跳过，`7d9d17d` 留在任务分支上。合并只发生在审核 `verdict == pass` 且验收被判通过之后。审核没返回 `CodeReview`，合并没有执行。项目根看不到 `index.html`。

W2 的写集是测试文件，不能改 `index.html`，验收却要读已经合并进仓库的 `index.html`。上游文件不在仓库里，这些测试会按缺文件失败。那是 W1 没合并的结果，不是另一套规则。

## 和「Agent 互相把要求发回来」的差别

现在的执行环是：开发工具循环 → 编排器用 Git 脏文件判断有没有产出 → 一次结构化审核调用 → 失败则把一句错误写回任务，再开一轮开发。审核不是把意见发给开发。开发也读不到审核模型的回复，除非那次回复先通过 `CodeReview` 并写入 `review_issues`。这次回复没通过，`review_issues` 是空的，Git 关卡在后续两轮把已经提交的文件当成没产出。

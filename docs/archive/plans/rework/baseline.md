# RW-00 冻结基准与环境记录

- 记录日期：2026-12-10
- 功能基准仓库：<https://github.com/WaterProMax/HexaGraph>
- 功能基准分支：`codex/external-project-storage`
- 完整基准 SHA：`23bc9cf665609992594025b12576901ef5ce497c`
- 提交说明：`fix(test3): preserve change baselines and review cumulative task diffs`
- 实施分支：`codex/rework-closed-loop`
- 实施 worktree（macOS）：`/Users/cenghuanxiao/Desktop/HexaGraph-rework-closed-loop`
- 父任务：无（本报告是 RW-00）

## 环境

| 项目 | 实测值 |
| --- | --- |
| 平台 | macOS 26.3 (darwin) |
| Python | 3.13.12 |
| uv | 0.11.29 |
| Node | v24.9.0 |
| npm | 11.6.0 |
| Git | 2.51.1 |
| 后端锁文件 | `Test3/backend/uv.lock` sha1 `482d174784ceea1e599e9ac3cae00616a92bff5d` |
| 前端锁文件 | `Test3/frontend/package-lock.json` sha1 `43a44c81843ac6e03f92cc6c964a3cc44492e6e1` |

安装命令（实际执行）：

```bash
cd Test3/backend && uv sync --group dev --locked
cd Test3/frontend && npm ci
```

测试实例约束：scripted/replay provider；`project_auto_push=False`；临时 data/projects/Git 仓库；未使用真实用户项目目录。

## 工作树

```text
git worktree add -b codex/rework-closed-loop \
  /Users/cenghuanxiao/Desktop/HexaGraph-rework-closed-loop \
  23bc9cf665609992594025b12576901ef5ce497c
```

首次 `git rev-parse HEAD` 等于完整基准 SHA。主工作区
`/Users/cenghuanxiao/Desktop/HexaGraph-Test3-agent-v1` 带有用户未提交修改，
本实施没有改动该目录。

## 已知限制

- 基准计划的命令是 PowerShell（`D:\HexaGraph`）；本次环境为 macOS，使用等价的
  bash/uv/npm 命令，未改变语义。
- 未创建 PR、未推送、未合并、未部署。
- `RW-00` 只新增文档；之后再逐卡提交代码。

## 结论

基准可复现，依赖与锁文件可安装。回归的真实结果见 `baseline-tests.md`。
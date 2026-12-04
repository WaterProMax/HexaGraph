# 项目权限开关

日期：2026-12-04
状态：已实现（未 push）

## 两档

开关按项目保存，默认 `confirm`。读不到或值不是字符串 `full` 时，都按 `confirm`。

| 模式 | 含义 |
|---|---|
| `confirm`（重要步骤询问） | A 层命令直接执行。B 层命令先问用户。 |
| `full`（完全权限） | A、B 层都直接执行，并写下 `permission.decided`。开启时 HTTP 必须带 `confirm_full: true`，且只能从本机发起。 |

等待发生在工具调用中途，不走文档基线的 `_gate()`。超时默认 300 秒。超时、拒绝、运行被暂停或终止、进程退出，都视为拒绝，命令不会执行。

## A / B / C

`app/tools/command_policy.py` 在原有白名单之上再判一层。判定是纯函数，不执行命令。

| 层 | 例子 | confirm | full |
|---|---|---|---|
| A | `pytest`、`python -m pytest`、`npm test`、`npm run <已有脚本>`、`node --test`、工作区内的 `grep` / `test -f` | 直接执行 | 直接执行 |
| B | `npm install`、`npx <远程包>`、`node server.js` | 询问 | 自动执行并记审计 |
| C | `node -e`、`python -c`、`pip`、`bash`、`curl`、工作区外的 `grep` / `test`、shell 元字符 | 拒绝 | 拒绝 |

B 层只表示“需要同意或完全权限”，不表示这条命令安全。`full` 下 `npm install <任意包>` 和 `npx <远程包>` 也会执行。

## 红线

C 层两档都不能放开。没有设置、请求或环境变量可以关掉它。

验收命令里不允许 B 层（安装或联网）。计划阶段不读取真实 `package.json`，合法的 `npm run <脚本名>` 仍视为 A。

## 和执行授权的关系

这次只改命令审批，不改执行能力。`ExecutionPolicy`、`execution_safety_ready`、`ExecutionGrant` 都没动。`granted_v1` 那条路径（`_execute_granted_task`、`authorize_granted_command`）没有接这只开关。

## 已知限制

- 只覆盖 Agent 的 `run_command` 和任务验收命令。不询问合并、发布、回滚，也不询问写到工作区外的路径。
- 没有容器或 `sandbox-exec`。完全权限下的安装脚本以当前用户身份运行。
- 回归检查不传许可钩子，B 层在那里仍然默认拒绝。
- 项目子目录里的 `package.json` 不会被 `npm run` 认作脚本清单；命令要在工作区根目录直接运行。

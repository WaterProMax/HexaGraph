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
| A | `pytest`、`python -m pytest`、`ruff check`、`npm test`、`npm run <已有脚本>`、`node --test`、工作区内的 `grep` / `test -f`。`pytest` / `ruff check` / `node --test` 的路径参数必须落在工作区内 | 直接执行 | 直接执行 |
| B | `npm install`、`npx <远程包>`、`node server.js`（不带 `--test` 的直接运行） | 询问 | 自动执行并记审计 |
| C | `node -e`、`python -c`、`pip`、`bash`、`curl`、工作区外的 `grep` / `test` / `pytest` / `ruff check` / `node --test`、`ruff check --fix` 指向工作区外、shell 元字符 | 拒绝 | 拒绝 |

B 层只表示“需要同意或完全权限”，不表示这条命令安全。`full` 下 `npm install <任意包>` 和 `npx <远程包>` 也会执行。

## 红线

C 层两档都不能放开。没有设置、请求或环境变量可以关掉它。

验收命令里不允许 B 层（安装或联网）。计划阶段不读取真实 `package.json`，合法的 `npm run <脚本名>` 仍视为 A。

## 和执行授权的关系

命令审批与「这次运行能不能在本机真执行」分开。`ExecutionPolicy`、`execution_safety_ready`、`ExecutionGrant` 都没动。`granted_v1` 那条路径（`_execute_granted_task`、`authorize_granted_command`）没有接这只开关。

「批准计划」只过 PLAN 关卡，不调度、不装依赖。「批准并自动执行」另外开一份进程内、绑定当前 PLAN 的 lease；lease 只在自动执行后台上下文有效，HTTP 旁路借不到。

lease 存活期间，B 层按 `allow` 走（审计 `source=automation_lease`），**不改**项目 `confirm` / `full`。C 层仍然拒绝。停、超时、重启会撤 lease，项目开关回到原样。环境安装仍走固定适配器，不把 `pip` 放进 A/B。

## 已知限制

- 只覆盖 Agent 的 `run_command` 和任务验收命令。不询问合并、发布、回滚，也不询问写到工作区外的路径。
- 测试命令（`pytest`、`npm test`、`node --test`）和 `package.json` 里已有的脚本判为 A，开关不会在运行前询问。这些命令会执行脚本里的代码；脚本内部的删文件、联网不受这只开关约束。开关只检查命令行本身。
- `node file.js` 会询问，`node --test file.js` 在文件位于工作区内时不会。后者是验收命令和执行提示允许的测试入口，不能改成 B，否则计划阶段会把这条验收命令拒掉。工作区外的文件两种都会拒绝。
- `ruff check --fix` 不带路径、或路径在工作区内时仍是 A，它会改写工作区内的文件。路径在工作区外时拒绝。`-c`、`--rootdir`、`--basetemp`、`--junitxml`、`--log-file`、`--config`、`--cache-dir` 的值必须在工作区内，包括 `-c/path` 这种粘在旗标上的写法。`-p no:cacheprovider`、`--cov-report=term:skip-covered`、`-W error::DeprecationWarning` 这类值不是路径，不会因为冒号被拒绝。
- 没有容器或 `sandbox-exec`。完全权限下的安装脚本以当前用户身份运行。
- 回归检查不传许可钩子，B 层在那里仍然默认拒绝。
- 项目子目录里的 `package.json` 不会被 `npm run` 认作脚本清单；命令要在工作区根目录直接运行。
- 「本次运行允许此命令」只放行参数完全相同的命令。暂停、终止、运行结束或进程退出会清掉这条缓存，并拒绝还在等的请求。
- 批准卡片同时出现在项目页和运行工作台 `/workstation/:id`。执行期用户在工作台就能处理，不必回到项目页。

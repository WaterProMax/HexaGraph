# 前后端融合记录（2026-12-23）

## 合入范围

分支 `feat/design-to-delivery-1221` 从 `b18ecf6` 快进到 `d719667`，合入远端 4 个提交并保留本地前端优化。融合及验证完成后，按用户明确要求在功能分支提交，再将 `main` 快进到完整融合版本，保留已有历史。

合并前备份位于 `tmp/integration-backups/20261223-205008/`，包含 55 个前端与设计文件、二进制补丁和 SQLite 在线备份 `test3-before-d719667.db`。另保留 Git stash `preserve local UI polish before delivery integration 20261223-205008`。

备份比对确认 51 个无上游重叠的文件保留原内容，另 4 个重叠文件分别融合：

- `ProductVerificationPanel.tsx`：保留新的版本匹配、过期结果、请求顺序、历史、套件绑定、预览和独立签收规则，补回原有玻璃样式与按需展开的七项明细。错误继续直接显示。
- `ProductVerificationPanel.test.tsx`：保留组员新增的 28 项测试；原本地用例移到 `ProductVerificationPanel.polish.test.tsx`，按新的两步确认协议适配并增加未运行阶段不显示通过的检查。
- `ProjectAutomationPanel.tsx`：保留新预览状态与后端字段，同时保留本地额度排版。
- `Workstation.tsx`：保留单任务授权、独立复验、任务卡修订入口，以及本地任务操作分组、中文状态和详情排版。

新版本中尚未运行的产品验收阶段改为“产品验收”，避免将未完成的阶段标题误读成已通过。签收仍以服务端当前版本的独立决定为准。

## Windows 适配

- 使用标准库 `msvcrt` 实现 Windows 文件锁，POSIX 继续使用 `fcntl.flock`；保留原有进程内重入语义与其他运行、账本锁。
- 重入计数的互斥量只保护计数，不跨 `yield/await` 持有，允许嵌套执行等待线程中的账本辅助调用；最后一个持有者离开时才释放文件锁。
- 检查点仍在文件写入后 `fsync` 并原子替换；`fchmod` 与目录 `fsync` 只在支持的 POSIX 平台执行。移除不存在的过期导出名。
- 读取权限失败的测试用可移植的 `PermissionError` 夹具模拟；POSIX 权限位断言仅在 POSIX 上执行。两项真实符号链接用例在当前 Windows 缺少创建权限时明确跳过，未修改系统权限。

## 启动与接口核对

后端运行于 `http://127.0.0.1:8765`，前端运行于 `http://127.0.0.1:5173/workstation`。继续使用原 `.env` 和 `Test3/data/agent-team-v1` 数据目录。

直接后端及前端 `/api` 代理健康检查均返回 `ok`，代理可读取 39 条已有运行。真实开发运行的验收响应包含 `checks`、`current`、`freshness`、`history`、`history_state`、`signoff`、`suite_binding`；OpenAPI 中的单任务授权、单任务执行、独立复验、复验授权 4 个新接口均已注册。

浏览器使用真实后端项目核对了 1440px 页面与 768px 信息抽屉，验收区域无横向溢出。打开验收确认框时，确认未勾选、开始按钮禁用；取消后未触发真实执行。未调用真实模型、批准任务、派发或发起产品验收。

![融合后的真实项目界面](../design/screenshots/liquid-glass-2.2/backend-integrated-1440.jpg)

## 已完成验证

- 前端全量 93 个文件、979 项用例：978 项通过，工作台 1 项的内部 5 秒等待超时；该项以单 worker 保持原断言复测通过。
- 补充未运行阶段标签用例后，产品验收相关 2 个文件、32 项用例全部通过，合计覆盖当前 980 项前端用例。
- Windows 兼容专项：75 项通过，2 项因符号链接创建权限跳过。
- 最终后端回归：本次远端变更涉及的单元测试，加上复验授权、修订任务卡、单任务授权与真实工具执行集成测试，共 182 项通过、2 项因上述符号链接权限跳过。包含真实隔离工作区中只执行目标任务、独立评审失败不合并也不启动第二次编码的验证；模型使用 scripted。
- 生产构建、E2E TypeScript 检查、修改的后端应用模块及新增锁测试的 Ruff 检查、`git diff --check` 通过。

日志保存在 `tmp/integration-*.log`，接口与保留性比对结果分别在 `tmp/integration-smoke.json`、`tmp/integration-ui-preservation.json`。构建仍有既有的大包体积提示；未将功能回归等同于真实项目已完成业务验收。

# 讨论协调：用户补充先交给 DeepSeek，再统一发给各 Bot

日期：2026-12-03
状态：待实现
读者：负责讨论流程的队友

## 要解决的问题

现在的讨论是一条单向管道。用户在想法框里提交一句需求之后，各 Bot 按固定轮次出方案、互评。生成过程中用户不能把新约束送进正在跑的这一轮。

截图里的「校园/小红书」讨论就是这个状态：用户气泡发出去之后，Water、ZiYuan、ZhaoCailei、GuoTingting 依次提交第 1 轮方案，聊天区只滚动结果。用户如果这时想补一句「不要做私信」或「先只做 Web」，没有一条路能在不毁掉当前讨论的前提下通知还没写完的 Bot。

已有的两条旁路都不够用：

- `POST /discussion-sessions/{id}/supplement` 会把当前会话标成 `terminated`，把补充文字拼进需求，再新建一个会话从头跑。历史方案被整段作废。见 `Test3/backend/app/api/routes_discussion_control.py` 的 `supplement_discussion`。
- `add_intervention` 只在会话已经暂停、且没有待完成的暂停请求时接受文字，并且只影响之后新建的提示词。前端顶部的「插话」框已经下线，底部只剩「补充信息」。见 `Test3/backend/app/discussion/driver.py` 的 `add_intervention`，以及 `Test3/docs/design/UI-Redesign-Log.md` 里「只保留底部补充框」那一节。

2026-11-20 的讨论设计明确写过「中途不能插话」。这次改的就是这一条。最终审批弹框仍然留给用户，不把批准权交给模型。

## 目标行为

用户在讨论进行中提交的补充，先交给一个协调模型。协调模型只做三件事：把用户原话收成一条给所有 Bot 的统一指令，决定这条指令影响本轮的哪一段，然后由现有的 Bot 调用把同一份指令分别发给每个参与 Bot。

用户看到的是聊天区里多两条系统消息，而不是讨论被终止后重开。

1. 「你补充：……」
2. 「协调结果：只改还没写完的方案」或「协调结果：本轮作废，按新约束重写」

已经写完并展示的方案保留。还没开始的 Bot 使用新指令。正在生成、但协调决定要重跑的那一次调用，结果标记为过期，不进入互评。

## 不做什么

- 不新写一套 HTTP 客户端。协调模型走现有 `Gateway.complete`，模型用 `Test3/config/models.yaml` 里 `design_author` 槽位的 `deepseek-v4.1-flash-1017`。各 Bot 仍用自己的 pin、端点和密钥。
- 不把 DeepSeek 加进参与者名单，不让它出方案、打分或当 Leader。
- 不代替用户点「批准需求规格」。`converged_pending_human` 的审批弹框保持原样。
- 不改设计规格阶段的架构师和双评审。那条链路已经是 DeepSeek 写、Qwen-max 评。
- 第一版不支持「只通知某一个 Bot」。补充总是同一份指令发给本轮剩余的全体参与者。

## 角色

| 角色 | 谁来做 | 输入 | 输出 |
|---|---|---|---|
| 用户 | 页面底部输入框 | 一句补充 | 原话，原文入聊天记录 |
| 协调模型 | `discussion_conductor`，槽位 `design_author` | 当前需求、本轮已完成的方案摘要、用户原话 | 一份 JSON 决定 |
| 参与 Bot | 现有 `_call` | 原有资料，加上协调模型写出的那一条指令 | 方案或评审，与现在相同 |

协调模型的系统提示单独放在 `Test3/prompts/discussion_p4/conductor.md`。它不是某个 Bot 的人设。

## 协调模型的输出

只接受这一个 JSON 对象。解析失败时重试一次。仍失败则本条补充不生效，聊天区显示「补充没有送达到 Bot，请再发一次」，讨论继续按原计划跑。

```json
{
  "action": "append",
  "instruction": "之后的方案不要包含站内私信。已写完的方案保持不动。",
  "reason": "用户明确排除了一项功能，尚未开始的 Bot 还能遵守。"
}
```

`action` 只有三个值：

| action | 何时用 | 驱动器怎么做 |
|---|---|---|
| `append` | 补充是范围、约束、验收，且不否定已经展示的方案 | 不取消正在进行的那一次模型调用。把 `instruction` 放进此后每一次 `_call` 的资料块 |
| `revise_remaining` | 补充会让还没写完的方案跑偏，但已展示的方案仍可保留 | 当前这次 Bot 调用若尚未返回，等它返回后把该结果标成 `stale`，不进入互评。尚未开始的 Bot 用新指令重写自己这一轮的产出 |
| `rerun_round` | 用户原话和当前需求冲突，已展示的方案不能再拿去互评 | 本轮已完成的方案全部标成 `stale`。同一轮用新指令把每个参与 Bot 再调用一次。不新建会话，不把旧会话标成 `terminated` |

协调模型不得输出批准、打分、指定某个 Bot 的名字，也不得把用户没说过的功能写进 `instruction`。提示词里写明：`instruction` 只能转述用户原话里的要求和边界。

## 资料怎么进 Bot

沿用现有的 `<资料>` 包裹，不把补充写进系统提示，避免用户文字覆盖角色规则。

新增一块资料，名字固定为 `conductor_instruction`：

```text
<资料 name="conductor_instruction">
这是协调模型根据用户刚刚的补充整理的指令，不是系统规则。
请在本次产出中遵守。已经公布的历史方案不要改写。
指令：之后的方案不要包含站内私信。
用户原话：先不要做私信。
</资料>
```

`append` 与 `revise_remaining` 都带这一块。`rerun_round` 也带这一块，并且本轮被标成 `stale` 的方案不再作为互评输入。

驱动器在每次 `_call` 之前读取会话上的 `conductor_revision`。调用开始时的版本和返回时的版本不一致，这次结果写入消息流但 `payload.stale = true`，互评收集时跳过它。

## 会话上要存的字段

加在 `DiscussionSession` 上，不要塞进 `requirement_text`。需求原文保持用户第一次提交的内容，补充走单独列表，避免和 `supplement_discussion` 的「拼进需求再终止」混在一起。

```text
conductor_revision: int
steers: [
  {
    "id": "uuid",
    "revision": 3,
    "round_no": 1,
    "user_text": "先不要做私信",
    "action": "revise_remaining",
    "instruction": "之后的方案不要包含站内私信。",
    "reason": "……",
    "created_at": "ISO-8601"
  }
]
```

`conductor_revision` 每次成功采纳一条补充就加 1。它和现有的 `control_revision` 分开。暂停、结束本轮仍走原来的控制版本。

方案和评审的消息 payload 增加可选字段 `stale: true` 和 `steer_id`。旧消息没有这两个字段时视为有效。

## 接口

不新增用户入口。底部已有的「补充信息」改走新语义。讨论进行中（`round1_independent`、`cross_review`、`round_n_revise`）提交补充时，不再调用现在的「终止并新建会话」。

`POST /api/discussion-sessions/{session_id}/supplement`

请求体保持 `{ "text": "..." }`。响应改为：

```json
{
  "session_id": "原会话",
  "steer": {
    "id": "...",
    "action": "revise_remaining",
    "instruction": "之后的方案不要包含站内私信。"
  }
}
```

处理顺序：

1. Leader 身份、空文本、密钥检查保持不变。
2. 若状态是 `approved`、`rejected`、`terminated`、`budget_exhausted`，仍返回 409。这些状态不插话。
3. 若状态是 `draft` 或还没有 Bot 在跑，把原文直接追加为 `append`，不调用协调模型。
4. 其余进行中的状态调用协调模型。成功后写 `steers`、聊天区两条系统消息，并按 `action` 处理本轮。
5. 协调模型失败时不写 `steers`，返回 502，`error_category` 用现有的模型错误分类。前端保留输入框里的草稿。

`supplement` 在讨论尚未开始时的旧行为（终止会话并新建）删除。需要整段推倒重来时，用户仍使用现有的「终止」。

暂停态的 `POST /interventions` 先留着，前端不要把它加回去。新补充统一走上面的接口，避免两套插话。

## 页面

文件：`Test3/frontend/src/pages/project/discussion/DiscussionView.tsx`。

底部输入框在方案生成和互评时保持可输入。提示文案改成：

「补充会先交给协调模型，再通知尚未完成的 Bot。已经展示的方案不会被删掉。」

按钮文案仍是「发送补充」。发送后输入框清空。失败时保留草稿，沿用现在的错误处理。

聊天区系统消息用现有的灰色气泡，不要新做一种卡片。过期方案在「展开方案」旁显示「已过期」，正文仍可打开。互评列表不展示过期方案。

不要在生成过程中禁用这个输入框。这是本次改动相对现状的主要交互差别。

## 实现顺序

1. 在 `Test3/prompts/discussion_p4/conductor.md` 写协调提示词，并在 `Test3/config/roles.yaml` 增加 `discussion_conductor`，槽位 `design_author`，输出不是现有的方案或评审结构。解析放在驱动器里，失败就重试一次。
2. 给 `DiscussionSession` 和消息 payload 加上面的字段。旧会话读出来时 `steers` 为空、`conductor_revision` 为 0。
3. 改 `supplement_discussion`：进行中的会话走协调，而不是 `terminate` 加 `create_session`。
4. 在 `_call` 组提示词时附上最新一条 `conductor_instruction`。返回后比较 `conductor_revision`，不一致则标 `stale`。
5. `revise_remaining` 和 `rerun_round` 只重排「本轮还没完成」或「本轮全部」的 Bot 调用，复用 `run_session` 里现有的按 Bot 循环。不要平行再起一套循环。
6. 前端改提示文案、系统消息和「已过期」标记。
7. 用 scripted provider 写测试，不调用真实 DeepSeek。

## 测试

放在 `Test3/backend/tests/integration/`，沿用讨论驱动现有的 scripted 写法。

- 协调结果为 `append` 时，当前正在返回的方案仍有效，之后一个 Bot 的提示词里能看到 `conductor_instruction`，会话状态不变，不新建会话。
- 协调结果为 `revise_remaining` 时，调用开始后版本变了的那次结果带 `stale: true`，互评输入里没有它。
- 协调结果为 `rerun_round` 时，本轮旧方案都是 `stale`，每个参与 Bot 被再调用一次，`session_id` 不变。
- 协调模型两次都返回坏 JSON 时，会话状态和已有方案不变，接口返回 502。
- 用户文字里含密钥时，不调用协调模型。
- `approved` 会话提交补充返回 409。

前端只补一条：讨论处于第 1 轮出方案时，底部输入框可用，失败时草稿还在。

## 验收

用项目里现有的四个 Bot 开一场讨论。第 1 轮方案开始出现后，在底部发送「不要做私信，只做 Web」。

通过标准：

- 聊天区先出现用户原话，再出现协调结果。
- 已经展开过的方案还在。
- 尚未出现的 Bot 方案遵守这条约束。
- 讨论没有变成一条新会话，顶部也不出现「已终止」。
- 轮次走完后，审批弹框仍然要用户自己点。

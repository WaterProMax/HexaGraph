import { useState } from "react";
import { Alert, Button, Input } from "antd";
import type { ReworkPreviewResponse, ReworkProblem } from "../../../api/types";
import { AUTOMATION_ACTIVE } from "../automationFeedback";

type Card = {
  code: string; title: string; module: string; role: string; kind: string;
  inputs: string[]; outputs: string[]; write_set: string[]; depends_on: string[]; sources: string[];
};
type Task = { code: string; state: string; prev_output?: string; card: Card; attempt?: { attempt_id: string } };
type Contract = { code: string; provider: string; consumers: string[]; outputs: { name: string }[] };
type Choice = { owner: Card; path: string; contract?: Contract; test?: string; compatibility?: boolean };
type Run = { id: string; revision: number; plan_hash: string; read_only?: boolean;
  automation?: { status?: string }; gates?: { status: string; payload?: { candidate_id?: string } }[] };

// TaskCard has only strings, integers, arrays and fixed ASCII field names.
// Match the server's canonical_artifact_bytes for its optimistic version check.
export async function cardHash(card: object) {
  const canonical = JSON.stringify(card, (_, value) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical));
  return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
}

export function upstreamChoices(card: Card, tasks: Task[], contracts: Contract[]): Choice[] {
  const byCode = new Map(tasks.map(task => [task.code, task]));
  const pending = [...card.depends_on], seen = new Set<string>();
  const files = new Map<string, Card[]>();
  while (pending.length) {
    const code = pending.pop()!;
    if (seen.has(code)) continue;
    seen.add(code);
    const task = byCode.get(code);
    if (!task?.card) continue;
    pending.push(...task.card.depends_on);
    if (task.state !== "done") continue;
    for (const path of task.card.outputs) {
      if (!task.card.write_set.includes(path) || !/^(src|pages|miniprogram|components)\/[^:*?\\[\]]+\.(wxml|wxss|css|vue|jsx?|[cm]js|tsx?|py)$/.test(path)
          || path.split("/").some(s => !s || s.startsWith(".") || s === "node_modules")) continue;
      files.set(path, [...(files.get(path) || []), task.card]);
    }
  }
  const choices: Choice[] = [];
  for (const [path, owners] of files) {
    const direct = owners.filter(owner => card.depends_on.includes(owner.code));
    if (card.role === "coder" && card.inputs.includes(path) && !card.write_set.includes(path) && direct.length === 1) {
      choices.push({ owner: direct[0], path });
    }
    const owner = owners[0];
    if (owners.length !== 1 || owner.role !== "coder" || owner.kind !== "impl" || byCode.has(owner.code + "-R1")
        || !/\.(js|mjs|cjs|py)$/.test(path)) continue;
    if (["tester", "coder"].includes(card.role) && card.inputs.includes(path) && direct.length === 1
        && owner.sources.some(s => card.sources.includes(s) && (s === owner.module || contracts.some(c => c.code === s)))) {
      const name = owner.code.toLowerCase().replace(/[^a-z0-9]/g, "_");
      const test = path.endsWith(".py") ? "tests/test_" + name + "_contract.py" : "tests/" + name + ".contract.test.js";
      if (!tasks.some(t => t.card?.write_set.includes(test))) choices.push({ owner, path, compatibility: true, test });
    }
    for (const contract of contracts) {
      if (contract.provider !== owner.module || !contract.consumers.includes(card.module)
          || !card.sources.includes(contract.code) || tasks.some(t => t.card?.module === owner.module
            && t.card.kind === "impl" && t.card.sources.includes(contract.code))) continue;
      const name = (owner.code + "-" + contract.code).replace(/[^a-z0-9_-]/gi, "-").toLowerCase();
      const test = path.endsWith(".py") ? "tests/test_" + name.replace(/-/g, "_") + ".py"
        : "tests/" + name + ".test." + path.split(".").pop();
      if (!tasks.some(t => t.card?.write_set.includes(test))) choices.push({ owner, path, contract, test });
    }
  }
  return choices;
}

export async function repairProposal(run: Run, problem: ReworkProblem, card: Card, choice: Choice, note: string) {
  const { owner, path, contract, test } = choice;
  const reason = (choice.compatibility ? card.code + " 需要 " + owner.code + " 修复已有输入的兼容性，保留原验收。" : contract
    ? card.code + " 依赖 " + owner.module + " 的 " + contract.code + "，先补齐接口，再验证调用方。"
    : card.code + " 需要修改 " + owner.code + " 交付的输入文件 " + path + "。")
    + "\n问题记录：" + (problem.detail || problem.title).slice(0, 1000)
    + (note.trim() ? "\n人工备注：" + note.trim() : "");
  const patch = choice.compatibility ? { contract_repair: { path, test_file: test,
    description: reason + " 在 " + path + " 修复已验证的不兼容行为，新增 " + test + " 验证修复与原接口回归。",
  }} : contract ? { provider_repair: {
    interface: contract.code, path, test_file: test,
    description: "在 " + path + " 按已批准的设计契约补齐 " + contract.code + "，供 " + card.code
      + " 调用。保留已有接口，在 " + test + " 验证正常返回、异常处理与原有行为回归。"
      + (note.trim() ? "\n补充要求：" + note.trim() : ""),
  }} : { input_file: path };
  return { expected_revision: run.revision, expected_plan_hash: run.plan_hash, problem_ids: [problem.problem_id],
    reason, patches: [{ task_code: card.code, expected_card_hash: await cardHash(card), ...patch }] };
}

export function UpstreamRepairPanel({ preview, run, tasks, contracts, busy, onSubmit }: {
  preview?: ReworkPreviewResponse; run?: Run; tasks: Task[]; contracts: Contract[];
  busy: boolean; onSubmit: (proposal: unknown, problemId: string) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const p = preview?.problem;
  if (!run || run.read_only || !p || p.run_id !== run.id || !(preview?.current_revision_source ?? (p.baseline_hashes?.PLAN === run.plan_hash))
      || !["plan_gap", "implementation_defect"].includes(p.kind)
      || !["needs_decision", "planned", "needs_triage"].includes(p.workflow_state)
      || p.latest_execution_id || ["adopted", "pending"].includes(preview?.candidate?.status || "")
      || ["waiting", "running"].includes(preview?.generation_request?.status || "")) return null;
  const task = tasks.find(t => t.code === p.task_code);
  if (!task?.card || !["failed", "needs_human"].includes(task.state)
      || (p.source_attempt && task.attempt?.attempt_id !== p.source_attempt
        && !(p.signature?.startsWith("automatic-failure:") && p.detail && task.prev_output === p.detail))) return null;
  const choices = upstreamChoices(task.card, tasks, contracts);
  if (!choices.length) return null;
  const key = (c: Choice) => JSON.stringify([c.owner.code, c.path, c.contract?.code, c.compatibility]);
  const choice = choices.find(c => key(c) === selection);
  const wait = tasks.some(t => ["running", "verifying"].includes(t.state)) || AUTOMATION_ACTIVE.has(run.automation?.status || "");
  const pending = run.gates?.some(g => g.status === "pending" && g.payload?.candidate_id);
  const submit = async () => {
    if (!choice || busy || saving || wait || pending) return;
    setError(""); setSaving(true);
    try { await onSubmit(await repairProposal(run, p, task.card, choice, note), p.problem_id); }
    catch (e) { setError(e instanceof Error ? e.message : "生成失败，请刷新后重试"); }
    finally { setSaving(false); }
  };
  return <section className="surface" style={{ padding: 16 }} aria-label="上游补修">
    <Button type="primary" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? "收起上游补修" : "发起上游补修"}</Button>
    <p>如果 {task.code} 缺少上游接口或输入文件权限，可先生成修订候选。不会自动批准或启动。</p>
    {open && <>
      <fieldset disabled={busy || saving} style={{ border: 0, padding: 0 }}>
        <legend>请根据失败记录选择一项。以下为可申请的范围，仍需核实缺失原因。</legend>
        {choices.map(c => <label key={key(c)} style={{ display: "block", cursor: "pointer", margin: "8px 0", padding: 12,
          background: selection === key(c) ? "#e0f2fe" : "#f1f5f9", borderRadius: 10, overflowWrap: "anywhere" }}>
          <input type="radio" name="upstream-repair" onChange={() => setSelection(key(c))} checked={selection === key(c)} />
          <b> {c.compatibility ? "由上游修复已有接口" : c.contract ? "补齐 " + c.contract.code + " 接口" : "申请修改输入文件"}</b> · {c.owner.code} {c.owner.title}
          <div>{c.path}</div>
          {c.test && <div>新增测试 {c.test}，补修通过后再执行 {task.code}。</div>}
        </label>)}
      </fieldset>
      <Input.TextArea aria-label="补修备注（选填）" placeholder="可选填接口名称或具体修复要求，系统会自动记录问题依据。" maxLength={1000}
        value={note} onChange={e => setNote(e.target.value)} disabled={saving || busy} />
      {pending || wait ? <Alert type="info" message={pending ? "请先处理已有计划候选，再生成补修。" : "请等待当前批次结束后再生成候选。"} /> : null}
      {error && <Alert type="error" message={error} />}
      <Button type="primary" style={{ marginTop: 10 }} loading={saving} disabled={busy || !choice || wait || pending}
        onClick={() => void submit()}>生成补修候选</Button>
    </>}
  </section>;
}

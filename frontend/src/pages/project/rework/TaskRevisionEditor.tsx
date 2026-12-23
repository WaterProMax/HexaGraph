import { useMemo, useState } from "react";
import { Alert, Button, Checkbox, Input } from "antd";
import type { ReworkPreviewResponse, RevisionTaskCard } from "../../../api/types";

export type TaskRevisionEdit = {
  task_code: string;
  expected_card_hash: string;
  description: string;
  write_set: string[];
};

type Editable = {
  taskCode: string;
  title: string;
  expectedCardHash: string;
  original: RevisionTaskCard;
  description: string;
  writeSet: string;
  missingPaths: string[];
  gap: boolean;
  selected: boolean;
};

function parsePaths(value: string): string[] {
  const seen = new Set<string>();
  const rows: string[] = [];
  for (const raw of value.split(/\r?\n/)) {
    const path = raw.trim();
    if (path && !seen.has(path)) {
      seen.add(path);
      rows.push(path);
    }
  }
  return rows;
}

function proposedField(preview: ReworkPreviewResponse, code: string, field: string): unknown {
  const change = preview.plan_changes?.find(item => item.task_code === code);
  return change?.field_changes?.find(item => item.field === field)?.after;
}

function initialMainEntries(preview: ReworkPreviewResponse, cards: ReworkRevisionOptionsCards): Editable[] {
  const gapCodes = new Set((preview.revision_options?.pending_gap_candidates || []).map(item => item.task_code));
  const focus = (preview.problem.source_refs || [])
    .filter(ref => ref.kind === "task" && cards[ref.id] && !gapCodes.has(ref.id))
    .map(ref => ref.id);
  const changes = (preview.plan_changes || []).map(item => item.task_code)
    .filter(code => cards[code] && !gapCodes.has(code));
  const codes = [...new Set([...focus, ...changes])];
  return codes.map(code => {
    const option = cards[code];
    const card = option.card;
    const proposedDescription = proposedField(preview, code, "description");
    const proposedWriteSet = proposedField(preview, code, "write_set");
    const writeSet = Array.isArray(proposedWriteSet)
      ? proposedWriteSet.filter((item): item is string => typeof item === "string")
      : [...(card.write_set || [])];
    return {
      taskCode: code,
      title: card.title || code,
      expectedCardHash: option.expected_card_hash,
      original: card,
      description: typeof proposedDescription === "string" ? proposedDescription : (card.description || ""),
      writeSet: writeSet.join("\n"),
      missingPaths: listPaths(option.missing_paths),
      gap: false,
      selected: true,
    };
  });
}

function listPaths(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

type ReworkRevisionOptionsCards = NonNullable<ReworkPreviewResponse["revision_options"]>["cards"];

function initialGapEntries(preview: ReworkPreviewResponse): Editable[] {
  return (preview.revision_options?.pending_gap_candidates || []).map(gap => ({
    taskCode: gap.task_code,
    title: gap.title || gap.task_code,
    expectedCardHash: gap.expected_card_hash,
    original: {
      code: gap.task_code, title: gap.title, description: gap.description,
      write_set: gap.write_set, acceptance: gap.acceptance || [],
    },
    description: gap.description || "",
    writeSet: [...(gap.write_set || [])].join("\n"),
    missingPaths: listPaths(gap.missing_paths),
    gap: true,
    selected: false,
  }));
}

function acceptanceText(card: RevisionTaskCard): string {
  const checks = card.acceptance || [];
  if (!checks.length) return "无";
  return checks.map(check => (check.cmd || []).join(" ")).join("\n");
}

export function TaskRevisionEditor({ preview, busy, onCancel, onSubmit }: {
  preview: ReworkPreviewResponse;
  busy: boolean;
  onCancel?: () => void;
  onSubmit: (patches: TaskRevisionEdit[], selectedGapTasks: string[], reason: string) => Promise<void>;
}) {
  const cards = preview.revision_options?.cards || {};
  const [entries, setEntries] = useState<Editable[]>(() => [
    ...initialMainEntries(preview, cards), ...initialGapEntries(preview),
  ]);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = ["pending", "adopted"].includes(preview.candidate?.status || "");
  const queued = ["waiting", "running"].includes(preview.generation_request?.status || "");
  const mainEntries = useMemo(() => entries.filter(entry => !entry.gap), [entries]);
  const gapEntries = useMemo(() => entries.filter(entry => entry.gap), [entries]);
  if (!preview.revision_options || preview.plan?.route !== "plan_rework" || pending || queued) return null;
  if (!mainEntries.length && !gapEntries.length) return null;
  const update = (code: string, patch: Partial<Editable>) =>
    setEntries(previous => previous.map(entry => entry.taskCode === code ? { ...entry, ...patch } : entry));
  const toggleGap = (entry: Editable, selected: boolean) => {
    const paths = parsePaths(entry.writeSet);
    const writeSet = selected
      ? [...new Set([...paths, ...entry.missingPaths])].join("\n")
      : entry.writeSet;
    update(entry.taskCode, { selected, writeSet });
  };
  const addMissing = (entry: Editable) => {
    const paths = parsePaths(entry.writeSet);
    update(entry.taskCode, { writeSet: [...new Set([...paths, ...entry.missingPaths])].join("\n") });
  };
  const disabled = busy || saving;
  const submit = async () => {
    if (disabled) return;
    const patches: TaskRevisionEdit[] = [];
    for (const entry of [...mainEntries, ...gapEntries.filter(item => item.selected)]) {
      const writeSet = parsePaths(entry.writeSet);
      if (!entry.description.trim()) {
        setError(`${entry.taskCode} 的任务说明不能为空`);
        return;
      }
      if (!writeSet.length) {
        setError(`${entry.taskCode} 的允许写入文件不能为空`);
        return;
      }
      patches.push({
        task_code: entry.taskCode,
        expected_card_hash: entry.expectedCardHash,
        description: entry.description.trim(),
        write_set: writeSet,
      });
    }
    const selectedGapTasks = gapEntries.filter(item => item.selected).map(item => item.taskCode);
    const reason = note.trim()
      ? `人工修正任务修订：保留原验收与范围，仅补齐整计划预检缺口。\n人工备注：${note.trim()}`
      : "人工修正任务修订：保留原验收与范围，仅补齐整计划预检缺口。";
    setError("");
    setSaving(true);
    try {
      await onSubmit(patches, selectedGapTasks, reason);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "生成修订计划候选失败，请刷新后重试");
    } finally {
      setSaving(false);
    }
  };
  const renderEntry = (entry: Editable) => <div key={entry.taskCode} className="well" style={{ padding: 10, marginBottom: 8 }}
    data-testid={`revision-editor-card-${entry.taskCode}`}>
    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
      {entry.gap && <Checkbox checked={entry.selected} disabled={disabled}
        onChange={event => toggleGap(entry, event.target.checked)}
        data-testid={`select-gap-${entry.taskCode}`}>显式选择补齐 {entry.taskCode}</Checkbox>}
      <strong>{entry.taskCode} {entry.title}</strong>
    </div>
    {entry.gap && !entry.selected ? <p className="hint">
      待开始任务，不会自动加入；本任务整计划预检缺失：{entry.missingPaths.join("、")}。
    </p> : <>
      <label htmlFor={`revision-description-${entry.taskCode}`}>任务说明（仅修正说明，不改产物、预算与依赖）</label>
      <Input.TextArea id={`revision-description-${entry.taskCode}`}
        data-testid={`revision-description-${entry.taskCode}`}
        value={entry.description} onChange={event => update(entry.taskCode, { description: event.target.value })}
        autoSize={{ minRows: 2, maxRows: 6 }} disabled={disabled} />
      {entry.missingPaths.length > 0 && <div className="hint" data-testid={`revision-gap-paths-${entry.taskCode}`}>
        整计划预检指出的缺失测试路径：{entry.missingPaths.join("、")}
        {entry.missingPaths.some(path => !parsePaths(entry.writeSet).includes(path)) &&
          <Button type="link" size="small" disabled={disabled} onClick={() => addMissing(entry)}>加入缺失路径</Button>}
      </div>}
      <label htmlFor={`revision-write-set-${entry.taskCode}`}>允许写入的文件（每行一个路径）</label>
      <Input.TextArea id={`revision-write-set-${entry.taskCode}`}
        data-testid={`revision-write-set-${entry.taskCode}`}
        value={entry.writeSet} onChange={event => update(entry.taskCode, { writeSet: event.target.value })}
        autoSize={{ minRows: 2, maxRows: 6 }} disabled={disabled} />
      <details style={{ marginTop: 6 }}>
        <summary>原验收（保持计划原样，不在此处修改）</summary>
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{acceptanceText(entry.original)}</pre>
      </details>
      <p className="hint">任务卡版本 {entry.expectedCardHash.slice(0, 12)}…</p>
    </>}
  </div>;
  return <section className="surface" style={{ padding: 16, marginBottom: 12 }}
    data-testid="task-revision-editor" aria-label="人工修订任务卡">
    <div className="section-title">人工修订任务卡：显式修正缺口后再生成候选</div>
    <p className="hint">仅修改任务说明与允许写入的测试路径；验收命令、产物、预算、依赖和其他任务保持不变。待开始任务必须逐项勾选后才会加入，且不会自动批准或启动。</p>
    {mainEntries.map(renderEntry)}
    {gapEntries.length > 0 && <><div className="section-title">整计划预检指出的其他同级缺口</div>
      {gapEntries.map(renderEntry)}</>}
    <label htmlFor="revision-editor-note">人工修订备注（选填）</label>
    <Input.TextArea id="revision-editor-note" data-testid="revision-editor-note" value={note}
      onChange={event => setNote(event.target.value)} autoSize={{ minRows: 1, maxRows: 3 }} disabled={disabled} />
    {error && <Alert type="error" showIcon message={error} style={{ marginTop: 8 }} />}
    <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
      <Button type="primary" loading={disabled} disabled={disabled} onClick={() => void submit()}
        data-testid="submit-task-revision-editor">生成修订计划候选</Button>
      {onCancel && <Button disabled={disabled} onClick={onCancel}>取消</Button>}
    </div>
  </section>;
}

export default TaskRevisionEditor;

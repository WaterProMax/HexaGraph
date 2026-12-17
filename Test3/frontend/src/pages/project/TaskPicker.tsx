import type { WorkstationTask } from "./taskMapping";

/**
 * Header task picker shared by the workstation 任务 / 派发 tabs.
 *
 * The project page used to keep a 540-row task tree next to the panels; the
 * full-width views switch tasks through this dropdown instead.
 */
export function TaskPicker({
  label,
  tasks,
  value,
  onPick,
}: {
  label: string;
  tasks: WorkstationTask[];
  value: string;
  onPick: (code: string) => void;
}) {
  return (
    <label
      className="muted"
      style={{ marginLeft: "auto", display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12 }}
    >
      <span>{label}</span>
      <select
        aria-label={label}
        value={value}
        onChange={(event) => {
          if (event.target.value) onPick(event.target.value);
        }}
        style={{
          minWidth: 280,
          maxWidth: 460,
          height: 32,
          padding: "0 8px",
          borderRadius: "var(--glass-radius-field, 14px)",
          border: "1px solid rgba(82,115,140,.28)",
          background: "var(--glass-field, rgba(255,255,255,.72))",
          color: "var(--glass-ink, #122d42)",
          fontSize: 12.5,
        }}
      >
        {tasks.map((task) => (
          <option key={task.code} value={task.code}>
            {task.code} {task.title}
          </option>
        ))}
      </select>
    </label>
  );
}
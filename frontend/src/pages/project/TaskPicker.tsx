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
    <label className="task-picker">
      <span>{label}</span>
      <select
        aria-label={label}
        value={value}
        onChange={(event) => {
          if (event.target.value) onPick(event.target.value);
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

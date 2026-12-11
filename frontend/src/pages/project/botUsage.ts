import type { MonitorTask } from "../../api/types";
import type { AssignmentBoardTask } from "./TaskAssignmentBoard";
import type { TeamMember } from "./TeamStrip";

export type BotUsageRecord = { task: AssignmentBoardTask; metric?: MonitorTask };
export type BotUsageGroup = {
  id: string;
  name: string;
  member?: TeamMember;
  records: BotUsageRecord[];
  tokens: number | null;
  seconds: number | null;
  timed: number;
  measured: number;
};

/** Responsibility rollup, never a claim about a bot's provider billing identity. */
export function buildBotUsage(tasks: AssignmentBoardTask[], members: TeamMember[], metrics?: MonitorTask[]): BotUsageGroup[] {
  const byCode = new Map((metrics || []).map((metric) => [metric.code, metric]));
  const groups = new Map<string, BotUsageGroup>(members.map((member) => [member.bot_id, {
    id: member.bot_id, name: member.display_name, member, records: [], tokens: null, seconds: null, timed: 0, measured: 0,
  }]));
  for (const task of tasks) {
    const id = task.assignment?.assignee_bot_id || "__unassigned__";
    if (!groups.has(id)) groups.set(id, {
      id, name: task.assignment?.assignee_display_name || (id === "__unassigned__" ? "未派发任务" : id),
      records: [], tokens: null, seconds: null, timed: 0, measured: 0,
    });
    const group = groups.get(id)!;
    const metric = byCode.get(task.code);
    group.records.push({ task, metric });
    if (metric && Number.isFinite(metric.tokens_used) && metric.tokens_used >= 0) {
      group.tokens = (group.tokens ?? 0) + metric.tokens_used;
      group.measured++;
    }
    if (metric?.duration_seconds != null && Number.isFinite(metric.duration_seconds) && metric.duration_seconds >= 0) {
      group.seconds = (group.seconds ?? 0) + metric.duration_seconds;
      group.timed++;
    }
  }
  return [...groups.values()];
}

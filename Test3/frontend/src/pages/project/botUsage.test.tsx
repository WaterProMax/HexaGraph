import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { MonitorTask } from "../../api/types";
import type { AssignmentBoardTask } from "./TaskAssignmentBoard";
import type { TeamMember } from "./TeamStrip";
import { buildBotUsage } from "./botUsage";
import { BotUsagePanel } from "./BotUsagePanel";

const members: TeamMember[] = [
  { bot_id: "alice", display_name: "Alice", role_template: "developer", status: "active", role_in_project: "dev", is_leader: true },
  { bot_id: "bob", display_name: "Bob", role_template: "tester", status: "active", role_in_project: "qa", is_leader: false },
];
const assigned = (id: string) => ({ assignee_bot_id: id, assignee_display_name: id, assigned_by_bot_id: "alice", assigned_at: "2026-12-02T10:00:00Z", revision: 1 });
const tasks: AssignmentBoardTask[] = [
  { code: "T1", title: "登录", status: "done", assignment: assigned("alice") },
  { code: "T2", title: "测试", status: "running", assignment: assigned("alice") },
  { code: "T3", title: "未派发", status: "pending" },
];
const metrics = [
  { code: "T1", state: "done", tokens_used: 1234, duration_seconds: 65, execution_step_count: 3, repair_rounds: 1 },
  { code: "T2", state: "running", tokens_used: 200, duration_seconds: null, execution_step_count: 1, repair_rounds: 0 },
  { code: "T3", state: "pending", tokens_used: 0, duration_seconds: null, execution_step_count: 0, repair_rounds: 0 },
  { code: "old-task", tokens_used: 99999, duration_seconds: 900 },
] as MonitorTask[];

afterEach(cleanup);

describe("Bot task usage", () => {
  it("rolls up only current tasks, retains idle members and keeps unassigned usage separate", () => {
    const groups = buildBotUsage(tasks, members, metrics);
    expect(groups.find((group) => group.id === "alice")).toMatchObject({ tokens: 1434, seconds: 65, timed: 1, measured: 2 });
    expect(groups.find((group) => group.id === "bob")).toMatchObject({ tokens: null, seconds: null, records: [] });
    expect(groups.find((group) => group.id === "__unassigned__")).toMatchObject({ tokens: 0, seconds: null, measured: 1 });
  });

  it("does not fabricate missing measurements or copy usage onto the previous assignee", () => {
    const reassigned = tasks.map((task) => task.code === "T1" ? { ...task, assignment: assigned("bob") } : task);
    const groups = buildBotUsage(reassigned, members, metrics);
    expect(groups.find((group) => group.id === "alice")?.tokens).toBe(200);
    expect(groups.find((group) => group.id === "bob")?.tokens).toBe(1234);
    expect(buildBotUsage(tasks, members).every((group) => group.tokens === null && group.seconds === null)).toBe(true);
  });

  it("shows archived assignees even when no longer in the current member list", () => {
    const groups = buildBotUsage([{ ...tasks[0], assignment: assigned("former-member") }], members, metrics);
    expect(groups.find((group) => group.id === "former-member")).toMatchObject({ name: "former-member", tokens: 1234 });
  });

  it("excludes unverified done tasks from completion counts while retaining their actual usage", () => {
    render(<BotUsagePanel
      tasks={[tasks[0]]} members={members}
      metrics={[{ ...metrics[0], needs_reconciliation: true, status: "blocked" }]}
    />);
    const alice = screen.getByTestId("bot-usage-alice");
    expect(alice.querySelector("summary")!.textContent).toContain("0 已完成");
    fireEvent.click(alice.querySelector("summary")!);
    expect(screen.getByTestId("usage-record-T1").textContent).toContain("待核查");
    expect(screen.getByTestId("usage-record-T1").textContent).toContain("1,234 Token");
  });

  it("expands per-task records, explains the time coverage and keeps previous data after an update error", () => {
    render(<BotUsagePanel tasks={tasks} members={members} metrics={metrics} error="network" />);
    const alice = screen.getByTestId("bot-usage-alice");
    fireEvent.click(alice.querySelector("summary")!);
    expect(within(alice).getByText("1,434")).toBeTruthy();
    expect(within(alice.querySelector("summary")!).getByText("1m 5s")).toBeTruthy();
    expect(screen.getByTestId("usage-record-T1").textContent).toContain("1,234 Token");
    expect(screen.getByTestId("usage-record-T2").textContent).toContain("—");
    expect(screen.getByRole("alert").textContent).toContain("保留上次记录");
  });
});

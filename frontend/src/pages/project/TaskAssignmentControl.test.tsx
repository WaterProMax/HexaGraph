import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../../api/client";
import type { TaskAssignment } from "../../api/types";
import { TaskAssignmentControl } from "./TaskAssignmentControl";
import type { TeamMember } from "./TeamStrip";

/**
 * A2 on the workstation: one task's dispatch select, shared with the project
 * board. The overlay is annotation only — role memory and execution stay
 * role-scoped, and the CAS source is the task revision.
 */

const members: TeamMember[] = [
  { bot_id: "bot-leader", display_name: "Alice Leader", role_template: "developer", status: "active", role_in_project: "dev", is_leader: true },
  { bot_id: "bot-a", display_name: "Member A", role_template: "developer", status: "active", role_in_project: "dev", is_leader: false },
];

const assignmentOf = (botId: string, name: string, revision = 9): TaskAssignment => ({
  assignee_bot_id: botId,
  assignee_display_name: name,
  assigned_by_bot_id: "bot-leader",
  assigned_at: "2026-11-30T10:00:00+00:00",
  revision,
});

function renderControl(overrides: Partial<Parameters<typeof TaskAssignmentControl>[0]> = {}) {
  return render(
    <TaskAssignmentControl
      runId="run-1"
      taskCode="T-01"
      taskRevision={3}
      assignment={null}
      members={members}
      actorBotId="bot-leader"
      actorIsLeader
      {...overrides}
    />,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("TaskAssignmentControl", () => {
  it("writes with the task revision, not the assignment revision", async () => {
    const assign = vi.spyOn(api, "assignTask").mockResolvedValue({
      code: "T-01",
      state: "ready",
      revision: 4,
      assignment: assignmentOf("bot-a", "Member A"),
    } as any);
    renderControl({ assignment: assignmentOf("bot-b", "Member B") });

    fireEvent.change(screen.getByTestId("assignment-select-T-01"), { target: { value: "bot-a" } });

    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        "run-1",
        "T-01",
        { assignee_bot_id: "bot-a", expected_revision: 3 },
        "bot-leader",
      ),
    );
    expect(screen.getByTestId("assignment-assignee-T-01").textContent).toContain("Member A");
  });

  it("is read-only and sends no write when the actor is not a Leader", () => {
    const assign = vi.spyOn(api, "assignTask");
    renderControl({ actorBotId: "bot-a", actorIsLeader: false });
    const select = screen.getByTestId("assignment-select-T-01") as HTMLSelectElement;
    expect(select.disabled).toBe(true);
    fireEvent.change(select, { target: { value: "bot-a" } });
    expect(assign).not.toHaveBeenCalled();
  });

  it("stays read-only when actorIsLeader is omitted", () => {
    const assign = vi.spyOn(api, "assignTask");
    renderControl({ actorIsLeader: undefined });
    const select = screen.getByTestId("assignment-select-T-01") as HTMLSelectElement;
    expect(select.disabled).toBe(true);
    fireEvent.change(select, { target: { value: "bot-a" } });
    expect(assign).not.toHaveBeenCalled();
  });

  it("clears the overlay with a null assignee", async () => {
    const assign = vi.spyOn(api, "assignTask").mockResolvedValue({
      code: "T-01",
      state: "ready",
      revision: 4,
      assignment: null,
    } as any);
    renderControl({ assignment: assignmentOf("bot-a", "Member A") });

    fireEvent.change(screen.getByTestId("assignment-select-T-01"), { target: { value: "" } });

    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        "run-1",
        "T-01",
        { assignee_bot_id: null, expected_revision: 3 },
        "bot-leader",
      ),
    );
    await waitFor(() => expect(screen.getByTestId("assignment-assignee-T-01").textContent).toContain("尚未派发"));
  });

  it("keeps the static snapshot read-only and explains why", () => {
    const assign = vi.spyOn(api, "assignTask");
    renderControl({ staticReadOnly: true });
    expect((screen.getByTestId("assignment-select-T-01") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByTestId("assignment-readonly-note").textContent).toContain("只读");
    fireEvent.change(screen.getByTestId("assignment-select-T-01"), { target: { value: "bot-a" } });
    expect(assign).not.toHaveBeenCalled();
  });

  it("reports a conflict and refreshes the server-owned assignment", async () => {
    vi.spyOn(api, "assignTask").mockRejectedValue(
      new ApiError("revision mismatch", { status: 409, category: "revision_conflict" }),
    );
    vi.spyOn(api, "tasks").mockResolvedValue([
      { code: "T-01", state: "ready", revision: 5, assignment: assignmentOf("bot-b", "Member B") },
    ] as any);
    renderControl();

    fireEvent.change(screen.getByTestId("assignment-select-T-01"), { target: { value: "bot-a" } });

    await waitFor(() => expect(screen.getByTestId("assignment-error").textContent).toContain("冲突"));
    await waitFor(() => expect(screen.getByTestId("assignment-assignee-T-01").textContent).toContain("Member B"));
  });

  it("renders the 派发给 label by default and hides only the visible label on request", () => {
    renderControl();
    expect(screen.getByText("派发给")).toBeTruthy();
    cleanup();
    renderControl({ hideLabel: true });
    expect(screen.queryByText("派发给")).toBeNull();
    expect(screen.getByTestId("assignment-select-T-01").getAttribute("aria-label")).toBe("派发 T-01");
  });

  it("shows the honesty note next to the control when asked", () => {
    renderControl({ showNote: true });
    const note = screen.getByTestId("assignment-semantics-note");
    expect(note.textContent).toContain("记忆");
    expect(note.textContent).toContain("密钥");
    expect(note.textContent).toContain("自动调度");
  });

  it("is read-only once the run is done", () => {
    renderControl({ runStatus: "done" });
    expect((screen.getByTestId("assignment-select-T-01") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.queryByTestId("assignment-readonly-note")?.textContent).toContain("运行已结束");
  });

  it("keeps snapshot restrictions visible while optional dispatch help is collapsed", () => {
    const assign = vi.spyOn(api, "assignTask");
    renderControl({ compact: true, staticReadOnly: true, showNote: true });
    const help = screen.getByText("派发说明").closest("details")!;
    const restriction = screen.getByTestId("assignment-readonly-note");
    expect(help.open).toBe(false);
    expect(restriction.closest("details")).toBeNull();
    expect((screen.getByLabelText("派发 T-01") as HTMLSelectElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("派发说明"));
    expect(help.open).toBe(true);
    expect(screen.getByTestId("assignment-semantics-note").textContent).toContain("模型密钥");
    expect(assign).not.toHaveBeenCalled();
  });
});

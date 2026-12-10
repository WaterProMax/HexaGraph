import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import ReworkFeedbackEdge, { feedbackPath, reworkEdgeTypes } from "./ReworkFeedbackEdge";

afterEach(cleanup);

describe("ReworkFeedbackEdge", () => {
  it("routes outside the nodes with a stable cubic path", () => {
    const [path, labelX, labelY] = feedbackPath(400, 200, 100, 220);
    expect(path.startsWith("M 400 200 C")).toBe(true);
    expect(path).toContain("100 220");
    expect(labelX).toBe(250);
    expect(labelY).toBeLessThan(210);
  });

  it("uses a purple dashed visual and a text/aria label", () => {
    render(
      <svg>
        <ReworkFeedbackEdge
          id="feedback:P-1:task:T-01"
          source="T-02"
          target="T-01"
          sourceX={400}
          sourceY={200}
          targetX={100}
          targetY={220}
          sourcePosition={"right" as never}
          targetPosition={"left" as never}
          data={{ problem_id: "P-1", label: "接口返工", state: "fixing" }}
        />
      </svg>,
    );
    const group = document.querySelector(".rework-feedback-edge")!;
    expect(group.getAttribute("aria-label")).toContain("接口返工");
    expect(group.querySelector("path")?.getAttribute("stroke-dasharray")).toBeNull();
    expect(group.querySelector("path")?.getAttribute("style")).toContain("stroke-dasharray");
    expect(group.textContent).toContain("接口返工");
  });

  it("exports its own edge type and never registers a normal dependency type", () => {
    expect(Object.keys(reworkEdgeTypes)).toEqual(["reworkFeedback"]);
  });
});
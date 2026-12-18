import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DissentResolutionDialog } from "./DissentResolutionDialog";
import {
  buildDissentComment,
  collectDissentQuestions,
  extractOpenQuestions,
  initialDissentChoices,
} from "./dissentResolution";

afterEach(cleanup);

const optionItem =
  "候补递补是否通知学生：方案 Zhx 待用户确认，确认前按“仅状态变化、不通知”交付；方案 Zy 待用户确认，确认前按“自动递补即生效、不设确认时限”交付；方案 Gtt 待用户裁决，确认前递补即生效、不做确认超时回收。";

function renderDialog(questions = collectDissentQuestions([optionItem], "", "Gtt")) {
  const onSupplement = vi.fn().mockResolvedValue(undefined);
  const onClose = vi.fn();
  render(
    <DissentResolutionDialog
      open
      questions={questions}
      onClose={onClose}
      onSupplement={onSupplement}
    />,
  );
  return { onSupplement, onClose };
}

describe("dissent resolution parsing", () => {
  it("extracts the spec's open questions and dedupes them against dissent items", () => {
    const body = [
      "## 还没定的问题",
      "",
      "- 问题 A",
      "- 问题 B：方案 Zhx 仅覆盖手机号",
      "",
      "## 下一节",
      "- 不应收集",
    ].join("\n");
    expect(extractOpenQuestions(body)).toEqual(["问题 A", "问题 B：方案 Zhx 仅覆盖手机号"]);
    const questions = collectDissentQuestions(["问题 A"], body, "Gtt");
    expect(questions.map((question) => question.text)).toEqual([
      "问题 A",
      "问题 B：方案 Zhx 仅覆盖手机号",
    ]);
  });

  it("treats a '无' marker in the open-questions section as no questions", () => {
    const body = "## 还没定的问题\n\n- 无。用户补充意见已逐条处理。\n";
    expect(extractOpenQuestions(body)).toEqual([]);
    expect(collectDissentQuestions([], body, "Gtt")).toEqual([]);
  });

  it("uses a concrete system recommendation when the Leader option is not actionable", () => {
    const [question] = collectDissentQuestions([optionItem], "", "Gtt");
    expect(question.options.map((option) => option.author)).toEqual(["Zhx", "Zy", "Gtt"]);
    expect(question.recommendedIndex).toBeNull();
    expect(question.recommendationLabel).toBe("系统建议");
    expect(question.recommendation).toContain("候补按报名顺序");
  });
});

describe("DissentResolutionDialog", () => {
  it("submits the recommended choices by default", async () => {
    const questions = collectDissentQuestions([optionItem], "", "Gtt");
    const { onSupplement } = renderDialog(questions);

    expect(screen.getByText("系统建议")).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Zhx/ })).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Zy/ })).toBeTruthy();
    expect(screen.getByRole("radio", { name: /Gtt/ })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /提交意见，继续讨论/ }));
    await waitFor(() => expect(onSupplement).toHaveBeenCalledTimes(1));
    expect(onSupplement.mock.calls[0][0]).toContain("候补按报名顺序");
  });

  it("can switch to another Bot option or a custom opinion", async () => {
    const questions = collectDissentQuestions([optionItem], "", "Gtt");
    const { onSupplement } = renderDialog(questions);

    fireEvent.click(screen.getByRole("radio", { name: /Zy/ }));
    fireEvent.click(screen.getByRole("button", { name: /提交意见，继续讨论/ }));
    await waitFor(() => expect(onSupplement).toHaveBeenCalledTimes(1));
    expect(onSupplement.mock.calls[0][0]).toContain("Zy 方案");

    cleanup();
    const custom = renderDialog(questions);
    fireEvent.click(screen.getByRole("radio", { name: /其他/ }));
    fireEvent.change(screen.getByLabelText("问题 1 的其他意见"), {
      target: { value: "按学号脱敏，并把候补确认时限设为 2 小时" },
    });
    fireEvent.click(screen.getByRole("button", { name: /提交意见，继续讨论/ }));
    await waitFor(() => expect(custom.onSupplement).toHaveBeenCalledTimes(1));
    expect(custom.onSupplement.mock.calls[0][0]).toContain("按学号脱敏");
  });

  it("walks one question at a time and keeps the selected answers", async () => {
    const privacy =
      "隐私字段范围：方案 Zy 待用户确认除手机号外是否还有其他字段需脱敏（如学号），不解决则仅覆盖手机号。";
    const questions = collectDissentQuestions([optionItem, privacy], "", "Gtt");
    const { onSupplement } = renderDialog(questions);

    expect(screen.getByText("问题 1 / 2")).toBeTruthy();
    expect(screen.queryByText(/隐私字段范围/)).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: /Zy/ }));
    fireEvent.click(screen.getByRole("button", { name: "下一步" }));

    expect(screen.getByText("问题 2 / 2")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 3, name: /隐私字段范围/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "上一步" }));
    expect(screen.getByText("问题 1 / 2")).toBeTruthy();
    expect(
      screen.getByRole("radio", { name: /Zy/ }).getAttribute("aria-checked"),
    ).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "下一步" }));
    fireEvent.click(screen.getByRole("button", { name: /提交意见，继续讨论/ }));
    await waitFor(() => expect(onSupplement).toHaveBeenCalledTimes(1));
    const comment = onSupplement.mock.calls[0][0];
    expect(comment).toContain("Zy 方案");
    expect(comment).toContain("手机号和学号");
  });

  it("blocks submission when the generated comment exceeds the supplement limit", () => {
    const questions = collectDissentQuestions([optionItem], "", "Gtt");
    const choices = initialDissentChoices(questions);
    choices[0] = { kind: "other", text: "长".repeat(2100) };
    expect(buildDissentComment(questions, choices).length).toBeGreaterThan(2000);

    renderDialog(questions);
    fireEvent.click(screen.getByRole("radio", { name: /其他/ }));
    fireEvent.change(screen.getByLabelText("问题 1 的其他意见"), {
      target: { value: "长".repeat(2100) },
    });
    expect(
      (screen.getByRole("button", { name: /提交意见，继续讨论/ }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(screen.getByText(/请精简自定义意见/)).toBeTruthy();
  });
});
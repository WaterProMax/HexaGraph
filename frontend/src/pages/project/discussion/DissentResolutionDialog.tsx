import { useEffect, useState } from "react";
import {
  buildDissentComment,
  initialDissentChoices,
  MAX_DISSENT_COMMENT,
  type DissentChoice,
  type DissentChoices,
  type DissentQuestion,
} from "./dissentResolution";

export type DissentResolutionDialogProps = {
  open: boolean;
  questions: DissentQuestion[];
  onClose: () => void;
  onSupplement: (comment: string) => Promise<void>;
};

function questionsKey(questions: DissentQuestion[]): string {
  return questions.map((question) => question.text).join("\u0000");
}

export function DissentResolutionDialog({
  open,
  questions,
  onClose,
  onSupplement,
}: DissentResolutionDialogProps) {
  const [step, setStep] = useState(0);
  const [choices, setChoices] = useState<DissentChoices>(() =>
    initialDissentChoices(questions),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const key = questionsKey(questions);

  useEffect(() => {
    if (!open) return;
    setStep(0);
    setChoices(initialDissentChoices(questions));
    setBusy(false);
    setError("");
  }, [open, key]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onClose]);

  if (!open || questions.length === 0) return null;

  const index = Math.min(step, questions.length - 1);
  const question = questions[index];
  const choice = choices[index] ?? { kind: "recommended" };
  const isLast = index === questions.length - 1;
  const comment = buildDissentComment(questions, choices);
  const tooLong = comment.length > MAX_DISSENT_COMMENT;
  const progress = ((index + 1) / questions.length) * 100;
  const alternatives = question.options
    .map((option, optionIndex) => ({ option, optionIndex }))
    .filter(({ optionIndex }) => optionIndex !== question.recommendedIndex);

  const choose = (choiceValue: DissentChoice) => {
    setChoices((current) => ({ ...current, [index]: choiceValue }));
  };

  async function submit() {
    if (busy || tooLong) return;
    setBusy(true);
    setError("");
    try {
      await onSupplement(comment);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : "提交失败，请稍后重试");
    } finally {
      setBusy(false);
    }
  }

  const goNext = () => {
    if (isLast) {
      void submit();
      return;
    }
    setStep(index + 1);
  };

  return (
    <div
      className="disc-dialog-mask"
      data-testid="disc-dissent-mask"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        className="disc-dialog disc-dissent-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="disc-dissent-title"
        data-testid="disc-dissent-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="disc-dialog-head disc-dissent-head">
          <div>
            <h2 id="disc-dissent-title">逐条确认问题</h2>
            <p className="disc-dialog-text">
              共 {questions.length} 条。选择一项或写自己的处理意见，确认后继续下一条。
            </p>
          </div>
          <button
            type="button"
            className="disc-dialog-close"
            aria-label="关闭"
            disabled={busy}
            onClick={onClose}
          >
            ×
          </button>
        </header>

        <div className="disc-dissent-progress" aria-label={`第 ${index + 1} 条，共 ${questions.length} 条`}>
          <div className="disc-dissent-progress-track">
            <span className="disc-dissent-progress-bar" style={{ width: `${progress}%` }} />
          </div>
          <div className="disc-dissent-progress-meta">
            <span>问题 {index + 1} / {questions.length}</span>
            <span>{Math.round(progress)}%</span>
          </div>
          <div className="disc-dissent-steps">
            {questions.map((_, questionIndex) => (
              <button
                key={questionIndex}
                type="button"
                className={`disc-dissent-step ${
                  questionIndex === index ? "is-current" : questionIndex < index ? "is-done" : ""
                }`}
                aria-label={`跳到问题 ${questionIndex + 1}`}
                aria-current={questionIndex === index ? "step" : undefined}
                disabled={busy}
                onClick={() => setStep(questionIndex)}
              />
            ))}
          </div>
        </div>

        <section className="disc-dissent-question-panel" aria-labelledby="disc-dissent-question-title">
          <div className="disc-dissent-question-head">
            <span className="disc-dissent-index">问题 {index + 1}</span>
            <span className="disc-dissent-question-hint">
              {isLast ? "已预选推荐方案，可直接提交" : "已预选推荐方案，可直接下一步"}
            </span>
          </div>
          <h3 id="disc-dissent-question-title" className="disc-dissent-question">
            {question.text}
          </h3>

          <div
            className="disc-dissent-options"
            role="radiogroup"
            aria-label={`问题 ${index + 1} 的处理意见`}
          >
            <button
              type="button"
              role="radio"
              aria-checked={choice.kind === "recommended"}
              className={`disc-dissent-option ${choice.kind === "recommended" ? "is-selected" : ""}`}
              onClick={() => choose({ kind: "recommended" })}
            >
              <span className="disc-dissent-radio" aria-hidden />
              <span className="disc-dissent-option-body">
                <span className="disc-dissent-option-head">
                  <span className="disc-dissent-badge is-recommended">推荐</span>
                  <span className="disc-dissent-option-label">{question.recommendationLabel}</span>
                </span>
                <span className="disc-dissent-option-text">{question.recommendation}</span>
              </span>
            </button>

            {alternatives.map(({ option, optionIndex }) => (
              <button
                key={`${option.author}-${optionIndex}`}
                type="button"
                role="radio"
                aria-checked={choice.kind === "option" && choice.index === optionIndex}
                className={`disc-dissent-option ${
                  choice.kind === "option" && choice.index === optionIndex ? "is-selected" : ""
                }`}
                onClick={() => choose({ kind: "option", index: optionIndex })}
              >
                <span className="disc-dissent-radio" aria-hidden />
                <span className="disc-dissent-option-body">
                  <span className="disc-dissent-option-head">
                    <span className="disc-dissent-badge">{option.author}</span>
                  </span>
                  <span className="disc-dissent-option-text">{option.text}</span>
                </span>
              </button>
            ))}

            <button
              type="button"
              role="radio"
              aria-checked={choice.kind === "other"}
              className={`disc-dissent-option ${choice.kind === "other" ? "is-selected" : ""}`}
              onClick={() =>
                choose({
                  kind: "other",
                  text: choice.kind === "other" ? choice.text : "",
                })
              }
            >
              <span className="disc-dissent-radio" aria-hidden />
              <span className="disc-dissent-option-body">
                <span className="disc-dissent-option-head">
                  <span className="disc-dissent-badge">其他</span>
                </span>
                <span className="disc-dissent-option-text">自己补充处理意见</span>
              </span>
            </button>
          </div>

          {choice.kind === "other" && (
            <textarea
              className="disc-dissent-other-input"
              aria-label={`问题 ${index + 1} 的其他意见`}
              rows={4}
              autoFocus
              value={choice.text}
              placeholder="写下你希望团队采用的处理方式…"
              onChange={(event) => choose({ kind: "other", text: event.target.value })}
            />
          )}
        </section>

        {isLast ? (
          <details className="disc-dissent-preview">
            <summary>
              查看将提交的意见（{comment.length} / {MAX_DISSENT_COMMENT} 字）
            </summary>
            <pre>{comment}</pre>
          </details>
        ) : (
          <p className={`disc-dissent-count ${tooLong ? "is-over" : ""}`}>
            已生成 {comment.length} / {MAX_DISSENT_COMMENT} 字
          </p>
        )}

        {tooLong && (
          <p className="disc-dissent-count is-over" role="alert">
            意见超过 {MAX_DISSENT_COMMENT} 字，请精简自定义意见后再提交。
          </p>
        )}

        {error && (
          <p className="disc-dialog-error" role="alert">
            {error}
          </p>
        )}

        <footer className="disc-dialog-actions disc-dissent-footer">
          <button type="button" className="disc-button-secondary" disabled={busy} onClick={onClose}>
            取消
          </button>
          <span className="disc-dissent-actions-gap" />
          {index > 0 && (
            <button
              type="button"
              className="disc-button-secondary"
              disabled={busy}
              onClick={() => setStep(index - 1)}
            >
              上一步
            </button>
          )}
          <button
            type="button"
            className="disc-button-primary"
            disabled={busy || tooLong}
            onClick={goNext}
          >
            {busy ? "提交中…" : isLast ? "提交意见，继续讨论" : "下一步"}
          </button>
        </footer>
      </div>
    </div>
  );
}

export default DissentResolutionDialog;
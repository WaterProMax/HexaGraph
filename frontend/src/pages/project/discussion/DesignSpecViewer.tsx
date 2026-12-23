import { useEffect, useState } from "react";
import { api } from "../../../api/client";

export type DesignSpecViewerProps = {
  open: boolean;
  onClose: () => void;
  /** Run whose artifacts.design is shown; empty means there is no design run yet. */
  runId: string;
  /** Optional current generation state; only `running` auto-polls empty snapshots. */
  status?: string;
};

function loadErrorText(err: unknown): string {
  const message = (err as { message?: unknown } | null)?.message;
  return typeof message === "string" && message.trim() ? message : "操作失败，请稍后重试";
}

function joinList(value: unknown): string {
  if (!Array.isArray(value)) return "";
  return value.filter((item) => typeof item === "string" || typeof item === "number").join("、");
}

export function hasDesignContent(artifacts: any): boolean {
  const design = artifacts?.design;
  return Boolean(
    design && (
      (Array.isArray(design.chapters) && design.chapters.length > 0) ||
      (Array.isArray(design.modules) && design.modules.length > 0) ||
      (Array.isArray(design.interfaces) && design.interfaces.length > 0) ||
      (Array.isArray(design.data) && design.data.length > 0) ||
      (Array.isArray(design.decisions) && design.decisions.length > 0) ||
      (Array.isArray(design.contingencies) && design.contingencies.length > 0) ||
      design.appendix
    )
  );
}

/** DataField（后端 schemas/common.py）的可读摘要：name: type（可选）— description。 */
function fieldText(field: any): string {
  if (!field || typeof field.name !== "string") return "";
  const optional = field.required === false ? "（可选）" : "";
  const description = typeof field.description === "string" && field.description ? ` — ${field.description}` : "";
  return `${field.name}: ${field.type ?? "string"}${optional}${description}`;
}

function moduleMeta(module: any): string[] {
  const rows: string[] = [];
  const sources = joinList(module?.sources);
  const provides = joinList(module?.provides);
  const dependsOn = joinList(module?.depends_on);
  const data = joinList(module?.data);
  if (sources) rows.push(`来源：${sources}`);
  if (provides) rows.push(`提供：${provides}`);
  if (dependsOn) rows.push(`依赖：${dependsOn}`);
  if (data) rows.push(`数据：${data}`);
  return rows;
}

/**
 * data/decisions/contingencies 是对象数组：只渲染标量与字符串数组键值，
 * 未知 key 保留原名、不猜中文含义；嵌套对象省略，不整段 JSON 糊弹窗。
 */
function ObjectItem({ item }: { item: Record<string, any> }) {
  const entries = Object.entries(item ?? {});
  const code = typeof item?.code === "string" ? item.code : "";
  const title = typeof item?.title === "string" ? item.title : typeof item?.text === "string" ? item.text : "";
  const rest = entries.filter(
    ([key, value]) =>
      key !== "code" && key !== "title" && key !== "text" &&
      (typeof value === "string" || typeof value === "number" || typeof value === "boolean"),
  );
  const lists = entries.filter(
    ([, value]) => Array.isArray(value) && value.every((part) => typeof part === "string" || typeof part === "number"),
  );
  if (!code && !title && rest.length === 0 && lists.length === 0) return null;
  return (
    <li>
      {(code || title) && (
        <p>
          {code && <span className="mono">{code}</span>} {title && <strong>{title}</strong>}
        </p>
      )}
      {rest.length > 0 && (
        <p className="disc-design-meta">{rest.map(([key, value]) => `${key}：${String(value)}`).join(" · ")}</p>
      )}
      {lists.map(([key, value]) => (
        <p key={key} className="disc-design-meta">{key}：{(value as Array<string | number>).join("、")}</p>
      ))}
    </li>
  );
}

/** 设计规格正文：章节、模块、接口、数据、决策、预案、附录、评审。不含架构图画布。 */
export function DesignSpecDocument({ design, reviews = [] }: { design: any; reviews?: any[] }) {
  const chapters: string[] = Array.isArray(design?.chapters) ? design.chapters : [];
  const modules: any[] = Array.isArray(design?.modules) ? design.modules : [];
  const interfaces: any[] = Array.isArray(design?.interfaces) ? design.interfaces : [];
  const dataRows: any[] = Array.isArray(design?.data) ? design.data : [];
  const decisions: any[] = Array.isArray(design?.decisions) ? design.decisions : [];
  const contingencies: any[] = Array.isArray(design?.contingencies) ? design.contingencies : [];
  const appendix = typeof design?.appendix === "string" ? design.appendix : "";
  return (
    <div data-testid="design-spec-document">
      {chapters.length > 0 && (
        <section>
          <h3>章节</h3>
          <ol>
            {chapters.map((chapter) => <li key={chapter}>{chapter}</li>)}
          </ol>
        </section>
      )}
      {modules.length > 0 && (
        <section>
          <h3>模块</h3>
          <ul aria-label="设计模块">
            {modules.map((module) => (
              <li key={module.code}>
                <p>
                  <span className="mono">{module.code}</span> <strong>{module.name}</strong>
                </p>
                {module.responsibility && <p>{module.responsibility}</p>}
                {moduleMeta(module).map((row) => (
                  <p key={row} className="disc-design-meta">{row}</p>
                ))}
              </li>
            ))}
          </ul>
        </section>
      )}
      {interfaces.length > 0 && (
        <section>
          <h3>接口</h3>
          <ul aria-label="设计接口">
            {interfaces.map((item) => {
              const inputs = Array.isArray(item.inputs) ? item.inputs.map(fieldText).filter(Boolean) : [];
              const outputs = Array.isArray(item.outputs) ? item.outputs.map(fieldText).filter(Boolean) : [];
              const errors = joinList(item.errors);
              return (
                <li key={item.code}>
                  <p>
                    <span className="mono">{item.code}</span> {item.provider} → {joinList(item.consumers)}
                  </p>
                  {inputs.length > 0 && <p className="disc-design-meta">输入：{inputs.join("；")}</p>}
                  {outputs.length > 0 && <p className="disc-design-meta">输出：{outputs.join("；")}</p>}
                  {errors && <p className="disc-design-meta">错误：{errors}</p>}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {dataRows.length > 0 && (
        <section>
          <h3>数据</h3>
          <ul>
            {dataRows.map((item, index) => <ObjectItem key={item?.code ?? index} item={item} />)}
          </ul>
        </section>
      )}
      {decisions.length > 0 && (
        <section>
          <h3>决策</h3>
          <ul>
            {decisions.map((item, index) => <ObjectItem key={item?.code ?? index} item={item} />)}
          </ul>
        </section>
      )}
      {contingencies.length > 0 && (
        <section>
          <h3>预案</h3>
          <ul>
            {contingencies.map((item, index) => <ObjectItem key={item?.code ?? index} item={item} />)}
          </ul>
        </section>
      )}
      {appendix && (
        <section>
          <details className="reading-details design-appendix">
            <summary>附录</summary>
            <p className="design-appendix-text">{appendix}</p>
          </details>
        </section>
      )}
      {reviews.length > 0 && (
        <section>
          <h3>评审</h3>
          <p className="disc-design-meta">
            {reviews.map((sheet) => `${sheet.reviewer} ${sheet.score} 分`).join(" / ")}
          </p>
        </section>
      )}
    </div>
  );
}

/**
 * 讨论页「查看设计规格」弹窗：与 SpecViewer 相同的本页遮罩对话框，
 * 只读渲染 GET /runs/{id}/artifacts 里已存储的 design（+ design_reviews）。
 * 注意 GET /runs/{id} 的 run 视图不含 artifacts，设计正文必须走 artifacts 端点。
 * 不渲染需求规格，不放架构图画布，不触发 design/plan 生成。
 */
export function DesignSpecViewer({ open, onClose, runId, status }: DesignSpecViewerProps) {
  const [artifacts, setArtifacts] = useState<any | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    // 先清空再进入 loading，避免把「artifacts 未到」误判成「未写入快照」。
    setArtifacts(null);
    setError("");
    if (!runId) {
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    api.artifacts(runId)
      .then((result) => {
        if (active) {
          setArtifacts(result ?? {});
          setLoading(false);
        }
      })
      .catch((err) => {
        if (active) {
          setError(loadErrorText(err));
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, [open, runId, attempt]);

  const emptyRunningSnapshot = Boolean(
    open && runId && !loading && !error && artifacts && !hasDesignContent(artifacts)
  );
  useEffect(() => {
    if (!emptyRunningSnapshot || status !== "running") return;
    const timer = setTimeout(() => setAttempt((value) => value + 1), 2000);
    return () => clearTimeout(timer);
  }, [emptyRunningSnapshot, status]);

  if (!open) return null;

  // artifacts 端点返回体本身就是 artifacts 字典（不是 { artifacts: … } 包裹）。
  const design = artifacts?.design;
  const reviews: any[] = Array.isArray(artifacts?.design_reviews) ? artifacts.design_reviews : [];
  const hasContent = hasDesignContent(artifacts);

  return (
    <div
      className="disc-dialog-mask"
      data-testid="disc-design-spec-mask"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="disc-dialog disc-spec-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="disc-design-spec-title"
        data-testid="disc-design-spec-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="disc-dialog-head">
          <h2 id="disc-design-spec-title">设计规格</h2>
          <button type="button" className="disc-dialog-close" aria-label="关闭" onClick={onClose}>
            ×
          </button>
        </header>
        <div className="disc-dialog-body">
          {!runId && (
            <p role="status">还没有设计运行：需求规格批准后，架构师才会拆解设计规格。</p>
          )}
          {runId && loading && <p role="status">正在加载设计规格…</p>}
          {runId && error && (
            <div className="disc-plan-result">
              <p role="alert" className="disc-view-error">{error}</p>
              <button type="button" className="disc-button-secondary" onClick={() => setAttempt((previous) => previous + 1)}>
                重试
              </button>
            </div>
          )}
          {runId && !loading && !error && artifacts && !hasContent && (
            <div className="disc-plan-result">
              <p role="status">设计规格尚未生成或未写入快照。</p>
              <button type="button" className="disc-button-secondary" onClick={() => setAttempt((value) => value + 1)}>
                刷新快照
              </button>
            </div>
          )}
          {hasContent && <DesignSpecDocument design={design} reviews={reviews} />}
        </div>
      </div>
    </div>
  );
}

export default DesignSpecViewer;

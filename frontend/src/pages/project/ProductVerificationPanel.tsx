import { Button, Input, Tag } from "antd";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

const LABEL: Record<string, string> = {
  passed: "通过", failed: "失败", unrun: "未运行", unverified: "未验证", unrun_pending: "未运行",
};

function statusText(value: string | undefined) {
  return LABEL[value || "unrun"] || value || "未运行";
}

export function ProductVerificationPanel({ runId }: { runId: string }) {
  const [data, setData] = useState<any>(null);
  const [suitePath, setSuitePath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    if (typeof api.productVerification !== "function") return undefined;
    api.productVerification(runId).then((value) => { if (!cancelled) setData(value); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [runId]);

  async function verify() {
    if (busy) return;
    if (typeof api.verifyProduct !== "function") { setError("当前客户端未提供产品验收接口"); return; }
    if (!suitePath.trim()) { setError("请填写 Bot 工作区之外的外部浏览器验收套件路径"); return; }
    setBusy(true); setError("");
    try {
      const value = await api.verifyProduct(runId, {
        suite_path: suitePath.trim(), confirm_browser_verification: true,
      });
      setData(value);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "产品验收失败");
    } finally { setBusy(false); }
  }

  const checks = data?.checks || {};
  const canStart = checks.build === "passed" && checks.start === "passed" && checks.probe === "passed";
  const business = checks.business === "passed" && ["passed", "unverified"].includes(checks.persistence);
  const evidence = checks.evidence === "passed" && checks.cleanup === "passed";
  return (
    <section className="notice product-verification-panel" aria-label="产品真实验收" data-testid="product-verification">
      <strong>产品真实验收与交付状态</strong>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "8px 0" }}>
        <Tag color={canStart ? "green" : "default"}>能启动：{statusText(canStart ? "passed" : checks.start || "unrun")}</Tag>
        <Tag color={business ? "green" : checks.business === "failed" ? "red" : "default"}>业务已验证：{statusText(checks.business === "passed" ? "passed" : checks.business)}</Tag>
        <Tag color={evidence ? "green" : checks.evidence === "failed" ? "red" : "default"}>证据完整：{statusText(checks.evidence)}</Tag>
        <Tag color={data?.status === "passed" ? "blue" : "default"}>已签收：{statusText(data?.status === "passed" ? "passed" : "unrun")}</Tag>
      </div>
      <dl style={{ display: "grid", gridTemplateColumns: "max-content 1fr", gap: "4px 12px" }}>
        <dt>业务断言</dt><dd>{statusText(checks.business)}</dd>
        <dt>重启持久化</dt><dd>{statusText(checks.persistence)}</dd>
        <dt>进程清理</dt><dd>{statusText(checks.cleanup)}</dd>
        <dt>证据归档</dt><dd>{data?.round_dir || "尚无"}</dd>
      </dl>
      {data?.errors?.length > 0 && <div role="alert" style={{ color: "#a52c3b" }}>{data.errors.join("；")}</div>}
      {error && <div role="alert" style={{ color: "#a52c3b" }}>{error}</div>}
      <label style={{ display: "block", marginTop: 8 }}>
        外部浏览器验收套件路径
        <Input aria-label="外部浏览器验收套件路径" value={suitePath} disabled={busy}
          placeholder="例如 /path/outside/repo/todo.browser.json"
          onChange={(event) => setSuitePath(event.target.value)} />
      </label>
      <Button type="primary" loading={busy} disabled={busy} onClick={() => void verify()} style={{ marginTop: 8 }}>
        在隔离副本上运行真实浏览器验收
      </Button>
    </section>
  );
}

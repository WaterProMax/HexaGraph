import { Button, Collapse, message } from "antd";
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { PermissionRequestItem } from "../../api/types";

type Decision = "allow_once" | "allow_run" | "deny";

export function PermissionRequests({ runId }: { runId: string }) {
  const [items, setItems] = useState<PermissionRequestItem[]>([]);
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    if (!runId) {
      setItems([]);
      return;
    }
    try {
      const body = await api.runPermissions(runId);
      setItems(Array.isArray(body?.items) ? body.items : []);
    } catch {
      setItems([]);
    }
  }, [runId]);

  useEffect(() => {
    setItems([]);
    setBusy("");
    void refresh();
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function decide(item: PermissionRequestItem, decision: Decision) {
    setBusy(item.id);
    try {
      await api.resolvePermission(runId, item.id, decision);
      await refresh();
    } catch (err) {
      message.error(err instanceof Error ? err.message : "处理批准失败");
    } finally {
      setBusy("");
    }
  }

  if (!runId || items.length === 0) return null;
  return (
    <div data-testid="permission-requests" style={{ display: "grid", gap: 8, margin: "8px 0 12px" }}>
      {items.map((item) => (
        <section key={item.id} className="glass-panel" style={{ padding: 12 }} data-testid={`permission-${item.id}`}>
          <strong>Agent 想要：{item.summary}</strong>
          <div className="muted">任务 {item.task_code}</div>
          <Collapse
            items={[{ key: "cmd", label: "查看具体命令", children: <code>{item.argv_display}</code> }]}
          />
          <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
            <Button size="small" disabled={busy === item.id} onClick={() => void decide(item, "allow_once")}>允许这一次</Button>
            <Button size="small" disabled={busy === item.id} onClick={() => void decide(item, "allow_run")}>本次运行允许此命令</Button>
            <Button size="small" danger disabled={busy === item.id} onClick={() => void decide(item, "deny")}>拒绝</Button>
          </div>
        </section>
      ))}
    </div>
  );
}

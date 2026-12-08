import { Modal, Segmented, message } from "antd";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { AutonomyMode } from "../../api/types";

const COPY: Record<AutonomyMode, string> = {
  confirm: "安装依赖、下载外部程序、直接运行脚本文件前先问你。测试命令和 package.json 里已有的脚本会直接运行。",
  full: "安装依赖、下载外部程序、直接运行脚本文件不再询问。测试和脚本内部的代码两种档位都不检查。",
};

export function AutonomySwitch({ projectId }: { projectId: string }) {
  const [mode, setMode] = useState<AutonomyMode>("confirm");

  useEffect(() => {
    if (!projectId) return;
    let alive = true;
    void api.projectAutonomy(projectId).then((body) => {
      if (alive && (body?.mode === "confirm" || body?.mode === "full")) setMode(body.mode);
    }).catch(() => {
      if (alive) message.error("读取权限模式失败");
    });
    return () => {
      alive = false;
    };
  }, [projectId]);

  async function apply(next: AutonomyMode, confirmFull = false) {
    const previous = mode;
    setMode(next);
    try {
      await api.setProjectAutonomy(projectId, next, confirmFull);
    } catch (err) {
      setMode(previous);
      message.error(err instanceof Error ? err.message : "切换权限模式失败");
    }
  }

  function choose(next: AutonomyMode) {
    if (next === mode) return;
    if (next === "full") {
      Modal.confirm({
        title: "开启完全权限？",
        content: "Agent 将可以自动安装依赖、下载外部程序，并直接运行脚本文件。这些操作会在你的电脑上以你的用户权限执行。命令行上的删除文件和系统命令仍然会被拒绝。测试和项目脚本内部的代码不受这只开关约束。",
        okText: "确认开启",
        cancelText: "取消",
        onOk: () => apply("full", true),
      });
      return;
    }
    void apply("confirm");
  }

  if (!projectId) return null;
  return (
    <section className="autonomy-switch" data-testid="autonomy-switch" style={{ margin: "8px 0 12px" }}>
      <Segmented
        value={mode}
        options={[
          { label: "重要步骤询问", value: "confirm" },
          { label: "完全权限", value: "full" },
        ]}
        onChange={(value) => choose(value as AutonomyMode)}
      />
      <div className="muted" style={{ marginTop: 6 }}>{COPY[mode]}</div>
    </section>
  );
}

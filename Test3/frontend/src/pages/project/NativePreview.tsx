import { Alert, Button, Typography } from "antd";
import { useState } from "react";
import { api } from "../../api/client";
import type { LocalRunStatus } from "../../api/types";

export function NativePreview({ delivery, projectId }: { delivery: NonNullable<LocalRunStatus["delivery"]>; projectId: string }) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  async function open() {
    setBusy(true); setNotice(""); setError("");
    try { setNotice((await api.openWechat(projectId)).message); }
    catch (e) { setError(e instanceof Error ? e.message : "打开失败，请检查开发者工具。"); }
    finally { setBusy(false); }
  }
  const mini = delivery.kind === "wechat";
  const missing = delivery.issues.length > 0;
  return <Alert type={missing ? "warning" : "info"} showIcon
    message={missing ? "交付入口需要修复" : mini ? "微信小程序 · 待开发者工具预览" : "桌面应用 · 请在本地运行"}
    description={missing ? delivery.issues.join("；") : mini ? <>
      已识别 {delivery.pages?.length} 个页面。点击下方按钮可直接打开项目，首次使用可能需要登录。
      <Typography.Paragraph copyable style={{ overflowWrap: "anywhere" }}>{delivery.root}</Typography.Paragraph>
      <Button type="primary" loading={busy} onClick={() => void open()}>用微信开发者工具打开</Button>
      {delivery.tool_available === false && <p>暂未找到开发者工具。请先
        <a href="https://developers.weixin.qq.com/miniprogram/dev/devtools/download.html" target="_blank" rel="noreferrer">下载安装</a>
        后重试。自定义安装位置可通过后端环境变量 TEST3_WECHAT_CLI 指向 cli.bat。</p>}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      <details><summary>无法直接打开？</summary>在微信开发者工具中检查「设置 → 安全设置 → 服务端口」，也可以选择「小程序 → 导入」并粘贴上面的路径。</details>
    </> : "请通过项目的桌面启动入口打开，工作台不提供网页预览。"} />;
}

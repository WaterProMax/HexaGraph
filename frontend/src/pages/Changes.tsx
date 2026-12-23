import { Card } from "antd";
import { Link, useParams } from "react-router-dom";
export default function Changes() {
  const { id } = useParams();
  return <Card title="变更与反馈">
    <p>在工作台的「执行」页查看反馈、修订计划与审批进度。</p>
    <Link className="chip" to={`/workstation/${id}?view=exec`}>前往执行页</Link>
    <details className="reading-details document-source">
      <summary>接口信息</summary>
      <p className="muted">提交变更单：<code>/api/runs/:id/crs</code>；导入反馈：<code>/feedback/import</code>。</p>
    </details>
  </Card>;
}

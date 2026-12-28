# 记账小程序验收自测清单与时延 / 容量实测记录

> 适用范围：M1 记账小程序（离线本地存储、极速记账、月度概览、查找、编辑删除、导出恢复）。
> 本文档为单文件交付物，包含三部分：
> 1. 功能验收条目（F-01、F-03、F-04、F-05、F-06、F-07、F-08、F-09、F-10）与对应自动化测试文件路径；
> 2. 兼容性与真机自测项（N-07 等）；
> 3. 时延与容量实测记录表格（冷启动到键盘可输入、保存反馈、2000 条 / 1 万条数据量）。
>
> **状态口径**：自动化测试项以 `node --test` 实跑结果为准；真机与时延 / 容量项凡未在真机或目标数据量下实测的，一律标注「待实测」，**不得写成已达成**。

---

## 一、自动化测试执行方式

```bash
# 全量自动化测试（仓库根目录）
npm test

# 单文件执行（示例）
node --test tests/e2e/flow-record.test.js
```

测试栈：`node:test` + `node:assert`，无第三方依赖，不发起任何网络请求（存储走 `src/storage/adapter.js` 在 Node 下的进程内回退实现）。

---

## 二、功能验收条目（F-01 至 F-10 逐条）

### F-01 极速记账主链路（打开面板 → 输入金额 → 选分类 → 保存 → 列表可见）

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 主链路落库 | 空存储上输入 35 元、选「餐饮」、保存后存储新增一笔 3500 分支出，日期为今天，分类为餐饮 | `tests/e2e/flow-record.test.js` | 自动化通过 |
| 列表首条展示 | 列表首条为该笔，金额文本 `−35.00`、分类名「餐饮」、日期为今天 | `tests/e2e/flow-record.test.js` | 自动化通过 |
| 点击次数 | 除金额输入外点击恰好 2 次（选分类 1 次 + 保存 1 次） | `tests/e2e/flow-record.test.js`、`tests/panel.quickadd.test.js` | 自动化通过 |
| 保存后连续录入 | 保存后金额 / 分类重置、键盘重新聚焦，可继续录入且不重复写入 | `tests/e2e/flow-record.test.js`、`tests/panel.quickadd.test.js` | 自动化通过 |
| 保存组装与校验 | 未选分类 / 非法金额 / 非法日期 / 未来日期 / 备注超长均不写入并返回对应错误码 | `tests/save.test.js` | 自动化通过 |
| 面板真实链路集成 | 页面实例 → save.js → 真实存储，落库内容正确 | `tests/panel.integration.test.js` | 自动化通过 |

### F-03 日期补记（改日期后归入对应月份）

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 改到上月 15 日 | 只计入上月列表与上月支出合计，本月合计不含该笔 | `tests/e2e/flow-date.test.js` | 自动化通过 |
| 改到本月更早某日 | 计入本月合计且只出现一次，列表日期为新日期 | `tests/e2e/flow-date.test.js` | 自动化通过 |
| 面板改日期落库 | 改日期为上月 15 日保存后，记录只进上月集合 | `tests/panel.integration.test.js` | 自动化通过 |
| 日期迁移归属 | 2025-03-20 → 2025-02-15 后按新月份命中、原月份不再命中，编号不变、总数不增加 | `tests/detail_date_move.test.js` | 自动化通过 |

### F-04 支出 / 收入 / 结余

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 三项合计正确 | 5 笔支出 + 1 笔收入时，支出合计 = 5 笔之和、收入合计 = 该笔收入、结余 = 两者之差 | `tests/summary_overview_acceptance.test.js`、`tests/e2e/flow-overview.test.js` | 自动化通过 |
| 结余为负 | 支出大于收入时结余为负且仍等于两者之差 | `tests/summary_overview_acceptance.test.js` | 自动化通过 |
| 跨月隔离 | 上月 / 下月 / 跨年记录不计入本月合计 | `tests/summary_overview_acceptance.test.js`、`tests/e2e/flow-overview.test.js` | 自动化通过 |
| 空月份 | 三项合计均为 0，分类明细为空数组 | `tests/summary_overview_acceptance.test.js` | 自动化通过 |
| 收入记录独立 | 切换为收入后保存，收入记录与支出记录互不混入 | `tests/panel.integration.test.js` | 自动化通过 |

### F-05 分类占比

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 分类金额之和 | 各分类金额之和精确等于支出合计（分整数，无浮点误差） | `tests/e2e/flow-overview.test.js`、`tests/summary_perf.test.js` | 自动化通过 |
| 百分比为整数 | 各分类百分比为整数，三项之和落在 99–101 | `tests/e2e/flow-overview.test.js`、`tests/detail_delete_sync.test.js` | 自动化通过 |
| 分位精度 | 0.10 元 + 0.20 元 = 0.30 元，无浮点误差 | `tests/e2e/flow-overview.test.js`、`tests/summary_overview_acceptance.test.js` | 自动化通过 |
| 存储对接层一致 | `overviewFromStorage` 读取真实存储的结果与直接调用 C5 完全一致 | `tests/e2e/flow-overview.test.js` | 自动化通过 |

### F-06 查找（月份切换 / 分类筛选 / 关键词）

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 月份切换 | 月份清单严格倒序；每月结果全部属于该月并按日期倒序 | `tests/e2e/flow-search.test.js`、`tests/list/filter-month.test.js` | 自动化通过 |
| 分类筛选 | 结果全部属于该分类，与源数据期望集合逐条一致 | `tests/e2e/flow-search.test.js`、`tests/list/filter-category.test.js` | 自动化通过 |
| 关键词「咖啡」 | 返回全部且仅匹配的记录，与源数据期望集合逐条一致 | `tests/e2e/flow-search.test.js`、`tests/list/search-keyword.test.js`、`tests/list/keyword-1000.test.js` | 自动化通过 |
| 组合查询 | 关键词 + 月份 / 关键词 + 分类 / 三条件交集均精确 | `tests/e2e/flow-search.test.js`、`tests/list/query-combined.test.js` | 自动化通过 |
| 操作次数与耗时 | 不超过 5 次操作、60 秒内得到全部且仅匹配的记录 | `tests/e2e/flow-search.test.js`、`tests/list/keyword-1000.test.js` | 自动化通过 |
| 查询边界 | 空数据 / 空条件 / 无命中 / 非法月份均返回数组且不抛错 | `tests/list/query-perf.test.js` | 自动化通过 |

### F-07 编辑与删除（详情修改后列表 / 搜索 / 汇总同步）

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 改金额同步 | 金额改为原值 + 10 元后，记录显示值、本月支出合计、分类占比同时更新 | `tests/e2e/flow-edit-delete.test.js`、`tests/detail_edit_sync.test.js` | 自动化通过 |
| 改日期同步 | 日期改到另一月份后，原月份合计扣除、新月份合计计入 | `tests/e2e/flow-edit-delete.test.js`、`tests/detail_date_move.test.js` | 自动化通过 |
| 删除同步 | 删除后列表、关键词搜索结果、月度汇总同时消失 | `tests/e2e/flow-edit-delete.test.js`、`tests/detail_delete_sync.test.js` | 自动化通过 |
| 字段修改校验 | 非法金额 / 超长备注 / 分类不属于类型均不写存储；不存在编号返回 `record_not_found` | `tests/detail_save.test.js` | 自动化通过 |
| 删除失败不变更 | 删除不存在编号时列表 / 搜索 / 汇总均保持不变 | `tests/detail_delete_sync.test.js` | 自动化通过 |

### F-08 备注

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 50 字备注完整保存 | 恰好 50 字（含中文与 emoji，按码点计数）完整落库，不被截断 | `tests/panel.integration.test.js`、`tests/save.test.js` | 自动化通过 |
| 超长拒绝 | 51 字返回 `note_too_long` 且不写入 | `tests/save.test.js`、`tests/detail_save.test.js` | 自动化通过 |
| 空备注合法 | 空备注可保存，列表展示为空串 | `tests/save.test.js`、`tests/list/row-view.test.js` | 自动化通过 |
| 备注关键字可检索 | 备注内容可被关键词查询命中 | `tests/panel.integration.test.js`、`tests/list/search-keyword.test.js` | 自动化通过 |

### F-09 异常退出不丢数据（离线本地持久化）

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 强制结束后重开 | 保存后立即强制结束进程，重开后条数与各笔金额、日期、分类、备注完全一致 | `tests/e2e/flow-persistence.test.js` | 自动化通过 |
| 无空白 / 半条记录 | 连续保存后强制结束，重开后无空白记录或半条记录，且可继续追加保存 | `tests/e2e/flow-persistence.test.js` | 自动化通过 |
| 无网络写入 | 持久化层在无网络调用下完成写入 | `tests/e2e/flow-persistence.test.js`、`tests/offline.test.js` | 自动化通过 |
| 存储层重启回归 | 新增 3 笔后重建实例，条数与金额分完全一致；写盘失败返回 `storage_write_failed` 且不破坏已存数据 | `tests/record-store.test.js` | 自动化通过 |
| 空存储重开 | 空存储强制结束后重开仍为空，不产生空白记录 | `tests/e2e/flow-persistence.test.js` | 自动化通过 |

### F-10 导出与粘贴恢复

| 验收项 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| 导出格式 | 10 条记录导出恰为 10 行，字段顺序为日期 / 收支 / 金额 / 分类 / 备注，与列表逐行一致 | `tests/e2e/flow-export-restore.test.js`、`tests/export-roundtrip.test.js` | 自动化通过 |
| 覆盖恢复 | 清空本地数据后粘贴导出文本整体覆盖恢复，条数与五字段与原数据完全一致 | `tests/e2e/flow-export-restore.test.js`、`tests/export-roundtrip.test.js` | 自动化通过 |
| 非法文本 | 返回 `invalid_format` 且不破坏已有数据 | `tests/e2e/flow-export-restore.test.js`、`tests/import-text.test.js` | 自动化通过 |
| 页面行为 | 复制真实导出文本并提示「已复制 N 行」；恢复前二次确认；取消确认不写入 | `tests/export-page.test.js` | 自动化通过 |
| 往返幂等 | 恢复后再次导出，文本与首次导出完全一致 | `tests/export-roundtrip.test.js` | 自动化通过 |

---

## 三、兼容性与真机自测项

### N-07 真机自测（交付前必做）

| 自测项 | 判定标准 | 自动化可覆盖部分 | 真机状态 |
| --- | --- | --- | --- |
| 一台 iOS 真机 | 在开发者工具 + 一台 iOS 真机上走通布局与主流程（记账 → 列表 → 概览 → 查找 → 编辑删除 → 导出恢复） | 主流程逻辑由 `tests/e2e/*.test.js` 覆盖 | **待实测** |
| 一台 Android 真机 | 在开发者工具 + 一台 Android 真机上走通布局与主流程 | 同上 | **待实测** |
| 375px 宽布局 | 375px 宽下金额键盘与分类九宫格不截断、不重叠 | `tests/panel.layout.test.js`（静态样式断言：3 列 33.3333%、`flex-wrap: wrap`、`box-sizing: border-box`、金额区 `text-overflow: ellipsis`、无绝对定位） | **待实测**（真机视觉确认） |
| 点击区 ≥ 44×44pt | 主要按钮（保存按钮、九宫格单元、收支切换项）点击区不小于 44×44pt（88rpx） | `tests/panel.layout.test.js`、`tests/export-page.test.js`（导出页按钮 `min-height/min-width: 44px`） | **待实测**（真机触控确认） |
| 收支带加减符号 | 支出金额带「−」、收入金额带「+」，符号由模板渲染且与颜色无关 | `tests/list/row-view.test.js`、`tests/panel.layout.test.js` | **待实测**（真机视觉确认） |

> 说明：`tests/panel.layout.test.js` 只做样式与模板的静态断言，不能替代真机渲染结果；上表真机列在完成 iOS / Android 实机走查前一律保持「待实测」。

### 其他兼容性 / 约束项

| 条目 | 判定标准 | 自动化测试文件 | 状态 |
| --- | --- | --- | --- |
| N-05 离线可用 | 断网下记账、查看、修改、删除、导出、粘贴恢复零网络请求、零错误提示 | `tests/e2e/flow-offline.test.js`、`tests/offline.test.js` | 自动化通过 |
| N-06 权限最小化 | `app.json` 未声明 `permission`、无关 scope 与网络域名白名单 | `tests/offline.test.js` | 自动化通过 |
| N-03 金额精度 | 金额一律以整数分存储与计算，展示两位小数 | `tests/summary_overview_acceptance.test.js`、`tests/list/row-view.test.js` | 自动化通过 |
| N-04 占比之和 | 分类百分比之和落在 99–101 | `tests/e2e/flow-overview.test.js`、`tests/detail_delete_sync.test.js` | 自动化通过 |

---

## 四、时延实测记录

> 计时口径：真机项为「从点击到界面可交互」的端到端耗时，取 5 次测量的中位数；自动化项为 `node --test` 在开发机上的进程内耗时，**不能替代真机时延结论**。

### 4.1 冷启动到键盘可输入（N-01）

| 设备 / 环境 | 数据量 | 目标 | 实测值 | 状态 |
| --- | --- | --- | --- | --- |
| iOS 真机（机型待填） | 0 条 | 冷启动后金额键盘立即可输入，无需前置点击 | — | **待实测** |
| iOS 真机（机型待填） | 2000 条 | 同上 | — | **待实测** |
| Android 真机（机型待填） | 0 条 | 同上 | — | **待实测** |
| Android 真机（机型待填） | 2000 条 | 同上 | — | **待实测** |
| 开发者工具 | 0 条 | 同上 | — | **待实测** |
| 自动化（逻辑层） | 0 条 | `onLoad` 后 `keypadFocused === true`，冷启动零前置点击 | 断言通过（无时延数值） | 自动化通过（逻辑层，非时延） |

自动化依据：`tests/panel.quickadd.test.js`（「冷启动 onLoad 后金额键盘立即可输入，无需任何前置点击（N-01）」）。

### 4.2 保存反馈（N-01：保存反馈 ≤ 300ms）

| 设备 / 环境 | 数据量 | 目标 | 实测值 | 状态 |
| --- | --- | --- | --- | --- |
| iOS 真机（机型待填） | 0 条 | 保存反馈 ≤ 300ms | — | **待实测** |
| iOS 真机（机型待填） | 2000 条 | 保存反馈 ≤ 300ms | — | **待实测** |
| iOS 真机（机型待填） | 1 万条 | 保存反馈 ≤ 300ms | — | **待实测** |
| Android 真机（机型待填） | 0 条 | 保存反馈 ≤ 300ms | — | **待实测** |
| Android 真机（机型待填） | 2000 条 | 保存反馈 ≤ 300ms | — | **待实测** |
| Android 真机（机型待填） | 1 万条 | 保存反馈 ≤ 300ms | — | **待实测** |
| 开发者工具 | 2000 条 | 保存反馈 ≤ 300ms | — | **待实测** |
| 自动化（逻辑层） | 0 条 | 保存后返回非空 `feedback`，`saving` 复位为 `false` | 断言通过（无时延数值） | 自动化通过（逻辑层，非时延） |

自动化依据：`tests/e2e/flow-record.test.js`、`tests/panel.quickadd.test.js`、`tests/panel.integration.test.js`（保存后 `feedback === '已保存'`）。

> 结论：**保存反馈 ≤ 300ms 尚未在真机实测确认**，交付前必须补齐上表实测值。

---

## 五、容量实测记录

> 目标数据量：日常 2000 条以内（N-02），上限 1 万条。自动化性能测试在开发机进程内运行，仅证明算法复杂度可接受，**不代表真机表现**。

### 5.1 2000 条数据量

| 场景 | 目标 | 自动化测试文件 | 自动化实测 | 真机实测 | 状态 |
| --- | --- | --- | --- | --- | --- |
| 按月份查询 | < 100ms | `tests/list/query-perf.test.js` | 断言通过（阈值 100ms，取 5 次最小值） | — | 自动化通过 / 真机**待实测** |
| 三条件组合查询 | < 200ms | `tests/list/query-perf.test.js` | 断言通过（阈值 200ms） | — | 自动化通过 / 真机**待实测** |
| 关键词查询 | < 200ms | `tests/list/query-perf.test.js` | 断言通过（阈值 200ms） | — | 自动化通过 / 真机**待实测** |
| 单月月度概览 | < 200ms | `tests/summary_perf.test.js` | 断言通过（阈值 200ms，测试输出实测毫秒数） | — | 自动化通过 / 真机**待实测** |
| 12 个月逐月概览 | < 2400ms | `tests/summary_perf.test.js` | 断言通过（阈值 12 × 200ms） | — | 自动化通过 / 真机**待实测** |
| 列表滚动与首屏渲染 | 无明显卡顿 | 无自动化覆盖 | — | — | **待实测** |
| 冷启动加载 2000 条 | 可接受（目标值待定） | 无自动化覆盖 | — | — | **待实测** |

### 5.2 1 万条数据量

| 场景 | 目标 | 自动化测试文件 | 自动化实测 | 真机实测 | 状态 |
| --- | --- | --- | --- | --- | --- |
| 按月份查询 | 目标值待定（参考 2000 条 < 100ms） | 无自动化覆盖 | — | — | **待实测** |
| 三条件组合查询 | 目标值待定（参考 2000 条 < 200ms） | 无自动化覆盖 | — | — | **待实测** |
| 关键词查询 | 目标值待定 | 无自动化覆盖 | — | — | **待实测** |
| 单月月度概览 | 目标值待定 | 无自动化覆盖 | — | — | **待实测** |
| 保存反馈 | ≤ 300ms | 无自动化覆盖 | — | — | **待实测** |
| 冷启动加载 1 万条 | 可接受（目标值待定） | 无自动化覆盖 | — | — | **待实测** |
| 导出 1 万行文本 | 可接受（目标值待定） | 无自动化覆盖 | — | — | **待实测** |
| 粘贴恢复 1 万行 | 可接受（目标值待定） | 无自动化覆盖 | — | — | **待实测** |

> 结论：**1 万条数据量下全部场景均未实测**，当前无任何已达成结论；2000 条数据量仅有开发机进程内自动化结论，真机表现待实测。

---

## 六、交付前待办清单

- [ ] iOS 真机走查布局与主流程（N-07），填写机型与系统版本
- [ ] Android 真机走查布局与主流程（N-07），填写机型与系统版本
- [ ] 375px 宽下金额键盘与分类九宫格不截断、不重叠（真机视觉确认）
- [ ] 主要按钮点击区 ≥ 44×44pt（真机触控确认）
- [ ] 收支金额带「−」/「+」符号（真机视觉确认）
- [ ] 冷启动到键盘可输入时延实测（0 条 / 2000 条）
- [ ] 保存反馈时延实测（0 条 / 2000 条 / 1 万条），确认 ≤ 300ms
- [ ] 2000 条数据量真机容量实测（查询 / 概览 / 滚动 / 冷启动）
- [ ] 1 万条数据量容量实测（查询 / 概览 / 保存 / 冷启动 / 导出 / 恢复）
- [ ] 将上述实测值回填至第四、五节表格，并把状态由「待实测」改为实测结论

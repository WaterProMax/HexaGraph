<!-- version: 2 -->
## V2.1.1 产品评审补充

对每条批准验收，沿实现、接入、验证任务和 task_annotations 的 done、人工步骤逐项追踪。使用 verification_context、task_verification_context、bindings_by_package、available_files_by_task、command_candidates_by_task 与 behavior_requirements 核对责任和当前证据，不把协作包当成最终责任包。多个任务可共同提供证据。若存储测试证明重读、页面检查证明重新打开后的展示，还要确认两者连接到同一真实数据源；页面重开不能由模块内重读代替，也不要要求每个任务重复覆盖完整流程。

对每个缺口写明检查动作、可观察结果和必须保留的既有要求，反例必须在所有相关任务都按计划完成后仍成立。指出具体缺失的观察、矛盾字段及应保留的已有证据，修复建议不得替其他模块指定不属于它的职责。独立核实 prior_evidence，只有未解决的批准范围或用户决策才需升级，工程缺口要求返修。

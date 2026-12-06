---
name: decompose-requirements-to-systems
description: "系统拆解：根据已澄清的需求和现状证据，分配跨系统职责、数据归属、交付边界与依赖。供用户在 Propose 前显式调用。"
disable-model-invocation: true
---

# 需求到系统拆解

改编自 Apache-2.0 的 Knowledge `eng-decompose-requirements-to-systems`，适配 HelixHarness 设计交接。

先读 [设计预研与交接](../../reference/engineering-design-handoff.md)。读取用户指定的澄清和现状产物，可以是当前会话结论或明确提供的文档，不要求固定目录或先逐个运行技能。

1. 检查每个受影响系统的职责、数据归属和关键能力是否有足够证据。能用现状盘点方法核验的先核验；仍影响职责或主链路的缺口单列为阻断项。用户要求先探索时，仅以明确标注的假设给草稿，不把缺口当决定。
2. 建 `R-NN → 系统/仓库 → 变更点` 追踪矩阵；每个需求点都要有负责人或注明无需系统变更。对 Workspace 区分写入仓与仅验证兼容性的仓，分清业务 owner、生产者和消费者。
3. 按 [职责划分规则](references/responsibility-rules.md) 判断写入归属、业务边界、复用能力及最小影响面。争议项记录候选、推荐理由、主要取舍和确认状态；不要替用户决定。
4. 写链路级主流、分支、失败补偿及依赖顺序，列出粗粒度接口/事件触点、数据流、各系统变更点、验收责任与兼容窗口。不下钻到字段、表结构或实现任务。
5. 确认阻断问题处理后，按 [输出模板](references/output-template.md) 汇总。未确认的归属、跨仓契约或回滚责任仍标为待定，不进入正式交接结论。

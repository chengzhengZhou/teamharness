---
name: review-design-artifacts
description: "设计评审：独立核对澄清、系统拆解和详设的追踪、一致性及事实依据，报告阻断项与建议。供用户在 Propose 前显式调用，不做代码评审。"
disable-model-invocation: true
---

# 设计产物评审

先读 [设计预研与交接](../../reference/engineering-design-handoff.md)。明确阶段或全链路评审的范围，读取同一需求目录内范围明确的文档、用户指定的补充材料和相关代码证据；缺少关键上下游或实际代码时明确覆盖限制。复评时先读 `docs/design/<feature>/review.md`，比对本次范围及审阅基线。

1. 不依赖产出者的结论。优先做 [一致性检查](references/consistency-checks.md)：需求追踪、上下游契约、数据写入归属、变更点覆盖、阶段边界和证据置信度。
2. 再做 [判断性检查](references/judgment-checks.md)：抽查职责取舍、接口和 Schema 对现有代码的贴合度、澄清是否充分。没有直接证据的判断只列建议或备注，不当作阻断项。
3. 每条发现给出具体文档章节或代码位置、影响、严重度和回指的产出环节。明确矛盾及缺失的核心决策才标阻断；有阻断为 `changes-requested`，证据不足不能给完整结论时为 `incomplete`，其余在明确范围内为 `passed`。
4. 按 [评审模板](references/output-template.md) 记录实际审阅的文件、范围、可核对的版本基线（无法核对则注明）、结论和下一步。依共享协议默认只保存或原位更新 `review.md` 的本次范围；用户要求不保存时只在会话输出。稿件已变更或基线不可核实，不沿用旧结论证明当前稿通过。把未关阻断项和修订建议交给用户，不直接改设计原文。

不替用户批准设计，不启动 Propose 或 Apply，不替代 Apply 的 Standards + Spec 代码评审。

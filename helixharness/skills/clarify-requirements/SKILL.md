---
name: clarify-requirements
description: "需求澄清：从用户给出的需求提取目标、范围、业务规则和可验收结果，先处理阻断问题。供用户在 Propose 前显式调用。"
disable-model-invocation: true
---

# 需求澄清

改编自 Apache-2.0 的 Knowledge `eng-clarify-requirements`，适配 HelixHarness 设计交接。

先读 [设计预研与交接](../../reference/engineering-design-handoff.md)，遵循其只读、输出与交接约定。

1. 读取用户提供的需求文本、指定文档或已授权的只读来源。按标题、段落或原文位置标注出处；来源无法读取时请求用户提供内容，不猜测原文。
2. 为需求点分配稳定 `R-NN`，提取目标、非目标、角色、对象、主/分支/异常流程、权限、状态、非功能目标与可观测验收结果。把原文事实、解释、已确认决定和假设分别标注。
3. 按 [澄清清单](references/clarification-checklist.md) 分类。P0 阻断目标、核心流程或验收；P1 阻断职责、数据/状态或关键规则。先查能独立核实的事实，再成组提问，逐题说明出处、影响和推荐选项。把用户答案合入分析，直到 P0/P1 关闭；P2/P3 单列跟进。
4. 按 [输出模板](references/output-template.md) 交付。阻断项未关闭时只交草稿并明确阻断原因，不标记为最终结论。

只做需求澄清，不决定技术方案或拆执行任务；下一步由用户选择盘点现状、继续拆解或交给 Propose。

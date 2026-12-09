# Output Template

Use this structure for `review.md`. Save or update only the reviewed scope by default under the [shared design handoff protocol](../../../reference/engineering-design-handoff.md); return it only in the conversation if the user asks not to save. Do not modify the reviewed artifacts or apply an old verdict to a changed or unverifiable baseline.

```markdown
# 设计产物评审报告

## 1. 评审范围与基线
- 评审模式：stage / chain
- 覆盖产物：实际审阅的文件、相关章节及会话内结论
- 审阅基线：每份文档的可核对版本标识（如内容摘要值）；无法核对时注明
- 抽查的真实代码/库表：路径与范围（如未执行现实锚定抽查，注明原因）
- 评审时间：

## 2. 评审结论
- 结论：passed / changes-requested / incomplete
- 计数：blocking N · suggestion N · note N
- 一句话总结：最关键的结论或最严重的阻断项。

## 3. 机械检查发现（高可靠）
来自 consistency-checks 的发现。可作事实依据，可定阻断。

| 编号 | 检查项 | 位置A | 位置B | 冲突说明 | 严重度 | 建议处置 |
|---|---|---|---|---|---|---|

## 4. 语义检查发现（低可靠，提示）
来自 judgment-checks 的发现。受模型盲区影响，默认 note/suggestion，谨慎定阻断。

| 编号 | 检查项 | 位置 | 推理 | 可信度 | 严重度 | 建议处置 |
|---|---|---|---|---|---|---|

## 5. 阻断项回指清单
每条阻断项指回负责的生产技能、文档与章节，交其修正。本技能不直接改产物。

| 阻断编号 | 回指技能 | 文档 | 章节 | 需修正的问题 |
|---|---|---|---|---|

## 6. 知识库回写建议
列出与代码不符、疑似过期或误标的知识，供后续 Archive 或 `domain-knowledge` 核验，不直接落库。

| 建议编号 | 类型 | 内容 | 涉及系统/文档 | 建议落点文件 |
|---|---|---|---|---|

## 7. 方法局限声明
诚实声明本次评审的边界，避免过度信任。

- 现实锚定为抽查，已抽查项：…；未抽查项：…。「未发现不符」不等于「已验证正确」。
- 语义检查受评审模型盲区影响，仅作提示。
- 未覆盖的检查/产物：…
```

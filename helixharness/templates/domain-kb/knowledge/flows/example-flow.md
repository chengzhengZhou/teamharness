# 示例订单创建流程

## GK-FLOW-001 示例订单创建后异步通知下游
- 状态: inferred
- 置信度: medium
- 适用系统: example-service, example-consumer
- 来源: SRC-001, ADR-0001
- 首次记录: 2026-01-05
- 最近核验: 2026-01-05 (SRC-001)
- 维护人: example-team
- 替代: —

| 步骤 | 执行系统 | 动作 |
| --- | --- | --- |
| 1 | example-service | 校验并持久化示例订单 |
| 2 | example-service | 发布 `ExampleOrderChanged` 事件 |
| 3 | example-consumer | 订阅事件并更新下游视图 |

数据归属见 [数据归属](../data/ownership.md)。

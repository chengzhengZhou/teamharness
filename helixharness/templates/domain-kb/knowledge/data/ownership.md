# 数据归属

## GK-DATA-001 示例订单状态由 example-service 独占写入
- 状态: active
- 置信度: high
- 适用系统: example-service, example-consumer
- 来源: SRC-001, ADR-0001
- 首次记录: 2026-01-05
- 最近核验: 2026-01-05 (SRC-001)
- 维护人: example-team
- 替代: —

示例订单状态只能由 example-service 写入；其他系统订阅 `ExampleOrderChanged` 事件，不得直接更新。

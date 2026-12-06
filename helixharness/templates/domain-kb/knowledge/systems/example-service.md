# example-service

## GK-SYS-001 example-service 负责示例订单的创建与状态维护
- 状态: active
- 置信度: high
- 适用系统: example-service
- 来源: SRC-001
- 首次记录: 2026-01-05
- 最近核验: 2026-01-05 (SRC-001)
- 维护人: example-team
- 替代: —

example-service 对外提供示例订单的创建与查询能力，订单状态变化通过 `ExampleOrderChanged` 事件通知下游。
不负责下游视图的生成。

# ADR-0001 示例订单状态变化通过事件通知下游

- 状态: accepted
- 日期: 2026-01-05
- 涉及系统: example-service, example-consumer

## 背景

下游系统需要感知示例订单状态，但不应直接读写 example-service 的数据。

## 决策

example-service 在状态变化后发布 `ExampleOrderChanged` 事件；下游通过订阅事件维护自己的视图。

## 影响

- 下游视图允许短暂延迟。
- 事件需要幂等消费。

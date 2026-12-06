# Responsibility Division Rules

Use these rules to place each responsibility into a system, and record the reasoning for contested placements. Do not force every placement through a decision record; only contested or non-obvious ones.

## Division Rules

Apply in combination, not in isolation. When rules disagree, prefer the one that keeps data ownership and business responsibility aligned.

1. By data ownership
   - Whoever owns the data owns the writes to it.
   - A system should not write into data another system owns; it requests the owner to change it.

2. By business responsibility
   - A capability belongs to the domain/system it naturally fits, as supported by verified code and relevant indexed knowledge.
   - The system that "decides" an outcome owns the decision; other systems may "execute" it.

3. By existing system capability
   - Reuse an existing capability before creating a new one.
   - Prefer extending the system that already has the closest capability and data.

4. By change impact
   - Among acceptable placements, choose the one with the smallest, lowest-risk change.
   - Weigh release/compatibility constraints and known risk areas recorded in the knowledge base.

## Anti-Patterns

Flag and avoid these:

- Flow orchestration in the wrong system: cross-system orchestration placed in a system that only participates, instead of the system that owns the business outcome.
- Shared database across systems: two systems reading/writing the same tables to "share" data, instead of one owner exposing an interface.
- Reversed responsibility: a downstream system deciding upstream behavior, or a generic/utility system holding business rules that belong to a domain.
- Capability duplication: building a new capability that already exists elsewhere.
- Hidden coupling: placing a responsibility somewhere that forces synchronous cross-system calls on a critical path that should be async.

## Decision Record Format

Write a record only when there are multiple candidate systems or the placement is not obvious.

| 编号 | 职责 | 候选系统 | 采用规则 | 落点 | 否决项及原因 | 状态 |
|---|---|---|---|---|---|---|
| D1 | 退款发起 | order-service / payment-service | 按业务职责 | order-service | payment-service 仅执行扣款，不决策是否退款 | confirmed |
| D2 | 库存释放 | order-service / inventory-service | 按数据归属 | inventory-service | 库存数据归 inventory，order 不直接写 | assumed |

Status values:

- `confirmed`: the user approved the proposed placement, or a verified binding constraint leaves only one valid placement. Knowledge about current responsibilities does not approve a new design choice.
- `assumed`: chosen on inferred/low-confidence knowledge or a gap; must also appear in the knowledge write-back suggestions.
- `disputed`: candidates remain genuinely contested; raise as a P0/P1 clarification question rather than silently picking.

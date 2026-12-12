---
description: "Workspace Apply：按模式调度。strict 按依赖调度各仓完整 Single Apply；adaptive 由一个主 Agent 跨仓实现并按交付回执收口。"
---

# Workspace Apply · Coordinator

仅当公共 Router 返回 `execution_scope=workspace` 时执行本工作流。Coordinator 不实现单仓 Apply，不生成根 Tasks 或根 Verify Report。

执行模式由根 Spec 的 `workspace_mode` 在 Propose 固定：`strict`（缺省，含全部老需求）走第 1–3 节的逐仓完整 Single Apply；`adaptive` 走第 4 节的主 Agent 跨仓实现。模式与回执版本不随会话、模型、宿主或后续配置变化；未知模式或版本由确定性校验器显式拒绝，不尝试用另一模式解释。

第一次派发子仓前，必须完整读取并执行 `reference/workspace-repo-dispatch.md`、`reference/subagent-runtime-protocol.md` 与当前 Host Context 的 `resources.subagent_protocol`。`workspace-plan` 返回的结构化 RepoJob 是本流程的 Dispatch Contract；必须通过 Host Kit 的 `spawn_job` / `wait_job` 映射实际派发、校验 Router identity、等待原生终态并执行父级 completion check，不能把 slash-command 字符串当 shell 命令或仅展示给用户。

## 1. 聚合前置

先执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-validate --feature "{feature}" --stage apply
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-plan --feature "{feature}" --command apply
```

门禁必须确认根目录只有 Workspace `spec.md`，Spec 为 `ready|applying`，registry/Repo 矩阵/依赖 DAG/契约引用有效，每个子仓是身份一致且绑定当前 Workspace Spec receipt 的 Single feature。随后把根 Spec 状态推进为 `applying`。

## 2. 调度完整 Single Apply

严格按 `workspace-plan` 返回的拓扑批次执行；同一批次中互不依赖的 repo 可以并行。每个 job 的 `ownership_root` 固定为其 registry path，并按 RepoJob Dispatch Contract 执行完整公共命令：

```text
/helix:apply {feature}
```

子仓公共 Router 必须选择 `workflows/single/apply.md`。因此 baseline/state、HelixHarness TDD、最终测试、固定点双轴 Review、Review Scope、Git HEAD 与本地 `verify-report.md` 都由该子仓自己的 Single Apply 负责。Coordinator 只消费完成回执，不伪造跨 Git HEAD、合并 Review Scope，也不直接代写子仓状态机。

Apply RepoJob 使用 `delegation_policy=may_delegate`，以执行 Single Apply 强制要求的原生独立
双轴评审。仅可派发该 Single 合同要求的任务；Reviewer 是只读 leaf，仓库写域仍由 RepoJob
唯一 owner 管理。Propose/Archive 的 leaf 限制不适用于 Apply 的必要评审派发。

`write` job 允许按本地 Spec/Tasks 修改本仓业务代码；`read` job 只能完成兼容性验证，不得修改业务代码。该 job 通常没有代码差异；父 Coordinator
必须附入当前 Workspace plan、概要设计及 receipt，让 Single 的 Code Review 按其明确的
只读 RepoJob 分支执行双轴契约验收。不得为制造 diff 而改代码，也不得跳过真实验证或独立评审。
job 禁止写其他 repo 或 Workspace 根 feature 目录。

任一 job 失败时：

- 保留已完成 repo 的 Single 工件和状态；
- 阻断依赖该 repo 的后续批次；
- 不回滚或重新执行不相关的已完成 job；
- 下次 Apply 重新读取各子仓本地状态，只续跑未完成 job。

## 3. 跨仓聚合验收

所有子仓 Apply 完成后，Coordinator 读取每个子仓 `archive-preflight` 的确定性结果，并按 Workspace Spec 复核：

- 每个 `C-NN` 的 owner 与 consumer 均有对应验证证据；
- 实际实现顺序、接口/事件/数据合同与兼容策略一致；
- 端到端 AC、失败路径、回滚和降级均被覆盖；
- read repo 没有业务代码漂移；
- 没有遗漏 registry repo、失败 repo 或陈旧 `workspace_contract_sha256`。

聚合结论只更新 Workspace Spec 状态，不生成第二份证据文件。全部通过后把根 Spec 状态推进为 `implemented`，再执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-archive-preflight --feature "{feature}"
```

成功后提示下一步 `/helix:archive {feature}`；Propose --loop 则直接进入 Workspace Archive。Workspace 模式不支持 `/helix:bug-fix`。

## 4. Adaptive 模式：主 Agent 跨仓实现（v1）

`workspace_mode: adaptive` 的需求不派发逐仓完整 Single Apply。执行 `workspace-plan --command apply` 返回 `execution: adaptive_main_agent`、空 `jobs`，由一个主 Agent 在同一上下文中跨仓实现业务切片。

### 4.1 授权与基线（写入不变量）

- 首次写入某仓前记录其 Git 基线（`.helixharness/workflow/{feature}/apply-state.json`）；再次进入同一仓不重抓首次基线。仓库身份、`write|read` 模式与写域只来自 registry 与根 Spec。
- 已有工作区改动与本次工作无法可靠区分时，暂停重叠范围，不自动清理、暂存、提交或切分工作树。
- 同一写域同时只有一个活动写者；可编辑执行任务仅在独立、可分配且有实际收益时启用，写域或资源不独立时串行。资源互斥不只看仓名：构建产物、公共 schema、生成客户端、锁文件和测试环境在回执的 `## Repo Resources` 表中声明（repo、kind=exclusive、resource）；两个 `write` 仓声明同一独占资源时计划显式拒绝，须串行或收窄范围。
- 子仓存在冻结的单仓插件流程时，本模式显式拒绝执行并提示改走 strict 路径，不静默跳过插件门禁。

### 4.2 按业务切片实现与验证

- 主 Agent 默认复用一个实现上下文，可合并、拆分或重排任务；内部实现路径调整在本次 Apply 内消化，不改根契约、不重进 Propose。
- 验证绑定真实结果：每条必需 `AC-NN` 关联实际执行的脱敏命令、退出状态与输入范围；缺环境或权限时保持 `not-run`/`blocked`，不得改为通过。
- 声明为必需的跨仓链路做真实集成验证，明确实际版本组合、环境和观察结果；stub 只支持开发，不能证明联调通过。

### 4.3 交付回执（归档不冒认结果）

根 Spec 状态推进为 `implemented` 前，在根 feature 目录生成 `delivery-receipt.md`（对「根只允许一份 spec.md」的有意调整，仅 adaptive 生效）。回执为版本化工件（`receipt_version: 1`），frontmatter 固定 `feature`、`execution_scope: workspace`、`workspace_mode: adaptive`；正文包含四张表：

- **Repository** 表：repo、mode、registry path、本仓引用的 `C-NN`；
- **Repo Snapshot** 表：每仓首次基线标记、涉及范围、范围内容标识（`sha256`）；
- **Verification** 表：每条必需 `AC-NN` 的状态（`passed|failed|not-run|blocked`）、命令、必要环境；
- **Review** 表：一次独立跨仓评审（`independent_cross_repo`）、结论（`APPROVE|REJECT`）、独立性标记与快照覆盖摘要。

每仓同时保留薄回执（`{repo}/docs/specs/active/{feature}/delivery-receipt.md`），引用共同结果。临时任务状态、代理句柄、长日志、token 数据不进入回执。

生成后执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-validate --feature "{feature}" --stage apply
```

校验器核对模式、仓库身份、契约条款绑定、快照与证据覆盖；评审必须来自实现者之外的独立上下文，未通过时 `ready=false`。高风险专项（迁移回滚、权限传播、破坏性兼容、核心状态机）可在回执的 `## Focused Re-reviews` 表追加专项加审：每行一条（risk、verdict、independent、快照覆盖），须同样独立并绑定同一冻结快照；任一专项 `REJECT` 阻断回执。升级按风险决定，不看模型名称。归档按实际评审模式校验回执，不用单次跨仓评审冒充每仓双 `APPROVE`；strict 路径保留现有报告格式和门禁。

### 4.4 契约变化按影响处理

| 变化 | 处理 |
|---|---|
| **实现路径变化，不动承诺** | 在当前 Apply 内调整计划；使受影响检查过期并补验。不重进 Propose，不改根契约。 |
| **确认过的承诺必须变** | 冻结受影响切片，一次向用户提交「旧条款、新条款、理由、影响面、补验范围」；确认后执行局部修订，只重验受影响链路。 |
| **影响未明、越权或与用户已有修改重叠** | 停止相关写入，核实范围或请求授权；不得绕过写域或拿新收据掩盖冲突。 |

公开条款局部修订通过确定性入口完成：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-amend-receipt --feature "{feature}" --updated-receipt "{updated_receipt_file}" --expected-receipt-sha256 "{prior}" --reason "{reason}" --affected "C-02, AC-03"
```

修订在回执尾部追加一条 `RV-NN` 记录（旧回执摘要、原因、受影响条款与验收），原子替换回执。`--expected-receipt-sha256` 必须匹配当前回执：旧试次或并发修订会被显式拒绝，不能覆盖新结果。保留首次基线、已有实现和仍有效的证据；未受影响切片的检查与评审结论沿用，补验范围以 `affected` 声明为准——不能可靠界定影响时扩大补验范围。

### 4.5 失效与断点恢复

- **验证绑定真实快照**：每仓快照摘要绑定回执中的检查与评审。恢复时重读实际代码、首次基线、模式与批准条款；工作区相对记录快照发生漂移的仓标记 `snapshot: stale`，其结论不能证明最终交付，须重新检查受影响范围后更新回执。
- **旧写者未确认结束不派发第二个写者**；首次基线缺失时停止并报告，不把当前工作区猜成首次基线。
- 已实现但未验证的工作只补验证；旧试次不得覆盖新结果。
- 评审后代码变化使相关结论过期：只补有效边界内的检查和复审，归档前再次验证；有影响的评审后改动返回本节补验路径，无需翻回逐仓双轴。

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

## 4. Adaptive 模式：主 Agent 跨仓实现

`workspace_mode: adaptive` 的需求不派发逐仓完整 Single Apply。`workspace-plan --command apply` 返回 `execution: adaptive_main_agent`、空 `jobs` 和统一的 `delivery_phase`；一个主 Agent 在同一上下文中跨仓实现业务切片。

**交付判定只有一个来源。** Apply、Archive、Router、`--loop` 与 `status` 都消费同一个只读判定 `workspace-delivery-verdict`，其 `phase` 取值：

| phase | 含义 | 允许的下一步 |
|---|---|---|
| `needs_apply` | 尚无有效回执，或根未到 `implemented` | Adaptive Apply |
| `needs_revalidation` | 快照漂移、证据被更新的失败或拒绝取代、契约内容变更、必需专项缺失、首次基线缺失或已归档仓内容变化 | Adaptive Apply 补验；不得归档 |
| `archive_in_progress` | 证据有效，部分仓尚未归档或交付选择未答 | 逐仓归档；不得移动根 |
| `root_archivable` | 全部子仓已归档且交付选择已答；含根 Spec 已写 `completed` 但目录尚未移动的中断态 | 仅移动根 |
| `archived` | 根已归档且冻结回执有效 | 无 |

不靠异常或字段缺失推断成功；任一入口对同一份状态必须给出一致的下一步。

**证据是否有效只有一条规则。** 封存与各交付入口都按「每个必需项取账本中**最新**记录」判断：同一冻结快照上更新的失败检查或 `REJECT` 评审立即阻断旧通过，之后只有符合要求的补验或复审通过才能恢复。已封存的回执证明的是封存当时的事实，不能掩盖其后登记的拒绝。

### 4.1 首次写入门禁：不可变基线与写者租约

在**第一个写入动作之前**执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-begin-apply --feature "{feature}"
```

首次基线是**不可变事实**：其记录保存在 Workspace 账本，各仓的 `.helixharness/workflow/{feature}/apply-state.json` 是派生副本（含相对首次基线提交的完整清单：路径、类型、模式、内容摘要）。

- 恢复时复用首次基线。副本丢失或残缺（例如只剩 HEAD）时，从账本事实**还原**，不以当前 HEAD 重抓。
- 账本无记录而 Apply 已开始时，拒绝启动并报告，不猜测首次基线。
- 写者租约按**仓路径**独占，不按 feature 分区：同一仓的不同 feature 不能同时写入；旧写者未确认释放时保持占用，确认其已停止后用 `workspace-release-writer --confirm` 释放再重新 `begin-apply`。
- 子仓存在冻结的单仓插件流程时显式拒绝并提示改走 `strict` 路径，不静默跳过插件门禁。
- 已有工作区改动与本次工作无法可靠区分时暂停重叠范围，不自动清理、暂存、提交或切分工作树。

仓库身份、`write|read` 模式与写域只来自 registry 与根 Spec。资源互斥不只看仓名：构建产物、公共 schema、生成客户端、锁文件和测试环境在回执的 `## Repo Resources` 表声明；两个 `write` 仓声明同一独占资源时拒绝，须串行或收窄范围。

### 4.2 按业务切片实现与验证

主 Agent 默认复用一个实现上下文，可合并、拆分或重排任务；内部实现路径调整在本次 Apply 内消化，不改根契约、不重进 Propose。验证绑定**真实结果**而不是测试顺序：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-record-check --feature "{feature}" --ac "{AC-NN}" --repo "{repo}" --environment "CI, integration" --command {check command...}
```

受控入口亲自执行命令并封印真实退出码、脱敏命令、环境标识和参与仓快照。命令前后各取一次快照：执行期间代码变化的结果记为 `snapshot_stable=false`，不能用于归档。命令无法执行（缺环境/权限）记为 `not-run`，不得改为通过。

**批准的验证项。** 根 Spec 验收表的 `Approved Check` 列可为每个 AC 声明约定的验证项，格式 `repos=api,web; env=integration; cmd=e2e-runner`。为该 AC 登记的检查必须在声明的仓、带齐声明的环境、以声明的命令开头，否则记为 `plan_mismatch`——退出成功也不能作为该 AC 的证据。真实联调不可用时保持缺证，不得以 stub 通过替代。

人工验证走 `workspace-record-manual-check`，必须记录确认来源与所确认的快照。长日志与 token 数据不进入交付工件。

### 4.3 独立评审与交付回执

评审由实现者之外的独立只读上下文执行，通过受控入口登记：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-record-review --feature "{feature}" --verdict "APPROVE" --reviewer "{reviewer_id}" --reviewed-scope-sha256 "{snapshot_digest_handed_to_reviewer}" --source host
```

- `--reviewed-scope-sha256` 是交给评审者的冻结快照摘要，由调用方声明；入口不代为重算。声明值与当前实际快照不一致时拒绝登记，以此证明评审者消费的是这份冻结输入。
- `--source` 只接受 `host`（独立宿主评审上下文）或 `human`（人审）；主 Agent 自报不是可接受的来源。
- 写者租约持有者不能充当独立评审者。
- 高风险专项（迁移回滚、权限传播、破坏性兼容、核心状态机）用 `--risk "{risk}"` 追加；根 Spec 声明为必需的专项（`Focused-review: {risk}`）缺失时不能通过，声明无法识别时显式报错，不静默忽略。

回执由账本事实**生成**，不接受主 Agent 自行填写结论：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-seal-receipt --feature "{feature}"
```

每个 `AC-NN` 取最新封印检查记录，必须真实通过、符合批准的验证项、快照稳定且对应当前快照；主评审与必需专项同样绑定当前快照。任一条件不满足时返回 `sealed=false` 与具体缺口，不写回执。成功时生成版本化 `delivery-receipt.md`（`receipt_version: 2`，含 `contract_sha256`，仅 adaptive 生效，对「根只允许一份 spec.md」的有意调整），并刷新每仓**尚未归档**的薄回执，使其绑定当前根回执摘要。每条验收引用账本记录 `K-NN`，评审引用 `R-NN`；校验器重新核对记录封印，Markdown 自洽不等于证据有效。

### 4.4 契约变化按影响处理

| 变化 | 处理 |
|---|---|
| **实现路径变化，不动承诺** | 在当前 Apply 内调整计划；重跑受影响检查。不重进 Propose，不改根契约。 |
| **确认过的承诺必须变** | 冻结受影响切片，一次向用户提交「旧条款、新条款、理由、影响面、补验范围」；确认后执行局部修订，只重验受影响链路。 |
| **影响未明、越权或与用户已有修改重叠** | 停止相关写入，核实范围或请求授权；不得绕过写域或拿新收据掩盖冲突。 |

绑定覆盖**条款内容**，不只是标识：

- 子仓记录其引用条款的摘要 `workspace_clause_sha256`（含条款正文与验收表）与全局约束摘要 `workspace_global_sha256`（兼容/回滚、数据归属、安全、验收、已确认决策）。同一 `C-NN` 下改承诺也会使绑定失效；只改与条款无关的说明文字不触发重绑。
- 只改某仓独占条款时，仅引用该条款的仓需要重新交接，无关仓沿用有效证据；全局约束变化时影响扩大到全部仓。影响无法判断时扩大核查。
- 根回执记录封存时的 `contract_sha256`。其后条款或全局约束内容变化，即使代码没有漂移，也使旧证据失效（`needs_revalidation`）。

子仓最小交接用真实入口校验，公共路由可识别 `adaptive_child` 作用域且不会误入整套 Single Apply：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" validate-adaptive-child --feature "{feature}" --repo-path "{repo_path}"
```

公开条款局部修订通过确定性入口完成：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-amend-receipt --feature "{feature}" --updated-receipt "{file}" --expected-receipt-sha256 "{prior}" --reason "{reason}" --affected "C-02, AC-03"
```

`--affected` 必须是根 Spec 中真实存在的 `C-NN`/`AC-NN`。全程持锁做「读取当前状态 → 校验预期版本 → 更新」；修订号从持久化账本派生，不信任调用方文本。两个写者提交同一旧版本时至多一个成功。

修订采用**两阶段写入**：先提交账本（携带完整修订后回执文本与新修订行，状态 `prepared`），再发布回执文件，最后标记 `committed`。两次落盘之间中断后，下一次修订或封存会重放 `prepared` 内容，修订历史不丢失、不重复；对同一修订的重试幂等返回原修订号。

### 4.5 失效与断点恢复

恢复时重读实际代码、首次基线、模式与批准条款：

- 快照摘要绑定首次基线提交与当前 HEAD，再加相对基线的完整内容清单；不同提交上的干净工作树可区分。
- 已归档子仓校验**归档当时绑定的冻结回执**（记录在移动时的 `archive.json`），不与当前根回执比较。兄弟仓补验并重新封存后，其历史仍然有效。
- 部分子仓已归档时，Apply 只对未归档且需补验的范围续跑；快照与证据取代检查只针对未归档范围。已归档仓保持冻结证据，不重开、不改写历史。
- 已归档仓自身内容在归档后发生变化时明确阻断并要求处置（`cannot reuse frozen evidence`），不自动放行。
- 根 Spec 已写成 `completed` 而目录尚未移动时，判定为 `root_archivable`，从根移动处继续，不退回 Apply。
- 已实现但未验证的工作只补验证；旧试次不得覆盖新结果。有影响的评审后改动返回本节补验路径，无需翻回逐仓双轴。

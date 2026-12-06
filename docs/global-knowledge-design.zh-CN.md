# 全域知识源设计方案

[English](global-knowledge-design.md)

> 状态：**P0–P4 已实现**。权威契约以 `helixharness/reference/domain-knowledge-protocol.md` 为准；本文保留设计背景，子命令参数等细节与协议不一致时以协议为准。

## 0. 背景与目标

HelixHarness 当前的知识只存在于单个仓库或 Workspace 根目录的 `docs/knowledge/`：

- `/helix:init --workspace` 在 Workspace 根目录生成服务目录、服务关系和集成边界（见 [`init-workspace-bootstrap.md`](../helixharness/agents/init-workspace-bootstrap.md)），但 Workspace 根目录不要求是 Git 仓库，这层知识无法版本化和共享；
- Workspace Archive 只更新各子仓知识，跨仓知识生成后无人维护；
- [加载协议](../helixharness/reference/loading-protocol.md)只管理当前根目录下的 `docs/harness/` 与 `docs/knowledge/`，没有引用外部知识的机制。

本方案引入**全域知识源**：一个独立 Git 知识仓库作为跨系统事实的唯一正文来源，各项目登记并锁定引用版本，只读按需加载，归档时把回写建议写入本机知识仓库的新分支，由维护人评审后合入。

**目标**

1. 全域知识唯一正文，项目引用而不复制；
2. 每个需求读取的知识版本可复现，并被 Spec 收据覆盖；
3. 全域知识随需求持续演进，形成回写闭环；
4. 全域知识不可用时降级继续，不阻塞研发；
5. 未登记全域知识源的项目，行为与现状完全一致。

**非目标**

- 不新增公共命令（仍为 9 个）；
- 不自动 fetch、联网、提交、推送或合并知识仓库；
- 首版不纳入全域约束（harness），只处理全域知识；
- 首版只支持一个知识源；
- 统计、反馈中不包含知识正文、条目内容或本机路径。

## 1. 已确认决策

| # | 决策 | 结论 | 被放弃的方案及原因 |
|---|---|---|---|
| 1 | 知识仓库数量 | 首版一个；登记格式保留列表结构，脚本限制最多一个 | 按业务域拆分多个：治理成本高，可后续扩展 |
| 2 | 是否纳入全域约束 | 暂不纳入；知识仓库预留 `harness/` 目录但不读取 | 同时纳入：需要改 Code Review 与例外机制，首版范围过大 |
| 3 | `required` 默认值 | `false`，不可用时降级继续 | 默认阻断：权限或网络问题会阻塞研发 |
| 4 | 回写终点 | 经用户确认后，脚本在本机知识仓库新建分支并写入文件，不暂存、不提交、不推送 | 只生成补丁：维护人需手工应用；使用 `git worktree`：生成额外目录，用户不易发现 |
| 5 | 方案文档 | 本文，中英文各一份 | — |

## 2. 总体架构

```text
┌──────── 全域知识仓库 domain-knowledge（Git，有维护人，PR 评审）────────┐
│ knowledge/  系统、流程、数据归属、术语、ADR（附 index.md）              │
│ harness/    预留，首版不读取                                           │
└──────────▲──────────────────────────────────┬─────────────────────────┘
 Archive 回写│ 新分支 + 写入文件（不提交）      │ 只读：git show <锁定提交>:<路径>
┌──────────┴──────────────────────────────────▼─────────────────────────┐
│                 scripts/knowledge_sources.py                          │
│     resolve / index / read / pin / outbox / writeback / lint          │
└──────────▲────────────────────────────────────────────────────────────┘
┌──────────┴──────────── 业务仓库 / Workspace 根目录 ─────────────────────┐
│ docs/knowledge/external-sources.yaml  登记来源与锁定版本（纳入 Git）     │
│ docs/harness/、docs/knowledge/         仓库内约束与知识（不变）          │
│ docs/specs/active/<f>/spec.md          「知识引用」节，被 Spec 收据覆盖   │
└───────────────────────────────────────────────────────────────────────┘
本机：~/.helixharness/knowledge/config.json（来源 → 本机路径）
      ~/.helixharness/knowledge/outbox/（回写建议存档与补丁）
```

## 3. 分层与归属规则

原则：**事实由谁负责、在哪里变化，知识就放在哪里**；同一事实只在一处保留正文，其他位置只写引用。

| 层级 | 位置 | 内容 | 条目编号 |
|---|---|---|---|
| 全域知识 | 知识仓库 `knowledge/` | 系统目录与职责、跨系统流程、数据归属、统一术语、跨系统 ADR | `GK-<类别>-NNN` |
| 仓库内约束与知识 | 业务仓库 `docs/harness`、`docs/knowledge` | 本仓接口、表结构、领域模型、内部流程、工程规范 | 沿用现状 |
| Workspace 视图 | Workspace 根目录 `docs/knowledge` | 本 Workspace 涉及的系统、引用版本、服务关系快照（派生内容） | 不放正文 |
| 需求 | `docs/specs/active/<f>` | 本次契约与决策 | `AC-` / `D-` / `C-` |

- 接口契约正文归提供方仓库；全域知识只记录调用关系、同步或异步、数据归属。
- 组织级工程规范首版仍按现状放在各仓库 `docs/harness`。

## 4. 全域知识仓库规范

### 4.1 目录结构

```text
domain-knowledge/
├── KNOWLEDGE.md            # schema_version、维护人、目录说明、贡献方式
├── CODEOWNERS              # 按目录指定维护人
├── knowledge/
│   ├── index.md            # 三列索引，与仓库内 index.md 格式一致
│   ├── system-catalog.yaml # 系统 ID、职责、维护团队、代码仓库标识（不写本机路径）
│   ├── systems/<system>.md
│   ├── flows/<flow>.md
│   ├── data/ownership.md
│   ├── glossary.md
│   └── decisions/ADR-NNNN-*.md
├── harness/                # 预留，首版不读取
├── source-index.md         # SRC-NNN → 仓库标识、相对路径、提交号
└── changelog.md            # 每次合入的新增、修正、废弃条目
```

`knowledge/index.md` 沿用[加载协议](../helixharness/reference/loading-protocol.md) §5 的三列格式，加载时机写成"涉及 订单/order-service/履约 时"。

### 4.2 条目格式

```markdown
## GK-DATA-003 订单状态由 order-service 独占写入
- 状态: active        # active | inferred | disputed | candidate-deprecated | deprecated | superseded
- 置信度: high        # high | medium | low
- 适用系统: order-service, payment-service
- 来源: SRC-012, ADR-0007
- 首次记录: 2026-03-02
- 最近核验: 2026-11-18 (SRC-012@9c1e4b2)
- 维护人: order-team
- 替代: —

order.status 只能由 order-service 写入；其他系统订阅 `OrderStatusChanged` 事件，不得直接更新。
```

### 4.3 质量门禁

知识仓库 CI 运行 `knowledge_sources.py lint --kb-root .`：

- 索引格式正确，被索引文件存在，没有未被索引的叶子；
- 条目 ID 唯一，状态与置信度为规定枚举，`superseded` 必须指向替代条目；
- 来源 ID 可在 `source-index.md` 中找到；
- 不含本机绝对路径、带凭据 URL 或失效相对链接；
- 可选 `--stale-days 180` 列出超期未核验条目。

## 5. 项目侧配置

### 5.1 登记文件（纳入 Git）：`docs/knowledge/external-sources.yaml`

单仓库与 Workspace 根目录使用同一格式。文件位于 `docs/knowledge/` 下，属于配置而非索引叶子，不需要修改 `workspace.py` 的仓库清单解析。

```yaml
version: 1
sources:
  - id: domain-kb
    remote: git@git.example.com:arch/domain-knowledge.git   # 仅用于身份校验，不得含凭据
    ref: main
    pinned_commit: 9c1e4b2…          # 40 位完整提交号；为空表示未锁定
    scope:                            # 可选：只加载与本仓相关的子集
      systems: [order-service, payment-service]
    required: false                   # 默认 false
```

首版 `sources` 超过一项时返回 `invalid_manifest`。

### 5.2 本机映射（不进仓库）：`~/.helixharness/knowledge/config.json`

```json
{ "sources": { "domain-kb": { "path": "/Users/me/src/domain-knowledge" } } }
```

- 通过 `/helix:config --knowledge-source-path domain-kb=<path>` 设置，与 telemetry、feedback 配置方式一致；
- 脚本比对本机仓库规范化后的 remote 与登记的 `remote`，防止指错仓库；
- 本机路径只在会话中使用，不写入任何仓库文件。

### 5.3 初始化

`/helix:init` 与 `/helix:init --workspace` 新增可选参数 `--knowledge-source id=<remote>[@ref]`，生成登记文件；不传时不生成，行为与现状一致。

## 6. 运行时脚本：`scripts/knowledge_sources.py`

读取一律使用 `git -C <本机路径> show <提交号>:<路径>`，读的永远是锁定版本，不依赖也不修改本机工作区状态。

| 子命令 | 作用 |
|---|---|
| `resolve --repo-root R` | 返回来源状态、锁定提交、`ref` 最新提交、落后提交数 |
| `index --repo-root R [--commit C]` | 返回 `knowledge/index.md` 解析后的索引行 |
| `read --repo-root R --path P [--commit C]` | 只读取该提交索引中列出的文件；单次大小上限，超出标记截断 |
| `pin --repo-root R [--to <ref>]` | 仅在用户要求时更新 `pinned_commit`；属于普通业务文件修改，由用户提交 |
| `spec-refs --repo-root R --spec S` | 解析 Spec「知识引用」，供 Apply 与 Archive 按记录的提交读取 |
| `outbox --repo-root R --suggestions -` | 生成回写建议存档与补丁（§10.2）；建议 JSON 经标准输入传入 |
| `writeback --repo-root R --suggestions - --confirmed` | 在本机知识仓库新建分支并写入文件（§10.3） |
| `lint --kb-root K` | 知识仓库质量检查（§4.3） |

`resolve` 状态：

| 状态 | 含义 | 处理 |
|---|---|---|
| `ready` | 可用 | 正常加载 |
| `not_declared` | 无登记文件 | 与现状完全一致 |
| `not_configured` | 本机未配置路径 | 降级，提示配置命令 |
| `unavailable` | 本机路径不存在或不是 Git 仓库 | 降级 |
| `identity_mismatch` | 本机 remote 与登记不一致 | 降级，且不读取该仓库 |
| `commit_missing` | 本机缺少锁定提交 | 降级，提示 `git -C <path> fetch` |
| `unpinned` | 未锁定 | Propose 使用 `ref` 最新提交，并把实际提交号写入 Spec |
| `invalid_manifest` | 登记文件格式错误或来源多于一个 | 视为不可用；`required: true` 时阻断 |

降级含义：声明"全域知识不可用：<原因>"，只按仓库内事实继续，跨系统事实在决策树中标为待确认。只有 `required: true` 的来源不可用时，Propose 以 `blocked + prerequisite_missing` 结束。

## 7. 加载协议改动

修改 [`loading-protocol.md`](../helixharness/reference/loading-protocol.md)：

**§1 通用流程**：读完仓库内索引后执行 `resolve`；对 `ready` 来源读取锁定版本的 `knowledge/index.md`，按同一三列规则和 `scope` 选择叶子。加载声明扩展为：

```text
已加载：CLAUDE.md；docs/harness/index.md、docs/knowledge/index.md、api/index.md；
外部：domain-kb@9c1e4b2（knowledge/index.md、systems/order-service.md、data/ownership.md）
```

**§2 各阶段**：

| 阶段 | 全域知识使用方式 |
|---|---|
| propose | 按需求涉及的系统和领域加载；用到的条目写入 Spec「知识引用」；锁定版本落后 `ref` 时只提示一行，不追问 |
| apply | 只加载 Spec「知识引用」列出的条目，读取 Spec 记录的提交，而非登记文件当前锁定版本 |
| archive | 加载被引用及与实现相关的条目，用于比对和生成回写候选 |

**§4 缓存**：外部来源以"来源 ID + 提交号"为缓存键。

**§6 边界**：`external-sources.yaml` 是配置文件，不是索引叶子；外部来源同样只能读取索引列出的文件。

## 8. 冲突与优先级

- **关于本仓库的事实**：代码 > 仓库内知识 > 全域知识。全域知识与代码不一致时以代码为准，并产出 `corrected` 回写候选。
- **关于其他系统的事实**：以全域知识为准。`inferred`、`disputed`、`candidate-deprecated` 条目不能作为决策唯一依据，决策树中须注明"依据为低置信全域知识"。
- 全域知识与仓库内知识冲突且无法用代码判定时，作为用户决策题展示，不由 Agent 取舍。

## 9. 与 Spec 绑定

`templates/spec.md.tpl` 与 `templates/workspace-spec.md.tpl` 在 Further Notes 下增加：

```markdown
### 知识引用
| 来源@提交 | 条目/文件 | 用途 |
|---|---|---|
| domain-kb@9c1e4b2… | GK-DATA-003（knowledge/data/ownership.md） | D-02 数据写入归属 |
```

- **Spec 自包含决策，知识引用只是出处**。Apply 时全域知识不可用只警告、不阻塞。
- 提交号位于 Spec 正文，被 `apply_spec_receipt_sha256` 覆盖；Apply 期间修改会触发现有 `BLOCKED:lite_spec_drift`，无需新增门禁。
- Apply 读取 Spec 记录的提交，中途执行 `pin` 不影响进行中的需求。

## 10. 回写闭环

### 10.1 Archive 新增 §3.2「全域知识回写建议」

插在 [`workflows/single/archive.md`](../helixharness/workflows/single/archive.md) §3"按需准备知识候选"之后，候选准备阶段只读。

触发来源：

- Spec「知识引用」中的条目被实现推翻 → `corrected` / `candidate-deprecated`；
- 本需求新产生的跨系统事实（新接口或事件依赖、数据归属变化）→ `added`；
- `inferred` 条目被代码和测试证实 → `reinforced`。

展示候选后让用户选择：

1. 在本机知识仓库新建分支并写入（来源 `ready` 且工作区干净时推荐）；
2. 只生成 outbox 补丁；
3. 跳过。

选择 1 或 2 都会写 outbox 存档。回写位于业务仓库之外，不进入 Review Scope，不需要 `authorize-knowledge`，不影响 `finalize-preflight`。回写失败或跳过都不阻断归档；统计只记录建议条数与选择，不记录内容。

### 10.2 建议格式与 outbox

Agent 提交建议 JSON，每项给出目标文件在基准提交上的**完整新内容**，由脚本计算差异，保证确定性：

```json
{
  "base_commit": "9c1e4b2…",
  "origin_repo": "order-service",
  "origin_feature": "cancel-order-refund",
  "changes": [
    {
      "path": "knowledge/data/ownership.md",
      "op": "update",
      "items": [{"id": "GK-DATA-003", "change": "corrected", "confidence": "high",
                 "evidence": ["order-service@5d7a:src/refund/RefundPolicy.java", "verify-report AC-03"]}],
      "content": "<完整新文件内容>"
    }
  ],
  "changelog_entry": "<追加到 changelog.md 的一节>"
}
```

`outbox` 在 `~/.helixharness/knowledge/outbox/<source>/<origin_repo>-<feature>-<date>/` 生成 `writeback.md`（建议表，模板 `templates/knowledge/writeback.md.tpl`）与相对 `base_commit` 的 `writeback.patch`。

### 10.3 分支写入：`writeback`

**前置条件**（任一不满足即拒绝，并退回 outbox 补丁）：

1. 来源状态为 `ready`，remote 身份一致；
2. 命令带 `--confirmed`，且由用户在本次 Archive 中明确选择；
3. 知识仓库工作区干净：`git status --porcelain` 为空，且不存在进行中的 merge、rebase、cherry-pick、revert、bisect；
4. 基准提交为 Spec「知识引用」记录的提交，无引用时使用 `pinned_commit`，且本机存在该提交；
5. 分支名 `helix/writeback/<origin_repo>/<feature>-<yyyymmdd>` 不存在；已存在且内容与本次建议一致时幂等成功，否则拒绝。

**动作**：

1. 记录原分支或 HEAD；
2. `git switch -c <分支> <基准提交>`；
3. 只写入 `knowledge/` 下的文件与 `changelog.md`；拒绝目录穿越、符号链接和其他路径；
4. 在工作区运行 `lint`，报告结果但不回滚；
5. 不执行 `git add`、`commit`、`push`、`stash`、`reset`；中途失败保留现场并报告，不自动恢复。

**返回**：分支名、原分支、变更文件、lint 结果，以及供用户执行的后续命令：

```bash
git -C <kb-path> diff
git -C <kb-path> add knowledge changelog.md && git -C <kb-path> commit -m "knowledge: <feature> writeback"
git -C <kb-path> push -u origin <branch>   # 随后发起 PR
git -C <kb-path> switch <原分支>
```

宿主沙箱可能禁止写入工作区外的知识仓库；被拒绝时提示用户授权或改用 outbox 补丁，不绕过限制。

### 10.4 知识仓库维护 Skill

新增辅助 Skill `domain-knowledge`（与 brainstorming、git-diff-impact 相同的独立模式，不创建 feature、不推进研发阶段），在知识仓库中使用：读取 outbox 或回写分支、检测冲突、推进条目状态、更新 `changelog.md` 与 `source-index.md`、运行 `lint`。规则：不默默覆盖冲突、不删除过时知识（标记 `deprecated` / `superseded`），影响职责边界或数据归属的修改先询问用户。

## 11. Workspace 集成

1. **Init**：根目录登记全域来源时，`service-catalog.yaml` 每个服务增加 `system_id`；`service-graph.md` 中已在全域知识确认的关系标注条目出处，未收录或不一致的关系进入 `uncertain_edges` 并生成回写候选；根目录知识文件头部注明"Workspace 视图，事实正文以 domain-kb 为准"。
2. **Propose**：根 Spec「知识引用」由 Coordinator 确定，被 `workspace_contract_sha256` 覆盖；子仓通过 RepoJob 继承根 Spec 的提交。子仓登记文件锁定版本不同时，本需求以根 Spec 为准并警告。
3. **Archive**：Coordinator 汇总各子仓回写候选，按条目 ID 去重；同一条目建议矛盾时标为 `disputed`。只生成一个回写分支：`helix/writeback/workspace-<workspace>/<feature>-<yyyymmdd>`。

## 12. 安全与隐私

- 不自动联网；`commit_missing` 只提示 fetch 命令；
- `remote` 与本机映射禁止携带凭据；
- 读取禁止目录穿越与符号链接，只读索引文件，单次有大小上限；
- 回写只写知识仓库 `knowledge/` 与 `changelog.md`，不提交、不推送；
- 统计与反馈不含知识正文、条目内容或本机路径；
- 无权限的用户得到 `not_configured` / `unavailable`，降级后正常使用 HelixHarness。

## 13. 改动清单

**新增**

- `scripts/knowledge_sources.py`、`scripts/tests/test_knowledge_sources.py`
- `reference/domain-knowledge-protocol.md`（协议正文）
- `templates/knowledge/external-sources.yaml.tpl`、`templates/knowledge/writeback.md.tpl`
- `templates/domain-kb/`（知识仓库骨架：`KNOWLEDGE.md`、`knowledge/index.md`、条目示例）
- `skills/domain-knowledge/SKILL.md` 及 Codex、Cursor 入口投影；Claude Code、Qoder 与 OpenCode 直接发现根 `skills/`

**修改**

- `reference/loading-protocol.md`：§1、§2、§4、§6
- `workflows/single/propose.md`：加载声明；Spec 写入「知识引用」
- `workflows/single/apply.md`：§2 按 Spec 引用加载
- `workflows/single/archive.md`：新增 §3.2
- `workflows/workspace/propose.md`、`workflows/workspace/archive.md`
- `agents/init-workspace-bootstrap.md`、`commands/init.md`（`--knowledge-source`）
- `commands/config.md`、`scripts/user_config.py`（`--knowledge-source-path`）
- `templates/spec.md.tpl`、`templates/workspace-spec.md.tpl`、`templates/project-entry.md.tpl`、`templates/workspace-entry.md.tpl`
- `README.md`、`docs/user-guide.md`、`docs/user-guide.zh-CN.md`、`docs/workflow-architecture.md`（实现后更新，中英文同步）

## 14. 测试计划

- **脚本单测**：登记文件解析（格式错误、多来源）；各状态判定（临时 Git 仓库构造锁定提交缺失、remote 不一致等）；`read` 拒绝未索引文件、目录穿越与符号链接；大小上限；`pin` 只改目标字段；`outbox` 补丁可对 `base_commit` 干净 `git apply`；`lint` 各规则。
- **writeback 单测**：工作区不干净、进行中操作、分支已存在（幂等与冲突）、路径越界、符号链接被拒绝；成功后分支基于基准提交、仅目标文件变化、无新提交、原分支被正确报告。
- **兼容回归**：无 `external-sources.yaml` 时，`test_workflow.py`、`test_workspace.py`、`test_reference_contracts.py` 等原样通过。
- **契约测试**：`test_reference_contracts.py` 断言加载协议、Spec 模板与工作流的新增关键约束。
- **收据回归**：Apply 期间修改 Spec「知识引用」提交号触发 `lite_spec_drift`。
- **多宿主**：新 Skill 在各宿主的入口投影测试与 `opencode/tests`。

## 15. 分阶段实施

| 阶段 | 内容 | 对现有流程影响 | 进度 |
|---|---|---|---|
| P0 | 知识仓库规范、骨架模板、`lint`；从现有架构文档迁移首批全域知识 | 无 | 已实现（`scaffold`、`lint`）；首批知识迁移由各团队在自己的知识仓库完成 |
| P1 | 登记文件、本机映射、`resolve` / `index` / `read` / `pin`；加载协议与 Propose 接入；Spec「知识引用」 | 仅登记后生效 | 已实现 |
| P2 | Apply 按 Spec 引用加载 | 仅登记后生效 | 已实现 |
| P3 | Archive 回写：`outbox`、`writeback`；`domain-knowledge` 维护 Skill | 不阻断归档 | 已实现 |
| P4 | Workspace Init / Propose / Archive 集成 | 仅登记后生效 | 已实现 |

P1 完成即可获得主要价值：Propose 能看到跨系统事实，且读取版本可复现。

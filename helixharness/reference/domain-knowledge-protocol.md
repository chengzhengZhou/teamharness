# 全域知识源协议

本文件是全域知识源的唯一约定：登记、本机映射、只读加载、Spec 引用、回写建议、Workspace 集成和知识仓库规范。设计背景见仓库
`docs/global-knowledge-design.zh-CN.md`。所有操作通过捆绑脚本执行：

```text
{helix_python} "{plugin_root}/scripts/knowledge_sources.py" <subcommand> ...
```

## 1. 定位与边界

- 全域知识源是一个独立 Git 知识仓库，保存跨系统事实：系统目录与职责、跨系统流程、数据归属、统一术语、跨系统 ADR。
- 当前版本只支持**一个**来源，只读取其 `knowledge/` 目录；`harness/` 预留，不读取，组织级约束仍放在各仓库 `docs/harness/`。
- 读取一律使用 `git show <提交>:<路径>`，按锁定提交复现，不依赖也不修改本机工作区。
- 不联网、不 fetch、不提交或推送知识仓库；不新增公共命令。唯一的知识仓库写入是第 10 节经用户选择的回写分支：只新建分支并写入工作区文件，不暂存、不提交、不推送。
- 未登记来源的项目，所有工作流行为与本协议出现前完全一致。
- Workspace 根目录与单仓使用同一登记文件格式，集成规则见第 11 节。

## 2. 归属规则

事实由谁负责、在哪里变化，知识就放在哪里；同一事实只在一处保留正文。

| 层级 | 位置 | 内容 |
| --- | --- | --- |
| 全域知识 | 知识仓库 `knowledge/` | 跨系统事实，条目编号 `GK-<类别>-NNN` |
| 仓库内知识与约束 | 业务仓库 `docs/knowledge/`、`docs/harness/` | 本仓接口、表结构、领域模型、内部流程、工程规范 |
| 需求 | `docs/specs/active/<feature>/` | 本次契约与决策，只引用全域条目 |

## 3. 登记文件

业务仓库 `docs/knowledge/external-sources.yaml` 随仓库提交。它是配置文件，不是索引叶子，不出现在 `docs/knowledge/index.md` 中。格式受限，由脚本解析：

```yaml
version: 1
sources:
  - id: domain-kb                      # 小写字母、数字、. _ -
    remote: git@git.example.com:arch/domain-knowledge.git
    ref: main
    pinned_commit: <40 位提交号或留空>
    scope:                             # 可选
      systems: [order-service, payment-service]
    required: false                    # 默认 false
```

- `remote` 只用于身份校验：必须是共享仓库地址，不得包含凭据、查询参数、fragment 或本机路径。
- `pinned_commit` 留空表示未锁定；锁定只通过 `pin` 子命令修改。
- `scope.systems` 过滤索引中 `systems/<id>.md` 或 `systems/<id>/` 行，其他行不受影响。
- `required: true` 时来源不可用会阻断 Propose；默认 `false`，降级继续。
- 登记通过 `/helix:init --knowledge-source <id>=<remote>[@<ref>]` 生成（见 `commands/init.md`），也可按 `templates/knowledge/external-sources.yaml.tpl` 手工创建。

## 4. 本机映射

每台机器在 `HELIXHARNESS_KNOWLEDGE_HOME`（默认 `~/.helixharness/knowledge`）的 `config.json` 中把来源 ID 映射到本机检出路径，通过 `/helix:config --knowledge-source-path <id>=<absolute-path>` 设置。该路径只在会话中使用，不得写入业务仓库、Spec、证据或统计。

## 5. 子命令

| 子命令 | 作用 | 退出码 |
| --- | --- | --- |
| `resolve --repo-root R` | 返回登记状态、锁定与有效提交、落后提交数 | 0；参数错误 2 |
| `index --repo-root R [--commit C]` | 返回有效提交（或 `C`）上 `knowledge/index.md` 的行，已按 scope 过滤 | 0；来源不可用 2 |
| `read --repo-root R --path P [--commit C] [--max-bytes N]` | 读取索引列出的 `knowledge/` 文件，超出上限时 `truncated=true` | 0；拒绝 2 |
| `declare --repo-root R --source-spec S [--required] --user-confirmed` | 生成登记文件；已存在或缺少 `docs/knowledge/index.md` 时拒绝 | 0；拒绝 2 |
| `pin --repo-root R [--to REF] --user-confirmed` | 把 `pinned_commit` 更新为 `REF`（默认 `ref` 的本机最新提交），只改该字段 | 0；拒绝 2 |
| `lint --kb-root K [--stale-days N]` | 知识仓库质量检查 | 0 通过；1 有错误；2 参数错误 |
| `scaffold --kb-root K` | 在空目录生成知识仓库骨架（不执行 git init） | 0；拒绝 2 |
| `spec-refs --repo-root R --spec S` | 解析 Spec「知识引用」表（忽略 HTML 注释与代码块），返回来源、完整提交、条目与文件 | 0；拒绝 2 |
| `outbox --repo-root R --suggestions F [--date D]` | 校验回写建议，在本机 outbox 生成建议表与相对基准提交的补丁 | 0；拒绝 2 |
| `writeback --repo-root R --suggestions F --confirmed [--date D]` | 先写 outbox，再在本机知识仓库新建回写分支并写入文件 | 0；拒绝 2（附 `outbox`） |

`read` 只接受 `knowledge/index.md` 或该提交索引（按 scope 过滤后）列出的文件与目录下的文件；拒绝目录穿越、符号链接、子模块和非普通文件。`index` / `read` 传入 `--commit` 时只要求本机仓库已配置且身份一致（`ready`、`unpinned`、`commit_missing`、`index_missing` 均可），以便按 Spec 记录的提交复现，不受后续 `pin` 影响。`declare` 与 `pin` 修改的是业务仓库文件，由用户自行提交。

## 6. 状态与降级

| `status` | 含义 | 处理 |
| --- | --- | --- |
| `not_declared` | 无登记文件 | 不提及全域知识，行为与现状一致 |
| `ready` | 锁定提交可读 | 正常加载 |
| `unpinned` | 未锁定，使用 `ref` 的本机最新提交 | 正常加载；Spec 必须记录实际提交 |
| `not_configured` | 本机未配置路径 | 降级，提示 `hint` 中的配置命令 |
| `unavailable` | 本机路径不是 Git 仓库根目录 | 降级 |
| `identity_mismatch` | 本机仓库没有与 `remote` 一致的远端 | 降级，不读取 |
| `commit_missing` | 本机缺少锁定提交或 `ref` | 降级，提示 `hint` 中的 fetch 命令，由用户执行 |
| `index_missing` | 有效提交缺少 `knowledge/index.md` | 降级 |
| `invalid_manifest` | 登记文件格式错误或来源多于一个 | 降级并报告错误 |

`usable=true` 仅对应 `ready` 与 `unpinned`。降级时声明 `全域知识不可用：<status>`，只按仓库内事实继续，涉及其他系统的事实在需求决策中标为待确认；不得猜测全域知识内容，也不得自动运行 fetch、config 或 pin。只有 `blocking=true`（来源 `required: true` 且不可用）时，Propose 以 `blocked + prerequisite_missing` 结束。`ready` 且 `behind>0` 时只提示一行“锁定版本落后 `ref` N 个提交，可执行 pin 更新”，不追问、不自动更新。

## 7. Propose 使用

1. 读取仓库内索引后执行 `resolve`。`not_declared` 时跳过本节。
2. `usable=true` 时执行 `index`，按与仓库内索引相同的三列规则，结合需求、已确认决策和涉及的系统选择叶子，用 `read` 读取。不得绕过 `index` 按路径猜测读取。
3. 加载声明追加外部来源，提交号可用 7～12 位缩写：`外部：domain-kb@9c1e4b2（knowledge/index.md、systems/order-service.md）`；不可用时声明 `外部：domain-kb 不可用（not_configured）`。
4. 事实优先级：
   - 关于当前仓库的事实：代码、配置、测试、DDL/migration > 仓库内知识 > 全域知识。全域知识与代码不一致时以代码为准，并在共享理解和 Spec Further Notes 中记录该差异。
   - 关于其他系统的事实：以全域知识为准；状态为 `inferred`、`disputed`、`candidate-deprecated` 或置信度 `low` 的条目不能作为决策唯一依据，提问时注明“依据为低置信全域知识”。
   - 全域知识与仓库内知识冲突且无法由代码判定时，作为需求决策交给用户。
5. 引用全域事实的问题，事实来源写成 `domain-kb@<短提交>:<条目编号或文件>`。
6. 正式 Spec 记录本次实际依赖的条目（见第 8 节）。没有用到任何条目时不写该节。

## 8. Spec「知识引用」

在 Spec 的 Further Notes 下增加：

```markdown
### 知识引用
| 来源@提交 | 条目/文件 | 用途 |
|---|---|---|
| domain-kb@<完整 40 位提交号> | GK-DATA-003（knowledge/data/ownership.md） | D-02 数据写入归属 |
```

- 必须使用 `index` / `read` 返回的完整提交号，不写本机路径。
- Spec 必须自包含全部决策；知识引用只说明出处。被引用的事实如影响行为，应同时体现在 AC 或 `D-NN` 中。
- 该节属于 Spec 正文，受 Apply Spec 收据保护；Apply 期间修改会触发既有的 `BLOCKED:lite_spec_drift`。

## 9. Apply 使用

Apply 以 Spec 为唯一实现依据，全域知识只用于理解 Spec 引用的上下文，不得据此改变 AC 或 `D-NN`。

1. 读取仓库内索引后执行 `spec-refs --repo-root "{repo_root}" --spec "docs/specs/active/{feature}/spec.md"`。`refs` 为空时跳过本节且不提及全域知识；`invalid` 非空时提示该行无法复现并忽略。
2. 只加载 Spec 引用的内容：对每个引用行用 `read --commit <记录的提交>` 读取 `paths` 中的文件；只有条目编号时，先用 `index --commit <记录的提交>` 定位所在文件。不得读取未被引用的全域知识，也不得改用登记文件当前锁定的提交，因此 Apply 期间执行 `pin` 不影响进行中的需求。
3. 加载声明追加 `外部：<来源>@<短提交>（<文件>）`；不可用时声明 `外部：<来源> 不可用（<reason>）` 并按 Spec 继续。Apply 中全域知识不可用**永不阻断**，`required: true` 也一样。
4. 缓存键为“来源 ID + 提交号”，同一会话内已读取的内容不重复读取。
5. 代码事实与被引用条目不一致时以代码为准、按 Spec 实现，并在 Evidence 的备注中记录条目编号与差异摘要（不复制知识正文），供 Archive 生成回写建议；不得修改 Spec 的「知识引用」来回避差异。

## 10. Archive 回写建议

Archive 在仓库内知识候选之后、正常归档之前，按需准备全域知识回写建议。整个步骤位于业务仓库之外：不进入 Review Scope，不使用 `authorize-knowledge`，不影响 `finalize-preflight`；失败、跳过或来源不可用都**不阻断归档**。

1. **触发条件**：登记状态不是 `not_declared`，或 Spec 存在「知识引用」。否则跳过且不提及。中断恢复（`archive_state=finalizing`）时跳过。
2. **基准提交**：`spec-refs` 返回 `consistent=true` 且有引用时，使用引用的提交；没有引用或引用了多个不同提交时，使用 `resolve` 的 `effective_commit`（状态需为 `ready`）并说明。无法取得基准提交时跳过并说明原因。
3. **加载**：读取被引用条目，以及与实现直接相关的条目（通过基准提交上的 `index` 选择），只为比对。
4. **候选来源**（仅基于 spec、tasks、evidence 和当前代码事实）：
   - 被引用条目被实现推翻 → `corrected` 或 `candidate-deprecated`；
   - 本需求新产生的跨系统事实（新接口或事件依赖、数据归属变化）→ `added`；
   - `inferred` 条目被代码和测试证实 → `reinforced`；
   - 证据互相矛盾 → `disputed`。
   不得把仅属于本仓库的事实写入全域知识；不得删除条目，过时条目只标记状态。
5. **展示与选择**：列出每条建议（条目、变更类型、置信度、证据、目标文件），通过 Host Kit 的 `ask_user` 让用户选择：
   1. 在本机知识仓库新建分支并写入（仅当来源为 `ready` 时推荐）；
   2. 只生成 outbox 补丁；
   3. 跳过。
   没有候选时不提问，只说明“无全域知识回写建议”。Loop 授权、提交或推送授权都不能代替此选择。
6. **建议 JSON**：每个变更给出目标文件在基准提交上的完整新内容，由脚本计算差异：

   ```json
   {
     "source": "domain-kb",
     "base_commit": "<40 位提交>",
     "origin_repo": "<业务仓库标识，仅字母数字 . _ ->",
     "origin_feature": "<feature>",
     "changes": [
       {"path": "knowledge/data/ownership.md", "op": "update",
        "items": [{"id": "GK-DATA-003", "change": "corrected", "confidence": "high",
                   "evidence": ["order-service@5d7a1c2:src/refund/Policy.java", "verify-report AC-03"]}],
        "content": "<完整新文件内容>"}
     ],
     "changelog_entry": "<追加到 changelog.md 的一节>"
   }
   ```

   `path` 只能位于 `knowledge/` 下；`op=add` 要求基准提交上不存在该文件，`op=update` 要求存在。内容和证据不得包含本机路径或带凭据的地址。建议 JSON 通过标准输入传入（`--suggestions -`），不得写入业务仓库或知识仓库。
7. **执行**：
   - 选择 1：`writeback --repo-root "{repo_root}" --suggestions - --confirmed`。脚本先写 outbox，再在知识仓库校验：来源为 `ready` 且身份一致；工作区干净（含未跟踪文件）且无进行中的 merge、rebase、cherry-pick、revert、bisect；分支 `helix/writeback/<origin_repo>/<feature>-<yyyymmdd>` 不存在（已存在且内容一致时幂等成功）。随后 `git switch -c` 到基准提交，只写 `knowledge/` 与 `changelog.md`，运行 `lint` 并报告结果。不执行 `add`、`commit`、`push`、`stash`、`reset`；中途失败保留现场。退出 2 时按 `reason` 说明，并告知返回中的 `outbox` 位置。
   - 选择 2：`outbox --repo-root "{repo_root}" --suggestions -`，在 `HELIXHARNESS_KNOWLEDGE_HOME/outbox/<来源>/<origin_repo>-<feature>-<yyyymmdd>/` 生成 `suggestions.json`、`writeback.md` 与 `writeback.patch`。
   - 宿主沙箱禁止写入知识仓库或 outbox 时，说明被拒绝的操作，建议用户授权或改选 outbox，不绕过限制。
8. **回执**：展示分支名、原分支、变更文件、lint 结果，以及脚本返回的 `next_commands`（查看差异、提交、推送并发起评审、切回原分支），由用户自行执行。
9. **统计**：执行 `metrics.py ... trace-event --stage archive --event-id knowledge_writeback --kind gate`，选择 1 或 2 成功为 `--status passed --reason-code writeback_branch|writeback_outbox`，跳过或无候选为 `--status skipped --reason-code writeback_skipped|writeback_none`，失败为 `--status failed --reason-code <reason>`。只记录选择与结果，不记录条目、内容或路径；trace 失败只输出 warning。

## 11. Workspace 集成

Workspace 根目录同样通过 `/helix:init --knowledge-source` 登记（要求根目录已有 `docs/knowledge/index.md`），读取命令以 `--repo-root "{workspace_root}"` 执行。

1. **Init**：根目录已登记且可用时，`init --workspace`（含 `--refresh`）在 `service-catalog.yaml` 的服务条目上补充 `system_id`（取自全域 `system-catalog.yaml`，无法对应时留空）；`service-graph.md` 中已被全域条目确认的关系注明出处 `来源@短提交:条目`，全域未收录或不一致的关系进入 `uncertain_edges`；根目录知识文件头部注明“Workspace 视图，跨系统事实正文以全域知识源为准”。未登记时行为不变。
2. **Propose**：Coordinator 按第 7 节加载全域知识，用到的条目写入根 Spec 的「知识引用」；该节属于根 Spec 正文，受 `workspace_contract_sha256` 保护。Repo Handoff 上下文携带与该仓相关的引用行；子仓 Single Propose 只把相关行原样写入自己的 Spec，需要读取时使用 `--repo-root "{workspace_root}" --commit <根 Spec 记录的提交>`，不再独立选择版本。子仓自身登记文件锁定的提交不同时，以根 Spec 为准并提示一行。
3. **Apply**：子仓按第 9 节读取自身 Spec 的引用；本仓未登记时改用 Workspace 根的登记执行读取。
4. **Archive**：Spec 带 `workspace_repo` 的子仓在 Single Archive 中跳过第 10 节，只在回复中列出候选摘要（条目、变更类型、证据）供 Coordinator 汇总。所有子仓归档完成、根 Spec 移动之前，Coordinator 执行一次第 10 节：按条目编号去重；同一条目的建议互相矛盾时标为 `disputed`；`origin_repo` 使用 `workspace-<Workspace 根目录名>`，因此只生成一个分支 `helix/writeback/workspace-<name>/<feature>-<yyyymmdd>`。

## 12. 知识仓库规范

骨架见 `templates/domain-kb/`，可用 `scaffold` 生成：

```text
KNOWLEDGE.md            # 必须含 schema_version: 1
knowledge/index.md      # | 文件/目录 | 定位 | 加载时机 | 三列索引，路径相对 knowledge/
knowledge/system-catalog.yaml
knowledge/systems/ flows/ data/ glossary.md decisions/ADR-NNNN-*.md
harness/                # 预留
source-index.md         # | 来源 ID | ... |，ID 形如 SRC-NNN
changelog.md
```

条目使用 `## GK-<类别>-NNN 标题`，并列出：

```markdown
- 状态: active        # active | inferred | disputed | candidate-deprecated | deprecated | superseded
- 置信度: high        # high | medium | low
- 来源: SRC-012, ADR-0007
- 最近核验: 2026-11-18 (SRC-012@9c1e4b2)
- 替代: —             # superseded 时必须写替代条目
```

也接受英文键 `Status`、`Confidence`、`Sources`、`Last verified`、`Superseded by`。`lint` 检查：`KNOWLEDGE.md` 与 schema 版本；索引格式、索引目标存在且没有未索引的叶子；条目编号唯一、必填字段、状态与置信度枚举、来源可在 `source-index.md` 或 `knowledge/decisions/` 找到、`superseded` 的替代条目存在；不含本机绝对路径或带凭据的地址；Markdown 相对链接可解析且不越出仓库；`--stale-days` 列出超期未核验的条目（警告）。

## 13. 安全与隐私

- 统计、反馈和证据中不得包含知识正文、条目内容或本机路径；Spec 只记录来源 ID、提交号和条目编号。
- 只读取已登记、身份一致的本机仓库中被索引的文件，单次读取有大小上限。
- 无权限或未配置的用户得到降级状态，不影响其他研发流程。
- 回写只写本机知识仓库的 `knowledge/` 与 `changelog.md`（新分支）和本机 outbox；不暂存、不提交、不推送，也不修改业务仓库。
- 建议 JSON 与 outbox 拒绝本机路径和带凭据的地址；`next_commands` 中的本机路径只在当次回复展示，不写入 Spec、证据或统计。

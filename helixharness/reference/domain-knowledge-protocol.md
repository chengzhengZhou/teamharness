# 全域知识源协议

本文件是全域知识源的唯一约定：登记、本机映射、只读加载、Spec 引用和知识仓库规范。设计背景见仓库
`docs/global-knowledge-design.zh-CN.md`。所有操作通过捆绑脚本执行：

```text
{helix_python} "{plugin_root}/scripts/knowledge_sources.py" <subcommand> ...
```

## 1. 定位与边界

- 全域知识源是一个独立 Git 知识仓库，保存跨系统事实：系统目录与职责、跨系统流程、数据归属、统一术语、跨系统 ADR。
- 当前版本只支持**一个**来源，只读取其 `knowledge/` 目录；`harness/` 预留，不读取，组织级约束仍放在各仓库 `docs/harness/`。
- 读取一律使用 `git show <提交>:<路径>`，按锁定提交复现，不依赖也不修改本机工作区。
- 不联网、不 fetch、不修改、提交或推送知识仓库；不新增公共命令。
- 未登记来源的项目，所有工作流行为与本协议出现前完全一致。
- Workspace 根目录暂不支持登记；回写建议与 Workspace 集成尚未实现。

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
| `declare --repo-root R --source-spec S [--required] --user-confirmed` | 生成登记文件；已存在、Workspace 根或缺少 `docs/knowledge/index.md` 时拒绝 | 0；拒绝 2 |
| `pin --repo-root R [--to REF] --user-confirmed` | 把 `pinned_commit` 更新为 `REF`（默认 `ref` 的本机最新提交），只改该字段 | 0；拒绝 2 |
| `lint --kb-root K [--stale-days N]` | 知识仓库质量检查 | 0 通过；1 有错误；2 参数错误 |
| `scaffold --kb-root K` | 在空目录生成知识仓库骨架（不执行 git init） | 0；拒绝 2 |

`read` 只接受 `knowledge/index.md` 或该提交索引（按 scope 过滤后）列出的文件与目录下的文件；拒绝目录穿越、符号链接、子模块和非普通文件。`declare` 与 `pin` 修改的是业务仓库文件，由用户自行提交。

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

## 9. Apply 与 Archive

当前版本的 Apply 与 Archive 不加载全域知识，以 Spec 为唯一实现依据；Archive 的知识候选只更新仓库内 `docs/knowledge/`，不修改知识仓库。发现全域知识可能过时，只在 Archive 回复中提示用户联系知识仓库维护人。

## 10. 知识仓库规范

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

## 11. 安全与隐私

- 统计、反馈和证据中不得包含知识正文、条目内容或本机路径；Spec 只记录来源 ID、提交号和条目编号。
- 只读取已登记、身份一致的本机仓库中被索引的文件，单次读取有大小上限。
- 无权限或未配置的用户得到降级状态，不影响其他研发流程。

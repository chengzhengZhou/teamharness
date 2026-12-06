# 按需加载协议

本文件是项目入口与 harness/knowledge 加载行为的唯一约定。会话内已读过且文件未变化时可沿用。

## 项目入口

使用当前宿主原生注入的根级项目入口；已注入即视为已加载，不为制造记录重复读取。未注入时只检查 Host Kit 声明的根级入口路径，不搜索其他宿主或旧版本入口。缺失或冲突时声明实际路径和原因，按索引与当前代码事实调查，不自动运行 Init 或其他命令。

## 1. 通用加载流程

1. 读取 `docs/harness/index.md` 和 `docs/knowledge/index.md`（Archive 仅 knowledge）；每个目录树只有一个导航根索引。
2. 依据“文件/目录、定位、加载时机”三列表头逐行评估，只读取命中的叶子及本阶段必读项。索引缺失或格式不符时明确说明，依据代码事实调查；不猜旧格式字段，也不自动修改索引。
3. 存在 `docs/knowledge/external-sources.yaml`，或 Apply / Archive 的 Spec 含「知识引用」时，按第 7 节加载全域知识源。
4. 首次及变更重读后声明 `已加载：<实际项目入口路径及状态；索引、叶子>`，加载全域知识时追加 `外部：<来源>@<提交>（<索引与叶子>）` 或不可用原因；未变化时声明沿用的具体范围。

## 2. 评估依据

| 命令阶段 | 判断依据 |
|---------|---------|
| propose | 当前需求、已确认决策与 Spec 涉及领域 |
| apply | 已确认 Spec、Tasks 和当前 task 的技术领域；每个 task 开始前重新评估 |
| archive | 不加载 harness；knowledge 按实际实现、验证报告及知识更新范围选择 |

## 3. 「必读」项

加载时机列含"必读"字样（如 `propose/review 必读`）→ 对应命令阶段直接加载，不走条件判断。

---

## 4. 时间戳缓存（会话内去重）

1. 首次加载后，用 `find` + `stat` 取目标目录最新修改时间作为快照
2. 后续同一目录再次加载前先比较时间戳：
   - **未变** → 跳过，声明"沿用已加载内容（文件未变更）"
   - **已变** → 重读变更文件并更新快照
3. 全域知识源按“来源 ID + 提交号”缓存：提交号未变即沿用已读内容，不以本机工作区时间戳判断。

---

## 5. index.md 格式规范

每个目录树只有一个根 index.md，使用统一三列表格，直接索引所有叶子文件（含子目录下的文件）：

```markdown
| 文件/目录 | 定位 | 加载时机 |
|-----------|------|---------|
| invariants/biz.md | 业务不变量 | 涉及业务规则/状态流转时 |
| infrastructure/database.md | 数据库规范 | 涉及数据表/SQL/DDL时 |
| api/index.md | 接口总览 | 涉及HTTP接口/REST/RPC时 |
```

**加载时机填写**：使用"涉及 X/Y/Z 时"格式，关键词用 `/` 分隔。特殊标记：`必读`、`apply 阶段始终加载`。

**全局约束摘要**（仅 `docs/harness/index.md`）：索引表之外额外列出 3-5 条最关键跨域约束，无需下钻即可获得。

---

## 6. 边界与例外

- **未索引文件** — 不属于标准读取集，不会被加载。Agent 不得跳过 index 凭路径猜测读取
- **`docs/specs/**`** — 由命令工作流直接指定读取，不走 index 机制
- **`docs/hooks/**`** — 由命令直接指定读取，不走 index 机制
- 本协议只管 `docs/harness/` 和 `docs/knowledge/` 两个目录树，以及第 7 节登记的全域知识源
- **`docs/knowledge/external-sources.yaml`** — 全域知识源登记配置，不是索引叶子，不出现在 index 中
- **子目录下的内容文件**（如 `api/index.md`、`database/index.md`）— 它们是 scan agent 的产出物，被根 index 当作普通叶子文件索引，不具备导航索引职责

## 7. 全域知识源

完整规则见 `reference/domain-knowledge-protocol.md`，本节只规定加载时机：

1. 各阶段的加载范围：

   | 阶段 | 入口 | 范围 |
   | --- | --- | --- |
   | propose | `resolve` | 按需求涉及的系统和领域，通过有效提交上的 `index` 选择叶子 |
   | apply | `spec-refs` | 只加载 Spec「知识引用」列出的条目，读取 Spec 记录的提交，不读取登记文件当前锁定版本 |
   | archive | `spec-refs` + `resolve` | 被引用条目及与实现相关的条目，仅用于比对并生成回写建议 |

   入口返回 `not_declared` 且 Spec 无引用时跳过本节，不提及全域知识。
2. 叶子只能来自 `index` 返回的行，只通过 `read` 读取（Apply、Archive 按记录的提交传 `--commit`）；不得凭路径猜测读取，也不得直接读取本机知识仓库工作区。
3. 不可用时声明原因并降级为只按仓库内事实或 Spec 继续；仅 Propose 在 `blocking=true` 时阻断，Apply 与 Archive 永不因全域知识阻断。
4. Archive 的仓库内知识候选仍只针对 `docs/knowledge/`；全域知识回写建议按 `reference/domain-knowledge-protocol.md` 第 10 节在业务仓库之外处理。

---
name: domain-knowledge
description: 维护全域知识仓库：合入 Archive 回写建议、检测冲突、推进条目状态并运行 lint。用户在知识仓库中主动调用时使用，无需 HelixHarness feature。
disable-model-invocation: true
---

# 全域知识仓库维护

这是按需调用的独立方法 Skill，在**全域知识仓库**（含 `KNOWLEDGE.md` 与 `knowledge/index.md` 的 Git 仓库）中使用。它不创建 feature、不启动统计、不推进研发阶段，也不修改任何业务仓库。完整约定见 `{plugin_root}/reference/domain-knowledge-protocol.md` 第 10、12、13 节（`reference/` 指插件根下的目录，不是本 Skill 旁的目录）。

> Runtime 硬门禁：在任何 Python 调用前，必须读取并执行 `{plugin_root}/reference/runtime-preflight.md`。返回 `runtime_unavailable` 时按其 fallback 规则处理，不得跳过运行时检查。

## 输入

用户可以用自然语言说明，或给出：

| 输入 | 含义 |
| --- | --- |
| 回写分支名，如 `helix/writeback/order-service/refund-flow-20261206` | 审阅 Archive 写入的分支，工作区改动未提交 |
| outbox 目录 | 含 `suggestions.json`、`writeback.md`、`writeback.patch`，默认位于 `~/.helixharness/knowledge/outbox/<来源>/` |
| `--kb-root <path>` | 知识仓库根目录；默认当前工作目录 |
| 条目编号或文件 | 只处理指定范围，例如核验或废弃某个条目 |
| `--stale-days N` | 列出超过 N 天未核验的条目 |

先确认 `--kb-root` 是 Git 仓库根且含 `KNOWLEDGE.md`；否则说明并停止。读取 `KNOWLEDGE.md`、`knowledge/index.md`、`source-index.md` 与 `changelog.md` 了解现状。

## 工作流

1. **确认工作区。** 执行 `git status --short` 与 `git branch --show-current`。处理 outbox 时要求工作区干净；工作区已有与本次无关的改动时先列出，由用户决定是否继续，不自动 stash、reset 或 checkout。
2. **载入建议。**
   - 回写分支：用 `git diff` 查看未提交改动，结合分支名识别来源仓库与需求。
   - outbox：读取 `writeback.md` 与 `suggestions.json`，记录 `base_commit`。先执行 `git apply --check <writeback.patch>`；当前分支已偏离 `base_commit` 而无法干净应用时，不强行应用，改为按 `suggestions.json` 中每个文件的完整内容与当前版本逐条目手工合并。是否新建分支由用户决定，建议命名 `helix/writeback/...` 并基于当前主干。
3. **逐条目审阅。** 对每个建议条目对照当前文件判断：
   - 与当前事实一致或只是补充证据 → 可合入，更新“最近核验”和来源；
   - 与其他已合入的建议或当前正文冲突 → 标记冲突，列出双方证据，交由用户决定；无法判定时把条目状态改为 `disputed`，不得默默覆盖；
   - `added` → 检查条目编号在全库唯一，按类别分配下一个编号，必要时在 `knowledge/index.md` 增加三列索引行；
   - `corrected` / `candidate-deprecated` → 不删除原条目；被替代时把旧条目改为 `superseded` 并在“替代”中写新条目编号，确认废弃时改为 `deprecated`；
   - `reinforced` → `inferred` 条目在证据充分时提升为 `active`，并更新置信度。
   影响系统职责边界、数据归属或跨系统 ADR 的修改，先向用户确认再写入。
4. **登记来源。** 证据中出现的新代码仓库或文档，在 `source-index.md` 追加 `SRC-NNN`，只写共享标识、仓库内相对路径和核验版本；不得写本机路径或带凭据的地址。
5. **更新 changelog。** 在 `changelog.md` 记录本次合入的条目编号、变更类型、来源仓库与需求，未合入或改为 `disputed` 的条目单独列出原因。
6. **质量检查。** 执行：

   ```bash
   {helix_python} "{plugin_root}/scripts/knowledge_sources.py" lint --kb-root "{kb_root}" [--stale-days N]
   ```

   退出码 1 时逐条修复后重跑；不能修复的错误如实报告。`item_stale` 警告只列出，不自动改动核验日期。
7. **交付。** 只修改工作区文件，不暂存、不提交、不推送。最后给出 `git diff --stat`，并提示用户自行执行提交与推送、发起评审。

## 规则

- 只编辑 `knowledge/`、`source-index.md`、`changelog.md`；`KNOWLEDGE.md` 的结构说明和 `harness/` 只有用户明确要求时才修改。
- 不删除过时知识，只推进状态；不把单一业务仓库的内部细节（本仓接口字段、表结构、内部流程）写入全域知识。
- 低置信或单一来源的建议以 `inferred` 或 `low` 置信度合入，并注明待核验。
- 不联网、不 fetch；需要最新主干时提示用户自行更新。

## 输出

对话先给出结论，再列出：

- 已合入的条目（编号、变更、文件）；
- 冲突与 `disputed` 条目，以及需要用户决定的问题；
- 新增来源与 changelog 摘要；
- lint 结果；
- 用户需要自行执行的 Git 命令。

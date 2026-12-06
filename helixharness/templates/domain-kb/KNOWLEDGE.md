---
schema_version: 1
---

# 全域知识仓库

本仓库保存跨系统的业务与架构事实，是这些事实的唯一正文来源。各业务仓库通过
`docs/knowledge/external-sources.yaml` 登记并锁定本仓库的提交，只读加载；需求归档时产生的
修正建议经维护人评审后合入。

## 目录

| 路径 | 内容 |
| --- | --- |
| `knowledge/index.md` | 三列导航索引，所有知识文件都必须登记 |
| `knowledge/system-catalog.yaml` | 系统 ID、职责、维护团队、代码仓库标识 |
| `knowledge/systems/` | 每个系统的职责、边界与对外依赖 |
| `knowledge/flows/` | 跨系统业务流程 |
| `knowledge/data/` | 数据归属与读写路径 |
| `knowledge/glossary.md` | 统一业务术语 |
| `knowledge/decisions/` | 跨系统架构决策（ADR） |
| `harness/` | 预留给组织级约束，当前版本不读取 |
| `source-index.md` | 证据来源登记 |
| `changelog.md` | 每次合入的条目变更 |

## 条目规则

- 每个可引用事实使用 `## GK-<类别>-NNN 标题` 作为标题，编号全库唯一。
- 条目必须包含状态、置信度、来源和最近核验；状态取值 `active`、`inferred`、`disputed`、
  `candidate-deprecated`、`deprecated`、`superseded`，置信度取值 `high`、`medium`、`low`。
- 不删除过时条目，标记为 `deprecated` 或 `superseded`，后者在“替代”中写新条目编号。
- 只记录跨系统事实；单个系统内部的接口、表结构和实现细节留在该系统仓库。
- 不写本机绝对路径、带凭据的地址或未授权共享的资料。

## 贡献

1. 修改条目并同步 `knowledge/index.md`、`source-index.md` 与 `changelog.md`。
2. 运行 HelixHarness 插件中的 `scripts/knowledge_sources.py lint --kb-root .`。
3. 提交 PR，由对应目录的维护人评审。

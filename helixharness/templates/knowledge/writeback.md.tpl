# 全域知识回写建议

| 字段 | 值 |
| --- | --- |
| 知识源 | {source} |
| 基准提交 | {base_commit} |
| 来源仓库 | {origin_repo} |
| 来源需求 | {origin_feature} |
| 生成日期 | {date} |

## 条目变更

| 条目 | 变更 | 置信度 | 文件 | 证据 |
| --- | --- | --- | --- | --- |
{rows}

## 涉及文件

{files}

## changelog 追加内容

{changelog_entry}

## 处理方式

`writeback.patch` 相对基准提交生成。知识仓库维护人可在基准提交上执行
`git apply --check writeback.patch` 后应用，或使用 `domain-knowledge` Skill 合并、检测冲突并运行 lint。
本建议未经评审，不代表知识仓库的当前事实。

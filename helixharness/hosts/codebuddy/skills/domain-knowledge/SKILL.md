---
name: domain-knowledge
description: 维护全域知识仓库：合入 Archive 回写建议、检测冲突、推进条目状态并运行 lint。用户在知识仓库中主动调用时使用，无需 HelixHarness feature。
---

# CodeBuddy method projection: domain-knowledge

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `method`、名称 `domain-knowledge`，目标为 `skills/domain-knowledge/SKILL.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

---
name: git-diff-impact
description: 分析指定 Git 改动的调用链、业务影响和兼容性风险，生成影响报告。用户主动要求影响分析时单独使用，无需 HelixHarness feature。
---

# CodeBuddy method projection: git-diff-impact

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `method`、名称 `git-diff-impact`，目标为 `skills/git-diff-impact/SKILL.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

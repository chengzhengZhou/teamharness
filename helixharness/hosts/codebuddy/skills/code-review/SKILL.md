---
name: code-review
description: 为 HelixHarness Apply 评审固定比较点之后的代码变化；并行执行 Standards 与 Spec 两个独立评审轴，分轴报告结果，并按 HelixHarness 合同完成修复和复审。
---

# CodeBuddy method projection: code-review

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `method`、名称 `code-review`，目标为 `skills/code-review/SKILL.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

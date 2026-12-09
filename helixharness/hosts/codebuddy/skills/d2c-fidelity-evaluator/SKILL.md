---
name: d2c-fidelity-evaluator
description: Evaluate design-to-code fidelity for a generated page by comparing design inputs and implementation outputs. Use when the user provides or references a design screenshot, design DSL, source code, rendered page screenshot, and optionally a transparent design-over-render overlay image, and wants a restoration/fidelity percentage plus an actionable report that can drive the next D2C optimization pass.
---

# CodeBuddy method projection: d2c-fidelity-evaluator

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `method`、名称 `d2c-fidelity-evaluator`，目标为 `skills/d2c-fidelity-evaluator/SKILL.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

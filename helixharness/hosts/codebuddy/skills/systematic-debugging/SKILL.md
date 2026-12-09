---
name: systematic-debugging
description: 用户独立调用的调试工具。复现异常、缩小范围、验证假设并定位根因，按用户授权修复和验证，不由研发命令自动触发。
---

# CodeBuddy method projection: systematic-debugging

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `method`、名称 `systematic-debugging`，目标为 `skills/systematic-debugging/SKILL.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

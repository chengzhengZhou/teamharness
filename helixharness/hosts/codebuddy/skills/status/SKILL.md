---
name: status
description: "只读查看需求阶段、任务进度、阻塞原因和下一步命令。"
disable-model-invocation: true
---

# CodeBuddy command projection: status

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `command`、名称 `status`，目标为 `commands/status.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

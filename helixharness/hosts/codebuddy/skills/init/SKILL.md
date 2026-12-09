---
name: init
description: "HelixHarness 初始化入口。默认初始化单服务仓库；传入 --workspace 时初始化多仓 workspace，并生成 workspace registry 与服务关系基线；传入 --knowledge-source 时只登记全域知识源。"
disable-model-invocation: true
---

# CodeBuddy command projection: init

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `command`、名称 `init`，目标为 `commands/init.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

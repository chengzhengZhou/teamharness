---
name: update
description: "检查并升级 HelixHarness plugin。通过 Host Kit 识别安装版本、展示更新内容，并在用户授权后执行当前宿主的更新适配器。"
disable-model-invocation: true
---

# CodeBuddy command projection: update

本入口的安装根是宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或实际加载的本文件向上四级。不能验证时停止，不寻找其他版本。
完整执行该根下 `hosts/codebuddy/skill-entry.md`，入口类型 `command`、名称 `update`，目标为 `commands/update.md`。本入口不定义业务步骤。

## User Input

```text
$ARGUMENTS
```

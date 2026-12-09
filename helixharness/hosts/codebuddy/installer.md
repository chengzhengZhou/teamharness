# WorkBuddy Code CLI / CodeBuddy 预览版安装

首期目标为 macOS，需 Python 3.10+、Git 和支持插件的 WorkBuddy Code CLI。以下是按官方 CLI 插件规范提供的预览入口，不代表已完成原生客户端验收。IDE、Windows 与 Linux 不在本轮验收范围内。

在一次性 Git 测试项目中启动 CLI。开发时可使用 `codebuddy --plugin-dir /绝对路径/teamharness/helixharness`，仅对当前会话加载。也可在 CLI 对话内通过本地市场安装：

```text
/plugin marketplace add /绝对路径/teamharness
/plugin install helix@helixharness-marketplace
/reload-plugins
```

完整仓库的市场指向 `./helixharness`，独立插件副本则把插件根目录本身作为市场。只选择一个来源，不要同时使用 `--plugin-dir` 和市场安装。按宿主界面审阅 Hook，再开新会话。安装不需要平台服务。

## 验收检查

1. `SessionStart` 注入 `canonical_host_id: codebuddy`，根路径指向实际装载的插件副本；从 `/` 菜单逐项调用九个入口，确认 `/helix:status` 只读且 `/helix:propose` 参数（引号、换行和 `--loop`）没有丢失。菜单可见不等同于成功绑定。
2. 调用 `/helix:init`，核对单仓必需工件、`CODEBUDDY.md` 及 `.codebuddy/settings.json`。重复 Init 应保留已有条目，不增加重复 Hook。用原生写文件工具触发 `PostToolUse` 并核实两个巡检均执行；非零结果是否显示须在实际客户端上验证。Shell 写入不在该 Hook 的覆盖范围。
3. 在合成项目完成 Init → Propose → Apply → Archive，核查 Agent 派发、终态、审批及归档工件。多仓和 UT 单独验收；不以菜单、脚本成功退出或模型完成提示替代验收。

## 更新与卸载

HelixHarness 的 `/helix:update` 不执行 CodeBuddy 更新。市场版由用户通过宿主插件管理更新，之后重载并新开会话；源码版由用户更换源码后重新启动。更新后在项目内重跑 Init 以刷新本插件拥有的巡检绑定。卸载使用宿主管理入口，不删除用户的项目知识、需求或业务代码；如需停用项目巡检，仅移除已核对归属的 HelixHarness Hook 条目。

参考：[CLI 插件参考](https://www.codebuddy.ai/docs/zh/cli/plugins-reference)、[CLI 插件市场](https://www.codebuddy.cn/docs/cli/plugin-marketplaces)。

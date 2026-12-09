# CodeBuddy 生命周期适配

插件清单显式引用 `hosts/codebuddy/hooks.json`，只注册 `SessionStart`。入口按其实际位置固定选择 `codebuddy` 清单，输出 `hookSpecificOutput.additionalContext`；不使用其他宿主的环境注入文件，不读取转录路径，不采集或发送会话数据。

不注册 SessionEnd、Stop 或 Failure Hook。命令按公共合同完成业务阶段，不以会话结束或空闲作为完成依据。项目 `PostToolUse` 巡检由 `project-hooks.json` 独立声明，不拦截已完成的写入，也不取代命令的显式检查。不要启用不受信任的 frontmatter hooks 来补齐能力。

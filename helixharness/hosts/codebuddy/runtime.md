# CodeBuddy 宿主运行时

适用于 WorkBuddy Code CLI 预览适配，以当前工具面和权限为准，不假定 IDE 与 CLI 等价。使用 [入口绑定协议](skill-entry.md)，而不是用 CLI 名、兼容环境变量或其他宿主来推断当前安装。每次脚本调用复用预检通过的解释器与同一安装；命令参数不得覆盖已绑定的根路径。

| 逻辑动作 | WorkBuddy Code CLI 映射 |
|---|---|
| `read_file` | `Read` 读取绑定的绝对路径；大文件按行分段读完 |
| `edit_file` | `Write` / `Edit`，遵守权限和单写者约束，不假定 `MultiEdit` 可用 |
| `run_command` | `Bash`，安全引用绝对路径，消费真实退出状态；不以管道末端退出码替代原命令结果 |
| `invoke_skill` | 通过当前安装注册的 `helix:<skill>` Skill 加载；方法薄入口只执行共享正文，不加载其他宿主的前置 Hook |
| `spawn_job` / `wait_job` | 用当前实际暴露的 `Agent` 工具和回执，按 `resources.subagent_protocol` |
| `ask_user` | 用当前会话的结构化提问工具；不可用时用文本提问并结束当前轮等待真实答复，不代选 |
| `update_plan` | 如可用则使用 `TaskCreate` / `TaskUpdate` / `TaskList`；否则按公共合同维护当前 Feature 的 `tasks.md` |
| `stage_finish` | 通过公共业务完成门禁并核对真实工件。`telemetry=unsupported`，不作统计、授权或会话采集调用 |
| `project_entry` | 合并 `CODEBUDDY.md` 的受管块，不覆盖用户说明 |
| `project_hooks` | 父流程合并并核验 `.codebuddy/settings.json` 中真实生成的巡检；保留用户设置 |

项目巡检覆盖声明匹配器对应的成功写入类工具，不覆盖 `Bash` 写入；即使 Hook 无输出也不能视为检查通过。子任务不能越权修改项目入口设置或共享队列。D2C 的 Claude 技能级 Hook 不在本适配范围；本宿主不进入依赖这些 Hook 的 D2C 流程。

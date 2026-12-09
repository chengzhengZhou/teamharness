# CodeBuddy Skill 入口协议

1. `plugin_root` 来自当前 Skill 中由宿主展开的 `${CODEBUDDY_PLUGIN_ROOT}`，或从实际加载的 `hosts/codebuddy/skills/{name}/SKILL.md` 向上四级得到。SessionStart 已提供同一安装的 `canonical_host_id: codebuddy` 时，根路径必须一致。若没有可验证的绝对路径、身份不符或来源不一致，返回 `BLOCKED:helixharness_host_contract_invalid`，不扫描缓存或换用其他插件。
2. 完整读取 `reference/runtime-preflight.md`。使用绑定根下的 `scripts/runtime_preflight.sh` 按 `require && exec` 的方式显式执行 `scripts/host_runtime_cli.py resolve --platform codebuddy --expected-plugin-root "{plugin_root}"`；先通过预检，才使用预检所选解释器。不执行来自用户参数的命令。
3. 只接受根路径一致且 `status=resolved`、`host_id=codebuddy` 的结果。完整读取 `reference/host-runtime-protocol.md`、`reference/tool-semantics.md` 和回执中的 `resolved_resources.runtime`。后续动作复用已校验的根和解释器；传给子代理的资源使用绝对路径。
4. 公共命令：完整读取 `reference/workflow-projection-protocol.md` 和 `resolved_resources.command_projection` 指向的投影。确认入口与共享 `commands/{name}.md` 对应，再完整读取该契约。以本次调用的原始输入（包括引号、换行及 `--` 后的字面内容）作为 `$ARGUMENTS`，不猜测或重排；无法确定完整输入时先澄清。Router 选择正文后不重复路由。
5. 方法 Skill：不查公共命令投影；完整读取共享 `skills/{name}/SKILL.md` 的正文，忽略宿主专属 frontmatter。相对资源以共享方法目录为准，传递本次原始输入。不适配 `d-d2c`；依赖它的执行步骤应报告受阻，不借用其他宿主的 Hook。

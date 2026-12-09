# CodeBuddy UT 适配

```text
dispatch_mode: native_job
experience_write_mode: parent_finalize
runtime_handle_in_queue: false
permission_prepare: host_approval
permission_cleanup: not_required
```

只映射 [公共 UT 命令](../../commands/ut.md) 的派发和权限差异。按 `resources.subagent_protocol` 调用 `helix:unit-test-worker`，优先用前台终态，不在队列中持久化宿主句柄。确有权限要求时经当前宿主确认；拒绝、失败、取消时不改用其他工具绕过，也不改写全局配置。

Worker 读取公共角色正文，只写属于自己的临时目录、结果、缺陷工件和目标测试文件。父流程核验真实终态、实际写域、结果结构、测试与覆盖率后，串行归并共享经验；恢复时只采纳已验证工件，不以旧 `in_progress` 或工具回执代替终态。

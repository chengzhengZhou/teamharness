# CodeBuddy 子代理运行协议

```text
dispatch_mode: native_job
result_surface: single_terminal_message
write_scope_isolation: parent_enforced
resource_cleanup: not_required
```

- 用当前 `Agent` 工具派发逻辑 job。只使用工具实际暴露的角色与参数；插件角色按 `helix:<agent>` 查找。没有命名角色但有通用子代理时，可在公共合同允许的情况下把同一角色正文、工具约束与任务域显式交给通用子代理；角色权限不能保留时应阻断。
- `prompt` 必须自包含：写入实际 `plugin_root`、`host_manifest`、`prompt_source`、读写域、预期工件及校验。按公共合同并行派发互不冲突的 job；依赖项须等待真实终态及产物校验后才能放行。
- 默认消费前台调用返回的终态。只有当前工具明确支持时才用后台派发；以对应任务通知或宿主提供的状态查询为准，不用 `sleep`、文件轮询、转录或派发成功代替终态。失败或取消不能视为能力不可用。
- 工具白名单、权限 `mode` 或提示词不构成独立写域沙箱。父流程负责避免并行写域重叠，核查真实 diff 和工件；只读评审不得写入。越界、失败或非法产物停止后续派发。只有合同允许且确实缺少子代理能力时才内联，不降低独立评审门禁。

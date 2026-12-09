# CodeBuddy 工作流跳转

模式：`inline`。`propose --loop` 在当前会话按 Router 返回值顺序执行对应 Single 或 Workspace 正文，不尝试自动提交 `/helix:apply` 或通过再次调用入口重跑路由。保留当前 feature 与执行范围、阶段间审批、通过条件和实际工件；Apply 双轴独立评审不因宿主缺失能力而跳过。阶段终态以共享业务检查为准。

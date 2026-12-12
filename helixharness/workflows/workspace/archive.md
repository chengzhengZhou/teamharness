---
description: "Workspace Archive：strict 逆依赖调度各仓完整 Single Archive；adaptive 按交付回执逐仓归档。两者都是根概要设计最后归档。"
---

# Workspace Archive · Finalize

仅当公共 Router 返回 `execution_scope=workspace` 时执行本工作流。各 repo 独立归档自己的三工件；Workspace 根最后只归档一份概要设计 `spec.md`（adaptive 根随附 `delivery-receipt.md`）。

执行模式由根 Spec 的 `workspace_mode` 固定：`strict`（缺省）走第 1–4 节的逐仓完整 Single Archive；`adaptive` 走第 5 节的回执式归档。归档、提交、推送和发布是不同授权，不因选择 adaptive 而合并。

Workspace 根不维护独立 HelixHarness Ledger；各 repo 的统计由各自完整 Single Archive 收口（adaptive 模式无子仓 Single Archive，统计以回执中记录的脱敏命令与结果摘要为准）。根 feature 已 completed 时公共 Router 直接返回 `feature_already_archived`，不得借用单仓 `lite_archive_telemetry_recovery` 重启业务或统计。

第一次派发子仓前，必须完整读取并执行 `reference/workspace-repo-dispatch.md`、`reference/subagent-runtime-protocol.md` 与当前 Host Context 的 `resources.subagent_protocol`。`workspace-plan` 返回的结构化 RepoJob 是本流程的 Dispatch Contract；必须通过 Host Kit 的 `spawn_job` / `wait_job` 映射实际派发、校验 Router identity、等待原生终态并执行父级 completion check，不能把 slash-command 字符串当 shell 命令或仅展示给用户。

## 1. 聚合门禁与计划

执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-archive-preflight --feature "{feature}" --review-choice
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-plan --feature "{feature}" --command archive --review-choice
```

门禁要求根 Spec 为 `implemented|completed`，且每个子仓都满足 Single Archive preflight，或已经存在身份一致的 completed 三工件。根仍为 `implemented` 时，`--review-choice` 允许将仅有评审后内容变化的子仓派发到 Single Archive 处理用户选择；聚合结果会返回 `ready=false`、`decision_needed=review_scope_changed` 和 `pending_review_repos`，这只允许继续派发，不能据此移动根目录。其他门禁失败仍阻断。各子仓先按 Single Archive 对照本仓契约、上下游接口和依赖判断影响。只有仍有相关或影响未明的变化才展示 1～3 条摘要并等待明确选择，Loop 和提交／推送授权均不能代替直接归档确认。计划按 repo 依赖的逆序返回，避免先归档仍被消费者校验依赖的上游仓库。

生成 `workspace-plan --command archive` 时，必须从本轮 `workflow_arguments` 提取显式 `--commit` / `--no-commit` 并原样追加到上面的计划命令；没有 flag 时不追加。计划脚本把选择写入每个 RepoJob 的 `arguments` 与 `command`，不得在派发时剥离或用默认值覆盖。

`--no-commit` 由各子仓按 Single Archive 处理：将提交决定延后到归档后的最终选择，本身不授权 commit 或 push。已 completed 的子仓仍只校验并跳过，不补交历史文件。

## 2. 调度完整 Single Archive

对每个尚未完成的 repo，按 RepoJob 的 `ownership_root` 和 RepoJob Dispatch Contract 执行完整公共命令：

```text
{RepoJob.command}
```

子仓公共 Router 必须选择 `workflows/single/archive.md`。实现提交选择、精确 Apply Scope、知识授权、Git operation 检查、三工件移动、telemetry ledger 与 push 事实全部由该子仓自己的 Single Archive 负责。Coordinator 可以按 repo 分组汇总需要用户作出的同类选择，但授权边界仍是每个 repo 的精确 scope；不得跨仓合并 commit、使用 `git add -A` 或把某个 repo 的授权扩展到其他 repo。

本轮执行 Single Archive 的子仓必须处理其“最终交付选择”，不因统计关闭、记账失败或 Ledger 已提交而省略推送选项。子仓已 move 但交付选择尚未回答时仍返回 `needs_input`；父 Coordinator 按当前 Host Kit 取得真实回答后续跑同一个 job 的交付段，不因 completed 目录已存在而跳过这次待回答选择。只有选择已处理或明确取消交付后，子任务才返回业务归档完成及真实交付结果；用户暂不提交／推送和交付操作失败不回滚业务归档。

每个子仓 move 后立即用 completed preflight 校验。中断重跑时，已 completed 的 repo 只校验并跳过；未完成 repo 从自身 Archive 状态继续。失败不回滚已经完成的 repo，也不提前移动 Workspace 根 Spec。

## 3. 全域知识回写建议

所有子仓均已 completed、没有待回答的交付选择后，若 Workspace 根存在 `docs/knowledge/external-sources.yaml` 或根 Spec 含「知识引用」，Coordinator 按 `reference/domain-knowledge-protocol.md` 第 10、11 节执行一次回写建议：汇总各子仓 Single Archive 回复中的候选摘要，按条目编号去重，同一条目建议互相矛盾时标为 `disputed`；`origin_repo` 使用 `workspace-<Workspace 根目录名>`，读取与回写均以 `--repo-root "{workspace_root}"` 执行。通过 Host Kit 取得用户选择后，最多生成一个回写分支 `helix/writeback/workspace-<name>/<feature>-<yyyymmdd>` 或一份 outbox。Workspace 根没有 Ledger，本步骤不记录 trace；失败或跳过只如实报告，不阻断根 Spec 归档。未登记且无引用时跳过且不提及。

## 4. 最后归档 Workspace 概要设计

只有所有子仓都已 completed，且本轮派发的 job 均返回已验证终态、没有待回答的最终交付选择时，才把 Workspace Spec 状态更新为 `completed`，再次运行不带 `--review-choice` 的 `workspace-archive-preflight`，要求 `ready=true` 并确认 finalizing 状态，然后原子移动：

```text
{workspace_root}/docs/specs/active/{feature}/
→ {workspace_root}/docs/specs/completed/{feature}/
```

移动后执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-completed-preflight --feature "{feature}"
```

completed 根目录仍必须只包含 `spec.md`。Workspace 根不是 Git repo 时，不伪造 commit、HEAD 或 push；如实汇总各 repo 的真实归档与交付状态即可。

本流程不生成根 `tasks.md`、根 `verify-report.md`、`repo-plan.yaml` 或任何额外状态工件。根 Spec 的最终 move 与子仓 completed receipts 共同构成 Workspace Archive 的恢复事实。
## 5. Adaptive 模式：按交付判定归档

`workspace_mode: adaptive` 的需求归档前执行：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-archive-preflight --feature "{feature}"
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-delivery-verdict --feature "{feature}"
```

归档与 Apply、Router、`--loop`、`status` 消费同一个只读 `delivery_phase`，不靠「预检未抛异常」推断可归档：

- `needs_apply` / `needs_revalidation`：不得开始移动任何仓，返回 Adaptive Apply。这包括封存之后在同一快照上新登记的失败检查或 `REJECT` 评审——旧通过回执不能掩盖新拒绝。
- `archive_in_progress`：证据有效，可开始或续跑**逐仓**归档；根不可移动。
- `root_archivable`：全部子仓已归档且交付选择已答，只剩移动根；根 Spec 已写 `completed` 而目录未移动的中断态同样落入此态。
- `archived`：根已归档。

**区分三件事，不用目录存在当完成信号：** 工件已移动（`workspace-child-archived`）、交付选项已处理（`workspace-delivery-choice`）、根可移动（`root_movable=true`）。

逐仓流程：先重跑归档预检并以它返回的当前根回执为准，再把 `docs/specs/active/{feature}/` 原子移动到 `completed/` 并立即登记。登记核对薄回执与本仓已经封存的快照，不把移动时的新内容当作已批准内容。若中断在移动和登记之间，且该仓的 `archive_recoverable=true`，则跳过移动，仅续跑下列登记命令；不满足恢复条件时不得强行登记：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-child-archived --feature "{feature}" --repo "{repo}" --receipt-sha256 "{root_receipt_sha256}"
```

交付选择（提交/推送授权，按各仓精确 scope）得到真实回答后登记：

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-delivery-choice --feature "{feature}" --repo "{repo}" --choice "delivered|deferred|cancelled"
```

恢复与校验：

- 未归档子仓校验 Spec 身份与薄回执绑定**当前**根回执。
- **已归档子仓校验归档当时绑定的冻结回执**（`archive.json` 记录的 `root_receipt_sha256`），不与当前根回执比较。兄弟仓补验并重新封存后，其历史仍然有效，流程不会卡住。
- 薄回执缺失、仓库身份错误或最新主审／专项 `REJECT` 均不通过。工件已移动但未登记，只有 `archive_recoverable=true` 时可以补登记，不能算作已完成。
- 中断重跑时独立核对已移动且已登记的仓并跳过，不重复归档、不绕过仍待用户确认的交付选择。
- 已归档仓业务内容变化时明确阻断，不重开或改写历史；只提交该 feature 的归档工件且业务内容未变，不应阻断根收口。封存后若还需提交业务代码，先返回 Apply 处理提交及重新验证，不得一边归档一边更新业务 `HEAD`。
- 根目录尚未移动时，即使所有子仓已移动并已答交付选择，当前快照的更新失败或 `REJECT` 仍阻断根收口。根 Spec 已写 `completed` 但目录仍在 `active` 时，重读预检：仅在 `root_movable=true` 时恢复根移动，否则补验，不重复移动子仓。

所有子仓 `completed` 且交付选择已答后，使用受控命令最后归档根目录；不要在命令外手工改根状态或移动目录。归档命令在交付账本锁内重新判定最新证据、设定状态、移动目录并登记收口事实。若过程中断，重跑同一命令。

```bash
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-finalize-archive --feature "{feature}"
{helix_python} "{plugin_root}/scripts/workspace.py" --workspace-root "{workspace_root}" workspace-completed-preflight --feature "{feature}"
```

根归档校验通过且写者已经结束后，用相同写者身份执行 `workspace-release-writer --feature "{feature}"`；不能代替另一位仍在工作的写者确认释放。completed 根目录只包含 `spec.md`、`delivery-receipt.md`。Workspace 根不是 Git repo 时不伪造 commit、HEAD 或 push；`--commit`/`--no-commit` 与推送授权仍按各仓现有授权边界处理。

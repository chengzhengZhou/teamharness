"""Adaptive Workspace mode contract tests (docs/upgrades/workspace-adaptive-apply)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from env_sandbox import IsolatedSettingsTestCase
import workflow
import workspace
import workflow_router
import project_status
import adaptive


PLUGIN_ROOT = Path(__file__).resolve().parents[2]


class AdaptiveWorkspaceContractTest(IsolatedSettingsTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)
        for repo in ("api", "web"):
            (self.workspace / repo).mkdir()
        (self.workspace / "helixharness.workspace.yaml").write_text(
            """version: 1
repos:
  api:
    path: ./api
  web:
    path: ./web
""",
            encoding="utf-8",
        )
        (self.workspace / "docs/specs/completed").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    # ---------- fixtures ----------

    def _write_overview(self, *, status: str = "ready", mode: str = "adaptive") -> None:
        directory = self.workspace / "docs/specs/active/cross-repo"
        directory.mkdir(parents=True, exist_ok=True)
        mode_line = "" if mode is None else f"workspace_mode: {mode}"
        (directory / "spec.md").write_text(
            f"""---
feature: cross-repo
execution_scope: workspace
status: {status}
testing_seam_confirmed: true
{mode_line}
---
# Cross-repo — Workspace 跨仓概要设计

## 背景、目标与范围

协调 API 与 Web 完成一次兼容变更。

## 总体架构

```mermaid
flowchart LR
    WEB[web] -->|HTTP| API[api]
```

## 仓库职责与依赖

| Repo | Mode | Responsibility | Depends On | Contract Refs |
|---|---|---|---|---|
| api | write | 发布兼容接口 | — | C-01 |
| web | write | 接入兼容接口 | api | C-01 |

## 跨仓接口与数据契约

### C-01：HTTP Contract

- Owner：api
- Consumer：web
- 成功语义：返回 200。
- 兼容策略：新增可选字段。

## 端到端业务流程

```mermaid
sequenceDiagram
    participant W as web
    participant A as api
    W->>A: 调用兼容接口
    A-->>W: 返回结果
```

## 状态、数据归属与一致性

API 是数据事实 Owner。

## 兼容、发布与回滚

先发布 API，再发布 Web。

## 稳定性、安全与可观测性

两端记录同一 trace_id。

## 跨仓验收标准

| AC | Scenario | Involved Repos | Expected Evidence |
|---|---|---|---|
| AC-01 | Web 调用新接口 | api, web | 两仓测试与 Review 通过 |

## Repo Handoff

### api

必须实现 C-01 的 Owner。

### web

必须消费 C-01。

## 已确认决策与非目标

阻塞决策已全部关闭。
""",
            encoding="utf-8",
        )

    def _write_repo_feature(self, repo: str, *, receipt: bool = True, baseline: bool = True) -> None:
        repo_root = self.workspace / repo
        subprocess.run(["git", "init", "-q", str(repo_root)], check=True)
        subprocess.run(
            ["git", "-C", str(repo_root), "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_root), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "-c",
                "core.hooksPath=/dev/null",
                "commit",
                "--allow-empty",
                "-qm",
                "initial",
            ],
            check=True,
        )
        workspace_spec = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        workspace_receipt = workflow.spec_receipt(workspace_spec)
        directory = repo_root / "docs/specs/active/cross-repo"
        directory.mkdir(parents=True)
        (directory / "spec.md").write_text(
            f"""---
feature: cross-repo
execution_scope: single
workspace_repo: {repo}
workspace_contract_sha256: {workspace_receipt}
status: implemented
testing_seam_confirmed: true
---
# {repo} delivery slice
""",
            encoding="utf-8",
        )
        (directory / "tasks.md").write_text(
            """---
feature: cross-repo
status: completed
---
| ID | Task | Status |
|---|---|---|
| T-01 | Implement local delivery slice | completed |
""",
            encoding="utf-8",
        )
        if baseline:
            head = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            state_path = (
                repo_root / ".helixharness/workflow/cross-repo/apply-state.json"
            )
            state_path.parent.mkdir(parents=True)
            state_path.write_text(
                json.dumps(
                    {
                        "apply_baseline_head": head,
                        "apply_baseline_manifest": [],
                        "apply_baseline_sha256": workflow.artifact_receipt("[]"),
                        "apply_spec_receipt_sha256": workflow.spec_receipt(
                            directory.joinpath("spec.md").read_text(encoding="utf-8")
                        ),
                        "feature": "cross-repo",
                        "schema_version": 1,
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        if receipt:
            (directory / "delivery-receipt.md").write_text(
                f"""---
feature: cross-repo
execution_scope: workspace
workspace_mode: adaptive
receipt_version: 1
---
# {repo} thin receipt

References the shared Workspace root delivery receipt.
""",
                encoding="utf-8",
            )

    def _snapshot_digest(self, snapshots: list[dict]) -> str:
        canonical = json.dumps(
            snapshots, ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )
        return workflow.artifact_receipt(canonical)

    def _write_delivery_receipt(
        self, *, verdict: str = "APPROVE", status_rows: dict[str, str] | None = None
    ) -> str:
        status_rows = status_rows or {"AC-01": "passed"}
        registry = workspace.load_registry(self.workspace)
        api, web = str(registry["api"]), str(registry["web"])
        snapshots = [
            {"repo": "api", "first_baseline": "recorded", "scope": ["C-01", "AC-01"],
             "scope_sha256": "a" * 64},
            {"repo": "web", "first_baseline": "recorded", "scope": ["C-01", "AC-01"],
             "scope_sha256": "b" * 64},
        ]
        digest = self._snapshot_digest(snapshots)
        checks = "\n".join(
            f"| {ac} | {status} | pytest -q | CI |"
            for ac, status in status_rows.items()
        )
        text = f"""---
feature: cross-repo
execution_scope: workspace
workspace_mode: adaptive
receipt_version: 1
---
# Workspace delivery receipt

## Repositories

| Repo | Mode | Path | Contract Refs |
|---|---|---|---|
| api | write | {api} | C-01 |
| web | write | {web} | C-01 |

## Repo Snapshots

| Repo | First Baseline | Scope | Scope SHA256 |
|---|---|---|---|
| api | recorded | C-01, AC-01 | {'a' * 64} |
| web | recorded | C-01, AC-01 | {'b' * 64} |

## Verification

| AC | Status | Command | Environment |
|---|---|---|---|
{checks}

## Review

| Mode | Verdict | Independent | Scope SHA256 |
|---|---|---|---|
| independent_cross_repo | {verdict} | true | {digest} |
"""
        path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        path.write_text(text, encoding="utf-8")
        return digest

    # ---------- mode classification ----------

    def test_legacy_spec_defaults_to_strict_and_unknown_mode_rejected(self) -> None:
        self._write_overview(mode=None)
        result = workspace.validate_workspace_overview(
            self.workspace, "cross-repo", "propose"
        )
        self.assertEqual("strict", result["workspace_mode"])
        spec = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace(
                "testing_seam_confirmed: true",
                "testing_seam_confirmed: true\nworkspace_mode: turbo",
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(workspace.WorkspaceError, "workspace_mode"):
            workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")

    def test_adaptive_root_allows_only_spec_and_receipt(self) -> None:
        self._write_overview()
        directory = self.workspace / "docs/specs/active/cross-repo"
        (directory / "stray.txt").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "unexpected"):
            workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")
        (directory / "stray.txt").unlink()
        (directory / "delivery-receipt.md").write_text(
            "---\nfeature: cross-repo\nexecution_scope: workspace\n"
            "workspace_mode: adaptive\nreceipt_version: 1\n---\nbody\n",
            encoding="utf-8",
        )
        result = workspace.validate_workspace_overview(
            self.workspace, "cross-repo", "propose"
        )
        self.assertEqual("adaptive", result["workspace_mode"])

    def test_strict_root_still_rejects_extra_artifacts(self) -> None:
        self._write_overview(mode="strict")
        directory = self.workspace / "docs/specs/active/cross-repo"
        (directory / "delivery-receipt.md").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "only spec.md"):
            workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")

    # ---------- propose keeps dispatch contract ----------

    def test_adaptive_propose_still_dispatches_bound_single_propose(self) -> None:
        self._write_overview(status="planning")

        plan = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "propose"
        )

        self.assertEqual(2, len(plan["jobs"]))
        for job in plan["jobs"]:
            self.assertEqual("workflows/single/propose.md", job["expected_workflow"])
            self.assertIn("spec.md", job["arguments"])
            self.assertTrue(job["command"].startswith("/helix:propose "))
        code, routed = workflow_router.route(
            self.workspace / "api",
            command="propose",
            arguments=plan["jobs"][0]["arguments"],
        )
        self.assertEqual(0, code, routed)
        self.assertEqual("single", routed["execution_scope"])

    # ---------- apply: the first cut ----------

    def test_adaptive_apply_plan_dispatches_no_single_apply(self) -> None:
        self._write_overview(status="applying")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)

        result = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "apply"
        )

        self.assertEqual([], result["jobs"])
        self.assertEqual([], result["batches"])
        self.assertEqual("adaptive_main_agent", result["execution"])
        self.assertFalse(result["ready"])
        for repo in ("api", "web"):
            self.assertEqual("recorded", result["repo_results"][repo]["first_baseline"])
            self.assertTrue(result["repo_results"][repo]["thin_receipt"])

    def test_adaptive_apply_ready_with_valid_receipt(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()

        result = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "apply"
        )

        self.assertTrue(result["ready"])
        self.assertEqual("APPROVE", result["delivery_receipt"]["review_verdict"])
        self.assertEqual("adaptive", result["delivery_receipt"]["mode"])
        self.assertEqual(1, result["delivery_receipt"]["receipt_version"])

    def test_adaptive_apply_missing_receipt_stays_not_ready(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        # No delivery receipt written.

        with self.assertRaisesRegex(workspace.WorkspaceError, "receipt"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_adaptive_receipt_rejects_unconfirmed_contract_refs(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        receipt = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        receipt.write_text(
            receipt.read_text(encoding="utf-8").replace("| C-01 |", "| C-99 |"),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(workspace.WorkspaceError, "unconfirmed contracts"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_adaptive_receipt_rejects_missing_evidence(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt(
            status_rows={"AC-01": "blocked"}
        )

        with self.assertRaisesRegex(workspace.WorkspaceError, "non-passing"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_adaptive_receipt_rejects_non_independent_review(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        receipt = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        receipt.write_text(
            receipt.read_text(encoding="utf-8").replace("| true |", "| false |"),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(workspace.WorkspaceError, "independent"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_adaptive_receipt_rejects_unsupported_version(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        receipt = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        receipt.write_text(
            receipt.read_text(encoding="utf-8").replace(
                "receipt_version: 1", "receipt_version: 2"
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(workspace.WorkspaceError, "unsupported"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_adaptive_receipt_rejects_review_scope_drift(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        receipt = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        receipt.write_text(
            receipt.read_text(encoding="utf-8").replace(
                "independent_cross_repo | APPROVE", "independent_cross_repo | REJECT"
            ),
            encoding="utf-8",
        )

        result = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertFalse(result["ready"])
        self.assertEqual("REJECT", result["delivery_receipt"]["review_verdict"])

    def test_adaptive_apply_requires_child_identity_and_baseline(self) -> None:
        self._write_overview(status="applying")
        self._write_repo_feature("api")
        self._write_repo_feature("web", baseline=False)
        state = self.workspace / "web/.helixharness/workflow/cross-repo/apply-state.json"
        state.unlink(missing_ok=True)

        result = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "apply"
        )
        self.assertEqual("missing", result["repo_results"]["web"]["first_baseline"])

    def test_adaptive_apply_rejects_stale_child_contract(self) -> None:
        self._write_overview(status="applying")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        spec = self.workspace / "web/docs/specs/active/cross-repo/spec.md"
        spec.write_text(
            re.sub(
                r"workspace_contract_sha256: [0-9a-f]{64}",
                "workspace_contract_sha256: " + "0" * 64,
                spec.read_text(encoding="utf-8"),
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(workspace.WorkspaceError, "stale"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    # ---------- archive ----------

    def test_adaptive_archive_preflight_requires_ready_receipt(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()

        result = workspace.workspace_archive_preflight(self.workspace, "cross-repo")

        self.assertTrue(result["ready"])
        self.assertEqual([["web"], ["api"]], result["batches"])
        self.assertEqual([], result["jobs"])

    def test_adaptive_archive_preflight_blocks_without_receipt(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)

        with self.assertRaisesRegex(workspace.WorkspaceError, "receipt"):
            workspace.workspace_archive_preflight(self.workspace, "cross-repo")

    def test_adaptive_archive_skips_completed_repos(self) -> None:
        self._write_overview(status="implemented")
        self._write_repo_feature("api")
        self._write_repo_feature("web")
        self._write_delivery_receipt()
        completed = self.workspace / "web/docs/specs/completed/cross-repo"
        active = self.workspace / "web/docs/specs/active/cross-repo"
        completed.parent.mkdir(parents=True, exist_ok=True)
        active.rename(completed)

        result = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "archive"
        )

        self.assertEqual(["api"], result["pending_repos"])
        self.assertEqual([["api"]], result["batches"])
        self.assertEqual("completed", result["repo_results"]["web"]["archive_state"])

    def test_adaptive_completed_preflight_validates_archived_receipt(self) -> None:
        self._write_overview(status="completed")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        for repo in ("api", "web"):
            active = self.workspace / repo / "docs/specs/active/cross-repo"
            completed = self.workspace / repo / "docs/specs/completed/cross-repo"
            completed.parent.mkdir(parents=True, exist_ok=True)
            active.rename(completed)
        root_active = self.workspace / "docs/specs/active/cross-repo"
        root_completed = self.workspace / "docs/specs/completed/cross-repo"
        root_completed.parent.mkdir(parents=True, exist_ok=True)
        root_active.rename(root_completed)

        result = workspace.workspace_completed_preflight(self.workspace, "cross-repo")

        self.assertTrue(result["ready"])
        self.assertEqual("completed", result["archive_state"])
        self.assertEqual("adaptive", result["delivery_receipt"]["mode"])

    def test_adaptive_completed_preflight_rejects_missing_thin_receipt(self) -> None:
        self._write_overview(status="completed")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()
        for repo in ("api", "web"):
            active = self.workspace / repo / "docs/specs/active/cross-repo"
            completed = self.workspace / repo / "docs/specs/completed/cross-repo"
            completed.parent.mkdir(parents=True, exist_ok=True)
            active.rename(completed)
        root_active = self.workspace / "docs/specs/active/cross-repo"
        root_completed = self.workspace / "docs/specs/completed/cross-repo"
        root_completed.parent.mkdir(parents=True, exist_ok=True)
        root_active.rename(root_completed)
        (root_completed / "delivery-receipt.md").unlink()

        with self.assertRaisesRegex(workspace.WorkspaceError, "receipt"):
            workspace.workspace_completed_preflight(self.workspace, "cross-repo")

    # ---------- router and status ----------

    def test_router_exposes_adaptive_mode_and_routes_apply(self) -> None:
        self._write_overview(status="applying")

        code, result = workflow_router.route(
            self.workspace, command="apply", arguments="cross-repo"
        )

        self.assertEqual(0, code, result)
        self.assertEqual("workspace", result["execution_scope"])
        self.assertEqual("adaptive", result["workspace_mode"])
        self.assertEqual("workflows/workspace/apply.md", result["workflow"])

    def test_status_is_read_only_for_adaptive_features(self) -> None:
        self._write_overview(status="applying")
        for repo in ("api", "web"):
            self._write_repo_feature(repo, receipt=False, baseline=False)
        state = self.workspace / "api/.helixharness/workflow/cross-repo/apply-state.json"
        state.unlink(missing_ok=True)
        state = self.workspace / "web/.helixharness/workflow/cross-repo/apply-state.json"
        state.unlink(missing_ok=True)
        before = {
            str(p.relative_to(self.workspace)): p.read_bytes()
            for p in self.workspace.rglob("*")
            if p.is_file()
        }

        result = project_status.snapshot(self.workspace, "cross-repo")["features"][0]

        self.assertEqual("adaptive", result["workspace_mode"])
        self.assertEqual("missing", result["adaptive_receipt"])
        self.assertEqual(2, len(result["repositories"]))
        self.assertEqual(
            "missing", result["repositories"][0]["thin_receipt"]
        )
        after = {
            str(p.relative_to(self.workspace)): p.read_bytes()
            for p in self.workspace.rglob("*")
            if p.is_file()
        }
        self.assertEqual(before, after)

    # ---------- plugin gate ----------

    def test_adaptive_apply_rejects_frozen_child_plugin_plan(self) -> None:
        self._write_overview(status="applying")
        self._write_repo_feature("api")
        self._write_repo_feature("web")
        # Simulate a frozen plugin plan for the api child.
        plan_root = (
            self.workspace / "api/.helixharness/workflow-plugins/features/cross-repo"
        )
        plan_root.mkdir(parents=True, exist_ok=True)
        (plan_root / "plan.json").write_text("{}", encoding="utf-8")

        with self.assertRaisesRegex(workspace.WorkspaceError, "strict mode"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    # ---------- strict regression ----------

    def test_strict_apply_plan_unchanged_by_adaptive_feature(self) -> None:
        self._write_overview(status="ready", mode="strict")
        for repo in ("api", "web"):
            self._write_repo_feature(repo, receipt=False)

        result = workspace.workspace_execution_plan(
            self.workspace, "cross-repo", "apply"
        )

        self.assertEqual(2, len(result["jobs"]))
        for job in result["jobs"]:
            self.assertEqual("workflows/single/apply.md", job["expected_workflow"])
            self.assertEqual(
                "/helix:apply cross-repo", job["command"]
            )


if __name__ == "__main__":
    unittest.main()

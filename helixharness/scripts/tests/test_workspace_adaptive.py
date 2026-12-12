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
        api_digest = adaptive.working_tree_digest(registry["api"], "cross-repo")
        web_digest = adaptive.working_tree_digest(registry["web"], "cross-repo")
        snapshots = [
            {"repo": "api", "first_baseline": "recorded", "scope": ["C-01", "AC-01"],
             "scope_sha256": api_digest},
            {"repo": "web", "first_baseline": "recorded", "scope": ["C-01", "AC-01"],
             "scope_sha256": web_digest},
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
| api | recorded | C-01, AC-01 | {api_digest} |
| web | recorded | C-01, AC-01 | {web_digest} |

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

    # ---------- stage 3: local amendment and recovery ----------

    def _prepare_receipt_feature(self) -> None:
        self._write_overview(status="implemented")
        for repo in ("api", "web"):
            self._write_repo_feature(repo)
        self._write_delivery_receipt()

    def test_amendment_appends_revision_and_rebinds_evidence(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)

        # A confirmed clause change: swap AC-01 command to a re-run check.
        updated = original.replace("| AC-01 | passed | pytest -q | CI |",
                                   "| AC-01 | passed | pytest -q -k contract | CI |")
        result = adaptive.amend_adaptive_receipt(
            self.workspace,
            "cross-repo",
            updated_receipt=updated,
            expected_prior_sha256=prior,
            reason="Confirmed AC-01 evidence rebind",
            affected=["AC-01"],
        )

        self.assertEqual(1, result["receipt_revision"])
        self.assertEqual("RV-01", result["revision"])
        amended = receipt_path.read_text(encoding="utf-8")
        self.assertIn("## Receipt Revisions", amended)
        self.assertIn("RV-01", amended)
        self.assertIn(prior, amended)
        # Revalidation against the amended receipt still passes.
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertEqual(1, plan["delivery_receipt"]["receipt_version"])
        revisions = adaptive.receipt_revisions(amended)
        self.assertEqual(1, len(revisions))
        self.assertEqual(["AC-01"], revisions[0]["affected"])

    def test_stale_amendment_attempt_is_rejected_not_overwritten(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)

        # A newer amendment lands first.
        adaptive.amend_adaptive_receipt(
            self.workspace,
            "cross-repo",
            updated_receipt=original.replace("pytest -q", "pytest -q --first"),
            expected_prior_sha256=prior,
            reason="First amendment",
            affected=["AC-01"],
        )
        newer = receipt_path.read_text(encoding="utf-8")
        self.assertIn("RV-01", newer)

        # The stale attempt (still expecting the original digest) is rejected.
        with self.assertRaisesRegex(adaptive.AdaptiveError, "changed since"):
            adaptive.amend_adaptive_receipt(
                self.workspace,
                "cross-repo",
                updated_receipt=original,
                expected_prior_sha256=prior,
                reason="Stale attempt",
                affected=["AC-01"],
            )
        # The newer receipt is untouched.
        self.assertEqual(newer, receipt_path.read_text(encoding="utf-8"))

    def test_amendment_rejects_invalid_scope_and_reason(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)

        with self.assertRaisesRegex(adaptive.AdaptiveError, "affected"):
            adaptive.amend_adaptive_receipt(
                self.workspace, "cross-repo",
                updated_receipt=original, expected_prior_sha256=prior,
                reason="r", affected=[],
            )
        with self.assertRaisesRegex(adaptive.AdaptiveError, "affected"):
            adaptive.amend_adaptive_receipt(
                self.workspace, "cross-repo",
                updated_receipt=original, expected_prior_sha256=prior,
                reason="r", affected=["X-99"],
            )
        with self.assertRaisesRegex(adaptive.AdaptiveError, "reason"):
            adaptive.amend_adaptive_receipt(
                self.workspace, "cross-repo",
                updated_receipt=original, expected_prior_sha256=prior,
                reason="  ", affected=["AC-01"],
            )

    def test_amendment_revisions_must_stay_contiguous(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        original = receipt_path.read_text(encoding="utf-8")
        tampered = original + (
            "\n## Receipt Revisions\n\n"
            "| Revision | Reason | Affected | Prior Receipt SHA256 |\n"
            "|---|---|---|---|\n"
            f"| RV-05 | gap | AC-01 | {'c' * 64} |\n"
        )
        with self.assertRaisesRegex(adaptive.AdaptiveError, "contiguous"):
            adaptive.receipt_revisions(tampered)

    def test_post_check_code_drift_marks_snapshots_stale(self) -> None:
        self._prepare_receipt_feature()
        # Bind the receipt snapshots to the CURRENT worktree digests.
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        registry = workspace.load_registry(self.workspace)
        for repo in ("api", "web"):
            digest = adaptive.working_tree_digest(registry[repo], "cross-repo")
            marker = "a" * 64 if repo == "api" else "b" * 64
            text = text.replace(marker, digest)
        receipt_path.write_text(text, encoding="utf-8")

        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertTrue(plan["ready"])
        self.assertEqual([], plan["stale_snapshot_repos"])
        self.assertEqual("current", plan["repo_results"]["api"]["snapshot"])

        # A code change after the checks ran makes the recorded evidence stale.
        (self.workspace / "api/late-change.py").write_text(
            "print('changed after checks')\n", encoding="utf-8"
        )
        drifted = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertFalse(drifted["ready"])
        self.assertEqual(["api"], drifted["stale_snapshot_repos"])
        self.assertEqual("stale", drifted["repo_results"]["api"]["snapshot"])
        self.assertEqual("current", drifted["repo_results"]["web"]["snapshot"])

    def test_amendment_cli_rejects_strict_features(self) -> None:
        self._write_overview(status="implemented", mode="strict")
        args = workspace.parser().parse_args([
            "--workspace-root", str(self.workspace), "workspace-amend-receipt",
            "--feature", "cross-repo", "--updated-receipt", "missing.md",
            "--expected-receipt-sha256", "0" * 64,
            "--reason", "x", "--affected", "AC-01",
        ])
        with self.assertRaisesRegex(workspace.WorkspaceError, "adaptive mode"):
            args.handler(self.workspace, args)

    def test_amendment_cli_round_trip(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)
        updated_path = self.workspace / "updated-receipt.md"
        updated_path.write_text(
            original.replace("pytest -q", "pytest -q --rebound"),
            encoding="utf-8",
        )
        args = workspace.parser().parse_args([
            "--workspace-root", str(self.workspace), "workspace-amend-receipt",
            "--feature", "cross-repo",
            "--updated-receipt", str(updated_path),
            "--expected-receipt-sha256", prior,
            "--reason", "CLI rebound", "--affected", "C-01, AC-01",
        ])
        result = args.handler(self.workspace, args)
        self.assertEqual("RV-01", result["revision"])
        self.assertIn("RV-01", receipt_path.read_text(encoding="utf-8"))

    # ---------- stage 3: focused re-reviews ----------

    def test_focused_rereview_approve_keeps_receipt_ready(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        digest_line = [ln for ln in text.splitlines() if "independent_cross_repo" in ln][0]
        digest = digest_line.split("|")[-2].strip()
        text += (
            "\n## Focused Re-reviews\n\n"
            "| Risk | Verdict | Independent | Scope SHA256 |\n"
            "|---|---|---|---|\n"
            f"| permission propagation | APPROVE | true | {digest} |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")

        result = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

        self.assertTrue(result["ready"])
        focused = result["delivery_receipt"]["focused_rereviews"]
        self.assertEqual(1, len(focused))
        self.assertEqual("permission propagation", focused[0]["risk"])

    def test_focused_rereview_reject_blocks_receipt(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        digest_line = [ln for ln in text.splitlines() if "independent_cross_repo" in ln][0]
        digest = digest_line.split("|")[-2].strip()
        text += (
            "\n## Focused Re-reviews\n\n"
            "| Risk | Verdict | Independent | Scope SHA256 |\n"
            "|---|---|---|---|\n"
            f"| migration rollback | REJECT | true | {digest} |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")

        result = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

        self.assertFalse(result["ready"])

    def test_focused_rereview_must_be_independent_and_cover_snapshot(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        digest_line = [ln for ln in text.splitlines() if "independent_cross_repo" in ln][0]
        digest = digest_line.split("|")[-2].strip()
        text += (
            "\n## Focused Re-reviews\n\n"
            "| Risk | Verdict | Independent | Scope SHA256 |\n"
            "|---|---|---|---|\n"
            f"| core state machine | APPROVE | false | {digest} |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "independent"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

        text = receipt_path.read_text(encoding="utf-8").replace(
            "| APPROVE | false |", "| APPROVE | true |"
        ).replace(digest, "0" * 64)
        receipt_path.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "cover"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    # ---------- stage 3: exclusive resource guard ----------

    def test_disjoint_exclusive_resources_stay_valid(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        text += (
            "\n## Repo Resources\n\n"
            "| Repo | Kind | Resource |\n"
            "|---|---|---|\n"
            "| api | exclusive | openapi-generated-client |\n"
            "| web | exclusive | web-e2e-env |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")

        result = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

        self.assertTrue(result["ready"])
        self.assertEqual(2, len(result["delivery_receipt"]["declared_resources"]))

    def test_shared_exclusive_resource_between_write_repos_rejected(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        text += (
            "\n## Repo Resources\n\n"
            "| Repo | Kind | Resource |\n"
            "|---|---|---|\n"
            "| api | exclusive | pnpm-lock.yaml |\n"
            "| web | exclusive | pnpm-lock.yaml |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")

        with self.assertRaisesRegex(workspace.WorkspaceError, "exclusive resource"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

    def test_resource_table_rejects_unknown_repo_and_kind(self) -> None:
        self._prepare_receipt_feature()
        receipt_path = (
            self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        )
        text = receipt_path.read_text(encoding="utf-8")
        text += (
            "\n## Repo Resources\n\n"
            "| Repo | Kind | Resource |\n"
            "|---|---|---|\n"
            "| ghost | exclusive | x |\n"
        )
        receipt_path.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "unknown"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")

        text = receipt_path.read_text(encoding="utf-8").replace(
            "| ghost | exclusive |", "| api | shared |"
        )
        receipt_path.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "resource kind"):
            workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")


if __name__ == "__main__":
    unittest.main()

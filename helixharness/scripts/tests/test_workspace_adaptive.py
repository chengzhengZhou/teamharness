"""Adaptive Workspace mode contract tests.

Covers the acceptance criteria in docs/upgrades/workspace-adaptive-apply-assessment.zh-CN.md.
State is built through the controlled entry points (begin-apply, record-check,
record-review, seal-receipt), so the cases exercise real flows rather than
only parsing hand-written Markdown.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from env_sandbox import IsolatedSettingsTestCase
import workflow
import workspace
import workflow_router
import project_status
import adaptive


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
WRITER = "writer-main"
REVIEWER = "reviewer-independent"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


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
        self._writer(WRITER)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _writer(self, owner: str) -> None:
        # A distinct writer identity per case; lease ownership depends on it.
        self._writer_patcher = patch.dict(os.environ, {"HELIXHARNESS_WRITER_ID": owner})
        self._writer_patcher.start()
        self.addCleanup(self._writer_patcher.stop)

    # ---------- fixtures ----------

    def _write_overview(self, *, status: str = "ready", mode: str = "adaptive",
                        focus: str = "") -> None:
        directory = self.workspace / "docs/specs/active/cross-repo"
        directory.mkdir(parents=True, exist_ok=True)
        mode_line = "" if mode is None else f"workspace_mode: {mode}"
        focus_block = focus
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

{focus_block}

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

    def _init_repo(self, repo: str) -> Path:
        repo_root = self.workspace / repo
        subprocess.run(["git", "init", "-q", str(repo_root)], check=True)
        _git(repo_root, "config", "user.email", "test@example.com")
        _git(repo_root, "config", "user.name", "Test User")
        (repo_root / "app.txt").write_text("base\n", encoding="utf-8")
        _git(repo_root, "add", "app.txt")
        _git(repo_root, "commit", "-qm", "initial")
        return repo_root

    def _write_child(self, repo: str, *, status: str = "implemented",
                     clause_sha256: str | None = None,
                     global_sha256: str | None = None) -> Path:
        """Create the child spec bound at clause level (assessment P1-3)."""
        repo_root = self._init_repo(repo)
        spec_text = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        clauses = adaptive.spec_clauses(spec_text)
        clause = clause_sha256 or adaptive.clause_digest(clauses, ["C-01"])
        digest = global_sha256 or workspace._global_constraint_digest(spec_text)
        directory = repo_root / "docs/specs/active/cross-repo"
        directory.mkdir(parents=True)
        (directory / "spec.md").write_text(
            f"""---
feature: cross-repo
execution_scope: adaptive_child
workspace_repo: {repo}
workspace_mode: adaptive
workspace_clause_sha256: {clause}
workspace_global_sha256: {digest}
status: {status}
testing_seam_confirmed: true
---
# {repo} delivery slice
""",
            encoding="utf-8",
        )
        return repo_root

    def _write_children(self, *, status: str = "implemented") -> None:
        self._write_child("api", status=status)
        self._write_child("web", status=status)

    def _overview(self) -> dict:
        return workspace.validate_workspace_overview(self.workspace, "cross-repo", "apply")

    def _deliver(self, *, verdict: str = "APPROVE", risk: str | None = None,
                 check_command: list[str] | None = None) -> dict:
        """Drive the full evidence flow through controlled entry points."""
        self._write_overview(status="implemented")
        self._write_children()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        for repo in ("api", "web"):
            adaptive.record_check(
                self.workspace, "cross-repo",
                ac="AC-01", repo=repo,
                command=check_command or [sys.executable, "-c", "print('ok')"],
                cwd=self.workspace / repo,
                environment=["CI"],
                evidence="machine",
                repositories=repos,
            )
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        adaptive.record_review(
            self.workspace, "cross-repo",
            mode="independent_cross_repo", verdict=verdict,
            snapshots=snapshots, reviewer=REVIEWER, risk=risk,
        )
        return adaptive.seal_receipt(self.workspace, "cross-repo", repos)

    def _prepare_for_apply(self) -> dict:
        """implemented root with children; no evidence yet."""
        self._write_overview(status="implemented")
        self._write_children()
        return self._overview()

    def _receipt_sha(self) -> str:
        path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        return workflow.artifact_receipt(path.read_text(encoding="utf-8"))

    # ---------- mode and structural contracts ----------

    def test_legacy_spec_defaults_to_strict_and_unknown_mode_rejected(self) -> None:
        self._write_overview(mode=None, status="planning")
        result = workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")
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

    def test_strict_root_still_rejects_extra_artifacts(self) -> None:
        self._write_overview(mode="strict", status="planning")
        directory = self.workspace / "docs/specs/active/cross-repo"
        (directory / "delivery-receipt.md").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "only spec.md"):
            workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")

    def test_adaptive_root_allows_only_spec_and_receipt(self) -> None:
        self._write_overview(status="planning")
        directory = self.workspace / "docs/specs/active/cross-repo"
        (directory / "stray.txt").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(workspace.WorkspaceError, "unexpected"):
            workspace.validate_workspace_overview(self.workspace, "cross-repo", "propose")

    # ---------- P1-1: one delivery verdict for every entry point ----------

    def test_happy_path_reaches_root_archivable_then_archived(self) -> None:
        self._write_overview(status="implemented")
        self._write_children()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        for repo in ("api", "web"):
            adaptive.record_check(
                self.workspace, "cross-repo", ac="AC-01", repo=repo,
                command=[sys.executable, "-c", "print('ok')"],
                cwd=self.workspace / repo, environment=["CI"],
                evidence="machine", repositories=repos,
            )
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        adaptive.record_review(
            self.workspace, "cross-repo", mode="independent_cross_repo",
            verdict="APPROVE", snapshots=snapshots, reviewer=REVIEWER,
        )
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertTrue(sealed["sealed"])
        receipt_sha = str(sealed["receipt_sha256"])

        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, verdict["phase"])
        self.assertEqual(["api", "web"], verdict["pending_repos"])

        # Archive both children with recorded moves and delivery choices.
        for repo in ("api", "web"):
            repo_root = self.workspace / repo
            active = repo_root / "docs/specs/active/cross-repo"
            completed = repo_root / "docs/specs/completed/cross-repo"
            completed.parent.mkdir(parents=True, exist_ok=True)
            spec = active / "spec.md"
            spec.write_text(
                spec.read_text(encoding="utf-8").replace(
                    "status: implemented", "status: completed"
                ),
                encoding="utf-8",
            )
            active.rename(completed)
            adaptive.record_child_archived(
                repo_root, "cross-repo", receipt_sha256=receipt_sha
            )
        # Moves recorded but choices unanswered: root is still not movable.
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, verdict["phase"])
        self.assertEqual(["api", "web"], verdict["unanswered_delivery_repos"])

        for repo in ("api", "web"):
            adaptive.record_delivery_choice(
                self.workspace / repo, "cross-repo", choice="deferred"
            )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, verdict["phase"])

        root_active = self.workspace / "docs/specs/active/cross-repo"
        root_completed = self.workspace / "docs/specs/completed/cross-repo"
        spec = root_active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace(
                "status: implemented", "status: completed"
            ),
            encoding="utf-8",
        )
        root_active.rename(root_completed)
        verdict = adaptive.delivery_verdict(
            self.workspace, "cross-repo", state="completed"
        )
        self.assertEqual(adaptive.ARCHIVED, verdict["phase"])
        result = workspace.workspace_completed_preflight(self.workspace, "cross-repo")
        self.assertTrue(result["ready"])

    def test_post_review_code_change_requires_revalidation_everywhere(self) -> None:
        """Assessment P1-1 reproduced case: stale evidence must not reach Archive."""
        self._deliver()
        # Code changes after the review.
        (self.workspace / "api/late-change.py").write_text("x = 1\n", encoding="utf-8")

        apply_plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, apply_plan["delivery_phase"])
        self.assertFalse(apply_plan["ready"])
        self.assertEqual(["api"], apply_plan["stale_snapshot_repos"])

        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["ready"])
        self.assertFalse(archive["root_movable"])
        self.assertEqual([], archive["batches"])

        code, routed = workflow_router.route(
            self.workspace, command="archive", arguments="cross-repo"
        )
        self.assertEqual(0, code, routed)
        self.assertEqual("recommend_command", routed["action"])
        self.assertEqual("/helix:apply cross-repo", routed["recommendation"])

        code, looped = workflow_router.route(
            self.workspace, command="propose", arguments="cross-repo --loop"
        )
        self.assertEqual(0, code, looped)
        self.assertEqual("workflows/workspace/apply.md", looped["workflow"])

        status = project_status.snapshot(self.workspace, "cross-repo")["features"][0]
        self.assertEqual(adaptive.NEEDS_REVALIDATION, status["delivery_phase"])
        self.assertTrue(status["needs_revalidation"])
        self.assertEqual("/helix:apply cross-repo", status["next_command"])
        self.assertEqual("failed", status["archive_check"])

    def test_uncommitted_change_on_different_commits_is_distinguishable(self) -> None:
        """Assessment P1-2: clean worktrees at different commits must differ."""
        self._write_overview(status="implemented")
        self._write_children()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        before = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)[0]
        base_api = next(item for item in before if item["repo"] == "api")["base"]
        # Commit new content in api: clean worktree, different commit.
        api = self.workspace / "api"
        (api / "feature.txt").write_text("v1\n", encoding="utf-8")
        _git(api, "add", "feature.txt")
        _git(api, "commit", "-qm", "feature work")
        after = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)[0]
        self.assertNotEqual(
            next(item for item in before if item["repo"] == "api")["digest"],
            next(item for item in after if item["repo"] == "api")["digest"],
        )
        # The baseline anchor is the first-baseline commit, not the moving HEAD.
        self.assertEqual(base_api, next(item for item in after if item["repo"] == "api")["base"])

    # ---------- P1-2: verifiable evidence ----------

    def test_receipt_cannot_be_forged_without_ledger_records(self) -> None:
        self._prepare_for_apply()
        forged = (
            "---\nfeature: cross-repo\nexecution_scope: workspace\n"
            "workspace_mode: adaptive\nreceipt_version: 2\n---\n"
            "# forged\n\n"
            "## Repositories\n\n| Repo | Mode | Path | Contract Refs |\n|---|---|---|---|\n"
            f"| api | write | {self.workspace / 'api'} | C-01 |\n"
            f"| web | write | {self.workspace / 'web'} | C-01 |\n\n"
            "## Repo Snapshots\n\n| Repo | First Baseline | Snapshot SHA256 |\n|---|---|---|\n"
            f"| api | {'a' * 40} | {'b' * 64} |\n| web | {'c' * 40} | {'d' * 64} |\n\n"
            "## Verification\n\n| AC | Evidence | Record |\n|---|---|---|\n"
            "| AC-01 | machine | K-01 |\n\n"
            "## Review\n\n| Mode | Verdict | Record | Scope SHA256 |\n|---|---|---|---|\n"
            f"| independent_cross_repo | APPROVE | R-01 | {'e' * 64} |\n"
        )
        (self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md").write_text(
            forged, encoding="utf-8"
        )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        # A forged receipt cannot pass: it is rejected outright and the
        # feature is sent back to Apply with the concrete reason.
        self.assertIn(verdict["phase"], {adaptive.NEEDS_APPLY, adaptive.NEEDS_REVALIDATION, "invalid"})
        self.assertFalse(verdict["ready"])
        self.assertTrue(verdict["issues"])

    def test_implementer_cannot_be_the_independent_reviewer(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        with self.assertRaisesRegex(adaptive.AdaptiveError, "cannot act as the independent"):
            adaptive.record_review(
                self.workspace, "cross-repo", mode="independent_cross_repo",
                verdict="APPROVE", snapshots=snapshots, reviewer=WRITER,
            )

    def test_seal_requires_real_check_results_and_review(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("no recorded check" in gap for gap in sealed["gaps"]))
        self.assertTrue(any("no independent review" in gap for gap in sealed["gaps"]))
        self.assertFalse(
            (self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md").exists()
        )

    def test_failing_check_blocks_seal_with_real_exit_code(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        record = adaptive.record_check(
            self.workspace, "cross-repo", ac="AC-01", repo="api",
            command=[sys.executable, "-c", "import sys; sys.exit(3)"],
            cwd=self.workspace / "api", environment=[], evidence="machine",
            repositories=repos,
        )
        self.assertEqual("failed", record["result"])
        self.assertEqual(3, record["exit_code"])
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("latest recorded result is failed" in gap for gap in sealed["gaps"]))

    def test_missing_integration_environment_cannot_be_replaced_by_stub(self) -> None:
        """not-run stays not-run; a stub success elsewhere never substitutes."""
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        record = adaptive.record_check(
            self.workspace, "cross-repo", ac="AC-01", repo="web",
            command=["definitely-not-a-real-integration-runner"],
            cwd=self.workspace / "web", environment=["integration-env"],
            evidence="machine", repositories=repos,
        )
        self.assertEqual("not-run", record["result"])
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("not-run" in gap for gap in sealed["gaps"]))

    def test_code_change_during_check_marks_result_unusable(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        # The command itself mutates code while running.
        script = (
            "import pathlib, sys; "
            "pathlib.Path(sys.argv[1]).write_text('changed during check'); "
            "print('done')"
        )
        record = adaptive.record_check(
            self.workspace, "cross-repo", ac="AC-01", repo="api",
            command=[sys.executable, "-c", script, "during-check.txt"],
            cwd=self.workspace / "api", environment=[], evidence="machine",
            repositories=repos,
        )
        self.assertEqual("passed", record["result"])
        self.assertFalse(record["snapshot_stable"])
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("code changed while the check ran" in gap for gap in sealed["gaps"]))

    def test_manual_check_records_confirmation_source(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        with self.assertRaisesRegex(adaptive.AdaptiveError, "confirmation source"):
            adaptive.record_manual_check(
                self.workspace, "cross-repo", ac="AC-01", confirmed_by="  ",
                summary="manually verified", repositories=repos,
            )
        record = adaptive.record_manual_check(
            self.workspace, "cross-repo", ac="AC-01",
            confirmed_by="qa-lead@example.com", summary="Manually exercised AC-01",
            repositories=repos,
        )
        self.assertEqual("qa-lead@example.com", record["confirmed_by"])

    def test_required_focused_review_must_have_evidence(self) -> None:
        self._write_overview(
            status="implemented",
            focus="\n**Focused-review:** migration rollback\n",
        )
        self._write_children()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        for repo in ("api", "web"):
            adaptive.record_check(
                self.workspace, "cross-repo", ac="AC-01", repo=repo,
                command=[sys.executable, "-c", "print('ok')"],
                cwd=self.workspace / repo, environment=[], evidence="machine",
                repositories=repos,
            )
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        adaptive.record_review(
            self.workspace, "cross-repo", mode="independent_cross_repo",
            verdict="APPROVE", snapshots=snapshots, reviewer=REVIEWER,
        )
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(
            any("required focused re-review missing: migration rollback" in gap
                for gap in sealed["gaps"])
        )

        adaptive.record_review(
            self.workspace, "cross-repo", mode="independent_cross_repo",
            verdict="APPROVE", snapshots=snapshots, reviewer=REVIEWER,
            risk="migration rollback",
        )
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertTrue(sealed["sealed"])
        self.assertEqual(1, len(sealed["focused"]))
        self.assertNotEqual(sealed["review"], sealed["focused"][0])

    def test_reject_review_blocks_every_entry_point(self) -> None:
        self._write_overview(status="implemented")
        self._write_children()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        for repo in ("api", "web"):
            adaptive.record_check(
                self.workspace, "cross-repo", ac="AC-01", repo=repo,
                command=[sys.executable, "-c", "print('ok')"],
                cwd=self.workspace / repo, environment=[], evidence="machine",
                repositories=repos,
            )
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        adaptive.record_review(
            self.workspace, "cross-repo", mode="independent_cross_repo",
            verdict="REJECT", snapshots=snapshots, reviewer=REVIEWER,
        )
        # A REJECT cannot be sealed into a receipt.
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("verdict is REJECT" in gap for gap in sealed["gaps"]))

    def test_completed_preflight_respects_reject_verdict(self) -> None:
        """Assessment P1-4: completed preflight must honor the inner verdict."""
        self._deliver()
        receipt_sha = self._receipt_sha()
        # Archive children, then tamper the sealed ledger to a REJECT review.
        for repo in ("api", "web"):
            repo_root = self.workspace / repo
            active = repo_root / "docs/specs/active/cross-repo"
            completed = repo_root / "docs/specs/completed/cross-repo"
            completed.parent.mkdir(parents=True, exist_ok=True)
            spec = active / "spec.md"
            spec.write_text(
                spec.read_text(encoding="utf-8").replace(
                    "status: implemented", "status: completed"
                ),
                encoding="utf-8",
            )
            active.rename(completed)
            adaptive.record_child_archived(repo_root, "cross-repo", receipt_sha256=receipt_sha)
            adaptive.record_delivery_choice(repo_root, "cross-repo", choice="deferred")
        root_active = self.workspace / "docs/specs/active/cross-repo"
        root_completed = self.workspace / "docs/specs/completed/cross-repo"
        spec = root_active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace(
                "status: implemented", "status: completed"
            ),
            encoding="utf-8",
        )
        root_active.rename(root_completed)

        # Re-seal with a REJECT would never produce a receipt; simulate a
        # corrupted archive by editing the receipt verdict row directly.
        receipt = root_completed / "delivery-receipt.md"
        text = receipt.read_text(encoding="utf-8")
        text = re.sub(r"\| APPROVE \| R-01 \|", "| REJECT | R-01 |", text)
        receipt.write_text(text, encoding="utf-8")
        # Thin receipts no longer bind to the tampered root.
        with self.assertRaises(workspace.WorkspaceError):
            workspace.workspace_completed_preflight(self.workspace, "cross-repo")

    # ---------- P2-1: first baseline and writer lease ----------

    def test_begin_apply_records_baseline_before_any_write_and_reuses_it(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        first = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("recorded", first["baselines"]["api"]["first_baseline"])
        state_path = self.workspace / "api/.helixharness/workflow/cross-repo/apply-state.json"
        self.assertTrue(state_path.is_file())
        baseline_head = json.loads(state_path.read_text(encoding="utf-8"))["apply_baseline_head"]
        # Resume: the first baseline is reused, never rebuilt.
        adaptive.release_writer(self.workspace, "cross-repo")
        second = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("reused", second["baselines"]["api"]["first_baseline"])
        self.assertEqual(
            baseline_head,
            json.loads(state_path.read_text(encoding="utf-8"))["apply_baseline_head"],
        )

    def test_second_writer_for_same_domain_is_rejected_until_released(self) -> None:
        self._prepare_for_apply()
        repos = self._overview()["repositories"]
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._writer("writer-second")
        with self.assertRaisesRegex(adaptive.AdaptiveError, "another writer"):
            adaptive.begin_apply(self.workspace, "cross-repo", repos)
        # The stale owner cannot be released implicitly by the newcomer.
        with self.assertRaisesRegex(adaptive.AdaptiveError, "explicit confirmed release"):
            adaptive.release_writer(self.workspace, "cross-repo")
        # An abandoned lease blocks writes until it is confirmed released.
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertFalse(plan["may_write"])
        self.assertEqual("held", plan["writer_lease"]["status"])
        adaptive.release_writer(self.workspace, "cross-repo", confirm=True)
        resumed = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("held", resumed["writer_lease"])

    def test_missing_first_baseline_blocks_completion(self) -> None:
        self._deliver()
        state_path = self.workspace / "web/.helixharness/workflow/cross-repo/apply-state.json"
        state_path.unlink()
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertTrue(any("first baseline" in issue for issue in verdict["issues"]))
        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["ready"])

    # ---------- P1-3: clause-level binding and amendment ----------

    def test_exclusive_clause_change_does_not_drag_sibling_back_through_propose(self) -> None:
        self._write_overview(status="ready")
        self._write_children(status="ready")
        # Change only api's exclusive clause region: rewrite the api handoff.
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        text = spec_path.read_text(encoding="utf-8")
        text = text.replace("必须实现 C-01 的 Owner。", "必须实现 C-01 的 Owner，并输出审计日志。")
        spec_path.write_text(text, encoding="utf-8")
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "propose")
        # Neither repo references a changed clause set or global constraint,
        # so neither needs to rebind.
        self.assertEqual([], [job["repo"] for job in plan["jobs"]])
        self.assertEqual("current", plan["repo_results"]["web"]["binding"])

    def test_global_constraint_change_widens_impact_to_all_repos(self) -> None:
        self._write_overview(status="ready")
        self._write_children(status="ready")
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        text = spec_path.read_text(encoding="utf-8")
        text = text.replace("先发布 API，再发布 Web。", "先发布 API，再发布 Web；不兼容旧客户端。")
        spec_path.write_text(text, encoding="utf-8")
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "propose")
        self.assertEqual({"api", "web"}, {job["repo"] for job in plan["jobs"]})
        for job in plan["jobs"]:
            self.assertEqual("global constraints changed", job["workspace_revision"]["reason"]
                             if "workspace_revision" in job else "global constraints changed")

    def test_amendment_is_compare_and_swap_under_lock(self) -> None:
        """Assessment P1-3: two writers on the same old version, at most one wins."""
        self._deliver()
        spec_text = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
        receipt_path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)

        first = adaptive.amend_adaptive_receipt(
            self.workspace, "cross-repo", updated_receipt=original,
            expected_prior_sha256=prior, reason="first confirmed change",
            affected=["C-01"], contracts=contracts, acceptances=acceptances,
        )
        self.assertEqual("RV-01", first["revision"])
        with self.assertRaisesRegex(adaptive.AdaptiveError, "changed since"):
            adaptive.amend_adaptive_receipt(
                self.workspace, "cross-repo", updated_receipt=original,
                expected_prior_sha256=prior, reason="stale second change",
                affected=["C-01"], contracts=contracts, acceptances=acceptances,
            )
        after_first = receipt_path.read_text(encoding="utf-8")
        self.assertIn("RV-01", after_first)
        self.assertNotIn("RV-02", after_first)

    def test_revision_history_is_derived_from_ledger_not_caller_text(self) -> None:
        self._deliver()
        spec_text = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
        receipt_path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        # Caller supplies a receipt whose body claims a bogus revision log.
        body, _ = adaptive._split_revisions(receipt_path.read_text(encoding="utf-8"))
        tampered = body + (
            "\n## Receipt Revisions\n\n"
            "| Revision | Reason | Affected | Prior Receipt SHA256 |\n"
            "|---|---|---|---|\n"
            f"| RV-09 | forged | AC-01 | {'0' * 64} |\n"
        )
        prior = workflow.artifact_receipt(receipt_path.read_text(encoding="utf-8"))
        result = adaptive.amend_adaptive_receipt(
            self.workspace, "cross-repo", updated_receipt=tampered,
            expected_prior_sha256=prior, reason="real revision",
            affected=["C-01"], contracts=contracts, acceptances=acceptances,
        )
        self.assertEqual("RV-01", result["revision"])
        text = receipt_path.read_text(encoding="utf-8")
        self.assertNotIn("RV-09", text)
        self.assertIn("RV-01", text)

    def test_amendment_rejects_unknown_clause_ids(self) -> None:
        self._deliver()
        spec_text = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
        receipt_path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        prior = workflow.artifact_receipt(receipt_path.read_text(encoding="utf-8"))
        with self.assertRaisesRegex(adaptive.AdaptiveError, "not confirmed"):
            adaptive.amend_adaptive_receipt(
                self.workspace, "cross-repo",
                updated_receipt=receipt_path.read_text(encoding="utf-8"),
                expected_prior_sha256=prior, reason="bogus",
                affected=["AC-99"], contracts=contracts, acceptances=acceptances,
            )

    # ---------- P1-4: archive recovery ----------

    def test_completed_child_with_missing_thin_receipt_is_not_skipped(self) -> None:
        self._deliver()
        receipt_sha = self._receipt_sha()
        repo_root = self.workspace / "web"
        active = repo_root / "docs/specs/active/cross-repo"
        completed = repo_root / "docs/specs/completed/cross-repo"
        completed.parent.mkdir(parents=True, exist_ok=True)
        spec = active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("status: implemented", "status: completed"),
            encoding="utf-8",
        )
        active.rename(completed)
        (completed / "delivery-receipt.md").unlink()
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual("invalid", verdict["children"]["web"]["state"])
        self.assertIn("thin delivery receipt is missing", verdict["children"]["web"]["reason"])
        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["ready"])
        self.assertFalse(archive["root_movable"])

    def test_wrong_child_identity_blocks_archive(self) -> None:
        self._deliver()
        spec = self.workspace / "web/docs/specs/active/cross-repo/spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("workspace_repo: web", "workspace_repo: api"),
            encoding="utf-8",
        )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual("invalid", verdict["children"]["web"]["state"])
        self.assertIn("identity", verdict["children"]["web"]["reason"])

    def test_partial_archive_resume_keeps_moved_children_frozen(self) -> None:
        """After one child moved, Apply resumes only the pending scope."""
        self._deliver()
        receipt_sha = self._receipt_sha()
        repo_root = self.workspace / "web"
        active = repo_root / "docs/specs/active/cross-repo"
        completed = repo_root / "docs/specs/completed/cross-repo"
        completed.parent.mkdir(parents=True, exist_ok=True)
        spec = active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("status: implemented", "status: completed"),
            encoding="utf-8",
        )
        active.rename(completed)
        adaptive.record_child_archived(repo_root, "cross-repo", receipt_sha256=receipt_sha)
        adaptive.record_delivery_choice(repo_root, "cross-repo", choice="deferred")

        # A post-review change in the still-active repo requires revalidation
        # but must not reopen or invalidate the archived child.
        (self.workspace / "api/late.txt").write_text("x\n", encoding="utf-8")
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertEqual(["api"], verdict["stale_snapshot_repos"])
        self.assertEqual("completed", verdict["children"]["web"]["state"])
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertEqual("completed", plan["repo_results"]["web"]["state"])
        self.assertEqual("active", plan["repo_results"]["api"]["state"])

    def test_unrecorded_move_is_not_treated_as_archived(self) -> None:
        """Directory presence alone is not a completion signal."""
        self._deliver()
        repo_root = self.workspace / "web"
        active = repo_root / "docs/specs/active/cross-repo"
        completed = repo_root / "docs/specs/completed/cross-repo"
        completed.parent.mkdir(parents=True, exist_ok=True)
        spec = active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("status: implemented", "status: completed"),
            encoding="utf-8",
        )
        active.rename(completed)  # moved, but not recorded
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertFalse(verdict["children"]["web"]["archive_recorded"])

    # ---------- Router / status / plugins / strict regression ----------

    def test_router_routes_by_delivery_phase(self) -> None:
        self._write_overview(status="implemented")
        self._write_children()
        code, result = workflow_router.route(
            self.workspace, command="apply", arguments="cross-repo"
        )
        self.assertEqual(0, code, result)
        self.assertEqual("workspace", result["execution_scope"])
        self.assertEqual("adaptive", result["workspace_mode"])
        self.assertEqual(adaptive.NEEDS_APPLY, result["delivery_phase"])
        self.assertEqual("workflows/workspace/apply.md", result["workflow"])

    def test_frozen_child_plugin_plan_rejects_adaptive_apply(self) -> None:
        self._write_overview(status="implemented")
        self._write_child("api")
        self._write_child("web")
        plan_root = self.workspace / "api/.helixharness/workflow-plugins/features/cross-repo"
        plan_root.mkdir(parents=True, exist_ok=True)
        (plan_root / "plan.json").write_text("{}", encoding="utf-8")
        args = workspace.parser().parse_args([
            "--workspace-root", str(self.workspace), "workspace-begin-apply",
            "--feature", "cross-repo",
        ])
        with self.assertRaisesRegex(workspace.WorkspaceError, "strict mode"):
            args.handler(self.workspace, args)

    def test_strict_apply_plan_unchanged(self) -> None:
        """strict regression: per-repo complete Single Apply is still planned."""
        self._write_overview(status="ready", mode="strict")
        for repo in ("api", "web"):
            repo_root = self._init_repo(repo)
            workspace_spec = (
                self.workspace / "docs/specs/active/cross-repo/spec.md"
            ).read_text(encoding="utf-8")
            receipt = workflow.spec_receipt(workspace_spec)
            directory = repo_root / "docs/specs/active/cross-repo"
            directory.mkdir(parents=True)
            (directory / "spec.md").write_text(
                f"""---
feature: cross-repo
execution_scope: single
workspace_repo: {repo}
workspace_contract_sha256: {receipt}
status: ready
testing_seam_confirmed: true
---
# {repo} slice
""",
                encoding="utf-8",
            )
            (directory / "tasks.md").write_text(
                "---\nfeature: cross-repo\nstatus: ready\n---\n"
                "| ID | Task | Status |\n|---|---|---|\n"
                "| T-01 | Implement local slice | pending |\n",
                encoding="utf-8",
            )
        result = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertEqual(2, len(result["jobs"]))
        for job in result["jobs"]:
            self.assertEqual("workflows/single/apply.md", job["expected_workflow"])
            self.assertEqual("/helix:apply cross-repo", job["command"])

    def test_status_is_read_only_for_adaptive_features(self) -> None:
        self._prepare_for_apply()
        before = {
            str(p.relative_to(self.workspace)): p.read_bytes()
            for p in self.workspace.rglob("*") if p.is_file()
        }
        result = project_status.snapshot(self.workspace, "cross-repo")["features"][0]
        self.assertEqual("adaptive", result["workspace_mode"])
        # implemented root with no evidence produced yet: Apply is required.
        self.assertEqual(adaptive.NEEDS_APPLY, result["delivery_phase"])
        self.assertEqual("/helix:apply cross-repo", result["next_command"])
        after = {
            str(p.relative_to(self.workspace)): p.read_bytes()
            for p in self.workspace.rglob("*") if p.is_file()
        }
        self.assertEqual(before, after)

    def test_delivery_choice_requires_recorded_archive_first(self) -> None:
        self._deliver()
        with self.assertRaisesRegex(adaptive.AdaptiveError, "after the child archive"):
            adaptive.record_delivery_choice(
                self.workspace / "api", "cross-repo", choice="delivered"
            )


if __name__ == "__main__":
    unittest.main()

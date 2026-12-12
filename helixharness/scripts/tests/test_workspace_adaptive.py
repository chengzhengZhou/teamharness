"""Adaptive Workspace mode contract tests.

Covers the acceptance criteria in:
- docs/upgrades/workspace-adaptive-apply-assessment.zh-CN.md
- docs/upgrades/workspace-adaptive-apply-reassessment.zh-CN.md

State is built through the controlled entry points (begin-apply,
record-check, record-review, seal-receipt), so the cases exercise real
flows rather than only parsing hand-written Markdown.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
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
import workflow_target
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
        self._writer_patcher = patch.dict(os.environ, {"HELIXHARNESS_WRITER_ID": owner})
        self._writer_patcher.start()
        self.addCleanup(self._writer_patcher.stop)

    # ---------- fixtures ----------

    def _write_overview(self, *, status: str = "ready", mode: str = "adaptive",
                        focus: str = "", approved: str = "",
                        c01_promise: str = "成功语义：返回 200。",
                        rollback: str = "先发布 API，再发布 Web。") -> None:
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
- {c01_promise}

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

{rollback}

## 稳定性、安全与可观测性

两端记录同一 trace_id。

## 跨仓验收标准

| AC | Scenario | Involved Repos | Expected Evidence | Approved Check |
|---|---|---|---|---|
| AC-01 | Web 调用新接口 | api, web | 两仓测试与 Review 通过 | {approved} |

{focus}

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
        if not (repo_root / ".git").exists():
            subprocess.run(["git", "init", "-q", str(repo_root)], check=True)
            _git(repo_root, "config", "user.email", "test@example.com")
            _git(repo_root, "config", "user.name", "Test User")
            (repo_root / "app.txt").write_text("base\n", encoding="utf-8")
            _git(repo_root, "add", "app.txt")
            _git(repo_root, "commit", "-qm", "initial")
        return repo_root

    def _write_child(self, repo: str, *, status: str = "implemented") -> Path:
        """Create the child spec bound at clause level, including content."""
        repo_root = self._init_repo(repo)
        spec_text = (
            self.workspace / "docs/specs/active/cross-repo/spec.md"
        ).read_text(encoding="utf-8")
        clauses = adaptive.spec_clauses(spec_text)
        clause = adaptive.clause_digest(clauses, ["C-01"], repo=repo)
        digest = workspace._global_constraint_digest(spec_text)
        directory = repo_root / "docs/specs/active/cross-repo"
        directory.mkdir(parents=True, exist_ok=True)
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
        (directory / "tasks.md").write_text(
            "---\n"
            f"feature: cross-repo\nstatus: completed\n---\n"
            "| ID | Task | Status |\n|---|---|---|\n"
            "| T-01 | Deliver slice | completed |\n",
            encoding="utf-8",
        )
        return repo_root

    def _write_children(self, *, status: str = "implemented") -> None:
        self._write_child("api", status=status)
        self._write_child("web", status=status)

    def _overview(self, stage: str = "apply") -> dict:
        return workspace.validate_workspace_overview(self.workspace, "cross-repo", stage)

    def _repos(self) -> list:
        return self._overview("apply")["repositories"]

    def _record_checks(self, *, command: list[str] | None = None,
                       environment: list[str] | None = None) -> None:
        repos = self._repos()
        for repo in ("api", "web"):
            adaptive.record_check(
                self.workspace, "cross-repo",
                ac="AC-01", repo=repo,
                command=command or [sys.executable, "-c", "print('ok')"],
                cwd=self.workspace / repo,
                environment=environment or ["CI"],
                evidence="machine",
                repositories=repos,
            )

    def _review(self, *, verdict: str = "APPROVE", risk: str | None = None,
                reviewed: str | None = None, source: str = "host",
                reviewer: str = REVIEWER) -> dict:
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", self._repos())
        self._fixture_review_sequence = getattr(self, "_fixture_review_sequence", 0) + 1
        sequence = self._fixture_review_sequence
        if sequence == 1:
            verifier = adaptive._verify_review_attestation

            def verified_fixture(attestation, payload):
                if str(attestation.get("signature", "")).startswith("synthetic fixture "):
                    return {"payload": payload, "signature": attestation["signature"]}
                return verifier(attestation, payload)

            patcher = patch.object(adaptive, "_verify_review_attestation", side_effect=verified_fixture)
            patcher.start()
            self.addCleanup(patcher.stop)
        return adaptive.record_review(
            self.workspace, "cross-repo", mode="independent_cross_repo", verdict=verdict,
            snapshots=snapshots, reviewer=reviewer,
            reviewed_scope_sha256=reviewed or adaptive.snapshot_digest(snapshots),
            source=source, risk=risk,
            attestation={"payload": {"sequence": sequence}, "signature": f"synthetic fixture {sequence}"},
        )

    def _deliver(self, *, verdict: str = "APPROVE") -> dict:
        """Drive the full evidence flow through controlled entry points."""
        self._write_overview(status="implemented")
        self._write_children()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._record_checks()
        self._review(verdict=verdict)
        return adaptive.seal_receipt(self.workspace, "cross-repo", repos)

    def _prepare_for_apply(self) -> None:
        """implemented root with children; no evidence yet."""
        self._write_overview(status="implemented")
        self._write_children()

    def _receipt_sha(self) -> str:
        path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        return workflow.artifact_receipt(path.read_text(encoding="utf-8"))

    def _archive_child(self, repo: str, receipt_sha: str) -> None:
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
            repo_root, "cross-repo", receipt_sha256=receipt_sha,
            workspace_root=self.workspace, repo=repo,
        )

    def _delivery_choice(self, repo: str, choice: str = "deferred") -> dict:
        return adaptive.record_delivery_choice(
            self.workspace / repo, "cross-repo", choice=choice,
            workspace_root=self.workspace, repo=repo,
        )

    def _phase(self, *, state: str = "active") -> str:
        return str(adaptive.delivery_verdict(self.workspace, "cross-repo", state=state)["phase"])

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

    # ---------- happy path and the delivery phases ----------

    def test_happy_path_reaches_root_archivable_then_archived(self) -> None:
        sealed = self._deliver()
        self.assertTrue(sealed["sealed"])
        receipt_sha = str(sealed["receipt_sha256"])
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, self._phase())
        self.assertEqual(["api", "web"], adaptive.delivery_verdict(self.workspace, "cross-repo")["pending_repos"])

        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
        # Moves recorded but choices unanswered: root still not movable.
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, verdict["phase"])
        self.assertEqual(["api", "web"], verdict["unanswered_delivery_repos"])

        for repo in ("api", "web"):
            self._delivery_choice(repo)
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, self._phase())

        adaptive.finalize_root_archive(self.workspace, "cross-repo")
        adaptive.finalize_root_archive(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVED, self._phase(state="completed"))
        self.assertTrue(workspace.workspace_completed_preflight(self.workspace, "cross-repo")["ready"])

    def test_post_review_code_change_requires_revalidation_everywhere(self) -> None:
        self._deliver()
        (self.workspace / "api/late-change.py").write_text("x = 1\n", encoding="utf-8")

        apply_plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, apply_plan["delivery_phase"])
        self.assertFalse(apply_plan["ready"])
        self.assertEqual(["api"], apply_plan["stale_snapshot_repos"])

        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["ready"])
        self.assertFalse(archive["root_movable"])
        self.assertEqual([], archive["batches"])

        code, routed = workflow_router.route(self.workspace, command="archive", arguments="cross-repo")
        self.assertEqual(0, code, routed)
        self.assertEqual("recommend_command", routed["action"])
        self.assertEqual("/helix:apply cross-repo", routed["recommendation"])

        code, looped = workflow_router.route(self.workspace, command="propose", arguments="cross-repo --loop")
        self.assertEqual(0, code, looped)
        self.assertEqual("workflows/workspace/apply.md", looped["workflow"])

        status = project_status.snapshot(self.workspace, "cross-repo")["features"][0]
        self.assertEqual(adaptive.NEEDS_REVALIDATION, status["delivery_phase"])
        self.assertTrue(status["needs_revalidation"])
        self.assertEqual("/helix:apply cross-repo", status["next_command"])

    # ---------- reassessment P1-1: a newer rejection supersedes an older pass ----------

    def test_new_reject_on_same_snapshot_blocks_unfinished_archive(self) -> None:
        """The reproduced case: sealed receipt, then a REJECT on the same snapshot."""
        self._deliver()
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, self._phase())

        self._review(verdict="REJECT")  # same frozen snapshot, newer record

        # Sealing refuses...
        repos = self._repos()
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("REJECT" in gap for gap in sealed["gaps"]))
        # ...and every delivery entry point agrees with it.
        self.assertEqual(adaptive.NEEDS_REVALIDATION, self._phase())

        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["ready"])
        self.assertEqual([], archive["batches"])
        code, routed = workflow_router.route(self.workspace, command="archive", arguments="cross-repo")
        self.assertEqual("recommend_command", routed["action"])
        self.assertEqual("/helix:apply cross-repo", routed["recommendation"])
        code, looped = workflow_router.route(self.workspace, command="propose", arguments="cross-repo --loop")
        self.assertEqual("workflows/workspace/apply.md", looped["workflow"])
        status = project_status.snapshot(self.workspace, "cross-repo")["features"][0]
        self.assertEqual(adaptive.NEEDS_REVALIDATION, status["delivery_phase"])

        self._review(verdict="APPROVE")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, self._phase())
        self.assertFalse(workspace.workspace_archive_preflight(self.workspace, "cross-repo")["ready"])
        self.assertTrue(adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, self._phase())

    def test_new_failing_check_on_same_snapshot_blocks_unfinished_archive(self) -> None:
        self._deliver()
        adaptive.record_check(
            self.workspace, "cross-repo", ac="AC-01", repo="api",
            command=[sys.executable, "-c", "import sys; sys.exit(1)"],
            cwd=self.workspace / "api", environment=["CI"], evidence="machine",
            repositories=self._repos(),
        )
        self.assertEqual(adaptive.NEEDS_REVALIDATION, self._phase())
        self.assertFalse(workspace.workspace_archive_preflight(self.workspace, "cross-repo")["ready"])

    def test_reject_does_not_reopen_already_archived_children(self) -> None:
        """Supersession blocks pending work; a completed archive stays archived."""
        sealed = self._deliver()
        receipt_sha = str(sealed["receipt_sha256"])
        self._archive_child("web", receipt_sha)
        self._review(verdict="REJECT")
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertEqual("completed", verdict["children"]["web"]["state"])

    def test_new_reject_blocks_root_move_after_all_children_are_archived(self) -> None:
        receipt_sha = self._deliver()["receipt_sha256"]
        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
            self._delivery_choice(repo)
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, self._phase())

        self._review(verdict="REJECT")
        self.assertFalse(adaptive.seal_receipt(self.workspace, "cross-repo", self._repos())["sealed"])
        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertFalse(archive["root_movable"])
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertTrue(all(child["state"] == "completed" for child in verdict["children"].values()))

    def test_executed_optional_focused_reject_blocks_delivery(self) -> None:
        self._deliver()
        self._review(verdict="REJECT", risk=sorted(adaptive.FOCUSED_RISKS)[0])
        self.assertFalse(adaptive.seal_receipt(self.workspace, "cross-repo", self._repos())["sealed"])
        self.assertEqual(adaptive.NEEDS_REVALIDATION, self._phase())

    # ---------- reassessment P1-4: partial archive breakpoints ----------

    def test_completed_preflight_rejects_root_moved_before_its_children(self) -> None:
        self._deliver()
        root = self.workspace / "docs/specs/active/cross-repo"
        spec = root / "spec.md"
        spec.write_text(spec.read_text(encoding="utf-8").replace("status: implemented", "status: completed"), encoding="utf-8")
        root.rename(self.workspace / "docs/specs/completed/cross-repo")
        self.assertFalse(adaptive.delivery_verdict(self.workspace, "cross-repo", state="completed")["ready"])
        with self.assertRaises(workspace.WorkspaceError):
            workspace.workspace_completed_preflight(self.workspace, "cross-repo")

    def test_committing_only_archived_artifacts_does_not_block_root_move(self) -> None:
        receipt_sha = self._deliver()["receipt_sha256"]
        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
        web = self.workspace / "web"
        _git(web, "add", "--", "docs/specs/completed/cross-repo")
        _git(web, "commit", "-qm", "Record synthetic delivery artifacts")
        self._delivery_choice("web", "delivered")
        self._delivery_choice("api")
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, self._phase())

    def test_sibling_revalidation_keeps_archived_child_history_valid(self) -> None:
        """The reproduced case: archive web, fix api, re-seal; web stays valid."""
        sealed = self._deliver()
        receipt_sha = str(sealed["receipt_sha256"])
        self._archive_child("web", receipt_sha)
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, self._phase())

        # Fix api: code changes, re-check and re-review on the new snapshot.
        (self.workspace / "api/fix.txt").write_text("fix\n", encoding="utf-8")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, self._phase())
        self._record_checks()
        self._review()
        resealed = adaptive.seal_receipt(self.workspace, "cross-repo", self._repos())
        self.assertTrue(resealed["sealed"])
        self.assertNotEqual(receipt_sha, resealed["receipt_sha256"])

        # web's historical thin receipt binds to its frozen receipt and is
        # still accepted; only api remains pending.
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, verdict["phase"])
        self.assertEqual(["api"], verdict["pending_repos"])
        self.assertEqual("completed", verdict["children"]["web"]["state"])
        self.assertTrue(verdict["children"]["web"]["content_unchanged"])

        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertTrue(archive["ready"])
        self.assertEqual([["api"]], archive["batches"])

    def test_archived_child_content_drift_blocks_with_explicit_disposition(self) -> None:
        sealed = self._deliver()
        self._archive_child("web", str(sealed["receipt_sha256"]))
        # Change the archived child's code after its archive.
        (self.workspace / "web/post-archive.txt").write_text("drift\n", encoding="utf-8")
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertTrue(
            any("cannot reuse frozen evidence" in issue for issue in verdict["issues"])
        )
        self.assertIn("web", " ".join(verdict["issues"]))

    def test_root_move_interruption_is_recoverable(self) -> None:
        """The reproduced case: root spec says completed but dir is still active."""
        sealed = self._deliver()
        receipt_sha = str(sealed["receipt_sha256"])
        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
            self._delivery_choice(repo)
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, self._phase())

        root_active = self.workspace / "docs/specs/active/cross-repo"
        spec = root_active / "spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("status: implemented", "status: completed"),
            encoding="utf-8",
        )
        # Interrupted before the directory move: still resumable, not Apply.
        self.assertEqual(adaptive.ROOT_ARCHIVABLE, self._phase())
        archive = workspace.workspace_archive_preflight(self.workspace, "cross-repo")
        self.assertTrue(archive["root_movable"])
        code, routed = workflow_router.route(self.workspace, command="archive", arguments="cross-repo")
        self.assertEqual(0, code, routed)
        self.assertEqual("workflows/workspace/archive.md", routed["workflow"])

        adaptive.finalize_root_archive(self.workspace, "cross-repo")
        self.assertEqual(adaptive.ARCHIVED, self._phase(state="completed"))

    def test_completed_child_with_missing_thin_receipt_is_not_skipped(self) -> None:
        sealed = self._deliver()
        receipt_sha = str(sealed["receipt_sha256"])
        self._archive_child("web", receipt_sha)
        (self.workspace / "web/docs/specs/completed/cross-repo/delivery-receipt.md").unlink()
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual("invalid", verdict["children"]["web"]["state"])
        self.assertIn("thin delivery receipt is missing", verdict["children"]["web"]["reason"])
        self.assertFalse(workspace.workspace_archive_preflight(self.workspace, "cross-repo")["ready"])

    def test_wrong_child_identity_blocks_archive(self) -> None:
        self._prepare_for_apply()
        spec = self.workspace / "web/docs/specs/active/cross-repo/spec.md"
        spec.write_text(
            spec.read_text(encoding="utf-8").replace("workspace_repo: web", "workspace_repo: api"),
            encoding="utf-8",
        )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual("invalid", verdict["children"]["web"]["state"])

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
        self.assertEqual("invalid", verdict["children"]["web"]["state"])
        self.assertIn("never recorded", verdict["children"]["web"]["reason"])

    def test_completed_preflight_respects_reject_verdict(self) -> None:
        sealed = self._deliver()
        receipt_sha = str(sealed["receipt_sha256"])
        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
            self._delivery_choice(repo)
        adaptive.finalize_root_archive(self.workspace, "cross-repo")
        receipt = self.workspace / "docs/specs/completed/cross-repo/delivery-receipt.md"
        text = re.sub(r"\| APPROVE \| R-\d+ \|", "| REJECT | R-01 |", receipt.read_text(encoding="utf-8"))
        receipt.write_text(text, encoding="utf-8")
        with self.assertRaises(workspace.WorkspaceError):
            workspace.workspace_completed_preflight(self.workspace, "cross-repo")

    # ---------- reassessment P1-2: verifiable evidence ----------

    def test_review_must_declare_the_snapshot_it_actually_consumed(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        with self.assertRaisesRegex(adaptive.AdaptiveError, "different snapshot"):
            self._review(reviewed="0" * 64)
        # A reviewer handed the current input is accepted.
        self._review()

    def test_review_source_must_be_verifiable_not_self_reported(self) -> None:
        self._prepare_for_apply()
        adaptive.begin_apply(self.workspace, "cross-repo", self._repos())
        with self.assertRaisesRegex(adaptive.AdaptiveError, "review source"):
            self._review(source="agent")

    @unittest.skipUnless(shutil.which("openssl"), "openssl is required for signature verification")
    def test_independent_review_verifies_external_signature_and_payload(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._record_checks()
        input_data = adaptive.review_input(self.workspace, "cross-repo", repos)
        private_key = self.workspace / "fixture-review-private.pem"
        public_key = self.workspace / "fixture-review-public.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-out", str(private_key)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)], check=True, capture_output=True)
        payload = {
            "schema_version": 1, "sequence": 1, "feature": "cross-repo", "mode": "independent_cross_repo",
            "verdict": "APPROVE", "reviewer": REVIEWER, "source": "host", "risk": None,
            **{name: input_data[name] for name in ("scope_sha256", "contract_sha256", "check_plan_sha256", "workspace_sha256")},
        }
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(private_key)],
            input=adaptive.review_attestation_bytes(payload), check=True, capture_output=True,
        ).stdout
        attestation = {"payload": payload, "signature": base64.b64encode(signature).decode("ascii")}
        snapshots, _ = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)
        options = {
            "mode": "independent_cross_repo", "snapshots": snapshots, "reviewer": REVIEWER,
            "reviewed_scope_sha256": input_data["scope_sha256"], "source": "host",
        }
        with patch.dict(os.environ, {"HELIXHARNESS_REVIEW_PUBLIC_KEY": str(public_key)}):
            with self.assertRaises(adaptive.AdaptiveError):
                adaptive.record_review(self.workspace, "cross-repo", verdict="APPROVE", **options)
            with self.assertRaises(adaptive.AdaptiveError):
                adaptive.record_review(self.workspace, "cross-repo", verdict="REJECT", attestation=attestation, **options)
            first = adaptive.record_review(self.workspace, "cross-repo", verdict="APPROVE", attestation=attestation, **options)
            self.assertTrue(adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])
            rejected_payload = {**payload, "sequence": 3, "verdict": "REJECT"}
            rejected_signature = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(private_key)],
                input=adaptive.review_attestation_bytes(rejected_payload), check=True, capture_output=True,
            ).stdout
            adaptive.record_review(
                self.workspace, "cross-repo", verdict="REJECT", **options,
                attestation={"payload": rejected_payload, "signature": base64.b64encode(rejected_signature).decode("ascii")},
            )
            repeated = adaptive.record_review(self.workspace, "cross-repo", verdict="APPROVE", attestation=attestation, **options)
            self.assertEqual(first["id"], repeated["id"])
            self.assertFalse(adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])
            for sequence in (2, 4):
                followup = {**payload, "sequence": sequence}
                signature = subprocess.run(
                    ["openssl", "dgst", "-sha256", "-sign", str(private_key)],
                    input=adaptive.review_attestation_bytes(followup), check=True, capture_output=True,
                ).stdout
                proof = {"payload": followup, "signature": base64.b64encode(signature).decode("ascii")}
                if sequence < 3:
                    with self.assertRaises(adaptive.AdaptiveError):
                        adaptive.record_review(self.workspace, "cross-repo", verdict="APPROVE", attestation=proof, **options)
                else:
                    adaptive.record_review(self.workspace, "cross-repo", verdict="APPROVE", attestation=proof, **options)
            self.assertTrue(adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])

    def test_implementer_cannot_be_the_independent_reviewer(self) -> None:
        self._prepare_for_apply()
        adaptive.begin_apply(self.workspace, "cross-repo", self._repos())
        with self.assertRaisesRegex(adaptive.AdaptiveError, "cannot act as the independent"):
            self._review(reviewer=WRITER)

    def test_receipt_cannot_be_forged_without_ledger_records(self) -> None:
        self._prepare_for_apply()
        forged = (
            "---\nfeature: cross-repo\nexecution_scope: workspace\n"
            f"workspace_mode: adaptive\nreceipt_version: {adaptive.ADAPTIVE_RECEIPT_VERSION}\n"
            f"contract_sha256: {'0' * 64}\n---\n# forged\n\n"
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
        self.assertIn(verdict["phase"], {adaptive.NEEDS_APPLY, adaptive.NEEDS_REVALIDATION, "invalid"})
        self.assertFalse(verdict["ready"])
        self.assertTrue(verdict["issues"])

    def test_seal_requires_real_check_results_and_review(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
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
        repos = self._repos()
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
        self._prepare_for_apply()
        repos = self._repos()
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

    def test_stub_success_does_not_satisfy_an_approved_integration_plan(self) -> None:
        """Approved Check binds repos, environment and command: a stub is not evidence."""
        self._write_overview(
            status="implemented",
            approved="repos=api,web; env=integration; cmd=e2e-runner",
        )
        self._write_children()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        # A unit-test stand-in that exits 0 but is not the approved command
        # and lacks the integration environment.
        record = adaptive.record_check(
            self.workspace, "cross-repo", ac="AC-01", repo="api",
            command=[sys.executable, "-c", "print('stub ok')"],
            cwd=self.workspace / "api", environment=["CI"],
            evidence="machine", repositories=repos,
        )
        self.assertEqual("passed", record["result"])
        self.assertIsNotNone(record["plan_mismatch"])
        self._record_checks(command=[sys.executable, "-c", "print('ok')"], environment=["CI"])
        self._review()
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(any("approved" in gap for gap in sealed["gaps"]))

    def test_manual_smoke_does_not_replace_approved_machine_integration(self) -> None:
        self._write_overview(status="implemented", approved="repos=api,web; env=integration; cmd=e2e-runner")
        self._write_children()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        adaptive.record_manual_check(
            self.workspace, "cross-repo", ac="AC-01", confirmed_by="Fixture tester",
            summary="API-only smoke check", repositories=repos,
        )
        self._review()
        self.assertFalse(adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])
        self.assertFalse(workspace.workspace_archive_preflight(self.workspace, "cross-repo")["ready"])

    @unittest.skipUnless(shutil.which("openssl"), "openssl is required for signature verification")
    def test_approved_integration_requires_signed_results_from_each_repo(self) -> None:
        self._write_overview(status="implemented", approved="repos=api,web; env=integration; cmd=fixture-e2e")
        self._write_children()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._review()
        private_key = self.workspace / "fixture-check-private.pem"
        public_key = self.workspace / "fixture-check-public.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-out", str(private_key)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)], check=True, capture_output=True)
        for repo in ("api", "web"):
            args = {"ac": "AC-01", "repo": repo, "command": ["fixture-e2e"], "environment": ["integration"]}
            payload = {
                **adaptive.check_attestation_input(self.workspace, "cross-repo", **args),
                "sequence": 1, "exit_code": 0,
                "output_sha256": workflow.artifact_receipt("synthetic integration result"),
            }
            signature = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(private_key)],
                input=adaptive.review_attestation_bytes(payload), check=True, capture_output=True,
            ).stdout
            proof = {"payload": payload, "signature": base64.b64encode(signature).decode("ascii")}
            with patch.dict(os.environ, {"HELIXHARNESS_CHECK_PUBLIC_KEY": str(public_key)}):
                record = adaptive.record_check(
                    self.workspace, "cross-repo", **args, cwd=self.workspace / repo,
                    evidence="machine", repositories=repos, attestation=proof,
                )
                self.assertTrue(record["trusted_run"])
                self.assertEqual(repo == "web", adaptive.seal_receipt(self.workspace, "cross-repo", repos)["sealed"])

    def test_code_change_during_check_marks_result_unusable(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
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
        repos = self._repos()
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
        self._write_overview(status="implemented", focus="\n**Focused-review:** migration rollback\n")
        self._write_children()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._record_checks()
        self._review()
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertFalse(sealed["sealed"])
        self.assertTrue(
            any("required focused re-review missing: migration rollback" in gap for gap in sealed["gaps"])
        )
        self._review(risk="migration rollback")
        sealed = adaptive.seal_receipt(self.workspace, "cross-repo", repos)
        self.assertTrue(sealed["sealed"])
        self.assertEqual(1, len(sealed["focused"]))
        self.assertNotEqual(sealed["review"], sealed["focused"][0])

    def test_unrecognized_focused_declaration_is_an_error(self) -> None:
        """A typo in a required-focus declaration never silently drops the gate."""
        self._write_overview(status="implemented", focus="\n**Focused-review:** migraton rollback\n")
        self._write_children()
        with self.assertRaisesRegex(adaptive.AdaptiveError, "not recognized"):
            adaptive.required_focus_risks(
                (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
            )

    def test_uncommitted_change_on_different_commits_is_distinguishable(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        before = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)[0]
        base_api = next(item for item in before if item["repo"] == "api")["base"]
        api = self.workspace / "api"
        (api / "feature.txt").write_text("v1\n", encoding="utf-8")
        _git(api, "add", "feature.txt")
        _git(api, "commit", "-qm", "feature work")
        after = adaptive.collect_snapshots(self.workspace, "cross-repo", repos)[0]
        self.assertNotEqual(
            next(item for item in before if item["repo"] == "api")["digest"],
            next(item for item in after if item["repo"] == "api")["digest"],
        )
        self.assertEqual(base_api, next(item for item in after if item["repo"] == "api")["base"])

    # ---------- reassessment P2-1: immutable first baseline and write domains ----------

    def test_begin_apply_records_baseline_before_any_write_and_reuses_it(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        first = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("recorded", first["baselines"]["api"]["first_baseline"])
        state_path = self.workspace / "api/.helixharness/workflow/cross-repo/apply-state.json"
        baseline_head = json.loads(state_path.read_text(encoding="utf-8"))["apply_baseline_head"]
        adaptive.release_writer(self.workspace, "cross-repo")
        second = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("reused", second["baselines"]["api"]["first_baseline"])
        self.assertEqual(
            baseline_head,
            json.loads(state_path.read_text(encoding="utf-8"))["apply_baseline_head"],
        )

    def test_lost_baseline_copy_is_restored_from_the_immutable_fact(self) -> None:
        """The reproduced case: state file lost after a new commit must not re-capture."""
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        state_path = self.workspace / "api/.helixharness/workflow/cross-repo/apply-state.json"
        original_state = json.loads(state_path.read_text(encoding="utf-8"))
        adaptive.release_writer(self.workspace, "cross-repo")
        # New commit, then lose the baseline copy.
        api = self.workspace / "api"
        (api / "later.txt").write_text("later\n", encoding="utf-8")
        _git(api, "add", "later.txt")
        _git(api, "commit", "-qm", "later work")
        state_path.unlink()

        resumed = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("restored", resumed["baselines"]["api"]["first_baseline"])
        self.assertEqual(original_state, json.loads(state_path.read_text(encoding="utf-8")))

    def test_incomplete_baseline_copy_is_restored_not_trusted(self) -> None:
        """A state that only kept HEAD is not a usable first baseline."""
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        state_path = self.workspace / "web/.helixharness/workflow/cross-repo/apply-state.json"
        state_path.write_text(json.dumps({"apply_baseline_head": "a" * 40}), encoding="utf-8")
        self.assertIsNone(adaptive._repo_first_baseline(self.workspace / "web", "cross-repo"))
        adaptive.release_writer(self.workspace, "cross-repo")
        resumed = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("restored", resumed["baselines"]["web"]["first_baseline"])

    def test_missing_baseline_without_a_fact_refuses_to_start(self) -> None:
        """No ledger fact and no baseline after Apply started: refuse, never guess."""
        self._deliver()
        ledger_path = self.workspace / ".helixharness/workspace/cross-repo/ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["first_baselines"] = {}
        ledger["writer_lease"]["status"] = "released"
        ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
        (self.workspace / "api/.helixharness/workflow/cross-repo/apply-state.json").unlink()
        with self.assertRaisesRegex(adaptive.AdaptiveError, "re-capturing"):
            adaptive.begin_apply(self.workspace, "cross-repo", self._repos())

    def test_second_writer_for_same_domain_is_rejected_until_released(self) -> None:
        self._prepare_for_apply()
        repos = self._repos()
        adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self._writer("writer-second")
        with self.assertRaisesRegex(adaptive.AdaptiveError, "another writer"):
            adaptive.begin_apply(self.workspace, "cross-repo", repos)
        with self.assertRaisesRegex(adaptive.AdaptiveError, "explicit confirmed release"):
            adaptive.release_writer(self.workspace, "cross-repo")
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "apply")
        self.assertFalse(plan["may_write"])
        self.assertEqual("held", plan["writer_lease"]["status"])
        adaptive.release_writer(self.workspace, "cross-repo", confirm=True)
        resumed = adaptive.begin_apply(self.workspace, "cross-repo", repos)
        self.assertEqual("held", resumed["writer_lease"])

    def test_two_features_cannot_write_the_same_repo_at_once(self) -> None:
        """The lease is exclusive per repository path, not per feature."""
        self._prepare_for_apply()
        adaptive.begin_apply(self.workspace, "cross-repo", self._repos())

        # A second feature over the same repos, held by another writer.
        (self.workspace / "docs/specs/active/other").mkdir(parents=True, exist_ok=True)
        (self.workspace / "docs/specs/active/other/spec.md").write_text(
            (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
            .replace("feature: cross-repo", "feature: other"),
            encoding="utf-8",
        )
        self._writer("writer-other")
        with self.assertRaisesRegex(adaptive.AdaptiveError, "same repositories"):
            adaptive.begin_apply(self.workspace, "other", self._repos())

    def test_concurrent_workspaces_with_same_owner_share_the_physical_repo_lease(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self._prepare_for_apply()
        repos = self._repos()
        other = self.workspace / "other-workspace"
        other.mkdir()
        start = Barrier(2)

        def acquire(root: Path) -> str:
            start.wait(timeout=10)
            try:
                return adaptive.begin_apply(root, "cross-repo", repos)["writer_lease"]
            except adaptive.AdaptiveError as exc:
                if "same repositories" not in str(exc):
                    raise
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(acquire, (self.workspace, other)))
        self.assertCountEqual(["held", "blocked"], results)
        winner, loser = (self.workspace, other) if results[0] == "held" else (other, self.workspace)
        adaptive.release_writer(winner, "cross-repo")
        # A different feature may claim the same repositories after release.
        self.assertEqual("held", adaptive.begin_apply(loser, "after-release", repos)["writer_lease"])

    def test_missing_first_baseline_blocks_completion(self) -> None:
        self._deliver()
        state_path = self.workspace / "web/.helixharness/workflow/cross-repo/apply-state.json"
        state_path.unlink()
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertTrue(any("first baseline" in issue for issue in verdict["issues"]))

    # ---------- reassessment P1-3: clause content and recoverable revisions ----------

    def test_clause_body_change_invalidates_evidence_without_code_drift(self) -> None:
        """The reproduced case: a changed promise in the same clause ID."""
        self._deliver()
        self.assertEqual(adaptive.ARCHIVE_IN_PROGRESS, self._phase())
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec_path.write_text(
            spec_path.read_text(encoding="utf-8").replace(
                "成功语义：返回 200。", "成功语义：返回 201，并输出审计日志。"
            ),
            encoding="utf-8",
        )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])
        self.assertTrue(any("contract content changed" in issue for issue in verdict["issues"]))
        self.assertFalse(adaptive.seal_receipt(self.workspace, "cross-repo", self._repos())["sealed"])
        self.assertFalse(workspace.workspace_archive_preflight(self.workspace, "cross-repo")["ready"])

    def test_global_constraint_change_invalidates_evidence(self) -> None:
        self._deliver()
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec_path.write_text(
            spec_path.read_text(encoding="utf-8").replace(
                "先发布 API，再发布 Web。", "先发布 API，再发布 Web；不兼容旧客户端。"
            ),
            encoding="utf-8",
        )
        verdict = adaptive.delivery_verdict(self.workspace, "cross-repo")
        self.assertEqual(adaptive.NEEDS_REVALIDATION, verdict["phase"])

    def test_clause_change_triggers_rebind_only_for_repos_referencing_it(self) -> None:
        self._write_overview(status="ready")
        self._write_children(status="ready")
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec_path.write_text(
            spec_path.read_text(encoding="utf-8").replace(
                "成功语义：返回 200。", "成功语义：返回 201。"
            ),
            encoding="utf-8",
        )
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "propose")
        self.assertEqual({"api", "web"}, {job["repo"] for job in plan["jobs"]})
        for job in plan["jobs"]:
            self.assertEqual("referenced clauses changed", job["adaptive_binding_reason"])

    def test_unrelated_handoff_edit_does_not_rebind_any_repo(self) -> None:
        self._write_overview(status="ready")
        self._write_children(status="ready")
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec_path.write_text(
            spec_path.read_text(encoding="utf-8").replace(
                "## 背景、目标与范围\n\n协调 API 与 Web 完成一次兼容变更。",
                "## 背景、目标与范围\n\n协调 API 与 Web 完成一次兼容变更（背景补充说明）。",
            ),
            encoding="utf-8",
        )
        plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "propose")
        self.assertEqual([], [job["repo"] for job in plan["jobs"]])
        self.assertEqual("current", plan["repo_results"]["web"]["binding"])

    def test_amendment_is_compare_and_swap_under_lock(self) -> None:
        self._deliver()
        spec_text = (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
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
        text = receipt_path.read_text(encoding="utf-8")
        self.assertIn("RV-01", text)
        self.assertNotIn("RV-02", text)

    def test_amendment_survives_interruption_between_ledger_and_receipt(self) -> None:
        """Fault injection: ledger committed, receipt write interrupted."""
        self._deliver()
        spec_text = (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
        contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
        receipt_path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
        original = receipt_path.read_text(encoding="utf-8")
        prior = workflow.artifact_receipt(original)

        real_write = adaptive.atomic_write_text
        target = receipt_path.resolve()

        def flaky(path, text, **kwargs):
            # Let the ledger write succeed; fail the receipt publish only.
            if Path(path).resolve() == target:
                raise adaptive.AtomicWriteError("injected crash before receipt publish")
            return real_write(path, text, **kwargs)

        with patch.object(adaptive, "atomic_write_text", flaky):
            with self.assertRaisesRegex(adaptive.AdaptiveError, "cannot write amended"):
                adaptive.amend_adaptive_receipt(
                    self.workspace, "cross-repo", updated_receipt=original,
                    expected_prior_sha256=prior, reason="interrupted change",
                    affected=["C-01"], contracts=contracts, acceptances=acceptances,
                )
        # The receipt was never replaced.
        self.assertEqual(prior, workflow.artifact_receipt(receipt_path.read_text(encoding="utf-8")))

        # Recovery: a retry of the same amendment replays the prepared
        # revision instead of losing it or creating a duplicate.
        second = adaptive.amend_adaptive_receipt(
            self.workspace, "cross-repo", updated_receipt=original,
            expected_prior_sha256=prior, reason="interrupted change",
            affected=["C-01"], contracts=contracts, acceptances=acceptances,
        )
        self.assertTrue(second.get("recovered"))
        self.assertEqual("RV-01", second["revision"])
        text = receipt_path.read_text(encoding="utf-8")
        self.assertEqual(1, text.count("| RV-01 |"))
        self.assertNotIn("RV-02", text)
        # The history is committed and consistent with the published receipt.
        ledger = json.loads(
            (self.workspace / ".helixharness/workspace/cross-repo/ledger.json").read_text(encoding="utf-8")
        )
        self.assertEqual(["RV-01"], [item["revision"] for item in ledger["receipt_revisions"]])
        self.assertEqual("committed", ledger["receipt_revisions"][0]["status"])

    def test_revision_history_is_derived_from_ledger_not_caller_text(self) -> None:
        self._deliver()
        spec_text = (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
        contracts, acceptances = adaptive.receipt_contract_refs(spec_text)
        receipt_path = self.workspace / "docs/specs/active/cross-repo/delivery-receipt.md"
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
        spec_text = (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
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

    # ---------- public entry points (reassessment section 2) ----------

    def test_adaptive_child_scope_resolves_through_the_public_router(self) -> None:
        self._write_overview(status="ready")
        repo = self.workspace / "api"

        def assert_handoff() -> None:
            plan = workspace.workspace_execution_plan(self.workspace, "cross-repo", "propose")
            job = next(job for job in plan["jobs"] if job["repo"] == "api")
            code, routed = workflow_router.route(repo, command="propose", arguments=job["arguments"])
            self.assertEqual(0, code, routed)
            self.assertEqual("load_workflow", routed["action"])
            self.assertEqual(job["expected_execution_scope"], routed["execution_scope"])
            self.assertEqual("adaptive_child", routed["child_binding"])
            self.assertEqual(job["expected_workflow"], routed["workflow"])
            self.assertEqual(job["adaptive_binding"]["clause_sha256"], routed["adaptive_handoff"]["clause_sha256"])
            self.assertTrue(routed["adaptive_handoff"]["required"])

        assert_handoff()
        self._write_child("api", status="ready")
        self._write_overview(status="ready", c01_promise="成功语义：返回 204。")
        assert_handoff()

        for command, arguments in (("apply", "cross-repo"), ("propose", "cross-repo --loop")):
            with self.subTest(command=command):
                code, routed = workflow_router.route(repo, command=command, arguments=arguments)
                self.assertEqual(0, code, routed)
                self.assertEqual("recommend_command", routed["action"])
                self.assertIsNone(routed["workflow"])

    def test_verdict_cli_accepts_ready_and_completed_workspace_states(self) -> None:
        parser = workspace.parser()
        argv = ["--workspace-root", str(self.workspace), "workspace-delivery-verdict", "--feature", "cross-repo"]
        self._write_overview(status="ready")
        self._write_children(status="ready")
        args = parser.parse_args(argv)
        self.assertEqual(adaptive.NEEDS_APPLY, args.handler(self.workspace, args)["phase"])
        receipt_sha = self._deliver()["receipt_sha256"]
        for repo in ("api", "web"):
            self._archive_child(repo, receipt_sha)
            self._delivery_choice(repo)
        common = ["--workspace-root", str(self.workspace)]
        finalize = parser.parse_args([*common, "workspace-finalize-archive", "--feature", "cross-repo"])
        finalize.handler(self.workspace, finalize)
        args = parser.parse_args([*argv, "--completed"])
        self.assertEqual(adaptive.ARCHIVED, args.handler(self.workspace, args)["phase"])
        release = parser.parse_args([*common, "workspace-release-writer", "--feature", "cross-repo"])
        self.assertEqual("released", release.handler(self.workspace, release)["writer_lease"])

    def test_validate_adaptive_child_is_a_real_entry_point_from_the_public_command(self) -> None:
        self._write_overview(status="ready")
        self._write_child("api", status="ready")
        args = workspace.parser().parse_args([
            "--workspace-root", str(self.workspace), "validate-adaptive-child",
            "--feature", "cross-repo", "--repo-path", str(self.workspace / "api"),
        ])
        result = args.handler(self.workspace, args)
        self.assertEqual("api", result["repo"])
        self.assertEqual("adaptive_child", result["execution_scope"])

        # A changed clause body makes the handoff stale.
        spec_path = self.workspace / "docs/specs/active/cross-repo/spec.md"
        spec_path.write_text(
            spec_path.read_text(encoding="utf-8").replace("成功语义：返回 200。", "成功语义：返回 201。"),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(workspace.WorkspaceError, "clause binding is stale"):
            args.handler(self.workspace, args)

    def test_record_check_runs_the_documented_command_form(self) -> None:
        """The documented CLI form executes the command and records its exit code."""
        self._prepare_for_apply()
        adaptive.begin_apply(self.workspace, "cross-repo", self._repos())
        marker = self.workspace / "check-ran.txt"
        args = workspace.parser().parse_args([
            "--workspace-root", str(self.workspace), "workspace-record-check",
            "--feature", "cross-repo", "--ac", "AC-01", "--repo", "api",
            "--environment", "CI", "--evidence", "machine",
            "--command", sys.executable, "-c",
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
        ])
        record = args.handler(self.workspace, args)
        self.assertEqual("passed", record["result"])
        self.assertEqual(0, record["exit_code"])
        self.assertTrue(marker.is_file())

    def test_workflow_target_recognizes_adaptive_child(self) -> None:
        target = workflow_target.resolve_workflow_target(self.workspace / "api", "propose", "adaptive_child")
        self.assertEqual("single", target["execution_scope"])
        self.assertEqual("adaptive_child", target["child_binding"])

    # ---------- Router / status / plugins / strict regression ----------

    def test_router_routes_by_delivery_phase(self) -> None:
        self._prepare_for_apply()
        code, result = workflow_router.route(self.workspace, command="apply", arguments="cross-repo")
        self.assertEqual(0, code, result)
        self.assertEqual("workspace", result["execution_scope"])
        self.assertEqual("adaptive", result["workspace_mode"])
        self.assertEqual(adaptive.NEEDS_APPLY, result["delivery_phase"])
        self.assertEqual("workflows/workspace/apply.md", result["workflow"])

    def test_frozen_child_plugin_plan_rejects_adaptive_apply(self) -> None:
        self._prepare_for_apply()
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
            workspace_spec = (self.workspace / "docs/specs/active/cross-repo/spec.md").read_text(encoding="utf-8")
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
            self._delivery_choice("api", "delivered")


if __name__ == "__main__":
    unittest.main()

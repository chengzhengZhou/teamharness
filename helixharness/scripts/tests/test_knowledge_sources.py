"""Global knowledge source: registration, resolution, safe reads, pin and lint.

All repositories, remotes and home directories are synthetic temporary fixtures.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import env_sandbox  # noqa: E402
import knowledge_sources as ks  # noqa: E402
import user_config  # noqa: E402

REMOTE = "https://git.example.invalid/example-org/domain-kb.git"
OTHER_REMOTE = "https://git.example.invalid/example-org/other-kb.git"
MISSING_COMMIT = "a" * 40


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True)
    return result.stdout.strip()


def manifest_text(remote: str = REMOTE, *, pinned: str = "", required: str = "false",
                  extra: str = "") -> str:
    return ("# synthetic registration\n"
            "version: 1\n"
            "sources:\n"
            "  - id: domain-kb\n"
            f"    remote: {remote}\n"
            "    ref: main\n"
            f"    pinned_commit: {pinned}  # keep comment\n"
            f"{extra}"
            f"    required: {required}\n")


class KnowledgeFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="helix-knowledge-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        patch = mock.patch.dict(os.environ, {
            **env_sandbox.home_vars(self.home),
            "HELIXHARNESS_KNOWLEDGE_HOME": str(self.home / "knowledge"),
            "CODEX_HOME": str(self.home / "codex"),
            "HELIXHARNESS_TELEMETRY_HOME": str(self.home / "telemetry"),
            "HELIXHARNESS_FEEDBACK_HOME": str(self.home / "feedback"),
            "HELIXHARNESS_TELEMETRY_DISABLE_SCHEDULER": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        })
        patch.start()
        self.addCleanup(patch.stop)
        self.project = self.root / "project"
        (self.project / "docs/knowledge").mkdir(parents=True)
        (self.project / "docs/knowledge/index.md").write_text("# 知识索引\n", encoding="utf-8")

    def make_kb(self, name: str = "domain-kb", remote: str = REMOTE) -> Path:
        kb = self.root / name
        result = ks.scaffold(kb)
        self.assertTrue(result["lint"]["ok"], result["lint"]["errors"])
        git(kb, "init", "-q", "-b", "main")
        git(kb, "remote", "add", "origin", remote)
        git(kb, "add", "-A")
        git(kb, "commit", "-q", "-m", "seed")
        return kb

    def head(self, kb: Path) -> str:
        return git(kb, "rev-parse", "HEAD")

    def register(self, text: str | None = None) -> Path:
        path = self.project / "docs/knowledge/external-sources.yaml"
        path.write_text(text if text is not None else manifest_text(), encoding="utf-8")
        return path

    def map_local(self, kb: Path, source_id: str = "domain-kb") -> None:
        ks.set_local_path(f"{source_id}={kb}", user_confirmed=True)


class ManifestTest(unittest.TestCase):
    def test_parses_inline_and_block_scope(self):
        inline = ks.validate_manifest(ks.parse_manifest(
            manifest_text(extra="    scope:\n      systems: [svc-a, svc-b]\n")))
        self.assertEqual(inline[0]["scope"], {"systems": ["svc-a", "svc-b"]})
        self.assertIsNone(inline[0]["pinned_commit"])
        self.assertFalse(inline[0]["required"])
        block = ks.validate_manifest(ks.parse_manifest(
            manifest_text(extra="    scope:\n      systems:\n        - svc-a\n")))
        self.assertEqual(block[0]["scope"], {"systems": ["svc-a"]})

    def test_rejects_malformed_manifests(self):
        cases = {
            "tab": manifest_text().replace("    ref:", "\tref:"),
            "unknown key": manifest_text(extra="    token: abc\n"),
            "duplicate key": manifest_text(extra="    ref: dev\n"),
            "bad version": manifest_text().replace("version: 1", "version: 2"),
            "credential remote": manifest_text("https://user:secret@git.example.invalid/kb.git"),
            "local remote": manifest_text("/srv/kb"),
            "short commit": manifest_text(pinned="abc123"),
            "required value": manifest_text(required="yes"),
            "duplicate system": manifest_text(extra="    scope:\n      systems: [a, a]\n"),
        }
        for label, text in cases.items():
            with self.subTest(label), self.assertRaises(ks.KnowledgeError) as caught:
                ks.validate_manifest(ks.parse_manifest(text))
            self.assertEqual(caught.exception.code, "invalid_manifest")

    def test_only_one_source_is_supported(self):
        second = ("  - id: second-kb\n"
                  f"    remote: {OTHER_REMOTE}\n")
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.validate_manifest(ks.parse_manifest(manifest_text() + second))
        self.assertIn("only one", str(caught.exception))

    def test_remote_validation_and_normalization(self):
        for remote in ("git@git.example.invalid:org/kb.git", "ssh://git@git.example.invalid/org/kb.git", REMOTE):
            with self.subTest(remote):
                self.assertTrue(ks.valid_remote(remote))
        for remote in ("https://token@git.example.invalid/kb.git", "https://git.example.invalid/kb.git?x=1",
                       "file:///srv/kb", "../kb", "C:\\kb", "https://git.example.invalid/"):
            with self.subTest(remote):
                self.assertFalse(ks.valid_remote(remote))
        self.assertEqual(ks.normalize_remote("git@Git.Example.Invalid:org/kb.git"),
                         ks.normalize_remote("https://git.example.invalid/org/kb"))

    def test_source_spec_splits_ref_only_after_the_path(self):
        self.assertEqual(ks.parse_source_spec("kb=git@git.example.invalid:org/kb.git@release"),
                         ("kb", "git@git.example.invalid:org/kb.git", "release"))
        self.assertEqual(ks.parse_source_spec("kb=git@git.example.invalid:org/kb.git"),
                         ("kb", "git@git.example.invalid:org/kb.git", "main"))
        self.assertEqual(ks.parse_source_spec("kb=ssh://git@git.example.invalid/org/kb.git@v1"),
                         ("kb", "ssh://git@git.example.invalid/org/kb.git", "v1"))
        with self.assertRaises(ks.KnowledgeError):
            ks.parse_source_spec("Bad Id=" + REMOTE)


class ResolveTest(KnowledgeFixture):
    def test_unregistered_project_is_unchanged(self):
        result = ks.resolve(self.project)
        self.assertEqual(result, {"declared": False, "status": "not_declared", "usable": False, "blocking": False})
        self.assertFalse((self.home / "knowledge").exists())

    def test_invalid_manifest_degrades_without_blocking(self):
        self.register("version: 1\nsources: nope\n")
        result = ks.resolve(self.project)
        self.assertEqual(result["status"], "invalid_manifest")
        self.assertFalse(result["usable"])
        self.assertFalse(result["blocking"])

    def test_status_progression(self):
        self.register()
        result = ks.resolve(self.project)
        self.assertEqual(result["status"], "not_configured")
        self.assertIn("--knowledge-source-path domain-kb=", result["sources"][0]["hint"])
        self.assertFalse(result["blocking"])

        not_git = self.root / "plain"
        not_git.mkdir()
        self.map_local(not_git)
        self.assertEqual(ks.resolve(self.project)["status"], "unavailable")

        other = self.make_kb("other-kb", OTHER_REMOTE)
        self.map_local(other)
        self.assertEqual(ks.resolve(self.project)["status"], "identity_mismatch")

        kb = self.make_kb()
        self.map_local(kb)
        unpinned = ks.resolve(self.project)
        self.assertEqual(unpinned["status"], "unpinned")
        self.assertTrue(unpinned["usable"])
        self.assertEqual(unpinned["sources"][0]["effective_commit"], self.head(kb))

        ks.pin(self.project, None, None, user_confirmed=True)
        ready = ks.resolve(self.project)
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["sources"][0]["behind"], 0)

        (kb / "changelog.md").write_text("# 变更记录\n\n- later\n", encoding="utf-8")
        git(kb, "commit", "-qam", "later")
        self.assertEqual(ks.resolve(self.project)["sources"][0]["behind"], 1)

    def test_missing_commit_and_index(self):
        kb = self.make_kb()
        self.map_local(kb)
        self.register(manifest_text(pinned=MISSING_COMMIT))
        self.assertEqual(ks.resolve(self.project)["status"], "commit_missing")

        git(kb, "rm", "-q", "knowledge/index.md")
        git(kb, "commit", "-qm", "drop index")
        self.register()
        self.assertEqual(ks.resolve(self.project)["status"], "index_missing")

    def test_required_source_blocks_when_unusable(self):
        self.register(manifest_text(required="true"))
        result = ks.resolve(self.project)
        self.assertEqual(result["status"], "not_configured")
        self.assertTrue(result["blocking"])

    def test_cli_resolve_reports_json(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = ks.main(["resolve", "--repo-root", str(self.project)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "not_declared")


class ReadTest(KnowledgeFixture):
    def setUp(self):
        super().setUp()
        self.kb = self.make_kb()
        self.map_local(self.kb)
        self.register()

    def test_index_lists_rows_at_effective_commit(self):
        listing = ks.index(self.project, None, None)
        self.assertEqual(listing["commit"], self.head(self.kb))
        paths = [row["path"] for row in listing["rows"]]
        self.assertIn("knowledge/systems/example-service.md", paths)
        self.assertIn("knowledge/decisions/", paths)
        self.assertTrue(all(row["exists"] for row in listing["rows"]))

    def test_reads_committed_content_not_working_tree(self):
        commit = self.head(self.kb)
        (self.kb / "knowledge/glossary.md").write_text("uncommitted edit\n", encoding="utf-8")
        result = ks.read(self.project, None, "knowledge/glossary.md", None)
        self.assertEqual(result["commit"], commit)
        self.assertNotIn("uncommitted edit", result["content"])
        directory_child = ks.read(self.project, None, "knowledge/decisions/ADR-0001-example-order-events.md", None)
        self.assertIn("ADR-0001", directory_child["content"])

    def test_truncates_at_max_bytes(self):
        result = ks.read(self.project, None, "knowledge/systems/example-service.md", None, max_bytes=10)
        self.assertTrue(result["truncated"])
        self.assertGreater(result["bytes"], 10)
        self.assertLessEqual(len(result["content"].encode("utf-8")), 10)
        with self.assertRaises(ks.KnowledgeError):
            ks.read(self.project, None, "knowledge/glossary.md", None, max_bytes=0)

    def test_rejects_unsafe_or_unindexed_paths(self):
        (self.kb / "knowledge/secret-notes.md").write_text("hidden\n", encoding="utf-8")
        os.symlink("glossary.md", self.kb / "knowledge/link.md")
        git(self.kb, "add", "-A")
        git(self.kb, "commit", "-qm", "unindexed and symlink")
        index = self.kb / "knowledge/index.md"
        index.write_text(index.read_text(encoding="utf-8") + "| link.md | 链接 | 测试 |\n", encoding="utf-8")
        git(self.kb, "commit", "-qam", "index symlink")
        cases = {
            "KNOWLEDGE.md": "not_indexed",
            "harness/README.md": "not_indexed",
            "knowledge/../KNOWLEDGE.md": "unsafe_path",
            "/etc/hosts": "unsafe_path",
            "knowledge/secret-notes.md": "not_indexed",
            "knowledge/link.md": "unsafe_path",
        }
        for path, code in cases.items():
            with self.subTest(path), self.assertRaises(ks.KnowledgeError) as caught:
                ks.read(self.project, None, path, None)
            self.assertEqual(caught.exception.code, code)

    def test_scope_filters_other_systems(self):
        self.register(manifest_text(extra="    scope:\n      systems: [billing]\n"))
        listing = ks.index(self.project, None, None)
        self.assertIn("knowledge/systems/example-service.md", listing["filtered_out"])
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.read(self.project, None, "knowledge/systems/example-service.md", None)
        self.assertEqual(caught.exception.code, "not_indexed")
        self.assertIn("glossary", ks.read(self.project, None, "knowledge/glossary.md", None)["path"])

    def test_explicit_commit_and_unknown_source(self):
        first = self.head(self.kb)
        (self.kb / "knowledge/glossary.md").write_text("# 术语\n\nnew\n", encoding="utf-8")
        git(self.kb, "commit", "-qam", "update glossary")
        old = ks.read(self.project, None, "knowledge/glossary.md", first)
        self.assertEqual(old["commit_source"], "explicit")
        self.assertNotIn("new", old["content"].splitlines())
        for commit, code in (("abc", "commit_invalid"), (MISSING_COMMIT, "commit_missing")):
            with self.subTest(commit), self.assertRaises(ks.KnowledgeError) as caught:
                ks.read(self.project, None, "knowledge/glossary.md", commit)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.index(self.project, "unknown-kb", None)
        self.assertEqual(caught.exception.code, "source_unknown")

    def test_unusable_source_refuses_reads(self):
        ks.set_local_path(None, reset="domain-kb", user_confirmed=True)
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.read(self.project, None, "knowledge/glossary.md", None)
        self.assertEqual(caught.exception.code, "not_configured")


class RegistrationWriteTest(KnowledgeFixture):
    def test_declare_rejections(self):
        spec = f"domain-kb={REMOTE}"
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.declare(self.project, spec, required=False, user_confirmed=False)
        self.assertEqual(caught.exception.code, "confirmation_required")
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.declare(self.project, "domain-kb=https://u:p@git.example.invalid/kb.git", required=False,
                       user_confirmed=True)
        self.assertEqual(caught.exception.code, "source_spec_invalid")

        bare = self.root / "bare"
        bare.mkdir()
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.declare(bare, spec, required=False, user_confirmed=True)
        self.assertEqual(caught.exception.code, "knowledge_index_missing")

        workspace = self.root / "workspace"
        (workspace / "docs/knowledge").mkdir(parents=True)
        (workspace / "docs/knowledge/index.md").write_text("# 知识索引\n", encoding="utf-8")
        (workspace / "helixharness.workspace.yaml").write_text("version: 1\n", encoding="utf-8")
        declared = ks.declare(workspace, spec, required=False, user_confirmed=True)
        self.assertTrue(declared["declared"])

        self.register()
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.declare(self.project, spec, required=False, user_confirmed=True)
        self.assertEqual(caught.exception.code, "already_declared")

    def test_declare_writes_template_with_required_false_by_default(self):
        result = ks.declare(self.project, f"domain-kb={REMOTE}@release", required=False, user_confirmed=True)
        self.assertEqual(result["resolution"]["status"], "not_configured")
        sources = ks.read_manifest(self.project)
        self.assertEqual(sources[0]["ref"], "release")
        self.assertFalse(sources[0]["required"])
        self.assertIsNone(sources[0]["pinned_commit"])
        text = (self.project / "docs/knowledge/external-sources.yaml").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), text)

    def test_pin_changes_only_pinned_commit(self):
        kb = self.make_kb()
        self.map_local(kb)
        path = self.register()
        before = path.read_text(encoding="utf-8")
        first = ks.pin(self.project, None, None, user_confirmed=True)
        self.assertTrue(first["updated"])
        self.assertIsNone(first["previous"])
        after = path.read_text(encoding="utf-8")
        changed = [(a, b) for a, b in zip(before.splitlines(), after.splitlines()) if a != b]
        self.assertEqual(changed, [("    pinned_commit:   # keep comment",
                                    f"    pinned_commit: {self.head(kb)} # keep comment")])
        again = ks.pin(self.project, "domain-kb", self.head(kb), user_confirmed=True)
        self.assertFalse(again["updated"])

    def test_pin_inserts_missing_field_and_rejects_bad_targets(self):
        kb = self.make_kb()
        self.map_local(kb)
        path = self.register(manifest_text().replace("    pinned_commit:   # keep comment\n", ""))
        ks.pin(self.project, None, "main", user_confirmed=True)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[lines.index("    ref: main") + 1], f"    pinned_commit: {self.head(kb)}")
        for target, code in (("--help", "argument_invalid"), ("no-such-ref", "commit_missing")):
            with self.subTest(target), self.assertRaises(ks.KnowledgeError) as caught:
                ks.pin(self.project, None, target, user_confirmed=True)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.pin(self.project, None, None, user_confirmed=False)
        self.assertEqual(caught.exception.code, "confirmation_required")

    def test_pin_requires_configured_source(self):
        self.register()
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.pin(self.project, None, None, user_confirmed=True)
        self.assertEqual(caught.exception.code, "not_configured")


SPEC_WITH_REFS = """# Spec

## Further Notes

<!-- template example:
### 知识引用
| 来源@提交 | 条目/文件 | 用途 |
|---|---|---|
| domain-kb@{fake} | GK-SYS-999 | ignored |
-->

### 知识引用
| 来源@提交 | 条目/文件 | 用途 |
|---|---|---|
| domain-kb@{commit} | GK-SYS-001（knowledge/systems/example-service.md） | D-01 |
| domain-kb@abc1234 | GK-GLO-001 | short commit |

## Other
| domain-kb@{commit} | outside section | ignored |
"""


class SpecRefsTest(KnowledgeFixture):
    def test_parses_visible_rows_and_flags_short_commits(self):
        commit = "b" * 40
        spec = self.project / "docs/specs/active/demo/spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(SPEC_WITH_REFS.format(commit=commit, fake="c" * 40), encoding="utf-8")
        result = ks.spec_refs(self.project, "docs/specs/active/demo/spec.md")
        self.assertTrue(result["section_found"])
        self.assertEqual([ref["commit"] for ref in result["refs"]], [commit])
        self.assertEqual(result["refs"][0]["items"], ["GK-SYS-001"])
        self.assertEqual(result["refs"][0]["paths"], ["knowledge/systems/example-service.md"])
        self.assertEqual(result["invalid"][0]["reason"], "commit_not_full")
        self.assertTrue(result["consistent"])
        self.assertEqual(result["registration"], "not_declared")

    def test_spec_without_section_and_unsafe_spec_path(self):
        spec = self.project / "spec.md"
        spec.write_text("# Spec\n", encoding="utf-8")
        result = ks.spec_refs(self.project, "spec.md")
        self.assertFalse(result["section_found"])
        self.assertEqual(result["refs"], [])
        for path, code in (("../spec.md", "unsafe_path"), ("missing.md", "spec_missing")):
            with self.subTest(path), self.assertRaises(ks.KnowledgeError) as caught:
                ks.spec_refs(self.project, path)
            self.assertEqual(caught.exception.code, code)

    def test_recorded_commit_is_readable_after_unfetched_pin(self):
        kb = self.make_kb()
        self.map_local(kb)
        recorded = self.head(kb)
        self.register(manifest_text(pinned=MISSING_COMMIT))
        self.assertEqual(ks.resolve(self.project)["status"], "commit_missing")
        with self.assertRaises(ks.KnowledgeError):
            ks.read(self.project, None, "knowledge/glossary.md", None)
        result = ks.read(self.project, None, "knowledge/glossary.md", recorded)
        self.assertEqual(result["commit"], recorded)
        self.assertEqual(result["commit_source"], "explicit")


class WritebackFixture(KnowledgeFixture):
    def setUp(self):
        super().setUp()
        self.kb = self.make_kb()
        self.map_local(self.kb)
        self.base = self.head(self.kb)
        self.register(manifest_text(pinned=self.base))
        self.original = (self.kb / "knowledge/systems/example-service.md").read_text(encoding="utf-8")

    def suggestion(self, **overrides) -> dict:
        updated = self.original.replace("不负责下游视图的生成。", "不负责下游视图的生成。\n退款状态同样由本系统维护。")
        raw = {
            "base_commit": self.base,
            "origin_repo": "order-service",
            "origin_feature": "refund-flow",
            "changes": [{
                "path": "knowledge/systems/example-service.md", "op": "update",
                "items": [{"id": "GK-SYS-001", "change": "corrected", "confidence": "high",
                           "evidence": ["order-service@5d7a1c2:src/refund/Policy.java", "verify-report AC-03"]}],
                "content": updated,
            }],
            "changelog_entry": "## 2026-12-06 refund-flow\n- GK-SYS-001 corrected",
        }
        raw.update(overrides)
        return ks.validate_suggestions(raw)


class SuggestionValidationTest(WritebackFixture):
    def test_rejects_malformed_suggestions(self):
        base = {"base_commit": "a" * 40, "origin_repo": "svc", "origin_feature": "feat",
                "changes": [{"path": "knowledge/glossary.md", "op": "update", "items": [], "content": "x\n"}],
                "changelog_entry": "entry"}

        def variant(**changes):
            value = json.loads(json.dumps(base))
            for key, replacement in changes.items():
                if key.startswith("change_"):
                    value["changes"][0][key[len("change_"):]] = replacement
                else:
                    value[key] = replacement
            return value

        cases = {
            "short base": (variant(base_commit="abc"), "suggestion_invalid"),
            "bad repo": (variant(origin_repo="a/b"), "suggestion_invalid"),
            "outside tree": (variant(change_path="KNOWLEDGE.md"), "unsafe_path"),
            "harness": (variant(change_path="harness/README.md"), "unsafe_path"),
            "traversal": (variant(change_path="knowledge/../x.md"), "unsafe_path"),
            "bad op": (variant(change_op="delete"), "suggestion_invalid"),
            "bad item": (variant(change_items=[{"id": "X-1", "change": "added", "confidence": "high"}]),
                         "suggestion_invalid"),
            "local path": (variant(change_content="see /Users/example/kb\n"), "suggestion_invalid"),
            "credential": (variant(changelog_entry="https://u:p@git.example.invalid/kb"), "suggestion_invalid"),
            "unknown key": ({**base, "token": "x"}, "suggestion_invalid"),
            "empty changes": (variant(changes=[]), "suggestion_invalid"),
        }
        for label, (raw, code) in cases.items():
            with self.subTest(label), self.assertRaises(ks.KnowledgeError) as caught:
                ks.validate_suggestions(raw)
            self.assertEqual(caught.exception.code, code)

    def test_op_must_match_base_tree(self):
        add_existing = self.suggestion()
        add_existing["changes"][0]["op"] = "add"
        update_missing = self.suggestion()
        update_missing["changes"][0]["path"] = "knowledge/systems/new-service.md"
        for suggestion in (add_existing, update_missing):
            with self.assertRaises(ks.KnowledgeError) as caught:
                ks.outbox(self.project, suggestion, date="2026-12-06")
            self.assertEqual(caught.exception.code, "suggestion_invalid")


class OutboxTest(WritebackFixture):
    def test_outbox_patch_applies_cleanly_at_base(self):
        result = ks.outbox(self.project, self.suggestion(), date="2026-12-06")
        target = Path(result["outbox"])
        self.assertEqual(target, self.home / "knowledge/outbox/domain-kb/order-service-refund-flow-20261206")
        self.assertEqual(result["files"], ["knowledge/systems/example-service.md", "changelog.md"])
        report = (target / "writeback.md").read_text(encoding="utf-8")
        self.assertIn("GK-SYS-001 | corrected | high", report)
        self.assertNotIn("{", report.split("## 处理方式")[0].replace("{source}", ""))
        self.assertEqual(git(self.kb, "status", "--porcelain"), "")
        check = subprocess.run(["git", "-C", str(self.kb), "apply", "--check", str(target / "writeback.patch")],
                               capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        git(self.kb, "apply", str(target / "writeback.patch"))
        self.assertIn("退款状态", (self.kb / "knowledge/systems/example-service.md").read_text(encoding="utf-8"))
        self.assertIn("refund-flow", (self.kb / "changelog.md").read_text(encoding="utf-8"))

    def test_outbox_is_idempotent_and_versions_new_content(self):
        first = ks.outbox(self.project, self.suggestion(), date="2026-12-06")
        again = ks.outbox(self.project, self.suggestion(), date="2026-12-06")
        self.assertTrue(again["unchanged"])
        self.assertEqual(first["outbox"], again["outbox"])
        other = ks.outbox(self.project, self.suggestion(changelog_entry="different"), date="2026-12-06")
        self.assertTrue(other["outbox"].endswith("-2"))

    def test_new_file_patch(self):
        suggestion = self.suggestion()
        suggestion["changes"].append({"path": "knowledge/flows/refund.md", "op": "add", "items": [],
                                      "content": "# 退款流程\n"})
        result = ks.outbox(self.project, suggestion, date="2026-12-06")
        patch = (Path(result["outbox"]) / "writeback.patch").read_text(encoding="utf-8")
        self.assertIn("new file mode 100644", patch)
        git(self.kb, "apply", "--check", str(Path(result["outbox"]) / "writeback.patch"))

    def test_cli_reads_suggestions_file(self):
        path = self.root / "suggestions.json"
        raw = self.suggestion()
        path.write_text(json.dumps(raw), encoding="utf-8")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = ks.main(["outbox", "--repo-root", str(self.project), "--suggestions", str(path),
                            "--date", "2026-12-06"])
        self.assertEqual(code, 0, stdout.getvalue())
        self.assertIn("outbox", json.loads(stdout.getvalue()))


class WritebackTest(WritebackFixture):
    BRANCH = "helix/writeback/order-service/refund-flow-20261206"

    def run_writeback(self, **kwargs):
        return ks.writeback(self.project, kwargs.pop("suggestion", None) or self.suggestion(),
                            confirmed=kwargs.pop("confirmed", True), date="2026-12-06")

    def test_creates_branch_and_writes_without_committing(self):
        commits_before = git(self.kb, "rev-list", "--all", "--count")
        result = self.run_writeback()
        self.assertEqual(result["branch"], self.BRANCH)
        self.assertEqual(result["original_branch"], "main")
        self.assertEqual(sorted(result["files"]), ["changelog.md", "knowledge/systems/example-service.md"])
        self.assertEqual(git(self.kb, "symbolic-ref", "--short", "HEAD"), self.BRANCH)
        self.assertEqual(git(self.kb, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.kb, "rev-list", "--all", "--count"), commits_before)
        self.assertEqual(git(self.kb, "diff", "--cached", "--name-only"), "")
        self.assertEqual(sorted(git(self.kb, "diff", "--name-only").splitlines()),
                         ["changelog.md", "knowledge/systems/example-service.md"])
        self.assertTrue(result["lint"]["ok"], result["lint"])
        self.assertTrue(Path(result["outbox"]["outbox"]).is_dir())
        self.assertTrue(any("push -u origin" in command for command in result["next_commands"]))

    def test_repeat_is_idempotent_and_conflict_is_rejected(self):
        self.run_writeback()
        again = self.run_writeback()
        self.assertTrue(again["unchanged"])
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback(suggestion=self.suggestion(changelog_entry="other entry"))
        self.assertEqual(caught.exception.code, "branch_exists")
        self.assertIn("outbox", caught.exception.details)

    def test_requires_confirmation(self):
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback(confirmed=False)
        self.assertEqual(caught.exception.code, "confirmation_required")
        self.assertFalse((self.home / "knowledge/outbox").exists())

    def test_dirty_worktree_and_untracked_files_are_rejected(self):
        (self.kb / "notes.txt").write_text("local\n", encoding="utf-8")
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback()
        self.assertEqual(caught.exception.code, "worktree_dirty")
        self.assertEqual(git(self.kb, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertIn("outbox", caught.exception.details)

    def test_operation_in_progress_is_rejected(self):
        git_dir = Path(git(self.kb, "rev-parse", "--absolute-git-dir"))
        (git_dir / "MERGE_HEAD").write_text(self.base + "\n", encoding="utf-8")
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback()
        self.assertEqual(caught.exception.code, "operation_in_progress")

    def test_unpinned_source_falls_back_to_outbox(self):
        self.register()
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback()
        self.assertEqual(caught.exception.code, "source_not_ready")
        self.assertTrue(Path(caught.exception.details["outbox"]["outbox"]).is_dir())
        self.assertEqual(git(self.kb, "symbolic-ref", "--short", "HEAD"), "main")

    def test_symlinked_target_is_rejected(self):
        os.symlink("../glossary.md", self.kb / "knowledge/flows/link.md")
        git(self.kb, "add", "-A")
        git(self.kb, "commit", "-qm", "symlink")
        self.base = self.head(self.kb)
        self.register(manifest_text(pinned=self.base))
        suggestion = self.suggestion()
        suggestion["changes"] = [{"path": "knowledge/flows/link.md", "op": "update", "items": [], "content": "x\n"}]
        with self.assertRaises(ks.KnowledgeError) as caught:
            self.run_writeback(suggestion=suggestion)
        self.assertEqual(caught.exception.code, "unsafe_path")

    def test_knowledge_repository_inside_business_repo_is_rejected(self):
        nested = self.project / "vendor-kb"
        ks.scaffold(nested)
        git(nested, "init", "-q", "-b", "main")
        git(nested, "remote", "add", "origin", REMOTE)
        git(nested, "add", "-A")
        git(nested, "commit", "-q", "-m", "seed")
        self.map_local(nested)
        self.register(manifest_text(pinned=self.head(nested)))
        suggestion = self.suggestion(base_commit=self.head(nested))
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.outbox(self.project, suggestion, date="2026-12-06")
        self.assertEqual(caught.exception.code, "kb_inside_repo")

    def test_detached_head_reports_original_commit(self):
        git(self.kb, "switch", "-q", "--detach", self.base)
        result = self.run_writeback()
        self.assertTrue(result["original_detached"])
        self.assertEqual(result["original_branch"], self.base)
        self.assertTrue(any("--detach" in command for command in result["next_commands"]))


class LintTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="helix-kb-lint-")
        self.addCleanup(temporary.cleanup)
        self.kb = Path(temporary.name).resolve() / "kb"
        ks.scaffold(self.kb)

    def codes(self, **kwargs) -> set[str]:
        return {error["code"] for error in ks.lint(self.kb, **kwargs)["errors"]}

    def append(self, relative: str, text: str) -> None:
        path = self.kb / relative
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")

    def test_scaffold_is_clean_and_refuses_non_empty_target(self):
        result = ks.lint(self.kb)
        self.assertTrue(result["ok"], result["errors"])
        self.assertGreaterEqual(result["counts"]["items"], 1)
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.scaffold(self.kb)
        self.assertEqual(caught.exception.code, "kb_root_not_empty")

    def test_structure_rules(self):
        (self.kb / "knowledge/orphan.md").write_text("# orphan\n", encoding="utf-8")
        self.append("knowledge/index.md", "| missing.md | 缺失 | 测试 |\n")
        self.append("knowledge/glossary.md", "\n[坏链接](../nowhere.md)\n")
        self.assertTrue({"unindexed_leaf", "index_target_missing", "broken_link"} <= self.codes())

    def test_item_rules(self):
        self.append("knowledge/glossary.md", (
            "\n## GK-SYS-001 duplicate\n- 状态: active\n- 置信度: high\n- 来源: SRC-001\n- 最近核验: 2026-01-05\n"
            "\n## GK-GLO-900 incomplete\n- 状态: unknown\n- 置信度: sure\n- 来源: SRC-999, ADR-9999, http\n"
            "\n## GK-GLO-901 replaced\n- 状态: superseded\n- 置信度: low\n- 来源: SRC-001\n- 最近核验: 2026-01-05\n"
            "- 替代: —\n"
            "\n## GK-GLO-902 dangling\n- 状态: active\n- 置信度: low\n- 来源: SRC-001\n- 最近核验: 2026-01-05\n"
            "- 替代: GK-GLO-999\n"
            "\n## GK-bad heading\n"))
        expected = {"duplicate_item_id", "item_field_missing", "item_status_invalid", "item_confidence_invalid",
                    "source_unknown", "decision_unknown", "source_ref_invalid", "superseded_target_missing",
                    "superseded_target_unknown", "item_id_invalid"}
        self.assertTrue(expected <= self.codes(), self.codes())

    def test_privacy_rules(self):
        self.append("knowledge/glossary.md", "\n本机检出 /Users/example/kb 不应出现\n")
        self.append("changelog.md", "\n- https://user:secret@git.example.invalid/kb.git\n")
        self.assertTrue({"local_path", "credential_url"} <= self.codes())

    def test_symlinks_are_rejected(self):
        os.symlink("glossary.md", self.kb / "knowledge/alias.md")
        self.assertIn("symlink", self.codes())

    def test_stale_warning_is_opt_in(self):
        self.assertEqual(ks.lint(self.kb)["warnings"], [])
        warnings = ks.lint(self.kb, stale_days=30, today=dt.date(2026, 12, 6))["warnings"]
        self.assertTrue(warnings)
        self.assertEqual({warning["code"] for warning in warnings}, {"item_stale"})

    def test_cli_exit_codes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ks.main(["lint", "--kb-root", str(self.kb)]), 0)
            (self.kb / "knowledge/orphan.md").write_text("# orphan\n", encoding="utf-8")
            self.assertEqual(ks.main(["lint", "--kb-root", str(self.kb)]), 1)
            self.assertEqual(ks.main(["lint", "--kb-root", str(self.kb / "missing")]), 2)


class LocalConfigTest(KnowledgeFixture):
    def test_set_and_reset_preserve_other_fields(self):
        kb = self.root / "checkout"
        kb.mkdir()
        config = self.home / "knowledge/config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"note": "keep", "sources": {"other": {"path": str(kb)}}}), encoding="utf-8")
        with self.assertRaises(ks.KnowledgeError) as caught:
            ks.set_local_path(f"domain-kb={kb}", user_confirmed=False)
        self.assertEqual(caught.exception.code, "confirmation_required")
        for assignment, code in (("domain-kb", "source_id_invalid"), ("Bad=/tmp", "source_id_invalid"),
                                 ("domain-kb=relative/path", "local_path_invalid"),
                                 (f"domain-kb={self.root / 'missing'}", "local_path_invalid")):
            with self.subTest(assignment), self.assertRaises(ks.KnowledgeError) as caught:
                ks.set_local_path(assignment, user_confirmed=True)
            self.assertEqual(caught.exception.code, code)

        result = ks.set_local_path(f"domain-kb={kb}", user_confirmed=True)
        self.assertTrue(result["sources"]["domain-kb"]["exists"])
        stored = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(stored["note"], "keep")
        self.assertEqual(set(stored["sources"]), {"other", "domain-kb"})
        if os.name != "nt":
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)

        ks.set_local_path(None, reset="domain-kb", user_confirmed=True)
        stored = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(set(stored["sources"]), {"other"})

    def test_invalid_config_is_preserved_and_reported(self):
        config = self.home / "knowledge/config.json"
        config.parent.mkdir(parents=True)
        config.write_text("{broken", encoding="utf-8")
        self.assertEqual(ks.describe_local_config()["reason"], "local_config_invalid")
        self.register()
        self.assertEqual(ks.resolve(self.project)["status"], "not_configured")
        self.assertEqual(config.read_text(encoding="utf-8"), "{broken")

    def test_reset_without_config_creates_nothing(self):
        ks.set_local_path(None, reset="domain-kb", user_confirmed=True)
        self.assertFalse((self.home / "knowledge/config.json").exists())

    def test_user_config_cli_sets_and_reports_knowledge_path(self):
        kb = self.root / "checkout"
        kb.mkdir()

        def run(*args: str) -> tuple[int, dict]:
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = user_config.main(["--repo-root", str(self.project), "--platform", "codex", *args])
            return code, json.loads(stdout.getvalue())

        code, view = run()
        self.assertEqual(code, 0)
        self.assertEqual(view["knowledge"]["sources"], {})
        self.assertFalse((self.home / "knowledge").exists())

        code, refused = run("--knowledge-source-path", f"domain-kb={kb}")
        self.assertEqual(code, 2)
        self.assertIn("explicit user request", refused["error"])

        code, updated = run("--knowledge-source-path", f"domain-kb={kb}", "--user-confirmed")
        self.assertEqual(code, 0, updated)
        self.assertFalse(updated["read_only"])
        self.assertEqual(updated["knowledge"]["sources"]["domain-kb"]["path"], str(kb))

        code, reset = run("--reset-knowledge-source-path", "domain-kb", "--user-confirmed")
        self.assertEqual(code, 0, reset)
        self.assertEqual(reset["knowledge"]["sources"], {})


if __name__ == "__main__":
    unittest.main()

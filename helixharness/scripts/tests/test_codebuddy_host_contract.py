from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from host_runtime import HostRegistry
from host_runtime.command_projection import WORKFLOW_COMMANDS, load_command_projection
from init_guidance import project_guidance
from package_qoder_plugin import is_packaged
from project_hooks_cli import project_hooks
from telemetry_hosts import get_host_adapter
from update_hosts import supported_update_host_ids

ROOT = Path(__file__).resolve().parents[2]
HOST = ROOT / "hosts/codebuddy"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class CodeBuddyHostContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = HostRegistry.discover(ROOT / "hosts").require("workbuddy-code")

    def test_preview_leaves_logging_and_managed_update_disabled(self):
        self.assertEqual(self.manifest.host_id, "codebuddy")
        self.assertEqual(self.manifest.support_level, "preview")
        self.assertEqual(self.manifest.capability("telemetry"), "unsupported")
        self.assertEqual(self.manifest.capability("plugin_update"), "unsupported")
        self.assertIsNone(get_host_adapter("codebuddy"))
        self.assertNotIn("codebuddy", supported_update_host_ids())

    def test_distribution_selects_only_codebuddy_entries(self):
        manifest_path = self.manifest.resolve_resource_adapter("distribution")
        plugin = read_json(manifest_path)
        version = read_json(ROOT / "reference/version-policy.json")["latest_version"]
        self.assertEqual(plugin["name"], "helix")
        self.assertEqual(plugin["version"], version)
        self.assertEqual(plugin["commands"], [])
        self.assertEqual(plugin["skills"], "./hosts/codebuddy/skills/")
        self.assertEqual(plugin["hooks"], "./hosts/codebuddy/hooks.json")
        for root, source in ((ROOT.parent, "./helixharness"), (ROOT, ".")):
            path = root / ".codebuddy-plugin/marketplace.json"
            if root != ROOT and not path.is_file() and not (root / "helixharness-platform").is_dir():
                continue
            market = read_json(path)
            self.assertEqual(market["name"], "helixharness-marketplace")
            [entry] = market["plugins"]
            self.assertEqual((entry["name"], entry["version"], entry["source"]), ("helix", version, source))
            self.assertEqual((root / entry["source"]).resolve(), ROOT)
        for relative in ("hosts/codebuddy/host.json", ".codebuddy-plugin/plugin.json"):
            self.assertFalse(is_packaged(PurePosixPath(relative)))

    def test_thin_skills_match_the_canonical_entries_without_foreign_hooks(self):
        projection = load_command_projection(self.manifest)
        self.assertEqual(projection.surface, "skill")
        self.assertEqual(set(projection.entrypoints), WORKFLOW_COMMANDS)
        for name, (entry, canonical) in projection.entrypoints.items():
            self.assertEqual(entry, f"hosts/codebuddy/skills/{name}/SKILL.md")
            self.assertEqual(canonical, f"commands/{name}.md")
            text = (ROOT / entry).read_text(encoding="utf-8")
            self.assertIn("${CODEBUDDY_PLUGIN_ROOT}", text)
            self.assertIn("disable-model-invocation: true", text)
            self.assertIn("$ARGUMENTS", text)
        self.assertFalse((HOST / "skills/d-d2c/SKILL.md").exists())
        for path in (HOST / "skills").glob("*/SKILL.md"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("hooks:", text.split("---", 2)[1])
            if path.parent.name not in WORKFLOW_COMMANDS:
                self.assertNotIn("disable-model-invocation:", text.split("---", 2)[1])
        subprocess.run([sys.executable, str(HOST / "project_skills.py"), "--check"], check=True)

    def test_agents_keep_filename_as_the_explicit_role_name(self):
        for path in (ROOT / "agents").glob("*.md"):
            header = path.read_text(encoding="utf-8").split("---", 2)[1].splitlines()
            self.assertIn(f"name: {path.stem}", header)

    def test_init_guidance_and_hook_merge_preserve_user_configuration(self):
        with tempfile.TemporaryDirectory(prefix="codebuddy project ") as temporary:
            repo = Path(temporary)
            entry = repo / "CODEBUDDY.md"
            entry.write_text("# User instructions\n", encoding="utf-8")
            self.assertTrue(project_guidance(repo, "codebuddy", "greenfield", "merge")["changed"])
            self.assertFalse(project_guidance(repo, "codebuddy", "greenfield", "merge")["changed"])
            self.assertTrue(entry.read_text(encoding="utf-8").startswith("# User instructions\n"))
            self.assertFalse((repo / "CLAUDE.md").exists())
            settings = repo / ".codebuddy/settings.json"
            settings.parent.mkdir()
            own_hook = {"type": "command", "command": "echo fixture"}
            current = {"enabledPlugins": {"fixture@local": True}, "hooks": {"PostToolUse": [
                {"matcher": "Bash", "hooks": [own_hook]}
            ]}}
            settings.write_text(json.dumps(current), encoding="utf-8")
            self.assertTrue(project_hooks(repo, "codebuddy", "merge")["changed"])
            self.assertFalse(project_hooks(repo, "codebuddy", "merge")["changed"])
            merged = read_json(settings)
            self.assertEqual(current["enabledPlugins"], merged["enabledPlugins"])
            [user_group, generated] = merged["hooks"]["PostToolUse"]
            self.assertEqual(user_group, current["hooks"]["PostToolUse"][0])
            self.assertEqual(generated["matcher"], "^(Write|Edit|NotebookEdit)$")
            self.assertEqual(len(generated["hooks"]), 2)
            self.assertEqual(project_hooks(repo, "codebuddy", "check")["status"], "pass")
            self.assertFalse((repo / ".claude/settings.json").exists())

    def test_resolver_rejects_another_installation(self):
        env = {key: value for key, value in os.environ.items() if key != "HELIXHARNESS_BOUND_PLUGIN_ROOT"}
        with tempfile.TemporaryDirectory() as other:
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/host_runtime_cli.py"), "resolve", "--platform", "codebuddy",
                 "--expected-plugin-root", other],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["reason"], "plugin_source_mismatch")

"""Check shared instructions consumed by current workflow entrypoints."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ReferenceContractsTest(unittest.TestCase):
    def test_init_notice_matches_shared_authority_and_current_lifecycle(self):
        protocol = (ROOT / 'reference/eval-protocol.md').read_text()
        init = (ROOT / 'commands/init.md').read_text()
        pattern = (r'<!-- helixharness-eval-data-notice-v1:start -->\n'
                   r'(.*?)\n<!-- helixharness-eval-data-notice-v1:end -->')
        source = re.findall(pattern, protocol, re.S)
        copy = re.findall(pattern, init, re.S)
        self.assertEqual(len(source), 1)
        self.assertEqual(source, copy)
        self.assertIn('## 2. 数据统计开关与提醒缓存', protocol)
        for retired_action in ('prepare-git', 'prepare_git(', 'resolve_consent(',
                               'choose_consent(', 'eval_telemetry.py', 'stage-start'):
            self.assertNotIn(retired_action, init)
        self.assertIn('异步 Runtime', source[0])
        self.assertIn('需先启动平台并配置地址', protocol)
        for stage in ('propose', 'apply', 'archive'):
            text = (ROOT / f'workflows/single/{stage}.md').read_text()
            self.assertIn('reference/eval-protocol.md', text)

    def test_telemetry_reference_chain_is_complete(self):
        host = (ROOT / 'hosts/shared/telemetry.md').read_text()
        command = (ROOT / 'reference/telemetry-command-protocol.md').read_text()
        protocol = (ROOT / 'reference/eval-protocol.md').read_text()
        for caller in (host, command, protocol):
            self.assertIn('reference/eval-supplement-protocol.md', caller)
        supplement = (ROOT / 'reference/eval-supplement-protocol.md').read_text()
        for contract in ('sealed_collected', 'final_for_entry=true',
                         'archive --no-commit', '默认接收地址为空'):
            self.assertIn(contract, supplement)
        self.assertIn('status=skipped', command)
        self.assertNotIn('先取得 start 返回的 entry_id，之后才开始业务', command)

    def test_loading_rules_referenced_by_workflows_are_defined(self):
        protocol = (ROOT / 'reference/loading-protocol.md').read_text()
        for section in ('## 3. 「必读」项', '## 4. 时间戳缓存',
                        '## 5. index.md 格式规范', '## 6. 边界与例外'):
            self.assertIn(section, protocol)
        for stage in ('apply', 'archive'):
            workflow = (ROOT / f'workflows/single/{stage}.md').read_text()
            self.assertIn('时间戳缓存', workflow)
        for retired_stage in ('propose Phase 1', 'propose Phase 2', '| verify |'):
            self.assertNotIn(retired_stage, protocol)

    def test_global_knowledge_contract_is_wired(self):
        protocol = (ROOT / 'reference/domain-knowledge-protocol.md').read_text()
        for section in ('## 6. 状态与降级', '## 7. Propose 使用', '## 8. Spec「知识引用」',
                        '## 9. Apply 使用', '## 10. Archive 回写建议', '## 11. Workspace 集成',
                        '## 13. 安全与隐私'):
            self.assertIn(section, protocol)
        for contract in ('--suggestions -', '永不阻断', 'helix/writeback/', 'knowledge_writeback'):
            self.assertIn(contract, protocol)
        loading = (ROOT / 'reference/loading-protocol.md').read_text()
        self.assertIn('## 7. 全域知识源', loading)
        for entry in ('`resolve`', '`spec-refs`'):
            self.assertIn(entry, loading)
        propose = (ROOT / 'workflows/single/propose.md').read_text()
        self.assertIn('scripts/knowledge_sources.py" resolve', propose)
        self.assertIn('reference/domain-knowledge-protocol.md', propose)
        self.assertIn('### 知识引用', propose)
        apply = (ROOT / 'workflows/single/apply.md').read_text()
        self.assertIn('scripts/knowledge_sources.py" spec-refs', apply)
        archive = (ROOT / 'workflows/single/archive.md').read_text()
        self.assertIn('### 全域知识回写建议', archive)
        self.assertIn('writeback --suggestions - --confirmed', archive)
        self.assertLess(archive.index('### 全域知识回写建议'), archive.index('## 4. 完成归档'))
        for path in ('templates/spec.md.tpl', 'templates/workspace-spec.md.tpl'):
            self.assertIn('### 知识引用', (ROOT / path).read_text())
        self.assertIn('external-sources.yaml', (ROOT / 'workflows/workspace/propose.md').read_text())
        self.assertIn('## 3. 全域知识回写建议', (ROOT / 'workflows/workspace/archive.md').read_text())
        self.assertIn('knowledge_sources.py resolve', (ROOT / 'agents/init-workspace-bootstrap.md').read_text())
        self.assertIn('--knowledge-source-path', (ROOT / 'commands/config.md').read_text())
        init = (ROOT / 'commands/init.md').read_text()
        self.assertIn('--knowledge-source', init)
        self.assertNotIn('workspace_unsupported', init)
        skill = (ROOT / 'skills/domain-knowledge/SKILL.md').read_text()
        self.assertIn('disable-model-invocation: true', skill)
        self.assertIn('knowledge_sources.py" lint', skill)

    def test_design_skills_are_explicit_methods_with_packaged_handoff(self):
        methods = {
            'clarify-requirements',
            'maintain-system-context',
            'decompose-requirements-to-systems',
            'design-system-details',
            'review-design-artifacts',
        }
        self.assertTrue(methods.isdisjoint(path.stem for path in ROOT.glob('commands/*.md')))
        for name in methods:
            self.assertFalse((ROOT / 'skills' / f'eng-{name}').exists())
            self.assertFalse((ROOT / 'hosts/codex/skills' / f'eng-{name}').exists())
            self.assertFalse((ROOT / 'hosts/cursor/skills' / f'helix-eng-{name}').exists())
        handoff = ROOT / 'reference/engineering-design-handoff.md'
        for name in methods:
            with self.subTest(skill=name):
                skill = ROOT / 'skills' / name / 'SKILL.md'
                text = skill.read_text()
                self.assertIn('disable-model-invocation: true', text.split('---')[1])
                links = [(skill.parent / target).resolve() for target in re.findall(r'\]\(([^)]+)\)', text)]
                self.assertIn(handoff, links)
                for target in links:
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), target)
                metadata = ROOT / 'hosts/codex/skills' / name / 'agents/openai.yaml'
                self.assertIn('allow_implicit_invocation: false', metadata.read_text())
        contract = handoff.read_text()
        for term in ('不自动串联', '默认只在会话里输出', '--commit', '/helix:propose', '不替代代码评审'):
            self.assertIn(term, contract)
        for scope in ('single', 'workspace'):
            propose = (ROOT / f'workflows/{scope}/propose.md').read_text()
            self.assertIn('reference/engineering-design-handoff.md#交给-propose', propose)


if __name__ == '__main__':
    unittest.main()

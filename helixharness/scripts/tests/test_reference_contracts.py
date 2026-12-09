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
            'clarify-requirements': 'clarification.md',
            'maintain-system-context': 'context.md',
            'decompose-requirements-to-systems': 'decomposition.md',
            'design-system-details': 'systems/<system-id>.md',
            'review-design-artifacts': 'review.md',
        }
        self.assertTrue(methods.keys().isdisjoint(path.stem for path in ROOT.glob('commands/*.md')))
        for name in methods:
            self.assertFalse((ROOT / 'skills' / f'eng-{name}').exists())
            self.assertFalse((ROOT / 'hosts/codex/skills' / f'eng-{name}').exists())
            self.assertFalse((ROOT / 'hosts/cursor/skills' / f'helix-eng-{name}').exists())
        handoff = ROOT / 'reference/engineering-design-handoff.md'
        for name, artifact in methods.items():
            with self.subTest(skill=name):
                skill = ROOT / 'skills' / name / 'SKILL.md'
                text = skill.read_text()
                self.assertIn('disable-model-invocation: true', text.split('---')[1])
                self.assertIn(f'`docs/design/<feature>/{artifact}`', text)
                self.assertRegex(text, r'默认[^。]*保存')
                self.assertIn('不保存时只在会话输出', text)
                links = [(skill.parent / target).resolve() for target in re.findall(r'\]\(([^)]+)\)', text)]
                self.assertIn(handoff, links)
                for target in links:
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), target)
                template = skill.parent / 'references/output-template.md'
                if name != 'maintain-system-context':
                    template_text = template.read_text()
                    self.assertIn(f'`{artifact}`', template_text)
                    self.assertIn('by default', template_text)
                    self.assertIn('only in the conversation if the user asks not to save', template_text)
                metadata = ROOT / 'hosts/codex/skills' / name / 'agents/openai.yaml'
                self.assertIn('allow_implicit_invocation: false', metadata.read_text())

    def test_design_documents_stay_separate_and_revisions_are_scoped(self):
        contract = (ROOT / 'reference/engineering-design-handoff.md').read_text()
        for term in ('不自动串联', '默认保存 Markdown', '只在会话输出，不写任何文件',
                     'Workspace 根，不在各子仓另建一套稿件', '--commit', '醒目标为 `草稿`',
                     '先读目标文件再原位修订', '按用户确认的变更一并更新 `decomposition.md`',
                     '`review.md` 只由评审更新', '旧结论不得被当作对当前稿的通过证明',
                     '改设计稿不修改正式 Spec', 'Single `bug-fix`、Workspace `propose --revise`',
                     'Apply 不读取设计稿作为执行依据', 'Archive 不归档或改写设计稿',
                     '不替代代码评审'):
            self.assertIn(term, contract)
        context = (ROOT / 'skills/maintain-system-context/SKILL.md').read_text()
        self.assertIn('不直接落库', context)
        review = (ROOT / 'skills/review-design-artifacts/references/output-template.md').read_text()
        self.assertIn('每份文档的可核对版本标识', review)
        self.assertIn('无法核对时注明', review)

    def test_propose_uses_only_explicit_safe_handoff_before_generic_source_read(self):
        contract = (ROOT / 'reference/engineering-design-handoff.md').read_text()
        handoff = contract.split('## 交给 Propose\n', 1)[1]
        for term in ('用户明确要求整理交接时', '`需求标识：<feature>`',
                     '/helix:propose <feature> docs/design/<feature>/handoff.md',
                     '普通需求文本、文件和已有讨论摘要仍可直接作为输入',
                     '首次读取前', '必须与 Router 返回的 feature 一致',
                     '核对文档中的需求标识，再处理链接', '只处理 `## 设计文档` 中直接列出的链接',
                     '拒绝 URL、绝对路径、`..`、符号链接和任何越界目标',
                     '不扫描目录、不递归跟随这些文档中的链接', '不读取该小节之外的链接',
                     '报告并请用户修正来源', '不回退为普通文件或 URL 读取'):
            self.assertIn(term, handoff)
        for scope in ('single', 'workspace'):
            with self.subTest(scope=scope):
                propose = (ROOT / f'workflows/{scope}/propose.md').read_text()
                self.assertRegex(propose, r'\]\(\.\./\.\./reference/engineering-design-handoff\.md#交给-propose\)')
                self.assertIn('`docs/design/{feature}/handoff.md`', propose)
                self.assertIn('在通用来源读取前先识别显式设计交接', propose)
                self.assertIn('不回退为通用来源', propose)
                if scope == 'single':
                    self.assertLess(propose.index('在首次读取前校验路径'),
                                    propose.index('其他需求来源是文件路径或 URL'))
                else:
                    self.assertIn('不以预研稿代替根 Spec 派发给子仓', propose)


if __name__ == '__main__':
    unittest.main()

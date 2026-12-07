"""DSH config regressions; DSH_INSTALL_TEST=1 also checks an isolated installation."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from _env import REPO, MemoryTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hosts/dsh"))
import prepare

BLOCK = f'''{prepare.BEGIN}
- id: sandbox-policy
  config:
    mode: workspace-write
- insert:
    - id: agent-memory-hooks
      name: '@deepseek-ai/dsh-hooks-claude-code'
{prepare.END}'''
LOCAL = '''- id: llm-pi-ai
  config:
    providers:
      local:
        displayName: 本地模型
        baseURL: http://127.0.0.1:8080/v1
'''


class DshInstallTest(unittest.TestCase):
    def test_foreign_entries_inside_markers_survive_two_installs(self):
        source = '# user settings\n' + BLOCK.replace(prepare.END, LOCAL + prepare.END)
        result = prepare.profile_text(source, BLOCK)
        self.assertIn(LOCAL, result)
        self.assertLess(result.index(LOCAL), result.index(prepare.BEGIN))
        self.assertEqual(prepare.profile_text(result, BLOCK), result)
        self.assertEqual(result.count('id: agent-memory-hooks'), 1)

    def test_mixed_insert_and_unbalanced_markers_are_rejected(self):
        mixed = BLOCK.replace(prepare.END, '    - id: unrelated-plugin\n' + prepare.END)
        flow = BLOCK.replace(prepare.END, '    - {name: unrelated-plugin}\n' + prepare.END)
        for source in (mixed, flow, BLOCK.replace(prepare.END, ''), BLOCK + '\n' + BLOCK):
            with self.assertRaises(ValueError):
                prepare.profile_text(source, BLOCK)

    def test_new_profiles_can_start_with_an_empty_yaml_list(self):
        self.assertEqual(prepare.profile_text('# comments\n[]\n', BLOCK), '# comments\n' + BLOCK + '\n')

    def test_bridge_rejects_unknown_upstream_code(self):
        with self.assertRaises(ValueError):
            prepare.bridge_text('upstream changed')


@unittest.skipUnless(os.environ.get('DSH_INSTALL_TEST') == '1', 'Set DSH_INSTALL_TEST=1 for network installation')
class DshInstallIntegrationTest(MemoryTestCase):
    def test_isolated_install_preserves_config_and_runs_bridge(self):
        home = self.root / 'runtime'
        (home / 'config').mkdir(parents=True)
        paths = {'python': Path(sys.executable), 'memory_root': self.vault, 'claude_home': self.claude_home,
                 'codex_home': self.codex_home, 'dsh_home': self.dsh_home, 'antigravity_home': self.root / 'antigravity',
                 'antigravity_config': self.root / 'antigravity-config'}
        (home / 'config/agent-memory.toml').write_text(
            ''.join(f'{key} = {json.dumps(path.as_posix())}\n' for key, path in paths.items())
            + 'dsh_profile = "memory-verify"\nhosts = ["claude", "codex", "antigravity", "dsh"]\n', encoding='utf-8')
        for directory in (self.claude_home, self.codex_home, self.root / 'antigravity'):
            directory.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, '-X', 'utf8', str(REPO / 'runtime/scripts/memoryctl.py'), 'setup', '--home', str(home), '--no-task', '--json']
        # Antigravity's hooks.json is one file for every named hook: only agent-memory may change.
        antigravity_hooks = self.root / 'antigravity-config/hooks.json'
        antigravity_hooks.parent.mkdir()
        foreign_hook = {'type': 'command', 'command': './lint.sh'}
        other_memory_hook = {'Stop': [{'type': 'command', 'command': 'python memory_hooks.py stop --actor antigravity'}]}
        antigravity_hooks.write_text(json.dumps({
            'lint': {'PostToolUse': [{'matcher': 'run_command', 'hooks': [foreign_hook]}]},
            'old-memory': other_memory_hook,
            'agent-memory': {'Stop': [{'type': 'command', 'command': 'old hook'}]},
        }), encoding='utf-8')

        def install(*extra):
            result = subprocess.run([*command, *extra], capture_output=True, check=False, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if extra:
                self.assertEqual(json.loads(result.stdout)['changed'], [], result.stdout)

        install()
        hooks = json.loads(antigravity_hooks.read_text(encoding='utf-8'))
        self.assertEqual(sorted(hooks), ['agent-memory', 'lint', 'old-memory'])
        self.assertEqual(hooks['old-memory'], other_memory_hook)
        self.assertEqual(hooks['lint']['PostToolUse'][0]['hooks'], [foreign_hook])
        self.assertIn('--actor antigravity', hooks['agent-memory']['SessionStart'][0]['command'])
        self.assertTrue((self.root / 'antigravity-config/skills/agent-memory-vault/SKILL.md').is_file())
        profile_patch = self.dsh_home / 'profiles/memory-verify/cordis.patch.yml'
        foreign = '- id: unrelated-local-model\n  config:\n    displayName: 本地模型\n    baseURL: http://127.0.0.1:8080/v1\n'
        profile_patch.write_text(profile_patch.read_text(encoding='utf-8').replace('# agent-memory: end', foreign + '# agent-memory: end'), encoding='utf-8')
        install()
        text = profile_patch.read_text(encoding='utf-8')
        self.assertIn(foreign, text)
        self.assertLess(text.index(foreign), text.index('# agent-memory: begin'))
        install('--verify')
        bridge = self.dsh_home / 'profiles/memory-verify/node_modules/@deepseek-ai/dsh-hooks-claude-code/lib/index.js'
        self.assertEqual(bridge.stat().st_nlink, 1, 'Patched bridge must not share its inode with the pnpm store')
        result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_dsh_bridge.py'],
                                cwd=REPO, env={**self.env, 'DSH_BRIDGE': str(bridge)},
                                capture_output=True, check=False, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        bridge.unlink()
        missing = subprocess.run([*command, '--verify'], capture_output=True, check=False, text=True, encoding='utf-8')
        self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
        self.assertIn('dsh:bridge', json.loads(missing.stdout)['changed'])

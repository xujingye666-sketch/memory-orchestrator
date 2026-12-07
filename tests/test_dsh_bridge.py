"""Opt-in integration with the real upstream bridge; DSH_BRIDGE points at its index.js."""
import os
import subprocess
import sys
import unittest

from _env import REPO, SCRIPTS, MemoryTestCase


@unittest.skipUnless(os.environ.get('DSH_BRIDGE'), 'Set DSH_BRIDGE to the installed DSH bridge for native integration')
class DshBridgeTest(MemoryTestCase):
    def test_installed_bridge_memory_lifecycle(self):
        bridge = os.environ['DSH_BRIDGE']
        self.write('项目/alpha/待办.md', '# 阿尔法：待办\n\n- [话题 部署、上线] 上线前跑冒烟\n')
        result = subprocess.run(['node', '--experimental-vm-modules', str(REPO / 'tests/dsh_bridge_probe.mjs'),
                                 bridge, sys.executable, str(SCRIPTS / 'memory_hooks.py')],
                                capture_output=True, check=False, text=True, encoding='utf-8', env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('bridge integration ok', result.stdout)

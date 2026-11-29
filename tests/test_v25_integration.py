"""Integration order for branches refactored in parallel, on disposable repositories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import git_guard  # noqa: E402,F401  (locates the trusted git binary)
import integration_order  # noqa: E402
from git_guard import Blocked  # noqa: E402

GIT = git_guard.TRUSTED_GIT
SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
BASE_FILES = {
    'kernel/core.py': 'def serve():\n    return 1\n',
    'lib/legacy.py': 'def parse_legacy(text):\n    return text\n',
    'app/caller.py': 'x = 1\n',
    'periphery/p1.txt': 'one\n',
    'periphery/p2.txt': 'two\n',
}
BRANCHES = ['feat/kernel', 'feat/p1', 'feat/p2', 'feat/caller', 'feat/remove', 'feat/use']
EDITS = {
    'feat/kernel': {'kernel/core.py': 'def serve():\n    return 2\n', 'app/caller.py': 'x = 2\n'},
    'feat/p1': {'periphery/p1.txt': 'uno\n'},
    'feat/p2': {'periphery/p2.txt': 'dos\n'},
    'feat/caller': {'app/caller.py': 'x = 3\n'},            # same line as feat/kernel
    'feat/remove': {'lib/legacy.py': ''},                    # parse_legacy disappears
    'feat/use': {'app/new.py': 'from lib.legacy import parse_legacy\n'},  # and is used again
}


def g(repo, *args):
    return subprocess.run([GIT, '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(GIT, 'needs /usr/bin/git')
class IntegrationOrder(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        g(self.repo, 'init', '-q')
        g(self.repo, 'config', 'user.email', 'test@example.invalid')
        g(self.repo, 'config', 'user.name', 'Fixture')
        for path, text in BASE_FILES.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        g(self.repo, 'add', '.')
        g(self.repo, 'commit', '-qm', 'baseline')
        self.base = g(self.repo, 'rev-parse', 'HEAD')
        for branch in BRANCHES:
            g(self.repo, 'checkout', '-q', '-b', branch)      # from the baseline, every time
            for path, text in EDITS[branch].items():
                (self.repo / path).write_text(text)
            g(self.repo, 'add', '-A')
            g(self.repo, 'commit', '-qm', branch)
            g(self.repo, 'checkout', '-q', '--detach', self.base)
        g(self.repo, 'checkout', '-q', '--detach', self.base)

    def objects(self):
        return g(self.repo, 'count-objects', '-v')

    def test_core_goes_first_and_independent_branches_share_a_batch(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'])
        self.assertEqual(plan['status'], 'PROPOSAL')
        self.assertEqual(plan['order'], ['feat/kernel', 'feat/p1', 'feat/p2', 'feat/caller', 'feat/remove', 'feat/use'])
        self.assertEqual(plan['batches'], [['feat/kernel'], ['feat/p1', 'feat/p2'], ['feat/caller'],
                                           ['feat/remove'], ['feat/use']])
        self.assertEqual(plan['core']['feat/kernel'], ['kernel/core.py'])
        self.assertEqual(plan['core']['feat/p1'], [])
        relations = {(r['a'], r['b']): r for r in plan['relations']}
        self.assertEqual(relations[('feat/kernel', 'feat/caller')]['overlap'], ['app/caller.py'])
        self.assertEqual(relations[('feat/remove', 'feat/use')]['b_starts_using_what_a_removes'], ['parse_legacy'])
        self.assertTrue(plan['reasons']['feat/kernel'][0].startswith('core first'))
        self.assertIn('overlaps with feat/kernel', plan['reasons']['feat/caller'])
        self.assertTrue(any('compile will tell' in note for note in plan['reasons']['feat/use']))
        self.assertEqual(plan['reasons']['feat/p1'], ['independent of every other branch'])

    def test_core_is_only_what_is_declared(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES)
        self.assertEqual({b: plan['core'][b] for b in BRANCHES}, {b: [] for b in BRANCHES})
        # Nothing is inferred: with no declared core the order follows coupling and name.
        self.assertEqual(plan['order'], ['feat/p1', 'feat/p2', 'feat/caller', 'feat/kernel', 'feat/remove', 'feat/use'])

    def test_declared_constraints_reorder_and_cycles_are_rejected(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'], [('feat/p2', 'feat/p1')])
        self.assertEqual(plan['order'][:3], ['feat/kernel', 'feat/p2', 'feat/p1'])
        self.assertEqual(plan['batches'][1:3], [['feat/p2'], ['feat/p1']])  # a declared order keeps them apart
        self.assertIn('declared after feat/p2', plan['reasons']['feat/p1'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_CYCLE'):
            integration_order.plan(self.repo, self.base, BRANCHES, [], [('feat/p1', 'feat/p2'), ('feat/p2', 'feat/p1')])
        with self.assertRaisesRegex(Blocked, 'BEFORE_REFERENCES_UNKNOWN_BRANCH'):
            integration_order.plan(self.repo, self.base, BRANCHES, [], [('feat/p1', 'feat/nope')])
        with self.assertRaisesRegex(Blocked, 'BRANCHES_MISSING_OR_REPEATED'):
            integration_order.plan(self.repo, self.base, ['feat/p1', 'feat/p1'])

    def test_simulation_names_the_conflicting_branch_and_writes_nothing(self):
        before = self.objects()
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'])
        self.assertEqual(self.objects(), before)  # simulated merges never reach the repository
        if plan['simulation']['status'] != 'SIMULATED':
            self.skipTest(plan['simulation']['reason'])
        steps = {step['branch']: step for step in plan['simulation']['steps']}
        self.assertTrue(steps['feat/kernel']['clean'])
        self.assertEqual((steps['feat/caller']['clean'], steps['feat/caller']['conflicts']),
                         (False, ['app/caller.py']))
        self.assertTrue(steps['feat/use']['clean'])  # textually fine: only the compile of the gate can catch it
        self.assertFalse(plan['simulation']['clean'])

    def test_cli_answers_with_a_proposal_or_a_blocked_reason(self):
        command = [sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                   '--baseline', self.base, '--branches', ','.join(BRANCHES)]
        core_file = Path(self.temp.name) / 'core.txt'
        core_file.write_text('# kernel and cores of the agents\nkernel/**\n', encoding='utf-8')
        process = subprocess.run(command + ['--core-paths', str(core_file)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(json.loads(process.stdout)['order'][0], 'feat/kernel')
        process = subprocess.run(command + ['--branches', 'feat/nope'], capture_output=True, text=True)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(json.loads(process.stdout)['status'], 'BLOCKED')


if __name__ == '__main__':
    unittest.main()

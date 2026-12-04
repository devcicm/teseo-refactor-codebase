"""The integration gate under contract, on disposable worktrees (POSIX only)."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import gate_runner  # noqa: E402
import teseo_runner as runner  # noqa: E402
from git_guard import identity  # noqa: E402

POSIX_GATE = os.name == 'posix' and Path('/usr/bin/git').is_file()


def git(root, *args):
    return subprocess.run(['/usr/bin/git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


@unittest.skipUnless(POSIX_GATE, 'the gate needs POSIX and /usr/bin/git')
class GateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.orig = self.base / 'original'
        self.orig.mkdir()
        git(self.orig, 'init', '-q')
        git(self.orig, 'config', 'user.email', 'test@example.invalid')
        git(self.orig, 'config', 'user.name', 'Fixture')
        (self.orig / 'src').mkdir()
        (self.orig / 'src' / 'one.txt').write_text('before')
        git(self.orig, 'add', '.')
        git(self.orig, 'commit', '-qm', 'baseline')
        self.ref = self.base / 'refactor'
        git(self.orig, 'worktree', 'add', '-q', '-b', 'feat/teseo', str(self.ref))
        self.i = identity(self.ref)
        self.state = self.base / 'control'
        self.state.mkdir(mode=0o700)
        self.py = sys.executable.replace('\\', '/')
        self.commands = [
            {'name': 'compile', 'argv': [self.py, '-c', 'print("compiles")'], 'timeout': 60, 'cwd': '.'},
            {'name': 'assertions', 'argv': [self.py, '-c', 'print("green")'], 'timeout': 60, 'cwd': '.'},
        ]
        self.write_contract()

    def write_contract(self, authorized=('GATE',), gate='DEFAULT'):
        contract = {'protocol': 'teseo-v2.5', 'runId': 'RUN-GATE', 'approved': True,
                    'expiresAt': '2099-01-01T00:00:00+00:00', 'stateDir': str(self.state),
                    'authorizedOperations': list(authorized),
                    'repository': {'refactorWorktree': self.i['worktree'], 'gitDir': self.i['gitDir'],
                                   'gitCommonDir': self.i['gitCommonDir'], 'expectedBranch': self.i['branch'],
                                   'lastVerifiedCommit': self.i['HEAD'], 'baselineCommit': self.i['HEAD']},
                    'scope': {'segment': 'SEG-1', 'allowedPaths': ['src/*']}}
        if gate != 'ABSENT':
            contract['gate'] = {'commands': self.commands} if gate == 'DEFAULT' else gate
        self.contract = self.base / 'run.json'
        self.contract.write_text(json.dumps(contract))
        self.contract.chmod(0o600)

    def gate(self, plan=False):
        """Run main() with captured streams: (exit code, parsed JSON output)."""
        argv = ['gate_runner.py', 'plan' if plan else 'run', '--contract', str(self.contract)]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
            code = gate_runner.main()
        stream = out if code in (0, 1) else err  # a BLOCKED answer goes to stderr
        return code, json.loads(stream.getvalue())

    def ops(self):
        return [f"{row['stepId']}:{row['op']}:{row.get('result')}" for row in runner.read_ledger(self.state)[0]]

    def test_plan_prints_and_runs_nothing(self):
        code, result = self.gate(plan=True)
        self.assertEqual((code, result['status']), (0, 'PLAN'))
        self.assertEqual([c['name'] for c in result['commands']], ['compile', 'assertions'])
        self.assertEqual(list(self.state.iterdir()), [])  # no ledger, no locks, no logs: nothing ran

    def test_pass_records_a_chained_row_and_keeps_the_outputs(self):
        code, result = self.gate()
        self.assertEqual((code, result['status']), (0, 'PASS'))
        self.assertEqual([c['result'] for c in result['commands']], ['PASS', 'PASS'])
        rows, warnings, head = runner.read_ledger(self.state)
        self.assertEqual(warnings, [])
        self.assertEqual(self.ops(), ['GATE:GATE:PASS'])
        self.assertEqual(result['ledgerHead'], rows[-1]['hash'])
        log = self.state / result['commands'][0]['log']
        self.assertTrue(log.is_file())
        self.assertEqual(hashlib.sha256(log.read_bytes()).hexdigest(), result['commands'][0]['sha256'])

    def test_fail_is_recorded_and_the_baseline_never_moves(self):
        self.commands[1]['argv'] = [self.py, '-c', 'raise SystemExit(3)']
        self.write_contract()
        code, result = self.gate()
        self.assertEqual((code, result['status']), (1, 'FAIL'))
        self.assertEqual([c['result'] for c in result['commands']], ['PASS', 'FAIL'])
        rows = runner.read_ledger(self.state)[0]
        self.assertEqual((rows[-1]['result'], rows[-1]['baselineCommit']), ('FAIL', self.i['HEAD']))
        self.assertIn('never moves', result['note'])

    def test_timeout_and_missing_cwd_are_blocked(self):
        self.commands[0] = {'name': 'compile', 'argv': [self.py, '-c', 'import time; time.sleep(5)'],
                            'timeout': 1, 'cwd': '.'}
        self.commands[1]['cwd'] = 'no/such/dir'
        self.write_contract()
        code, result = self.gate()
        self.assertEqual((code, result['status']), (1, 'BLOCKED'))
        self.assertIn('GATE_TIMEOUT', result['commands'][0]['reason'])
        self.assertEqual(result['commands'][1]['reason'], 'GATE_CWD_MISSING')

    def test_bad_contract_shapes_are_blocked(self):
        cases = {'argv as a string': [{'name': 'c', 'argv': 'echo hi', 'timeout': 60}],
                 'empty argv': [{'name': 'c', 'argv': [], 'timeout': 60}],
                 'timeout zero': [{'name': 'c', 'argv': [self.py, '-c', '1'], 'timeout': 0}],
                 'timeout as text': [{'name': 'c', 'argv': [self.py, '-c', '1'], 'timeout': '60'}],
                 'duplicate names': [{'name': 'c', 'argv': [self.py, '-c', '1'], 'timeout': 60},
                                     {'name': 'c', 'argv': [self.py, '-c', '2'], 'timeout': 60}],
                 'path escape in cwd': [{'name': 'c', 'argv': [self.py, '-c', '1'], 'timeout': 60,
                                        'cwd': '../elsewhere'}],
                 'no gate section': 'ABSENT'}
        for label, gate in cases.items():
            with self.subTest(label):
                self.write_contract(gate=gate)
                code, result = self.gate()
                self.assertEqual((code, result['status']), (2, 'BLOCKED'), result)

    def test_gate_is_not_authorized_without_the_operation(self):
        self.write_contract(authorized=['WRITE'])
        code, result = self.gate()
        self.assertEqual((code, result['status']), (2, 'BLOCKED'))

    def test_the_gate_is_exclusive_with_writers(self):
        import fcntl
        held = os.open(git(self.ref, 'rev-parse', '--absolute-git-dir'), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a step of another coordinator is in flight
            original = runner.LOCK_TIMEOUT
            runner.LOCK_TIMEOUT = 0.3
            try:
                code, result = self.gate()
            finally:
                runner.LOCK_TIMEOUT = original
            self.assertEqual((code, result['status']), (2, 'BLOCKED'))
            self.assertIn('WORKTREE_LOCK_TIMEOUT', result['reason'])
            self.assertEqual(runner.read_ledger(self.state)[0], [])  # nothing was recorded
        finally:
            os.close(held)

    def test_gate_blocks_symlink_cwd_bad_name_missing_binary_and_preserves_prior_logs(self):
        # Bad command name with path separator is blocked.
        self.commands = [{'name': '../escape', 'argv': [self.py, '-c', '1'], 'timeout': 10, 'cwd': '.'}]
        self.write_contract()
        code, result = self.gate()
        self.assertEqual((code, result['status']), (2, 'BLOCKED'))
        # Committed symlink cwd cannot escape the worktree in plan or run.
        outside = self.base / 'outside_target'
        outside.mkdir()
        (self.ref / 'linkdir').symlink_to(outside)
        git(self.ref, 'add', 'linkdir')
        git(self.ref, 'commit', '-qm', 'add symlink')
        self.i = identity(self.ref)
        self.commands = [{'name': 'escape', 'argv': [self.py, '-c', 'print("hi")'], 'timeout': 10, 'cwd': 'linkdir'}]
        self.write_contract()
        plan_code, plan_res = self.gate(plan=True)
        self.assertEqual((plan_code, plan_res['status']), (2, 'BLOCKED'))
        self.assertIn('GATE_CWD_SYMLINK', plan_res['reason'])
        run_code, run_res = self.gate(plan=False)
        self.assertEqual((run_code, run_res['status']), (1, 'BLOCKED'))
        self.assertIn('GATE_CWD_SYMLINK', run_res['commands'][0]['reason'])
        # Missing binary records BLOCKED in the ledger instead of crashing.
        self.commands = [{'name': 'missing', 'argv': ['teseo_nonexistent_bin_xyz'], 'timeout': 10, 'cwd': '.'}]
        self.write_contract()
        miss_code, miss_res = self.gate()
        self.assertEqual((miss_code, miss_res['status']), (1, 'BLOCKED'))
        self.assertIn('GATE_EXEC_ERROR', miss_res['commands'][0]['reason'])
        # Two consecutive PASS runs keep distinct log files so prior hashes stay verifiable.
        self.commands = [{'name': 'compile', 'argv': [self.py, '-c', 'print("run")'], 'timeout': 10, 'cwd': '.'}]
        self.write_contract()
        c1, r1 = self.gate()
        c2, r2 = self.gate()
        self.assertEqual((c1, c2), (0, 0))
        self.assertNotEqual(r1['commands'][0]['log'], r2['commands'][0]['log'])
        self.assertTrue((self.state / r1['commands'][0]['log']).is_file())
        self.assertTrue((self.state / r2['commands'][0]['log']).is_file())


if __name__ == '__main__':
    unittest.main()
